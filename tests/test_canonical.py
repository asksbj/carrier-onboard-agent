import json
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from enum import StrEnum
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

import carrier_onboard.canonical as canonical
from carrier_onboard.canonical import (
    Address,
    CancelShipmentRequest,
    CancelShipmentResponse,
    CanonicalError,
    CanonicalModel,
    CanonicalRequest,
    CanonicalStatus,
    CreateShipmentRequest,
    CreateShipmentResponse,
    Customs,
    Dimensions,
    DimensionUnit,
    ErrorCode,
    GetLabelRequest,
    GetLabelResponse,
    LabelFormat,
    Money,
    Parcel,
    RefundStatus,
    TrackingEvent,
    TrackParcelRequest,
    TrackParcelResponse,
    WeightUnit,
)


def address_payload() -> dict[str, Any]:
    return {
        "name": "  Ada Lovelace  ",
        "street1": "1 Logic Lane",
        "street2": "Suite 2",
        "city": "London",
        "state": "Greater London",
        "postal_code": "SW1A 1AA",
        "country_iso2": " gb ",
        "phone": "+44 20 7946 0958",
    }


def parcel_payload() -> dict[str, Any]:
    return {
        "weight": "1.250",
        "weight_unit": "kg",
        "dimensions": {"length": "20.5", "width": "10", "height": "5"},
        "dim_unit": "cm",
    }


def shipment_request_payload() -> dict[str, Any]:
    return {
        "request_id": " req-001 ",
        "carrier_code": " demo ",
        "idempotency_key": " idem-001 ",
        "shipper": address_payload(),
        "recipient": address_payload(),
        "parcels": [parcel_payload()],
        "service_level": "  express  ",
        "reference_id": " ref-001 ",
        "customs": {
            "description": "  Machine parts  ",
            "declared_value": {"amount": "123.4500", "currency": " usd "},
        },
    }


def canonical_error_payload() -> dict[str, Any]:
    return {
        "error_code": "UNKNOWN",
        "retryable": False,
        "requires_hitl": False,
        "message": "Synthetic carrier error",
    }


OPERATION_MODELS: tuple[type[BaseModel], ...] = (
    CreateShipmentRequest,
    CreateShipmentResponse,
    GetLabelRequest,
    GetLabelResponse,
    TrackParcelRequest,
    TrackParcelResponse,
    CancelShipmentRequest,
    CancelShipmentResponse,
)


def test_public_api_exports_exact_approved_contract() -> None:
    expected = {
        "Address",
        "CancelShipmentRequest",
        "CancelShipmentResponse",
        "CanonicalError",
        "CanonicalModel",
        "CanonicalRequest",
        "CanonicalStatus",
        "CreateShipmentRequest",
        "CreateShipmentResponse",
        "Customs",
        "Dimensions",
        "DimensionUnit",
        "ErrorCode",
        "GetLabelRequest",
        "GetLabelResponse",
        "LabelFormat",
        "Money",
        "Parcel",
        "RefundStatus",
        "TrackingEvent",
        "TrackParcelRequest",
        "TrackParcelResponse",
        "WeightUnit",
    }

    assert set(canonical.__all__) == expected
    assert all(getattr(canonical, name) is not None for name in expected)
    assert canonical.CanonicalModel is CanonicalModel
    assert canonical.CanonicalRequest is CanonicalRequest
    assert canonical.Customs is Customs
    assert "NonBlankString" not in canonical.__all__
    assert "reject_bool" not in canonical.__all__


