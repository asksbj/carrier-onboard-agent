import math
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest

from carrier_onboard.mapping.errors import TransformerError
from carrier_onboard.mapping.models import (
    CastTransformer,
    DateFormatTransformer,
    DefaultTransformer,
    EnumMapTransformer,
    UnitConvertTransformer,
    UpperTransformer,
)
from carrier_onboard.mapping.paths import (
    MISSING,
    parse_xml_document,
    resolve_json_field,
    resolve_xml_collection,
    resolve_xml_field,
)
from carrier_onboard.mapping.transformers import apply_transformers


def no_source(path: str) -> object:
    raise AssertionError(f"Unexpected resolver call for {path!r}")


def apply(
    value: object, *transformers: Any, resolve_source: Callable[[str], object] = no_source
) -> object:
    return apply_transformers(value, transformers, resolve_source=resolve_source)


def date_transformer(**updates: Any) -> DateFormatTransformer:
    values = {
        "type": "date_format",
        "input_format": "iso8601",
        "output_format": "iso8601",
    }
    values.update(updates)
    return DateFormatTransformer.model_validate(values)


def test_empty_pipeline_returns_original_identity() -> None:
    value = {"nested": [1]}
    assert apply_transformers(value, (), resolve_source=no_source) is value


def test_pipeline_executes_in_declared_order() -> None:
    result = apply(
        "12",
        CastTransformer(type="cast", target_type="int"),
        CastTransformer(type="cast", target_type="str"),
        UpperTransformer(type="upper"),
    )
    assert result == "12"


@pytest.mark.parametrize("value", [MISSING, None])
def test_default_consumes_missing_and_null(value: object) -> None:
    assert apply(value, DefaultTransformer(type="default", value="fallback")) == "fallback"


@pytest.mark.parametrize("value", [False, 0, 0.0, "", [], {}])
def test_default_preserves_falsy_values(value: object) -> None:
    assert apply(value, DefaultTransformer(type="default", value="fallback")) is value


def test_structured_default_is_isolated_from_configuration() -> None:
    transformer = DefaultTransformer(type="default", value={"nested": [1]})
    first = apply(MISSING, transformer)
    assert isinstance(first, dict)
    first["nested"].append(2)

    assert transformer.value == {"nested": [1]}
    assert apply(MISSING, transformer) == {"nested": [1]}


@pytest.mark.parametrize("value", [MISSING, None])
def test_non_default_transformers_reject_missing_and_null(value: object) -> None:
    with pytest.raises(TransformerError, match="Missing or null input"):
        apply(value, UpperTransformer(type="upper"))


def test_pipeline_stops_at_first_failure() -> None:
    resolver_called = False

    def resolver(path: str) -> object:
        nonlocal resolver_called
        resolver_called = True
        return "kg"

    pipeline = (
        UpperTransformer(type="upper"),
        UnitConvertTransformer.model_validate(
            {"type": "unit_convert", "from_unit": {"source": "$.unit"}, "to_unit": "g"}
        ),
    )
    with pytest.raises(TransformerError) as exc_info:
        apply_transformers(1, pipeline, resolve_source=resolver)
    assert exc_info.value.index == 0
    assert not resolver_called


def test_dynamic_resolver_uses_original_context_not_intermediate_output() -> None:
    document = {"amount": "2", "unit": "lb"}
    result = apply(
        document["amount"],
        CastTransformer(type="cast", target_type="float"),
        UnitConvertTransformer.model_validate(
            {"type": "unit_convert", "from_unit": {"source": "$.unit"}, "to_unit": "kg"}
        ),
        resolve_source=lambda path: resolve_json_field(document, path),
    )
    assert result == pytest.approx(0.90718474)
    assert document == {"amount": "2", "unit": "lb"}


def test_pipeline_enforces_transformer_count_at_execution_boundary() -> None:
    pipeline = [UpperTransformer(type="upper")] * 11
    with pytest.raises(TransformerError, match="count exceeds") as exc_info:
        apply_transformers("value", pipeline, resolve_source=no_source)
    assert exc_info.value.index is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [("straße", "STRASSE"), ("", "")],
)
def test_upper_uses_unicode_string_semantics(value: str, expected: str) -> None:
    assert apply(value, UpperTransformer(type="upper")) == expected


@pytest.mark.parametrize("value", [1, False, [], {}])
def test_upper_rejects_non_strings(value: object) -> None:
    with pytest.raises(TransformerError, match="Input must be a string"):
        apply(value, UpperTransformer(type="upper"))


