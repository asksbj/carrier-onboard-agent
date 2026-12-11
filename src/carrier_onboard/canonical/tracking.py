from datetime import UTC, datetime
from enum import StrEnum

from pydantic import field_validator

from carrier_onboard.canonical.common import (
    CanonicalModel,
    CanonicalRequest,
    NonBlankString,
    NonBlankText,
)


class CanonicalStatus(StrEnum):
    PRE_TRANSIT = "PRE_TRANSIT"
    IN_TRANSIT = "IN_TRANSIT"
    OUT_FOR_DELIVERY = "OUT_FOR_DELIVERY"
    DELIVERED = "DELIVERED"
    EXCEPTION = "EXCEPTION"
    RETURNED = "RETURNED"
    UNKNOWN = "UNKNOWN"


class TrackParcelRequest(CanonicalRequest):
    """Canonical request for tracking a parcel."""

    tracking_number: NonBlankString


class TrackingEvent(CanonicalModel):
    """Carrier tracking event normalized to an explicit UTC instant."""

    timestamp: datetime
    location: str | None = None
    raw_status: NonBlankText
    description: str | None = None

    @field_validator("timestamp", mode="before")
    @classmethod
    def validate_timestamp_input(cls, value: object) -> object:
        if isinstance(value, (bool, int, float)):
            raise ValueError("Timestamp must not be numeric or boolean.")

        if isinstance(value, datetime):
            return value

        if not isinstance(value, str):
            raise ValueError("Timestamp must be a datetime or ISO-8601 datetime string.")

        try:
            float(value.strip())
        except ValueError:
            return value

        raise ValueError("Timestamp must not be a numeric string.")

    @field_validator("timestamp")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Timestamp must include explicit timezone information.")

        return value.astimezone(UTC)


class TrackParcelResponse(CanonicalModel):
    """Canonical response containing parcel status and tracking events."""

    tracking_number: NonBlankString
    canonical_status: CanonicalStatus
    events: list[TrackingEvent]
