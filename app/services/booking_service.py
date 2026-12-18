"""Create a confirmed stay with caller-scoped replay and bounded conflict retries."""

from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from random import uniform
from time import sleep
from uuid import uuid4

from fastapi import Depends

from app.dao.booking_dao import (
    BookingDAO, ConcurrentWrite, GuestPermissionLost, NightAlreadyAllocated, OrganisationInactive, get_booking_dao,
)
from app.dao.organisation_dao import OrganisationDAO, get_organisation_dao
from app.models.booking import Booking, BookingConfirmation, BookingCreate
from app.models.organisation import MembershipStatus, OrganisationRole
from app.models.property import BookingMode
from app.services.availability_service import AvailabilityService, PastCheckInError, get_availability_service
from app.services.property_service import PropertyNotFoundError


class BookingConflictError(ValueError):
    pass


class IneligibleStayError(ValueError):
    pass


class BookingBusyError(Exception):
    pass


MAX_ATTEMPTS = 4


class BookingService:
    def __init__(
        self, bookings: BookingDAO, availability: AvailabilityService, organisations: OrganisationDAO,
    ) -> None:
        self._bookings = bookings
        self._availability = availability
        self._organisations = organisations

    def _receipt(self, request_id: str, guest_id: str, fingerprint: str) -> BookingConfirmation | None:
        existing = self._bookings.get_request(request_id)
        if not existing:
            return None
        if existing["guest_id"] != guest_id or existing["fingerprint"] != fingerprint:
            raise BookingConflictError("Idempotency-Key already used for different booking details.")
        return BookingConfirmation.model_validate(existing["confirmation"])

    def create(
        self, property_id: str, guest_id: str, payload: BookingCreate, idempotency_key: str,
    ) -> tuple[BookingConfirmation, bool]:
        """Return the guest receipt and whether it was replayed."""
        request_id = sha256(json.dumps([guest_id, idempotency_key]).encode()).hexdigest()
        fingerprint = sha256(json.dumps(
            [property_id, payload.model_dump(mode="json")], sort_keys=True,
        ).encode()).hexdigest()
        expected = (payload.expected_total_price, payload.expected_currency)
        for attempt in range(MAX_ATTEMPTS):
            receipt = self._receipt(request_id, guest_id, fingerprint)
            if receipt:
                return receipt, True
            try:
                booking, version = self._prepare(property_id, guest_id, payload, expected)
                # Keep the original price through retries, even for API callers without a quote.
                expected = (booking.total_price, booking.currency)
                self._bookings.create_booking(booking, version, request_id, fingerprint)
            except ConcurrentWrite:
                if attempt + 1 < MAX_ATTEMPTS:
                    sleep(uniform(0.005, 0.015) * 2**attempt)
                continue
            except (
                GuestPermissionLost, OrganisationInactive, PropertyNotFoundError, PastCheckInError,
                NightAlreadyAllocated, BookingConflictError, IneligibleStayError,
            ) as exc:
                # Our duplicate may have won after the initial read, even if the
                # host has since changed or taken down the listing.
                receipt = self._receipt(request_id, guest_id, fingerprint)
                if receipt:
                    return receipt, True
                if isinstance(exc, NightAlreadyAllocated):
                    raise BookingConflictError("These dates are no longer available.") from exc
                raise
            return BookingConfirmation.model_validate(booking.model_dump()), False

        receipt = self._receipt(request_id, guest_id, fingerprint)
        if receipt:
            return receipt, True
        raise BookingBusyError()

    def _prepare(
        self, property_id: str, guest_id: str, payload: BookingCreate,
        expected: tuple[Decimal | None, str | None],
    ) -> tuple[Booking, int]:
        property, quote = self._availability.assess(property_id, payload.as_stay())
        member = self._organisations.get_membership(guest_id, property.organisation_id)
        if member and member.status == MembershipStatus.ACTIVE and member.role == OrganisationRole.ADMIN:
            raise GuestPermissionLost()
        if quote.booking_mode != BookingMode.INSTANT:
            raise BookingConflictError("This listing requires approval and does not support instant booking.")
        if not quote.eligible:
            raise IneligibleStayError(" ".join(quote.reasons))
        if not quote.available:
            raise NightAlreadyAllocated()
        if expected[0] is not None and expected != (quote.total_price, quote.currency):
            raise BookingConflictError("The price has changed. Review the new total before booking.")

        booking = Booking(
            booking_id=str(uuid4()), property_id=property.property_id,
            guest_id=guest_id, organisation_id=property.organisation_id,
            status="CONFIRMED", booking_mode="INSTANT", created_at=datetime.now(timezone.utc),
            check_in=payload.check_in, check_out=payload.check_out,
            guests=payload.guests, nights=quote.nights, timezone=quote.timezone,
            price_per_night=quote.price_per_night, total_price=quote.total_price, currency=quote.currency,
            min_nights=property.min_nights, max_nights=property.max_nights,
            max_guests=property.max_guests, preparation_nights=property.preparation_nights,
        )
        return booking, property.version


def get_booking_service(
    bookings: BookingDAO = Depends(get_booking_dao),
    availability: AvailabilityService = Depends(get_availability_service),
    organisations: OrganisationDAO = Depends(get_organisation_dao),
) -> BookingService:
    return BookingService(bookings, availability, organisations)