@pytest.mark.parametrize(
    ("enum_type", "expected"),
    [
        (WeightUnit, ("kg", "lb", "g", "oz")),
        (DimensionUnit, ("cm", "in")),
        (LabelFormat, ("PDF", "PNG", "ZPL")),
        (
            CanonicalStatus,
            (
                "PRE_TRANSIT",
                "IN_TRANSIT",
                "OUT_FOR_DELIVERY",
                "DELIVERED",
                "EXCEPTION",
                "RETURNED",
                "UNKNOWN",
            ),
        ),
        (RefundStatus, ("SUBMITTED", "REFUNDED", "NOT_APPLICABLE", "REJECTED")),
        (
            ErrorCode,
            (
                "AUTH_ERROR",
                "VALIDATION_ERROR",
                "SCHEMA_MISMATCH",
                "CARRIER_BUSINESS_RULE",
                "RATE_LIMIT",
                "IDEMPOTENCY_CONFLICT",
                "UPSTREAM_5XX",
                "TIMEOUT",
                "UNKNOWN",
            ),
        ),
    ],
)
def test_domain_enum_values(enum_type: type[StrEnum], expected: tuple[str, ...]) -> None:
    assert tuple(member.value for member in enum_type) == expected


def test_create_shipment_request_nested_contract_and_normalization() -> None:
    request = CreateShipmentRequest.model_validate(shipment_request_payload())

    assert request.request_id == "req-001"
    assert request.carrier_code == "demo"
    assert request.idempotency_key == "idem-001"
    assert request.shipper.name == "  Ada Lovelace  "
    assert request.shipper.phone == "+44 20 7946 0958"
    assert request.shipper.country_iso2 == "GB"
    assert request.shipper.street2 == "Suite 2"
    assert request.parcels[0].weight == 1.25
    assert request.parcels[0].dimensions.length == 20.5
    assert request.parcels[0].dimensions.width == 10.0
    assert request.parcels[0].weight_unit is WeightUnit.KG
    assert request.parcels[0].dim_unit is DimensionUnit.CM
    assert request.service_level == "  express  "
    assert request.reference_id == "ref-001"
    assert request.customs is not None
    assert request.customs.description == "  Machine parts  "
    assert request.customs.declared_value.amount == Decimal("123.4500")
    assert request.customs.declared_value.currency == "USD"


def test_create_shipment_request_accepts_omitted_optional_nested_fields() -> None:
    payload = shipment_request_payload()
    payload["shipper"] = {
        "name": "Sender",
        "street1": "1 Main Street",
        "city": "London",
        "country_iso2": "GB",
        "phone": "+44 1234",
    }
    payload["customs"] = None

    request = CreateShipmentRequest.model_validate(payload)

    assert request.shipper.street2 is None
    assert request.shipper.state is None
    assert request.shipper.postal_code is None
    assert request.customs is None


def test_create_shipment_request_rejects_empty_parcel_list() -> None:
    payload = shipment_request_payload()
    payload["parcels"] = []

    with pytest.raises(ValidationError) as exc_info:
        CreateShipmentRequest.model_validate(payload)

    assert any(error["loc"] == ("parcels",) for error in exc_info.value.errors())


@pytest.mark.parametrize(
    ("nested_model", "missing_field"), [("shipper", "phone"), ("parcel", "dim_unit")]
)
def test_create_shipment_request_rejects_missing_nested_fields(
    nested_model: str, missing_field: str
) -> None:
    payload = shipment_request_payload()
    if nested_model == "shipper":
        del payload["shipper"][missing_field]
    else:
        del payload["parcels"][0][missing_field]

    with pytest.raises(ValidationError):
        CreateShipmentRequest.model_validate(payload)


def test_nested_models_reject_unknown_fields() -> None:
    payload = shipment_request_payload()
    payload["shipper"]["unknown"] = "value"

    with pytest.raises(ValidationError) as exc_info:
        CreateShipmentRequest.model_validate(payload)

    assert any(error["loc"] == ("shipper", "unknown") for error in exc_info.value.errors())


@pytest.mark.parametrize("value", [0, -1, True, False, float("nan"), float("inf"), -float("inf")])
def test_physical_quantities_reject_non_positive_boolean_and_non_finite_values(
    value: object,
) -> None:
    payload = parcel_payload()
    payload["weight"] = value

    with pytest.raises(ValidationError):
        Parcel.model_validate(payload)


