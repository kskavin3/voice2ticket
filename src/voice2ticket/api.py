"""FastAPI service for the Voice2Ticket workflow."""

from dataclasses import asdict, dataclass, field
import os
from pathlib import Path
from threading import Lock
from typing import Annotated, Any
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, WebSocket
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from voice2ticket.action_log import ActionEvent, InstrumentedConnector
from voice2ticket.connectors.base import WorkOrderConnector
from voice2ticket.connectors.jira import JiraConnector, JiraError, ProjectNotVisible
from voice2ticket.connectors.memory import MemoryConnector
from voice2ticket.live import LiveBackend, MockLiveBackend, build_live_backend
from voice2ticket.languages import LANGUAGES
from voice2ticket.live_websocket import bridge_live_websocket
from voice2ticket.session import (
    ApprovalRequiredError,
    IncompleteDraftError,
    InvalidTransitionError,
)
from voice2ticket.workflow import VisitWorkflow


class SearchRequest(BaseModel):
    work_order_number: str | None = Field(default=None, pattern=r"^[0-9]{1,32}$")
    site: str | None = None
    asset: str | None = None
    symptom: str | None = None


class SelectRequest(BaseModel):
    key: str = Field(min_length=1, max_length=64)


class StageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    work_done: str | None = None
    parts_used: str | None = None
    hours: float | None = Field(default=None, ge=0, le=24)
    outcome: str | None = Field(default=None, pattern="^(resolved|needs_followup)$")
    followup: str | None = None


class CommitRequest(BaseModel):
    approval_quote: str = Field(min_length=1, max_length=200)


@dataclass(slots=True)
class SessionRecord:
    workflow: VisitWorkflow
    events: list[ActionEvent] = field(default_factory=list)
    writer: Lock = field(default_factory=Lock)


