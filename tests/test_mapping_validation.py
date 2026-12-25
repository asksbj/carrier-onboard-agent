import json
from typing import Any

import pytest
from pydantic import ValidationError

from carrier_onboard.canonical import TrackingEvent
from carrier_onboard.mapping import (
    CarrierMappingConfig,
    ConfigurationError,
    ConfigurationErrorCode,
    load_config,
    validate_config,
)
from carrier_onboard.mapping.models import MAX_PARSED_NODES, MAX_RAW_JSON_BYTES, DefaultTransformer


def field_rule(source: str, target: str, **overrides: Any) -> dict[str, Any]:
    rule: dict[str, Any] = {"type": "field", "source": source, "target": target}
    rule.update(overrides)
    return rule


def operation(
    *,
    path_template: str,
    request_mapping: list[dict[str, Any]],
    response_mapping: list[dict[str, Any]],
    response_format: str = "json",
    error_detection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "method": "POST",
        "path_template": path_template,
        "content_type": "application/json",
        "response_format": response_format,
        "headers": {},
        "request_mapping": request_mapping,
        "response_mapping": response_mapping,
    }
    if error_detection is not None:
        result["error_detection"] = error_detection
    return result


def valid_config() -> dict[str, Any]:
    return {
        "carrier_code": "semantic-demo",
        "base_url": "https://sandbox.carrier.example",
        "auth": {"type": "bearer", "credential": "env:CARRIER_TOKEN"},
        "operations": {
            "create_shipment": operation(
                path_template="/shipments/{reference_id}",
                request_mapping=[field_rule("$.reference_id", "/reference")],
                response_mapping=[field_rule("$.id", "/shipment_id")],
            ),
            "get_label": operation(
                path_template="/shipments/{shipment_id}/label",
                request_mapping=[field_rule("$.shipment_id", "/shipment_id")],
                response_mapping=[field_rule("$.url", "/label_url")],
            ),
            "track_parcel": operation(
                path_template="/tracking/{tracking_number}",
                request_mapping=[field_rule("$.tracking_number", "/tracking_number")],
                response_mapping=[field_rule("$.tracking_number", "/tracking_number")],
            ),
            "cancel_shipment": operation(
                path_template="/shipments/{shipment_id}/cancel",
                request_mapping=[field_rule("$.shipment_id", "/shipment_id")],
                response_mapping=[field_rule("$.cancelled", "/cancelled")],
            ),
        },
    }


def assert_semantic_error(payload: dict[str, Any]) -> ConfigurationError:
    model = CarrierMappingConfig.model_validate(payload)
    with pytest.raises(ConfigurationError) as exc_info:
        validate_config(model)
    assert exc_info.value.code is ConfigurationErrorCode.INVALID_CONFIG
    return exc_info.value


def test_validate_and_load_config_apply_full_semantics_for_all_operations() -> None:
    structural = CarrierMappingConfig.model_validate(valid_config())

    validated = validate_config(structural)
    loaded = load_config(json.dumps(valid_config()))

    assert validated == structural
    assert validated is not structural
    assert loaded == structural
    assert set(validated.operations) == {
        "create_shipment",
        "get_label",
        "track_parcel",
        "cancel_shipment",
    }


def test_structural_validation_remains_independent_from_semantics() -> None:
    payload = valid_config()
    create = payload["operations"]["create_shipment"]
    create["path_template"] = "/shipments/{unknown_field}"

    structural = CarrierMappingConfig.model_validate(payload)
    assert structural.operations["create_shipment"].path_template.endswith("{unknown_field}")
    with pytest.raises(ConfigurationError):
        validate_config(structural)
    with pytest.raises(ConfigurationError):
        load_config(json.dumps(payload))


def test_structurally_accepted_wildcard_path_is_rejected_semantically() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"][0]["source"] = "$.parcels[*]"

    structural = CarrierMappingConfig.model_validate(payload)
    assert structural.operations["create_shipment"].request_mapping[0].source == "$.parcels[*]"
    with pytest.raises(ConfigurationError):
        validate_config(structural)


@pytest.mark.parametrize(
    ("operation_name", "source"),
    [
        ("create_shipment", "$.shipment_id"),
        ("get_label", "$.tracking_number"),
        ("track_parcel", "$.shipment_id"),
        ("cancel_shipment", "$.reference_id"),
    ],
)
def test_request_sources_are_scoped_to_each_canonical_operation(
    operation_name: str, source: str
) -> None:
    payload = valid_config()
    payload["operations"][operation_name]["request_mapping"][0]["source"] = source
    assert_semantic_error(payload)