@pytest.mark.parametrize("value", [0, -1, True, float("nan"), float("inf")])
def test_dimensions_apply_physical_quantity_contract(value: object) -> None:
    with pytest.raises(ValidationError):
        Dimensions.model_validate({"length": value, "width": 1, "height": 1})


@pytest.mark.parametrize(
    "field",
    ["request_id", "carrier_code", "idempotency_key", "service_level", "reference_id"],
)
def test_create_shipment_rejects_blank_required_strings(field: str) -> None:
    payload = shipment_request_payload()
    payload[field] = "   "

    with pytest.raises(ValidationError):
        CreateShipmentRequest.model_validate(payload)


@pytest.mark.parametrize("field", ["name", "street1", "city", "phone"])
def test_address_rejects_blank_required_text(field: str) -> None:
    payload = address_payload()
    payload[field] = "\t"

    with pytest.raises(ValidationError):
        Address.model_validate(payload)


@pytest.mark.parametrize("country", ["", "U", "USA", "1A", "中A"])
def test_address_rejects_invalid_country_codes(country: str) -> None:
    payload = address_payload()
    payload["country_iso2"] = country

    with pytest.raises(ValidationError):
        Address.model_validate(payload)


@pytest.mark.parametrize("currency", ["", "U", "USDD", "1SD", "美SD"])
def test_money_rejects_invalid_currency_codes(currency: str) -> None:
    with pytest.raises(ValidationError):
        Money.model_validate({"amount": "1.00", "currency": currency})


@pytest.mark.parametrize("amount", ["-0.01", -1, True, False, "NaN", "Infinity", "-Infinity"])
def test_money_rejects_negative_boolean_and_non_finite_amounts(amount: object) -> None:
    with pytest.raises(ValidationError):
        Money.model_validate({"amount": amount, "currency": "USD"})


@pytest.mark.parametrize(("field", "value"), [("weight_unit", "stone"), ("dim_unit", "mm")])
def test_parcel_rejects_unsupported_measurement_units(field: str, value: str) -> None:
    payload = parcel_payload()
    payload[field] = value

    with pytest.raises(ValidationError):
        Parcel.model_validate(payload)


def test_create_shipment_response_preserves_url_and_decimal_precision() -> None:
    original_url = "https://Example.COM/labels/label.pdf?token=abc"
    response = CreateShipmentResponse.model_validate(
        {
            "shipment_id": " shp-001 ",
            "tracking_number": "   ",
            "status": "  created  ",
            "total_charge": {"amount": "12.3400", "currency": "usd"},
            "label_url": original_url,
        }
    )

    assert response.shipment_id == "shp-001"
    assert response.tracking_number is None
    assert response.status == "  created  "
    assert response.label_url == original_url
    assert response.total_charge.amount == Decimal("12.3400")
    assert json.loads(response.model_dump_json())["total_charge"]["amount"] == "12.3400"


@pytest.mark.parametrize("missing_field", ["shipment_id", "status", "total_charge"])
def test_create_shipment_response_requires_core_fields(missing_field: str) -> None:
    payload: dict[str, Any] = {
        "shipment_id": "shp-001",
        "status": "created",
        "total_charge": {"amount": "1.00", "currency": "USD"},
    }
    del payload[missing_field]

    with pytest.raises(ValidationError):
        CreateShipmentResponse.model_validate(payload)


@pytest.mark.parametrize("url", ["not-a-url", "ftp://example.com/label.pdf"])
def test_create_shipment_response_rejects_invalid_label_urls(url: str) -> None:
    with pytest.raises(ValidationError):
        CreateShipmentResponse.model_validate(
            {
                "shipment_id": "shp-001",
                "status": "created",
                "total_charge": {"amount": "1.00", "currency": "USD"},
                "label_url": url,
            }
        )


