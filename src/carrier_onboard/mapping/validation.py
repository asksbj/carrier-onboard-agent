import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from types import UnionType
from typing import Annotated, Any, Union, cast, get_args, get_origin

from pydantic import BaseModel, TypeAdapter
from pydantic.fields import FieldInfo
from pydantic_core import SchemaValidator

from carrier_onboard.canonical import (
    CancelShipmentRequest,
    CancelShipmentResponse,
    CanonicalRequest,
    CreateShipmentRequest,
    CreateShipmentResponse,
    DimensionUnit,
    GetLabelRequest,
    GetLabelResponse,
    TrackParcelRequest,
    TrackParcelResponse,
    WeightUnit,
)
from carrier_onboard.mapping.errors import ConfigurationError, ConfigurationErrorCode
from carrier_onboard.mapping.models import (
    MAX_INPUT_DEPTH,
    MAX_PARSED_NODES,
    MAX_PATH_LENGTH,
    MAX_RAW_JSON_BYTES,
    CarrierMappingConfig,
    CastTransformer,
    CollectionRule,
    DateFormatTransformer,
    DefaultTransformer,
    EnumMapTransformer,
    FieldRule,
    MappingRule,
    OperationConfig,
    ResponseFormat,
    Transformer,
    UnitConvertTransformer,
    UnitSource,
    UpperTransformer,
    _check_parsed_nodes,
    _check_raw_nesting,
)
from carrier_onboard.mapping.paths import (
    PathError,
    decode_json_pointer,
    parse_json_path,
    parse_xpath,
)

_PATH_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_SIGNED_INTEGER = re.compile(r"[+-]?[0-9]+\Z")
_DECIMAL_FLOAT = re.compile(r"[+-]?(?:(?:[0-9]+(?:\.[0-9]*)?)|(?:\.[0-9]+))(?:[eE][+-]?[0-9]+)?\Z")

type CanonicalResponse = (
    CreateShipmentResponse | GetLabelResponse | TrackParcelResponse | CancelShipmentResponse
)

_OPERATION_MODELS: dict[str, tuple[type[CanonicalRequest], type[CanonicalResponse]]] = {
    "create_shipment": (CreateShipmentRequest, CreateShipmentResponse),
    "get_label": (GetLabelRequest, GetLabelResponse),
    "track_parcel": (TrackParcelRequest, TrackParcelResponse),
    "cancel_shipment": (CancelShipmentRequest, CancelShipmentResponse),
}


class _Kind(StrEnum):
    STRING = "string"
    INTEGER = "integer"
    FLOAT = "float"
    BOOLEAN = "boolean"
    NULL = "null"
    ARRAY = "array"
    OBJECT = "object"
    DATETIME = "datetime"
    MISSING = "missing"
    UNKNOWN = "unknown"


_UNKNOWN_LITERAL = object()


@dataclass(frozen=True)
class _TypeState:
    kinds: frozenset[_Kind]
    literal: object = _UNKNOWN_LITERAL


@dataclass(frozen=True)
class _SchemaResolution:
    annotations: tuple[Any, ...]
    missing: bool


@dataclass(frozen=True)
class _TargetResolution:
    annotations: tuple[Any, ...]
    fields: tuple[tuple[type[BaseModel], str], ...]


