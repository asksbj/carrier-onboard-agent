from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, StrictBool, model_validator

from carrier_onboard.canonical.common import (
    Address,
    CanonicalModel,
    CanonicalRequest,
    Customs,
    HttpUrlString,
    Money,
    NonBlankString,
    NonBlankText,
    OptionalIdentifier,
    Parcel,
)


class RefundStatus(StrEnum):
    SUBMITTED = "SUBMITTED"
    REFUNDED = "REFUNDED"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    REJECTED = "REJECTED"


class CreateShipmentRequest(CanonicalRequest):
    """Canonical request for creating a shipment."""

    shipper: Address
    recipient: Address
    parcels: Annotated[list[Parcel], Field(min_length=1)]
    service_level: NonBlankText
    reference_id: NonBlankString
    customs: Customs | None = None


class CreateShipmentResponse(CanonicalModel):
    """Canonical response for a created shipment."""

    shipment_id: NonBlankString
    tracking_number: OptionalIdentifier = None
    status: NonBlankText
    total_charge: Money
    label_url: HttpUrlString | None = None


class CancelShipmentRequest(CanonicalRequest):
    """Canonical request for cancelling a shipment."""

    shipment_id: OptionalIdentifier = None
    tracking_number: OptionalIdentifier = None

    @model_validator(mode="after")
    def validate_identifier(self) -> Self:
        if self.shipment_id is None and self.tracking_number is None:
            raise ValueError("At least one of shipment_id or tracking_number is required.")

        return self


class CancelShipmentResponse(CanonicalModel):
    """Canonical response for a shipment cancellation request."""

    cancelled: StrictBool
    refund_status: RefundStatus
    message: NonBlankText
