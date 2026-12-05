import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from voice2ticket.api import create_app
from voice2ticket.connectors.memory import MemoryConnector
from voice2ticket.live import GeminiLiveSession, LiveEvent, MockLiveBackend, MockLiveSession, events_from_sdk_message
from voice2ticket.languages import LANGUAGES
from voice2ticket.approval import is_clear_approval


class LiveBridgeTests(unittest.TestCase):
    def test_reconnected_approval_saves_even_when_model_omits_commit(self):
        class ApprovalSession(MockLiveSession):
            async def end_audio(self):
                await self._events.put(LiveEvent("input_transcript", {"text": "Let's save it.", "final": True}))
                await self._events.put(LiveEvent("turn_complete"))

        class Backend:
            model = "scripted"

            @asynccontextmanager
            async def open(self, language):
                yield ApprovalSession()

        connector = MemoryConnector()
        app = create_app(connector, Backend())
        client = TestClient(app)
        sid = client.post("/api/sessions").json()["session_id"]
        record = app.state.session_store.get(sid)
        workflow = record.workflow
        workflow.select_work_order("FIELD-1")
        workflow.stage_update(work_done="Measured", parts_used="None", hours=2,
                              outcome="needs_followup", followup="Order hose")
        workflow.read_back()
        with client.websocket_connect(f"/ws/live/{sid}") as ws:
            ws.receive_json()
            ws.send_json({"type": "close"})
        with client.websocket_connect(f"/ws/live/{sid}") as ws:
            self.assertEqual(ws.receive_json()["visit"]["state"], "READBACK")
            ws.send_json({"type": "activity_start"})
            ws.send_bytes(b"sample")
            ws.send_json({"type": "activity_end"})
            while ws.receive_json()["type"] != "turn_complete":
                pass
            ws.send_json({"type": "close"})
        self.assertEqual(workflow.session.state.value, "COMMITTED")
        self.assertEqual(connector.updates["FIELD-1"].approval_quote, "Let's save it.")
        self.assertEqual(sum(e.name == "commit_update" for e in record.events), 1)

    def test_audio_boundary_triggers_one_intent_and_returns_tool_response(self):
        class ScriptedSession(MockLiveSession):
            def __init__(self):
                super().__init__()
                self.turns = []

            async def end_audio(self):
                self.turns.append(self.audio_bytes_received)
                # Stand in for the model interpreting a completed utterance.
                await self._events.put(LiveEvent("tool_call", [{
                    "id": "search", "name": "search_work_orders", "args": {"site": "Mylapore"},
                }]))

            async def send_tool_response(self, responses):
                await super().send_tool_response(responses)
                await self._events.put(LiveEvent("turn_complete"))

        session = ScriptedSession()
        class Backend:
            model = "scripted"

            @asynccontextmanager
            async def open(self, language):
                yield session

        client = TestClient(create_app(live_backend=Backend()))
        session_id = client.post("/api/sessions").json()["session_id"]
        with client.websocket_connect(f"/ws/live/{session_id}") as ws:
            self.assertEqual(ws.receive_json()["audio_protocol"], "explicit-turns")
            ws.send_bytes(b"ignored")
            ws.send_json({"type": "activity_end"})
            for audio in [b"first request", b"second"]:
                ws.send_json({"type": "activity_start"})
                ws.send_bytes(audio)
                ws.send_json({"type": "activity_start"})
                ws.send_json({"type": "activity_end"})
                ws.send_json({"type": "activity_end"})
                ws.send_bytes(b"muted")
                event = ws.receive_json()
                self.assertEqual(event["type"], "tool_result")
                self.assertEqual(event["data"]["response"]["result"][0]["key"], "FIELD-1")
                self.assertEqual(ws.receive_json()["type"], "workflow_state")
                self.assertEqual(ws.receive_json()["type"], "turn_complete")
            ws.send_json({"type": "close"})
        self.assertEqual(session.turns, [13, 6])
        self.assertEqual(len(session.tool_responses), 2)
    def test_spoken_language_tool_updates_the_screen_and_next_connection(self):
        class ScriptedSession(MockLiveSession):
            async def events(self):
                yield LiveEvent("input_transcript", {"text": "తెలుగులో మాట్లాడండి", "final": True})
                yield LiveEvent("tool_call", [{"id": "lang-1", "name": "set_language", "args": {"language": "te"}}])
                async for event in super().events():
                    yield event

        class ScriptedBackend:
            model = "scripted"

            def __init__(self):
                self.opened_languages = []

            @asynccontextmanager
            async def open(self, language):
                self.opened_languages.append(language)
                self.current = ScriptedSession()
                yield self.current

        backend = ScriptedBackend()
        client = TestClient(create_app(live_backend=backend))
        session_id = client.post("/api/sessions?language=kn").json()["session_id"]
        with client.websocket_connect(f"/ws/live/{session_id}") as ws:
            self.assertEqual(ws.receive_json()["visit"]["language"], "kn")
            self.assertEqual(ws.receive_json()["data"]["text"], "తెలుగులో మాట్లాడండి")
            self.assertEqual(ws.receive_json()["type"], "workflow_state")
            self.assertTrue(ws.receive_json()["data"]["response"]["ok"])
            self.assertEqual(ws.receive_json()["data"]["language"], "te")
            self.assertEqual(backend.current.tool_responses[0]["id"], "lang-1")
            ws.send_json({"type": "close"})
        with client.websocket_connect(f"/ws/live/{session_id}") as ws:
            self.assertEqual(ws.receive_json()["visit"]["language"], "te")
            ws.send_json({"type": "close"})
        self.assertEqual(backend.opened_languages, ["kn", "te"])

    def test_browser_language_reaches_session_and_survives_reconnect(self):
        client = TestClient(create_app(live_backend=MockLiveBackend()))
        for code in LANGUAGES:
            with self.subTest(language=code):
                session_id = client.post("/api/sessions", params={"language": code}).json()["session_id"]
                for _ in range(2):
                    with client.websocket_connect(f"/ws/live/{session_id}") as websocket:
                        self.assertEqual(websocket.receive_json()["visit"]["language"], code)
                        websocket.send_json({"type": "close"})
        self.assertEqual(client.post("/api/sessions?language=invalid").status_code, 422)
    def test_mock_websocket_text_round_trip(self) -> None:
        client = TestClient(create_app(live_backend=MockLiveBackend()))
        session_id = client.post("/api/sessions").json()["session_id"]

        with client.websocket_connect(f"/ws/live/{session_id}") as websocket:
            self.assertEqual(websocket.receive_json()["type"], "ready")
            websocket.send_json({"type": "text", "text": "ನಮಸ್ಕಾರ"})
            self.assertEqual(websocket.receive_json()["type"], "input_transcript")
            self.assertEqual(websocket.receive_json()["type"], "workflow_state")
            reply = websocket.receive_json()
            self.assertEqual(reply["type"], "output_transcript")
            self.assertIn("ನಮಸ್ಕಾರ", reply["data"]["text"])
            self.assertEqual(websocket.receive_json()["type"], "turn_complete")
            websocket.send_json({"type": "close"})

    def test_unknown_session_is_rejected(self) -> None:
        client = TestClient(create_app(live_backend=MockLiveBackend()))
        with client.websocket_connect("/ws/live/unknown") as websocket:
            with self.assertRaises(WebSocketDisconnect) as closed:
                websocket.receive_json()
            self.assertEqual(closed.exception.code, 4404)

    def test_sdk_message_is_converted_to_wire_events(self) -> None:
        transcription = SimpleNamespace(text="hello", finished=True)
        audio = SimpleNamespace(data=b"pcm", mime_type="audio/pcm;rate=24000")
        part = SimpleNamespace(inline_data=audio, text=None)
        content = SimpleNamespace(
            input_transcription=transcription,
            output_transcription=None,
            model_turn=SimpleNamespace(parts=[part]),
            interrupted=False,
            turn_complete=True,
        )
        message = SimpleNamespace(
            server_content=content,
            usage_metadata=None,
            tool_call=None,
        )

        events = events_from_sdk_message(message)

        self.assertEqual([event.type for event in events], ["input_transcript", "audio", "turn_complete"])
        self.assertTrue(events[1].binary)


