import json
from dataclasses import dataclass
from typing import Any, cast
from xml.etree.ElementTree import Element

from pydantic import BaseModel
from pydantic_core import PydanticSerializationError

from carrier_onboard.canonical import CanonicalRequest
from carrier_onboard.mapping.error_detection import (
    DetectionOutcome,
    DetectionStatus,
    evaluate_error_detection,
)
from carrier_onboard.mapping.errors import (
    ConfigurationError,
    ExecutionError,
    ExecutionErrorCode,
    TransformerError,
)
from carrier_onboard.mapping.models import (
    MAX_INPUT_DEPTH,
    MAX_PARSED_NODES,
    CarrierMappingConfig,
    FieldRule,
    MappingRule,
    MissingPolicy,
    NullPolicy,
    OperationConfig,
    OperationName,
    ResponseFormat,
    _check_parsed_nodes,
    _check_raw_nesting,
    _parse_float,
    _reject_constant,
    _reject_duplicate_keys,
)
from carrier_onboard.mapping.paths import (
    MAX_RAW_RESPONSE_BYTES,
    MISSING,
    PathError,
    PathLimitError,
    _insert_pointer,
    decode_json_pointer,
    parse_xml_document,
    resolve_json_collection,
    resolve_json_field,
    resolve_xml_collection,
    resolve_xml_field,
)
from carrier_onboard.mapping.transformers import apply_transformers
from carrier_onboard.mapping.validation import _OPERATION_MODELS, CanonicalResponse, validate_config

MAX_CANONICAL_REQUEST_BYTES = 2 * 1024 * 1024
MAX_JSON_OUTPUT_BYTES = 2 * 1024 * 1024
MAX_EVALUATIONS = 100_000


def _json_size(value: object) -> int:
    return len(
        json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    )


@dataclass
class _ExecutionBudget:
    evaluations: int = 0
    output_bytes: int = 2  # Root object braces.

    def charge_evaluations(self, amount: int) -> None:
        self.evaluations += amount
        if self.evaluations > MAX_EVALUATIONS:
            raise ExecutionError(
                ExecutionErrorCode.RESOURCE_LIMIT,
                "Mapping exceeds the cumulative evaluation limit.",
            )

    def reserve(self, size: int) -> None:
        self.output_bytes += size
        if self.output_bytes > MAX_JSON_OUTPUT_BYTES:
            raise ExecutionError(
                ExecutionErrorCode.RESOURCE_LIMIT,
                "Mapping exceeds the cumulative output growth limit.",
            )

    def reserve_member(self, key: str, comma: bool, value: object) -> None:
        self.reserve(int(comma) + _json_size(key) + 1 + _json_size(value))


def map_request(
    config: CarrierMappingConfig,
    operation: str,
    canonical_request: CanonicalRequest,
) -> dict[str, Any]:
    snapshot, operation_config, request_model, _ = _execution_context(config, operation)
    if type(canonical_request) is not request_model:
        raise ExecutionError(
            ExecutionErrorCode.INVALID_REQUEST,
            "Canonical request type does not match the operation.",
        )
    try:
        _precheck_request(canonical_request)
        data = canonical_request.model_dump(mode="python", warnings="error")
        request = request_model.model_validate(data)
        source = request.model_dump(mode="json", warnings="error")
        if _json_size(source) > MAX_CANONICAL_REQUEST_BYTES:
            raise ExecutionError(
                ExecutionErrorCode.RESOURCE_LIMIT,
                "Canonical request exceeds the representation limit.",
            )
    except ExecutionError:
        raise
    except Exception:
        raise ExecutionError(
            ExecutionErrorCode.INVALID_REQUEST, "Invalid canonical request."
        ) from None
    if request.carrier_code != snapshot.carrier_code:
        raise ExecutionError(
            ExecutionErrorCode.INVALID_REQUEST,
            "Canonical request carrier does not match configuration.",
        )
    return _execute_rules(operation_config.request_mapping, source, ResponseFormat.JSON)


def _check_output(model: BaseModel) -> None:
    # Canonical defaults and repeated diagnostic fields can expand the serialized result.
    if len(model.model_dump_json().encode("utf-8")) > MAX_JSON_OUTPUT_BYTES:
        raise ExecutionError(
            ExecutionErrorCode.RESOURCE_LIMIT, "Serialized result exceeds the JSON output limit."
        )


def _detect(operation: OperationConfig, document: object) -> DetectionOutcome:
    outcome = evaluate_error_detection(
        operation.error_detection, document, operation.response_format
    )
    try:
        _check_output(outcome)
    except (PydanticSerializationError, UnicodeEncodeError):
        return DetectionOutcome(status=DetectionStatus.DETECTION_ERROR)
    return outcome


