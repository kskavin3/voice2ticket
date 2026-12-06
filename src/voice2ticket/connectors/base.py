"""Ticket-system-neutral types used by the voice workflow."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol
from uuid import uuid4
import re


def numbered_title(number: str) -> re.Pattern[str]:
    if not isinstance(number, str) or not re.fullmatch(r"[0-9]{1,32}", number):
        raise ValueError("A work order number must contain only digits.")
    return re.compile(rf"\bwork[\s-]*order\s*[-–—:#]?\s*{number}\b", re.I)


@dataclass(frozen=True, slots=True)
class WorkOrder:
    key: str
    summary: str
    status: str
    site: str | None = None
    asset: str | None = None
    labels: tuple[str, ...] = field(default_factory=tuple)
    description: str = ""
    assignee: str | None = None
    priority: str | None = None
    activity: dict | None = None


@dataclass(frozen=True, slots=True)
class WorkOrderUpdate:
    work_done: str
    parts_used: str
    hours: float
    outcome: str
    followup: str | None = None
    approval_quote: str | None = None
    operation_id: str = field(default_factory=lambda: uuid4().hex)


class CreationRejected(RuntimeError):
    """The ticket system definitively rejected a create request."""


class WorkOrderConnector(Protocol):
    def create_visit_order(self, operation_id: str, summary: str, site: str, description: str | None) -> WorkOrder: ...

    def find_created_order(self, operation_id: str) -> WorkOrder | None: ...

    def search(
        self,
        site: str | None = None,
        asset: str | None = None,
        symptom: str | None = None,
        work_order_number: str | None = None,
    ) -> list[WorkOrder]: ...

    def get(self, key: str) -> WorkOrder: ...

    def recent_comments(self, key: str) -> dict: ...

    def apply_update(self, key: str, update: WorkOrderUpdate) -> WorkOrder: ...

    def available_transitions(self, key: str) -> list[str]: ...