def validate_config(config: CarrierMappingConfig) -> CarrierMappingConfig:
    """Return an independent, structurally and semantically validated snapshot."""

    if not isinstance(config, CarrierMappingConfig):
        raise ConfigurationError(
            ConfigurationErrorCode.INVALID_INPUT,
            "Configuration input must be a CarrierMappingConfig.",
        )
    try:
        _precheck_programmatic_resources(config)
        snapshot_json = config.model_dump_json(by_alias=True, warnings="error")
        if len(snapshot_json) > MAX_RAW_JSON_BYTES:
            raise ConfigurationError(
                ConfigurationErrorCode.RESOURCE_LIMIT,
                "Configuration snapshot exceeds the input limit.",
            )
        encoded = snapshot_json.encode("utf-8")
        if len(encoded) > MAX_RAW_JSON_BYTES:
            raise ConfigurationError(
                ConfigurationErrorCode.RESOURCE_LIMIT,
                "Configuration snapshot exceeds the input limit.",
            )
        _check_raw_nesting(snapshot_json)
        _check_parsed_nodes(json.loads(snapshot_json))
        snapshot = CarrierMappingConfig.model_validate_json(encoded)
        _validate_semantics(snapshot)
    except ConfigurationError:
        raise
    except Exception:
        raise ConfigurationError(
            ConfigurationErrorCode.INVALID_CONFIG,
            "Configuration does not satisfy the semantic mapping contract.",
        ) from None
    return snapshot


def _precheck_programmatic_resources(config: CarrierMappingConfig) -> None:
    count = 0
    text_characters = 0
    pending: list[tuple[object, int]] = [(config, 1)]
    while pending:
        value, depth = pending.pop()
        count += 1
        is_container = isinstance(value, (BaseModel, dict, list, tuple))
        if count > MAX_PARSED_NODES or (is_container and depth > MAX_INPUT_DEPTH):
            raise ConfigurationError(
                ConfigurationErrorCode.RESOURCE_LIMIT,
                "Configuration snapshot exceeds structural resource limits.",
            )
        if isinstance(value, BaseModel):
            pending.extend((item, depth + 1) for item in vars(value).values())
        elif isinstance(value, dict):
            text_characters += sum(len(key) for key in value if isinstance(key, str))
            pending.extend((item, depth + 1) for item in value.values())
        elif isinstance(value, (list, tuple)):
            pending.extend((item, depth + 1) for item in value)
        elif isinstance(value, str):
            text_characters += len(value)
        elif isinstance(value, float) and not math.isfinite(value):
            raise ConfigurationError(
                ConfigurationErrorCode.INVALID_CONFIG,
                "Configuration contains an invalid numeric value.",
            )
        if text_characters > MAX_RAW_JSON_BYTES:
            raise ConfigurationError(
                ConfigurationErrorCode.RESOURCE_LIMIT,
                "Configuration snapshot exceeds the input limit.",
            )


def _validate_semantics(config: CarrierMappingConfig) -> None:
    for operation_name, operation in config.operations.items():
        request_model, response_model = _OPERATION_MODELS[operation_name]
        _validate_placeholders(operation.path_template, request_model)
        _validate_rules(
            operation.request_mapping,
            source_format=ResponseFormat.JSON,
            source_schema=(request_model,),
            target_schema=None,
            item_context=False,
        )
        _validate_rules(
            operation.response_mapping,
            source_format=operation.response_format,
            source_schema=None,
            target_schema=(response_model,),
            item_context=False,
        )
        _validate_error_detection(operation)


def _validate_placeholders(path_template: str, request_model: type[BaseModel]) -> None:
    for placeholder in _PATH_PLACEHOLDER.findall(path_template):
        if placeholder not in request_model.model_fields:
            raise PathError("Path template references an unknown request field.")


def _validate_error_detection(operation: OperationConfig) -> None:
    detection = operation.error_detection
    if detection is None:
        return
    paths = [detection.error_code_path, detection.error_message_path]
    if detection.success_expr is not None:
        paths.append(detection.success_expr.source)
    for path in paths:
        if path is not None:
            _validate_source_syntax(path, operation.response_format, item_context=False)


