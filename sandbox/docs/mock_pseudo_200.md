# Pseudo-200 Carrier REST API

Run from the repository root with Python 3.12 and uv. Use one local worker.
Each application starts empty. Restarting clears all shipments and resets the sequence.

```bash
uv sync --locked --group sandbox
uv run --locked --group sandbox uvicorn sandbox.app:create_app --factory --host 127.0.0.1 --workers 1
```

Use only synthetic data. The base URL is `http://127.0.0.1:8000/pseudo200/v1`.
Send `Authorization: Bearer pseudo200-test-token` on every request.
POST bodies and responses use JSON. GET requests need no body or query parameters.

All four operations return HTTP 200 even for errors. Check the boolean `success` first.
Read `data` on success and `error.code` and `error.message` on failure. A label also
requires a nonempty `data.label_url`. Unknown routes and unsupported methods use normal
HTTP routing errors.

Run the following examples in order against a fresh instance. Stop with Ctrl+C.

## Create a shipment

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

HTTP 200 returns one ID and tracking number for all packages. The numeric suffix
increases on each successful create, including repeated references. The price is fixed.

```json
{"success":true,"data":{"id":"P200-000001","tracking":"P200TRK000001","state":"CREATED","charge":{"amount":"10.00","currency":"USD"}}}
```

The exact service code `UNSUPPORTED` fails before an ID is allocated.

```json
{"success":false,"error":{"code":"ERR_901","message":"Unsupported service code"}}
```

## Retrieve a label

`GET /shipments/{shipment_id}/label/{label_format}` supports uppercase PDF, PNG
and ZPL. For example, `GET /shipments/P200-000001/label/PDF` returns HTTP 200.

```json
{"success":true,"data":{"format":"PDF","tracking":"P200TRK000001","label_url":"https://labels.example/P200-000001.pdf"}}
```

In a separate fresh instance, if you create the first shipment with `service_code` set to `NO_LABEL`, creation succeeds.
A valid PDF request then returns the following result. Check the URL before using the label.
Unknown or cancelled shipments still return errors.

```json
{"success":true,"data":{"label_url":"","format":"PDF","tracking":"P200TRK000001"}}
```

The extension is the lowercase format. URLs are synthetic. No files exist or need downloading.

## Track a parcel

`GET /tracking/{tracking_number}` returns HTTP 200 with the tracking number, state
and ordered history. Events contain a fixed UTC time and status. Optional location
and description are omitted. Before cancellation, `GET /tracking/P200TRK000001` returns

```json
{"success":true,"data":{"tracking":"P200TRK000001","state":"CREATED","history":[{"time":"2026-01-01T00:00:00Z","status":"CREATED"}]}}
```

## Cancel a shipment

`POST /cancellations` accepts `id`, `tracking` or both. Each may be omitted or null
if the other is a nonblank string. All supplied identifiers must resolve to one shipment.

```json
{"id":"P200-000001","tracking":"P200TRK000001"}
```

The HTTP 200 response body is identical for the first and all subsequent valid cancellations.
There is no refund calculation.

```json
{"success":true,"data":{"voided":true,"refund":"NOT_APPLICABLE","note":"Shipment cancelled."}}
```

Labels become unavailable. Repeating `GET /tracking/P200TRK000001` returns HTTP 200
with exactly one cancellation event.

```json
{"success":true,"data":{"tracking":"P200TRK000001","state":"CANCELLED","history":[{"time":"2026-01-01T00:00:00Z","status":"CREATED"},{"time":"2026-01-01T00:01:00Z","status":"CANCELLED"}]}}
```

## Error responses

Failures leave shipment state and the next sequence unchanged. Send exactly one
Bearer header. Authentication runs before JSON and field validation.

```json
{"success":false,"error":{"code":"SHIPMENT_NOT_FOUND","message":"Shipment does not exist."}}
```

| Code | Condition |
| --- | --- |
| UNAUTHORIZED | Absent, duplicate, malformed or incorrect credentials. |
| VALIDATION_ERROR | Malformed JSON, invalid fields, missing cancellation identifiers or unsupported label format. |
| ERR_901 | Unsupported service code. |
| SHIPMENT_NOT_FOUND | Unknown shipment ID. |
| TRACKING_NOT_FOUND | Unknown tracking number. |
| IDENTIFIER_MISMATCH | Existing identifiers refer to different shipments. |
| SHIPMENT_CANCELLED | Label requested after cancellation. |

Cancellation checks the shipment ID first, then tracking, then agreement.
The service runs in memory with synthetic data. It provides no reset endpoint,
generated documentation or external carrier access.
