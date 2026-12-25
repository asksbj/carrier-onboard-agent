import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from carrier_onboard.canonical import (
    Address,
    CancelShipmentRequest,
    CancelShipmentResponse,
    CreateShipmentRequest,
    CreateShipmentResponse,
    Dimensions,
    DimensionUnit,
    GetLabelRequest,
    GetLabelResponse,
    LabelFormat,
    Parcel,
    RefundStatus,
    TrackParcelRequest,
    TrackParcelResponse,
    WeightUnit,
)
from carrier_onboard.mapping import (
    CarrierMappingConfig,
    ConfigurationError,
    DetectionOutcome,
    DetectionStatus,
    ExecutionError,
    ExecutionErrorCode,
    detect_error,
    load_config,
    map_request,
    map_response,
)
from carrier_onboard.mapping.engine import MAX_JSON_OUTPUT_BYTES
from carrier_onboard.mapping.models import MAX_PARSED_NODES
from carrier_onboard.mapping.paths import MAX_RAW_RESPONSE_BYTES


def field(
    source: str,
    target: str,
    *,
    transformers: list[dict[str, Any]] | None = None,
    on_missing: str = "error",
    on_null: str = "preserve",
) -> dict[str, Any]:
    return {
        "type": "field",
        "source": source,
        "target": target,
        "transformers": transformers or [],
        "on_missing": on_missing,
        "on_null": on_null,
    }


def operation(
    *,
    request_mapping: list[dict[str, Any]] | None = None,
    response_mapping: list[dict[str, Any]] | None = None,
    response_format: str = "json",
    error_detection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "method": "POST",
        "path_template": "/v1/test",
        "content_type": "application/json",
        "response_format": response_format,
        "request_mapping": request_mapping or [],
        "response_mapping": response_mapping or [],
    }
    if error_detection is not None:
        result["error_detection"] = error_detection
    return result


def config(operation_name: str, operation_config: dict[str, Any]) -> CarrierMappingConfig:
    return CarrierMappingConfig.model_validate(
        {
            "carrier_code": "TEST",
            "base_url": "https://carrier.example",
            "auth": {"type": "bearer", "credential": "env:CARRIER_TOKEN"},
            "operations": {operation_name: operation_config},
        }
    )


def shipment_request(*, parcel_count: int = 1) -> CreateShipmentRequest:
    address = Address(
        name="Ada",
        street1="1 Main St",
        city="Paris",
        postal_code="75001",
        country_iso2="FR",
        phone="+33123456789",
    )
    parcel = Parcel(
        weight=2,
        weight_unit=WeightUnit.LB,
        dimensions=Dimensions(length=10, width=5, height=3),
        dim_unit=DimensionUnit.CM,
    )
    return CreateShipmentRequest(
        request_id="req-1",
        carrier_code="TEST",
        idempotency_key="idem-1",
        shipper=address,
        recipient=address,
        parcels=[parcel.model_copy(deep=True) for _ in range(parcel_count)],
        service_level="ground",
        reference_id="ref-1",
    )