def _validate_rules(
    rules: Sequence[MappingRule],
    *,
    source_format: ResponseFormat,
    source_schema: tuple[Any, ...] | None,
    target_schema: tuple[Any, ...] | None,
    item_context: bool,
) -> None:
    targets: list[tuple[str, ...]] = []
    for rule in rules:
        target_tokens = decode_json_pointer(rule.target)
        _check_target_conflict(targets, target_tokens)
        targets.append(target_tokens)
        if isinstance(rule, FieldRule):
            source_state = _field_source_state(
                rule,
                source_format=source_format,
                source_schema=source_schema,
                item_context=item_context,
            )
            result_state = _validate_pipeline(
                source_state,
                rule.transformers,
                source_format=source_format,
                source_schema=source_schema,
                item_context=item_context,
            )
            if target_schema is not None:
                target = _target_at_pointer(target_schema, target_tokens)
                _validate_target_compatibility(result_state, target)
            continue

        source_items = _validate_collection_source(
            rule,
            source_format=source_format,
            source_schema=source_schema,
            item_context=item_context,
        )
        target_items = (
            _collection_item_annotations(_schema_at_pointer(target_schema, target_tokens))
            if target_schema is not None
            else None
        )
        _validate_rules(
            rule.item_mapping,
            source_format=source_format,
            source_schema=source_items,
            target_schema=target_items,
            item_context=True,
        )


def _check_target_conflict(existing: list[tuple[str, ...]], candidate: tuple[str, ...]) -> None:
    for target in existing:
        shared = min(len(target), len(candidate))
        if target[:shared] == candidate[:shared]:
            raise PathError("Mapping targets overlap within one scope.")


def _field_source_state(
    rule: FieldRule,
    *,
    source_format: ResponseFormat,
    source_schema: tuple[Any, ...] | None,
    item_context: bool,
) -> _TypeState:
    if "value" in rule.model_fields_set:
        return _literal_state(rule.value)
    if rule.source is None:
        raise PathError("Field source is missing.")
    _validate_source_syntax(rule.source, source_format, item_context=item_context)
    if source_schema is not None:
        resolution = _resolve_schema_json_path(source_schema, rule.source)
        state = _annotation_state(resolution.annotations)
        if resolution.missing:
            state = _TypeState(state.kinds | {_Kind.MISSING})
        return state
    if source_format is ResponseFormat.XML:
        return _TypeState(frozenset({_Kind.STRING, _Kind.MISSING}))
    return _TypeState(frozenset({_Kind.UNKNOWN, _Kind.MISSING}))


def _validate_collection_source(
    rule: CollectionRule,
    *,
    source_format: ResponseFormat,
    source_schema: tuple[Any, ...] | None,
    item_context: bool,
) -> tuple[Any, ...] | None:
    if source_format is ResponseFormat.XML:
        _, attribute = parse_xpath(rule.source, item_context=item_context)
        if attribute is not None:
            raise PathError("Collection XPath must select elements.")
    else:
        parse_json_path(rule.source)
    if source_schema is None:
        return None
    annotations = _schema_at_json_path(source_schema, rule.source)
    return _collection_item_annotations(annotations)


def _validate_source_syntax(
    path: str, source_format: ResponseFormat, *, item_context: bool
) -> None:
    if source_format is ResponseFormat.JSON:
        parse_json_path(path)
    else:
        parse_xpath(path, item_context=item_context)


def _schema_at_json_path(schema: tuple[Any, ...], path: str) -> tuple[Any, ...]:
    return _resolve_schema_json_path(schema, path).annotations


def _resolve_schema_json_path(schema: tuple[Any, ...], path: str) -> _SchemaResolution:
    annotations = schema
    missing = False
    for token in parse_json_path(path):
        if _Kind.NULL in _annotation_state(annotations).kinds or (
            isinstance(token, int) and _index_may_be_missing(annotations, token)
        ):
            missing = True
        annotations = _advance_schema(annotations, token)
    return _SchemaResolution(annotations, missing)


def _index_may_be_missing(annotations: tuple[Any, ...], index: int) -> bool:
    minimum_lengths = [
        minimum for annotation in annotations for minimum in _list_minimum_lengths(annotation)
    ]
    return not minimum_lengths or any(index >= minimum for minimum in minimum_lengths)