def enum_transformer() -> EnumMapTransformer:
    return EnumMapTransformer.model_validate(
        {
            "type": "enum_map",
            "mappings": [
                {"from": 1, "to": "integer"},
                {"from": "1", "to": "string"},
                {"from": "other", "to": "UNKNOWN"},
            ],
        }
    )


@pytest.mark.parametrize(
    ("value", "expected"), [(1, "integer"), ("1", "string"), ("other", "UNKNOWN")]
)
def test_enum_map_matches_by_type_and_value(value: object, expected: str) -> None:
    assert apply(value, enum_transformer()) == expected


@pytest.mark.parametrize("value", [True, "missing", 1.0, []])
def test_enum_map_rejects_boolean_unmapped_and_unsupported_inputs(value: object) -> None:
    with pytest.raises(TransformerError):
        apply(value, enum_transformer())


@pytest.mark.parametrize(
    ("target", "value", "expected"),
    [
        ("str", "x", "x"),
        ("str", 12, "12"),
        ("str", 1.5, "1.5"),
        ("str", True, "true"),
        ("str", False, "false"),
        ("int", 12, 12),
        ("int", "+12", 12),
        ("int", -12.0, -12),
        ("float", 12, 12.0),
        ("float", 1.5, 1.5),
        ("float", "-1.5e2", -150.0),
        ("bool", True, True),
        ("bool", "true", True),
        ("bool", "false", False),
    ],
)
def test_cast_valid_matrix(target: str, value: object, expected: object) -> None:
    transformer = CastTransformer.model_validate({"type": "cast", "target_type": target})
    assert apply(value, transformer) == expected


@pytest.mark.parametrize(
    ("target", "value"),
    [
        ("int", True),
        ("int", 1.5),
        ("int", " 1"),
        ("int", "1.0"),
        ("float", False),
        ("float", " 1.0"),
        ("float", "NaN"),
        ("bool", 1),
        ("bool", "True"),
        ("str", []),
        ("str", float("inf")),
        ("float", {}),
    ],
)
def test_cast_rejects_unapproved_inputs(target: str, value: object) -> None:
    transformer = CastTransformer.model_validate({"type": "cast", "target_type": target})
    with pytest.raises(TransformerError):
        apply(value, transformer)


def test_cast_numeric_string_length_boundary() -> None:
    int_transformer = CastTransformer(type="cast", target_type="int")
    float_transformer = CastTransformer(type="cast", target_type="float")
    assert apply("1" * 512, int_transformer) == int("1" * 512)
    assert apply("0." + "0" * 510, float_transformer) == 0.0
    with pytest.raises(TransformerError):
        apply("1" * 513, int_transformer)
    with pytest.raises(TransformerError):
        apply("0." + "0" * 511, float_transformer)


@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
def test_cast_rejects_nonfinite_numbers(value: float) -> None:
    for target in ("str", "int", "float"):
        with pytest.raises(TransformerError):
            apply(value, CastTransformer.model_validate({"type": "cast", "target_type": target}))


def test_cast_rejects_float_overflow() -> None:
    with pytest.raises(TransformerError, match="overflowed"):
        apply(10**400, CastTransformer(type="cast", target_type="float"))
    with pytest.raises(TransformerError, match="overflowed"):
        apply("1e400", CastTransformer(type="cast", target_type="float"))


@pytest.mark.parametrize(
    ("source", "target", "value", "expected"),
    [
        ("kg", "g", 1, 1000.0),
        ("g", "kg", 1000, 1.0),
        ("lb", "oz", 1, 16.0),
        ("oz", "lb", 16, 1.0),
        ("cm", "in", 2.54, 1.0),
        ("in", "cm", 1, 2.54),
        ("kg", "kg", 2, 2.0),
    ],
)
def test_fixed_unit_conversions_cover_supported_units(
    source: str, target: str, value: int | float, expected: float
) -> None:
    transformer = UnitConvertTransformer.model_validate(
        {"type": "unit_convert", "from_unit": {"value": source}, "to_unit": target}
    )
    result = apply(value, transformer)
    assert isinstance(result, float)
    assert result == pytest.approx(expected)