class SessionStore:
    def __init__(self, connector: WorkOrderConnector) -> None:
        self._connector = connector
        self._sessions: dict[str, SessionRecord] = {}
        self._lock = Lock()

    def create(self) -> tuple[str, SessionRecord]:
        session_id = uuid4().hex
        events: list[ActionEvent] = []
        record = SessionRecord(
            workflow=VisitWorkflow(InstrumentedConnector(self._connector, events)),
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


def create_app(
    connector: WorkOrderConnector | None = None,
    live_backend: LiveBackend | None = None,
) -> FastAPI:
    app = FastAPI(title="Voice2Ticket", version="0.1.0")
    store = SessionStore(connector or MemoryConnector())
    app.state.session_store = store
    selected_live_backend = live_backend or MockLiveBackend()
    web_root = Path(__file__).resolve().parent / "web"
    if not web_root.is_dir():
        web_root = Path(__file__).resolve().parents[2] / "web"
    app.mount("/static", StaticFiles(directory=web_root), name="static")

    def session_record(session_id: str) -> SessionRecord:
        return store.get(session_id)

    SessionDependency = Annotated[SessionRecord, Depends(session_record)]
    demo_controls = isinstance(selected_live_backend, MockLiveBackend) and (
        connector is None or isinstance(connector, MemoryConnector)
    )

    def demo_writer(record: SessionDependency):
        if not demo_controls:
            raise HTTPException(403, "Visit actions require a live voice session.")
        if not record.writer.acquire(blocking=False):
            raise HTTPException(409, "Another visit action is in progress.")
        try:
            yield record
        finally:
            record.writer.release()

    DemoWriter = Annotated[SessionRecord, Depends(demo_writer)]

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(web_root / "index.html")

    @app.post("/api/sessions", status_code=201)
    def create_session(language: str = "en") -> dict[str, Any]:
        if language not in LANGUAGES:
            raise HTTPException(status_code=422, detail="Unsupported language")
        session_id, record = store.create()
        record.workflow.language = language
        return {"session_id": session_id, "state": record.workflow.session.state,
                "model": selected_live_backend.model,
                "sample_tickets": connector is None or isinstance(connector, MemoryConnector)}

    @app.websocket("/ws/live/{session_id}")
    async def live_socket(websocket: WebSocket, session_id: str) -> None:
        try:
            record = store.get(session_id)
        except HTTPException:
            # Accept first so browsers receive the close code instead of a generic handshake failure.
            await websocket.accept()
            await websocket.close(code=4404, reason="Unknown session")
            return
        if not record.writer.acquire(blocking=False):
            await websocket.accept()
            await websocket.close(code=1013, reason="Visit in use")
            return
        try:
            await bridge_live_websocket(
                websocket, selected_live_backend, record.workflow, record.events,
                allow_text=demo_controls,
            )
        finally:
            record.writer.release()

    @app.get("/api/sessions/{session_id}")
    def get_session(record: SessionDependency) -> dict[str, Any]:
        session = record.workflow.session
        return {
            "selected_order": asdict(record.workflow.selected_order) if record.workflow.selected_order else None,
            "language": record.workflow.language,
            "state": session.state,
            "ticket_key": session.ticket_key,
            "draft": asdict(session.draft) if session.draft else None,
        }

    @app.post("/api/sessions/{session_id}/search")
    def search(request: SearchRequest, record: SessionDependency) -> list[dict[str, Any]]:
        return [
            asdict(order)
            for order in record.workflow.search_work_orders(**request.model_dump())
        ]

    @app.post("/api/sessions/{session_id}/select")
    def select(request: SelectRequest, record: DemoWriter) -> dict[str, Any]:
        return asdict(record.workflow.select_work_order(request.key))

    @app.post("/api/sessions/{session_id}/stage")
    def stage(request: StageRequest, record: DemoWriter) -> dict[str, Any]:
        updates = request.model_dump(exclude_none=True)
        missing = record.workflow.stage_update(**updates)
        return {"state": record.workflow.session.state, "missing_fields": missing}

    @app.post("/api/sessions/{session_id}/read-back")
    def read_back(record: DemoWriter) -> dict[str, Any]:
        return {
            "state": "READBACK",
            "draft": record.workflow.read_back(),
        }

    @app.post("/api/sessions/{session_id}/commit")
    def commit(request: CommitRequest, record: DemoWriter) -> dict[str, Any]:
        order = record.workflow.commit_update(request.approval_quote)
        return {"state": record.workflow.session.state, "work_order": asdict(order)}

    @app.get("/api/sessions/{session_id}/logs")
    def logs(record: SessionDependency) -> list[dict[str, Any]]:
        return [asdict(event) for event in record.events]

    @app.get("/api/sessions/{session_id}/usage")
    def usage(record: SessionDependency) -> dict:
        return {**record.workflow.usage.totals(), "responses": list(record.workflow.usage.responses)}

    @app.exception_handler(KeyError)
    async def key_error_handler(_request, error: KeyError):
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=404, content={"detail": str(error)})

    @app.exception_handler(JiraError)
    async def jira_error(_request, error):
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=403 if isinstance(error, ProjectNotVisible) else 502,
                            content={"detail": str(error)})

    @app.exception_handler(ValueError)
    async def invalid_value(_request, error):
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=422, content={"detail": str(error)})

    async def domain_error_handler(_request, error):
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=409, content={"detail": str(error)})

    for error_type in (
        ApprovalRequiredError,
        IncompleteDraftError,
        InvalidTransitionError,
    ):
        app.add_exception_handler(error_type, domain_error_handler)

    return app


def create_configured_app() -> FastAPI:
    live_backend_name = os.getenv("LIVE_BACKEND", "mock")
    configured_live_backend = (
        MockLiveBackend() if live_backend_name == "mock" else build_live_backend()
    )
    jira_values = (
        os.getenv("JIRA_BASE_URL"),
        os.getenv("JIRA_EMAIL"),
        os.getenv("JIRA_API_TOKEN"),
    )
    connector: WorkOrderConnector
    if all(jira_values):
        connector = JiraConnector(
            base_url=jira_values[0] or "",
            email=jira_values[1] or "",
            api_token=jira_values[2] or "",
            project_key=os.getenv("JIRA_PROJECT_KEY", "FIELD"),
        )
    else:
        connector = MemoryConnector()
    return create_app(connector=connector, live_backend=configured_live_backend)


app = create_configured_app()


def create_sample_ticket_app() -> FastAPI:
    """Use the configured voice service with isolated, in-memory work orders."""
    return create_app(connector=MemoryConnector(), live_backend=build_live_backend())


def run() -> None:
    import uvicorn

    uvicorn.run("voice2ticket.api:app", host="127.0.0.1", port=8000, reload=True)