def _list_minimum_lengths(annotation: Any) -> list[int]:
    origin = get_origin(annotation)
    if origin is Annotated:
        arguments = get_args(annotation)
        base = arguments[0]
        if get_origin(base) is list:
            minimum = max(
                (
                    value
                    for metadata in arguments[1:]
                    if (value := getattr(metadata, "min_length", None)) is not None
                ),
                default=0,
            )
            return [minimum]
        return _list_minimum_lengths(base)
    if origin in {UnionType, Union}:
        return [
            minimum
            for argument in get_args(annotation)
            if argument is not type(None)
            for minimum in _list_minimum_lengths(argument)
        ]
    if origin is list:
        return [0]
    return []


def _schema_at_pointer(schema: tuple[Any, ...], tokens: tuple[str, ...]) -> tuple[Any, ...]:
    annotations = schema
    for token in tokens:
        annotations = _advance_schema(annotations, token)
    return annotations


def _target_at_pointer(schema: tuple[Any, ...], tokens: tuple[str, ...]) -> _TargetResolution:
    annotations = schema
    fields: tuple[tuple[type[BaseModel], str], ...] = ()
    for index, token in enumerate(tokens):
        if index == len(tokens) - 1 and isinstance(token, str):
            fields = tuple(
                (annotation, token)
                for annotation in _flatten_annotations(annotations)
                if isinstance(annotation, type)
                and issubclass(annotation, BaseModel)
                and token in annotation.model_fields
            )
        annotations = _advance_schema(annotations, token)
    return _TargetResolution(annotations, fields)


def _advance_schema(annotations: tuple[Any, ...], token: str | int) -> tuple[Any, ...]:
    advanced: list[Any] = []
    for annotation in _flatten_annotations(annotations):
        origin = get_origin(annotation)
        if isinstance(token, int) and origin is list:
            advanced.append(get_args(annotation)[0])
        elif (
            isinstance(token, str)
            and isinstance(annotation, type)
            and issubclass(annotation, BaseModel)
        ):
            field = annotation.model_fields.get(token)
            if field is not None:
                advanced.append(_field_annotation(field))
    if not advanced:
        raise PathError("Path is outside the canonical schema scope.")
    return tuple(advanced)


def _field_annotation(field: FieldInfo) -> Any:
    if not field.metadata:
        return field.annotation
    return cast(Any, Annotated)[field.annotation, *field.metadata]


def _flatten_annotations(annotations: tuple[Any, ...]) -> tuple[Any, ...]:
    flattened: list[Any] = []
    pending = list(annotations)
    while pending:
        annotation = pending.pop()
        origin = get_origin(annotation)
        if origin is Annotated:
            pending.append(get_args(annotation)[0])
        elif origin in {UnionType, Union}:
            pending.extend(
                argument for argument in get_args(annotation) if argument is not type(None)
            )
        elif annotation is not type(None):
            flattened.append(annotation)
    return tuple(flattened)


def _collection_item_annotations(annotations: tuple[Any, ...]) -> tuple[Any, ...]:
    items: list[Any] = []
    flattened = _flatten_annotations(annotations)
    for annotation in flattened:
        if get_origin(annotation) is not list:
            raise PathError("Canonical collection path does not select an array.")
        items.append(get_args(annotation)[0])
    if not items:
        raise PathError("Canonical collection path does not select an array.")
    return tuple(items)


def _annotation_state(annotations: tuple[Any, ...]) -> _TypeState:
    kinds: set[_Kind] = set()
    for annotation in annotations:
        kinds.update(_annotation_kinds(annotation))
    return _TypeState(frozenset(kinds))


