"""Code-enforced visit collection and approval state machine."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any
from uuid import uuid4

from voice2ticket.approval import is_clear_approval


class VisitState(StrEnum):
    IDLE = "IDLE"
    MATCHED = "MATCHED"
    COLLECTING = "COLLECTING"
    READBACK = "READBACK"
    COMMITTED = "COMMITTED"


class InvalidTransitionError(RuntimeError):
    """Raised when an operation is not permitted in the current state."""


class IncompleteDraftError(RuntimeError):
    """Raised when a read-back is requested before required data is present."""


class ApprovalRequiredError(RuntimeError):
    """Raised when a write is attempted without fresh spoken approval."""


@dataclass(slots=True)
class VisitDraft:
    work_done: str | None = None
    parts_used: str | None = None
    hours: float | None = None
    outcome: str | None = None
    followup: str | None = None

    def missing_fields(self) -> list[str]:
        missing = [
            name
            for name in ("work_done", "parts_used", "hours", "outcome")
            if getattr(self, name) in (None, "")
        ]
        if self.outcome == "needs_followup" and not self.followup:
            missing.append("followup")
        return missing

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class NewOrderDraft:
    summary: str | None = None
    site: str | None = None
    description: str | None = None

    def missing_fields(self) -> list[str]:
        return [name for name in ("summary", "site") if not getattr(self, name)]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class VisitSession:
    state: VisitState = VisitState.IDLE
    ticket_key: str | None = None
    draft: VisitDraft | NewOrderDraft | None = None
    create_submitted: bool = False
    report_submitted: bool = False
    approval_quote: str | None = None
    _revision: int = 0
    _approved_revision: int | None = None
    operation_id: str = field(default_factory=lambda: uuid4().hex)

    def match_ticket(self, ticket_key: str) -> None:
        if self.state not in {VisitState.IDLE, VisitState.MATCHED}:
            raise InvalidTransitionError(f"Cannot match a ticket from {self.state}.")
        self.ticket_key = ticket_key
        self.draft = VisitDraft()
        self.state = VisitState.MATCHED

    def stage_update(self, **updates: Any) -> list[str]:
        if self.state not in {
            VisitState.MATCHED,
            VisitState.COLLECTING,
            VisitState.READBACK,
        }:
            raise InvalidTransitionError(f"Cannot stage an update from {self.state}.")
        if self.draft is None:
            raise InvalidTransitionError("A ticket must be matched first.")

        if updates and self.create_submitted:
            raise InvalidTransitionError("Check the pending creation before changing its details.")
        if updates and self.report_submitted:
            raise InvalidTransitionError("Check the pending visit report before changing its details.")
        allowed = set(self.draft.to_dict())
        unknown = set(updates) - allowed
        if unknown:
            raise ValueError(f"Unknown draft fields: {', '.join(sorted(unknown))}")

        for name, value in updates.items():
            if value is None:
                continue
            if name == "hours":
                if type(value) not in (int, float) or not 0 <= value <= 24:
                    raise ValueError("Hours must be a number from 0 to 24.")
            elif not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must contain text.")
            elif name == "summary" and len(value) > 255:
                raise ValueError("Keep the work order title within 255 characters.")
            elif name == "outcome" and value not in ("resolved", "needs_followup"):
                raise ValueError("Unknown visit outcome.")

        for name, value in updates.items():
            setattr(self.draft, name, value)

        self._revision += 1
        if updates:
            self.operation_id = uuid4().hex
        self._approved_revision = None
        self.approval_quote = None
        self.state = VisitState.COLLECTING
        return self.draft.missing_fields()

    def read_back(self) -> dict[str, Any]:
        if self.state not in {VisitState.MATCHED, VisitState.COLLECTING, VisitState.READBACK}:
            raise InvalidTransitionError(f"Cannot read back from {self.state}.")
        if self.draft is None:
            raise InvalidTransitionError("A ticket must be matched first.")

        missing = self.draft.missing_fields()
        if missing:
            raise IncompleteDraftError(f"Missing fields: {', '.join(missing)}")

        self.approval_quote = None
        self._approved_revision = None
        self.state = VisitState.READBACK
        return self.draft.to_dict()

    def accept_approval_turn(self, transcript: str) -> None:
        """Consume the first user turn after read-back and validate approval."""
        self.apply_approval_decision(transcript, is_clear_approval(transcript))

    def apply_approval_decision(self, transcript: str, approved: bool) -> None:
        if self.state is not VisitState.READBACK:
            raise ApprovalRequiredError("Approval is valid only immediately after read-back.")

        if not approved or not transcript.strip():
            # Requiring another read-back prevents a later utterance from being
            # mistaken for the approval that was required on the next turn.
            self.state = VisitState.COLLECTING
            self.approval_quote = None
            self._approved_revision = None
            raise ApprovalRequiredError("The next utterance was not a clear approval.")

        self.approval_quote = transcript
        self._approved_revision = self._revision

    def assert_commit_allowed(self) -> None:
        if (
            self.state is not VisitState.READBACK
            or self.approval_quote is None
            or self._approved_revision != self._revision
        ):
            raise ApprovalRequiredError("A fresh read-back and spoken approval are required.")

    def mark_committed(self) -> None:
        """Move to COMMITTED after the connector confirms a successful write."""

        self.assert_commit_allowed()
        self.state = VisitState.COMMITTED

    def reset(self) -> None:
        """Clear the visit so a technician can start again by voice."""

        self.state = VisitState.IDLE
        self.ticket_key = None
        self.draft = None
        self.create_submitted = False
        self.report_submitted = False
        self.operation_id = uuid4().hex
        self.approval_quote = None
        self._revision = 0
        self._approved_revision = None

