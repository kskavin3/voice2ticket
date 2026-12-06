"""Application workflow that keeps all connector writes behind approval."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any
from collections.abc import Callable

from voice2ticket.connectors.base import CreationRejected, WorkOrder, WorkOrderConnector, WorkOrderUpdate
from voice2ticket.connectors.fsm.common import WriteRejected
from voice2ticket.session import InvalidTransitionError, NewOrderDraft, VisitSession, VisitState
from voice2ticket.usage import VisitUsage


@dataclass(slots=True)
class VisitWorkflow:
    connector: WorkOrderConnector
    session: VisitSession = field(default_factory=VisitSession)
    language: str = "en"
    candidates: set[str] = field(default_factory=set)
    selected_order: WorkOrder | None = None
    usage: VisitUsage = field(default_factory=VisitUsage)
    checkpoint: Callable[[], None] | None = None

    def stage_new_order(self, **fields):
        if self.session.state is VisitState.IDLE:
            self.session.draft = NewOrderDraft()
            self.session.state = VisitState.COLLECTING
        if not isinstance(self.session.draft, NewOrderDraft):
            raise InvalidTransitionError("Finish or cancel the active visit before creating another order.")
        return self.session.stage_update(**fields)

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
        target = getattr(self.connector, "creation_target", None)
        destination = None
        if target and isinstance(self.session.draft, NewOrderDraft) and self.session.draft.site:
            destination = target(self.session.draft.site)
        result = self.session.read_back()
        if destination:
            result.update(provider=destination[0], site_defaults=destination[1])
        return result

    def commit_update(self, approval_quote: str) -> WorkOrder:
        """Validate spoken approval, perform the connector write, then commit state."""

        self.session.accept_approval_turn(approval_quote)
        return self.commit_approved_update()

    def commit_approved_update(self) -> WorkOrder:
        """Write an update after the transcript observer accepted spoken approval."""

        self.session.assert_commit_allowed()
        if isinstance(self.session.draft, NewOrderDraft):
            session = self.session
            if session.create_submitted:
                recover = getattr(self.connector, "recover_creation", None)
                order = (recover(session.operation_id, session.draft.site) if recover
                         else self.connector.find_created_order(session.operation_id))
                if order is None:
                    raise InvalidTransitionError("Creation could not be confirmed. Check the ticket system before trying another order.")
            else:
                session.create_submitted = True
                if self.checkpoint:
                    self.checkpoint()
                try:
                    order = self.connector.create_visit_order(session.operation_id, **session.draft.to_dict())
                except CreationRejected:
                    session.create_submitted = False
                    session.stage_update()
                    raise
            session.reset()
            session.match_ticket(order.key)
            self.selected_order = order
            return order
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
        key = self.session.ticket_key
        checkpoint_required = getattr(self.connector, "needs_report_checkpoint", None)
        if self.session.report_submitted:
            work_order = self.connector.find_report(key, update.operation_id)
            if work_order is None:
                raise InvalidTransitionError("The previous report submission could not be confirmed. Check the job history.")
        else:
            if checkpoint_required and checkpoint_required(key):
                self.session.report_submitted = True
                if self.checkpoint:
                    self.checkpoint()
            try:
                work_order = self.connector.apply_update(key, update)
            except WriteRejected:
                self.session.report_submitted = False
                self.session.stage_update()
                raise
        self.session.report_submitted = False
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
            "creating_order": isinstance(self.session.draft, NewOrderDraft),
            "selected_order": asdict(self.selected_order) if self.selected_order else None,
            "state": self.session.state.value,
            "ticket_key": self.session.ticket_key,
            "draft": self.session.draft.to_dict() if self.session.draft else None,
            "approval_captured": self.session.approval_quote is not None,
        }

