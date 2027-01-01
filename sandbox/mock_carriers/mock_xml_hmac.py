import hmac
import re
import time
from collections.abc import Callable, Coroutine
from io import BytesIO
from typing import Any
from xml.etree import ElementTree as ET

from defusedxml import ElementTree as safe_xml  # type: ignore[import-untyped]
from fastapi import APIRouter, Request, Response
from fastapi.routing import APIRoute

from .schemas import Cancellation, Package, ShipmentRequest
from .shipments import Failure, ShipmentStore

LIMIT = 256 * 1024
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
MEDIA = re.compile(r'application/xml(?:\s*;\s*charset\s*=\s*(?:utf-8|"utf-8"))?', re.I | re.ASCII)


def element(tag: str, **fields: str) -> ET.Element:
    root = ET.Element(tag)
    for name, value in fields.items():
        ET.SubElement(root, name).text = value
    return root


def response(root: ET.Element, status: int = 200) -> Response:
    return Response(ET.tostring(root, encoding="utf-8"), status, media_type="application/xml")


def error(status: int, code: str, message: str) -> Response:
    root = element("error", code=code, message=message)
    if status in (401, 422):
        ET.SubElement(root, "details").text = "X" * 4096
    return response(root, status)


def failure(reason: Failure) -> Response:
    status, message = {
        Failure.SHIPMENT_NOT_FOUND: (404, "Shipment does not exist."),
        Failure.TRACKING_NOT_FOUND: (404, "Tracking number does not exist."),
        Failure.IDENTIFIER_MISMATCH: (409, "Identifiers refer to different shipments."),
        Failure.SHIPMENT_CANCELLED: (409, "Shipment is cancelled."),
    }[reason]
    return error(status, reason, message)


def authenticated(request: Request, body: bytes, now: int) -> bool:
    stamps = request.headers.getlist("x-carrier-timestamp")
    signs = request.headers.getlist("x-carrier-sign")
    if len(stamps) != 1 or len(signs) != 1:
        return False
    stamp, sign = stamps[0], signs[0]
    if not re.fullmatch("[0-9]{1,12}", stamp) or abs(now - int(stamp)) > 300:
        return False
    if not re.fullmatch("[0-9a-f]{64}", sign):
        return False
    payload = b"\n".join(
        (
            stamp.encode("ascii"),
            request.method.upper().encode("ascii"),
            request.scope["raw_path"],
            b"" if request.method == "GET" else body,
        )
    )
    return hmac.compare_digest(hmac.digest(b"xml-hmac-test-key", payload, "sha256").hex(), sign)


def parse(body: bytes, tag: str) -> ET.Element:
    decoded = body.decode("utf-8-sig")
    declaration = re.match(r"<\?xml\s+[^?]*?encoding\s*=\s*(['\"])(.*?)\1", decoded)
    if "\x00" in decoded or (declaration and declaration[2].lower() != "utf-8"):
        raise ValueError
    stream = safe_xml.iterparse(
        BytesIO(body),
        events=("start", "end", "start-ns"),
        forbid_dtd=True,
        forbid_entities=True,
        forbid_external=True,
    )
    depth = nodes = 0
    for event, node in stream:
        if event == "start-ns":
            raise ValueError
        if event == "start":
            depth += 1
            nodes += 1
            if depth > 40 or nodes > 50000 or node.attrib:
                raise ValueError
        else:
            depth -= 1
            if node.tail and node.tail.strip(" \t\r\n"):
                raise ValueError
    root: ET.Element = stream.root
    if root.tag != tag:
        raise ValueError
    return root


def children(node: ET.Element) -> list[ET.Element]:
    if (node.text or "").strip(" \t\r\n") or any((c.tail or "").strip(" \t\r\n") for c in node):
        raise ValueError
    return list(node)


def fields(node: ET.Element) -> dict[str, object]:
    result: dict[str, object] = {}
    for child in children(node):
        name = child.tag
        if name in result:
            raise ValueError
        if node.tag == "shipment" and name in ("sender", "consignee"):
            result[name] = fields(child)
        elif node.tag == "shipment" and name == "packages":
            packages = children(child)
            if any(p.tag != "package" for p in packages):
                raise ValueError
            result[name] = [fields(p) for p in packages]
        elif len(child):
            raise ValueError
        elif node.tag == "package" and name in Package.model_fields:
            value = (child.text or "").strip(" \r\t\n")
            if not NUMBER.fullmatch(value):
                raise ValueError
            result[name] = float(value)
        else:
            result[name] = child.text or ""
    return result


def xml_hmac_router(clock: Callable[[], float] = time.time) -> APIRouter:
    class SignedRoute(APIRoute):
        def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
            handle = super().get_route_handler()

            async def bounded(request: Request) -> Response:
                body = bytearray()
                async for chunk in request.stream():
                    if len(body) + len(chunk) > LIMIT:
                        return error(413, "PAYLOAD_TOO_LARGE", "Request body too large.")
                    body.extend(chunk)
                raw = bytes(body)
                if not authenticated(request, raw, int(clock())):
                    return error(401, "UNAUTHORIZED", "Valid signature required.")
                if request.method == "POST":
                    if not MEDIA.fullmatch(request.headers.get("content-type", "")):
                        return error(415, "UNSUPPORTED_MEDIA_TYPE", "Expected UTF-8 XML.")
                elif raw:
                    return error(422, "VALIDATION_ERROR", "Invalid request.")
                request.state.raw_body = raw
                return await handle(request)

            return bounded

    router = APIRouter(prefix="/xml-hmac/v1", route_class=SignedRoute)
    store = ShipmentStore("XML")

    @router.post("/shipments", status_code=201)
    def create(request: Request) -> Response:
        try:
            submission = ShipmentRequest.model_validate(
                fields(parse(request.state.raw_body, "shipment"))
            )
        except (ValueError, ET.ParseError):
            return error(422, "VALIDATION_ERROR", "Invalid request.")
        shipment = store.create(submission)
        root = element("shipment", id=shipment.id, tracking=shipment.tracking, state="CREATED")
        root.append(element("charge", amount="10.00", currency="USD"))
        return response(root, 201)

    @router.get("/shipments/{shipment_id}/label/{label_format}")
    def label(shipment_id: str, label_format: str) -> Response:
        if label_format not in ("PDF", "PNG", "ZPL"):
            return error(422, "VALIDATION_ERROR", "Invalid request.")
        shipment = store.label(shipment_id)
        if isinstance(shipment, Failure):
            return failure(shipment)
        url = f"https://labels.example/{shipment.id}.{label_format.lower()}"
        return response(element("label", url=url, format=label_format, tracking=shipment.tracking))

    @router.get("/tracking/{tracking_number}")
    def track(tracking_number: str) -> Response:
        shipment = store.track(tracking_number)
        if isinstance(shipment, Failure):
            return failure(shipment)
        events = shipment.history
        root = element("tracking_response", tracking=shipment.tracking, state=events[-1]["status"])
        ET.SubElement(root, "history").extend(element("event", **event) for event in events)
        return response(root)

    @router.post("/cancellations")
    def cancel(request: Request) -> Response:
        try:
            ids = Cancellation.model_validate(fields(parse(request.state.raw_body, "cancellation")))
        except (ValueError, ET.ParseError):
            return error(422, "VALIDATION_ERROR", "Invalid request.")
        result = store.cancel(ids.id, ids.tracking)
        if isinstance(result, Failure):
            return failure(result)
        return response(
            element(
                "cancellation", voided="true", refund="NOT_APPLICABLE", note="Shipment cancelled."
            )
        )

    return router
