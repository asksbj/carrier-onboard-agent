"""Hand-authored acceptance fixtures for the seven local sandbox carriers."""

import json
from typing import Any

from test_mapping_engine import field

from carrier_onboard.mapping import CarrierMappingConfig, load_config, validate_config

PREFIX = {
    "REF": "/reference/v1",
    "DRIFT": "/drift/v2",
    "P200": "/pseudo200/v1",
    "RULE": "/implicit-rules/v1",
    "FMT": "/format-chaos/v1",
    "XML": "/xml-hmac/v1",
    "RES": "/resilience/v1",
}


def carrier_config(
    code: str, *, stale_path: bool = False, stale_postal: bool = False
) -> CarrierMappingConfig:
    xml = code == "XML"
    pseudo = code == "P200"
    create = [
        field("$.reference_id", "/client_reference"),
        field("$.service_level", "/service_code"),
    ]
    for source, target in (("shipper", "sender"), ("recipient", "consignee")):
        for canonical, wire in (
            ("name", "name"),
            ("street1", "street"),
            ("street2", "street2"),
            ("city", "city"),
            ("state", "state"),
            ("postal_code", "zip_code"),
            ("country_iso2", "country_code"),
            ("phone", "phone"),
        ):
            if stale_postal and target == "consignee" and canonical == "postal_code":
                wire = "postal_code"
            create.append(field(f"$.{source}.{canonical}", f"/{target}/{wire}", on_null="omit"))
    measurements = []
    for name in ("weight", "length", "width", "height"):
        weight = name == "weight"
        unit = ("oz" if weight else "in") if code == "FMT" else ("kg" if weight else "cm")
        measurements.append(
            field(
                "$.weight" if weight else f"$.dimensions.{name}",
                f"/{name}_{unit}",
                transformers=[
                    {
                        "type": "unit_convert",
                        "from_unit": {"source": "$.weight_unit" if weight else "$.dim_unit"},
                        "to_unit": unit,
                    }
                ],
            )
        )
    create.append(
        {
            "type": "collection",
            "source": "$.parcels",
            "target": "/packages",
            "item_mapping": measurements,
        }
    )
    status = {
        "type": "enum_map",
        "mappings": [
            {"from": "CREATED", "to": "PRE_TRANSIT"},
            {"from": "CANCELLED", "to": "UNKNOWN"},
        ],
    }
    requests = {
        "create_shipment": create,
        "get_label": [
            field("$.shipment_id", "/shipment_id"),
            field("$.label_format", "/label_format"),
        ],
        "track_parcel": [field("$.tracking_number", "/tracking_number")],
        "cancel_shipment": [
            field("$.shipment_id", "/id", on_null="omit"),
            field("$.tracking_number", "/tracking", on_null="omit"),
        ],
    }
    routes = {
        "create_shipment": ("POST", "/shipments", "shipment"),
        "get_label": ("GET", "/shipments/{shipment_id}/label/{label_format}", "label"),
        "track_parcel": ("GET", "/tracking/{tracking_number}", "tracking_response"),
        "cancel_shipment": ("POST", "/cancellations", "cancellation"),
    }
    columns = {
        "create_shipment": [
            ("id", "shipment_id"),
            ("tracking", "tracking_number"),
            ("state", "status"),
            ("charge.amount", "total_charge/amount"),
            ("charge.currency", "total_charge/currency"),
        ],
        "get_label": [
            ("label_url" if pseudo else "url", "label_url"),
            ("format", "label_format"),
            ("tracking", "tracking_number"),
        ],
        "track_parcel": [("tracking", "tracking_number"), ("state", "canonical_status")],
        "cancel_shipment": [
            ("voided", "cancelled"),
            ("refund", "refund_status"),
            ("note", "message"),
        ],
    }
    operations = {}
    for op, (method, path, root) in routes.items():
        prefix = f"/{root}/" if xml else "$.data." if pseudo else "$."
        rules = []
        for source, target in columns[op]:
            transforms: list[dict[str, Any]] = []
            if target == "canonical_status":
                transforms.append(status)
            if xml and target == "cancelled":
                transforms.append({"type": "cast", "target_type": "bool"})
            rules.append(
                field(
                    prefix + (source.replace(".", "/") if xml else source),
                    "/" + target,
                    transformers=transforms,
                )
            )
        if op == "track_parcel":
            item = "./" if xml else "$."
            dates = (
                [{"type": "date_format", "input_format": "unix_ms", "output_format": "iso8601"}]
                if code == "FMT"
                else []
            )
            rules.append(
                {
                    "type": "collection",
                    "source": prefix + ("history/event" if xml else "history"),
                    "target": "/events",
                    "item_mapping": [
                        field(
                            item + ("timestamp" if dates else "time"),
                            "/timestamp",
                            transformers=dates,
                        ),
                        field(item + "status", "/raw_status"),
                    ],
                }
            )
        error = "/error/" if xml else "$.error."
        predicate: dict[str, Any] = {"source": error + "code", "operator": "not_exists"}
        if pseudo:
            predicate = (
                {"source": "$.data.label_url", "operator": "ne", "value": ""}
                if op == "get_label"
                else {"source": "$.success", "operator": "eq", "value": True}
            )
        operations[op] = {
            "method": method,
            "path_template": ("/drift/v1" if stale_path else PREFIX[code]) + path,
            "content_type": "application/xml" if xml else "application/json",
            "response_format": "xml" if xml else "json",
            "request_mapping": requests[op],
            "response_mapping": rules,
            "error_detection": {
                "success_expr": predicate,
                "error_code_path": error + "code",
                "error_message_path": error + "message",
            },
        }
    auth = {"type": "hmac_sha256" if xml else "bearer", "credential": "env:TEST_KEY"}
    if code == "RES":
        auth.update(type="custom_header", header_name="X-API-Key")
    return validate_config(
        load_config(
            json.dumps(
                {
                    "carrier_code": code,
                    "base_url": "http://test",
                    "auth": auth,
                    "operations": operations,
                }
            )
        )
    )
