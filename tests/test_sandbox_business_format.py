import asyncio
import json
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from test_reference_carrier import CANCELLED, CREATED, VOID, submission
from test_sandbox_anomalies import DRIFT, PSEUDO, REFERENCE, TOKENS

from sandbox.app import create_app
from sandbox.mock_carriers.mock_format_chaos import FormatRequest
from sandbox.mock_carriers.shipments import ShipmentStore

RULES = "/implicit-rules/v1"
FORMAT = "/format-chaos/v1"
AUTH = {**TOKENS, RULES: "rules-test-token", FORMAT: "format-test-token"}
IMPERIAL_PACKAGE = {"weight_oz": 17.25, "length_in": 10, "width_in": 6.5, "height_in": 3}


def client(app: FastAPI, path: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=f"http://test{path}/",
        headers={"Authorization": f"Bearer {AUTH[path]}"},
    )


def format_body() -> dict[str, Any]:
    return {
        **submission(),
        "packages": [IMPERIAL_PACKAGE.copy(), {**IMPERIAL_PACKAGE, "weight_oz": 40}],
    }


def test_implicit_rules_precedence_and_failure_atomicity() -> None:
    async def run() -> None:
        async with client(create_app(), RULES) as api:
            body = submission()
            body["packages"][0]["weight_kg"] = 29.99
            body["packages"][1]["weight_kg"] = 30
            body["sender"]["country_code"] = "ZZ"
            first = await api.post("shipments", json=body)
            assert first.status_code == 201 and first.json()["id"] == "RULE-000001"

            body["consignee"]["country_code"] = "ZZ"
            body["packages"][1]["weight_kg"] = "31"
            invalid = await api.post("shipments", json=body)
            assert invalid.status_code == 422 and invalid.json()["detail"]
            for weight, country, message in (
                (30.01, "FR", "Package exceeds the maximum allowed weight."),
                (31, "ZZ", "Package exceeds the maximum allowed weight."),
                (30, "ZZ", "Destination is not supported."),
                (1, "zz", "Destination is not supported."),
                (1, "zZ", "Destination is not supported."),
            ):
                body["packages"][1]["weight_kg"] = weight
                body["consignee"]["country_code"] = country
                rejected = await api.post("shipments", json=body)
                assert rejected.status_code == 422
                assert rejected.json() == {
                    "error": {"code": "CARRIER_BUSINESS_RULE", "message": message}
                }
            assert (await api.get("tracking/RULETRK000001")).json()["history"] == [CREATED]
            assert (await api.get("tracking/RULETRK000002")).status_code == 404
            assert (await api.post("shipments", json=submission())).json()["id"] == "RULE-000002"

    asyncio.run(run())


def test_format_rejects_missing_and_obsolete_fields_and_invalid_numbers() -> None:
    async def run() -> None:
        async with client(create_app(), FORMAT) as api:
            old = submission()
            invalid = await api.post("shipments", json=old)
            assert invalid.status_code == 422
            hints = {(e["loc"][-1], e["type"]) for e in invalid.json()["detail"]}
            assert hints == {(field, "missing") for field in IMPERIAL_PACKAGE} | {
                (field, "extra_forbidden") for field in old["packages"][0]
            }
            body = format_body()
            for key, bad in zip(IMPERIAL_PACKAGE, (True, "2", 0, -1), strict=True):
                body["packages"][1] = {**IMPERIAL_PACKAGE, key: bad}
                assert (await api.post("shipments", json=body)).status_code == 422
            body["packages"][1] = {**IMPERIAL_PACKAGE, "weight_kg": 1}
            assert (await api.post("shipments", json=body)).status_code == 422
            raw = json.dumps(format_body()).replace("17.25", "1e999")
            overflow = await api.post(
                "shipments", content=raw, headers={"Content-Type": "application/json"}
            )
            assert overflow.status_code == 422 and overflow.json()["detail"]
            assert (await api.post("shipments", json=format_body())).json()["id"] == "FMT-000001"

    asyncio.run(run())


def test_format_store_keeps_original_units_and_packages() -> None:
    body = FormatRequest.model_validate(format_body())
    store = ShipmentStore("FMT")
    shipment = store.create(body)
    body.packages.clear()
    assert (
        store._by_id[shipment.id].submission.model_dump()["packages"] == format_body()["packages"]
    )


