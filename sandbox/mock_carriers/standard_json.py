"""Shared HTTP behavior for carriers using the standard JSON contract."""

from collections.abc import Callable, Coroutine, Mapping, Sequence
from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from .schemas import Cancellation
from .shipments import Failure, Shipment, ShipmentStore


def valid_bearer(request: Request, token: str) -> bool:
    credentials = request.headers.getlist("authorization")
    if len(credentials) != 1:
        return False
    scheme, _, value = credentials[0].partition(" ")
    return scheme.lower() == "bearer" and value == token


def error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message}},
        status_code=status,
        headers={"WWW-Authenticate": "Bearer"} if status == 401 else None,
    )


def bearer_route(token: str) -> type[APIRoute]:
    if not token or any(char.isspace() for char in token):
        raise ValueError("Expected a nonempty synthetic token without whitespace.")

    class BearerRoute(APIRoute):
        def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
            handle = super().get_route_handler()

            async def authenticated(request: Request) -> Response:
                # Authenticate before body parsing, including for malformed JSON.
                if not valid_bearer(request, token):
                    return error(401, "UNAUTHORIZED", "Valid bearer credentials required.")
                try:
                    return await handle(request)
                except RequestValidationError as exc:
                    try:
                        return await request_validation_exception_handler(request, exc)
                    except ValueError:
                        # Nonfinite input cannot be echoed by the JSON error serializer.
                        details = [
                            {key: item[key] for key in ("loc", "type", "msg")}
                            for item in exc.errors()
                        ]
                        return JSONResponse({"detail": details}, status_code=422)

            return authenticated

    return BearerRoute


def created(shipment: Shipment) -> dict[str, object]:
    return {
        "id": shipment.id,
        "tracking": shipment.tracking,
        "state": "CREATED",
        "charge": {"amount": "10.00", "currency": "USD"},
    }


def business_error(reason: Failure) -> JSONResponse:
    match reason:
        case Failure.SHIPMENT_NOT_FOUND:
            return error(404, reason, "Shipment does not exist.")
        case Failure.TRACKING_NOT_FOUND:
            return error(404, reason, "Tracking number does not exist.")
        case Failure.SHIPMENT_CANCELLED:
            return error(409, reason, "Shipment is cancelled.")
        case Failure.IDENTIFIER_MISMATCH:
            return error(409, reason, "Identifiers refer to different shipments.")


type History = Sequence[Mapping[str, str | int]]


def register_lifecycle(
    router: APIRouter,
    store: ShipmentStore,
    *,
    history: Callable[[Shipment], History] = lambda shipment: shipment.history,
) -> None:
    @router.get("/shipments/{shipment_id}/label/{label_format}")
    def label(shipment_id: str, label_format: Literal["PDF", "PNG", "ZPL"]) -> JSONResponse:
        shipment = store.label(shipment_id)
        if isinstance(shipment, Failure):
            return business_error(shipment)
        return JSONResponse(
            {
                "url": f"https://labels.example/{shipment.id}.{label_format.lower()}",
                "format": label_format,
                "tracking": shipment.tracking,
            }
        )

    @router.get("/tracking/{tracking_number}")
    def track(tracking_number: str) -> JSONResponse:
        shipment = store.track(tracking_number)
        if isinstance(shipment, Failure):
            return business_error(shipment)
        events = history(shipment)
        return JSONResponse(
            {"tracking": shipment.tracking, "state": events[-1]["status"], "history": events}
        )

    @router.post("/cancellations")
    def cancel(body: Cancellation) -> JSONResponse:
        result = store.cancel(body.id, body.tracking)
        if isinstance(result, Failure):
            return business_error(result)
        return JSONResponse(
            {"voided": True, "refund": "NOT_APPLICABLE", "note": "Shipment cancelled."}
        )
