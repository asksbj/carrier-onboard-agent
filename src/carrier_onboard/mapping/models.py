import json
import math
import re
from enum import StrEnum
from typing import Annotated, Any, Literal, Self, cast
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
    model_serializer,
    model_validator,
)

from carrier_onboard.canonical import DimensionUnit, WeightUnit
from carrier_onboard.canonical.common import validate_http_url
from carrier_onboard.mapping.errors import ConfigurationError, ConfigurationErrorCode

MAX_RAW_JSON_BYTES = 256 * 1024
MAX_INPUT_DEPTH = 40
MAX_PARSED_NODES = 50_000
MAX_PATH_LENGTH = 512
MAX_TARGET_DEPTH = 20
MAX_RULES_PER_OPERATION = 200
MAX_TRANSFORMERS_PER_FIELD = 10

_ENV_REFERENCE = re.compile(r"env:[A-Za-z_][A-Za-z0-9_]*\Z")
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
_PATH_TEMPLATE_PLACEHOLDER = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*\}")
_APPROVED_DATE_DIRECTIVES = frozenset("YmdHMSfz")

type JsonScalar = StrictStr | StrictInt | StrictFloat | StrictBool | None
type JsonValue = JsonScalar | list[JsonValue] | dict[str, JsonValue]
type ComparisonValue = JsonScalar | list[JsonScalar]
type Unit = WeightUnit | DimensionUnit


class MappingModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


def _validate_nonblank_path(value: str) -> str:
    if not value.strip():
        raise ValueError("Path must not be blank.")
    if len(value) > MAX_PATH_LENGTH:
        raise ValueError("Path exceeds the structural length limit.")
    return value


def _validate_target_path(value: str) -> str:
    _validate_nonblank_path(value)
    if not value.startswith("/"):
        raise ValueError("Target paths must start with '/'.")
    if len(value.split("/")) - 1 > MAX_TARGET_DEPTH:
        raise ValueError("Target path exceeds the structural depth limit.")
    return value


class BearerAuth(MappingModel):
    type: Literal["bearer"]
    credential: str

    @field_validator("credential")
    @classmethod
    def validate_credential(cls, value: str) -> str:
        if not _ENV_REFERENCE.fullmatch(value):
            raise ValueError("Credential must be an environment-variable reference.")
        return value


class HmacSha256Auth(MappingModel):
    type: Literal["hmac_sha256"]
    credential: str

    @field_validator("credential")
    @classmethod
    def validate_credential(cls, value: str) -> str:
        if not _ENV_REFERENCE.fullmatch(value):
            raise ValueError("Credential must be an environment-variable reference.")
        return value


class CustomHeaderAuth(MappingModel):
    type: Literal["custom_header"]
    credential: str
    header_name: str

    @field_validator("credential")
    @classmethod
    def validate_credential(cls, value: str) -> str:
        if not _ENV_REFERENCE.fullmatch(value):
            raise ValueError("Credential must be an environment-variable reference.")
        return value

    @field_validator("header_name")
    @classmethod
    def validate_header_name(cls, value: str) -> str:
        if not _HEADER_NAME.fullmatch(value):
            raise ValueError("Header name must use HTTP token syntax.")
        return value


AuthConfig = Annotated[
    BearerAuth | HmacSha256Auth | CustomHeaderAuth,
    Field(discriminator="type"),
]


class UpperTransformer(MappingModel):
    type: Literal["upper"]


class UnitSource(MappingModel):
    source: str

    _validate_source = field_validator("source")(_validate_nonblank_path)


class UnitValue(MappingModel):
    value: Unit


UnitFrom = UnitSource | UnitValue


class UnitConvertTransformer(MappingModel):
    type: Literal["unit_convert"]
    from_unit: UnitFrom
    to_unit: Unit


