"""Per-session action and latency logging."""

from __future__ import annotations

from dataclasses import asdict, dataclass, is_dataclass
from datetime import UTC, datetime
from time import perf_counter
from typing import Any, Callable

from voice2ticket.connectors.base import WorkOrderConnector


@dataclass(frozen=True, slots=True)
class ActionEvent:
    name: str
    args: dict[str, Any]
    result: Any
    elapsed_ms: float
    timestamp: str
    error: str | None = None

    @staticmethod
    def now_timestamp() -> str:
        return datetime.now(UTC).isoformat()


def _serializable(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, list):
        return [_serializable(item) for item in value]
    return value


class InstrumentedConnector:
    def __init__(self, connector: WorkOrderConnector, events: list[ActionEvent]) -> None:
        self._connector = connector
        self._events = events

    def _call(self, name: str, args: dict[str, Any], operation: Callable[[], Any]) -> Any:
        started = perf_counter()
        try:
            result = operation()
        except Exception as error:
            self._record(name, args, None, started, str(error))
            raise
        self._record(name, args, result, started)
        return result

    @property
    def identity(self):
        return getattr(self._connector, "identity", None)

    def needs_report_checkpoint(self, key):
        check = getattr(self._connector, "needs_report_checkpoint", None)
        return bool(check and check(key))

    def find_report(self, key, operation_id):
        return self._call("find_report", {"key": key, "operation_id": operation_id},
                          lambda: self._connector.find_report(key, operation_id))

    def _record(
        self,
        name: str,
        args: dict[str, Any],
        result: Any,
        started: float,
        error: str | None = None,
    ) -> None:
        self._events.append(
            ActionEvent(
                name=name,
                args=_serializable(args),
                result=_serializable(result),
                elapsed_ms=round((perf_counter() - started) * 1000, 2),
                timestamp=ActionEvent.now_timestamp(),
                error=error,
            )
        )

    def search(self, site=None, asset=None, symptom=None, work_order_number=None):
        args = {"site": site, "asset": asset, "symptom": symptom}
        if work_order_number is not None:
            args["work_order_number"] = work_order_number
        return self._call("search_work_orders", args, lambda: self._connector.search(**args))

    def get(self, key):
        return self._call("get_work_order", {"key": key}, lambda: self._connector.get(key))

    def recent_comments(self, key):
        return self._connector.recent_comments(key)

    def create_visit_order(self, operation_id, **fields):
        return self._call("create_visit_order", {"operation_id": operation_id, **fields},
                          lambda: self._connector.create_visit_order(operation_id, **fields))

    def find_created_order(self, operation_id):
        return self._connector.find_created_order(operation_id)

    def recover_creation(self, operation_id, site):
        recover = getattr(self._connector, "recover_creation", None)
        return recover(operation_id, site) if recover else self.find_created_order(operation_id)

    def creation_target(self, site):
        target = getattr(self._connector, "creation_target", None)
        return target(site) if target else None

    def available_transitions(self, key):
        return self._call(
            "available_transitions",
            {"key": key},
            lambda: self._connector.available_transitions(key),
        )

    def apply_update(self, key, update):
        return self._call(
            "commit_update",
            {"key": key, "update": update},
            lambda: self._connector.apply_update(key, update),
        )

