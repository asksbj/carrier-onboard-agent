import asyncio
import json
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from test_reference_carrier import CANCELLED, CREATED, VOID, submission

from sandbox.app import create_app
from sandbox.mock_carriers.schemas import ShipmentRequest
from sandbox.mock_carriers.shipments import Failure, Shipment, ShipmentStore

DRIFT = "/drift/v2"
PSEUDO = "/pseudo200/v1"
REFERENCE = "/reference/v1"
TOKENS = {
    DRIFT: "drift-test-token",
    PSEUDO: "pseudo200-test-token",
    REFERENCE: "reference-test-token",
}


def client(app: FastAPI, prefix: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=f"http://test{prefix}/",
        headers={"Authorization": f"Bearer {TOKENS[prefix]}"},
    )


def failure(response: httpx.Response, code: str) -> None:
    assert response.status_code == 200
    body = response.json()
    assert body == {"success": False, "error": {"code": code, "message": body["error"]["message"]}}
    assert body["error"]["message"].strip()


def test_drift_legacy_routes_and_validation() -> None:
    async def run() -> None:
        async with client(create_app(), DRIFT) as api:
            for method, path in (
                ("POST", "shipments"),
                ("POST", "cancellations"),
                ("GET", "tracking/T"),
                ("GET", "shipments/S/label/bad"),
            ):
                legacy = f"http://test/drift/v1/{path}"
                moved = await api.request(
                    method, legacy, content=b"{", headers={"Content-Type": "application/json"}
                )
                assert moved.status_code == 404
                assert moved.json() == {
                    "error": {"code": "API_VERSION_MOVED", "message": "Use /drift/v2."}
                }
                denied = await api.request(
                    method, legacy, headers={"Authorization": "Basic invalid"}, content=b"{"
                )
                assert denied.status_code == 401 and denied.headers["www-authenticate"] == "Bearer"
            assert (await api.get("http://test/drift/v1/other")).status_code == 404
            assert (await api.get("http://test/drift/v1/shipments")).status_code == 405
            valid_move = await api.post("http://test/drift/v1/shipments", json=submission())
            assert valid_move.json()["error"]["code"] == "API_VERSION_MOVED"
            body = submission()
            address = body["consignee"]
            address["postal_code"] = address.pop("zip_code")
            invalid = await api.post("shipments", json=body)
            assert invalid.status_code == 422
            assert {(tuple(d["loc"]), d["type"]) for d in invalid.json()["detail"]} == {
                (("body", "consignee", "zip_code"), "missing"),
                (("body", "consignee", "postal_code"), "extra_forbidden"),
            }
            del address["postal_code"]
            for value in ("   ", None):
                address["zip_code"] = value
                assert (await api.post("shipments", json=body)).status_code == 422
            overflow = json.dumps(submission()).replace("2.5", "1e999")
            safe = await api.post(
                "shipments", content=overflow, headers={"Content-Type": "application/json"}
            )
            assert safe.status_code == 422 and all(
                "input" not in item for item in safe.json()["detail"]
            )
            assert (await api.post("shipments", json=submission())).json()["id"] == "DRIFT-000001"

    asyncio.run(run())


@pytest.mark.parametrize(("prefix", "code"), [(DRIFT, "DRIFT"), (PSEUDO, "P200")])
def test_lifecycle_and_identifier_precedence(prefix: str, code: str) -> None:
    def success(response: httpx.Response, status: int = 200) -> dict[str, Any]:
        body = response.json()
        assert isinstance(body, dict)
        if prefix == PSEUDO:
            assert response.status_code == 200 and body == {"success": True, "data": body["data"]}
            assert isinstance(body["data"], dict)
            return body["data"]
        assert response.status_code == status
        return body

    def rejected(response: httpx.Response, status: int, reason: str) -> None:
        if prefix == PSEUDO:
            failure(response, reason)
        else:
            assert response.status_code == status and response.json()["error"]["code"] == reason

    async def run() -> None:
        async with client(create_app(), prefix) as api:
            sid, tracking = f"{code}-000001", f"{code}TRK000001"
            assert success(await api.post("shipments", json=submission()), 201) == {
                "id": sid,
                "tracking": tracking,
                "state": "CREATED",
                "charge": {"amount": "10.00", "currency": "USD"},
            }
            second = success(await api.post("shipments", json=submission()), 201)
            assert second["id"] == f"{code}-000002"
            label = f"shipments/{sid}/label/ZPL"
            key = "label_url" if prefix == PSEUDO else "url"
            assert success(await api.get(label)) == {
                key: f"https://labels.example/{sid}.zpl",
                "format": "ZPL",
                "tracking": tracking,
            }
            rejected(await api.get("tracking/bad"), 404, "TRACKING_NOT_FOUND")
            for ids, status, reason in (
                ({"id": "bad", "tracking": "bad"}, 404, "SHIPMENT_NOT_FOUND"),
                ({"id": sid, "tracking": "bad"}, 404, "TRACKING_NOT_FOUND"),
                ({"id": sid, "tracking": second["tracking"]}, 409, "IDENTIFIER_MISMATCH"),
            ):
                rejected(await api.post("cancellations", json=ids), status, reason)
            for number in (tracking, second["tracking"]):
                assert success(await api.get(f"tracking/{number}")) == {
                    "tracking": number,
                    "state": "CREATED",
                    "history": [CREATED],
                }
            for ids in ({"tracking": tracking}, {"id": sid, "tracking": tracking}):
                assert success(await api.post("cancellations", json=ids)) == VOID
            assert success(await api.get(f"tracking/{tracking}")) == {
                "tracking": tracking,
                "state": "CANCELLED",
                "history": [CREATED, CANCELLED],
            }
            rejected(await api.get(label), 409, "SHIPMENT_CANCELLED")
            assert success(await api.get(f"tracking/{second['tracking']}"))["history"] == [CREATED]

    asyncio.run(run())