class TranscriptTests(unittest.IsolatedAsyncioTestCase):
    async def test_commit_waiting_on_final_transcript_does_not_wait_for_tool_response(self):
        class LiveStream:
            async def receive(self):
                call = SimpleNamespace(model_dump=lambda **_: {"name": "commit_update"})
                yield SimpleNamespace(tool_call=SimpleNamespace(function_calls=[call]))
                yield SimpleNamespace(server_content=SimpleNamespace(
                    input_transcription=SimpleNamespace(text="Yes.", finished=True)))
                raise AssertionError("The service is waiting for the tool response")

        stream = GeminiLiveSession(LiveStream()).events()
        self.assertEqual((await anext(stream)).type, "input_transcript")
        self.assertEqual((await anext(stream)).type, "tool_call")
        await stream.aclose()

    async def test_regional_tool_turn_finishes_transcript_before_commit_and_waits_for_reply(self):
        def message(**content):
            return SimpleNamespace(server_content=SimpleNamespace(**content))

        class LiveStream:
            async def receive(self):
                call = SimpleNamespace(model_dump=lambda **_: {"name": "commit_update"})
                yield message(input_transcription=SimpleNamespace(text="yes", finished=None))
                yield SimpleNamespace(tool_call=SimpleNamespace(function_calls=[call]))
                yield message(input_transcription=SimpleNamespace(text=" wait", finished=None))
                yield message(turn_complete=True)
                part = SimpleNamespace(inline_data=SimpleNamespace(data=b"reply"))
                yield message(model_turn=SimpleNamespace(parts=[part]))
                yield message(turn_complete=True)

        stream = GeminiLiveSession(LiveStream()).events()
        events = [await anext(stream) for _ in range(6)]
        await stream.aclose()
        self.assertEqual([e.type for e in events], ["input_transcript", "input_transcript",
                         "input_transcript", "tool_call", "audio", "turn_complete"])
        self.assertEqual(events[2].data, {"text": "yes wait", "final": True})
        self.assertFalse(is_clear_approval(events[2].data["text"]))

    async def test_gemini_receives_explicit_audio_boundaries(self):
        try:
            from google.genai import types
        except ImportError:
            self.skipTest("optional Gemini SDK is not installed")

        sdk = AsyncMock()
        session = GeminiLiveSession(sdk)
        await session.start_audio()
        await session.send_audio(b"\0\0")
        await session.end_audio()
        start, data, end = sdk.send_realtime_input.await_args_list
        self.assertIsInstance(start.kwargs["activity_start"], types.ActivityStart)
        self.assertEqual(data.kwargs["audio"].data, b"\0\0")
        self.assertIsInstance(end.kwargs["activity_end"], types.ActivityEnd)

    async def test_split_graphemes_and_refusals_are_kept_for_approval(self):
        class LiveStream:
            async def receive(self):
                for fragment, final in [
                    ("అవు", False), ("ను", False), ("", True),
                    ("വേണ്ട, ", False), ("അതെ", True),
                ]:
                    yield SimpleNamespace(server_content=SimpleNamespace(
                        input_transcription=SimpleNamespace(text=fragment, finished=final)
                    ))

        stream = GeminiLiveSession(LiveStream()).events()
        events = [await anext(stream) for _ in range(5)]
        await stream.aclose()
        finals = [event.data["text"] for event in events if event.data["final"]]
        self.assertEqual(finals, ["అవును", "വേണ്ട, അതെ"])
        self.assertTrue(is_clear_approval(finals[0]))
        self.assertFalse(is_clear_approval(finals[1]))


if __name__ == "__main__":
    unittest.main()
