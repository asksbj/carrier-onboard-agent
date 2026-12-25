from enum import StrEnum
from typing import cast
from xml.etree.ElementTree import Element

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from carrier_onboard.mapping.models import ErrorDetectionConfig, PredicateOperator, ResponseFormat
from carrier_onboard.mapping.paths import MISSING, PathError, resolve_json_field, resolve_xml_field


class DetectionStatus(StrEnum):
    SKIPPED = "skipped"
    SUCCESS = "success"
    BUSINESS_FAILURE = "business_failure"
    DETECTION_ERROR = "detection_error"


class DetectionOutcome(BaseModel):
    """Structured detector decision; carrier diagnostics remain untrusted result data."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: DetectionStatus
    error_code: StrictStr | StrictInt | None = Field(default=None, repr=False)
    error_message: StrictStr | None = Field(default=None, repr=False)


def evaluate_error_detection(
    detection: ErrorDetectionConfig | None,
    document: object,
    response_format: ResponseFormat,
) -> DetectionOutcome:
    if detection is None:
        return DetectionOutcome(status=DetectionStatus.SKIPPED)

    try:
        if detection.success_expr is not None:
            predicate = detection.success_expr
            actual = _resolve(document, predicate.source, response_format)
            decision = _evaluate_predicate(actual, predicate.operator, predicate.value)
            if decision is None:
                return DetectionOutcome(status=DetectionStatus.DETECTION_ERROR)
            if decision:
                return DetectionOutcome(status=DetectionStatus.SUCCESS)
            return _failure_outcome(detection, document, response_format)

        if detection.error_code_path is None:
            return DetectionOutcome(status=DetectionStatus.DETECTION_ERROR)
        code = _resolve(document, detection.error_code_path, response_format)
        if code is MISSING or code is None:
            return DetectionOutcome(status=DetectionStatus.SUCCESS)
        if not _valid_error_code(code):
            return DetectionOutcome(status=DetectionStatus.DETECTION_ERROR)
        return _failure_outcome(detection, document, response_format, error_code=code)
    except PathError:
        return DetectionOutcome(status=DetectionStatus.DETECTION_ERROR)


def _resolve(document: object, path: str, response_format: ResponseFormat) -> object:
    if response_format is ResponseFormat.JSON:
        return resolve_json_field(document, path)
    if not isinstance(document, Element):
        raise PathError("Detector received an invalid XML document.")
    return resolve_xml_field(document, path)


def _evaluate_predicate(
    actual: object,
    operator: PredicateOperator,
    expected: object,
) -> bool | None:
    if operator is PredicateOperator.EXISTS:
        return actual is not MISSING
    if operator is PredicateOperator.NOT_EXISTS:
        return actual is MISSING
    if actual is MISSING or type(actual) not in {str, int, float, bool, type(None)}:
        return None
    if operator is PredicateOperator.IN:
        if not isinstance(expected, list) or not expected:
            return None
        if type(actual) is not type(expected[0]):
            return None
        return actual in expected
    if type(actual) is not type(expected):
        return None
    if operator is PredicateOperator.EQ:
        return actual == expected
    if operator is PredicateOperator.NE:
        return actual != expected
    return None


def _failure_outcome(
    detection: ErrorDetectionConfig,
    document: object,
    response_format: ResponseFormat,
    *,
    error_code: object = MISSING,
) -> DetectionOutcome:
    if error_code is MISSING and detection.error_code_path is not None:
        error_code = _resolve(document, detection.error_code_path, response_format)
    if error_code is not MISSING and error_code is not None and not _valid_error_code(error_code):
        return DetectionOutcome(status=DetectionStatus.DETECTION_ERROR)

    message: object = MISSING
    if detection.error_message_path is not None:
        message = _resolve(document, detection.error_message_path, response_format)
    if message is not MISSING and message is not None and not isinstance(message, str):
        return DetectionOutcome(status=DetectionStatus.DETECTION_ERROR)

    return DetectionOutcome(
        status=DetectionStatus.BUSINESS_FAILURE,
        error_code=None if error_code is MISSING else cast(str | int | None, error_code),
        error_message=None if message is MISSING else cast(str | None, message),
    )


def _valid_error_code(value: object) -> bool:
    return (isinstance(value, str) and bool(value)) or (
        isinstance(value, int) and not isinstance(value, bool)
    )