@pytest.mark.parametrize(("path", "prefix"), [(RULES, "RULE"), (FORMAT, "FMT")])
def test_carrier_lifecycle(path: str, prefix: str) -> None:
    async def run() -> None:
        async with client(create_app(), path) as api:
            sid, tracking = f"{prefix}-000001", f"{prefix}TRK000001"
            body = format_body() if path == FORMAT else submission()
            result = await api.post("shipments", json=body)
            assert result.status_code == 201
            assert result.json() == {
                "id": sid,
                "tracking": tracking,
                "state": "CREATED",
                "charge": {"amount": "10.00", "currency": "USD"},
            }
            label_path = f"shipments/{sid}/label/PNG"
            label = await api.get(label_path)
            assert label.status_code == 200
            assert label.json() == {
                "url": f"https://labels.example/{sid}.png",
                "format": "PNG",
                "tracking": tracking,
            }
            events = (
                [
                    {"timestamp": 1767225600000, "status": "CREATED"},
                    {"timestamp": 1767225660000, "status": "CANCELLED"},
                ]
                if path == FORMAT
                else [CREATED, CANCELLED]
            )
            before = await api.get(f"tracking/{tracking}")
            assert before.status_code == 200
            assert before.json() == {
                "tracking": tracking,
                "state": "CREATED",
                "history": events[:1],
            }
            for ids in ({"id": sid}, {"tracking": tracking}, {"id": sid, "tracking": tracking}):
                cancelled = await api.post("cancellations", json=ids)
                assert cancelled.status_code == 200 and cancelled.json() == VOID
            after = await api.get(f"tracking/{tracking}")
            assert after.status_code == 200
            assert after.json() == {"tracking": tracking, "state": "CANCELLED", "history": events}
            if path == FORMAT:
                assert all(type(event["timestamp"]) is int for event in after.json()["history"])
            blocked = await api.get(label_path)
            assert (
                blocked.status_code == 409
                and blocked.json()["error"]["code"] == "SHIPMENT_CANCELLED"
            )

    asyncio.run(run())


def test_carrier_credentials_indexes_and_sequences_are_isolated() -> None:
    async def run() -> None:
        app = create_app()
        fresh = create_app()
        prefixes = {REFERENCE: "REF", DRIFT: "DRIFT", PSEUDO: "P200", RULES: "RULE", FORMAT: "FMT"}
        for path, code in prefixes.items():
            async with client(app, path) as api, client(fresh, path) as other:
                for peer, token in AUTH.items():
                    if peer == path:
                        continue
                    denied = await api.post(
                        "shipments",
                        content=b"{",
                        headers={
                            "Authorization": f"Bearer {token}",
                            "Content-Type": "application/json",
                        },
                    )
                    assert denied.status_code == (200 if path == PSEUDO else 401)
                    assert denied.json()["error"]["code"] == "UNAUTHORIZED"
                data = format_body() if path == FORMAT else submission()
                created = await api.post("shipments", json=data)
                record = created.json()["data"] if path == PSEUDO else created.json()
                assert record["id"] == f"{code}-000001"
                assert record["tracking"] == f"{code}TRK000001"
                missing = await other.get("tracking/" + record["tracking"])
                assert missing.json()["error"]["code"] == "TRACKING_NOT_FOUND"
                assert (await other.post("shipments", json=data)).json() == created.json()
        for path, code in prefixes.items():
            async with client(app, path) as api:
                for foreign in prefixes.values():
                    if foreign != code:
                        fail = await api.post("cancellations", json={"id": f"{foreign}-000001"})
                        assert fail.json()["error"]["code"] == "SHIPMENT_NOT_FOUND"
                result = await api.get(f"tracking/{code}TRK000001")
                state = result.json()["data"] if path == PSEUDO else result.json()
                assert state["state"] == "CREATED"
                cancelled = await api.post("cancellations", json={"id": f"{code}-000001"})
                assert (cancelled.json()["data"] if path == PSEUDO else cancelled.json()) == VOID
                async with client(fresh, path) as peer_api:
                    independent = await peer_api.get(f"tracking/{code}TRK000001")
                    item = independent.json()["data"] if path == PSEUDO else independent.json()
                    assert item["state"] == "CREATED"

    asyncio.run(run())