@pytest.mark.parametrize("label_format", ["PDF", "PNG", "ZPL"])
def test_get_label_request_contract(label_format: str) -> None:
    request = GetLabelRequest.model_validate(
        {
            "request_id": "req-001",
            "carrier_code": "demo",
            "idempotency_key": "idem-001",
            "shipment_id": " shp-001 ",
            "label_format": label_format,
            "rate_id": "   ",
        }
    )

    assert request.shipment_id == "shp-001"
    assert request.label_format.value == label_format
    assert request.rate_id is None


def test_get_label_request_trims_nonblank_rate_id() -> None:
    request = GetLabelRequest.model_validate(
        {
            "request_id": "req-001",
            "carrier_code": "demo",
            "idempotency_key": "idem-001",
            "shipment_id": "shp-001",
            "label_format": "PDF",
            "rate_id": " rate-001 ",
        }
    )

    assert request.rate_id == "rate-001"


def test_get_label_request_rejects_unsupported_format() -> None:
    with pytest.raises(ValidationError):
        GetLabelRequest.model_validate(
            {
                "request_id": "req-001",
                "carrier_code": "demo",
                "idempotency_key": "idem-001",
                "shipment_id": "shp-001",
                "label_format": "pdf",
            }
        )


@pytest.mark.parametrize(
    ("content", "expected_url", "expected_base64"),
    [
        ({"label_url": "https://example.com/label.pdf"}, "https://example.com/label.pdf", None),
        ({"label_base64": "  JVBERi0xLjQK  "}, None, "  JVBERi0xLjQK  "),
        (
            {
                "label_url": "https://Example.COM/label.pdf",
                "label_base64": "  JVBERi0xLjQK  ",
            },
            "https://Example.COM/label.pdf",
            "  JVBERi0xLjQK  ",
        ),
    ],
)
def test_get_label_response_content_contract(
    content: dict[str, str], expected_url: str | None, expected_base64: str | None
) -> None:
    response = GetLabelResponse.model_validate(
        {
            "label_format": "PDF",
            "tracking_number": "track-001",
            **content,
        }
    )

    assert response.label_url == expected_url
    assert response.label_base64 == expected_base64


@pytest.mark.parametrize("content", [{}, {"label_base64": "   "}])
def test_get_label_response_requires_nonblank_content(content: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        GetLabelResponse.model_validate(
            {"label_format": "PDF", "tracking_number": "track-001", **content}
        )


@pytest.mark.parametrize("url", ["invalid", "file:///tmp/label.pdf", "ftp://example.com/a"])
def test_get_label_response_rejects_invalid_urls(url: str) -> None:
    with pytest.raises(ValidationError):
        GetLabelResponse.model_validate(
            {"label_url": url, "label_format": "PDF", "tracking_number": "track-001"}
        )


def test_track_parcel_request_trims_required_tracking_number() -> None:
    request = TrackParcelRequest.model_validate(
        {
            "request_id": "req-001",
            "carrier_code": "demo",
            "idempotency_key": "idem-001",
            "tracking_number": " track-001 ",
        }
    )

    assert request.tracking_number == "track-001"


def test_track_parcel_request_rejects_blank_tracking_number() -> None:
    with pytest.raises(ValidationError):
        TrackParcelRequest.model_validate(
            {
                "request_id": "req-001",
                "carrier_code": "demo",
                "idempotency_key": "idem-001",
                "tracking_number": "   ",
            }
        )


def test_tracking_event_normalizes_offset_to_utc_and_preserves_text() -> None:
    event = TrackingEvent.model_validate(
        {
            "timestamp": "2026-01-02T03:04:05+08:00",
            "location": "  Dock 7  ",
            "raw_status": "  Carrier scan  ",
            "description": "  Original description  ",
        }
    )

    assert event.timestamp == datetime(2026, 1, 1, 19, 4, 5, tzinfo=UTC)
    assert event.location == "  Dock 7  "
    assert event.raw_status == "  Carrier scan  "
    assert event.description == "  Original description  "


def test_tracking_event_normalizes_aware_datetime_to_utc() -> None:
    event = TrackingEvent.model_validate(
        {
            "timestamp": datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=-5))),
            "raw_status": "accepted",
        }
    )

    assert event.timestamp == datetime(2026, 1, 2, 8, 4, 5, tzinfo=UTC)


