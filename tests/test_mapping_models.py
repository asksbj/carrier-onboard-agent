import json
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

import carrier_onboard.mapping as mapping
from carrier_onboard.canonical import DimensionUnit, WeightUnit
from carrier_onboard.mapping import (
    CarrierMappingConfig,
    ConfigurationError,
    ConfigurationErrorCode,
    DateFormatTransformer,
    EnumMapTransformer,
    FieldRule,
    OperationConfig,
    SuccessPredicate,
    Transformer,
    UnitConvertTransformer,
    UnitValue,
    load_config,
)
from carrier_onboard.mapping.models import MAX_PARSED_NODES, MAX_RAW_JSON_BYTES


def field_rule(**overrides: Any) -> dict[str, Any]:
    rule: dict[str, Any] = {
        "type": "field",
        "source": "$.shipment_id",
        "target": "/shipment/id",
    }
    rule.update(overrides)
    return rule


def operation(**overrides: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "method": "POST",
        "path_template": "/v2/shipments/{shipment_id}",
        "content_type": "application/json",
        "headers": {"Accept": "application/json"},
        "request_mapping": [field_rule()],
        "response_mapping": [field_rule(source="$.id", target="/shipment_id")],
    }
    config.update(overrides)
    return config


def carrier_config(**overrides: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "carrier_code": "demo",
        "base_url": "https://sandbox.carrier.example/v2",
        "auth": {"type": "bearer", "credential": "env:CARRIER_API_TOKEN"},
        "operations": {"create_shipment": operation()},
    }
    config.update(overrides)
    return config


def semantic_carrier_config(**overrides: Any) -> dict[str, Any]:
    config = carrier_config(
        operations={
            "create_shipment": operation(
                path_template="/v2/shipments/{reference_id}",
                request_mapping=[field_rule(source="$.reference_id")],
            )
        }
    )
    config.update(overrides)
    return config


def test_public_api_exports_resolve() -> None:
    assert mapping.__all__
    assert all(getattr(mapping, name) is not None for name in mapping.__all__)


def test_representative_partial_configuration_and_defaults() -> None:
    config = CarrierMappingConfig.model_validate(carrier_config())

    assert set(config.operations) == {"create_shipment"}
    operation_config = config.operations["create_shipment"]
    assert operation_config.response_format.value == "json"
    rule = operation_config.request_mapping[0]
    assert isinstance(rule, FieldRule)
    assert rule.transformers == []
    assert rule.on_missing.value == "error"
    assert rule.on_null.value == "preserve"


@pytest.mark.parametrize(
    "auth",
    [
        {"type": "bearer", "credential": "env:TOKEN"},
        {"type": "hmac_sha256", "credential": "env:SIGNING_SECRET"},
        {
            "type": "custom_header",
            "credential": "env:API_KEY_2",
            "header_name": "X-API-Key",
        },
    ],
)
def test_all_authentication_variants(auth: dict[str, str]) -> None:
    assert CarrierMappingConfig.model_validate(carrier_config(auth=auth)).auth.type == auth["type"]


def test_all_six_transformer_variants() -> None:
    transformers = [
        {"type": "upper"},
        {
            "type": "unit_convert",
            "from_unit": {"source": "$.weight_unit"},
            "to_unit": "oz",
        },
        {
            "type": "date_format",
            "input_format": "%d/%m/%Y %H:%M:%S",
            "output_format": "iso8601",
            "source_timezone": "Asia/Shanghai",
            "target_timezone": "UTC",
        },
        {"type": "default", "value": {"fallback": [0, False, None]}},
        {
            "type": "enum_map",
            "mappings": [{"from": 1, "to": "ONE"}, {"from": "1", "to": 1}],
        },
        {"type": "cast", "target_type": "bool"},
    ]

    parsed = TypeAdapter(list[Transformer]).validate_python(transformers)

    assert len(parsed) == 6
    unit_convert = parsed[1]
    assert isinstance(unit_convert, UnitConvertTransformer)
    assert unit_convert.to_unit is WeightUnit.OZ
    assert isinstance(parsed[2], DateFormatTransformer)
    assert isinstance(parsed[4], EnumMapTransformer)
    assert '"from":1' in parsed[4].model_dump_json()
    assert '"from_"' not in parsed[4].model_dump_json()


