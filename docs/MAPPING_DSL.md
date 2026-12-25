# Carrier mapping DSL

The [example carrier](examples/carrier.json) defines all four operations. Run
`uv sync --locked` from the repository root, then paste this block into
`uv run --locked python`. The example uses local data and needs no credentials.

```python
from pathlib import Path

from carrier_onboard.canonical import GetLabelRequest, GetLabelResponse, LabelFormat
from carrier_onboard.mapping import (
    DetectionStatus,
    detect_error,
    load_config,
    map_request,
    map_response,
    validate_config,
)

config = load_config(Path("docs/examples/carrier.json").read_text(encoding="utf-8"))
request = GetLabelRequest(
    request_id="req-2",
    carrier_code="TEST",
    idempotency_key="idem-2",
    shipment_id="S1",
    label_format=LabelFormat.PDF,
)
assert map_request(config, "get_label", request) == {"id": "S1", "format": "PDF"}

raw = '{"ok":true,"url":"https://parcel.example/S1.pdf","format":"PDF","tracking":"T1"}'
label = map_response(config, "get_label", raw)
assert isinstance(label, GetLabelResponse)
assert label.tracking_number == "T1"

failure = '{"ok":false,"code":"NO_LABEL","message":"Label unavailable"}'
decision = detect_error(config, "get_label", failure)
assert decision.status is DetectionStatus.BUSINESS_FAILURE
assert map_response(config, "get_label", failure) == decision

# Programmatic callers can validate an edited model before execution.
draft = config.model_copy(deep=True)
draft.operations["get_label"].path_template = "/v2/labels"
checked = validate_config(draft)
assert checked.operations["get_label"].path_template == "/v2/labels"
```

## Configuration and execution

`load_config(raw_json)` accepts JSON text and validates structure and semantics.
`CarrierMappingConfig.model_validate(...)` checks structure only. Use
`validate_config(config)` for an independent, fully checked snapshot.
Each execution API revalidates the configuration.

- Set `carrier_code`, an HTTP(S) `base_url`, `auth` and a nonempty `operations` object.
  Partial configurations work. Onboarding acceptance requires `create_shipment`,
  `get_label`, `track_parcel` and `cancel_shipment`.
- Each operation needs `method`, a slash-prefixed `path_template`, `content_type`,
  `request_mapping` and `response_mapping`. Request types are JSON, XML or URL-encoded form.
  Independent `response_format` defaults to `json` and also accepts `xml`.
  Headers and `error_detection` are optional.
- `map_request(config, operation, canonical_request)` revalidates the matching request
  model and checks its carrier code. Rules read `model_dump(mode="json")` (enum values
  and decimal strings). The result is a dictionary for the caller to serialize.
- `map_response(config, operation, raw_response)` parses decoded text, runs detection
  and returns the validated canonical response or a blocking `DetectionOutcome`.
  `detect_error(config, operation, raw_response)` runs parsing and detection independently.

## Rules and paths

A `field` has one `source` or literal `value` (including explicit null), a `target`
and optional ordered `transformers`. After transformation, `on_missing` accepts
`error` (default) or `omit`. For null, `on_null` accepts `preserve` (default),
`omit` or `error`. Policies cannot suppress transformer failures.

A `collection` maps its `source` to a target array using field-only `item_mapping`.
Each item is its own root, including for dynamic unit lookups. Order, count and empty
arrays are preserved. A required item failure aborts the whole mapping.

| Context | Supported paths |
| --- | --- |
| Requests and JSON responses | Restricted JSONPath, e.g. `$.parcels[0].weight` or `$["quoted key"]`. A collection must select one array. No wildcards, slices or filters. |
| XML responses | Absolute paths such as `/parcel/@tracking` and item-relative paths such as `./time`. Fields select one text or attribute value. Repeated elements form collections, with zero matches yielding `[]`. No namespaces, predicates or descendant axes. |
| Targets | RFC 6901 pointers such as `/total_charge/amount`. Escape `~` as `~0` and `/` as `~1`. Intermediate objects are created. Numeric keys are object members. No root replacement, array indexing or overlapping targets. |

| Transformer | Behavior |
| --- | --- |
| `default` | Replace only missing or null with `value`. Keep false, zero, empty strings and empty containers. |
| `upper` | Uppercase a string. |
| `unit_convert` | Convert finite numbers within kg/g/lb/oz or cm/in. Supply `from_unit` with a source or fixed value and a fixed `to_unit`. |
| `date_format` | Set `input_format` and `output_format` to `iso8601`, integer `unix_s` or `unix_ms`, or custom formats using %Y, %m, %d, %H, %M, %S, %f, %z. Native datetime is input-only. Naive times require `source_timezone`. The target defaults to UTC. |
| `enum_map` | Match typed string or integer `from` keys in `mappings` to explicit `to` values. Unmapped inputs fail. |
| `cast` | Set `target_type` to `str`, `int`, `float` or `bool`. No fractional truncation or truthiness. Boolean conversion accepts booleans and exact strings `"true"` or `"false"`. |

## Business decisions and failures

An absent detector yields `SKIPPED`. A configured pass yields `SUCCESS`. Both allow mapping.
`BUSINESS_FAILURE` and `DETECTION_ERROR` stop mapping before any response rule runs.

- A `success_expr` predicate takes precedence. Its `source` and `operator` compare
  with a same-type scalar for `eq` or `ne`, or a nonempty homogeneous list for `in`.
  Missing or incompatible comparisons are detection errors. `exists` and `not_exists`
  omit `value` and count null as present. A false predicate signals business failure.
- Without a predicate, `error_code_path` is required. Missing or null passes.
  A nonempty string or integer (including zero) signals failure. Empty strings,
  booleans and other invalid codes cause detection errors. On failure, optional
  `error_message_path` extracts text. Malformed diagnostics cause detection errors.
- Invalid configurations raise `ConfigurationError`. Parsing, mapping, canonical
  validation and resource failures raise `ExecutionError`. Inspect `.code` for the
  category. Treat carrier diagnostics as untrusted and redact before logging or persistence.

## Limits and boundaries

- Configuration JSON up to 256 KiB, 200 rules per operation across both directions
  including item rules, 10 transformers per field, 512 characters per path and
  20 target segments.
- Up to 1,000 items per collection and 100,000 rule and transformer evaluations per mapping.
  Input nesting is limited to 40 levels and parsed nodes to 50,000.
- Raw response, canonical request representation and JSON output each have a 2 MiB
  UTF-8 limit. Output checks include final canonical models and detection results.
- Duplicate JSON keys, nonfinite numbers, XML DTDs and entities are rejected.
  XML depth and node checks run after bounded input is parsed.
- Authentication declares `bearer`, `hmac_sha256` or `custom_header` with an
  `env:NAME` credential reference. Custom headers also require `header_name`.
  Keep secrets out of literals and headers. The mapper does no credential lookup,
  path rendering, signing, HTTP, retry handling or canonical error classification.