def test_documented_carrier_maps_one_shipment_across_all_operations() -> None:
    example = Path(__file__).resolve().parents[1] / "docs/examples/carrier.json"
    carrier = load_config(example.read_text(encoding="utf-8"))

    request = shipment_request()
    assert map_request(carrier, "create_shipment", request) == {
        "ref": "ref-1",
        "destination": request.recipient.model_dump(mode="json"),
        "packages": [{"oz": 32.0}],
    }
    shipment = map_response(
        carrier,
        "create_shipment",
        '{"id":"S1","state":"created","price":{"amount":"4.50","currency":"USD"}}',
    )
    assert isinstance(shipment, CreateShipmentResponse)
    assert shipment.shipment_id == "S1"
    assert shipment.total_charge.model_dump(mode="json") == {"amount": "4.50", "currency": "USD"}

    label_request = GetLabelRequest(
        request_id="req-2",
        carrier_code="TEST",
        idempotency_key="idem-2",
        shipment_id=shipment.shipment_id,
        label_format=LabelFormat.PDF,
    )
    assert map_request(carrier, "get_label", label_request) == {"id": "S1", "format": "PDF"}
    label = map_response(
        carrier,
        "get_label",
        '{"ok":true,"url":"https://parcel.example/S1.pdf","format":"PDF","tracking":"T1"}',
    )
    assert isinstance(label, GetLabelResponse)
    assert label.label_url == "https://parcel.example/S1.pdf"
    assert label.tracking_number == "T1"

    tracking_request = TrackParcelRequest(
        request_id="req-3",
        carrier_code="TEST",
        idempotency_key="idem-3",
        tracking_number=label.tracking_number,
    )
    assert map_request(carrier, "track_parcel", tracking_request) == {"tracking": "T1"}
    tracking = map_response(
        carrier,
        "track_parcel",
        '<parcel tracking="T1"><state>PRE_TRANSIT</state>'
        "<event><time>2026-12-25T10:00:00Z</time><status>Label issued</status></event></parcel>",
    )
    assert isinstance(tracking, TrackParcelResponse)
    assert tracking.tracking_number == label.tracking_number
    assert [event.raw_status for event in tracking.events] == ["Label issued"]

    cancellation = CancelShipmentRequest(
        request_id="req-4",
        carrier_code="TEST",
        idempotency_key="idem-4",
        shipment_id=shipment.shipment_id,
        tracking_number=tracking.tracking_number,
    )
    assert map_request(carrier, "cancel_shipment", cancellation) == {"id": "S1", "tracking": "T1"}
    result = map_response(
        carrier, "cancel_shipment", '{"voided":true,"refund":"SUBMITTED","note":"Voided"}'
    )
    assert result == CancelShipmentResponse(
        cancelled=True, refund_status=RefundStatus.SUBMITTED, message="Voided"
    )


def test_map_request_maps_collection_with_dynamic_units_without_mutation() -> None:
    mapping = config(
        "create_shipment",
        operation(
            request_mapping=[
                field("$.reference_id", "/reference"),
                {
                    "type": "collection",
                    "source": "$.parcels",
                    "target": "/packages",
                    "item_mapping": [
                        field(
                            "$.weight",
                            "/weight_oz",
                            transformers=[
                                {
                                    "type": "unit_convert",
                                    "from_unit": {"source": "$.weight_unit"},
                                    "to_unit": "oz",
                                }
                            ],
                        ),
                        field("$.weight_unit", "/source_unit"),
                    ],
                },
            ]
        ),
    )
    request = shipment_request(parcel_count=2)
    request.parcels[1].weight_unit = WeightUnit.OZ
    before = request.model_dump(mode="json")

    result = map_request(mapping, "create_shipment", request)

    assert result == {
        "reference": "ref-1",
        "packages": [
            {"weight_oz": 32.0, "source_unit": "lb"},
            {"weight_oz": 2.0, "source_unit": "oz"},
        ],
    }
    assert request.model_dump(mode="json") == before


def test_json_and_xml_response_mapping_preserve_empty_collections() -> None:
    xml_mapping = config(
        "track_parcel",
        operation(
            response_format="xml",
            response_mapping=[
                field("/tracking/number", "/tracking_number"),
                field("/tracking/status", "/canonical_status"),
                {
                    "type": "collection",
                    "source": "/tracking/events/event",
                    "target": "/events",
                    "item_mapping": [],
                },
            ],
        ),
    )
    result = map_response(
        xml_mapping,
        "track_parcel",
        "<tracking><number>trk-1</number><status>UNKNOWN</status></tracking>",
    )
    assert isinstance(result, TrackParcelResponse)
    assert result.events == []

    json_mapping = config(
        "track_parcel",
        operation(
            response_mapping=[
                field("$.tracking", "/tracking_number"),
                field("$.status", "/canonical_status"),
                {
                    "type": "collection",
                    "source": "$.events",
                    "target": "/events",
                    "item_mapping": [],
                },
            ]
        ),
    )
    result = map_response(
        json_mapping,
        "track_parcel",
        '{"tracking":"trk-1","status":"UNKNOWN","events":[]}',
    )
    assert isinstance(result, TrackParcelResponse)
    assert result.events == []


