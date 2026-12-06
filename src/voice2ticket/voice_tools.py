"""Gemini function calls bound to a single guarded visit workflow."""

from __future__ import annotations

from dataclasses import asdict, replace
import asyncio
import logging
from collections.abc import Awaitable, Callable
import json
from time import perf_counter
from typing import Any

from voice2ticket.action_log import ActionEvent
from voice2ticket.approval import is_clear_approval
from voice2ticket.connectors.base import WorkOrder
from voice2ticket.languages import LANGUAGES
from voice2ticket.connectors.jira import JiraError, ProjectNotVisible
from voice2ticket.connectors.fsm.common import ProviderError
from voice2ticket.session import ApprovalRequiredError, NewOrderDraft, VisitState
from voice2ticket.workflow import VisitWorkflow


TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "set_language",
        "description": "Switch the spoken conversation and screen to the technician's language. Keep the selected work order and draft.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {"language": {"type": "string", "enum": list(LANGUAGES)}},
            "required": ["language"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_work_orders",
        "description": (
            "Find up to three open work orders per connected system using any site, asset, or symptom "
            "heard from the technician. A single match opens immediately with ticket fields and recent activity in visit.selected_order. Multiple matches need a spoken choice. This is read-only."
        ),
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "site": {"type": "string"},
                "asset": {"type": "string"},
                "symptom": {"type": "string"},
                "work_order_number": {"type": "string", "description": "Digits from a work order number in the title, for example 123. Preserve leading zeros."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "select_work_order",
        "description": (
            "Select exactly one work order after the technician identifies it. "
            "Use the key returned by search_work_orders."
        ),
        "parameters_json_schema": {
            "type": "object",
            "properties": {"key": {"type": "string"}},
            "required": ["key"],
            "additionalProperties": False,
        },
    },
    {
        "name": "draft_work_order",
        "description": "Start or correct a new work order when the technician asks to create one. Stage only details they gave; ask for missing title or site. Writes only after read_back and a separate spoken approval via commit_update.",
        "parameters_json_schema": {"type": "object", "properties": {
            "summary": {"type": "string", "maxLength": 255},
            "site": {"type": "string"},
            "description": {"type": "string"},
        }, "additionalProperties": False},
    },
    {
        "name": "read_ticket_comments",
        "description": "Read recent visible activity comments on the currently selected work order. Use to fetch visit details or fill the report from ticket history.",
        "parameters_json_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "stage_update",
        "description": (
            "Save facts from the spoken visit report in server memory. Send only "
            "fields stated by the technician or explicitly documented for this visit in the selected ticket or its activity. Call again for corrections."
        ),
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "work_done": {"type": "string"},
                "parts_used": {"type": "string"},
                "hours": {"type": "number", "minimum": 0, "maximum": 24},
                "outcome": {
                    "type": "string",
                    "enum": ["resolved", "needs_followup"],
                },
                "followup": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_visit_state",
        "description": "Read the current selected ticket, staged draft, and missing fields.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "read_back",
        "description": (
            "Lock the complete draft for spoken read-back. Call only when no fields "
            "are missing, then speak every value and ask for explicit approval."
        ),
        "parameters_json_schema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "commit_update",
        "description": (
            "Save the staged visit report or create the staged new work order in the selected system. Call only after read_back and after the "
            "technician's very next spoken turn is a clear approval. The server uses "
            "the real transcript and rejects unsafe calls."
        ),
        "parameters_json_schema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "restart_visit",
        "description": (
            "Discard the current in-memory draft and return to the start after the "
            "technician clearly asks to cancel or start over. Does not delete ticket data."
        ),
        "parameters_json_schema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
]


class VoiceToolExecutor:
    def __init__(self, workflow: VisitWorkflow, events: list[ActionEvent],
                 classifier: Callable[[str, str], Awaitable[bool]] | None = None) -> None:
        self.workflow = workflow
        self.events = events
        self.latest_user_transcript: str | None = None
        self._approval_turn: bool | None = None
        self._commit_attempted = False
        self.classifier = classifier
        self.audio_ended = False
        self._turn_number = 0
        self.readback_delivered = workflow.session.state is VisitState.READBACK

    def start_audio_turn(self) -> None:
        session = self.workflow.session
        self._turn_number += 1
        self.audio_ended = False
        self.latest_user_transcript = None
        self._commit_attempted = False
        self.readback_delivered = False
        if session.state is VisitState.READBACK and (
            self._approval_turn or session.approval_quote is not None
        ):
            self.workflow.stage_update()
        self._approval_turn = session.state is VisitState.READBACK

    def observe_final_transcript(self, transcript: str) -> None:
        """Consume the actual first technician utterance after a read-back."""

        self.latest_user_transcript = " ".join(filter(None, (self.latest_user_transcript, transcript)))
        if self.classifier:
            return  # Evaluate the full reply at the save decision or turn boundary.
        if self.workflow.session.state is VisitState.READBACK and self._approval_turn is not False:
            try:
                self.workflow.session.accept_approval_turn(self.latest_user_transcript)
            except ApprovalRequiredError:
                # A refusal, correction, or ambiguity safely returns to collection.
                pass

    async def resolve_spoken_approval(self) -> None:
        session = self.workflow.session
        text = self.latest_user_transcript
        if (not self.classifier or not self.audio_ended or self._approval_turn is not True
                or session.state is not VisitState.READBACK or not text or session.approval_quote):
            return
        turn_number = self._turn_number
        approved = is_clear_approval(text)
        if not approved:
            action = "create the work order" if isinstance(session.draft, NewOrderDraft) else "save the visit report"
            try:
                approved = await asyncio.wait_for(self.classifier(text, action), timeout=10)
            except Exception as error:
                logging.getLogger(__name__).warning("Approval interpretation unavailable: %s", type(error).__name__)
        if session.state is VisitState.READBACK and self._turn_number == turn_number:
            try:
                session.apply_approval_decision(text, approved)
            except ApprovalRequiredError:
                pass  # Keep the draft open for clarification or corrections.

    def should_finish_voice_save(self) -> bool:
        session = self.workflow.session
        return (self._approval_turn is True and not self._commit_attempted
                and session.state is VisitState.READBACK and session.approval_quote is not None)

    def finish_audio_turn(self) -> None:
        session = self.workflow.session
        self.readback_delivered = (
            session.state is VisitState.READBACK and session.approval_quote is None
            and self._approval_turn is not True
        )

    def execute(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        started = perf_counter()
        error: str | None = None
        try:
            if isinstance(arguments, str):
                arguments = json.loads(arguments)
            if arguments is not None and not isinstance(arguments, dict):
                raise ValueError("Tool arguments must be an object.")
            arguments = {key: value for key, value in (arguments or {}).items() if value is not None}
            result = self._dispatch(name, arguments)
            response = {"ok": True, "result": result, "visit": self.state_payload()}
        except Exception as caught:
            error = str(caught)
            response = {"ok": False, "error": error, "visit": self.state_payload()}
            if isinstance(caught, ProjectNotVisible):
                response["code"] = "jiraProjectAccess"
            elif isinstance(caught, ApprovalRequiredError) and name == "commit_update":
                response["code"] = "approvalRequired"
                response["error"] = (
                    "No ticket write was attempted. Check the returned visit. Apply any spoken "
                    "correction or respect a refusal. For a save request, collect any missing "
                    "fields, then call read_back, speak its full result, and ask for approval "
                    "on the next Talk press."
                )
                session = self.workflow.session
                if (self._approval_turn is False and session.state is VisitState.COLLECTING and session.draft
                        and not session.draft.missing_fields()
                        and is_clear_approval(self.latest_user_transcript or "")):
                    response["read_back"] = self._dispatch("read_back", {})
                    response["visit"] = self.state_payload()
                    response["error"] = (
                        "No ticket write was attempted. A fresh read-back is ready. "
                        "Speak every field in read_back now, then ask for approval on the next Talk press."
                    )
        self.events.append(
            ActionEvent(
                name=f"tool.{name}",
                args=arguments,
                result=response,
                elapsed_ms=round((perf_counter() - started) * 1000, 2),
                timestamp=ActionEvent.now_timestamp(),
                error=error,
            )
        )
        return response

    def state_payload(self) -> dict[str, Any]:
        payload = self.workflow.snapshot()
        draft = self.workflow.session.draft
        payload["missing_fields"] = draft.missing_fields() if draft else []
        return payload

    def _dispatch(self, name: str, arguments: dict[str, Any]) -> Any:
        if name == "set_language":
            language = arguments.get("language")
            if language not in LANGUAGES:
                raise ValueError("Unsupported visit language")
            if language != self.workflow.language:
                self.workflow.language = language
                if self.workflow.session.state is VisitState.READBACK:
                    # The revised language requires its own read-back and approval.
                    self.workflow.stage_update()
            return {"language": language}
        if name == "search_work_orders":
            self.workflow.candidates.clear()
            orders = self.workflow.search_work_orders(**arguments)
            self.workflow.candidates.update(order.key for order in orders)
            if len(orders) == 1:
                order = orders[0]
                if (self.workflow.session.state in {VisitState.IDLE, VisitState.MATCHED}
                        or order.key == self.workflow.session.ticket_key):
                    self._load_order(order)
            return [asdict(order) for order in orders]
        if name == "select_work_order":
            if self.workflow.selected_order and arguments.get("key") == self.workflow.session.ticket_key:
                if self.workflow.selected_order.activity is None:
                    self._load_order(self.workflow.selected_order)
                return asdict(self.workflow.selected_order)
            if arguments.get("key") not in self.workflow.candidates:
                raise ValueError("Select a work order returned by the latest search.")
            return asdict(self._load_order(self.workflow.connector.get(arguments["key"])))
        if name == "read_ticket_comments":
            key = self.workflow.session.ticket_key
            if not key:
                raise ValueError("Select the work order before reading its comments.")
            activity = self.workflow.connector.recent_comments(key)
            if self.workflow.selected_order:
                self.workflow.selected_order = replace(self.workflow.selected_order, activity=activity)
            return activity
        if name == "draft_work_order":
            missing = self.workflow.stage_new_order(**arguments)
            return {"missing_fields": missing, "draft": self.workflow.session.draft.to_dict()}
        if name == "stage_update":
            missing = self.workflow.stage_update(**arguments)
            return {"missing_fields": missing, "draft": self.workflow.session.draft.to_dict()}
        if name == "get_visit_state":
            return self.state_payload()
        if name == "read_back":
            report = self.workflow.read_back()
            self.readback_delivered = False
            if self._approval_turn is not None:
                # The new read-back can only be approved on the next microphone turn.
                self._approval_turn = False
            return report
        if name == "commit_update":
            self._commit_attempted = self.workflow.session.approval_quote is not None
            return asdict(self.workflow.commit_approved_update())
        if name == "restart_visit":
            return self.workflow.restart_visit()
        raise ValueError(f"Unknown voice tool: {name}")

    def _load_order(self, order: WorkOrder) -> WorkOrder:
        if order.key != self.workflow.session.ticket_key:
            self.workflow.session.match_ticket(order.key)
        try:
            activity = self.workflow.connector.recent_comments(order.key)
        except (JiraError, ProviderError) as error:
            activity = {"comments": [], "error": str(error)}
        self.workflow.selected_order = replace(order, activity=activity)
        return self.workflow.selected_order
