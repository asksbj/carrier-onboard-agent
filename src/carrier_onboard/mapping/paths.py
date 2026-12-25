import copy
import json
import re
from collections.abc import Callable
from typing import Any, Final, cast
from xml.etree.ElementTree import Element

import jsonpath
from defusedxml import ElementTree  # type: ignore[import-untyped]

from carrier_onboard.mapping.models import (
    MAX_INPUT_DEPTH,
    MAX_PARSED_NODES,
    MAX_PATH_LENGTH,
    MAX_TARGET_DEPTH,
)

MAX_RAW_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_COLLECTION_ITEMS = 1_000

MISSING: Final = object()

_JSON_MEMBER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_XML_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*\Z")


class PathError(ValueError):
    """Bounded internal path, parsing, or write failure."""


class PathLimitError(PathError):
    """A parsed document or selected collection exceeded its resource budget."""


def parse_json_path(path: str) -> tuple[str | int, ...]:
    """Validate the restricted RFC 9535 subset and return traversal tokens."""

    if not isinstance(path, str) or not path or len(path) > MAX_PATH_LENGTH:
        raise PathError("Invalid JSONPath syntax.")
    try:
        jsonpath.compile(path, strict=True)
    except Exception:
        raise PathError("Invalid JSONPath syntax.") from None
    if path[0] != "$":
        raise PathError("Invalid JSONPath syntax.")

    tokens: list[str | int] = []
    index = 1
    while index < len(path):
        if path[index] == ".":
            match = _JSON_MEMBER.match(path, index + 1)
            if match is None:
                raise PathError("Unsupported JSONPath syntax.")
            tokens.append(match.group())
            index = match.end()
            continue
        if path[index] != "[":
            raise PathError("Unsupported JSONPath syntax.")
        index += 1
        if index >= len(path):
            raise PathError("Unsupported JSONPath syntax.")
        if path[index] in {'"', "'"}:
            quote = path[index]
            index += 1
            start = index
            escaped = False
            while index < len(path):
                character = path[index]
                if escaped:
                    escaped = False
                elif character == "\\":
                    escaped = True
                elif character == quote:
                    break
                index += 1
            if index >= len(path):
                raise PathError("Unsupported JSONPath syntax.")
            tokens.append(_decode_jsonpath_member(path[start:index], quote))
            index += 1
        else:
            start = index
            while index < len(path) and path[index].isdigit():
                index += 1
            if start == index:
                raise PathError("Unsupported JSONPath syntax.")
            tokens.append(int(path[start:index]))
        if index >= len(path) or path[index] != "]":
            raise PathError("Unsupported JSONPath syntax.")
        index += 1
    return tuple(tokens)


def _decode_jsonpath_member(body: str, quote: str) -> str:
    if quote == '"':
        encoded = f'"{body}"'
    else:
        converted: list[str] = []
        index = 0
        while index < len(body):
            character = body[index]
            if character == '"':
                converted.append('\\"')
            elif character == "\\" and index + 1 < len(body) and body[index + 1] == "'":
                converted.append("'")
                index += 1
            else:
                converted.append(character)
            index += 1
        encoded = f'"{"".join(converted)}"'
    try:
        value = json.loads(encoded)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise PathError("Invalid JSONPath member.") from None
    if not isinstance(value, str):
        raise PathError("Invalid JSONPath member.")
    return value


def resolve_json_field(document: Any, path: str) -> Any:
    tokens = parse_json_path(path)
    # jsonpath treats string documents as serialized JSON, even for parsed item values.
    if isinstance(document, str):
        return MISSING if tokens else document
    try:
        matches = jsonpath.findall(path, document, strict=True)
    except Exception:
        raise PathError("JSONPath resolution failed.") from None
    if not matches:
        return MISSING
    if len(matches) != 1:
        raise PathError("Field path produced invalid cardinality.")
    return matches[0]


def resolve_json_collection(document: Any, path: str) -> list[Any]:
    value = resolve_json_field(document, path)
    if value is MISSING or not isinstance(value, list):
        raise PathError("Collection path must select one array.")
    if len(value) > MAX_COLLECTION_ITEMS:
        raise PathLimitError("Collection exceeds the item limit.")
    return value


def parse_xml_document(raw_xml: str) -> Element:
    if not isinstance(raw_xml, str):
        raise PathError("XML input must be text.")
    if len(raw_xml) > MAX_RAW_RESPONSE_BYTES:
        raise PathLimitError("XML input exceeds the response limit.")
    try:
        if len(raw_xml.encode("utf-8")) > MAX_RAW_RESPONSE_BYTES:
            raise PathLimitError("XML input exceeds the response limit.")
    except UnicodeEncodeError:
        raise PathError("XML input is not valid UTF-8 text.") from None
    try:
        root = ElementTree.fromstring(
            raw_xml,
            forbid_dtd=True,
            forbid_entities=True,
            forbid_external=True,
        )
    except Exception:
        raise PathError("XML parsing failed.") from None
    _validate_xml_tree_limits(root)
    return cast(Element, root)


