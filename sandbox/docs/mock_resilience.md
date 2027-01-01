# Resilience Carrier REST API

Run from the repository root with Python 3.12 and uv. Use one local worker.
Each application starts empty. Restarting clears all shipments and resets the sequence.

```bash
uv sync --locked --group sandbox
uv run --locked --group sandbox uvicorn sandbox.app:create_app --factory --host 127.0.0.1 --workers 1
```

Use only synthetic data. The base URL is `http://127.0.0.1:8000/resilience/v1`.
Send exactly one `X-API-Key: resilience-test-key` on every operation.
POST bodies and responses use JSON. GET requests need no body or query parameters.

Run the following examples in order against a fresh instance. Stop with Ctrl+C.

## Create a shipment

Send exactly one `Idempotency-Key` on create, for example `order-1`. Use 1–128
visible ASCII characters without spaces. Authentication runs first. Invalid keys
return 422. Invalid credentials, keys and bodies leave attempt records untouched.

The first valid create per key returns HTTP 429 with `Retry-After: 1` and
`error.code` equal to `RATE_LIMITED`. Retry immediately in this deterministic
fixture. The second valid request creates the shipment and binds its payload to
the key. It may carry a different payload from the initial attempt.

Subsequent matching requests return the original 201 response, even after
cancellation. Omitted optional fields equal their defaults, object field order
is immaterial, and package order matters. A different valid payload returns
409 `IDEMPOTENCY_CONFLICT`. Replays and conflicts consume no shipment IDs.
Each application keeps its own records in memory.

`POST /shipments` requires nonblank strings `client_reference` and `service_code`,
two addresses and at least one package. Each address requires nonblank name,
street, city and phone strings plus a two-letter ASCII country code. Optional
`street2`, `state` and `zip_code` accept strings or null. All four measurements
are required finite positive numbers. Booleans and numeric strings are invalid.
Unknown fields are rejected throughout both POST schemas.

```json
{
  "client_reference": "order-1",
  "service_code": "GROUND",
  "sender": {"name":"A","street":"1 Road","city":"Paris","country_code":"FR","phone":"001"},
  "consignee": {"name":"B","street":"2 Road","city":"Lyon","country_code":"FR","phone":"002","zip_code":"69001"},
  "packages": [
    {"weight_kg":1,"length_cm":10,"width_cm":6,"height_cm":3},
    {"weight_kg":2.5,"length_cm":10,"width_cm":6,"height_cm":3}
  ]
}
```

HTTP 201 returns one ID and tracking number for all packages. The numeric suffix
increases for each newly allocated shipment. The price is fixed.

```json
{"id":"RES-000001","tracking":"RESTRK000001","state":"CREATED","charge":{"amount":"10.00","currency":"USD"}}
```

## Retrieve a label

`GET /shipments/{shipment_id}/label/{label_format}` supports uppercase PDF, PNG
and ZPL. For example, `GET /shipments/RES-000001/label/PDF` returns HTTP 200.

```json
{"url":"https://labels.example/RES-000001.pdf","format":"PDF","tracking":"RESTRK000001"}
```

The extension is the lowercase format. URLs are synthetic. No files exist or need downloading.

## Track a parcel

`GET /tracking/{tracking_number}` returns HTTP 200 with the tracking number, state
and ordered history. Events contain a fixed UTC time and status. Optional location
and description are omitted. Before cancellation, `GET /tracking/RESTRK000001` returns

```json
{"tracking":"RESTRK000001","state":"CREATED","history":[{"time":"2026-01-01T00:00:00Z","status":"CREATED"}]}
```

## Cancel a shipment

`POST /cancellations` accepts `id`, `tracking` or both. Each may be omitted or null
if the other is a nonblank string. All supplied identifiers must resolve to one shipment.

```json
{"id":"RES-000001","tracking":"RESTRK000001"}
```

HTTP 200 is identical for the first and all subsequent valid cancellations.
There is no refund calculation.

```json
{"voided":true,"refund":"NOT_APPLICABLE","note":"Shipment cancelled."}
```

Labels become unavailable. Repeating `GET /tracking/RESTRK000001` returns HTTP 200
with exactly one cancellation event.

```json
{
  "tracking":"RESTRK000001",
  "state":"CANCELLED",
  "history":[
    {"time":"2026-01-01T00:00:00Z","status":"CREATED"},
    {"time":"2026-01-01T00:01:00Z","status":"CANCELLED"}
  ]
}
```

## Errors and limits

The initial 429 records only the attempt. Failed requests preserve shipments and their sequence. Authentication and business
errors use this envelope.

```json
{"error":{"code":"SHIPMENT_NOT_FOUND","message":"Shipment does not exist."}}
```

| HTTP | Code | Condition |
| --- | --- | --- |
| 401 | UNAUTHORIZED | Missing, malformed or incorrect credentials. Duplicate keys also return 401. |
| 404 | SHIPMENT_NOT_FOUND | Unknown shipment ID. |
| 404 | TRACKING_NOT_FOUND | Unknown tracking number. |
| 409 | IDENTIFIER_MISMATCH | Both identifiers exist but belong to different shipments. |
| 409 | SHIPMENT_CANCELLED | Label requested after cancellation. |

HTTP 422 uses FastAPI's `detail` array for invalid fields, missing cancellation
identifiers or unsupported formats. Validation details may include submitted input.
There is no persistence, public reset, generated API documentation or external carrier access.