def _annotation_kinds(annotation: Any) -> set[_Kind]:
    origin = get_origin(annotation)
    if origin is Annotated:
        return _annotation_kinds(get_args(annotation)[0])
    if origin in {UnionType, Union}:
        result: set[_Kind] = set()
        for argument in get_args(annotation):
            result.update(_annotation_kinds(argument))
        return result
    if origin is list:
        return {_Kind.ARRAY}
    if annotation is type(None):
        return {_Kind.NULL}
    if isinstance(annotation, type) and issubclass(annotation, StrEnum):
        return {_Kind.STRING}
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return {_Kind.OBJECT}
    if annotation is str or annotation is Decimal:
        return {_Kind.STRING}
    if annotation is bool:
        return {_Kind.BOOLEAN}
    if annotation is int:
        return {_Kind.INTEGER}
    if annotation is float:
        return {_Kind.FLOAT}
    if annotation is datetime:
        return {_Kind.STRING}
    return {_Kind.UNKNOWN}


def _literal_state(value: object) -> _TypeState:
    return _TypeState(frozenset({_literal_kind(value)}), value)


def _literal_kind(value: object) -> _Kind:
    if value is None:
        return _Kind.NULL
    if isinstance(value, bool):
        return _Kind.BOOLEAN
    if isinstance(value, int):
        return _Kind.INTEGER
    if isinstance(value, float):
        return _Kind.FLOAT
    if isinstance(value, str):
        return _Kind.STRING
    if isinstance(value, list):
        return _Kind.ARRAY
    return _Kind.OBJECT


def _validate_pipeline(
    state: _TypeState,
    transformers: list[Transformer],
    *,
    source_format: ResponseFormat,
    source_schema: tuple[Any, ...] | None,
    item_context: bool,
) -> _TypeState:
    current = state
    for transformer in transformers:
        if isinstance(transformer, UpperTransformer):
            _require_possible(current, {_Kind.STRING})
            current = _TypeState(frozenset({_Kind.STRING}))
        elif isinstance(transformer, CastTransformer):
            _validate_known_cast(current, transformer.target_type)
            accepted = {
                "str": {_Kind.STRING, _Kind.INTEGER, _Kind.FLOAT, _Kind.BOOLEAN},
                "int": {_Kind.STRING, _Kind.INTEGER, _Kind.FLOAT},
                "float": {_Kind.STRING, _Kind.INTEGER, _Kind.FLOAT},
                "bool": {_Kind.STRING, _Kind.BOOLEAN},
            }[transformer.target_type]
            _require_possible(current, accepted)
            output_kind = {
                "str": _Kind.STRING,
                "int": _Kind.INTEGER,
                "float": _Kind.FLOAT,
                "bool": _Kind.BOOLEAN,
            }[transformer.target_type]
            current = _TypeState(frozenset({output_kind}))
        elif isinstance(transformer, UnitConvertTransformer):
            _validate_unit_parameters(
                transformer,
                source_format=source_format,
                source_schema=source_schema,
                item_context=item_context,
            )
            _require_possible(current, {_Kind.INTEGER, _Kind.FLOAT})
            current = _TypeState(frozenset({_Kind.FLOAT}))
        elif isinstance(transformer, DateFormatTransformer):
            if transformer.input_format == "datetime":
                accepted_date_inputs = {_Kind.DATETIME}
            elif transformer.input_format in {"unix_s", "unix_ms"}:
                accepted_date_inputs = {_Kind.INTEGER}
            else:
                accepted_date_inputs = {_Kind.STRING}
            _require_possible(current, accepted_date_inputs)
            output = (
                _Kind.INTEGER
                if transformer.output_format in {"unix_s", "unix_ms"}
                else _Kind.STRING
            )
            current = _TypeState(frozenset({output}))
        elif isinstance(transformer, DefaultTransformer):
            default_state = _literal_state(transformer.value)
            if current.literal is None or (
                _Kind.MISSING in current.kinds and len(current.kinds) == 1
            ):
                current = default_state
            elif current.literal is _UNKNOWN_LITERAL and current.kinds.intersection(
                {_Kind.NULL, _Kind.MISSING}
            ):
                retained = current.kinds - {_Kind.NULL, _Kind.MISSING}
                current = _TypeState(frozenset(retained | default_state.kinds))
        elif isinstance(transformer, EnumMapTransformer):
            current = _validate_enum_map(current, transformer)
    return current