@pytest.mark.parametrize(
    ("operation_name", "target"),
    [
        ("create_shipment", "/cancelled"),
        ("get_label", "/shipment_id"),
        ("track_parcel", "/refund_status"),
        ("cancel_shipment", "/label_url"),
    ],
)
def test_response_targets_are_scoped_to_each_canonical_operation(
    operation_name: str, target: str
) -> None:
    payload = valid_config()
    payload["operations"][operation_name]["response_mapping"][0]["target"] = target
    assert_semantic_error(payload)


def test_http_placeholders_use_top_level_canonical_request_fields() -> None:
    payload = valid_config()
    payload["operations"]["get_label"]["path_template"] = "/labels/{tracking_number}"
    assert_semantic_error(payload)


def test_request_collection_and_item_paths_use_canonical_item_scope() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        {
            "type": "collection",
            "source": "$.parcels",
            "target": "/packages",
            "item_mapping": [field_rule("$.weight", "/weight")],
        }
    ]
    validate_config(CarrierMappingConfig.model_validate(payload))

    payload["operations"]["create_shipment"]["request_mapping"][0]["item_mapping"][0]["source"] = (
        "$.reference_id"
    )
    assert_semantic_error(payload)


def test_collection_source_and_response_target_must_be_canonical_arrays() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        {
            "type": "collection",
            "source": "$.reference_id",
            "target": "/packages",
            "item_mapping": [],
        }
    ]
    assert_semantic_error(payload)

    payload = valid_config()
    payload["operations"]["track_parcel"]["response_mapping"] = [
        {
            "type": "collection",
            "source": "$.events",
            "target": "/tracking_number",
            "item_mapping": [],
        }
    ]
    assert_semantic_error(payload)


def test_response_collection_item_targets_use_canonical_item_scope() -> None:
    payload = valid_config()
    payload["operations"]["track_parcel"]["response_mapping"] = [
        {
            "type": "collection",
            "source": "$.events",
            "target": "/events",
            "item_mapping": [field_rule("$.time", "/timestamp")],
        }
    ]
    validate_config(CarrierMappingConfig.model_validate(payload))

    payload["operations"]["track_parcel"]["response_mapping"][0]["item_mapping"][0]["target"] = (
        "/tracking_number"
    )
    assert_semantic_error(payload)


@pytest.mark.parametrize(
    "targets",
    [
        ("/address", "/address"),
        ("/address", "/address/city"),
        ("/a~1b", "/a~1b/value"),
    ],
)
def test_duplicate_and_ancestor_targets_conflict_after_pointer_decoding(
    targets: tuple[str, str],
) -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        field_rule("$.reference_id", targets[0]),
        field_rule("$.service_level", targets[1]),
    ]
    assert_semantic_error(payload)


def test_sibling_targets_and_separate_mapping_scopes_do_not_conflict() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        field_rule("$.reference_id", "/address/city"),
        field_rule("$.service_level", "/address/postal_code"),
    ]
    payload["operations"]["create_shipment"]["response_mapping"] = [
        field_rule("$.id", "/shipment_id")
    ]
    validate_config(CarrierMappingConfig.model_validate(payload))


def test_item_mapping_target_conflicts_are_scoped_independently() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        {
            "type": "collection",
            "source": "$.parcels",
            "target": "/parcels",
            "item_mapping": [
                field_rule("$.weight", "/value"),
                field_rule("$.weight_unit", "/value/unit"),
            ],
        }
    ]
    assert_semantic_error(payload)


def test_dynamic_unit_sources_use_owning_rule_context_and_dimension() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        {
            "type": "collection",
            "source": "$.parcels",
            "target": "/packages",
            "item_mapping": [
                field_rule(
                    "$.weight",
                    "/weight",
                    transformers=[
                        {
                            "type": "unit_convert",
                            "from_unit": {"source": "$.weight_unit"},
                            "to_unit": "oz",
                        }
                    ],
                )
            ],
        }
    ]
    validate_config(CarrierMappingConfig.model_validate(payload))

    transformer = payload["operations"]["create_shipment"]["request_mapping"][0]["item_mapping"][0][
        "transformers"
    ][0]
    transformer["from_unit"]["source"] = "$.dim_unit"
    assert_semantic_error(payload)