def test_json_response_maps_money_and_returns_validated_canonical_model() -> None:
    mapping = config(
        "create_shipment",
        operation(
            response_mapping=[
                field("$.shipment.id", "/shipment_id"),
                field("$.shipment.tracking", "/tracking_number"),
                field("$.shipment.status", "/status"),
                field("$.shipment.charge.amount", "/total_charge/amount"),
                field("$.shipment.charge.currency", "/total_charge/currency"),
            ]
        ),
    )
    raw = json.dumps(
        {
            "shipment": {
                "id": "shp-1",
                "tracking": "trk-1",
                "status": "created",
                "charge": {"amount": "12.50", "currency": "usd"},
            }
        }
    )

    result = map_response(mapping, "create_shipment", raw)

    assert isinstance(result, CreateShipmentResponse)
    assert str(result.total_charge.amount) == "12.50"
    assert result.total_charge.currency == "USD"


def test_xml_tracking_response_preserves_event_order_and_normalizes_timestamps() -> None:
    mapping = config(
        "track_parcel",
        operation(
            response_format="xml",
            response_mapping=[
                field("/tracking/number", "/tracking_number"),
                field("/tracking/status", "/canonical_status"),
                {
                    "type": "collection",
                    "source": "/tracking/events/event",
                    "target": "/events",
                    "item_mapping": [
                        field(
                            "./time",
                            "/timestamp",
                            transformers=[
                                {
                                    "type": "date_format",
                                    "input_format": "%d/%m/%Y %H:%M",
                                    "output_format": "iso8601",
                                    "source_timezone": "Asia/Shanghai",
                                }
                            ],
                        ),
                        field("./status", "/raw_status"),
                        field("./location", "/location"),
                    ],
                },
            ],
        ),
    )
    raw = (
        "<tracking><number>trk-1</number><status>IN_TRANSIT</status><events>"
        "<event><time>25/12/2026 10:00</time><status>Picked up</status>"
        "<location>Shanghai</location></event>"
        "<event><time>25/12/2026 11:00</time><status>Departed</status>"
        "<location>Shanghai</location></event>"
        "</events></tracking>"
    )

    result = map_response(mapping, "track_parcel", raw)

    assert isinstance(result, TrackParcelResponse)
    assert [event.raw_status for event in result.events] == ["Picked up", "Departed"]
    assert [event.timestamp.isoformat() for event in result.events] == [
        "2026-12-25T02:00:00+00:00",
        "2026-12-25T03:00:00+00:00",
    ]


def test_label_response_runs_canonical_alternative_validation() -> None:
    mapping = config(
        "get_label",
        operation(
            response_mapping=[
                field("$.url", "/label_url", on_null="preserve"),
                field("$.data", "/label_base64", on_null="preserve"),
                field("$.format", "/label_format"),
                field("$.tracking", "/tracking_number"),
            ]
        ),
    )

    result = map_response(
        mapping,
        "get_label",
        '{"url":null,"data":"YWJj","format":"PDF","tracking":"trk-1"}',
    )
    assert isinstance(result, GetLabelResponse)
    assert result.label_base64 == "YWJj"

    with pytest.raises(ExecutionError) as exc_info:
        map_response(
            mapping,
            "get_label",
            '{"url":null,"data":"","format":"PDF","tracking":"trk-1"}',
        )
    assert exc_info.value.code is ExecutionErrorCode.CANONICAL_VALIDATION


def test_final_label_output_includes_canonical_defaults_in_byte_limit() -> None:
    mapping = config(
        "get_label",
        operation(
            response_mapping=[
                field("$.data", "/label_base64"),
                field("$.f", "/label_format"),
                field("$.t", "/tracking_number"),
            ]
        ),
    )
    mapped = {"label_base64": "", "label_format": "PDF", "tracking_number": "T"}
    overhead = len(json.dumps(mapped, separators=(",", ":")).encode())
    data = "x" * (MAX_JSON_OUTPUT_BYTES - overhead)
    raw = json.dumps({"data": data, "f": "PDF", "t": "T"})
    with pytest.raises(ExecutionError) as failure:
        map_response(mapping, "get_label", raw)
    assert failure.value.code is ExecutionErrorCode.RESOURCE_LIMIT
    assert "xxxxxxxx" not in repr(failure.value)

    added = len(',"label_url":null')
    boundary = json.dumps({"data": data[:-added], "f": "PDF", "t": "T"})
    result = map_response(mapping, "get_label", boundary)
    assert isinstance(result, GetLabelResponse)
    assert len(result.model_dump_json().encode()) == MAX_JSON_OUTPUT_BYTES


