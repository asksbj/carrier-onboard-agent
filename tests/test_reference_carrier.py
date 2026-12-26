import asyncio
import json
from typing import Any

import httpx
import pytest

from sandbox.app import create_app

BASE = "http://test/reference/v1/"
AUTH = {"Authorization": "Bearer reference-test-token"}
CREATED = {"time": "2026-01-01T00:00:00Z", "status": "CREATED"}
CANCELLED = {"time": "2026-01-01T00:01:00Z", "status": "CANCELLED"}
VOID = {"voided": True, "refund": "NOT_APPLICABLE", "note": "Shipment cancelled."}


def submission() -> dict[str, Any]:
    package = {"weight_kg": 1, "length_cm": 10, "width_cm": 6, "height_cm": 3}
    return {
        "client_reference": "order-1",
        "service_code": "GROUND",
        "sender": {
            "name": "A",
            "street": "1 Road",
            "city": "Paris",
            "country_code": "FR",
            "phone": "001",
        },
        "consignee": {
            "name": "B",
            "street": "2 Road",
            "city": "Lyon",
            "country_code": "FR",
            "phone": "002",
            "zip_code": "69001",
            "street2": None,
        },
        "packages": [package, {**package, "weight_kg": 2.5}],
    }


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()), base_url=BASE, headers=AUTH
    )


def test_lifecycle() -> None:
    async def run() -> None:
        async with client() as api:
            created = await api.post("shipments", json=submission())
            assert created.status_code == 201
            assert created.json() == {
                "id": "REF-000001",
                "tracking": "REFTRK000001",
                "state": "CREATED",
                "charge": {"amount": "10.00", "currency": "USD"},
            }
            for fmt in ("PDF", "PNG", "ZPL"):
                label = await api.get(f"shipments/REF-000001/label/{fmt}")
                assert label.status_code == 200
                assert label.json() == {
                    "url": f"https://labels.example/REF-000001.{fmt.lower()}",
                    "format": fmt,
                    "tracking": "REFTRK000001",
                }
            path = "tracking/REFTRK000001"
            before = await api.get(path)
            assert before.status_code == 200
            assert before.json() == {
                "tracking": "REFTRK000001",
                "state": "CREATED",
                "history": [CREATED],
            }
            for body in (
                {"id": "REF-000001", "tracking": "REFTRK000001"},
                {"tracking": "REFTRK000001"},
            ):
                response = await api.post("cancellations", json=body)
                assert response.status_code == 200 and response.json() == VOID
            after = await api.get(path)
            assert after.status_code == 200
            assert after.json() == {
                "tracking": "REFTRK000001",
                "state": "CANCELLED",
                "history": [CREATED, CANCELLED],
            }
            blocked = await api.get("shipments/REF-000001/label/PDF")
            assert blocked.status_code == 409
            assert blocked.json()["error"]["code"] == "SHIPMENT_CANCELLED"

    asyncio.run(run())


def test_authentication_and_isolation(caplog: pytest.LogCaptureFixture) -> None:
    async def run() -> None:
        transport = httpx.ASGITransport(app=create_app(token="isolated-token"))
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as api, client() as other:
            for method, path in (
                ("POST", "shipments"),
                ("POST", "cancellations"),
                ("GET", "tracking/T"),
                ("GET", "shipments/S/label/PDF"),
            ):
                for headers in ({}, AUTH, {"Authorization": "Basic isolated-token"}):
                    response = await api.request(method, path, headers=headers)
                    assert response.status_code == 401
                    assert response.headers["www-authenticate"] == "Bearer"
                    assert response.json() == {
                        "error": {
                            "code": "UNAUTHORIZED",
                            "message": "Valid bearer credentials required.",
                        }
                    }
            api.headers["Authorization"] = "Bearer isolated-token"
            first = await api.post("shipments", json=submission())
            assert first.json()["id"] == "REF-000001"
            assert (await other.get("tracking/REFTRK000001")).status_code == 404
            assert (await other.post("shipments", json=submission())).json() == first.json()
            for path in ("/docs", "/redoc", "/openapi.json", "/reference/v1/reset"):
                assert (await api.get("http://test" + path)).status_code == 404

    asyncio.run(run())
    assert "isolated-token" not in caplog.text
    assert "reference-test-token" not in caplog.text


