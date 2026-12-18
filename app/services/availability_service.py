"""Advisory availability checks. A successful query never allocates nights."""

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import Depends

from app.core.config import Settings, get_settings
from app.dao.organisation_dao import OrganisationDAO, get_organisation_dao
from app.dao.property_night_dao import PropertyNightDAO, get_property_night_dao
from app.models.availability import AvailabilityQuery, AvailabilityResult
from app.models.property import Property, PublicProperty
from app.services.property_service import PropertyService, get_property_service


class PastCheckInError(ValueError):
    pass


def eligibility_reasons(listing: PublicProperty, stay: AvailabilityQuery) -> list[str]:
    reasons = []
    if stay.guests > listing.max_guests:
        reasons.append(f"Maximum guests: {listing.max_guests}.")
    if stay.nights < listing.min_nights:
        reasons.append(f"Minimum stay: {listing.min_nights} nights.")
    if stay.nights > listing.max_nights:
        reasons.append(f"Maximum stay: {listing.max_nights} nights.")
    return reasons


def unavailable_dates(
    property: Property, stay: AvailabilityQuery, calendar: PropertyNightDAO,
) -> list[date]:
    """Return only the requested nights, hiding why each night is unavailable."""
    gap = property.preparation_nights
    # Publication readiness guarantees an explicit preparation rule, including zero.
    assert gap is not None
    start, end = stay.start_date.toordinal(), stay.end_date.toordinal()
    # A confirmed stay just outside either end can prevent a new stay.
    occupied = calendar.occupied_nights(
        property.property_id,
        date.fromordinal(max(date.min.toordinal(), start - gap)),
        date.fromordinal(min(date.max.toordinal(), end - 1 + gap)),
    )
    # A manual block closes only its own night. Preparation applies between stays.
    closed = {day for day in property.blocked_dates if stay.start_date <= day < stay.end_date}
    for night in occupied:
        day = night.toordinal()
        for ordinal in range(max(start, day - gap), min(end, day + gap + 1)):
            closed.add(date.fromordinal(ordinal))
    return sorted(closed)


class AvailabilityService:
    def __init__(
        self, properties: PropertyService, organisations: OrganisationDAO,
        calendar: PropertyNightDAO, default_timezone: str,
    ) -> None:
        self._properties = properties
        self._organisations = organisations
        self._calendar = calendar
        self._default_timezone = default_timezone

    def check(
        self, property_id: str, stay: AvailabilityQuery, *, now: datetime | None = None,
    ) -> AvailabilityResult:
        _, result = self.assess(property_id, stay, now=now)
        return result

    def assess(
        self, property_id: str, stay: AvailabilityQuery, *, now: datetime | None = None,
    ) -> tuple[Property, AvailabilityResult]:
        """Return the same property version used for the calendar read and pricing."""
        property = self._properties.get_by_id(property_id)
        listing = self._properties.public_property(property, self._organisations)
        zone = property.timezone or self._default_timezone
        today = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(zone)).date()
        if stay.start_date < today:
            raise PastCheckInError(f"Choose {today.isoformat()} or later for check-in ({zone}).")

        closed = unavailable_dates(property, stay, self._calendar)
        reasons = eligibility_reasons(listing, stay)
        return property, AvailabilityResult(
            available=not closed, eligible=not reasons, unavailable_dates=closed,
            nights=stay.nights, guests=stay.guests, reasons=reasons, timezone=zone,
            price_per_night=listing.price_per_night, currency=listing.currency,
            total_price=listing.price_per_night * stay.nights, booking_mode=listing.booking_mode,
        )


def get_availability_service(
    properties: PropertyService = Depends(get_property_service),
    organisations: OrganisationDAO = Depends(get_organisation_dao),
    calendar: PropertyNightDAO = Depends(get_property_night_dao),
    settings: Settings = Depends(get_settings),
) -> AvailabilityService:
    return AvailabilityService(properties, organisations, calendar, settings.default_property_timezone)
