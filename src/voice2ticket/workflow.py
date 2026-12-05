"""Application workflow that keeps all connector writes behind approval."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from voice2ticket.connectors.base import WorkOrder, WorkOrderConnector, WorkOrderUpdate
from voice2ticket.session import InvalidTransitionError, VisitSession
from voice2ticket.usage import VisitUsage


@dataclass(slots=True)
class VisitWorkflow:
    connector: WorkOrderConnector
    session: VisitSession = field(default_factory=VisitSession)
    language: str = "en"
    candidates: set[str] = field(default_factory=set)
    selected_order: WorkOrder | None = None
    usage: VisitUsage = field(default_factory=VisitUsage)

    def search_work_orders(
        self,
        site: str | None = None,
        asset: str | None = None,
        symptom: str | None = None,
        work_order_number: str | None = None,
    ) -> list[WorkOrder]:
        clues = {"site": site, "asset": asset, "symptom": symptom}
        if work_order_number is not None:
            clues["work_order_number"] = work_order_number
        return self.connector.search(**clues)

    def select_work_order(self, key: str) -> WorkOrder:
        work_order = self.connector.get(key)
        self.session.match_ticket(work_order.key)
        self.selected_order = work_order
        return work_order

    def stage_update(self, **updates: Any) -> list[str]:
        return self.session.stage_update(**updates)

    def read_back(self) -> dict[str, Any]:
        return self.session.read_back()

    def commit_update(self, approval_quote: str) -> WorkOrder:
        """Validate spoken approval, perform the connector write, then commit state."""

        self.session.accept_approval_turn(approval_quote)
        return self.commit_approved_update()

    def commit_approved_update(self) -> WorkOrder:
        """Write an update after the transcript observer accepted spoken approval."""

        self.session.assert_commit_allowed()
        if self.session.ticket_key is None or self.session.draft is None:
            raise InvalidTransitionError("A ticket and staged update are required.")

        draft = self.session.draft
        update = WorkOrderUpdate(
            work_done=draft.work_done or "",
            parts_used=draft.parts_used or "",
            hours=draft.hours or 0,
            outcome=draft.outcome or "",
            followup=draft.followup,
            approval_quote=self.session.approval_quote,
            operation_id=self.session.operation_id,
        )
        work_order = self.connector.apply_update(self.session.ticket_key, update)
        self.session.mark_committed()
        self.selected_order = work_order
        return work_order

    def restart_visit(self) -> dict[str, Any]:
        self.candidates.clear()
        self.selected_order = None
        self.session.reset()
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        return {
            "language": self.language,
            "selected_order": asdict(self.selected_order) if self.selected_order else None,
            "state": self.session.state.value,
            "ticket_key": self.session.ticket_key,
            "draft": self.session.draft.to_dict() if self.session.draft else None,
            "approval_captured": self.session.approval_quote is not None,
        }