def test_dynamic_unit_resolution_uses_xml_collection_item_context() -> None:
    root = parse_xml_document(
        "<root><items><item><amount>16</amount><unit>oz</unit></item></items></root>"
    )
    item = resolve_xml_collection(root, "/root/items/item")[0]
    transformer = UnitConvertTransformer.model_validate(
        {"type": "unit_convert", "from_unit": {"source": "./unit"}, "to_unit": "lb"}
    )
    amount = resolve_xml_field(item, "./amount", item_context=True)
    assert isinstance(amount, str)
    result = apply(
        float(amount),
        transformer,
        resolve_source=lambda path: resolve_xml_field(item, path, item_context=True),
    )
    assert result == pytest.approx(1.0)


@pytest.mark.parametrize("dynamic", [MISSING, None, "cm", "stone", 1, True])
def test_dynamic_unit_rejects_missing_invalid_and_cross_dimension_values(dynamic: object) -> None:
    transformer = UnitConvertTransformer.model_validate(
        {"type": "unit_convert", "from_unit": {"source": "$.unit"}, "to_unit": "kg"}
    )
    with pytest.raises(TransformerError, match="Dynamic unit"):
        apply(1, transformer, resolve_source=lambda path: dynamic)


def test_fixed_unit_rejects_cross_dimension_at_runtime() -> None:
    transformer = UnitConvertTransformer.model_validate(
        {"type": "unit_convert", "from_unit": {"value": "kg"}, "to_unit": "cm"}
    )
    with pytest.raises(TransformerError, match="physical dimensions"):
        apply(1, transformer)


@pytest.mark.parametrize("value", [True, "1", float("inf"), float("nan")])
def test_unit_conversion_rejects_invalid_numeric_inputs(value: object) -> None:
    transformer = UnitConvertTransformer.model_validate(
        {"type": "unit_convert", "from_unit": {"value": "kg"}, "to_unit": "g"}
    )
    with pytest.raises(TransformerError, match="finite number"):
        apply(value, transformer)


def test_unit_conversion_rejects_result_overflow() -> None:
    transformer = UnitConvertTransformer.model_validate(
        {"type": "unit_convert", "from_unit": {"value": "kg"}, "to_unit": "g"}
    )
    with pytest.raises(TransformerError, match="overflowed"):
        apply(10**400, transformer)


@pytest.mark.parametrize(
    ("transformer", "value", "expected"),
    [
        (
            date_transformer(input_format="datetime"),
            datetime(2024, 1, 2, 3, 4, 5, tzinfo=UTC),
            "2024-01-02T03:04:05+00:00",
        ),
        (
            date_transformer(),
            "2024-01-02T03:04:05+02:00",
            "2024-01-02T01:04:05+00:00",
        ),
        (date_transformer(input_format="unix_s"), 0, "1970-01-01T00:00:00+00:00"),
        (date_transformer(input_format="unix_ms"), 1, "1970-01-01T00:00:00.001000+00:00"),
        (date_transformer(output_format="unix_s"), "1970-01-01T00:00:01+00:00", 1),
        (date_transformer(output_format="unix_ms"), "1969-12-31T23:59:59.999000+00:00", -1),
    ],
)
def test_date_named_input_and_output_formats(
    transformer: DateFormatTransformer, value: object, expected: object
) -> None:
    assert apply(value, transformer) == expected


def test_custom_date_formats_and_explicit_timezones() -> None:
    transformer = date_transformer(
        input_format="%Y-%m-%d %H:%M:%S",
        output_format="%Y/%m/%d %H:%M:%S %z",
        source_timezone="Asia/Shanghai",
        target_timezone="America/New_York",
    )
    assert apply("2024-01-02 08:00:00", transformer) == "2024/01/01 19:00:00 -0500"


def test_custom_aware_input_rejects_source_timezone() -> None:
    transformer = date_transformer(
        input_format="%Y-%m-%d %H:%M:%S %z",
        source_timezone="UTC",
    )
    with pytest.raises(TransformerError, match="Aware input"):
        apply("2024-01-02 03:04:05 +0000", transformer)


def test_naive_input_requires_source_timezone() -> None:
    with pytest.raises(TransformerError, match="Naive input"):
        apply("2024-01-02T03:04:05", date_transformer())


def test_aware_datetime_rejects_source_timezone() -> None:
    transformer = date_transformer(input_format="datetime", source_timezone="UTC")
    with pytest.raises(TransformerError, match="Aware input"):
        apply(datetime(2024, 1, 1, tzinfo=UTC), transformer)


