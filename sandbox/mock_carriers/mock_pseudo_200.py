from collections.abc import Callable, Coroutine
from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException

from .schemas import Cancellation, ShipmentRequest
from .shipments import Failure, ShipmentStore
from .standard_json import created, valid_bearer


def failure(code: str, message: str) -> JSONResponse:
    return JSONResponse({"success": False, "error": {"code": code, "message": message}})


def business_failure(reason: Failure) -> JSONResponse:
    messages = {
        Failure.SHIPMENT_NOT_FOUND: "Shipment does not exist.",
        Failure.TRACKING_NOT_FOUND: "Tracking number does not exist.",
        Failure.SHIPMENT_CANCELLED: "Shipment is cancelled.",
        Failure.IDENTIFIER_MISMATCH: "Identifiers refer to different shipments.",
    }
    return failure(reason, messages[reason])


class PseudoRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def authenticated(request: Request) -> Response:
            if not valid_bearer(request, "pseudo200-test-token"):
                return failure("UNAUTHORIZED", "Valid bearer credentials required.")
            try:
                return await handle(request)
            except RequestValidationError:
                return failure("VALIDATION_ERROR", "Invalid request.")
            except HTTPException as exc:
                # FastAPI reports body decoding failures separately from schema errors.
                if exc.status_code != 400 or exc.detail != "There was an error parsing the body":
                    raise
                return failure("VALIDATION_ERROR", "Invalid request.")

        return authenticated


def pseudo_200_router() -> APIRouter:
    router = APIRouter(prefix="/pseudo200/v1", route_class=PseudoRoute)
    store = ShipmentStore("P200")

    @router.post("/shipments")
    def create(body: ShipmentRequest) -> JSONResponse:
        if body.service_code == "UNSUPPORTED":
            return failure("ERR_901", "Unsupported service code")
        return JSONResponse({"success": True, "data": created(store.create(body))})

    @router.get("/shipments/{shipment_id}/label/{label_format}")
    def label(shipment_id: str, label_format: Literal["PDF", "PNG", "ZPL"]) -> JSONResponse:
        shipment = store.label(shipment_id)
        if isinstance(shipment, Failure):
            return business_failure(shipment)
        url = (
            ""
            if shipment.service_code == "NO_LABEL"
            else f"https://labels.example/{shipment.id}.{label_format.lower()}"
        )
        return JSONResponse(
            {
                "success": True,
                "data": {"label_url": url, "format": label_format, "tracking": shipment.tracking},
            }
        )

    @router.get("/tracking/{tracking_number}")
    def track(tracking_number: str) -> JSONResponse:
        shipment = store.track(tracking_number)
        if isinstance(shipment, Failure):
            return business_failure(shipment)
        history = shipment.history
        return JSONResponse(
            {
                "success": True,
                "data": {
                    "tracking": shipment.tracking,
                    "state": history[-1]["status"],
                    "history": history,
                },
            }
        )

    @router.post("/cancellations")
    def cancel(body: Cancellation) -> JSONResponse:
        result = store.cancel(body.id, body.tracking)
        if isinstance(result, Failure):
            return business_failure(result)
        return JSONResponse(
            {
                "success": True,
                "data": {"voided": True, "refund": "NOT_APPLICABLE", "note": "Shipment cancelled."},
            }
        )

    return router
