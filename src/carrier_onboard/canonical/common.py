from decimal import Decimal
from enum import StrEnum
from typing import Annotated

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    HttpUrl,
    StringConstraints,
    field_validator,
)

# Reuable validatiors


def validate_non_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("Value must not be blank or whitespace only.")
    return value


def reject_bool(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError("Boolean values are not allowed.")
    return value


def normalize_optional_identifier(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Optional identifiers must be strings or None.")

    normalized = value.strip()
    return normalized or None


def validate_http_url(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("HTTP URLs must be strings.")

    HttpUrl(value)
    return value


# Reusable field types

NonBlankString = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
    ),
]

OptionalIdentifier = Annotated[
    NonBlankString | None,
    BeforeValidator(normalize_optional_identifier),
]

HttpUrlString = Annotated[
    str,
    BeforeValidator(validate_http_url),
]

NonBlankText = Annotated[
    str,
    AfterValidator(validate_non_blank),
]

PositiveNumber = Annotated[
    float,
    Field(gt=0),
    BeforeValidator(reject_bool),
]

NonNegativeDecimal = Annotated[
    Decimal,
    Field(ge=0),
    BeforeValidator(reject_bool),
]

# Enums


class WeightUnit(StrEnum):
    KG = "kg"
    LB = "lb"
    G = "g"
    OZ = "oz"


class DimensionUnit(StrEnum):
    CM = "cm"
    IN = "in"


# Base Models


class CanonicalModel(BaseModel):
    """Base model for all canonical logistics schemas."""

    model_config = ConfigDict(
        extra="forbid",
        allow_inf_nan=False,
    )


class CanonicalRequest(CanonicalModel):
    """Base request model for all canonical logistics operations."""

    request_id: NonBlankString
    carrier_code: NonBlankString
    idempotency_key: NonBlankString


# Shared domain models


class Address(CanonicalModel):
    """Carrier-independent shipping address."""

    name: NonBlankText
    street1: NonBlankText
    street2: str | None = None
    city: NonBlankText
    state: str | None = None
    postal_code: str | None = None
    country_iso2: str
    phone: NonBlankText

    @field_validator("country_iso2")
    @classmethod
    def validate_country_code(cls, value: str) -> str:
        normalized = value.strip()

        if len(normalized) != 2 or not normalized.isascii() or not normalized.isalpha():
            raise ValueError("Country code must contain exactly two ASCII letters")

        return normalized.upper()


class Dimensions(CanonicalModel):
    """Physical dimensions of a parcel."""

    length: PositiveNumber
    width: PositiveNumber
    height: PositiveNumber


class Parcel(CanonicalModel):
    """Carrier-independent parcel information."""

    weight: PositiveNumber
    weight_unit: WeightUnit
    dimensions: Dimensions
    dim_unit: DimensionUnit


class Money(CanonicalModel):
    """Monetary amount with a currency code."""

    amount: NonNegativeDecimal
    currency: str

    @field_validator("currency")
    @classmethod
    def validate_currency_code(cls, value: str) -> str:
        normalized = value.strip()

        if len(normalized) != 3 or not normalized.isascii() or not normalized.isalpha():
            raise ValueError("Currency code must contain exactly three ASCII letters")

        return normalized.upper()


class Customs(CanonicalModel):
    """Minimal customs declaration for a shipment."""

    description: NonBlankText
    declared_value: Money