def map_response(
    config: CarrierMappingConfig,
    operation: str,
    raw_response: str,
) -> CanonicalResponse | DetectionOutcome:
    _, operation_config, _, response_model = _execution_context(config, operation)
    document = _parse_response(raw_response, operation_config.response_format)
    detection = _detect(operation_config, document)
    if detection.status in {DetectionStatus.BUSINESS_FAILURE, DetectionStatus.DETECTION_ERROR}:
        return detection

    mapped = _execute_rules(
        operation_config.response_mapping,
        document,
        operation_config.response_format,
    )
    try:
        response = response_model.model_validate(mapped)
    except (TypeError, ValueError, OverflowError):
        raise ExecutionError(
            ExecutionErrorCode.CANONICAL_VALIDATION,
            "Mapped response does not satisfy the canonical response contract.",
        ) from None
    try:
        _check_output(response)
    except (PydanticSerializationError, UnicodeEncodeError):
        raise ExecutionError(
            ExecutionErrorCode.CANONICAL_VALIDATION, "Canonical response cannot be serialized."
        ) from None
    return response


def detect_error(
    config: CarrierMappingConfig,
    operation: str,
    raw_response: str,
) -> DetectionOutcome:
    _, operation_config, _, _ = _execution_context(config, operation)
    document = _parse_response(raw_response, operation_config.response_format)
    return _detect(operation_config, document)


def _execution_context(
    config: CarrierMappingConfig,
    operation: str,
) -> tuple[
    CarrierMappingConfig,
    OperationConfig,
    type[CanonicalRequest],
    type[CanonicalResponse],
]:
    snapshot = validate_config(config)
    if not isinstance(operation, str) or operation not in _OPERATION_MODELS:
        raise ExecutionError(
            ExecutionErrorCode.INVALID_OPERATION,
            "Operation is not a supported canonical operation.",
        )
    operation_config = snapshot.operations.get(cast(OperationName, operation))
    if operation_config is None:
        raise ExecutionError(
            ExecutionErrorCode.INVALID_OPERATION,
            "Operation is not configured.",
        )
    request_model, response_model = _OPERATION_MODELS[operation]
    return snapshot, operation_config, request_model, response_model


def _precheck_request(request: CanonicalRequest) -> None:
    # Reject oversized or cyclic mutated requests before Pydantic materializes a copy.
    remaining = MAX_PARSED_NODES
    characters = 0
    pending: list[tuple[object, int]] = [(request, 1)]
    while pending:
        value, depth = pending.pop()
        remaining -= 1
        if isinstance(value, BaseModel):
            value = vars(value)
        if isinstance(value, (list, dict, tuple)):
            if depth > MAX_INPUT_DEPTH or len(value) + len(pending) > remaining:
                raise ExecutionError(
                    ExecutionErrorCode.RESOURCE_LIMIT,
                    "Canonical request exceeds structural limits.",
                )
            children = value.values() if isinstance(value, dict) else value
            pending.extend((child, depth + 1) for child in children)
        elif isinstance(value, str):
            characters += len(value)
            if characters > MAX_CANONICAL_REQUEST_BYTES:
                raise ExecutionError(
                    ExecutionErrorCode.RESOURCE_LIMIT,
                    "Canonical request exceeds the representation limit.",
                )


def _parse_response(raw_response: str, response_format: ResponseFormat) -> object:
    if not isinstance(raw_response, str):
        raise ExecutionError(
            ExecutionErrorCode.INVALID_INPUT,
            "Raw response input must be text.",
        )
    if len(raw_response) > MAX_RAW_RESPONSE_BYTES:
        raise ExecutionError(
            ExecutionErrorCode.RESOURCE_LIMIT,
            "Raw response exceeds the input limit.",
        )
    try:
        encoded_size = len(raw_response.encode("utf-8"))
    except UnicodeEncodeError:
        raise ExecutionError(
            ExecutionErrorCode.INVALID_INPUT,
            "Raw response must be valid UTF-8 text.",
        ) from None
    if encoded_size > MAX_RAW_RESPONSE_BYTES:
        raise ExecutionError(
            ExecutionErrorCode.RESOURCE_LIMIT,
            "Raw response exceeds the input limit.",
        )
    if response_format is ResponseFormat.XML:
        try:
            return parse_xml_document(raw_response)
        except PathError as error:
            code = (
                ExecutionErrorCode.RESOURCE_LIMIT
                if isinstance(error, PathLimitError)
                else ExecutionErrorCode.PARSING_FAILURE
            )
            raise ExecutionError(code, "Raw XML response could not be parsed safely.") from None

    try:
        _check_raw_nesting(raw_response)
        document = json.loads(
            raw_response,
            object_pairs_hook=_reject_duplicate_keys,
            parse_float=_parse_float,
            parse_constant=_reject_constant,
        )
        _check_parsed_nodes(document)
    except ConfigurationError:
        raise ExecutionError(
            ExecutionErrorCode.RESOURCE_LIMIT, "Raw JSON response exceeds structural limits."
        ) from None
    except (json.JSONDecodeError, RecursionError, ValueError, OverflowError):
        raise ExecutionError(
            ExecutionErrorCode.PARSING_FAILURE,
            "Raw JSON response could not be parsed safely.",
        ) from None

    return document