@pytest.mark.parametrize(
    "transformers",
    [
        [{"type": "cast", "target_type": "int"}, {"type": "upper"}],
        [
            {"type": "cast", "target_type": "bool"},
            {"type": "unit_convert", "from_unit": {"value": "kg"}, "to_unit": "g"},
        ],
        [{"type": "upper"}],
    ],
)
def test_statically_incompatible_transformer_pipelines_are_rejected(
    transformers: list[dict[str, Any]],
) -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        {"type": "field", "value": True, "target": "/value", "transformers": transformers}
    ]
    assert_semantic_error(payload)


def test_cast_int_followed_by_upper_is_rejected_from_known_string_source() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        field_rule(
            "$.reference_id",
            "/value",
            transformers=[{"type": "cast", "target_type": "int"}, {"type": "upper"}],
        )
    ]
    assert_semantic_error(payload)


def test_fixed_unit_conversion_rejects_cross_dimension_parameters() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        {
            "type": "field",
            "value": 1.0,
            "target": "/length",
            "transformers": [
                {
                    "type": "unit_convert",
                    "from_unit": {"value": "kg"},
                    "to_unit": "cm",
                }
            ],
        }
    ]
    assert_semantic_error(payload)


def test_known_incompatible_cast_literal_is_rejected() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        {
            "type": "field",
            "value": "not-an-int",
            "target": "/value",
            "transformers": [{"type": "cast", "target_type": "int"}],
        }
    ]
    assert_semantic_error(payload)


def test_default_is_conditional_and_enum_map_alternatives_are_tracked() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        {
            "type": "field",
            "value": None,
            "target": "/value",
            "transformers": [{"type": "default", "value": "fallback"}, {"type": "upper"}],
        }
    ]
    validate_config(CarrierMappingConfig.model_validate(payload))

    payload["operations"]["create_shipment"]["request_mapping"] = [
        {
            "type": "field",
            "source": "$.service_level",
            "target": "/value",
            "transformers": [
                {
                    "type": "enum_map",
                    "mappings": [{"from": "EXPRESS", "to": "fast"}, {"from": "SLOW", "to": 1}],
                },
                {"type": "upper"},
            ],
        }
    ]
    assert_semantic_error(payload)

    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        field_rule(
            "$.shipper.state",
            "/state",
            transformers=[{"type": "default", "value": 0}, {"type": "upper"}],
        )
    ]
    assert_semantic_error(payload)


@pytest.mark.parametrize("literal", [" 1.5", "1.5 ", "NaN", "Infinity"])
def test_known_float_cast_literals_follow_exact_numeric_syntax(literal: str) -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        {
            "type": "field",
            "value": literal,
            "target": "/value",
            "transformers": [{"type": "cast", "target_type": "float"}],
        }
    ]
    assert_semantic_error(payload)


@pytest.mark.parametrize(
    ("target_type", "boundary", "over_limit"),
    [
        ("int", "1" * 512, "1" * 513),
        ("float", "0." + "0" * 510, "0." + "0" * 511),
    ],
)
def test_static_cast_validation_matches_runtime_numeric_string_limit(
    target_type: str, boundary: str, over_limit: str
) -> None:
    payload = valid_config()
    field = {
        "type": "field",
        "value": boundary,
        "target": "/value",
        "transformers": [{"type": "cast", "target_type": target_type}],
    }
    payload["operations"]["create_shipment"]["request_mapping"] = [field]
    validate_config(CarrierMappingConfig.model_validate(payload))

    field["value"] = over_limit
    assert_semantic_error(payload)


def test_known_valid_cast_and_date_literals_are_accepted() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        {
            "type": "field",
            "value": "1.5e2",
            "target": "/number",
            "transformers": [{"type": "cast", "target_type": "float"}],
        },
        {
            "type": "field",
            "value": 1_700_000_000,
            "target": "/time",
            "transformers": [
                {
                    "type": "date_format",
                    "input_format": "unix_s",
                    "output_format": "iso8601",
                }
            ],
        },
    ]
    validate_config(CarrierMappingConfig.model_validate(payload))


def test_date_format_input_type_is_checked_when_known() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        field_rule(
            "$.reference_id",
            "/time",
            transformers=[
                {
                    "type": "date_format",
                    "input_format": "unix_s",
                    "output_format": "iso8601",
                }
            ],
        )
    ]
    assert_semantic_error(payload)


def test_unknown_external_json_types_are_not_over_rejected() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["response_mapping"] = [
        field_rule(
            "$.carrier_value",
            "/status",
            transformers=[{"type": "cast", "target_type": "str"}, {"type": "upper"}],
        )
    ]
    validate_config(CarrierMappingConfig.model_validate(payload))


