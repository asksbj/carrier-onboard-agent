import copy
import math
import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta, timezone
from typing import assert_never
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from carrier_onboard.canonical import DimensionUnit, WeightUnit
from carrier_onboard.mapping.errors import TransformerError
from carrier_onboard.mapping.models import (
    MAX_PATH_LENGTH,
    MAX_TRANSFORMERS_PER_FIELD,
    CastTransformer,
    DateFormatTransformer,
    DefaultTransformer,
    EnumMapTransformer,
    Transformer,
    UnitConvertTransformer,
    UnitSource,
    UpperTransformer,
)
from carrier_onboard.mapping.paths import MISSING

_SIGNED_INTEGER = re.compile(r"[+-]?[0-9]+\Z")
_DECIMAL_FLOAT = re.compile(r"[+-]?(?:(?:[0-9]+(?:\.[0-9]*)?)|(?:\.[0-9]+))(?:[eE][+-]?[0-9]+)?\Z")
_ISO_FRACTION_COMPONENT = re.compile(r"[.,](\d+)")
_ISO_ZERO_OFFSET_FRACTION = re.compile(r"([+-])([0:]+)[.,](\d+)\Z")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECONDS_PER_SECOND = 1_000_000
_MICROSECONDS_PER_MILLISECOND = 1_000

_WEIGHT_FACTORS: dict[WeightUnit, float] = {
    WeightUnit.KG: 1.0,
    WeightUnit.G: 0.001,
    WeightUnit.LB: 0.45359237,
    WeightUnit.OZ: 0.028349523125,
}
_DIMENSION_FACTORS: dict[DimensionUnit, float] = {
    DimensionUnit.CM: 0.01,
    DimensionUnit.IN: 0.0254,
}


class _ExecutionFailure(Exception):
    pass


def apply_transformers(
    value: object,
    transformers: Sequence[Transformer],
    *,
    resolve_source: Callable[[str], object],
) -> object:
    """Apply a bounded transformer pipeline without changing its source context."""

    if len(transformers) > MAX_TRANSFORMERS_PER_FIELD:
        raise TransformerError("Transformer count exceeds the execution limit.")

    current = value
    for index, transformer in enumerate(transformers):
        try:
            if not isinstance(transformer, DefaultTransformer) and (
                current is MISSING or current is None
            ):
                raise _ExecutionFailure("Missing or null input is not supported.")
            current = _apply_transformer(current, transformer, resolve_source=resolve_source)
        except _ExecutionFailure as error:
            raise TransformerError(
                str(error), index=index, transformer_type=transformer.type
            ) from None
        except Exception:
            raise TransformerError(
                "Transformer execution failed.",
                index=index,
                transformer_type=transformer.type,
            ) from None
    return current


def _apply_transformer(
    value: object,
    transformer: Transformer,
    *,
    resolve_source: Callable[[str], object],
) -> object:
    if isinstance(transformer, UpperTransformer):
        return _upper(value)
    if isinstance(transformer, DefaultTransformer):
        return _default(value, transformer)
    if isinstance(transformer, EnumMapTransformer):
        return _enum_map(value, transformer)
    if isinstance(transformer, CastTransformer):
        return _cast(value, transformer)
    if isinstance(transformer, UnitConvertTransformer):
        return _unit_convert(value, transformer, resolve_source=resolve_source)
    if isinstance(transformer, DateFormatTransformer):
        return _date_format(value, transformer)
    assert_never(transformer)


def _upper(value: object) -> str:
    if not isinstance(value, str):
        raise _ExecutionFailure("Input must be a string.")
    return value.upper()


def _default(value: object, transformer: DefaultTransformer) -> object:
    if value is not MISSING and value is not None:
        return value
    try:
        return copy.deepcopy(transformer.value)
    except Exception:
        raise _ExecutionFailure("Default value could not be copied safely.") from None


def _enum_map(value: object, transformer: EnumMapTransformer) -> str | int:
    if type(value) not in {str, int}:
        raise _ExecutionFailure("Input must be a string or integer.")
    for pair in transformer.mappings:
        if type(value) is type(pair.from_) and value == pair.from_:
            return pair.to
    raise _ExecutionFailure("Input has no configured mapping.")