def test_epoch_input_rejects_source_timezone() -> None:
    transformer = date_transformer(input_format="unix_s", source_timezone="UTC")
    with pytest.raises(TransformerError, match="Epoch input"):
        apply(0, transformer)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("2024-11-03T01:30:00", "ambiguous"),
        ("2024-03-10T02:30:00", "does not exist"),
    ],
)
def test_date_rejects_ambiguous_and_nonexistent_local_times(value: str, message: str) -> None:
    transformer = date_transformer(source_timezone="America/New_York")
    with pytest.raises(TransformerError, match=message):
        apply(value, transformer)


@pytest.mark.parametrize("value", [True, 1.0, "1"])
def test_epoch_inputs_are_integers_excluding_bool(value: object) -> None:
    with pytest.raises(TransformerError, match="integer"):
        apply(value, date_transformer(input_format="unix_s"))


def test_epoch_conversion_is_exact_before_and_after_epoch() -> None:
    to_iso = date_transformer(input_format="unix_ms")
    assert apply(-1, to_iso) == "1969-12-31T23:59:59.999000+00:00"
    assert apply(1, to_iso) == "1970-01-01T00:00:00.001000+00:00"


@pytest.mark.parametrize(
    ("output_format", "value"),
    [
        ("unix_s", "1970-01-01T00:00:00.000001+00:00"),
        ("unix_ms", "1970-01-01T00:00:00.000001+00:00"),
    ],
)
def test_epoch_output_rejects_subunit_precision_loss(output_format: str, value: str) -> None:
    with pytest.raises(TransformerError, match="lose precision"):
        apply(value, date_transformer(output_format=output_format))


@pytest.mark.parametrize(
    "value",
    [
        "2024-01-01T00:00:00.1234567+00:00",
        "20240101T000000.1234567+00:00",
        "2024-01-01T00:00.1234567+00:00",
        "2024-01-01T00.1234567+00:00",
        "2024-01-01X00:00:00.1234567+00:00",
        "2024-01-01.00:00:00.1234567+00:00",
        "2024-01-01T00:00:00,1234567+00:00",
        "2024-01-01T00:00:00+00:00:01.1234567",
        "2024-01-01T00:00:00+00:00.1234567",
        "2024-01-01T00:00:00+00.1234567",
        "2024-W01-1T00:00:00.1234567+00:00",
        "2024W011T000000.1234567+00:00",
    ],
)
def test_iso_fraction_rejects_nonzero_excess_in_parser_accepted_forms(value: str) -> None:
    with pytest.raises(TransformerError, match="precision exceeds"):
        apply(value, date_transformer())


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (
            "2024-01-01T00:00:00.1234560+00:00",
            "2024-01-01T00:00:00.123456+00:00",
        ),
        ("2024-01-01T00:00.1234560+00:00", "2024-01-01T00:00:00.123456+00:00"),
        ("2024-01-01T00.1234560+00:00", "2024-01-01T00:00:00.123456+00:00"),
        (
            "2024-01-01X00:00:00.1234560+00:00",
            "2024-01-01T00:00:00.123456+00:00",
        ),
        (
            "2024-01-01.00:00:00.1234560+00:00",
            "2024-01-01T00:00:00.123456+00:00",
        ),
        (
            "2024-01-01T00:00:00,1234560+00:00",
            "2024-01-01T00:00:00.123456+00:00",
        ),
        (
            "2024-01-01T00:00:00+00:00:01.1234560",
            "2023-12-31T23:59:58.876544+00:00",
        ),
        (
            "2024-01-01T00:00:00+00:00.1234560",
            "2023-12-31T23:59:59.876544+00:00",
        ),
        (
            "2024-01-01T00:00:00+00.1234560",
            "2023-12-31T23:59:59.876544+00:00",
        ),
        (
            "2024-01-01T00:00:00-00:00:00.1234560",
            "2024-01-01T00:00:00.123456+00:00",
        ),
        (
            "2024-W01-1T00:00:00.1234560+00:00",
            "2024-01-01T00:00:00.123456+00:00",
        ),
        ("2024W011T000000.1234560+00:00", "2024-01-01T00:00:00.123456+00:00"),
    ],
)
def test_iso_fraction_allows_excess_trailing_zeroes(value: str, expected: str) -> None:
    assert apply(value, date_transformer()) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (
            "2024-01-01T00:00:00+00:00:00.123456",
            "2023-12-31T23:59:59.876544+00:00",
        ),
        (
            "2024-01-01T00:00:00-00:00:00.123456",
            "2024-01-01T00:00:00.123456+00:00",
        ),
        (
            "2024-01-01T00:00:00+00:00:01.123456",
            "2023-12-31T23:59:58.876544+00:00",
        ),
        (
            "20240101T000000+000000.123456",
            "2023-12-31T23:59:59.876544+00:00",
        ),
        (
            "2024-W01-1X00:00:00-00:00:00.123456",
            "2024-01-01T00:00:00.123456+00:00",
        ),
        (
            "2024W011T000000+000000.123456",
            "2023-12-31T23:59:59.876544+00:00",
        ),
        (
            "2024-01-01-00:00:00+00:00:00.123456",
            "2023-12-31T23:59:59.876544+00:00",
        ),
        (
            "2024-01-01T00:00:00+00:00:00,123456",
            "2023-12-31T23:59:59.876544+00:00",
        ),
    ],
)
def test_iso_fractional_timezone_offsets_preserve_exact_instant(value: str, expected: str) -> None:
    assert apply(value, date_transformer()) == expected