def _require_possible(state: _TypeState, accepted: set[_Kind]) -> None:
    substantive = state.kinds - {_Kind.NULL, _Kind.MISSING}
    known = substantive - {_Kind.UNKNOWN}
    if known and not known.issubset(accepted):
        raise PathError("Transformer pipeline has a statically incompatible input type.")
    if not known and _Kind.UNKNOWN not in substantive:
        raise PathError("Transformer pipeline has a statically incompatible input type.")


def _validate_known_cast(state: _TypeState, target: str) -> None:
    if state.literal is _UNKNOWN_LITERAL:
        return
    value = state.literal
    compatible = False
    if target == "str":
        compatible = isinstance(value, (str, bool, int, float)) and not (
            isinstance(value, float) and not math.isfinite(value)
        )
    elif target == "int":
        compatible = (
            (isinstance(value, int) and not isinstance(value, bool))
            or (isinstance(value, float) and math.isfinite(value) and value.is_integer())
            or (
                isinstance(value, str)
                and len(value) <= MAX_PATH_LENGTH
                and bool(_SIGNED_INTEGER.fullmatch(value))
            )
        )
    elif target == "float":
        compatible = _is_float_cast_literal(value)
    elif target == "bool":
        compatible = isinstance(value, bool) or (
            isinstance(value, str) and value in {"true", "false"}
        )
    if not compatible:
        raise PathError("Cast transformer has a statically incompatible literal.")


def _is_float_cast_literal(value: object) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return not isinstance(value, float) or math.isfinite(value)
    if not isinstance(value, str):
        return False
    if len(value) > MAX_PATH_LENGTH:
        return False
    if not _DECIMAL_FLOAT.fullmatch(value):
        return False
    try:
        return math.isfinite(float(value))
    except ValueError:
        return False


def _validate_unit_parameters(
    transformer: UnitConvertTransformer,
    *,
    source_format: ResponseFormat,
    source_schema: tuple[Any, ...] | None,
    item_context: bool,
) -> None:
    target_dimension = type(transformer.to_unit)
    if isinstance(transformer.from_unit, UnitSource):
        source = transformer.from_unit.source
        _validate_source_syntax(source, source_format, item_context=item_context)
        if source_schema is None:
            return
        annotations = _flatten_annotations(_schema_at_json_path(source_schema, source))
        dimensions = {
            annotation for annotation in annotations if annotation in {WeightUnit, DimensionUnit}
        }
        if not dimensions or target_dimension not in dimensions:
            raise PathError("Dynamic unit source has an incompatible canonical unit dimension.")
    elif type(transformer.from_unit.value) is not target_dimension:
        raise PathError("Fixed unit conversion crosses physical dimensions.")


def _validate_enum_map(state: _TypeState, transformer: EnumMapTransformer) -> _TypeState:
    _require_possible(state, {_Kind.STRING, _Kind.INTEGER})
    if state.literal is not _UNKNOWN_LITERAL:
        for pair in transformer.mappings:
            if type(pair.from_) is type(state.literal) and pair.from_ == state.literal:
                return _literal_state(pair.to)
        raise PathError("Enum mapping has no entry for a known literal.")
    kinds = frozenset(_literal_kind(pair.to) for pair in transformer.mappings)
    return _TypeState(kinds)


