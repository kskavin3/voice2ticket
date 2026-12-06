"""Local visits and shared PostgreSQL visits for multi-instance deployments."""

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import Lock
from uuid import uuid4

from fastapi import HTTPException
import psycopg
from psycopg.errors import UndefinedTable
from psycopg.types.json import Jsonb

from voice2ticket.action_log import ActionEvent, InstrumentedConnector
from voice2ticket.connectors.base import WorkOrder, WorkOrderConnector, WorkOrderUpdate
from voice2ticket.connectors.memory import MemoryConnector
from voice2ticket.session import NewOrderDraft, VisitDraft, VisitSession, VisitState
from voice2ticket.usage import VisitUsage
from voice2ticket.workflow import VisitWorkflow


@dataclass(slots=True)
class SessionRecord:
    workflow: VisitWorkflow
    events: list[ActionEvent] = field(default_factory=list)
    checkpoint: Callable[[], None] | None = None
    writer: Lock = field(default_factory=Lock)


class SessionStore:
    def __init__(self, connector: WorkOrderConnector) -> None:
        self._connector = connector
        self._sessions: dict[str, SessionRecord] = {}
        self._lock = Lock()

    def create(self, language: str = 'en') -> tuple[str, SessionRecord]:
        session_id = uuid4().hex
        events: list[ActionEvent] = []
        record = SessionRecord(
            workflow=VisitWorkflow(InstrumentedConnector(self._connector, events), language=language),
            events=events,
        )
        with self._lock:
            self._sessions[session_id] = record
        return session_id, record

    def get(self, session_id: str) -> SessionRecord:
        with self._lock:
            try:
                return self._sessions[session_id]
            except KeyError as error:
                raise HTTPException(status_code=404, detail="Unknown session") from error

    @contextmanager
    def write(self, session_id):
        record = self.get(session_id)
        if not record.writer.acquire(blocking=False):
            raise HTTPException(409, "Visit in use")
        try:
            yield record
        finally:
            record.writer.release()


def _snapshot(record):
    workflow = record.workflow
    return {
        "connector_identity": getattr(workflow.connector, "identity", None),
        "session": asdict(workflow.session),
        "language": workflow.language,
        "candidates": sorted(workflow.candidates),
        "selected_order": asdict(workflow.selected_order) if workflow.selected_order else None,
        "usage": asdict(workflow.usage),
        "events": [asdict(event) for event in record.events],
    }


def _restore(data, connector):
    if data.get("connector_identity") != getattr(connector, "identity", None):
        raise HTTPException(409, "This visit belongs to another ticket system. Start a new visit.")
    events = [ActionEvent(**event) for event in data["events"]]
    if isinstance(connector, MemoryConnector):
        # Demo tickets belong to the hosted visit, including on another worker.
        connector = MemoryConnector()
        for event in events:
            if event.name == "create_visit_order" and not event.error:
                connector.create_visit_order(**event.args)
            if event.name == "commit_update" and not event.error:
                connector.apply_update(event.args["key"], WorkOrderUpdate(**event.args["update"]))
    session = dict(data["session"])
    session["state"] = VisitState(session["state"])
    if session["draft"] is not None:
        draft_type = NewOrderDraft if "summary" in session["draft"] else VisitDraft
        session["draft"] = draft_type(**session["draft"])
    workflow = VisitWorkflow(
        InstrumentedConnector(connector, events), session=VisitSession(**session),
        language=data["language"], candidates=set(data["candidates"]),
        selected_order=WorkOrder(**data["selected_order"]) if data["selected_order"] else None,
        usage=VisitUsage(**data["usage"]),
    )
    return SessionRecord(workflow, events)


class PostgresSessionStore:
    """Hold a session-level advisory lock on one direct connection per writer."""

    def __init__(self, connector, url):
        self.connector = connector
        self.url = url

    def _connect(self):
        return psycopg.connect(self.url, autocommit=True, connect_timeout=8)

    def create(self, language="en"):
        events = []
        record = SessionRecord(VisitWorkflow(InstrumentedConnector(self.connector, events),
                                             language=language), events)
        session_id = uuid4().hex
        with self._connect() as db:
            insert = "INSERT INTO voice2ticket_visits (id, data) VALUES (%s, %s)"
            values = (session_id, Jsonb(_snapshot(record)))
            try:
                db.execute(insert, values)
            except UndefinedTable:
                with db.transaction():
                    # Serialize first visits from separate function instances on a new database.
                    db.execute("SELECT pg_advisory_xact_lock(26853, 1)")
                    schema = Path(__file__).with_name("vercel-schema.sql")
                    if not schema.is_file():
                        schema = Path(__file__).resolve().parents[2] / "scripts" / "vercel-schema.sql"
                    db.execute(schema.read_text(encoding="utf-8"))
                    db.execute(insert, values)
        return session_id, record

    def _read(self, db, session_id):
        row = db.execute("SELECT data FROM voice2ticket_visits WHERE id = %s", (session_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Unknown session")
        return _restore(row[0], self.connector)

    def get(self, session_id):
        with self._connect() as db:
            return self._read(db, session_id)

    @contextmanager
    def write(self, session_id):
        with self._connect() as db:
            acquired, = db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))",
                                   (session_id,)).fetchone()
            if not acquired:
                raise HTTPException(409, "Visit in use")
            record = self._read(db, session_id)

            def checkpoint():
                db.execute("UPDATE voice2ticket_visits SET data = %s, updated_at = now() WHERE id = %s",
                           (Jsonb(_snapshot(record)), session_id))

            record.checkpoint = checkpoint
            record.workflow.checkpoint = checkpoint
            try:
                yield record
            finally:
                checkpoint()