class DateFormatTransformer(MappingModel):
    type: Literal["date_format"]
    input_format: str
    output_format: str
    source_timezone: str | None = None
    target_timezone: str | None = None

    @field_validator("input_format")
    @classmethod
    def validate_input_format(cls, value: str) -> str:
        return cls._validate_format(value, allow_datetime=True)

    @field_validator("output_format")
    @classmethod
    def validate_output_format(cls, value: str) -> str:
        return cls._validate_format(value, allow_datetime=False)

    @field_validator("source_timezone", "target_timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if value != "UTC" and "/" not in value:
            raise ValueError("Timezone must be UTC or a slash-containing IANA identifier.")
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError("Timezone is not available through ZoneInfo.") from None
        return value

    @staticmethod
    def _validate_format(value: str, *, allow_datetime: bool) -> str:
        named = {"iso8601", "unix_s", "unix_ms"}
        if value in named or (allow_datetime and value == "datetime"):
            return value
        if value == "datetime":
            raise ValueError("datetime is an input-only named format.")
        found_directive = False
        index = 0
        while index < len(value):
            if value[index] != "%":
                index += 1
                continue
            if index + 1 >= len(value) or value[index + 1] not in _APPROVED_DATE_DIRECTIVES:
                raise ValueError("Custom date format contains an unsupported directive.")
            found_directive = True
            index += 2
        if not found_directive:
            raise ValueError("Custom date format must contain an approved directive.")
        return value


class DefaultTransformer(MappingModel):
    type: Literal["default"]
    value: JsonValue


class EnumMapPair(MappingModel):
    from_: StrictStr | StrictInt = Field(alias="from", serialization_alias="from")
    to: StrictStr | StrictInt

    model_config = ConfigDict(
        extra="forbid",
        allow_inf_nan=False,
        validate_by_alias=True,
        validate_by_name=False,
        serialize_by_alias=True,
    )


class EnumMapTransformer(MappingModel):
    type: Literal["enum_map"]
    mappings: Annotated[list[EnumMapPair], Field(min_length=1)]

    @field_validator("mappings")
    @classmethod
    def validate_unique_sources(cls, value: list[EnumMapPair]) -> list[EnumMapPair]:
        seen: set[tuple[type[str] | type[int], str | int]] = set()
        for pair in value:
            key = (type(pair.from_), pair.from_)
            if key in seen:
                raise ValueError("Enum mapping source keys must be unique by type and value.")
            seen.add(key)
        return value


class CastTransformer(MappingModel):
    type: Literal["cast"]
    target_type: Literal["str", "int", "float", "bool"]


Transformer = Annotated[
    UpperTransformer
    | UnitConvertTransformer
    | DateFormatTransformer
    | DefaultTransformer
    | EnumMapTransformer
    | CastTransformer,
    Field(discriminator="type"),
]


class MissingPolicy(StrEnum):
    ERROR = "error"
    OMIT = "omit"


class NullPolicy(StrEnum):
    ERROR = "error"
    OMIT = "omit"
    PRESERVE = "preserve"


class FieldRule(MappingModel):
    type: Literal["field"]
    source: str | None = None
    value: JsonValue = None
    target: str
    transformers: Annotated[list[Transformer], Field(max_length=MAX_TRANSFORMERS_PER_FIELD)] = (
        Field(default_factory=list)
    )
    on_missing: MissingPolicy = MissingPolicy.ERROR
    on_null: NullPolicy = NullPolicy.PRESERVE

    @field_validator("source")
    @classmethod
    def validate_source(cls, value: str | None) -> str | None:
        if value is not None:
            _validate_nonblank_path(value)
        return value

    _validate_target = field_validator("target")(_validate_target_path)

    @model_validator(mode="after")
    def validate_source_or_value(self) -> Self:
        has_source = "source" in self.model_fields_set
        has_value = "value" in self.model_fields_set
        if has_source == has_value:
            raise ValueError("Exactly one of source or value must be supplied.")
        if has_source and self.source is None:
            raise ValueError("Source must be a non-null path.")
        return self

    @model_serializer(mode="wrap")
    def serialize_rule(self, handler: Any) -> dict[str, Any]:
        serialized = cast(dict[str, Any], handler(self))
        if "value" not in self.model_fields_set:
            serialized.pop("value", None)
        if "source" not in self.model_fields_set:
            serialized.pop("source", None)
        return serialized


class CollectionRule(MappingModel):
    type: Literal["collection"]
    source: str
    target: str
    item_mapping: list[FieldRule]

    _validate_source = field_validator("source")(_validate_nonblank_path)
    _validate_target = field_validator("target")(_validate_target_path)


MappingRule = Annotated[FieldRule | CollectionRule, Field(discriminator="type")]


class PredicateOperator(StrEnum):
    EQ = "eq"
    NE = "ne"
    IN = "in"
    EXISTS = "exists"
    NOT_EXISTS = "not_exists"


class SuccessPredicate(MappingModel):
    source: str
    operator: PredicateOperator
    value: ComparisonValue = None

    _validate_source = field_validator("source")(_validate_nonblank_path)

    @model_validator(mode="after")
    def validate_operator_value(self) -> Self:
        has_value = "value" in self.model_fields_set
        if self.operator in {PredicateOperator.EXISTS, PredicateOperator.NOT_EXISTS}:
            if has_value:
                raise ValueError("Existence predicates must omit value.")
            return self
        if not has_value:
            raise ValueError("Comparison predicates require value.")
        if self.operator is PredicateOperator.IN:
            if not isinstance(self.value, list) or not self.value:
                raise ValueError("in predicates require a nonempty scalar list.")
            first_type = type(self.value[0])
            if any(type(item) is not first_type for item in self.value[1:]):
                raise ValueError("in predicate values must have one strict scalar type.")
        elif isinstance(self.value, list):
            raise ValueError("eq and ne predicates require a scalar value.")
        return self

    @model_serializer(mode="wrap")
    def serialize_predicate(self, handler: Any) -> dict[str, Any]:
        serialized = cast(dict[str, Any], handler(self))
        if "value" not in self.model_fields_set:
            serialized.pop("value", None)
        return serialized


class ErrorDetectionConfig(MappingModel):
    success_expr: SuccessPredicate | None = None
    error_code_path: str | None = None
    error_message_path: str | None = None

    @field_validator("error_code_path", "error_message_path")
    @classmethod
    def validate_optional_path(cls, value: str | None) -> str | None:
        if value is not None:
            _validate_nonblank_path(value)
        return value

    @model_validator(mode="after")
    def validate_detection_anchor(self) -> Self:
        if self.success_expr is None and self.error_code_path is None:
            raise ValueError("Error detection requires success_expr or error_code_path.")
        return self


class HttpMethod(StrEnum):
    GET = "GET"
    POST = "POST"
    PUT = "PUT"
    PATCH = "PATCH"
    DELETE = "DELETE"


class ContentType(StrEnum):
    JSON = "application/json"
    XML = "application/xml"
    FORM = "application/x-www-form-urlencoded"


class ResponseFormat(StrEnum):
    JSON = "json"
    XML = "xml"


def _is_sensitive_header(name: str) -> bool:
    normalized = name.lower()
    compact = normalized.replace("-", "").replace("_", "")
    return (
        normalized.endswith("authorization")
        or "apikey" in compact
        or "signature" in compact
        or normalized.endswith("-sign")
    )


def _validate_headers(value: dict[str, str]) -> dict[str, str]:
    for name, header_value in value.items():
        if not _HEADER_NAME.fullmatch(name):
            raise ValueError("Header names must use HTTP token syntax.")
        if "\r" in header_value or "\n" in header_value:
            raise ValueError("Header values must not contain line breaks.")
        is_placeholder = _is_approved_header_placeholder(header_value)
        if ("{" in header_value or "}" in header_value) and not is_placeholder:
            raise ValueError("Unsupported header interpolation.")
        if _is_sensitive_header(name) and not is_placeholder:
            raise ValueError("Sensitive headers require an approved placeholder.")
    return value


def _is_approved_header_placeholder(value: str) -> bool:
    return bool(_ENV_REFERENCE.fullmatch(value)) or value == "{signature}"


def _validate_path_template(value: str) -> str:
    if not value.startswith("/") or value.startswith("//"):
        raise ValueError("Path template must be an absolute path without an authority.")
    if len(value) > MAX_PATH_LENGTH:
        raise ValueError("Path template exceeds the structural length limit.")
    if "?" in value or "#" in value:
        raise ValueError("Path template must not contain a query or fragment.")
    without_placeholders = _PATH_TEMPLATE_PLACEHOLDER.sub("", value)
    if "{" in without_placeholders or "}" in without_placeholders:
        raise ValueError("Path template contains an unsupported placeholder.")
    return value


class OperationConfig(MappingModel):
    method: HttpMethod
    path_template: str
    content_type: ContentType
    response_format: ResponseFormat = ResponseFormat.JSON
    headers: dict[str, str] = Field(default_factory=dict)
    request_mapping: list[MappingRule]
    response_mapping: list[MappingRule]
    error_detection: ErrorDetectionConfig | None = None

    _validate_template = field_validator("path_template")(_validate_path_template)
    _validate_header_mapping = field_validator("headers")(_validate_headers)

    @model_validator(mode="after")
    def validate_rule_limit(self) -> Self:
        def count_rules(rules: list[MappingRule]) -> int:
            return sum(
                1 + (len(rule.item_mapping) if isinstance(rule, CollectionRule) else 0)
                for rule in rules
            )

        total_rules = count_rules(self.request_mapping) + count_rules(self.response_mapping)
        if total_rules > MAX_RULES_PER_OPERATION:
            raise ValueError("Operation exceeds the cumulative mapping rule limit.")
        return self


OperationName = Literal[
    "create_shipment",
    "get_label",
    "track_parcel",
    "cancel_shipment",
]


def _validate_base_url(value: str) -> str:
    if any(
        character.isspace() or ord(character) < 32 or ord(character) == 127 for character in value
    ):
        raise ValueError("Base URL must not contain whitespace or control characters.")
    validate_http_url(value)
    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except ValueError:
        raise ValueError("Base URL is invalid.") from None
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.netloc
        or parsed.hostname is None
    ):
        raise ValueError("Base URL must use HTTP or HTTPS with an authority.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Base URL must not contain credentials.")
    if "?" in value or "#" in value:
        raise ValueError("Base URL must not contain query parameters or fragments.")
    return value


