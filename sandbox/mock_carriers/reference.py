from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from threading import Lock
from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, model_validator

Nonblank = Annotated[str, Field(pattern=r"\S")]
Measurement = Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)]


class Address(BaseModel, extra="forbid"):
    name: Nonblank
    street: Nonblank
    city: Nonblank
    country_code: Annotated[str, Field(pattern="^[A-Za-z]{2}$")]
    phone: Nonblank
    street2: str | None = None
    state: str | None = None
    zip_code: str | None = None


class Package(BaseModel, extra="forbid"):
    weight_kg: Measurement
    length_cm: Measurement
    width_cm: Measurement
    height_cm: Measurement


class ShipmentRequest(BaseModel, extra="forbid"):
    client_reference: Nonblank
    service_code: Nonblank
    sender: Address
    consignee: Address
    packages: Annotated[list[Package], Field(min_length=1)]


class Cancellation(BaseModel, extra="forbid"):
    id: Nonblank | None = None
    tracking: Nonblank | None = None

    @model_validator(mode="after")
    def require_identifier(self) -> Self:
        if self.id is None and self.tracking is None:
            raise ValueError("Provide id or tracking.")
        return self


@dataclass
class Shipment:
    id: str
    tracking: str
    submission: ShipmentRequest
    cancelled: bool = False


def error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message}},
        status_code=status,
        headers={"WWW-Authenticate": "Bearer"} if status == 401 else None,
    )


def reference_router(token: str) -> APIRouter:
    if not token or any(char.isspace() for char in token):
        raise ValueError("Expected a nonempty synthetic token without whitespace.")

    class BearerRoute(APIRoute):
        def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
            handle = super().get_route_handler()

            async def authenticated(request: Request) -> Response:
                # Authenticate before body parsing, including for malformed JSON.
                credentials = request.headers.getlist("authorization")
                scheme, _, value = credentials[0].partition(" ") if credentials else ("", "", "")
                if len(credentials) != 1 or scheme.lower() != "bearer" or value != token:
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

    router = APIRouter(prefix="/reference/v1", route_class=BearerRoute)
    by_id: dict[str, Shipment] = {}
    by_tracking: dict[str, Shipment] = {}
    lock = Lock()

    @router.post("/shipments", status_code=201)
    def create(body: ShipmentRequest) -> dict[str, object]:
        with lock:
            sequence = f"{len(by_id) + 1:06d}"
            shipment = Shipment(f"REF-{sequence}", f"REFTRK{sequence}", body)
            by_id[shipment.id] = by_tracking[shipment.tracking] = shipment
            return {
                "id": shipment.id,
                "tracking": shipment.tracking,
                "state": "CREATED",
                "charge": {"amount": "10.00", "currency": "USD"},
            }

    @router.get("/shipments/{shipment_id}/label/{label_format}")
    def label(shipment_id: str, label_format: Literal["PDF", "PNG", "ZPL"]) -> JSONResponse:
        with lock:
            shipment = by_id.get(shipment_id)
            if shipment is None:
                return error(404, "SHIPMENT_NOT_FOUND", "Shipment does not exist.")
            if shipment.cancelled:
                return error(409, "SHIPMENT_CANCELLED", "Shipment is cancelled.")
            return JSONResponse(
                {
                    "url": f"https://labels.example/{shipment.id}.{label_format.lower()}",
                    "format": label_format,
                    "tracking": shipment.tracking,
                }
            )

    @router.get("/tracking/{tracking_number}")
    def track(tracking_number: str) -> JSONResponse:
        with lock:
            shipment = by_tracking.get(tracking_number)
            if shipment is None:
                return error(404, "TRACKING_NOT_FOUND", "Tracking number does not exist.")
            # The two fixed events are fully determined by the lifecycle state.
            history = [{"time": "2026-01-01T00:00:00Z", "status": "CREATED"}]
            if shipment.cancelled:
                history.append({"time": "2026-01-01T00:01:00Z", "status": "CANCELLED"})
            return JSONResponse(
                {
                    "tracking": shipment.tracking,
                    "state": history[-1]["status"],
                    "history": history,
                }
            )

    @router.post("/cancellations")
    def cancel(body: Cancellation) -> JSONResponse:
        with lock:
            shipment = by_id.get(body.id) if body.id is not None else None
            tracked = by_tracking.get(body.tracking) if body.tracking is not None else None
            if body.id is not None and shipment is None:
                return error(404, "SHIPMENT_NOT_FOUND", "Shipment does not exist.")
            if body.tracking is not None and tracked is None:
                return error(404, "TRACKING_NOT_FOUND", "Tracking number does not exist.")
            if shipment is not None and tracked is not None and shipment is not tracked:
                return error(
                    409, "IDENTIFIER_MISMATCH", "Identifiers refer to different shipments."
                )
            target = shipment or tracked
            assert target is not None
            target.cancelled = True
            return JSONResponse(
                {"voided": True, "refund": "NOT_APPLICABLE", "note": "Shipment cancelled."}
            )

    return router
