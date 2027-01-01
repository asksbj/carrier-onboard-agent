import asyncio
import json

import httpx
from test_reference_carrier import CANCELLED, CREATED, VOID, submission

from sandbox.app import create_app

AUTH = ("X-API-Key", "resilience-test-key")
KEY = ("Idempotency-Key", "first")


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()), base_url="http://test/resilience/v1/"
    )


def test_invalid_requests_leave_first_attempt_available() -> None:
    async def run() -> None:
        async with client() as api:
            for method, path in (
                ("POST", "shipments"),
                ("GET", "shipments/x/label/bad"),
                ("GET", "tracking/x"),
                ("POST", "cancellations"),
            ):
                for creds in ([], [AUTH, AUTH], [(AUTH[0], "wrong")], [(AUTH[0], "")]):
                    reply = await api.request(method, path, headers=[*creds, KEY], content=b"{")
                    assert (
                        reply.status_code == 401 and reply.json()["error"]["code"] == "UNAUTHORIZED"
                    )
                    assert "WWW-Authenticate" not in reply.headers
            for keys in ([], [KEY, KEY], [(KEY[0], "")], [(KEY[0], "a b")], [(KEY[0], "a" * 129)]):
                reply = await api.post("shipments", headers=[AUTH, *keys], json=submission())
                assert reply.status_code == 422
            for raw in (b"{", b"{}", b'{"packages":NaN}'):
                reply = await api.post("shipments", headers=[AUTH, KEY], content=raw)
                assert reply.status_code == 422
            first = await api.post("shipments", headers=[AUTH, KEY], json=submission())
            assert first.status_code == 429 and first.headers["Retry-After"] == "1"
            assert first.json()["error"]["code"] == "RATE_LIMITED"

    asyncio.run(run())


def test_idempotency_lifecycle() -> None:
    async def run() -> None:
        async with client() as api:
            api.headers.update(dict([AUTH, KEY]))
            body = submission()
            assert (await api.post("shipments", json=body)).status_code == 429
            body["client_reference"] = "changed after limit"
            created = await api.post("shipments", json=body)
            assert created.status_code == 201 and created.json()["id"] == "RES-000001"
            del api.headers[KEY[0]]
            label = await api.get("shipments/RES-000001/label/PDF")
            assert label.json()["url"] == "https://labels.example/RES-000001.pdf"
            path = "tracking/RESTRK000001"
            assert (await api.get(path)).json()["history"] == [CREATED]
            for _ in range(2):
                assert (await api.post("cancellations", json={"id": "RES-000001"})).json() == VOID
            assert (await api.get(path)).json()["history"] == [CREATED, CANCELLED]
            body["sender"]["street2"] = None
            body = dict(reversed(body.items()))
            api.headers.update(dict([KEY]))
            replay = await api.post("shipments", json=body)
            assert replay.status_code == 201 and replay.content == created.content
            body["packages"].reverse()
            conflict = await api.post("shipments", json=body)
            assert (
                conflict.status_code == 409
                and conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
            )
            api.headers[KEY[0]] = "~" * 128
            assert (await api.post("shipments", json=body)).status_code == 429
            assert (await api.post("shipments", json=body)).json()["id"] == "RES-000002"

    asyncio.run(run())


def test_concurrent_creates_and_factory_isolation() -> None:
    async def run() -> None:
        async with client() as api, client() as other:

            async def create(target: httpx.AsyncClient) -> httpx.Response:
                return await target.post("shipments", headers=[AUTH, KEY], json=submission())

            assert (await create(other)).status_code == 429
            batch = await asyncio.gather(*(create(api) for _ in range(32)))
            assert sorted(r.status_code for r in batch) == [201] * 31 + [429]
            assert {r.json()["id"] for r in batch if r.status_code == 201} == {"RES-000001"}
            assert (await other.get("tracking/RESTRK000001", headers=[AUTH])).status_code == 404
            assert (await create(other)).json()["id"] == "RES-000001"
            for expected in (429, 201):
                reply = await api.post(
                    "shipments", headers=[AUTH, (KEY[0], "next")], json=submission()
                )
                assert reply.status_code == expected
            assert reply.json()["id"] == "RES-000002"

    asyncio.run(run())


def test_validation_response_preserves_first_attempt() -> None:
    async def run() -> None:
        async with client() as api:
            for key, weight in (("finite", -1), ("nonfinite", float("nan"))):
                body = submission()
                body["packages"][0]["weight_kg"] = weight
                headers = [AUTH, (KEY[0], key), ("Content-Type", "application/json")]
                reply = await api.post("shipments", headers=headers, content=json.dumps(body))
                assert reply.status_code == 422
                (detail,) = reply.json()["detail"]
                assert detail["loc"] == ["body", "packages", 0, "weight_kg"]
                if key == "finite":
                    assert detail["input"] == -1 and detail["ctx"] == {"gt": 0.0}
                    assert detail["type"] == "greater_than"
                else:
                    assert set(detail) == {"loc", "type", "msg"}
                    assert detail["type"] == "finite_number"
                first = await api.post("shipments", headers=headers, json=submission())
                assert first.status_code == 429 and first.headers["Retry-After"] == "1"

    asyncio.run(run())