def test_pseudo_business_failures() -> None:
    async def run() -> None:
        async with client(create_app(), PSEUDO) as api:
            rejected = await api.post(
                "shipments", json={**submission(), "service_code": "UNSUPPORTED"}
            )
            assert rejected.status_code == 200
            assert rejected.json() == {
                "success": False,
                "error": {"code": "ERR_901", "message": "Unsupported service code"},
            }
            response = await api.post(
                "shipments", json={**submission(), "service_code": "NO_LABEL"}
            )
            assert response.json()["data"]["id"] == "P200-000001"
            failure(await api.get("shipments/unknown/label/PDF"), "SHIPMENT_NOT_FOUND")
            path = "shipments/P200-000001/label/PNG"
            label = await api.get(path)
            assert label.status_code == 200 and label.json() == {
                "success": True,
                "data": {"label_url": "", "format": "PNG", "tracking": "P200TRK000001"},
            }
            assert (await api.post("cancellations", json={"id": "P200-000001"})).json()[
                "data"
            ] == VOID
            failure(await api.get(path), "SHIPMENT_CANCELLED")

    asyncio.run(run())


def test_authentication_precedes_parsing_and_validation(caplog: pytest.LogCaptureFixture) -> None:
    async def run() -> None:
        app = create_app()
        for prefix, token in TOKENS.items():
            async with client(app, prefix) as api:
                for method, path in (
                    ("POST", "shipments"),
                    ("POST", "cancellations"),
                    ("GET", "shipments/id/label/bad"),
                    ("GET", "tracking/T"),
                ):
                    for headers in (
                        [],
                        [("Authorization", "Basic secret")],
                        [("Authorization", f"Bearer {token}")] * 2,
                        [("Authorization", "Bearer wrong-secret")],
                    ):
                        request = httpx.Request(
                            method,
                            str(api.base_url) + path,
                            headers=[*headers, ("Content-Type", "application/json")],
                            content=b"{",
                        )
                        r = await api.send(request)
                        if prefix == PSEUDO:
                            failure(r, "UNAUTHORIZED")
                        else:
                            assert (
                                r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
                            )
                        assert "secret" not in r.text and token not in r.text
                malformed = await api.post(
                    "shipments", content=b"{", headers={"Content-Type": "application/json"}
                )
                if prefix == PSEUDO:
                    failure(malformed, "VALIDATION_ERROR")
                else:
                    assert malformed.status_code == 422 and malformed.json()["detail"]
                assert (await api.get("shipments/id/label/bad")).status_code == (
                    200 if prefix == PSEUDO else 422
                )
        for token in TOKENS.values():
            assert token not in caplog.text
        assert "wrong-secret" not in caplog.text

    asyncio.run(run())