def _validate_xml_tree_limits(root: Element) -> None:
    count = 0
    pending: list[tuple[Element, int]] = [(root, 1)]
    while pending:
        element, depth = pending.pop()
        count += 1
        if count > MAX_PARSED_NODES:
            raise PathLimitError("XML exceeds the parsed node limit.")
        if depth > MAX_INPUT_DEPTH:
            raise PathLimitError("XML exceeds the nesting limit.")
        pending.extend((child, depth + 1) for child in element)


def parse_xpath(path: str, *, item_context: bool) -> tuple[tuple[str, ...], str | None]:
    if not isinstance(path, str) or not path or len(path) > MAX_PATH_LENGTH:
        raise PathError("Invalid XPath syntax.")
    prefix = "./" if item_context else "/"
    if not path.startswith(prefix) or path.startswith("//"):
        raise PathError("Unsupported XPath syntax.")
    remainder = path[len(prefix) :]
    if not remainder or "//" in path:
        raise PathError("Unsupported XPath syntax.")
    parts = remainder.split("/")
    attribute: str | None = None
    if parts[-1].startswith("@"):
        attribute = parts.pop()[1:]
        if not attribute or not _XML_NAME.fullmatch(attribute):
            raise PathError("Unsupported XPath syntax.")
    if not parts or any(not _XML_NAME.fullmatch(part) for part in parts):
        raise PathError("Unsupported XPath syntax.")
    return tuple(parts), attribute


def _resolve_xml_nodes(
    root: Element, path: str, *, item_context: bool
) -> tuple[list[Element], str | None]:
    parts, attribute = parse_xpath(path, item_context=item_context)
    if item_context:
        nodes = [root]
    else:
        if root.tag != parts[0]:
            return [], attribute
        nodes = [root]
        parts = parts[1:]
    for part in parts:
        nodes = [child for node in nodes for child in node if child.tag == part]
    return nodes, attribute


def resolve_xml_field(root: Element, path: str, *, item_context: bool = False) -> object:
    nodes, attribute = _resolve_xml_nodes(root, path, item_context=item_context)
    if not nodes:
        return MISSING
    if len(nodes) != 1:
        raise PathError("Field path produced invalid cardinality.")
    element = nodes[0]
    if attribute is not None:
        return element.attrib.get(attribute, MISSING)
    if len(element):
        raise PathError("Complex XML elements are not scalar values.")
    return element.text or ""


def resolve_xml_collection(
    root: Element, path: str, *, item_context: bool = False
) -> list[Element]:
    nodes, attribute = _resolve_xml_nodes(root, path, item_context=item_context)
    if attribute is not None:
        raise PathError("Collection XPath must select elements.")
    if len(nodes) > MAX_COLLECTION_ITEMS:
        raise PathLimitError("Collection exceeds the item limit.")
    return nodes


def decode_json_pointer(pointer: str) -> tuple[str, ...]:
    if not isinstance(pointer, str) or not pointer or len(pointer) > MAX_PATH_LENGTH:
        raise PathError("Invalid JSON Pointer.")
    if not pointer.startswith("/"):
        raise PathError("Invalid JSON Pointer.")
    raw_tokens = pointer[1:].split("/")
    if len(raw_tokens) > MAX_TARGET_DEPTH:
        raise PathError("JSON Pointer exceeds the depth limit.")
    tokens: list[str] = []
    for raw_token in raw_tokens:
        decoded: list[str] = []
        index = 0
        while index < len(raw_token):
            if raw_token[index] != "~":
                decoded.append(raw_token[index])
                index += 1
                continue
            if index + 1 >= len(raw_token) or raw_token[index + 1] not in {"0", "1"}:
                raise PathError("JSON Pointer contains an invalid escape.")
            decoded.append("~" if raw_token[index + 1] == "0" else "/")
            index += 2
        tokens.append("".join(decoded))
    return tuple(tokens)


def write_json_pointer(document: dict[str, Any], pointer: str, value: Any) -> dict[str, Any]:
    if not isinstance(document, dict):
        raise PathError("Target document must be an object.")
    tokens = decode_json_pointer(pointer)
    try:
        result = copy.deepcopy(document)
        copied_value = copy.deepcopy(value)
    except Exception:
        raise PathError("Target write could not create a defensive copy.") from None
    _insert_pointer(result, tokens, copied_value)
    return result


def _insert_pointer(
    current: dict[str, Any],
    tokens: tuple[str, ...],
    value: object,
    *,
    copy_value: bool = False,
    reserve: Callable[[str, bool, object], None] | None = None,
) -> None:
    """Insert into an exclusively owned tree, reserving space for new members."""

    for token in tokens[:-1]:
        if token not in current:
            if reserve:
                reserve(token, bool(current), {})
            current[token] = {}
        child = current[token]
        if not isinstance(child, dict):
            raise PathError("Target write encountered an incompatible intermediate value.")
        current = child
    final = tokens[-1]
    if final in current:
        raise PathError("Target write would overwrite an existing value.")
    if reserve:
        reserve(final, bool(current), value)
    current[final] = copy.deepcopy(value) if copy_value else value
