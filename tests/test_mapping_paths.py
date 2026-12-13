from typing import Any

import pytest

from carrier_onboard.mapping.models import MAX_INPUT_DEPTH, MAX_PARSED_NODES
from carrier_onboard.mapping.paths import (
    MAX_COLLECTION_ITEMS,
    MAX_RAW_RESPONSE_BYTES,
    MISSING,
    PathError,
    decode_json_pointer,
    parse_json_path,
    parse_xml_document,
    parse_xpath,
    resolve_json_collection,
    resolve_json_field,
    resolve_xml_collection,
    resolve_xml_field,
    write_json_pointer,
)


@pytest.mark.parametrize(
    ("path", "tokens"),
    [
        ("$", ()),
        ("$.shipment.id", ("shipment", "id")),
        ('$["quoted key"]', ("quoted key",)),
        ("$['slash/key']", ("slash/key",)),
        ('$["quoted\\"key"]', ('quoted"key',)),
        ("$['quoted\\'key']", ("quoted'key",)),
        ("$.items[0].name", ("items", 0, "name")),
    ],
)
def test_restricted_jsonpath_accepts_approved_syntax(
    path: str, tokens: tuple[str | int, ...]
) -> None:
    assert parse_json_path(path) == tokens


@pytest.mark.parametrize(
    "path",
    [
        "items[0]",
        "$.items[*]",
        "$..item",
        "$.items[?@.active]",
        "$.items[0:2]",
        "$.items[0,1]",
        "$.items[-1]",
        "$.items.length()",
        "$.bad-name",
        "$[unquoted]",
    ],
)
def test_restricted_jsonpath_rejects_unsupported_syntax(path: str) -> None:
    with pytest.raises(PathError):
        parse_json_path(path)


def test_json_field_resolution_distinguishes_missing_null_and_falsy_values() -> None:
    document = {
        "null": None,
        "false": False,
        "zero": 0,
        "empty": "",
        "array": [1, 2],
    }

    assert resolve_json_field(document, "$.missing") is MISSING
    assert resolve_json_field(document, "$.null") is None
    assert resolve_json_field(document, "$.false") is False
    assert resolve_json_field(document, "$.zero") == 0
    assert resolve_json_field(document, "$.empty") == ""
    assert resolve_json_field(document, "$.array") == [1, 2]


def test_json_collection_resolution_preserves_order_and_item_context() -> None:
    document = {"items": [{"id": 2}, {"id": 1}]}
    items = resolve_json_collection(document, "$.items")

    assert [resolve_json_field(item, "$.id") for item in items] == [2, 1]


@pytest.mark.parametrize("document", [{}, {"items": None}, {"items": {}}])
def test_json_collection_requires_one_array(document: dict[str, Any]) -> None:
    with pytest.raises(PathError):
        resolve_json_collection(document, "$.items")


def test_json_collection_item_limit() -> None:
    assert (
        len(resolve_json_collection({"items": [None] * MAX_COLLECTION_ITEMS}, "$.items")) == 1_000
    )
    with pytest.raises(PathError):
        resolve_json_collection({"items": [None] * (MAX_COLLECTION_ITEMS + 1)}, "$.items")


@pytest.mark.parametrize(
    ("path", "item_context", "expected"),
    [
        ("/response/items/item", False, (("response", "items", "item"), None)),
        ("/response/status/@code", False, (("response", "status"), "code")),
        ("./name", True, (("name",), None)),
        ("./details/@code", True, (("details",), "code")),
    ],
)
def test_restricted_xpath_accepts_approved_syntax(
    path: str, item_context: bool, expected: tuple[tuple[str, ...], str | None]
) -> None:
    assert parse_xpath(path, item_context=item_context) == expected


@pytest.mark.parametrize(
    ("path", "item_context"),
    [
        ("//item", False),
        ("/root//item", False),
        ("/root/item[1]", False),
        ("/root/text()", False),
        ("/ns:root/item", False),
        ("/root/../item", False),
        ("./item/*", True),
        ("/root/item", True),
        ("./item", False),
    ],
)
def test_restricted_xpath_rejects_unsupported_syntax(path: str, item_context: bool) -> None:
    with pytest.raises(PathError):
        parse_xpath(path, item_context=item_context)


def test_xml_field_resolution_text_attribute_empty_and_missing() -> None:
    root = parse_xml_document(
        '<response><status code="OK">accepted</status><empty/><blank></blank></response>'
    )

    assert resolve_xml_field(root, "/response/status") == "accepted"
    assert resolve_xml_field(root, "/response/status/@code") == "OK"
    assert resolve_xml_field(root, "/response/empty") == ""
    assert resolve_xml_field(root, "/response/blank") == ""
    assert resolve_xml_field(root, "/response/missing") is MISSING
    assert resolve_xml_field(root, "/response/status/@missing") is MISSING