def test_canonical_json_representation_types_drive_static_analysis() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        field_rule(
            "$.customs.declared_value.amount",
            "/declared_amount",
            transformers=[{"type": "upper"}],
        ),
        field_rule("$.parcels[0].weight_unit", "/unit", transformers=[{"type": "upper"}]),
    ]
    validate_config(CarrierMappingConfig.model_validate(payload))

    payload["operations"]["create_shipment"]["request_mapping"][0] = field_rule(
        "$.parcels[0].weight", "/weight", transformers=[{"type": "upper"}]
    )
    assert_semantic_error(payload)


def test_known_xml_scalar_type_must_match_canonical_response_target() -> None:
    payload = valid_config()
    payload["operations"]["cancel_shipment"] = operation(
        path_template="/shipments/{shipment_id}/cancel",
        request_mapping=[field_rule("$.shipment_id", "/shipment_id")],
        response_format="xml",
        response_mapping=[field_rule("/response/cancelled", "/cancelled")],
    )
    assert_semantic_error(payload)

    payload["operations"]["cancel_shipment"]["response_mapping"][0]["transformers"] = [
        {"type": "cast", "target_type": "bool"}
    ]
    validate_config(CarrierMappingConfig.model_validate(payload))


def test_xml_response_and_error_paths_use_document_and_item_scopes() -> None:
    payload = valid_config()
    payload["operations"]["track_parcel"] = operation(
        path_template="/tracking/{tracking_number}",
        request_mapping=[field_rule("$.tracking_number", "/tracking_number")],
        response_format="xml",
        response_mapping=[
            {
                "type": "collection",
                "source": "/response/events/event",
                "target": "/events",
                "item_mapping": [field_rule("./timestamp", "/timestamp")],
            }
        ],
        error_detection={
            "success_expr": {"source": "/response/success", "operator": "eq", "value": "true"},
            "error_code_path": "/response/error/@code",
        },
    )
    validate_config(CarrierMappingConfig.model_validate(payload))

    payload["operations"]["track_parcel"]["response_mapping"][0]["item_mapping"][0]["source"] = (
        "/response/timestamp"
    )
    assert_semantic_error(payload)


def test_xml_collection_sources_reject_attributes_at_both_public_boundaries() -> None:
    payload = valid_config()
    payload["operations"]["track_parcel"] = operation(
        path_template="/tracking/{tracking_number}",
        request_mapping=[field_rule("$.tracking_number", "/tracking_number")],
        response_format="xml",
        response_mapping=[
            {
                "type": "collection",
                "source": "/response/events/event/@id",
                "target": "/events",
                "item_mapping": [],
            }
        ],
    )
    assert_semantic_error(payload)
    with pytest.raises(ConfigurationError):
        load_config(json.dumps(payload))


def test_xml_attributes_remain_valid_for_fields_and_error_detection() -> None:
    payload = valid_config()
    payload["operations"]["track_parcel"] = operation(
        path_template="/tracking/{tracking_number}",
        request_mapping=[field_rule("$.tracking_number", "/tracking_number")],
        response_format="xml",
        response_mapping=[field_rule("/response/@tracking_number", "/tracking_number")],
        error_detection={"error_code_path": "/response/error/@code"},
    )
    validate_config(CarrierMappingConfig.model_validate(payload))


@pytest.mark.parametrize(
    "field",
    [
        {
            "type": "field",
            "value": 1.5,
            "target": "/time",
            "transformers": [
                {
                    "type": "date_format",
                    "input_format": "unix_s",
                    "output_format": "iso8601",
                }
            ],
        },
        {
            "type": "field",
            "value": "1.5",
            "target": "/time",
            "transformers": [
                {"type": "cast", "target_type": "float"},
                {
                    "type": "date_format",
                    "input_format": "unix_ms",
                    "output_format": "iso8601",
                },
            ],
        },
    ],
)
def test_epoch_date_formats_reject_statically_known_float_inputs(field: dict[str, Any]) -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [field]
    assert_semantic_error(payload)


def test_epoch_date_formats_allow_unknown_external_runtime_types() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["response_mapping"] = [
        field_rule(
            "$.unknown_epoch",
            "/status",
            transformers=[
                {
                    "type": "date_format",
                    "input_format": "unix_s",
                    "output_format": "iso8601",
                }
            ],
        )
    ]
    validate_config(CarrierMappingConfig.model_validate(payload))