@pytest.mark.parametrize(
    "timestamp",
    [
        datetime(2026, 1, 2, 3, 4, 5),
        "2026-01-02T03:04:05",
        1_767_322_800,
        1_767_322_800.5,
        "1767322800",
        "1767322800.5",
        True,
        date(2026, 1, 2),
        "2026-01-02",
    ],
)
def test_tracking_event_rejects_ambiguous_or_coercible_timestamps(timestamp: object) -> None:
    with pytest.raises(ValidationError):
        TrackingEvent.model_validate({"timestamp": timestamp, "raw_status": "accepted"})


def test_track_response_accepts_empty_events_but_requires_field() -> None:
    response = TrackParcelResponse.model_validate(
        {"tracking_number": "track-001", "canonical_status": "UNKNOWN", "events": []}
    )
    assert response.events == []
    assert response.canonical_status is CanonicalStatus.UNKNOWN

    with pytest.raises(ValidationError):
        TrackParcelResponse.model_validate(
            {"tracking_number": "track-001", "canonical_status": "UNKNOWN"}
        )


def test_track_response_rejects_unsupported_canonical_status() -> None:
    with pytest.raises(ValidationError):
        TrackParcelResponse.model_validate(
            {"tracking_number": "track-001", "canonical_status": "LOST", "events": []}
        )


def test_track_response_preserves_event_order_duplicates_and_status_independence() -> None:
    later = {"timestamp": "2026-01-03T00:00:00Z", "raw_status": "carrier pending"}
    earlier = {"timestamp": "2026-01-01T00:00:00Z", "raw_status": "carrier delivered"}
    response = TrackParcelResponse.model_validate(
        {
            "tracking_number": "track-001",
            "canonical_status": "EXCEPTION",
            "events": [later, earlier, later],
        }
    )

    assert [event.raw_status for event in response.events] == [
        "carrier pending",
        "carrier delivered",
        "carrier pending",
    ]
    assert response.events[0] == response.events[2]
    assert response.canonical_status is CanonicalStatus.EXCEPTION


@pytest.mark.parametrize(
    ("identifiers", "shipment_id", "tracking_number"),
    [
        ({"shipment_id": " shp-001 "}, "shp-001", None),
        ({"tracking_number": " track-001 "}, None, "track-001"),
        (
            {"shipment_id": " shp-001 ", "tracking_number": " track-001 "},
            "shp-001",
            "track-001",
        ),
        ({"shipment_id": "   ", "tracking_number": " track-001 "}, None, "track-001"),
    ],
)
def test_cancel_request_identifier_contract(
    identifiers: dict[str, str], shipment_id: str | None, tracking_number: str | None
) -> None:
    request = CancelShipmentRequest.model_validate(
        {
            "request_id": "req-001",
            "carrier_code": "demo",
            "idempotency_key": "idem-001",
            **identifiers,
        }
    )

    assert request.shipment_id == shipment_id
    assert request.tracking_number == tracking_number


@pytest.mark.parametrize("identifiers", [{}, {"shipment_id": " ", "tracking_number": "\t"}])
def test_cancel_request_requires_at_least_one_identifier(
    identifiers: dict[str, str],
) -> None:
    with pytest.raises(ValidationError):
        CancelShipmentRequest.model_validate(
            {
                "request_id": "req-001",
                "carrier_code": "demo",
                "idempotency_key": "idem-001",
                **identifiers,
            }
        )


@pytest.mark.parametrize("cancelled", [1, 0, "true", "false"])
def test_cancel_response_requires_strict_boolean(cancelled: object) -> None:
    with pytest.raises(ValidationError):
        CancelShipmentResponse.model_validate(
            {"cancelled": cancelled, "refund_status": "SUBMITTED", "message": "Accepted"}
        )


