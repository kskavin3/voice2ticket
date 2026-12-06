"""FastAPI service for the Voice2Ticket workflow."""

import asyncio
from contextlib import ExitStack
from dataclasses import asdict
import os
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, WebSocket
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from voice2ticket.store import PostgresSessionStore, SessionRecord, SessionStore
from voice2ticket.connectors.base import WorkOrderConnector
from voice2ticket.connectors.fsm.common import ProviderError
from voice2ticket.connectors.jira import JiraConnector, JiraError, ProjectNotVisible
from voice2ticket.connectors.memory import MemoryConnector
from voice2ticket.live import LiveBackend, MockLiveBackend, build_live_backend
from voice2ticket.languages import LANGUAGES
from voice2ticket.live_websocket import bridge_live_websocket
from voice2ticket.session import (
    ApprovalRequiredError,
    IncompleteDraftError,
    InvalidTransitionError,
    VisitState,
)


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


def create_app(
    connector: WorkOrderConnector | None = None,
    live_backend: LiveBackend | None = None,
    *, database_url: str | None = None,
) -> FastAPI:
    app = FastAPI(title="Voice2Ticket", version="0.1.0")
    tickets = connector or MemoryConnector()
    store = PostgresSessionStore(tickets, database_url) if database_url else SessionStore(tickets)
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

    def demo_writer(session_id: str):
        if not demo_controls:
            raise HTTPException(403, "Visit actions require a live voice session.")
        with store.write(session_id) as record:
            yield record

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
        session_id, record = store.create(language)
        return {"session_id": session_id, "state": record.workflow.session.state,
                "model": selected_live_backend.model,
                "sample_tickets": connector is None or isinstance(connector, MemoryConnector),
                "ticket_system": getattr(connector, "name", "Jira")}

    @app.websocket("/ws/live/{session_id}")
    async def live_socket(websocket: WebSocket, session_id: str) -> None:
        stack = ExitStack()
        try:
            record = await asyncio.to_thread(stack.enter_context, store.write(session_id))
        except HTTPException as error:
            await websocket.accept()
            await websocket.close(code=4404 if error.status_code == 404 else 1013, reason=error.detail)
            return
        try:
            if record.checkpoint and record.workflow.session.state is VisitState.READBACK:
                # A previous function may have stopped midway through spoken playback.
                record.workflow.stage_update()
                await asyncio.to_thread(record.checkpoint)
            await bridge_live_websocket(
                websocket, selected_live_backend, record.workflow, record.events,
                allow_text=demo_controls, checkpoint=record.checkpoint,
            )
        finally:
            await asyncio.to_thread(stack.close)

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

    @app.exception_handler(ProviderError)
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
    if fsm_config := os.getenv("VOICE2TICKET_FSM_CONFIG"):
        from voice2ticket.connectors.fsm.router import load_router
        connector = load_router(fsm_config)
    elif all(jira_values):
        connector = JiraConnector(
            base_url=jira_values[0] or "",
            email=jira_values[1] or "",
            api_token=jira_values[2] or "",
            project_key=os.getenv("JIRA_PROJECT_KEY", "FIELD"),
        )
    else:
        connector = MemoryConnector()
    database_url = os.getenv('VOICE2TICKET_DATABASE_URL') or os.getenv('DATABASE_URL_UNPOOLED')
    if os.getenv('VERCEL') == '1' and not database_url:
        raise RuntimeError('Set VOICE2TICKET_DATABASE_URL to a direct Postgres URL on Vercel.')
    return create_app(connector=connector, live_backend=configured_live_backend, database_url=database_url)


app = create_configured_app()


def create_sample_ticket_app() -> FastAPI:
    """Use the configured voice service with isolated, in-memory work orders."""
    return create_app(connector=MemoryConnector(), live_backend=build_live_backend())


def run() -> None:
    import uvicorn

    uvicorn.run("voice2ticket.api:app", host="127.0.0.1", port=8000, reload=True)

