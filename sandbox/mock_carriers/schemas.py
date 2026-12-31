from typing import Annotated, Self

from pydantic import BaseModel, Field, model_validator

Nonblank = Annotated[str, Field(pattern=r"\S")]
Measurement = Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)]


class Address(BaseModel, extra="forbid"):
    name: Nonblank
    street: Nonblank
    city: Nonblank
    country_code: Annotated[str, Field(pattern="^[A-Za-z]{2}$")]
    phone: Nonblank
    street2: str | None = None
    state: str | None = None
    zip_code: str | None = None


class Package(BaseModel, extra="forbid"):
    weight_kg: Measurement
    length_cm: Measurement
    width_cm: Measurement
    height_cm: Measurement


class ShipmentFields(BaseModel, extra="forbid"):
    client_reference: Nonblank
    service_code: Nonblank
    sender: Address
    consignee: Address


class ShipmentRequest(ShipmentFields):
    packages: Annotated[list[Package], Field(min_length=1)]


class Cancellation(BaseModel, extra="forbid"):
    id: Nonblank | None = None
    tracking: Nonblank | None = None

    @model_validator(mode="after")
    def require_identifier(self) -> Self:
        if self.id is None and self.tracking is None:
            raise ValueError("Provide id or tracking.")
        return self