def _cast(value: object, transformer: CastTransformer) -> str | int | float | bool:
    target = transformer.target_type
    if target == "str":
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, str):
            return value
        if isinstance(value, int):
            try:
                return str(value)
            except ValueError:
                raise _ExecutionFailure("Integer input exceeds the conversion limit.") from None
        if isinstance(value, float) and math.isfinite(value):
            return str(value)
        raise _ExecutionFailure("Invalid string input.")

    if target == "int":
        if isinstance(value, bool):
            raise _ExecutionFailure("Invalid integer input.")
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            if math.isfinite(value) and value.is_integer():
                return int(value)
            raise _ExecutionFailure("Invalid integer input.")
        if (
            isinstance(value, str)
            and len(value) <= MAX_PATH_LENGTH
            and _SIGNED_INTEGER.fullmatch(value)
        ):
            return int(value)
        raise _ExecutionFailure("Invalid integer input.")

    if target == "float":
        if isinstance(value, bool):
            raise _ExecutionFailure("Invalid float input.")
        if isinstance(value, float):
            if math.isfinite(value):
                return value
            raise _ExecutionFailure("Invalid float input.")
        if isinstance(value, int):
            try:
                result = float(value)
            except OverflowError:
                raise _ExecutionFailure("Float conversion overflowed.") from None
            if math.isfinite(result):
                return result
            raise _ExecutionFailure("Float conversion overflowed.")
        if (
            isinstance(value, str)
            and len(value) <= MAX_PATH_LENGTH
            and _DECIMAL_FLOAT.fullmatch(value)
        ):
            try:
                result = float(value)
            except ValueError:
                raise _ExecutionFailure("Invalid float input.") from None
            if math.isfinite(result):
                return result
            raise _ExecutionFailure("Float conversion overflowed.")
        raise _ExecutionFailure("Invalid float input.")

    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value in {"true", "false"}:
        return value == "true"
    raise _ExecutionFailure("Invalid boolean input.")