def test_cancel_response_does_not_infer_refund_policy() -> None:
    response = CancelShipmentResponse.model_validate(
        {"cancelled": False, "refund_status": "REFUNDED", "message": "Carrier response"}
    )

    assert response.cancelled is False
    assert response.refund_status is RefundStatus.REFUNDED


@pytest.mark.parametrize("cancelled", [True, False])
@pytest.mark.parametrize("refund_status", [status.value for status in RefundStatus])
def test_cancel_response_accepts_exact_refund_statuses_independently(
    cancelled: bool, refund_status: str
) -> None:
    response = CancelShipmentResponse.model_validate(
        {"cancelled": cancelled, "refund_status": refund_status, "message": "Carrier response"}
    )

    assert response.cancelled is cancelled
    assert response.refund_status.value == refund_status


@pytest.mark.parametrize(
    ("retryable", "requires_hitl"), [(True, False), (False, True), (False, False)]
)
def test_canonical_error_accepts_valid_routing_combinations(
    retryable: bool, requires_hitl: bool
) -> None:
    error = CanonicalError.model_validate(
        canonical_error_payload() | {"retryable": retryable, "requires_hitl": requires_hitl}
    )

    assert error.retryable is retryable
    assert error.requires_hitl is requires_hitl


@pytest.mark.parametrize("error_code", [code.value for code in ErrorCode])
def test_canonical_error_accepts_exact_error_codes(error_code: str) -> None:
    error = CanonicalError.model_validate(canonical_error_payload() | {"error_code": error_code})
    assert error.error_code.value == error_code


def test_canonical_error_rejects_unsupported_error_code() -> None:
    with pytest.raises(ValidationError):
        CanonicalError.model_validate(canonical_error_payload() | {"error_code": "NETWORK_ERROR"})


def test_canonical_error_rejects_conflicting_routing_flags() -> None:
    with pytest.raises(ValidationError):
        CanonicalError.model_validate(
            canonical_error_payload() | {"retryable": True, "requires_hitl": True}
        )


@pytest.mark.parametrize("missing_flag", ["retryable", "requires_hitl"])
def test_canonical_error_requires_both_routing_flags(missing_flag: str) -> None:
    payload = canonical_error_payload()
    del payload[missing_flag]

    with pytest.raises(ValidationError):
        CanonicalError.model_validate(payload)


