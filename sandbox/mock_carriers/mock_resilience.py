import re
from collections.abc import Callable, Coroutine
from threading import Lock
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from .schemas import ShipmentRequest
from .shipments import ShipmentStore
from .standard_json import created, error, register_lifecycle


class ApiKeyRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()
        requires_key = self.path.endswith("/shipments")

        async def authenticated(request: Request) -> Response:
            if request.headers.getlist("x-api-key") != ["resilience-test-key"]:
                return JSONResponse(
                    {"error": {"code": "UNAUTHORIZED", "message": "Valid API key required."}},
                    status_code=401,
                )
            if requires_key:
                keys = request.headers.getlist("idempotency-key")
                if len(keys) != 1 or not re.fullmatch(r"[!-~]{1,128}", keys[0]):
                    return error(422, "VALIDATION_ERROR", "One valid Idempotency-Key required.")
            try:
                return await handle(request)
            except RequestValidationError as exc:
                try:
                    return await request_validation_exception_handler(request, exc)
                except ValueError:
                    # Validation inputs can contain nonfinite values that JSON cannot serialize.
                    details = [
                        {k: item[k] for k in ("loc", "type", "msg")} for item in exc.errors()
                    ]
                    return JSONResponse({"detail": details}, status_code=422)

        return authenticated


def resilience_router() -> APIRouter:
    router = APIRouter(prefix="/resilience/v1", route_class=ApiKeyRoute)
    store = ShipmentStore("RES")
    lock = Lock()
    # A present key with no record has received its initial 429.
    records: dict[str, tuple[ShipmentRequest, dict[str, object]] | None] = {}

    @router.post("/shipments", status_code=201)
    def create(body: ShipmentRequest, request: Request) -> Response:
        key = request.headers["idempotency-key"]
        with lock:
            if key not in records:
                records[key] = None
                limited = error(429, "RATE_LIMITED", "Retry the shipment request.")
                limited.headers["Retry-After"] = "1"
                return limited
            record = records[key]
            if record is None:
                result = created(store.create(body))
                records[key] = (body, result)
            else:
                original, result = record
                if original != body:
                    return error(
                        409, "IDEMPOTENCY_CONFLICT", "Key already used for another shipment."
                    )
            return JSONResponse(result, status_code=201)

    register_lifecycle(router, store)
    return router
