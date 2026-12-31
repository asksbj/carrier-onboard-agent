from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel, Field

from .schemas import Measurement, ShipmentFields
from .shipments import Shipment, ShipmentStore
from .standard_json import bearer_route, created, register_lifecycle


class Package(BaseModel, extra="forbid"):
    weight_oz: Measurement
    length_in: Measurement
    width_in: Measurement
    height_in: Measurement


class FormatRequest(ShipmentFields):
    packages: Annotated[list[Package], Field(min_length=1)]


def history(shipment: Shipment) -> list[dict[str, int | str]]:
    events: list[dict[str, int | str]] = [{"timestamp": 1767225600000, "status": "CREATED"}]
    if shipment.cancelled:
        events.append({"timestamp": 1767225660000, "status": "CANCELLED"})
    return events


def format_chaos_router() -> APIRouter:
    router = APIRouter(prefix="/format-chaos/v1", route_class=bearer_route("format-test-token"))
    store = ShipmentStore("FMT")

    @router.post("/shipments", status_code=201)
    def create(body: FormatRequest) -> dict[str, object]:
        return created(store.create(body))

    register_lifecycle(router, store, history=history)
    return router
