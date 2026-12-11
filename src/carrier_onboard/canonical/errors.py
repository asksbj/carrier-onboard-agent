from enum import StrEnum
from typing import Annotated, Self

from pydantic import BeforeValidator, Field, StrictBool, model_validator

from carrier_onboard.canonical.common import CanonicalModel, NonBlankText, reject_bool


class ErrorCode(StrEnum):
    AUTH_ERROR = "AUTH_ERROR"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    SCHEMA_MISMATCH = "SCHEMA_MISMATCH"
    CARRIER_BUSINESS_RULE = "CARRIER_BUSINESS_RULE"
    RATE_LIMIT = "RATE_LIMIT"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    UPSTREAM_5XX = "UPSTREAM_5XX"
    TIMEOUT = "TIMEOUT"
    UNKNOWN = "UNKNOWN"


class CanonicalError(CanonicalModel):
    """Normalized error contract for sandbox and validation failures."""

    error_code: ErrorCode
    retryable: StrictBool
    requires_hitl: StrictBool
    http_status: (
        Annotated[
            int,
            BeforeValidator(reject_bool),
            Field(ge=100, le=599),
        ]
        | None
    ) = None
    carrier_error_code: NonBlankText | None = None
    message: Annotated[NonBlankText, Field(max_length=2000)]

    @model_validator(mode="after")
    def validate_routing_flags(self) -> Self:
        if self.retryable and self.requires_hitl:
            raise ValueError("retryable and requires_hitl cannot both be true.")

        return self
