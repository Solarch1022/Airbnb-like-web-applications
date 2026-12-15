"""Public calendar queries and advisory stay estimates."""

from datetime import date
from decimal import Decimal
import re
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator

from app.models.property import BookingMode


def _calendar_date(value):
    if type(value) is date or (isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value)):
        return value
    raise ValueError("Use YYYY-MM-DD calendar dates")


CalendarDate = Annotated[date, BeforeValidator(_calendar_date)]


class AvailabilityQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_date: CalendarDate
    end_date: CalendarDate
    guests: int = Field(default=1, ge=1)

    @field_validator("guests", mode="before")
    @classmethod
    def integer_guests(cls, value):
        if type(value) is int or (isinstance(value, str) and re.fullmatch(r"[0-9]+", value)):
            return value
        raise ValueError("Enter a whole number of guests")

    @model_validator(mode="after")
    def validate_range(self):
        if self.nights < 1:
            raise ValueError("Check-out must be after check-in")
        if self.nights > 366:
            raise ValueError("Check up to 366 nights at a time")
        return self

    @property
    def nights(self) -> int:
        return (self.end_date - self.start_date).days


class AvailabilityResult(BaseModel):
    available: bool
    eligible: bool
    unavailable_dates: list[date]
    nights: int
    guests: int
    price_per_night: Decimal
    total_price: Decimal
    currency: str
    booking_mode: BookingMode
    timezone: str
    reasons: list[str]