def test_validation_and_failed_operations_preserve_state() -> None:
    async def run() -> None:
        async with client() as api:
            body = submission()
            del body["service_code"]
            for invalid in (
                body,
                {**submission(), "packages": []},
                {**submission(), "extra": 1},
                {**submission(), "client_reference": "  "},
                {**submission(), "sender": {**body["sender"], "country_code": "ÉX"}},
                {**submission(), "consignee": {**body["consignee"], "zip_code": 123}},
            ):
                response = await api.post("shipments", json=invalid)
                assert response.status_code == 422 and response.json()["detail"]
            for value in (True, "2", 0, -1, None):
                invalid = submission()
                invalid["packages"][1]["weight_kg"] = value
                assert (await api.post("shipments", json=invalid)).status_code == 422
            overflow = json.dumps(submission()).replace("2.5", "1e999")
            response = await api.post(
                "shipments", content=overflow, headers={"Content-Type": "application/json"}
            )
            assert response.status_code == 422 and response.json()["detail"]
            for i in (1, 2):
                shipment = await api.post("shipments", json=submission())
                assert shipment.json()["id"] == f"REF-{i:06d}"
            assert (await api.get("shipments/REF-000001/label/pdf")).status_code == 422
            assert (await api.get("shipments/unknown/label/PDF")).status_code == 404
            for invalid in (
                {},
                {"id": None, "tracking": None},
                {"id": " "},
                {"tracking": 1},
                {"id": "REF-000001", "extra": 1},
            ):
                assert (await api.post("cancellations", json=invalid)).status_code == 422
            for identifiers, status, code in (
                ({"id": "unknown", "tracking": "REFTRK000001"}, 404, "SHIPMENT_NOT_FOUND"),
                ({"id": "REF-000001", "tracking": "unknown"}, 404, "TRACKING_NOT_FOUND"),
                ({"id": "REF-000001", "tracking": "REFTRK000002"}, 409, "IDENTIFIER_MISMATCH"),
            ):
                failure = await api.post("cancellations", json=identifiers)
                assert failure.status_code == status
                assert failure.json()["error"]["code"] == code
            for i in (1, 2):
                assert (await api.get(f"tracking/REFTRK{i:06d}")).json()["history"] == [CREATED]
            for valid in ({"id": "REF-000001"}, {"tracking": "REFTRK000002", "id": None}):
                assert (await api.post("cancellations", json=valid)).json() == VOID
            for i in (1, 2):
                assert (await api.get(f"tracking/REFTRK{i:06d}")).json()["history"] == [
                    CREATED,
                    CANCELLED,
                ]

    asyncio.run(run())


def test_concurrent_creates_and_cancellation_snapshots() -> None:
    async def run() -> None:
        async with client() as api:
            responses = await asyncio.gather(
                *(api.post("shipments", json=submission()) for _ in range(20))
            )
            assert all(r.status_code == 201 for r in responses)
            assert {(r.json()["id"], r.json()["tracking"]) for r in responses} == {
                (f"REF-{i:06d}", f"REFTRK{i:06d}") for i in range(1, 21)
            }

            async def race() -> None:
                snapshot, cancellation = await asyncio.gather(
                    api.get("tracking/REFTRK000001"),
                    api.post("cancellations", json={"id": "REF-000001"}),
                )
                assert (snapshot.json()["state"], snapshot.json()["history"]) in [
                    ("CREATED", [CREATED]),
                    ("CANCELLED", [CREATED, CANCELLED]),
                ]
                assert cancellation.status_code == 200 and cancellation.json() == VOID

            await asyncio.gather(*(race() for _ in range(20)))
            assert (await api.get("tracking/REFTRK000001")).json()["history"] == [
                CREATED,
                CANCELLED,
            ]
            assert (await api.get("tracking/REFTRK000002")).json()["history"] == [CREATED]

    asyncio.run(run())