def test_fractional_timezone_offset_preserves_epoch_precision_check() -> None:
    transformer = date_transformer(output_format="unix_s")
    with pytest.raises(TransformerError, match="lose precision"):
        apply("2024-01-01T00:00:00+00:00:00.123456", transformer)


@pytest.mark.parametrize(
    "value",
    ["not-a-date", "2024-02-30T00:00:00+00:00", 10**30],
)
def test_date_rejects_invalid_dates_and_ranges(value: object) -> None:
    if isinstance(value, int):
        transformer = date_transformer(input_format="unix_s")
    else:
        transformer = date_transformer()
    with pytest.raises(TransformerError):
        apply(value, transformer)


def test_runtime_unavailable_timezone_is_sanitized() -> None:
    transformer = DateFormatTransformer.model_construct(
        type="date_format",
        input_format="iso8601",
        output_format="iso8601",
        source_timezone=None,
        target_timezone="Secret/Unavailable",
    )
    with pytest.raises(TransformerError, match="timezone is unavailable") as exc_info:
        apply("2024-01-01T00:00:00+00:00", transformer)
    assert "Secret" not in str(exc_info.value)
    assert exc_info.value.__cause__ is None


def test_dynamic_resolver_failure_is_sanitized_without_exception_chain() -> None:
    transformer = UnitConvertTransformer.model_validate(
        {"type": "unit_convert", "from_unit": {"source": "$.secret"}, "to_unit": "kg"}
    )

    def resolver(path: str) -> object:
        raise RuntimeError("token=top-secret-value")

    with pytest.raises(TransformerError) as exc_info:
        apply(1, transformer, resolve_source=resolver)
    message = str(exc_info.value)
    assert message == "Transformer at index 0 (unit_convert): Dynamic unit resolution failed."
    assert "secret" not in message
    assert exc_info.value.__cause__ is None
    assert len(message) <= 200


def test_invalid_sensitive_input_is_absent_from_diagnostic() -> None:
    sensitive = "credential=do-not-log"
    with pytest.raises(TransformerError) as exc_info:
        apply(sensitive, CastTransformer(type="cast", target_type="int"))
    assert sensitive not in str(exc_info.value)
    assert str(exc_info.value) == "Transformer at index 0 (cast): Invalid integer input."


def test_transformers_do_not_mutate_configuration_or_source_values() -> None:
    source = {"value": [1]}
    transformer = DefaultTransformer(type="default", value={"fallback": [2]})
    assert apply(source, transformer) is source
    assert source == {"value": [1]}
    assert transformer.value == {"fallback": [2]}


def test_unit_conversion_does_not_round() -> None:
    transformer = UnitConvertTransformer.model_validate(
        {"type": "unit_convert", "from_unit": {"value": "lb"}, "to_unit": "kg"}
    )
    result = apply(1, transformer)
    assert isinstance(result, float)
    assert math.isclose(result, 0.45359237, rel_tol=0.0, abs_tol=0.0)


def test_same_unit_conversion_preserves_smallest_subnormal_float() -> None:
    value = 5e-324
    transformer = UnitConvertTransformer.model_validate(
        {"type": "unit_convert", "from_unit": {"value": "g"}, "to_unit": "g"}
    )
    result = apply(value, transformer)
    assert result == value


def test_cross_unit_conversion_avoids_recoverable_intermediate_underflow() -> None:
    value = 5e-324
    transformer = UnitConvertTransformer.model_validate(
        {"type": "unit_convert", "from_unit": {"value": "oz"}, "to_unit": "g"}
    )
    result = apply(value, transformer)
    assert result == value * (0.028349523125 / 0.001)
    assert result > 0.0
