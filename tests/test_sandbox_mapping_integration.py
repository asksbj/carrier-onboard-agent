import asyncio
import json
import time
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final
from xml.etree import ElementTree as ET

import httpx
import pytest
from sandbox_mapping_fixtures import PREFIX, carrier_config
from test_mapping_engine import shipment_request
from test_sandbox_business_format import AUTH
from test_xml_hmac import headers as signed_headers

from carrier_onboard.canonical import (
    CancelShipmentRequest,
    CancelShipmentResponse,
    CanonicalRequest,
    CreateShipmentResponse,
    GetLabelRequest,
    GetLabelResponse,
    LabelFormat,
    TrackParcelRequest,
    TrackParcelResponse,
    WeightUnit,
)
from carrier_onboard.mapping import (
    CarrierMappingConfig,
    DetectionStatus,
    detect_error,
    map_request,
    map_response,
)
from carrier_onboard.mapping.models import OperationName
from sandbox.app import create_app

CREATE: Final = "create_shipment"
LABEL: Final = "get_label"
TRACK: Final = "track_parcel"
CANCEL: Final = "cancel_shipment"


def xml_body(op: str, mapped: dict[str, Any]) -> bytes:
    root = ET.Element("shipment" if op == CREATE else "cancellation")
    for name, value in mapped.items():
        child = ET.SubElement(root, name)
        if name in ("sender", "consignee"):
            for key, text in value.items():
                ET.SubElement(child, key).text = text
        elif name == "packages":
            for package in value:
                item = ET.SubElement(child, "package")
                for key, measurement in package.items():
                    ET.SubElement(item, key).text = str(measurement)
        else:
            child.text = value
    return ET.tostring(root, encoding="unicode").encode("utf-8")


async def send(
    api: httpx.AsyncClient,
    cfg: CarrierMappingConfig,
    op: OperationName,
    request: CanonicalRequest,
    *,
    bad_signature: bool = False,
) -> httpx.Response:
    mapped = map_request(cfg, op, request)
    spec = cfg.operations[op]
    path = spec.path_template
    if op == LABEL:
        path = path.format(shipment_id=mapped["shipment_id"], label_format=mapped["label_format"])
    elif op == TRACK:
        path = path.format(tracking_number=mapped["tracking_number"])
    if cfg.carrier_code == "XML":
        raw = xml_body(op, mapped) if spec.method == "POST" else b""
        auth = signed_headers(spec.method, path, raw, str(int(time.time())))
        if bad_signature:
            auth["X-Carrier-Sign"] = "0" * 64
        return await api.request(spec.method, path, headers=auth, content=raw)
    if cfg.carrier_code == "RES":
        auth = {"X-API-Key": "resilience-test-key"}
        if op == CREATE:
            auth["Idempotency-Key"] = request.idempotency_key
    else:
        auth = {"Authorization": "Bearer " + AUTH[PREFIX[cfg.carrier_code]]}
    return await api.request(
        spec.method, path, headers=auth, json=mapped if spec.method == "POST" else None
    )


def blocked(
    cfg: CarrierMappingConfig, op: str, reply: httpx.Response, status: int, code: str | None
) -> None:
    assert reply.status_code == status
    outcome = detect_error(cfg, op, reply.text)
    assert outcome.status == DetectionStatus.BUSINESS_FAILURE and outcome.error_code == code
    assert map_response(cfg, op, reply.text) == outcome