def _validate_target_compatibility(state: _TypeState, target: _TargetResolution) -> None:
    source_kinds = state.kinds - {_Kind.MISSING}
    known_source_kinds = source_kinds - {_Kind.UNKNOWN}
    target_kinds = _target_state(target).kinds
    compatible_target_kinds = target_kinds | (
        {_Kind.INTEGER} if _Kind.FLOAT in target_kinds else set()
    )
    if known_source_kinds and not known_source_kinds.issubset(compatible_target_kinds):
        raise PathError("Transformer output is incompatible with the canonical target type.")
    if not known_source_kinds and _Kind.UNKNOWN not in source_kinds:
        raise PathError("Transformer output is incompatible with the canonical target type.")


def _target_state(target: _TargetResolution) -> _TypeState:
    if target.fields:
        kinds: set[_Kind] = set()
        for model, field_name in target.fields:
            kinds.update(_target_field_kinds(model, field_name))
        return _TypeState(frozenset(kinds))
    return _target_annotation_state(target.annotations)


def _target_field_kinds(model: type[BaseModel], field_name: str) -> set[_Kind]:
    field = model.model_fields[field_name]
    annotation_kinds = _annotation_kinds(_field_annotation(field))
    if annotation_kinds == {_Kind.OBJECT} or annotation_kinds == {_Kind.ARRAY}:
        return annotation_kinds

    model_schema = cast(dict[str, Any], model.__pydantic_core_schema__)
    fields_container = cast(dict[str, Any], model_schema["schema"])
    while fields_container.get("type") != "model-fields":
        fields_container = cast(dict[str, Any], fields_container["schema"])
    fields_schema = fields_container["fields"]
    field_schema = cast(dict[str, Any], fields_schema)[field_name]
    validator = SchemaValidator(cast(Any, cast(dict[str, Any], field_schema)["schema"]))
    return _accepted_probe_kinds(validator, _field_annotation(field))


def _target_annotation_state(annotations: tuple[Any, ...]) -> _TypeState:
    kinds: set[_Kind] = set()
    for annotation in annotations:
        kinds.update(_target_annotation_kinds(annotation))
    return _TypeState(frozenset(kinds))


def _target_annotation_kinds(annotation: Any) -> set[_Kind]:
    origin = get_origin(annotation)
    if origin in {UnionType, Union}:
        result: set[_Kind] = set()
        for argument in get_args(annotation):
            result.update(_target_annotation_kinds(argument))
        return result
    base_annotation = get_args(annotation)[0] if origin is Annotated else annotation
    base_origin = get_origin(base_annotation)
    if base_origin is list:
        return {_Kind.ARRAY}
    if base_annotation is type(None):
        return {_Kind.NULL}
    if isinstance(base_annotation, type) and issubclass(base_annotation, StrEnum):
        return {_Kind.STRING}
    if isinstance(base_annotation, type) and issubclass(base_annotation, BaseModel):
        return {_Kind.OBJECT}

    return _accepted_probe_kinds(TypeAdapter(annotation), annotation)


def _accepted_probe_kinds(validator: Any, annotation: Any) -> set[_Kind]:
    string_probes = [
        "1",
        "value",
        "USD",
        "PDF",
        "UNKNOWN",
        "SUBMITTED",
        "https://example.com",
        "2026-01-02T03:04:05Z",
    ]
    for candidate in _flatten_annotations((annotation,)):
        if isinstance(candidate, type) and issubclass(candidate, StrEnum):
            string_probes.extend(member.value for member in candidate)

    probes: list[tuple[_Kind, object]] = [
        *[(_Kind.STRING, value) for value in string_probes],
        (_Kind.INTEGER, 1),
        (_Kind.FLOAT, 1.5),
        (_Kind.BOOLEAN, True),
        (_Kind.NULL, None),
        (_Kind.ARRAY, []),
        (_Kind.OBJECT, {}),
    ]
    accepted: set[_Kind] = set()
    for kind, value in probes:
        try:
            validator.validate_python(value)
        except (TypeError, ValueError):
            continue
        accepted.add(kind)
    return accepted or {_Kind.UNKNOWN}