def _unit_convert(
    value: object,
    transformer: UnitConvertTransformer,
    *,
    resolve_source: Callable[[str], object],
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _ExecutionFailure("Input must be a finite number.")
    if isinstance(value, float) and not math.isfinite(value):
        raise _ExecutionFailure("Input must be a finite number.")

    target = transformer.to_unit
    if isinstance(transformer.from_unit, UnitSource):
        try:
            resolved = resolve_source(transformer.from_unit.source)
        except Exception:
            raise _ExecutionFailure("Dynamic unit resolution failed.") from None
        if resolved is MISSING or resolved is None or not isinstance(resolved, str):
            raise _ExecutionFailure("Dynamic unit is missing or invalid.")
        try:
            source = type(target)(resolved)
        except (TypeError, ValueError):
            raise _ExecutionFailure("Dynamic unit is missing or invalid.") from None
    else:
        source = transformer.from_unit.value

    if type(source) is not type(target):
        raise _ExecutionFailure("Unit conversion crosses physical dimensions.")
    try:
        if isinstance(target, WeightUnit) and isinstance(source, WeightUnit):
            ratio = _WEIGHT_FACTORS[source] / _WEIGHT_FACTORS[target]
        elif isinstance(target, DimensionUnit) and isinstance(source, DimensionUnit):
            ratio = _DIMENSION_FACTORS[source] / _DIMENSION_FACTORS[target]
        else:
            raise _ExecutionFailure("Unit conversion crosses physical dimensions.")
        result = float(value) * ratio
    except (KeyError, OverflowError):
        raise _ExecutionFailure("Unit conversion overflowed.") from None
    if not math.isfinite(result):
        raise _ExecutionFailure("Unit conversion overflowed.")
    return result


def _date_format(value: object, transformer: DateFormatTransformer) -> str | int:
    parsed = _parse_datetime(value, transformer)
    target_timezone = _load_timezone(transformer.target_timezone or "UTC")
    converted = parsed.astimezone(target_timezone)

    if transformer.output_format == "iso8601":
        return converted.isoformat()
    if transformer.output_format == "unix_s":
        return _datetime_to_epoch(converted, _MICROSECONDS_PER_SECOND)
    if transformer.output_format == "unix_ms":
        return _datetime_to_epoch(converted, _MICROSECONDS_PER_MILLISECOND)
    try:
        return converted.strftime(transformer.output_format)
    except (OverflowError, ValueError):
        raise _ExecutionFailure("Date output formatting failed.") from None


def _parse_datetime(value: object, transformer: DateFormatTransformer) -> datetime:
    input_format = transformer.input_format
    if input_format in {"unix_s", "unix_ms"}:
        if transformer.source_timezone is not None:
            raise _ExecutionFailure("Epoch input cannot specify a source timezone.")
        if isinstance(value, bool) or not isinstance(value, int):
            raise _ExecutionFailure("Epoch input must be an integer.")
        divisor = 1 if input_format == "unix_s" else 1_000
        seconds, milliseconds = divmod(value, divisor)
        try:
            return _EPOCH + timedelta(seconds=seconds, milliseconds=milliseconds)
        except OverflowError:
            raise _ExecutionFailure("Epoch input is out of range.") from None

    if input_format == "datetime":
        if not isinstance(value, datetime):
            raise _ExecutionFailure("Input must be a datetime.")
        parsed = value
    elif input_format == "iso8601":
        if not isinstance(value, str):
            raise _ExecutionFailure("ISO-8601 input must be a string.")
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            raise _ExecutionFailure("Invalid ISO-8601 input.") from None
        _validate_iso_fraction(value)
        parsed = _restore_iso_fractional_offset(value, parsed)
    else:
        if not isinstance(value, str):
            raise _ExecutionFailure("Custom date input must be a string.")
        try:
            parsed = datetime.strptime(value, input_format)
        except (OverflowError, ValueError):
            raise _ExecutionFailure("Input does not match the configured date format.") from None

    if parsed.tzinfo is not None and parsed.utcoffset() is not None:
        if transformer.source_timezone is not None:
            raise _ExecutionFailure("Aware input cannot specify a source timezone.")
        return parsed
    if transformer.source_timezone is None:
        raise _ExecutionFailure("Naive input requires a source timezone.")
    return _interpret_local_time(parsed, _load_timezone(transformer.source_timezone))


def _validate_iso_fraction(value: str) -> None:
    # fromisoformat accepts one arbitrary separator after either basic or extended dates.
    date_length = 10 if value[4] == "-" else 8
    time_and_offset = value[date_length + 1 :]
    for match in _ISO_FRACTION_COMPONENT.finditer(time_and_offset):
        if any(digit != "0" for digit in match.group(1)[6:]):
            raise _ExecutionFailure("ISO-8601 fractional precision exceeds microseconds.")


def _restore_iso_fractional_offset(value: str, parsed: datetime) -> datetime:
    date_length = 10 if value[4] == "-" else 8
    time_and_offset = value[date_length + 1 :]
    match = _ISO_ZERO_OFFSET_FRACTION.search(time_and_offset)
    if match is None or parsed.utcoffset() != timedelta(0):
        return parsed
    microseconds = int(match.group(3)[:6].ljust(6, "0"))
    if microseconds == 0:
        return parsed
    if match.group(1) == "-":
        microseconds = -microseconds
    return parsed.replace(tzinfo=timezone(timedelta(microseconds=microseconds)))


def _load_timezone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError):
        raise _ExecutionFailure("Configured timezone is unavailable.") from None


def _interpret_local_time(value: datetime, timezone: ZoneInfo) -> datetime:
    candidates: list[datetime] = []
    for fold in (0, 1):
        candidate = value.replace(tzinfo=timezone, fold=fold)
        round_trip = candidate.astimezone(UTC).astimezone(timezone).replace(tzinfo=None)
        if round_trip == value:
            candidates.append(candidate)
    if not candidates:
        raise _ExecutionFailure("Local time does not exist in the source timezone.")
    if len(candidates) == 2 and candidates[0].utcoffset() != candidates[1].utcoffset():
        raise _ExecutionFailure("Local time is ambiguous in the source timezone.")
    return candidates[0]


def _datetime_to_epoch(value: datetime, unit_microseconds: int) -> int:
    delta = value.astimezone(UTC) - _EPOCH
    total_microseconds = (
        delta.days * 86_400 + delta.seconds
    ) * _MICROSECONDS_PER_SECOND + delta.microseconds
    result, remainder = divmod(total_microseconds, unit_microseconds)
    if remainder:
        raise _ExecutionFailure("Epoch output would lose precision.")
    return result