def test_default_fallback_is_not_added_for_guaranteed_nonnull_canonical_source() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        field_rule(
            "$.reference_id",
            "/reference",
            transformers=[{"type": "default", "value": 0}, {"type": "upper"}],
        )
    ]
    validate_config(CarrierMappingConfig.model_validate(payload))

    payload["operations"]["create_shipment"]["request_mapping"] = [
        field_rule(
            "$.parcels[0].weight_unit",
            "/unit",
            transformers=[{"type": "default", "value": 0}, {"type": "upper"}],
        )
    ]
    validate_config(CarrierMappingConfig.model_validate(payload))


@pytest.mark.parametrize(
    "source",
    [
        "$.shipper.state",
        "$.customs.description",
        "$.parcels[1].weight_unit",
    ],
)
def test_default_fallback_is_tracked_for_nullable_or_potentially_missing_sources(
    source: str,
) -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        field_rule(
            source,
            "/value",
            transformers=[{"type": "default", "value": 0}, {"type": "upper"}],
        )
    ]
    assert_semantic_error(payload)


def test_default_fallback_is_tracked_for_unknown_external_source() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["response_mapping"] = [
        field_rule(
            "$.unknown",
            "/status",
            transformers=[{"type": "default", "value": 0}, {"type": "upper"}],
        )
    ]
    assert_semantic_error(payload)


def test_decimal_response_target_accepts_float_cast_output() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["response_mapping"] = [
        field_rule(
            "$.amount",
            "/total_charge/amount",
            transformers=[{"type": "cast", "target_type": "float"}],
        )
    ]
    validate_config(CarrierMappingConfig.model_validate(payload))


def test_strict_boolean_response_target_still_rejects_integer_output() -> None:
    payload = valid_config()
    payload["operations"]["cancel_shipment"]["response_mapping"] = [
        field_rule(
            "$.cancelled",
            "/cancelled",
            transformers=[{"type": "cast", "target_type": "int"}],
        )
    ]
    assert_semantic_error(payload)


@pytest.mark.parametrize("target_type", ["int", "float"])
def test_tracking_timestamp_target_rejects_numeric_transformer_output(
    target_type: str,
) -> None:
    payload = valid_config()
    payload["operations"]["track_parcel"]["response_mapping"] = [
        {
            "type": "collection",
            "source": "$.events",
            "target": "/events",
            "item_mapping": [
                {
                    "type": "field",
                    "value": "1700000000",
                    "target": "/timestamp",
                    "transformers": [{"type": "cast", "target_type": target_type}],
                },
                {"type": "field", "value": "accepted", "target": "/raw_status"},
            ],
        }
    ]
    assert_semantic_error(payload)


def test_tracking_timestamp_target_accepts_iso8601_string_output() -> None:
    payload = valid_config()
    payload["operations"]["track_parcel"]["response_mapping"] = [
        {
            "type": "collection",
            "source": "$.events",
            "target": "/events",
            "item_mapping": [
                {
                    "type": "field",
                    "value": "2026-01-02T03:04:05Z",
                    "target": "/timestamp",
                },
                {"type": "field", "value": "accepted", "target": "/raw_status"},
            ],
        }
    ]
    validate_config(CarrierMappingConfig.model_validate(payload))


@pytest.mark.parametrize("timestamp", [1_700_000_000, 1_700_000_000.5, "1700000000"])
def test_canonical_tracking_timestamp_rejects_numeric_inputs(timestamp: object) -> None:
    with pytest.raises(ValidationError):
        TrackingEvent.model_validate({"timestamp": timestamp, "raw_status": "accepted"})


def test_canonical_tracking_timestamp_accepts_timezone_aware_iso8601() -> None:
    event = TrackingEvent.model_validate(
        {"timestamp": "2026-01-02T03:04:05Z", "raw_status": "accepted"}
    )
    assert event.timestamp.isoformat() == "2026-01-02T03:04:05+00:00"


def test_error_detection_paths_follow_explicit_response_format() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["error_detection"] = {
        "success_expr": {"source": "/response/success", "operator": "exists"}
    }
    assert_semantic_error(payload)


def test_validate_config_defensively_revalidates_mutated_and_constructed_models() -> None:
    original = CarrierMappingConfig.model_validate(valid_config())
    original.operations["create_shipment"].path_template = "/shipments/{unknown}"
    with pytest.raises(ConfigurationError):
        validate_config(original)

    unchecked = CarrierMappingConfig.model_construct(
        carrier_code="",
        base_url="not-a-url",
        auth=original.auth,
        operations={},
    )
    with pytest.raises(ConfigurationError):
        validate_config(unchecked)