class CarrierMappingConfig(MappingModel):
    carrier_code: str
    base_url: str
    auth: AuthConfig
    operations: Annotated[dict[OperationName, OperationConfig], Field(min_length=1)]

    @field_validator("carrier_code")
    @classmethod
    def validate_carrier_code(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Carrier code must not be blank.")
        return value

    _validate_url = field_validator("base_url")(_validate_base_url)

    @model_validator(mode="after")
    def validate_custom_auth_headers(self) -> Self:
        if not isinstance(self.auth, CustomHeaderAuth):
            return self
        auth_header_name = self.auth.header_name.casefold()
        for operation in self.operations.values():
            for header_name, header_value in operation.headers.items():
                if (
                    header_name.casefold() == auth_header_name
                    and not _is_approved_header_placeholder(header_value)
                ):
                    raise ValueError(
                        "Custom authentication headers require an approved placeholder."
                    )
        return self


class _DuplicateKeyError(ValueError):
    pass


class _NonFiniteNumberError(ValueError):
    pass


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateKeyError
        result[key] = value
    return result


def _parse_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise _NonFiniteNumberError
    return parsed


def _reject_constant(_: str) -> None:
    raise _NonFiniteNumberError


def _check_raw_nesting(raw_json: str) -> None:
    depth = 0
    in_string = False
    escaped = False
    for character in raw_json:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue
        if character == '"':
            in_string = True
        elif character in "[{":
            depth += 1
            if depth > MAX_INPUT_DEPTH:
                raise ConfigurationError(
                    ConfigurationErrorCode.RESOURCE_LIMIT,
                    "Configuration exceeds the input nesting limit.",
                )
        elif character in "]}":
            depth -= 1


def _check_parsed_nodes(document: Any) -> None:
    count = 0
    pending = [document]
    while pending:
        node = pending.pop()
        count += 1
        if count > MAX_PARSED_NODES:
            raise ConfigurationError(
                ConfigurationErrorCode.RESOURCE_LIMIT,
                "Configuration exceeds the parsed node limit.",
            )
        if isinstance(node, dict):
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)