@pytest.mark.parametrize("execute", [detect_error, map_response])
def test_detection_output_counts_repeated_diagnostics(
    execute: Callable[[CarrierMappingConfig, str, str], object],
) -> None:
    mapping = config(
        "get_label",
        operation(
            error_detection={
                "error_code_path": "$.detail",
                "error_message_path": "$.detail",
            }
        ),
    )
    raw = json.dumps({"detail": "secret" + "x" * 1_099_994})
    with pytest.raises(ExecutionError) as failure:
        execute(mapping, "get_label", raw)
    assert failure.value.code is ExecutionErrorCode.RESOURCE_LIMIT
    assert "secret" not in repr(failure.value)

    empty = DetectionOutcome(
        status=DetectionStatus.BUSINESS_FAILURE, error_code="", error_message=""
    )
    available = MAX_JSON_OUTPUT_BYTES - len(empty.model_dump_json().encode())
    detail = "é" * (available // (2 * len("é".encode())))
    result = execute(mapping, "get_label", json.dumps({"detail": detail}, ensure_ascii=False))
    assert isinstance(result, DetectionOutcome)
    assert result.status is DetectionStatus.BUSINESS_FAILURE
    assert result.error_code == result.error_message == detail
    assert len(result.model_dump_json().encode()) == MAX_JSON_OUTPUT_BYTES


@pytest.mark.parametrize("execute", [detect_error, map_response])
@pytest.mark.parametrize("raw", [r'{"code":"\ud800"}', r'{"code":"E","message":"\udfff"}'])
def test_invalid_diagnostics_return_serializable_detection_error(
    execute: Callable[[CarrierMappingConfig, str, str], object],
    raw: str,
) -> None:
    mapping = config(
        "get_label",
        operation(
            error_detection={
                "error_code_path": "$.code",
                "error_message_path": "$.message",
            }
        ),
    )
    result = execute(mapping, "get_label", raw)
    assert isinstance(result, DetectionOutcome)
    assert result == DetectionOutcome(status=DetectionStatus.DETECTION_ERROR)
    assert json.loads(result.model_dump_json().encode())["status"] == "detection_error"


def test_cancellation_response_requires_explicit_boolean_cast() -> None:
    mapping = config(
        "cancel_shipment",
        operation(
            response_mapping=[
                field(
                    "$.cancelled",
                    "/cancelled",
                    transformers=[{"type": "cast", "target_type": "bool"}],
                ),
                field("$.refund", "/refund_status"),
                field("$.message", "/message"),
            ]
        ),
    )

    result = map_response(
        mapping,
        "cancel_shipment",
        '{"cancelled":"true","refund":"SUBMITTED","message":"accepted"}',
    )
    assert result == CancelShipmentResponse(
        cancelled=True,
        refund_status=RefundStatus.SUBMITTED,
        message="accepted",
    )

    with pytest.raises(ExecutionError) as exc_info:
        map_response(
            mapping,
            "cancel_shipment",
            '{"cancelled":"1","refund":"SUBMITTED","message":"accepted"}',
        )
    assert exc_info.value.code is ExecutionErrorCode.TRANSFORMER_FAILURE


@pytest.mark.parametrize(
    ("predicate", "raw", "status"),
    [
        ({"source": "$.ok", "operator": "eq", "value": True}, '{"ok":true}', "success"),
        ({"source": "$.ok", "operator": "ne", "value": False}, '{"ok":true}', "success"),
        (
            {"source": "$.state", "operator": "in", "value": ["ok", "ready"]},
            '{"state":"ready"}',
            "success",
        ),
        ({"source": "$.value", "operator": "exists"}, '{"value":null}', "success"),
        ({"source": "$.value", "operator": "not_exists"}, "{}", "success"),
        ({"source": "$.ok", "operator": "eq", "value": True}, '{"ok":1}', "detection_error"),
        ({"source": "$.ok", "operator": "eq", "value": True}, "{}", "detection_error"),
    ],
)
def test_detect_error_predicates_are_strict_and_presence_includes_null(
    predicate: dict[str, Any], raw: str, status: str
) -> None:
    mapping = config(
        "get_label",
        operation(error_detection={"success_expr": predicate}),
    )
    assert detect_error(mapping, "get_label", raw).status.value == status


def test_error_code_detection_rules_and_untrusted_diagnostics() -> None:
    mapping = config(
        "get_label",
        operation(
            error_detection={
                "error_code_path": "$.code",
                "error_message_path": "$.message",
            }
        ),
    )

    skipped = detect_error(
        config("get_label", operation()),
        "get_label",
        "{}",
    )
    assert skipped.status is DetectionStatus.SKIPPED
    assert detect_error(mapping, "get_label", "{}").status is DetectionStatus.SUCCESS
    assert detect_error(mapping, "get_label", '{"code":null}').status is DetectionStatus.SUCCESS

    failure = detect_error(mapping, "get_label", '{"code":0,"message":"carrier says no"}')
    assert failure.status is DetectionStatus.BUSINESS_FAILURE
    assert failure.error_code == 0
    assert failure.error_message == "carrier says no"
    assert (
        detect_error(mapping, "get_label", '{"code":""}').status is DetectionStatus.DETECTION_ERROR
    )
    assert (
        detect_error(mapping, "get_label", '{"code":false}').status
        is DetectionStatus.DETECTION_ERROR
    )
    assert (
        detect_error(mapping, "get_label", '{"code":"ERR","message":1}').status
        is DetectionStatus.DETECTION_ERROR
    )


def test_false_predicate_is_failure_with_missing_diagnostics_and_xml_is_supported() -> None:
    json_mapping = config(
        "get_label",
        operation(
            error_detection={
                "success_expr": {"source": "$.ok", "operator": "eq", "value": True},
                "error_code_path": "$.missing_code",
                "error_message_path": "$.missing_message",
            }
        ),
    )
    failure = detect_error(json_mapping, "get_label", '{"ok":false}')
    assert failure == DetectionOutcome(status=DetectionStatus.BUSINESS_FAILURE)

    xml_mapping = config(
        "track_parcel",
        operation(
            response_format="xml",
            error_detection={
                "success_expr": {
                    "source": "/response/status",
                    "operator": "eq",
                    "value": "OK",
                },
                "error_code_path": "/response/code",
            },
        ),
    )
    failure = detect_error(
        xml_mapping,
        "track_parcel",
        "<response><status>ERROR</status><code>E-1</code></response>",
    )
    assert failure.status is DetectionStatus.BUSINESS_FAILURE
    assert failure.error_code == "E-1"


def test_business_failure_gates_response_mapping() -> None:
    mapping = config(
        "get_label",
        operation(
            response_mapping=[
                field("$.label_url", "/label_url"),
                field("$.format", "/label_format"),
                field("$.tracking", "/tracking_number"),
            ],
            error_detection={
                "success_expr": {"source": "$.success", "operator": "eq", "value": True},
                "error_code_path": "$.code",
                "error_message_path": "$.message",
            },
        ),
    )

    result = map_response(
        mapping,
        "get_label",
        '{"success":false,"code":"ERR_901","message":"denied"}',
    )
    assert isinstance(result, DetectionOutcome)
    assert result.status is DetectionStatus.BUSINESS_FAILURE
    assert result.error_code == "ERR_901"


def test_missing_null_falsy_and_transformer_failures_follow_field_contract() -> None:
    mapping = config(
        "create_shipment",
        operation(
            response_mapping=[
                field("$.id", "/shipment_id"),
                field("$.missing", "/tracking_number", on_missing="omit"),
                field("$.status", "/status"),
                field("$.amount", "/total_charge/amount"),
                field("$.currency", "/total_charge/currency"),
                field("$.nullable", "/label_url", on_null="omit"),
            ]
        ),
    )
    result = map_response(
        mapping,
        "create_shipment",
        '{"id":"shp","status":"created","amount":0,"currency":"USD","nullable":null}',
    )
    assert isinstance(result, CreateShipmentResponse)
    assert result.total_charge.amount == 0
    assert result.tracking_number is None
    assert result.label_url is None

    failing = config(
        "cancel_shipment",
        operation(
            response_mapping=[
                field(
                    "$.cancelled",
                    "/cancelled",
                    transformers=[{"type": "cast", "target_type": "bool"}],
                    on_missing="omit",
                ),
                field("$.refund", "/refund_status"),
                field("$.message", "/message"),
            ]
        ),
    )
    with pytest.raises(ExecutionError) as exc_info:
        map_response(failing, "cancel_shipment", '{"refund":"REJECTED","message":"no"}')
    assert exc_info.value.code is ExecutionErrorCode.TRANSFORMER_FAILURE


def test_public_boundaries_reject_wrong_types_carrier_and_mutated_models() -> None:
    mapping = config("create_shipment", operation())
    request = shipment_request()

    with pytest.raises(ExecutionError) as exc_info:
        map_request(mapping, "get_label", request)
    assert exc_info.value.code is ExecutionErrorCode.INVALID_OPERATION

    with pytest.raises(ExecutionError) as exc_info:
        map_request(
            mapping,
            "create_shipment",
            CancelShipmentRequest(
                request_id="req",
                carrier_code="TEST",
                idempotency_key="idem",
                shipment_id="shp",
            ),
        )
    assert exc_info.value.code is ExecutionErrorCode.INVALID_REQUEST

    wrong_carrier = request.model_copy(update={"carrier_code": "OTHER"})
    with pytest.raises(ExecutionError) as exc_info:
        map_request(mapping, "create_shipment", wrong_carrier)
    assert exc_info.value.code is ExecutionErrorCode.INVALID_REQUEST

    request.parcels[0].weight = -1
    with pytest.raises(ExecutionError) as exc_info:
        map_request(mapping, "create_shipment", request)
    assert exc_info.value.code is ExecutionErrorCode.INVALID_REQUEST

    with pytest.raises(ExecutionError) as exc_info:
        map_response(mapping, "create_shipment", b"{}")  # type: ignore[arg-type]
    assert exc_info.value.code is ExecutionErrorCode.INVALID_INPUT


def test_unchecked_configuration_is_revalidated_at_every_boundary() -> None:
    unchecked = CarrierMappingConfig.model_construct(
        carrier_code="TEST",
        base_url="contains secret-token",
        auth={"type": "bearer", "credential": "plaintext-secret"},
        operations={},
    )
    for call in (
        lambda: map_request(unchecked, "create_shipment", shipment_request()),
        lambda: map_response(unchecked, "create_shipment", "{}"),
        lambda: detect_error(unchecked, "create_shipment", "{}"),
    ):
        with pytest.raises(ConfigurationError) as exc_info:
            call()
        assert "secret" not in str(exc_info.value)


def test_response_parser_enforces_size_depth_nodes_and_sanitized_failures() -> None:
    mapping = config("get_label", operation())
    with pytest.raises(ExecutionError) as exc_info:
        map_response(mapping, "get_label", "x" * (MAX_RAW_RESPONSE_BYTES + 1))
    assert exc_info.value.code is ExecutionErrorCode.RESOURCE_LIMIT

    with pytest.raises(ExecutionError) as exc_info:
        map_response(mapping, "get_label", "[" * 41 + "]" * 41)
    assert exc_info.value.code is ExecutionErrorCode.RESOURCE_LIMIT

    too_many_nodes = json.dumps([None] * MAX_PARSED_NODES)
    with pytest.raises(ExecutionError) as exc_info:
        map_response(mapping, "get_label", too_many_nodes)
    assert exc_info.value.code is ExecutionErrorCode.RESOURCE_LIMIT

    sensitive = "token=do-not-disclose"
    with pytest.raises(ExecutionError) as exc_info:
        map_response(mapping, "get_label", "{" + sensitive)
    assert sensitive not in str(exc_info.value)
    assert exc_info.value.__cause__ is None

    with pytest.raises(ExecutionError) as exc_info:
        map_response(mapping, "get_label", '{"value":1,"value":2}')
    assert exc_info.value.code is ExecutionErrorCode.PARSING_FAILURE

    xml_mapping = config(
        "track_parcel",
        operation(response_format="xml"),
    )
    with pytest.raises(ExecutionError) as exc_info:
        map_response(xml_mapping, "track_parcel", "<!DOCTYPE root><root/>")
    assert exc_info.value.code is ExecutionErrorCode.PARSING_FAILURE


def test_request_representation_and_incremental_output_growth_are_bounded() -> None:
    request = shipment_request()
    request.reference_id = "x" * (2 * 1024 * 1024)
    with pytest.raises(ExecutionError) as exc_info:
        map_request(config("create_shipment", operation()), "create_shipment", request)
    assert exc_info.value.code is ExecutionErrorCode.RESOURCE_LIMIT

    mapping = config(
        "get_label",
        operation(
            response_mapping=[
                field("$.value", "/label_base64"),
                field("$.value", "/tracking_number"),
                field("$.format", "/label_format"),
            ]
        ),
    )
    raw = json.dumps({"value": "x" * 1_100_000, "format": "PDF"})
    with pytest.raises(ExecutionError) as exc_info:
        map_response(mapping, "get_label", raw)
    assert exc_info.value.code is ExecutionErrorCode.RESOURCE_LIMIT


def test_cumulative_evaluation_budget_stops_large_collection_mapping() -> None:
    item_rules = [
        {
            "type": "field",
            "value": "x",
            "target": f"/field_{index}",
            "transformers": [{"type": "upper"}] * 10,
        }
        for index in range(100)
    ]
    mapping = config(
        "create_shipment",
        operation(
            request_mapping=[
                {
                    "type": "collection",
                    "source": "$.parcels",
                    "target": "/packages",
                    "item_mapping": item_rules,
                }
            ]
        ),
    )

    with pytest.raises(ExecutionError) as exc_info:
        map_request(mapping, "create_shipment", shipment_request(parcel_count=1_000))
    assert exc_info.value.code is ExecutionErrorCode.RESOURCE_LIMIT


def test_required_collection_item_failure_aborts_the_whole_mapping() -> None:
    mapping = config(
        "track_parcel",
        operation(
            response_mapping=[
                field("$.tracking", "/tracking_number"),
                field("$.status", "/canonical_status"),
                {
                    "type": "collection",
                    "source": "$.events",
                    "target": "/events",
                    "item_mapping": [
                        field("$.time", "/timestamp"),
                        field("$.status", "/raw_status"),
                    ],
                },
            ]
        ),
    )
    raw = json.dumps(
        {
            "tracking": "trk",
            "status": "IN_TRANSIT",
            "events": [
                {"time": "2026-12-25T00:00:00Z", "status": "first"},
                {"time": "2026-12-25T01:00:00Z"},
            ],
        }
    )
    with pytest.raises(ExecutionError) as exc_info:
        map_response(mapping, "track_parcel", raw)
    assert exc_info.value.code is ExecutionErrorCode.POLICY_FAILURE


def test_invalid_response_never_returns_partial_canonical_data() -> None:
    mapping = config(
        "create_shipment",
        operation(response_mapping=[field("$.id", "/shipment_id")]),
    )
    with pytest.raises(ExecutionError) as exc_info:
        map_response(mapping, "create_shipment", '{"id":"shp-1"}')
    assert exc_info.value.code is ExecutionErrorCode.CANONICAL_VALIDATION
    assert "shp-1" not in str(exc_info.value)


def test_canonical_models_still_reject_invalid_direct_construction() -> None:
    with pytest.raises(ValidationError):
        CancelShipmentRequest.model_validate(
            {
                "request_id": "req",
                "carrier_code": "TEST",
                "idempotency_key": "idem",
            }
        )


def test_response_root_string_is_data_and_depth_counts_containers() -> None:
    mapping = config(
        "get_label",
        operation(
            error_detection={"success_expr": {"source": "$", "operator": "eq", "value": "true"}}
        ),
    )
    assert detect_error(mapping, "get_label", '"true"').status is DetectionStatus.SUCCESS
    raw = "[" * 40 + "0" + "]" * 40
    assert map_response(mapping, "get_label", raw) == DetectionOutcome(
        status=DetectionStatus.DETECTION_ERROR
    )


def test_diagnostics_stay_out_of_display() -> None:
    mapping = config(
        "get_label",
        operation(error_detection={"error_code_path": "$.code", "error_message_path": "$.message"}),
    )
    result = detect_error(mapping, "get_label", '{"code":"secret","message":"private"}')
    assert result.error_message == "private"
    for display in (str(result), repr(result)):
        assert "secret" not in display and "private" not in display


def test_collection_output_charged_once_including_escaped_keys() -> None:
    rule = {"type": "field", "target": "/v", "value": "x" * 1100}
    collection = {
        "type": "collection",
        "source": "$.parcels",
        "target": "/items",
        "item_mapping": [rule],
    }
    request = shipment_request(parcel_count=1000)
    mapping = config("create_shipment", operation(request_mapping=[collection]))
    assert (
        map_request(mapping, "create_shipment", request)["items"] == [{"v": rule["value"]}] * 1000
    )
    rule["target"] = "/" + "\x01" * 200
    with pytest.raises(ExecutionError) as failure:
        map_request(
            config("create_shipment", operation(request_mapping=[collection])),
            "create_shipment",
            request,
        )
    assert failure.value.code is ExecutionErrorCode.RESOURCE_LIMIT


def test_xml_cancel_and_label_predicate_gate() -> None:
    mapping = config(
        "cancel_shipment",
        operation(
            response_format="xml",
            response_mapping=[
                field(
                    "/r/ok", "/cancelled", transformers=[{"type": "cast", "target_type": "bool"}]
                ),
                field("/r/status", "/refund_status"),
                field("/r/message", "/message"),
            ],
        ),
    )
    raw = "<r><ok>false</ok><status>REJECTED</status><message>denied</message></r>"
    result = map_response(mapping, "cancel_shipment", raw)
    assert isinstance(result, CancelShipmentResponse) and result.cancelled is False
    label = config(
        "get_label",
        operation(
            error_detection={"success_expr": {"source": "$.url", "operator": "ne", "value": ""}},
            response_mapping=[field("$.url", "/label_url")],
        ),
    )
    assert map_response(label, "get_label", '{"url":""}') == DetectionOutcome(
        status=DetectionStatus.BUSINESS_FAILURE
    )
    assert map_response(label, "get_label", "{}") == DetectionOutcome(
        status=DetectionStatus.DETECTION_ERROR
    )


def test_collection_limit_is_a_resource_failure() -> None:
    mapping = config(
        "track_parcel",
        operation(
            response_mapping=[
                {
                    "type": "collection",
                    "target": "/events",
                    "source": "$.events",
                    "item_mapping": [],
                }
            ]
        ),
    )
    with pytest.raises(ExecutionError) as failure:
        map_response(mapping, "track_parcel", json.dumps({"events": [{}] * 1001}))
    assert failure.value.code is ExecutionErrorCode.RESOURCE_LIMIT


def test_structured_literals_defaults_and_falsy_values_are_isolated() -> None:
    rules = [
        {
            "type": "field",
            "target": f"/data/{index}",
            "value": value,
            "transformers": [{"type": "default", "value": "fallback"}],
        }
        for index, value in enumerate([False, 0, "", [], {"a": [1]}])
    ]
    rules.extend(
        [
            field(
                "$.customs.description",
                "/fallback",
                transformers=[{"type": "default", "value": "abc"}, {"type": "upper"}],
            ),
            {"type": "field", "target": "/nullable", "value": None},
        ]
    )
    mapping = config("create_shipment", operation(request_mapping=rules))
    request = shipment_request()
    result = map_request(mapping, "create_shipment", request)
    assert result == {
        "data": {"0": False, "1": 0, "2": "", "3": [], "4": {"a": [1]}},
        "fallback": "ABC",
        "nullable": None,
    }
    result["data"]["4"]["a"].append(2)
    assert map_request(mapping, "create_shipment", request)["data"]["4"] == {"a": [1]}
