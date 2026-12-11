from enum import StrEnum
from typing import Self

from pydantic import model_validator

from carrier_onboard.canonical.common import (
    CanonicalModel,
    CanonicalRequest,
    HttpUrlString,
    NonBlankString,
    OptionalIdentifier,
)


class LabelFormat(StrEnum):
    PDF = "PDF"
    PNG = "PNG"
    ZPL = "ZPL"


class GetLabelRequest(CanonicalRequest):
    """Canonical request for retrieving a shipment label."""

    shipment_id: NonBlankString
    label_format: LabelFormat
    rate_id: OptionalIdentifier = None


class GetLabelResponse(CanonicalModel):
    """Canonical response containing shipment label content."""

    label_url: HttpUrlString | None = None
    label_base64: str | None = None
    label_format: LabelFormat
    tracking_number: NonBlankString

    @model_validator(mode="after")
    def validate_label_content(self) -> Self:
        has_url = self.label_url is not None
        has_base64 = self.label_base64 is not None and bool(self.label_base64.strip())

        if not has_url and not has_base64:
            raise ValueError("At least one of label_url or label_base64 must be non-blank.")

        return self
