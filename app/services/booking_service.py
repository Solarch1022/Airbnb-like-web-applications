"""Booking submission, approval, rejection and cancellation."""

from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from random import uniform
from time import sleep
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import Depends

from app.dao.booking_dao import (
    BookingDAO, ConcurrentWrite, GuestPermissionLost, NightAlreadyAllocated, NightOwnershipConflict,
    OrganisationInactive, get_booking_dao,
)
from app.dao.organisation_dao import OrganisationDAO, get_organisation_dao
from app.models.booking import Booking, BookingConfirmation, BookingCreate, BookingPage, BookingStatus, BookingTarget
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


def _backoff(attempt: int) -> None:
    if attempt + 1 < MAX_ATTEMPTS:
        sleep(uniform(0.005, 0.015) * 2**attempt)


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
        *, mode: BookingMode = BookingMode.INSTANT,
    ) -> tuple[BookingConfirmation, bool]:
        """Return the guest receipt and whether it was replayed."""
        request_id = sha256(json.dumps([guest_id, idempotency_key]).encode()).hexdigest()
        # Keep Phase 3 fingerprints stable. A different endpoint is a different intent.
        intent = [property_id, payload.model_dump(mode="json")]
        if mode == BookingMode.REQUEST:
            intent.insert(0, mode.value)
        fingerprint = sha256(json.dumps(intent, sort_keys=True).encode()).hexdigest()
        expected = (payload.expected_total_price, payload.expected_currency)
        for attempt in range(MAX_ATTEMPTS):
            receipt = self._receipt(request_id, guest_id, fingerprint)
            if receipt:
                return receipt, True
            try:
                booking, version = self._prepare(property_id, guest_id, payload, expected, mode)
                # Keep the original price through retries, even for API callers without a quote.
                expected = (booking.total_price, booking.currency)
                self._bookings.create_booking(booking, version, request_id, fingerprint)
            except ConcurrentWrite:
                _backoff(attempt)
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
            return booking.receipt(), False

        receipt = self._receipt(request_id, guest_id, fingerprint)
        if receipt:
            return receipt, True
        raise BookingBusyError()

    def _prepare(
        self, property_id: str, guest_id: str, payload: BookingCreate,
        expected: tuple[Decimal | None, str | None], mode: BookingMode,
    ) -> tuple[Booking, int]:
        property, quote = self._availability.assess(property_id, payload.as_stay())
        member = self._organisations.get_membership(guest_id, property.organisation_id)
        if member and member.status == MembershipStatus.ACTIVE and member.role == OrganisationRole.ADMIN:
            raise GuestPermissionLost()
        if quote.booking_mode != mode:
            raise BookingConflictError("The listing does not support this booking mode. Check availability again.")
        if not quote.eligible:
            raise IneligibleStayError(" ".join(quote.reasons))
        if not quote.available:
            raise NightAlreadyAllocated()
        if expected[0] is not None and expected != (quote.total_price, quote.currency):
            raise BookingConflictError("The price has changed. Review the new total before booking.")

        booking = Booking(
            booking_id=str(uuid4()), property_id=property.property_id,
            guest_id=guest_id, organisation_id=property.organisation_id,
            status="PENDING" if mode == BookingMode.REQUEST else "CONFIRMED",
            booking_mode=mode.value, created_at=datetime.now(timezone.utc),
            check_in=payload.check_in, check_out=payload.check_out,
            guests=payload.guests, nights=quote.nights, timezone=quote.timezone,
            price_per_night=quote.price_per_night, total_price=quote.total_price, currency=quote.currency,
            min_nights=property.min_nights, max_nights=property.max_nights,
            max_guests=property.max_guests, preparation_nights=property.preparation_nights,
        )
        return booking, property.version

    def list_bookings(
        self, *, guest_id: str | None = None, organisation_id: str | None = None,
        status: BookingStatus | None, limit: int, cursor: str | None,
    ) -> BookingPage:
        bookings, next_cursor = self._bookings.list_bookings(
            guest_id=guest_id, organisation_id=organisation_id, status=status, limit=limit, cursor=cursor,
        )
        return BookingPage(items=[b.receipt() for b in bookings], next_cursor=next_cursor)

    def _approval_version(self, booking: Booking) -> int:
        # The original price and mode stay fixed. Re-read eligibility, calendar and
        # property version together, including any changes since submission.
        try:
            property, quote = self._availability.assess(booking.property_id, booking.as_stay())
        except (PastCheckInError, PropertyNotFoundError) as exc:
            raise BookingConflictError("The listing or check-in date is no longer eligible for approval.") from exc
        if property.organisation_id != booking.organisation_id or quote.timezone != booking.timezone:
            raise BookingConflictError("The host or time zone has changed. Submit a new request.")
        if not quote.eligible:
            raise BookingConflictError(" ".join(quote.reasons))
        if not quote.available:
            raise BookingConflictError("These dates are no longer available.")
        return property.version

    def transition(
        self, booking: Booking, target: BookingTarget, actor_id: str, *, expected_status: BookingStatus | None = None,
    ) -> BookingConfirmation:
        if target != "CANCELLED":
            if actor_id == booking.guest_id:
                raise GuestPermissionLost()
            if booking.booking_mode != "REQUEST":
                raise BookingConflictError("Only REQUEST bookings support approval or rejection.")
        if booking.status == target:
            return booking.receipt()
        if expected_status is not None and booking.status != expected_status:
            raise BookingConflictError("The booking changed. Review its current status.")
        cancelling_stay = booking.status == "CONFIRMED" and target == "CANCELLED"
        if booking.status != "PENDING" and not cancelling_stay:
            raise BookingConflictError(f"Cannot change {booking.status} to {target}.")

        for attempt in range(MAX_ATTEMPTS):
            try:
                if cancelling_stay and datetime.now(ZoneInfo(booking.timezone)).date() >= booking.check_in:
                    raise BookingConflictError(
                        f"Confirmed stays can only be cancelled before {booking.check_in} ({booking.timezone})."
                    )
                version = self._approval_version(booking) if target == "CONFIRMED" else None
                self._bookings.transition(booking, target, actor_id, expected_version=version)
                return booking.model_copy(update={"status": target}).receipt()
            except (ConcurrentWrite, NightAlreadyAllocated, NightOwnershipConflict, BookingConflictError) as exc:
                # A duplicate may have committed while we read the calendar or attempted a write.
                # A withdrawal racing approval must never become a cancellation of the new stay.
                current = self._bookings.get_booking(booking.booking_id)
                if current and current.status == target:
                    return current.receipt()
                if not current or current.status != booking.status:
                    raise BookingConflictError("The booking changed. Review its current status.") from exc
                if isinstance(exc, NightAlreadyAllocated):
                    raise BookingConflictError("These dates are no longer available.") from exc
                if isinstance(exc, NightOwnershipConflict):
                    raise BookingConflictError("The allocated nights do not match this booking.") from exc
                if isinstance(exc, BookingConflictError):
                    raise
                _backoff(attempt)
        raise BookingBusyError()


def get_booking_service(
    bookings: BookingDAO = Depends(get_booking_dao),
    availability: AvailabilityService = Depends(get_availability_service),
    organisations: OrganisationDAO = Depends(get_organisation_dao),
) -> BookingService:
    return BookingService(bookings, availability, organisations)