@pytest.mark.parametrize("field", ["retryable", "requires_hitl"])
@pytest.mark.parametrize("value", [1, 0, "true", "false"])
def test_canonical_error_routing_flags_are_strict(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        CanonicalError.model_validate(canonical_error_payload() | {field: value})


@pytest.mark.parametrize("status", [100, 599])
def test_canonical_error_accepts_http_status_boundaries(status: int) -> None:
    error = CanonicalError.model_validate(canonical_error_payload() | {"http_status": status})
    assert error.http_status == status


def test_canonical_error_normalizes_integral_status_string_and_preserves_text() -> None:
    original_code = "  ERR-901  "
    original_message = "  Carrier rejected the request.  "
    error = CanonicalError.model_validate(
        canonical_error_payload()
        | {
            "error_code": "CARRIER_BUSINESS_RULE",
            "http_status": "429",
            "carrier_error_code": original_code,
            "message": original_message,
        }
    )

    assert error.error_code is ErrorCode.CARRIER_BUSINESS_RULE
    assert error.http_status == 429
    assert error.carrier_error_code == original_code
    assert error.message == original_message


@pytest.mark.parametrize("status", [99, 600, True, False, 429.5, "429.5"])
def test_canonical_error_rejects_invalid_http_status(status: object) -> None:
    with pytest.raises(ValidationError):
        CanonicalError.model_validate(canonical_error_payload() | {"http_status": status})


def test_canonical_error_optional_fields_default_to_none() -> None:
    error = CanonicalError.model_validate(canonical_error_payload())
    assert error.http_status is None
    assert error.carrier_error_code is None


@pytest.mark.parametrize("field", ["carrier_error_code", "message"])
def test_canonical_error_rejects_blank_text(field: str) -> None:
    with pytest.raises(ValidationError):
        CanonicalError.model_validate(canonical_error_payload() | {field: "   "})


def test_canonical_error_requires_message() -> None:
    payload = canonical_error_payload()
    del payload["message"]

    with pytest.raises(ValidationError):
        CanonicalError.model_validate(payload)


def test_canonical_error_message_length_boundary() -> None:
    accepted = CanonicalError.model_validate(canonical_error_payload() | {"message": "x" * 2000})
    assert len(accepted.message) == 2000

    with pytest.raises(ValidationError):
        CanonicalError.model_validate(canonical_error_payload() | {"message": "x" * 2001})


def test_representative_models_round_trip_json_without_precision_loss() -> None:
    request = CreateShipmentRequest.model_validate(shipment_request_payload())
    request_round_trip = CreateShipmentRequest.model_validate_json(request.model_dump_json())
    assert request_round_trip == request

    response = CreateShipmentResponse.model_validate(
        {
            "shipment_id": "shp-001",
            "status": "created",
            "total_charge": {"amount": "9999999999.123456789", "currency": "USD"},
        }
    )
    serialized = response.model_dump_json()
    assert json.loads(serialized)["total_charge"]["amount"] == "9999999999.123456789"
    assert CreateShipmentResponse.model_validate_json(serialized) == response


def test_tracking_and_error_json_round_trips_preserve_contract() -> None:
    tracking = TrackParcelResponse.model_validate(
        {
            "tracking_number": "track-001",
            "canonical_status": "IN_TRANSIT",
            "events": [{"timestamp": "2026-01-02T03:04:05+08:00", "raw_status": "moving"}],
        }
    )
    tracking_round_trip = TrackParcelResponse.model_validate_json(tracking.model_dump_json())
    assert tracking_round_trip == tracking
    assert tracking_round_trip.events[0].timestamp == datetime(2026, 1, 1, 19, 4, 5, tzinfo=UTC)
    assert json.loads(tracking.model_dump_json())["canonical_status"] == "IN_TRANSIT"

    error = CanonicalError.model_validate(canonical_error_payload() | {"http_status": "500"})
    assert CanonicalError.model_validate_json(error.model_dump_json()) == error


@pytest.mark.parametrize("model", [*OPERATION_MODELS, CanonicalError])
def test_json_schema_generation_succeeds(model: type[BaseModel]) -> None:
    schema = model.model_json_schema()
    assert schema["type"] == "object"
    assert isinstance(schema["properties"], dict)


def test_representative_json_schema_contracts() -> None:
    create_schema = CreateShipmentRequest.model_json_schema()
    assert set(create_schema["required"]) == {
        "request_id",
        "carrier_code",
        "idempotency_key",
        "shipper",
        "recipient",
        "parcels",
        "service_level",
        "reference_id",
    }
    assert create_schema["properties"]["parcels"]["minItems"] == 1

    label_schema = GetLabelRequest.model_json_schema()
    assert label_schema["$defs"]["LabelFormat"]["enum"] == ["PDF", "PNG", "ZPL"]

    tracking_schema = TrackParcelResponse.model_json_schema()
    assert set(tracking_schema["required"]) == {
        "tracking_number",
        "canonical_status",
        "events",
    }
    assert tracking_schema["$defs"]["CanonicalStatus"]["enum"] == [
        "PRE_TRANSIT",
        "IN_TRANSIT",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
        "EXCEPTION",
        "RETURNED",
        "UNKNOWN",
    ]

    error_schema = CanonicalError.model_json_schema()
    assert set(error_schema["required"]) == {
        "error_code",
        "retryable",
        "requires_hitl",
        "message",
    }
    assert error_schema["$defs"]["ErrorCode"]["enum"] == [code.value for code in ErrorCode]