def test_validate_config_snapshot_is_independent_and_preserves_explicit_null() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        {"type": "field", "value": None, "target": "/literal"}
    ]
    original = CarrierMappingConfig.model_validate(payload)

    snapshot = validate_config(original)
    snapshot_rule = snapshot.operations["create_shipment"].request_mapping[0]

    assert snapshot is not original
    assert "value" in snapshot_rule.model_fields_set
    assert snapshot_rule.value is None  # type: ignore[union-attr]
    snapshot.carrier_code = "changed"
    assert original.carrier_code == "semantic-demo"


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), -float("inf")])
@pytest.mark.parametrize("location", ["literal", "default"])
def test_validate_config_rejects_mutated_nonfinite_values_before_serialization(
    invalid: float, location: str
) -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        {
            "type": "field",
            "value": None,
            "target": "/value",
            "transformers": [{"type": "default", "value": "fallback"}],
        }
    ]
    config = CarrierMappingConfig.model_validate(payload)
    rule = config.operations["create_shipment"].request_mapping[0]
    if location == "literal":
        rule.value = invalid  # type: ignore[union-attr]
    else:
        transformer = rule.transformers[0]  # type: ignore[union-attr]
        assert isinstance(transformer, DefaultTransformer)
        transformer.value = invalid

    with pytest.raises(ConfigurationError) as exc_info:
        validate_config(config)
    assert exc_info.value.code is ConfigurationErrorCode.INVALID_CONFIG
    assert "nan" not in str(exc_info.value).lower()
    assert "inf" not in str(exc_info.value).lower()


def test_validate_config_snapshot_preserves_serialization_aliases() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        {
            "type": "field",
            "value": "EXPRESS",
            "target": "/service",
            "transformers": [
                {
                    "type": "enum_map",
                    "mappings": [{"from": "EXPRESS", "to": "express"}],
                }
            ],
        }
    ]

    snapshot = validate_config(CarrierMappingConfig.model_validate(payload))
    serialized = snapshot.model_dump_json(by_alias=True)

    assert '"from":"EXPRESS"' in serialized
    assert '"from_"' not in serialized


def test_programmatic_validation_reapplies_structural_resource_limits() -> None:
    config = CarrierMappingConfig.model_validate(valid_config())
    rule = config.operations["create_shipment"].request_mapping[0]
    config.operations["create_shipment"].request_mapping = [rule] * 201

    with pytest.raises(ConfigurationError) as exc_info:
        validate_config(config)
    assert exc_info.value.code is ConfigurationErrorCode.INVALID_CONFIG


def test_programmatic_validation_reapplies_size_depth_and_node_limits() -> None:
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"] = [
        {
            "type": "field",
            "value": None,
            "target": "/value",
            "transformers": [{"type": "default", "value": "fallback"}],
        }
    ]
    config = CarrierMappingConfig.model_validate(payload)
    rule = config.operations["create_shipment"].request_mapping[0]
    transformer = rule.transformers[0]  # type: ignore[union-attr]
    assert isinstance(transformer, DefaultTransformer)

    transformer.value = "x" * (MAX_RAW_JSON_BYTES + 1)
    with pytest.raises(ConfigurationError) as exc_info:
        validate_config(config)
    assert exc_info.value.code is ConfigurationErrorCode.RESOURCE_LIMIT

    nested: list[Any] = []
    for _ in range(41):
        nested = [nested]
    transformer.value = nested
    with pytest.raises(ConfigurationError) as exc_info:
        validate_config(config)
    assert exc_info.value.code is ConfigurationErrorCode.RESOURCE_LIMIT

    transformer.value = [0] * MAX_PARSED_NODES
    with pytest.raises(ConfigurationError) as exc_info:
        validate_config(config)
    assert exc_info.value.code is ConfigurationErrorCode.RESOURCE_LIMIT


def test_semantic_configuration_failures_are_sanitized() -> None:
    marker = "SUPER_SECRET_SEMANTIC_MARKER"
    payload = valid_config()
    payload["operations"]["create_shipment"]["request_mapping"][0]["source"] = f"$.{marker}"

    error = assert_semantic_error(payload)
    assert marker not in str(error)
    assert len(str(error)) <= 200

    with pytest.raises(ConfigurationError) as exc_info:
        load_config(json.dumps(payload))
    assert marker not in str(exc_info.value)
    assert len(str(exc_info.value)) <= 200