def test_fixed_dimension_unit_reuses_canonical_enum() -> None:
    transformer = UnitConvertTransformer.model_validate(
        {"type": "unit_convert", "from_unit": {"value": "cm"}, "to_unit": "in"}
    )
    assert isinstance(transformer.from_unit, UnitValue)
    assert transformer.from_unit.value is DimensionUnit.CM
    assert transformer.to_unit is DimensionUnit.IN


def test_json_schema_and_round_trip_preserve_explicit_null_literal() -> None:
    schema = CarrierMappingConfig.model_json_schema()
    assert schema["title"] == "CarrierMappingConfig"

    literal = FieldRule.model_validate(
        {"type": "field", "value": None, "target": "/optional/value"}
    )
    sourced = FieldRule.model_validate(field_rule())

    literal_json = literal.model_dump_json()
    sourced_json = sourced.model_dump_json()
    assert '"value":null' in literal_json
    assert '"value"' not in sourced_json
    assert FieldRule.model_validate_json(literal_json).model_fields_set >= {"value"}
    assert "value" not in FieldRule.model_validate_json(sourced_json).model_fields_set


@pytest.mark.parametrize(
    "operations",
    [
        {},
        {"rate_shipment": operation()},
        {"create_shipment": operation(), "unknown": operation()},
    ],
)
def test_operations_are_nonempty_and_restricted(operations: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        CarrierMappingConfig.model_validate(carrier_config(operations=operations))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("method", "OPTIONS"),
        ("content_type", "text/plain"),
        ("response_format", "yaml"),
    ],
)
def test_operation_rejects_unsupported_wire_options(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        OperationConfig.model_validate(operation(**{field: value}))


def test_unknown_fields_and_discriminators_are_rejected() -> None:
    with pytest.raises(ValidationError):
        CarrierMappingConfig.model_validate(carrier_config(unknown=True))
    with pytest.raises(ValidationError):
        FieldRule.model_validate(field_rule(transformers=[{"type": "script", "code": "x"}]))
    with pytest.raises(ValidationError):
        CarrierMappingConfig.model_validate(
            carrier_config(auth={"type": "basic", "credential": "env:TOKEN"})
        )


@pytest.mark.parametrize(
    "rule",
    [
        {"type": "field", "target": "/x"},
        {"type": "field", "source": "$.x", "value": 1, "target": "/x"},
        {"type": "field", "source": None, "target": "/x"},
    ],
)
def test_field_rule_requires_exactly_one_nonnull_source_or_literal(rule: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        FieldRule.model_validate(rule)


def test_field_rule_accepts_structured_and_falsy_literals() -> None:
    values: list[Any] = [None, False, 0, "", [], {}, {"nested": [None, True, 1.5]}]
    for value in values:
        rule = FieldRule.model_validate({"type": "field", "value": value, "target": "/x"})
        assert rule.value == value


@pytest.mark.parametrize("field", [("on_missing", "preserve"), ("on_null", "default")])
def test_field_rule_rejects_invalid_missing_and_null_policies(field: tuple[str, str]) -> None:
    name, value = field
    with pytest.raises(ValidationError):
        FieldRule.model_validate(field_rule(**{name: value}))


def test_collection_items_are_field_rules_only() -> None:
    collection = {
        "type": "collection",
        "source": "$.parcels[*]",
        "target": "/parcels",
        "item_mapping": [field_rule(source="$.weight", target="/weight")],
    }
    parsed = OperationConfig.model_validate(
        operation(request_mapping=[collection], response_mapping=[])
    )
    assert parsed.request_mapping[0].type == "collection"

    collection["item_mapping"] = [collection.copy()]
    with pytest.raises(ValidationError):
        OperationConfig.model_validate(operation(request_mapping=[collection]))


def test_transformer_limits_and_parameters() -> None:
    accepted = FieldRule.model_validate(field_rule(transformers=[{"type": "upper"}] * 10))
    assert len(accepted.transformers) == 10

    with pytest.raises(ValidationError):
        FieldRule.model_validate(field_rule(transformers=[{"type": "upper"}] * 11))
    with pytest.raises(ValidationError):
        UnitConvertTransformer.model_validate(
            {
                "type": "unit_convert",
                "from_unit": {"source": "$.unit", "value": "kg"},
                "to_unit": "oz",
            }
        )
    with pytest.raises(ValidationError):
        UnitConvertTransformer.model_validate(
            {"type": "unit_convert", "from_unit": {"value": "mm"}, "to_unit": "cm"}
        )


@pytest.mark.parametrize(
    "transformer",
    [
        {"type": "upper", "expression": "value.upper()"},
        {"type": "cast", "target_type": "decimal"},
        {"type": "enum_map", "mappings": []},
        {"type": "enum_map", "mappings": [{"from": True, "to": "yes"}]},
        {"type": "default", "value": float("inf")},
    ],
)
def test_invalid_transformer_configuration(transformer: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(Transformer).validate_python(transformer)


def test_enum_map_uniqueness_is_typed() -> None:
    valid = EnumMapTransformer.model_validate(
        {
            "type": "enum_map",
            "mappings": [{"from": 1, "to": "int"}, {"from": "1", "to": "str"}],
        }
    )
    assert len(valid.mappings) == 2

    with pytest.raises(ValidationError):
        EnumMapTransformer.model_validate(
            {
                "type": "enum_map",
                "mappings": [{"from": 1, "to": "first"}, {"from": 1, "to": "second"}],
            }
        )


@pytest.mark.parametrize(
    "date_format",
    [
        {
            "type": "date_format",
            "input_format": "%Q",
            "output_format": "iso8601",
        },
        {
            "type": "date_format",
            "input_format": "%Y-%",
            "output_format": "iso8601",
        },
        {
            "type": "date_format",
            "input_format": "datetime",
            "output_format": "datetime",
        },
        {
            "type": "date_format",
            "input_format": "iso8601",
            "output_format": "iso8601",
            "source_timezone": "CST",
        },
        {
            "type": "date_format",
            "input_format": "iso8601",
            "output_format": "iso8601",
            "target_timezone": "+08:00",
        },
        {
            "type": "date_format",
            "input_format": "iso8601",
            "output_format": "iso8601",
            "target_timezone": "Invalid/Nowhere",
        },
    ],
)
def test_date_format_rejects_invalid_formats_and_timezones(date_format: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        DateFormatTransformer.model_validate(date_format)


@pytest.mark.parametrize(
    "predicate",
    [
        {"source": "$.success", "operator": "eq"},
        {"source": "$.success", "operator": "eq", "value": [True]},
        {"source": "$.success", "operator": "in", "value": []},
        {"source": "$.success", "operator": "in", "value": [1, True]},
        {"source": "$.success", "operator": "exists", "value": None},
    ],
)
def test_error_predicate_operator_value_requirements(predicate: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SuccessPredicate.model_validate(predicate)


def test_error_predicates_preserve_strict_scalar_types_and_omission() -> None:
    predicate = SuccessPredicate.model_validate(
        {"source": "$.code", "operator": "in", "value": [1, 2]}
    )
    assert predicate.value == [1, 2]
    existence = SuccessPredicate.model_validate({"source": "$.value", "operator": "exists"})
    assert "value" not in existence.model_dump()


@pytest.mark.parametrize(
    "error_detection",
    [
        {},
        {"error_message_path": "$.error.message"},
    ],
)
def test_error_detection_requires_success_or_error_code(error_detection: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        OperationConfig.model_validate(operation(error_detection=error_detection))


@pytest.mark.parametrize("credential", ["secret", "env:", "env:2TOKEN", " env:TOKEN", "env:A-B"])
def test_credentials_must_be_exact_environment_references(credential: str) -> None:
    with pytest.raises(ValidationError):
        CarrierMappingConfig.model_validate(
            carrier_config(auth={"type": "bearer", "credential": credential})
        )


@pytest.mark.parametrize("header_name", ["", " X-Key", "X Key", "X:Key", "X\nKey"])
def test_custom_auth_header_uses_http_token_syntax(header_name: str) -> None:
    with pytest.raises(ValidationError):
        CarrierMappingConfig.model_validate(
            carrier_config(
                auth={
                    "type": "custom_header",
                    "credential": "env:KEY",
                    "header_name": header_name,
                }
            )
        )


@pytest.mark.parametrize(
    "headers",
    [
        {"Authorization": "Bearer plaintext"},
        {"X-API-Key": "plaintext"},
        {"X-Carrier-Sign": "plaintext"},
        {"X-Value": "{request.id}"},
        {"X-Value": "line\r\ninjection"},
        {"Bad Header": "value"},
    ],
)
def test_headers_reject_secrets_interpolation_and_invalid_syntax(headers: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        OperationConfig.model_validate(operation(headers=headers))


def test_sensitive_headers_accept_only_approved_placeholders() -> None:
    parsed = OperationConfig.model_validate(
        operation(
            headers={
                "Authorization": "env:AUTH_HEADER",
                "X-API-Key": "env:API_KEY",
                "X-Carrier-Sign": "{signature}",
            }
        )
    )
    assert parsed.headers["X-Carrier-Sign"] == "{signature}"


def test_custom_auth_header_rejects_plaintext_operation_value_case_insensitively() -> None:
    config = carrier_config(
        auth={
            "type": "custom_header",
            "credential": "env:AUTH_TOKEN",
            "header_name": "X-Carrier-Token",
        },
        operations={"create_shipment": operation(headers={"x-carrier-token": "plaintext-secret"})},
    )

    with pytest.raises(ValidationError):
        CarrierMappingConfig.model_validate(config)


def test_custom_auth_header_rejects_plaintext_operation_value() -> None:
    config = carrier_config(
        auth={
            "type": "custom_header",
            "credential": "env:AUTH_TOKEN",
            "header_name": "X-Carrier-Token",
        },
        operations={"create_shipment": operation(headers={"X-Carrier-Token": "plaintext-secret"})},
    )

    with pytest.raises(ValidationError):
        CarrierMappingConfig.model_validate(config)


@pytest.mark.parametrize("placeholder", ["env:AUTH_TOKEN", "{signature}"])
def test_custom_auth_header_accepts_approved_operation_placeholder(placeholder: str) -> None:
    config = carrier_config(
        auth={
            "type": "custom_header",
            "credential": "env:AUTH_TOKEN",
            "header_name": "X-Carrier-Token",
        },
        operations={"create_shipment": operation(headers={"x-CARRIER-token": placeholder})},
    )

    parsed = CarrierMappingConfig.model_validate(config)
    assert parsed.operations["create_shipment"].headers["x-CARRIER-token"] == placeholder


@pytest.mark.parametrize(
    "base_url",
    [
        "ftp://carrier.example",
        "https://user:pass@carrier.example",
        "https://carrier.example?token=secret",
        "https://carrier.example/#fragment",
        "//carrier.example/path",
        "https://carrier.example:invalid",
        "https://carrier.example/unsafe\x00path",
    ],
)
def test_base_url_restrictions(base_url: str) -> None:
    with pytest.raises(ValidationError):
        CarrierMappingConfig.model_validate(carrier_config(base_url=base_url))


def test_base_url_validation_preserves_original_string() -> None:
    original = "https://Example.COM:443/sandbox"
    assert (
        CarrierMappingConfig.model_validate(carrier_config(base_url=original)).base_url == original
    )


@pytest.mark.parametrize(
    "path_template",
    [
        "https://carrier.example/shipments",
        "//carrier.example/shipments",
        "/shipments?token=x",
        "/shipments#part",
        "/shipments/{shipper.name}",
        "/shipments/{parcels[0]}",
        "/shipments/{shipment_id!r}",
        "/shipments/{shipment_id:10}",
        "/shipments/{shipment_id:}",
        "/shipments/{unmatched",
        "/shipments/{{shipment_id}}",
    ],
)
def test_path_template_structural_restrictions(path_template: str) -> None:
    with pytest.raises(ValidationError):
        OperationConfig.model_validate(operation(path_template=path_template))


@pytest.mark.parametrize(
    "path_template",
    [
        "/v2/shipments",
        "/v2/shipments/{shipment_id}/label",
        "/track/{tracking_number}",
        "/shipments/{unknown_field}",
    ],
)
def test_path_template_accepts_structurally_valid_unknown_placeholders(path_template: str) -> None:
    assert (
        OperationConfig.model_validate(operation(path_template=path_template)).path_template
        == path_template
    )


def test_structural_source_and_target_path_boundaries() -> None:
    FieldRule.model_validate(field_rule(source="x" * 512, target="/" + "/".join(["x"] * 20)))

    with pytest.raises(ValidationError):
        FieldRule.model_validate(field_rule(source=" "))
    with pytest.raises(ValidationError):
        FieldRule.model_validate(field_rule(source="x" * 513))
    with pytest.raises(ValidationError):
        FieldRule.model_validate(field_rule(target="not-a-pointer"))
    with pytest.raises(ValidationError):
        FieldRule.model_validate(field_rule(target="/" + "/".join(["x"] * 21)))


def test_operation_rule_limit_counts_collection_items_cumulatively() -> None:
    collection: dict[str, Any] = {
        "type": "collection",
        "source": "$.items",
        "target": "/items",
        "item_mapping": [field_rule(target=f"/value/{index}") for index in range(199)],
    }
    OperationConfig.model_validate(operation(request_mapping=[collection], response_mapping=[]))

    collection["item_mapping"].append(field_rule(target="/overflow"))
    with pytest.raises(ValidationError):
        OperationConfig.model_validate(operation(request_mapping=[collection], response_mapping=[]))


def test_load_config_accepts_only_string_and_validates_structure() -> None:
    raw = json.dumps(semantic_carrier_config())
    assert load_config(raw).carrier_code == "demo"

    unsupported_inputs: list[object] = [b"{}", {}, None, 1]
    for unsupported in unsupported_inputs:
        with pytest.raises(ConfigurationError) as exc_info:
            load_config(unsupported)  # type: ignore[arg-type]
        assert exc_info.value.code is ConfigurationErrorCode.INVALID_INPUT


@pytest.mark.parametrize(
    "raw",
    [
        "{",
        '{"carrier_code":"first","carrier_code":"second"}',
        '{"outer":{"duplicate":1,"duplicate":2}}',
        "NaN",
        "Infinity",
        "-Infinity",
        "1e100000",
    ],
)
def test_load_config_rejects_malformed_duplicate_and_nonfinite_json(raw: str) -> None:
    with pytest.raises(ConfigurationError) as exc_info:
        load_config(raw)
    assert exc_info.value.code is ConfigurationErrorCode.INVALID_JSON


def test_load_config_enforces_utf8_byte_size_and_encoding() -> None:
    valid = json.dumps(semantic_carrier_config(), separators=(",", ":"))
    exact_limit = valid + " " * (MAX_RAW_JSON_BYTES - len(valid.encode()))
    assert len(exact_limit.encode()) == MAX_RAW_JSON_BYTES
    assert load_config(exact_limit).carrier_code == "demo"

    assert len("é".encode()) == 2
    oversized = "é" * (MAX_RAW_JSON_BYTES // 2 + 1)
    with pytest.raises(ConfigurationError) as exc_info:
        load_config(oversized)
    assert exc_info.value.code is ConfigurationErrorCode.INPUT_TOO_LARGE

    with pytest.raises(ConfigurationError) as exc_info:
        load_config("\ud800")
    assert exc_info.value.code is ConfigurationErrorCode.INVALID_INPUT


def test_load_config_rejects_oversized_character_count_before_encoding() -> None:
    class EncodeMustNotRun(str):
        def encode(self, *_args: object, **_kwargs: object) -> bytes:
            raise AssertionError("oversized input must be rejected before UTF-8 encoding")

    oversized = EncodeMustNotRun("x" * (MAX_RAW_JSON_BYTES + 1))

    with pytest.raises(ConfigurationError) as exc_info:
        load_config(oversized)
    assert exc_info.value.code is ConfigurationErrorCode.INPUT_TOO_LARGE


def test_load_config_enforces_depth_before_json_validation() -> None:
    boundary = "[" * 40 + "0" + "]" * 40
    with pytest.raises(ConfigurationError) as exc_info:
        load_config(boundary)
    assert exc_info.value.code is ConfigurationErrorCode.INVALID_CONFIG

    raw = "[" * 41 + "0" + "]" * 41
    with pytest.raises(ConfigurationError) as exc_info:
        load_config(raw)
    assert exc_info.value.code is ConfigurationErrorCode.RESOURCE_LIMIT


def test_load_config_enforces_parsed_node_limit() -> None:
    boundary = "[" + ",".join(["0"] * (MAX_PARSED_NODES - 1)) + "]"
    with pytest.raises(ConfigurationError) as exc_info:
        load_config(boundary)
    assert exc_info.value.code is ConfigurationErrorCode.INVALID_CONFIG

    raw = "[" + ",".join(["0"] * MAX_PARSED_NODES) + "]"
    assert len(raw.encode()) < MAX_RAW_JSON_BYTES
    with pytest.raises(ConfigurationError) as exc_info:
        load_config(raw)
    assert exc_info.value.code is ConfigurationErrorCode.RESOURCE_LIMIT


def test_public_configuration_errors_do_not_leak_sensitive_input() -> None:
    marker = "SUPER_SECRET_MARKER"
    raw = json.dumps(carrier_config(auth={"type": "bearer", "credential": marker}))

    with pytest.raises(ConfigurationError) as exc_info:
        load_config(raw)

    assert exc_info.value.code is ConfigurationErrorCode.INVALID_CONFIG
    assert marker not in str(exc_info.value)
    assert marker not in exc_info.value.message
    assert len(str(exc_info.value)) <= 200