def test_pseudo_validation_and_framework_routing() -> None:
    async def run() -> None:
        async with client(create_app(), PSEUDO) as api:
            for raw in (
                b'{"private":',
                b"\\xff",
                b'{"private":1e999}',
                b'{"private":"test-sensitive"}',
            ):
                for path in ("shipments", "cancellations"):
                    response = await api.post(
                        path, content=raw, headers={"Content-Type": "application/json"}
                    )
                    failure(response, "VALIDATION_ERROR")
                    assert "private" not in response.text
            failure(
                await api.post(
                    "shipments",
                    json={**submission(), "packages": [], "service_code": "UNSUPPORTED"},
                ),
                "VALIDATION_ERROR",
            )
            failure(await api.post("cancellations", json={}), "VALIDATION_ERROR")
            failure(await api.get("shipments/bad/label/pdf"), "VALIDATION_ERROR")
            assert (await api.get("unknown")).status_code == 404
            assert (await api.get("shipments")).status_code == 405
            assert (await api.post("shipments", json=submission())).json()["data"][
                "id"
            ] == "P200-000001"

    asyncio.run(run())


def test_three_carriers_are_isolated_per_factory() -> None:
    async def run() -> None:
        app = create_app(token="private-fixture")
        for prefix in TOKENS:
            async with client(app, prefix) as api, client(create_app(), prefix) as fresh:
                if prefix == REFERENCE:
                    assert (await api.post("shipments", json=submission())).status_code == 401
                    api.headers["Authorization"] = "Bearer private-fixture"
                for other, token in TOKENS.items():
                    if other != prefix:
                        denial = await api.post(
                            "shipments",
                            json=submission(),
                            headers={"Authorization": f"Bearer {token}"},
                        )
                        if prefix == PSEUDO:
                            failure(denial, "UNAUTHORIZED")
                        else:
                            assert denial.status_code == 401
                created = await api.post("shipments", json=submission())
                data = created.json()["data"] if prefix == PSEUDO else created.json()
                missing = await fresh.get("tracking/" + data["tracking"])
                if prefix == PSEUDO:
                    failure(missing, "TRACKING_NOT_FOUND")
                else:
                    assert missing.status_code == 404
                assert (await fresh.post("shipments", json=submission())).json() == created.json()
                foreign = await api.post(
                    "cancellations",
                    json={"id": "REF-000001" if prefix != REFERENCE else "DRIFT-000001"},
                )
                if prefix == PSEUDO:
                    failure(foreign, "SHIPMENT_NOT_FOUND")
                else:
                    assert foreign.status_code == 404
        async with client(app, DRIFT) as drift, client(app, PSEUDO) as pseudo:
            assert (await drift.post("cancellations", json={"id": "DRIFT-000001"})).json() == VOID
            assert (await pseudo.get("tracking/P200TRK000001")).json()["data"]["state"] == "CREATED"

    asyncio.run(run())


def test_store_retains_submission_and_isolates_snapshots() -> None:
    store = ShipmentStore("DRIFT")
    body = ShipmentRequest.model_validate(submission())
    first = store.create(body)
    body.packages.clear()
    assert store._by_id[first.id] is store._by_tracking[first.tracking]
    assert (
        store._by_id[first.id].submission.model_dump()
        == ShipmentRequest.model_validate(submission()).model_dump()
    )
    assert store.cancel(first.id, None) != first
    first.history.clear()
    assert first.history == [CREATED]
    assert store.label(first.id) == Failure.SHIPMENT_CANCELLED
    current = store.track(first.tracking)
    assert isinstance(current, Shipment) and current.history == [CREATED, CANCELLED]


@pytest.mark.parametrize("prefix", [PSEUDO, DRIFT])
def test_concurrent_indexes_and_tracking_during_cancellation(prefix: str) -> None:
    async def run() -> None:
        async with client(create_app(), prefix) as api:
            responses = await asyncio.gather(
                *(api.post("shipments", json=submission()) for _ in range(12))
            )
            created = [r.json()["data"] if prefix == PSEUDO else r.json() for r in responses]
            assert {s["id"][-6:] for s in created} == {f"{i:06d}" for i in range(1, 13)}
            assert len({s["tracking"] for s in created}) == 12

            async def race(shipment: dict[str, str]) -> None:
                snapshot, cancelled = await asyncio.gather(
                    api.get("tracking/" + shipment["tracking"]),
                    api.post(
                        "cancellations",
                        json={"id": shipment["id"], "tracking": shipment["tracking"]},
                    ),
                )
                body = snapshot.json()["data"] if prefix == PSEUDO else snapshot.json()
                assert body["tracking"] == shipment["tracking"]
                assert (body["state"], body["history"]) in [
                    ("CREATED", [CREATED]),
                    ("CANCELLED", [CREATED, CANCELLED]),
                ]
                assert (cancelled.json()["data"] if prefix == PSEUDO else cancelled.json()) == VOID

            await asyncio.gather(*(race(item) for item in created))

    asyncio.run(run())
