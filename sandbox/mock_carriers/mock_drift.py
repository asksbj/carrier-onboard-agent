from fastapi import APIRouter
from fastapi.responses import JSONResponse

from .schemas import Address, Nonblank, ShipmentRequest
from .shipments import ShipmentStore
from .standard_json import bearer_route, created, error, register_lifecycle


class Consignee(Address):
    zip_code: Nonblank


class DriftRequest(ShipmentRequest):
    consignee: Consignee


def drift_router() -> APIRouter:
    auth = bearer_route("drift-test-token")
    router = APIRouter(prefix="/drift", route_class=auth)
    store = ShipmentStore("DRIFT")

    @router.post("/v1/shipments")
    @router.get("/v1/shipments/{shipment_id}/label/{label_format}")
    @router.get("/v1/tracking/{tracking_number}")
    @router.post("/v1/cancellations")
    def moved() -> JSONResponse:
        return error(404, "API_VERSION_MOVED", "Use /drift/v2.")

    current = APIRouter(prefix="/v2", route_class=auth)

    @current.post("/shipments", status_code=201)
    def create(body: DriftRequest) -> dict[str, object]:
        return created(store.create(body))

    register_lifecycle(current, store)
    router.include_router(current)
    return router
