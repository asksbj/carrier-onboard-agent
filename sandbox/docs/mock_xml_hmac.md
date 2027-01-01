# XML/HMAC mock carrier

Start a fresh single-worker server with
`uv run --locked --group sandbox uvicorn sandbox.app:create_app --factory --host 127.0.0.1 --workers 1`.
All paths below are relative to `/xml-hmac/v1`. Each application instance has its own in-memory sequence and shipments.

## Signing requests

Send exactly one `X-Carrier-Timestamp` (1–12 ASCII decimal digits, Unix seconds)
and one `X-Carrier-Sign` (64 lowercase hexadecimal digits). With synthetic ASCII key
`xml-hmac-test-key`, compute HMAC-SHA256 over the following concatenation.
LF is one byte, 0x0A.

```text
ASCII(timestamp header) + LF + ASCII(uppercase method) + LF + raw path bytes + LF + body bytes
```

Include the prefix and preserve percent escapes. Exclude the query string.
Sign the exact posted bytes, including any final newline. GET signs and sends an empty body.
Timestamps up to 300 seconds before or after server time are accepted, including both endpoints.
Repeated valid signatures within that window are accepted.

POST accepts UTF-8 application/xml, optionally with charset=utf-8 (case insensitive).
Every operation returns UTF-8 application/xml. Bodies are limited to 262144 bytes,
40 levels including the root, and 50000 elements. Use unqualified elements.
DTDs, custom entities, external entities, XInclude, namespaces, attributes, mixed content,
unexpected elements and duplicate singleton fields are rejected.

## Create

`POST /shipments` accepts a shipment with the following required fields.

```xml
<shipment>
  <client_reference>ORDER-001</client_reference><service_code>GROUND</service_code>
  <sender><name>A</name><street>1 Road</street><city>Paris</city><country_code>FR</country_code><phone>001</phone></sender>
  <consignee><name>B</name><street>2 Road</street><city>Lyon</city><country_code>FR</country_code><phone>002</phone></consignee>
  <packages><package><weight_kg>1</weight_kg><length_cm>10</length_cm><width_cm>6</width_cm><height_cm>3</height_cm></package></packages>
</shipment>
```

Required strings must be nonblank. Country codes are two ASCII letters. Either address
may include street2, state and zip_code as text, including empty text. Omit absent
values. Repeat package one or more times. Each measurement accepts ASCII decimal
or exponent notation and must represent a positive finite float.

HTTP 201 on a fresh instance returns

```xml
<shipment><id>XML-000001</id><tracking>XMLTRK000001</tracking><state>CREATED</state><charge><amount>10.00</amount><currency>USD</currency></charge></shipment>
```

## Label

`GET /shipments/{shipment_id}/label/{label_format}` accepts uppercase PDF, PNG and ZPL.
HTTP 200 for PDF returns

```xml
<label><url>https://labels.example/XML-000001.pdf</url><format>PDF</format><tracking>XMLTRK000001</tracking></label>
```

## Tracking

`GET /tracking/{tracking_number}` returns HTTP 200. Initially the state is CREATED
with only the first event. After cancellation the complete response is

```xml
<tracking_response><tracking>XMLTRK000001</tracking><state>CANCELLED</state><history><event><time>2026-01-01T00:00:00Z</time><status>CREATED</status></event><event><time>2026-01-01T00:01:00Z</time><status>CANCELLED</status></event></history></tracking_response>
```

## Cancellation

`POST /cancellations` accepts either nonblank identifier or both. The service checks
shipment ID first, then tracking, then that both identify the same shipment.

```xml
<cancellation><id>XML-000001</id><tracking>XMLTRK000001</tracking></cancellation>
```

First and repeated cancellations return HTTP 200 with

```xml
<cancellation><voided>true</voided><refund>NOT_APPLICABLE</refund><note>Shipment cancelled.</note></cancellation>
```

## Errors

An oversized body returns 413 PAYLOAD_TOO_LARGE before authentication. Invalid credentials
return 401 UNAUTHORIZED before media type or parsing checks. Unsupported POST types return
415 UNSUPPORTED_MEDIA_TYPE. Invalid XML, fields, formats or nonempty GET bodies return
422 VALIDATION_ERROR. Both 401 and 422 include a details element containing exactly 4096
capital X characters after the message. Failed requests leave shipment state and IDs intact.

Missing IDs return 404 SHIPMENT_NOT_FOUND or TRACKING_NOT_FOUND. Conflicting identifiers
return 409 IDENTIFIER_MISMATCH. A label requested after cancellation returns HTTP 409 with

```xml
<error><code>SHIPMENT_CANCELLED</code><message>Shipment is cancelled.</message></error>
```
