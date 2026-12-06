"""In-memory connector for local development without external credentials."""

from __future__ import annotations

from dataclasses import replace
from threading import Lock

from voice2ticket.connectors.base import WorkOrder, WorkOrderUpdate, numbered_title


_DEMO_ORDERS = (
    ("FIELD-1", "Mylapore", "AC compressor", "Compressor is not starting"),
    ("FIELD-2", "Indiranagar", "Water pump", "Pump trips after five minutes"),
    ("FIELD-3", "T Nagar", "Diesel generator", "Battery is not charging"),
    ("FIELD-4", "Whitefield", "Passenger lift", "Door closes slowly"),
    ("FIELD-5", "Adyar", "CCTV camera", "Feed flickers at night"),
    ("FIELD-6", "Koramangala", "Split AC", "Indoor unit is leaking"),
    ("FIELD-7", "Anna Nagar", "Sump pump", "Motor makes a grinding noise"),
    ("FIELD-8", "Jayanagar", "Backup generator", "Does not auto-start"),
    ("FIELD-9", "Velachery", "Freight lift", "Floor sensor is misaligned"),
    ("FIELD-10", "Hebbal", "CCTV recorder", "Two channels have no signal"),
    ("FIELD-11", "Guindy", "Chiller", "Outlet temperature is too high"),
    ("FIELD-12", "Electronic City", "Fire pump", "Pressure drops in testing"),
)


class MemoryConnector:
    def __init__(self) -> None:
        self._orders = {
            key: WorkOrder(
                key=key,
                summary=f"{site}: {asset} - {symptom}",
                status="To Do",
                site=site,
                asset=asset,
                labels=("voice2ticket_seed",),
            )
            for key, site, asset, symptom in _DEMO_ORDERS
        }
        self.updates: dict[str, WorkOrderUpdate] = {}
        self._created = {}
        self._create_lock = Lock()

    def find_created_order(self, operation_id):
        key = self._created.get(operation_id)
        return self.get(key) if key else None

    def create_visit_order(self, operation_id, summary, site, description):
        with self._create_lock:
            previous = self.find_created_order(operation_id)
            if previous:
                return previous
            key = f"FIELD-{len(self._orders) + 1}"
            order = WorkOrder(key, summary, "To Do", site=site, description=description or "")
            self._orders[key] = order
            self._created[operation_id] = key
            return order

    def search(self, site=None, asset=None, symptom=None, work_order_number=None) -> list[WorkOrder]:
        title_pattern = numbered_title(work_order_number) if work_order_number is not None else None
        terms = [value.casefold() for value in (site, asset, symptom) if value]
        matches = []
        for order in self._orders.values():
            if order.status == "Done":
                continue
            if title_pattern and not title_pattern.search(order.summary):
                continue
            searchable = " ".join(
                part for part in (order.summary, order.site or "", order.asset or "")
            ).casefold()
            if all(term in searchable for term in terms):
                matches.append(order)
        return matches[:3]

    def get(self, key: str) -> WorkOrder:
        try:
            return self._orders[key]
        except KeyError as error:
            raise KeyError(f"Unknown work order: {key}") from error

    def available_transitions(self, key: str) -> list[str]:
        self.get(key)
        return ["In Progress", "Done"]

    def recent_comments(self, key: str) -> dict:
        self.get(key)
        update = self.updates.get(key)
        comments = []
        if update:
            comments.append({"id": update.operation_id, "work_done": update.work_done,
                             "parts_used": update.parts_used, "hours": update.hours,
                             "outcome": update.outcome, "followup": update.followup})
        return {"comments": comments, "total": len(comments)}

    def apply_update(self, key: str, update: WorkOrderUpdate) -> WorkOrder:
        current = self.get(key)
        status = "Done" if update.outcome == "resolved" else "In Progress"
        updated = replace(
            current,
            status=status,
            labels=tuple(dict.fromkeys((*current.labels, "voice2ticket"))),
        )
        self._orders[key] = updated
        self.updates[key] = update
        return updated