def load_config(raw_json: str) -> CarrierMappingConfig:
    """Parse and fully validate untrusted JSON mapping configuration."""

    if not isinstance(raw_json, str):
        raise ConfigurationError(
            ConfigurationErrorCode.INVALID_INPUT,
            "Configuration input must be a JSON string.",
        )
    if len(raw_json) > MAX_RAW_JSON_BYTES:
        raise ConfigurationError(
            ConfigurationErrorCode.INPUT_TOO_LARGE,
            "Configuration exceeds the 256 KiB input limit.",
        )
    try:
        encoded_size = len(raw_json.encode("utf-8"))
    except UnicodeEncodeError:
        raise ConfigurationError(
            ConfigurationErrorCode.INVALID_INPUT,
            "Configuration input must be valid UTF-8 text.",
        ) from None
    if encoded_size > MAX_RAW_JSON_BYTES:
        raise ConfigurationError(
            ConfigurationErrorCode.INPUT_TOO_LARGE,
            "Configuration exceeds the 256 KiB input limit.",
        )
    _check_raw_nesting(raw_json)
    try:
        document = json.loads(
            raw_json,
            object_pairs_hook=_reject_duplicate_keys,
            parse_float=_parse_float,
            parse_constant=_reject_constant,
        )
    except (json.JSONDecodeError, RecursionError, ValueError, OverflowError):
        raise ConfigurationError(
            ConfigurationErrorCode.INVALID_JSON,
            "Configuration is not valid bounded JSON.",
        ) from None
    _check_parsed_nodes(document)
    try:
        config = CarrierMappingConfig.model_validate(document)
        from carrier_onboard.mapping.validation import _validate_semantics

        _validate_semantics(config)
    except (ValidationError, ValueError, TypeError):
        raise ConfigurationError(
            ConfigurationErrorCode.INVALID_CONFIG,
            "Configuration does not satisfy the structural or semantic mapping contract.",
        ) from None
    return config
