"""Browser-to-Live-API WebSocket bridge."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable

from fastapi import WebSocket, WebSocketDisconnect

from voice2ticket.live import LiveBackend, LiveSession
from voice2ticket.action_log import ActionEvent
from voice2ticket.session import VisitState
from voice2ticket.voice_tools import VoiceToolExecutor
from voice2ticket.workflow import VisitWorkflow


async def bridge_live_websocket(
    websocket: WebSocket,
    backend: LiveBackend,
    workflow: VisitWorkflow,
    events: list[ActionEvent],
    *, allow_text: bool = False, checkpoint: Callable[[], None] | None = None,
) -> None:
    await websocket.accept()
    try:
        async with backend.open(workflow.language) as live_session:
            executor = VoiceToolExecutor(workflow, events, getattr(backend, "approves_readback", None))
            await websocket.send_json(
                {"type": "ready", "model": backend.model, "visit": executor.state_payload(),
                 "audio_protocol": "explicit-turns", "usage": workflow.usage.totals()}
            )
            incoming = asyncio.create_task(_browser_to_live(websocket, live_session, executor, allow_text))
            outgoing = asyncio.create_task(
                _live_to_browser(websocket, live_session, executor, getattr(backend, "standard_live_pricing", False),
                                 checkpoint)
            )
            try:
                done, _ = await asyncio.wait(
                    {incoming, outgoing}, return_when=asyncio.FIRST_COMPLETED
                )
                for task in done:
                    task.result()
            finally:
                incoming.cancel()
                outgoing.cancel()
                await asyncio.gather(incoming, outgoing, return_exceptions=True)
                if workflow.session.state == VisitState.READBACK and not executor.readback_delivered:
                    workflow.stage_update()
    except WebSocketDisconnect:
        return
    except Exception as error:
        logging.getLogger(__name__).warning("Live session ended with %s", type(error).__name__)
        try:
            await websocket.send_json({"type": "error", "message": "Live session unavailable."})
            await websocket.close(code=1011)
        except (RuntimeError, WebSocketDisconnect):
            pass


async def _browser_to_live(websocket: WebSocket, session: LiveSession, executor: VoiceToolExecutor, allow_text: bool) -> None:
    recording = False
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return
        if message.get("bytes") is not None:
            if recording:
                await session.send_audio(message["bytes"])
            continue
        raw_text = message.get("text")
        if raw_text is None:
            continue
        command = json.loads(raw_text)
        command_type = command.get("type")
        if command_type == "text" and allow_text:
            await session.send_text(command.get("text", ""))
        elif command_type == "activity_start":
            if not recording:
                executor.start_audio_turn()
                await session.start_audio()
                recording = True
        elif command_type == "activity_end":
            if recording:
                executor.audio_ended = True
                await session.end_audio()
                recording = False
        elif command_type == "close":
            return
        else:
            await websocket.send_json(
                {"type": "error", "message": f"Unknown command: {command_type}"}
            )


async def _live_to_browser(
    websocket: WebSocket,
    session: LiveSession,
    executor: VoiceToolExecutor,
    priced: bool,
    checkpoint: Callable[[], None] | None = None,
) -> None:
    async def run_tool(name, arguments):
        operation = asyncio.create_task(asyncio.to_thread(executor.execute, name, arguments))
        try:
            result = await asyncio.shield(operation)
        except asyncio.CancelledError:
            await operation
            raise
        if checkpoint:
            await asyncio.to_thread(checkpoint)
        await websocket.send_json({"type": "tool_result", "data": {"name": name, "response": result}})
        return result

    async for event in session.events():
        if event.type == "usage":
            usage = executor.workflow.usage
            usage.record(event.data, priced)
            await websocket.send_json({"type": "usage", "data": usage.totals()})
            continue
        observed_transcript = False
        if event.type == "input_transcript" and event.data.get("final"):
            executor.observe_final_transcript(event.data.get("text", ""))
            observed_transcript = True
        if event.type == "tool_call":
            responses = []
            for call in event.data:
                name = call.get("name", "")
                if name == "commit_update":
                    await executor.resolve_spoken_approval()
                arguments = call.get("args") or call.get("arguments") or {}
                result = await run_tool(name, arguments)
                responses.append(
                    {"id": call.get("id"), "name": name, "response": result}
                )
            await session.send_tool_response(responses)
            await websocket.send_json(
                {"type": "workflow_state", "data": executor.state_payload()}
            )
            continue
        if event.type == "turn_complete":
            previous_state = executor.workflow.session.state
            await executor.resolve_spoken_approval()
            # A confirmed voice command still saves if the model omits its tool call.
            if executor.should_finish_voice_save():
                await run_tool("commit_update", {})
            if executor.workflow.session.state != previous_state:
                await websocket.send_json({"type": "workflow_state", "data": executor.state_payload()})
            executor.finish_audio_turn()
            if checkpoint:
                await asyncio.to_thread(checkpoint)
        if event.binary:
            await websocket.send_bytes(event.data)
        else:
            message = {"type": event.type}
            if event.data is not None:
                message["data"] = event.data
            await websocket.send_json(message)
        if observed_transcript:
            await websocket.send_json(
                {"type": "workflow_state", "data": executor.state_payload()}
            )

