from fastapi import APIRouter

from .schemas import ShipmentRequest
from .shipments import ShipmentStore
from .standard_json import bearer_route, created, register_lifecycle


def reference_router(token: str) -> APIRouter:
    router = APIRouter(prefix="/reference/v1", route_class=bearer_route(token))
    store = ShipmentStore("REF")

    @router.post("/shipments", status_code=201)
    def create(body: ShipmentRequest) -> dict[str, object]:
        return created(store.create(body))

    register_lifecycle(router, store)
    return router
