"""Application configuration loaded from environment variables."""

from functools import lru_cache
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AfterValidator, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _validate_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise ValueError("Use an IANA time zone such as Australia/Perth") from exc
    return value


PropertyTimezone = Annotated[str, Field(min_length=1, max_length=128), AfterValidator(_validate_timezone)]


class Settings(BaseSettings):
    """Application settings, populated from environment or a `.env` file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Example Python Backend"
    environment: str = "development"
    debug: bool = True

    host: str = "0.0.0.0"
    port: int = 8000

    # Comma-separated string of allowed CORS origins ("*" allows all).
    cors_origins: str = "*"

    # AWS DynamoDB
    aws_region: str = "us-east-1"
    aws_access_key_id: str | None = None
    aws_secret_access_key: str | None = None
    dynamodb_table_name: str = "items"
    dynamodb_accounts_table_name: str = "accounts"
    dynamodb_otp_verifications_table_name: str = "otp_verifications"
    dynamodb_registration_tokens_table_name: str = "registration_tokens"
    dynamodb_sessions_table_name: str = "sessions"
    dynamodb_organisations_table_name: str = "organisations"
    dynamodb_memberships_table_name: str = "organisation_memberships"
    dynamodb_organisation_requests_table_name: str = "organisation_creation_requests"
    dynamodb_properties_table_name: str = "properties"
    dynamodb_property_lookup_table_name: str = "property_lookup"
    dynamodb_property_requests_table_name: str = "property_creation_requests"
    dynamodb_property_nights_table_name: str = "property_nights"
    dynamodb_bookings_table_name: str = "bookings"
    dynamodb_booking_requests_table_name: str = "booking_requests"
    default_property_timezone: PropertyTimezone = "Australia/Perth"
    # Optional endpoint override (e.g. "http://localhost:8000" for DynamoDB Local).
    dynamodb_endpoint_url: str | None = None
    # Auto-create the DynamoDB table on startup if missing (local/dev only).
    auto_create_table: bool = False

    # Authentication / JWT
    jwt_secret_key: str = "change-me-in-production"
    registration_token_expiry_minutes: int = 10
    refresh_token_expiry_days: int = 30
    access_token_expiry_minutes: int = 15

    @property
    def cors_origins_list(self) -> list[str]:
        """Return CORS origins as a list."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
