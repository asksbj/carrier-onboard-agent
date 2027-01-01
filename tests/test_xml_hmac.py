import asyncio
import hmac
from xml.etree import ElementTree as ET

import httpx
import pytest
from fastapi import FastAPI

from sandbox.mock_carriers.mock_xml_hmac import element, fields, parse, xml_hmac_router
from sandbox.mock_carriers.schemas import ShipmentRequest

NOW = 1800000000
BASE = "/xml-hmac/v1"
CREATE = BASE + "/shipments"
TRACK = BASE + "/tracking/XMLTRK000001"
LABEL = CREATE + "/XML-000001/label/PDF"
CANCEL = BASE + "/cancellations"
VOID = b"<cancellation><id>XML-000001</id></cancellation>"
ADDRESS = (
    b"<name>A &amp; B</name><city>C</city><street>S</street><country_code>GB</country_code>"
    b"<phone>1</phone><state/>"
)
PACKAGE = (
    b"<package><weight_kg>1e1</weight_kg><length_cm>.1</length_cm>"
    b"<width_cm>1</width_cm><height_cm>3</height_cm></package>"
)
BODY = (
    b"<shipment><client_reference>1</client_reference><service_code>X</service_code><sender>"
    + ADDRESS
    + b"</sender><consignee>"
    + ADDRESS
    + b"</consignee><packages>"
    + PACKAGE
    + PACKAGE.replace(b"1e1", b"2")
    + b"</packages></shipment>"
)


def client() -> httpx.AsyncClient:
    app = FastAPI()
    app.include_router(xml_hmac_router(lambda: NOW))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def headers(method: str, path: str, body: bytes, stamp: str = str(NOW)) -> dict[str, str]:
    message = b"\n".join([stamp.encode(), method.encode(), path.encode(), body])
    return {
        "X-Carrier-Timestamp": stamp,
        "X-Carrier-Sign": hmac.digest(b"xml-hmac-test-key", message, "sha256").hex(),
        "Content-Type": "Application/XML; Charset=UTF-8",
    }


async def signed(
    api: httpx.AsyncClient, method: str, path: str, body: bytes = b""
) -> httpx.Response:
    return await api.request(method, path, content=body, headers=headers(method, path, body))


def check_error(reply: httpx.Response, status: int, code: str) -> None:
    assert reply.status_code == status
    assert reply.headers["content-type"] == "application/xml"
    root = ET.fromstring(reply.content)
    assert root.tag == "error" and root.findtext("code") == code
    assert [c.tag for c in root] == (
        ["code", "message", "details"] if status in (422, 401) else ["code", "message"]
    )
    if status in (422, 401):
        assert root.findtext("details") == "X" * 4096
        assert root.findtext("message") in ("Valid signature required.", "Invalid request.")


def test_lifecycle() -> None:
    async def run() -> None:
        async with client() as api, client() as fresh:
            created = await signed(api, "POST", CREATE, BODY)
            assert created.status_code == 201
            assert created.text == (
                "<shipment><id>XML-000001</id>"
                "<tracking>XMLTRK000001</tracking><state>CREATED</state>"
                "<charge><amount>10.00</amount>"
                "<currency>USD</currency></charge></shipment>"
            )
            label = await signed(api, "GET", LABEL)
            assert label.text == (
                "<label><url>https://labels.example/XML-000001.pdf</url>"
                "<format>PDF</format><tracking>XMLTRK000001</tracking></label>"
            )
            before = await signed(api, "GET", TRACK)
            event = "<event><time>2026-01-01T00:00:00Z</time><status>CREATED</status></event>"
            assert before.text == (
                "<tracking_response><tracking>XMLTRK000001</tracking>"
                "<state>CREATED</state>"
                f"<history>{event}</history></tracking_response>"
            )
            for _ in range(2):
                result = await signed(api, "POST", CANCEL, VOID)
                assert result.text == (
                    "<cancellation><voided>true</voided>"
                    "<refund>NOT_APPLICABLE</refund>"
                    "<note>Shipment cancelled.</note></cancellation>"
                )
            after = await signed(api, "GET", TRACK)
            assert after.text == before.text.replace("<state>CREATED", "<state>CANCELLED").replace(
                "</history>",
                "<event><time>2026-01-01T00:01:00Z</time><status>CANCELLED</status></event></history>",
            )
            check_error(await signed(api, "GET", LABEL), 409, "SHIPMENT_CANCELLED")
            check_error(await signed(fresh, "GET", TRACK), 404, "TRACKING_NOT_FOUND")

    asyncio.run(run())


