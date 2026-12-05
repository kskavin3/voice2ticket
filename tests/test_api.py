import unittest

from fastapi.testclient import TestClient

from voice2ticket.api import create_app
from voice2ticket.connectors.memory import MemoryConnector


class ApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(create_app(MemoryConnector()))
        response = self.client.post("/api/sessions")
        self.assertEqual(response.status_code, 201)
        self.session_id = response.json()["session_id"]
        self.base = f"/api/sessions/{self.session_id}"

    def test_complete_guarded_demo_flow(self) -> None:
        response = self.client.post(
            f"{self.base}/search",
            json={"site": "Mylapore", "asset": "AC compressor"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()[0]["key"], "FIELD-1")

        response = self.client.post(f"{self.base}/select", json={"key": "FIELD-1"})
        self.assertEqual(response.status_code, 200)

        response = self.client.post(
            f"{self.base}/stage",
            json={
                "work_done": "Replaced capacitor",
                "parts_used": "1 capacitor",
                "hours": 3,
                "outcome": "resolved",
            },
        )
        self.assertEqual(response.json()["missing_fields"], [])

        response = self.client.post(f"{self.base}/read-back")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["state"], "READBACK")

        response = self.client.post(
            f"{self.base}/commit",
            json={"approval_quote": "ಹೌದು ಮಾಡಿ"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["state"], "COMMITTED")
        self.assertEqual(response.json()["work_order"]["status"], "Done")

        logs = self.client.get(f"{self.base}/logs").json()
        self.assertEqual(
            [event["name"] for event in logs],
            ["search_work_orders", "get_work_order", "commit_update"],
        )
        self.assertTrue(all(event["elapsed_ms"] >= 0 for event in logs))

    def test_rejected_approval_returns_conflict_and_does_not_write(self) -> None:
        self.client.post(f"{self.base}/select", json={"key": "FIELD-1"})
        self.client.post(
            f"{self.base}/stage",
            json={
                "work_done": "Checked compressor",
                "parts_used": "none",
                "hours": 1,
                "outcome": "resolved",
            },
        )
        self.client.post(f"{self.base}/read-back")

        response = self.client.post(
            f"{self.base}/commit",
            json={"approval_quote": "beda, not yet"},
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.client.get(self.base).json()["state"], "COLLECTING")
        logs = self.client.get(f"{self.base}/logs").json()
        self.assertNotIn("commit_update", [event["name"] for event in logs])

    def test_unknown_session_is_not_found(self) -> None:
        response = self.client.get("/api/sessions/not-a-session")
        self.assertEqual(response.status_code, 404)

    def test_live_configuration_rejects_typed_visit_actions(self):
        class LiveBackend:
            model = "cloud-test"

        client = TestClient(create_app(MemoryConnector(), LiveBackend()))
        base = "/api/sessions/" + client.post("/api/sessions").json()["session_id"]
        for action, payload in (("select", {"key": "FIELD-1"}), ("stage", {"hours": 1}),
                                ("read-back", {}), ("commit", {"approval_quote": "yes"})):
            self.assertEqual(client.post(f"{base}/{action}", json=payload).status_code, 403)

    def test_open_voice_visit_excludes_another_writer(self):
        from starlette.websockets import WebSocketDisconnect

        with self.client.websocket_connect(f"/ws/live/{self.session_id}") as first:
            self.assertEqual(first.receive_json()["type"], "ready")
            with self.client.websocket_connect(f"/ws/live/{self.session_id}") as second:
                with self.assertRaises(WebSocketDisconnect) as closed:
                    second.receive_json()
                self.assertEqual(closed.exception.code, 1013)
            self.assertEqual(self.client.post(f"{self.base}/select", json={"key": "FIELD-1"}).status_code, 409)
            first.send_json({"type": "close"})

    def test_frontend_is_served(self) -> None:
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn('aria-label="Voice to Ticket"', response.text)
        self.assertNotIn("<input", response.text)
        self.assertNotIn("<textarea", response.text)
        self.assertNotIn("<select", response.text)
        self.assertNotIn("<form", response.text)
        self.assertEqual(self.client.get("/static/app.js").status_code, 200)

    def test_stage_rejects_unknown_fields(self) -> None:
        response = self.client.post(
            f"{self.base}/stage",
            json={"invented_field": "must not be accepted"},
        )
        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