def test_xml_field_rejects_multiple_or_complex_matches() -> None:
    root = parse_xml_document(
        "<root><item>one</item><item>two</item><complex><child/></complex></root>"
    )

    with pytest.raises(PathError):
        resolve_xml_field(root, "/root/item")
    with pytest.raises(PathError):
        resolve_xml_field(root, "/root/complex")


def test_xml_collection_order_empty_result_and_item_context() -> None:
    root = parse_xml_document(
        "<root><items><item><id>2</id></item><item><id>1</id></item></items></root>"
    )
    items = resolve_xml_collection(root, "/root/items/item")

    assert [resolve_xml_field(item, "./id", item_context=True) for item in items] == ["2", "1"]
    assert resolve_xml_collection(root, "/root/missing") == []


def test_xml_collection_item_limit_boundary() -> None:
    boundary = parse_xml_document("<root>" + "<item/>" * MAX_COLLECTION_ITEMS + "</root>")
    assert len(resolve_xml_collection(boundary, "/root/item")) == MAX_COLLECTION_ITEMS

    over_limit = parse_xml_document("<root>" + "<item/>" * (MAX_COLLECTION_ITEMS + 1) + "</root>")
    with pytest.raises(PathError):
        resolve_xml_collection(over_limit, "/root/item")


def test_xml_namespaces_are_not_removed_or_normalized() -> None:
    root = parse_xml_document('<ns:root xmlns:ns="urn:test"><ns:item>value</ns:item></ns:root>')
    assert resolve_xml_field(root, "/root/item") is MISSING
    with pytest.raises(PathError):
        parse_xpath("/ns:root/ns:item", item_context=False)


@pytest.mark.parametrize(
    "raw_xml",
    [
        "<root>",
        "<!DOCTYPE root><root/>",
        '<!DOCTYPE root [<!ENTITY value "secret">]><root>&value;</root>',
        '<!DOCTYPE root SYSTEM "https://example.invalid/external.dtd"><root/>',
    ],
)
def test_secure_xml_parser_rejects_malformed_dtd_entity_and_external_inputs(raw_xml: str) -> None:
    with pytest.raises(PathError) as exc_info:
        parse_xml_document(raw_xml)
    assert "secret" not in str(exc_info.value)
    assert "example.invalid" not in str(exc_info.value)


def test_secure_xml_parser_enforces_raw_size_depth_and_node_limits() -> None:
    exact_size = "<root>" + " " * (MAX_RAW_RESPONSE_BYTES - 13) + "</root>"
    assert len(exact_size.encode()) == MAX_RAW_RESPONSE_BYTES
    assert parse_xml_document(exact_size).tag == "root"

    with pytest.raises(PathError):
        parse_xml_document(" " * (MAX_RAW_RESPONSE_BYTES + 1))

    depth_boundary = "<n>" * MAX_INPUT_DEPTH + "</n>" * MAX_INPUT_DEPTH
    assert parse_xml_document(depth_boundary).tag == "n"
    with pytest.raises(PathError):
        parse_xml_document("<n>" * (MAX_INPUT_DEPTH + 1) + "</n>" * (MAX_INPUT_DEPTH + 1))

    node_boundary = "<root>" + "<n/>" * (MAX_PARSED_NODES - 1) + "</root>"
    assert parse_xml_document(node_boundary).tag == "root"
    with pytest.raises(PathError):
        parse_xml_document("<root>" + "<n/>" * MAX_PARSED_NODES + "</root>")


def test_json_pointer_decoding_and_nested_object_write() -> None:
    assert decode_json_pointer("/a~1b/~0key") == ("a/b", "~key")
    original: dict[str, Any] = {"existing": {"value": 1}}
    source = {"nested": [1, 2]}

    result = write_json_pointer(original, "/a~1b/~0key", source)

    assert result == {"existing": {"value": 1}, "a/b": {"~key": source}}
    assert original == {"existing": {"value": 1}}
    source["nested"].append(3)
    assert result["a/b"]["~key"] == {"nested": [1, 2]}


def test_json_pointer_numeric_tokens_are_object_members() -> None:
    assert write_json_pointer({}, "/items/0", "value") == {"items": {"0": "value"}}


@pytest.mark.parametrize("pointer", ["", "root", "/bad~", "/bad~2escape"])
def test_json_pointer_rejects_root_replacement_and_malformed_escapes(pointer: str) -> None:
    with pytest.raises(PathError):
        decode_json_pointer(pointer)


def test_json_pointer_failed_writes_are_atomic() -> None:
    existing: dict[str, Any] = {"address": {"city": "Paris"}, "scalar": 1, "items": []}

    for pointer in ["/address/city", "/scalar/nested", "/items/0"]:
        with pytest.raises(PathError):
            write_json_pointer(existing, pointer, "new")
        assert existing == {"address": {"city": "Paris"}, "scalar": 1, "items": []}

    with pytest.raises(PathError):
        write_json_pointer([], "/value", "new")  # type: ignore[arg-type]