@pytest.mark.parametrize("code", PREFIX)
def test_mapped_carrier_lifecycle(code: str) -> None:
    async def run() -> None:
        cfg = carrier_config(code)
        request = shipment_request(parcel_count=2)
        request.carrier_code = code
        request.reference_id = "A & B <order>"
        for index, parcel in enumerate(request.parcels, 1):
            parcel.weight_unit = WeightUnit.KG
            parcel.weight = index
        common = dict(
            carrier_code=code,
            request_id=request.request_id,
            idempotency_key=request.idempotency_key,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app()), base_url=cfg.base_url
        ) as api:
            if code == "DRIFT":
                stale = carrier_config(code, stale_path=True, stale_postal=True)
                blocked(
                    stale, CREATE, await send(api, stale, CREATE, request), 404, "API_VERSION_MOVED"
                )
                wrong_field = carrier_config(code, stale_postal=True)
                invalid = await send(api, wrong_field, CREATE, request)
                assert invalid.status_code == 422
                assert {(e["loc"][-1], e["type"]) for e in invalid.json()["detail"]} >= {
                    ("zip_code", "missing"),
                    ("postal_code", "extra_forbidden"),
                }
            elif code == "RULE":
                invalid_request = request.model_copy(deep=True)
                invalid_request.parcels[1].weight = 31
                blocked(
                    cfg,
                    CREATE,
                    await send(api, cfg, CREATE, invalid_request),
                    422,
                    "CARRIER_BUSINESS_RULE",
                )
            elif code == "XML":
                invalid = await send(api, cfg, CREATE, request, bad_signature=True)
                blocked(cfg, CREATE, invalid, 401, "UNAUTHORIZED")
                assert len(ET.fromstring(invalid.content).findtext("details") or "") == 4096
            elif code == "P200":
                unsupported = request.model_copy(update={"service_level": "UNSUPPORTED"})
                invalid = await send(api, cfg, CREATE, unsupported)
                blocked(cfg, CREATE, invalid, 200, "ERR_901")
                assert (
                    detect_error(cfg, CREATE, invalid.text).error_message
                    == "Unsupported service code"
                )
            elif code == "RES":
                limited = await send(api, cfg, CREATE, request)
                blocked(cfg, CREATE, limited, 429, "RATE_LIMITED")
                assert limited.headers["Retry-After"] == "1"
            reply = await send(api, cfg, CREATE, request)
            assert reply.status_code == (200 if code == "P200" else 201)
            if code == "FMT":
                packages = json.loads(reply.request.content)["packages"]
                assert len(packages) == 2
                for i, package in enumerate(packages, 1):
                    assert package == pytest.approx(
                        {
                            "weight_oz": i / 0.028349523125,
                            "length_in": 10 / 2.54,
                            "width_in": 5 / 2.54,
                            "height_in": 3 / 2.54,
                        }
                    )
            if code == "XML":
                wire = ET.fromstring(reply.request.content)
                assert wire.findtext("client_reference") == request.reference_id
                assert [
                    float(n.text or "") for n in wire.findall("packages/package/weight_kg")
                ] == [1, 2]
            shipment = map_response(cfg, CREATE, reply.text)
            assert isinstance(shipment, CreateShipmentResponse)
            assert (
                shipment.shipment_id == code + "-000001"
                and shipment.tracking_number == code + "TRK000001"
            )
            assert shipment.status == "CREATED" and shipment.total_charge.currency == "USD"
            assert shipment.total_charge.amount == Decimal("10.00")
            label_request = GetLabelRequest(
                **common, shipment_id=shipment.shipment_id, label_format=LabelFormat.PDF
            )
            label_reply = await send(api, cfg, LABEL, label_request)
            assert label_reply.status_code == 200
            label = map_response(cfg, LABEL, label_reply.text)
            assert isinstance(label, GetLabelResponse) and label.label_format == LabelFormat.PDF
            assert (
                label.label_url == f"https://labels.example/{shipment.shipment_id}.pdf"
                and label.tracking_number == shipment.tracking_number
            )
            track = TrackParcelRequest(**common, tracking_number=shipment.tracking_number)
            for cancelled in (False, True):
                if cancelled:
                    cancel = CancelShipmentRequest(
                        **common,
                        shipment_id=shipment.shipment_id,
                        tracking_number=shipment.tracking_number,
                    )
                    result = await send(api, cfg, CANCEL, cancel)
                    assert result.status_code == 200
                    void = map_response(cfg, CANCEL, result.text)
                    assert isinstance(void, CancelShipmentResponse) and void.cancelled is True
                    assert void.refund_status == "NOT_APPLICABLE"
                history = await send(api, cfg, TRACK, track)
                assert history.status_code == 200
                tracked = map_response(cfg, TRACK, history.text)
                assert (
                    isinstance(tracked, TrackParcelResponse)
                    and tracked.tracking_number == track.tracking_number
                )
                assert tracked.canonical_status == ("UNKNOWN" if cancelled else "PRE_TRANSIT")
                events = [("CREATED", datetime(2026, 1, 1, tzinfo=UTC))]
                if cancelled:
                    events.append(("CANCELLED", datetime(2026, 1, 1, 0, 1, tzinfo=UTC)))
                assert [(e.raw_status, e.timestamp) for e in tracked.events] == events
            if code == "RES":
                replay = await send(api, cfg, CREATE, request)
                assert replay.status_code == 201 and replay.content == reply.content
                assert map_response(cfg, CREATE, replay.text) == shipment
                changed = request.model_copy(update={"reference_id": "changed"})
                blocked(
                    cfg, CREATE, await send(api, cfg, CREATE, changed), 409, "IDEMPOTENCY_CONFLICT"
                )
                changed.idempotency_key = "next"
                blocked(cfg, CREATE, await send(api, cfg, CREATE, changed), 429, "RATE_LIMITED")
                next_reply = await send(api, cfg, CREATE, changed)
                assert next_reply.status_code == 201
                following = map_response(cfg, CREATE, next_reply.text)
                assert (
                    isinstance(following, CreateShipmentResponse)
                    and following.shipment_id == "RES-000002"
                )
            if code == "P200":
                special = await send(
                    api, cfg, CREATE, request.model_copy(update={"service_level": "NO_LABEL"})
                )
                assert special.status_code == 200
                no_label = map_response(cfg, CREATE, special.text)
                assert isinstance(no_label, CreateShipmentResponse)
                label_request.shipment_id = no_label.shipment_id
                empty = await send(api, cfg, LABEL, label_request)
                assert empty.json()["data"]["label_url"] == ""
                blocked(cfg, LABEL, empty, 200, None)

    asyncio.run(run())