def _execute_rules(
    rules: list[MappingRule],
    source: object,
    source_format: ResponseFormat,
) -> dict[str, Any]:
    budget = _ExecutionBudget()
    output: dict[str, Any] = {}
    try:
        for rule in rules:
            budget.charge_evaluations(1)
            if isinstance(rule, FieldRule):
                value = _execute_field(rule, source, source_format, False, budget)
                if value is not MISSING:
                    _write_output(output, rule.target, value, budget)
                continue

            items = _resolve_collection(source, rule.source, source_format, False)
            mapped_items: list[dict[str, Any]] = []
            _insert_pointer(
                output,
                decode_json_pointer(rule.target),
                mapped_items,
                reserve=budget.reserve_member,
            )
            for item in items:
                budget.reserve(2 + int(bool(mapped_items)))
                mapped_item: dict[str, Any] = {}
                for item_rule in rule.item_mapping:
                    budget.charge_evaluations(1)
                    value = _execute_field(item_rule, item, source_format, True, budget)
                    if value is not MISSING:
                        _write_output(mapped_item, item_rule.target, value, budget)
                mapped_items.append(mapped_item)

        return output
    except ExecutionError:
        raise
    except TransformerError:
        raise ExecutionError(
            ExecutionErrorCode.TRANSFORMER_FAILURE,
            "A configured transformer could not process its input.",
        ) from None
    except PathLimitError:
        raise ExecutionError(
            ExecutionErrorCode.RESOURCE_LIMIT, "Collection exceeds the item limit."
        ) from None
    except PathError:
        raise ExecutionError(
            ExecutionErrorCode.PATH_FAILURE,
            "A configured mapping path could not be resolved or written.",
        ) from None
    except Exception:
        raise ExecutionError(
            ExecutionErrorCode.PATH_FAILURE,
            "Mapping execution failed safely.",
        ) from None


def _execute_field(
    rule: FieldRule,
    source: object,
    source_format: ResponseFormat,
    item_context: bool,
    budget: _ExecutionBudget,
) -> object:
    value = (
        rule.value
        if "value" in rule.model_fields_set
        else _resolve_field(source, cast(str, rule.source), source_format, item_context)
    )
    budget.charge_evaluations(len(rule.transformers))
    value = apply_transformers(
        value,
        rule.transformers,
        resolve_source=lambda path: _resolve_field(source, path, source_format, item_context),
    )
    if value is MISSING:
        if rule.on_missing is MissingPolicy.OMIT:
            return MISSING
        raise ExecutionError(
            ExecutionErrorCode.POLICY_FAILURE,
            "Required mapping source is missing after transformation.",
        )
    if value is None:
        if rule.on_null is NullPolicy.OMIT:
            return MISSING
        if rule.on_null is NullPolicy.ERROR:
            raise ExecutionError(
                ExecutionErrorCode.POLICY_FAILURE,
                "Mapping source is null after transformation.",
            )
    return value


def _resolve_field(
    source: object,
    path: str,
    source_format: ResponseFormat,
    item_context: bool,
) -> object:
    if source_format is ResponseFormat.JSON:
        return resolve_json_field(source, path)
    if not isinstance(source, Element):
        raise PathError("Invalid XML mapping context.")
    return resolve_xml_field(source, path, item_context=item_context)


def _resolve_collection(
    source: object,
    path: str,
    source_format: ResponseFormat,
    item_context: bool,
) -> list[object]:
    if source_format is ResponseFormat.JSON:
        return resolve_json_collection(source, path)
    if not isinstance(source, Element):
        raise PathError("Invalid XML mapping context.")
    return list(resolve_xml_collection(source, path, item_context=item_context))


def _write_output(
    output: dict[str, Any],
    pointer: str,
    value: object,
    budget: _ExecutionBudget,
) -> None:
    # Values are read-only through the pipeline. Copy only after reserving their encoded size.
    tokens = decode_json_pointer(pointer)
    _insert_pointer(output, tokens, value, copy_value=True, reserve=budget.reserve_member)
