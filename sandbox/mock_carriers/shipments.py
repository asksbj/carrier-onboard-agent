from dataclasses import dataclass, replace
from enum import StrEnum
from threading import Lock

from sandbox.mock_carriers.schemas import ShipmentRequest


class Failure(StrEnum):
    SHIPMENT_NOT_FOUND = "SHIPMENT_NOT_FOUND"
    TRACKING_NOT_FOUND = "TRACKING_NOT_FOUND"
    IDENTIFIER_MISMATCH = "IDENTIFIER_MISMATCH"
    SHIPMENT_CANCELLED = "SHIPMENT_CANCELLED"


@dataclass(frozen=True)
class Shipment:
    id: str
    tracking: str
    sequence: int
    service_code: str
    cancelled: bool = False

    @property
    def history(self) -> list[dict[str, str]]:
        events = [{"time": "2026-01-01T00:00:00Z", "status": "CREATED"}]
        if self.cancelled:
            events.append({"time": "2026-01-01T00:01:00Z", "status": "CANCELLED"})
        return events


@dataclass
class _Record:
    snapshot: Shipment
    submission: ShipmentRequest


class ShipmentStore:
    def __init__(self, prefix: str) -> None:
        self._prefix = prefix
        self._by_id: dict[str, _Record] = {}
        self._by_tracking: dict[str, _Record] = {}
        self._lock = Lock()

    def create(self, body: ShipmentRequest) -> Shipment:
        submission = body.model_copy(deep=True)
        with self._lock:
            sequence = len(self._by_id) + 1
            snapshot = Shipment(
                f"{self._prefix}-{sequence:06d}",
                f"{self._prefix}TRK{sequence:06d}",
                sequence,
                submission.service_code,
            )
            record = _Record(snapshot, submission)
            self._by_id[snapshot.id] = self._by_tracking[snapshot.tracking] = record
            return snapshot

    def label(self, shipment_id: str) -> Shipment | Failure:
        with self._lock:
            record = self._by_id.get(shipment_id)
            if record is None:
                return Failure.SHIPMENT_NOT_FOUND
            if record.snapshot.cancelled:
                return Failure.SHIPMENT_CANCELLED
            return record.snapshot

    def track(self, tracking: str) -> Shipment | Failure:
        with self._lock:
            record = self._by_tracking.get(tracking)
            return record.snapshot if record else Failure.TRACKING_NOT_FOUND

    def cancel(self, shipment_id: str | None, tracking: str | None) -> Shipment | Failure:
        with self._lock:
            shipment = self._by_id.get(shipment_id) if shipment_id is not None else None
            tracked = self._by_tracking.get(tracking) if tracking is not None else None
            if shipment_id is not None and shipment is None:
                return Failure.SHIPMENT_NOT_FOUND
            if tracking is not None and tracked is None:
                return Failure.TRACKING_NOT_FOUND
            if shipment is not None and tracked is not None and shipment is not tracked:
                return Failure.IDENTIFIER_MISMATCH
            target = shipment or tracked
            if target is None:
                raise ValueError("Provide id or tracking.")
            # Both indexes retain the same record, while earlier reads keep their snapshot.
            if not target.snapshot.cancelled:
                target.snapshot = replace(target.snapshot, cancelled=True)
            return target.snapshot
