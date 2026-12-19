"""Shared stay inputs, safe API views and private booking snapshots."""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.availability import AvailabilityQuery, CalendarDate


class BookingCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    check_in: CalendarDate
    check_out: CalendarDate
    guests: int = Field(strict=True, ge=1)
    expected_total_price: Decimal | None = Field(default=None, gt=0, max_digits=14, decimal_places=2)
    expected_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")

    @model_validator(mode="after")
    def validate_stay(self):
        if not 1 <= (self.check_out - self.check_in).days <= 90:
            raise ValueError("Choose a stay of 1 to 90 nights")
        if (self.expected_total_price is None) != (self.expected_currency is None):
            raise ValueError("Supply the expected total price and currency together")
        if self.expected_total_price is not None:
            self.expected_total_price = self.expected_total_price.quantize(Decimal("0.01"))
        return self

    def as_stay(self) -> AvailabilityQuery:
        return AvailabilityQuery(start_date=self.check_in, end_date=self.check_out, guests=self.guests)


BookingStatus = Literal["PENDING", "CONFIRMED", "REJECTED", "CANCELLED"]
BookingTarget = Literal["CONFIRMED", "REJECTED", "CANCELLED"]


class BookingAction(BaseModel):
    """Actions take the actor from authentication and the target from the route."""

    model_config = ConfigDict(extra="forbid")


class BookingCancellation(BookingAction):
    """Protect a withdrawal submitted from a stale pending-request screen."""

    expected_status: Literal["PENDING", "CONFIRMED"] | None = None


class BookingConfirmation(BaseModel):
    booking_id: str
    property_id: str
    booking_mode: Literal["INSTANT", "REQUEST"]
    status: BookingStatus
    check_in: date
    check_out: date
    nights: int
    guests: int
    timezone: str
    price_per_night: Decimal
    total_price: Decimal
    currency: str
    created_at: datetime


class BookingPage(BaseModel):
    items: list[BookingConfirmation]
    next_cursor: str | None = None


class Booking(BookingConfirmation):
    guest_id: str
    organisation_id: str
    min_nights: int
    max_nights: int
    max_guests: int
    preparation_nights: int

    def as_stay(self) -> AvailabilityQuery:
        return AvailabilityQuery(start_date=self.check_in, end_date=self.check_out, guests=self.guests)

    def receipt(self) -> BookingConfirmation:
        return BookingConfirmation.model_validate(self.model_dump())