def test_auth_boundary() -> None:
    async def run() -> None:
        async with client() as api:
            valid = headers("POST", CREATE, BODY)
            for key in ("X-Carrier-Timestamp", "X-Carrier-Sign"):
                for pairs in (
                    [p for p in valid.items() if p[0] != key],
                    [*valid.items(), (key, valid[key])],
                ):
                    check_error(
                        await api.post(CREATE, content=BODY, headers=pairs), 401, "UNAUTHORIZED"
                    )
            for auth in [
                headers("POST", CREATE, b""),
                headers("GET", CREATE, BODY),
                headers("POST", CANCEL, BODY),
                {**valid, "X-Carrier-Sign": "A" * 64},
                *(
                    headers("POST", CREATE, BODY, s)
                    for s in ("+1800000000", "0" * 13, str(NOW - 301), str(NOW + 301))
                ),
            ]:
                check_error(await api.post(CREATE, content=BODY, headers=auth), 401, "UNAUTHORIZED")
            for stamp in (NOW - 300, NOW + 300):
                path = TRACK.replace("XMLTRK", "%58MLTRK")
                check_error(
                    await api.get(path + "?a=1", headers=headers("GET", path, b"", str(stamp))),
                    404,
                    "TRACKING_NOT_FOUND",
                )
            check_error(
                await api.post(CREATE, content=b"x" * (262144 + 1)), 413, "PAYLOAD_TOO_LARGE"
            )
            check_error(await api.post(CREATE, content=b"x" * 262144), 401, "UNAUTHORIZED")
            check_error(
                await api.post(CREATE, content=BODY, headers={**valid, "Content-Type": "text/xml"}),
                415,
                "UNSUPPORTED_MEDIA_TYPE",
            )
            check_error(
                await api.request("GET", TRACK, content=b"x", headers=headers("GET", TRACK, b"")),
                422,
                "VALIDATION_ERROR",
            )

    asyncio.run(run())


@pytest.mark.parametrize(
    "invalid",
    [
        b"<",
        b"<?xml version='1.0' encoding='latin1'?>" + BODY,
        BODY.replace(b"<name>A", b"<name>\xff"),
        b"<!DOCTYPE shipment>" + BODY,
        b'<!DOCTYPE shipment [<!ENTITY x "x">]>' + BODY,
        BODY.replace(b"<sender>", b'<sender xmlns:a="urn:test">'),
        BODY.replace(b"<sender>", b'<sender a="1">'),
        BODY.replace(b"<name>", b"<extra/><name>"),
        BODY.replace(b"<phone>", b"<phone>duplicate</phone><phone>"),
        BODY.replace(b"<sender>", b"<sender>mixed"),
        BODY.replace(b"</city>", b"</city>text"),
        BODY.replace(b"<name>", b"<name><nested/>"),
        BODY.replace(b"<phone>1</phone>", b""),
        BODY[: BODY.index(b"<package>")] + b"</packages></shipment>",
        *(
            BODY.replace(b"1e1", v)
            for v in (b"0", b"nan", b"1e999", b"-1", b"1_2", "\uff11".encode())
        ),
        b"<a>" * 41 + b"</a>" * 41,
        b"<a>" + b"<b/>" * 50000 + b"</a>",
        b'<shipment xmlns:x="http://www.w3.org/2001/XInclude"><x:include/></shipment>',
    ],
)
def test_validation_is_atomic(invalid: bytes) -> None:
    async def run() -> None:
        async with client() as api:
            check_error(await signed(api, "POST", CREATE, invalid), 422, "VALIDATION_ERROR")
            assert (
                ET.fromstring((await signed(api, "POST", CREATE, BODY)).content).findtext("id")
                == "XML-000001"
            )

    asyncio.run(run())


def test_xml_values_and_escaping() -> None:
    model = ShipmentRequest.model_validate(fields(parse(BODY, "shipment")))
    assert [p.weight_kg for p in model.packages] == [10, 2]
    assert model.sender.name == "A & B" and model.sender.state == ""
    assert (
        ET.tostring(element("sample", value="<&>"))
        == b"<sample><value>&lt;&amp;&gt;</value></sample>"
    )


def test_parser_resource_boundaries() -> None:
    assert parse(b"<a>" * 40 + b"</a>" * 40, "a").tag == "a"
    assert len(parse(b"<a>" + b"<b/>" * 49999 + b"</a>", "a")) == 49999
    for raw in (b"<a>" * 41 + b"</a>" * 41, b"<a>" + b"<b/>" * 50000 + b"</a>"):
        with pytest.raises(ValueError):
            parse(raw, "a")


def test_reference_and_xml_stores_are_independent() -> None:
    from test_reference_carrier import submission

    from sandbox.app import create_app

    async def run() -> None:
        app = create_app("custom")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as api:
            from time import time

            auth = {"Authorization": "Bearer custom"}
            reference = await api.post("/reference/v1/shipments", json=submission(), headers=auth)
            assert reference.json()["id"] == "REF-000001"
            path = BASE + "/tracking/REFTRK000001"
            stamp = str(int(time()))
            check_error(
                await api.get(path, headers=headers("GET", path, b"", stamp)),
                404,
                "TRACKING_NOT_FOUND",
            )
            result = await api.post(
                CREATE, content=BODY, headers=headers("POST", CREATE, BODY, stamp)
            )
            assert ET.fromstring(result.content).findtext("id") == "XML-000001"
            assert (
                await api.get("/reference/v1/tracking/XMLTRK000001", headers=auth)
            ).status_code == 404

    asyncio.run(run())
