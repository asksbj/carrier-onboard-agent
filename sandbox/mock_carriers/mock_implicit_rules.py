from fastapi import APIRouter
from fastapi.responses import JSONResponse

from .schemas import ShipmentRequest
from .shipments import ShipmentStore
from .standard_json import bearer_route, created, error, register_lifecycle


def implicit_rules_router() -> APIRouter:
    router = APIRouter(prefix="/implicit-rules/v1", route_class=bearer_route("rules-test-token"))
    store = ShipmentStore("RULE")

    @router.post("/shipments", status_code=201)
    def create(body: ShipmentRequest) -> JSONResponse:
        if any(package.weight_kg > 30 for package in body.packages):
            return error(
                422, "CARRIER_BUSINESS_RULE", "Package exceeds the maximum allowed weight."
            )
        if body.consignee.country_code.upper() == "ZZ":
            return error(422, "CARRIER_BUSINESS_RULE", "Destination is not supported.")
        return JSONResponse(created(store.create(body)), status_code=201)

    register_lifecycle(router, store)
    return router
