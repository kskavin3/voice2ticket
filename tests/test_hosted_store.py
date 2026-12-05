import os
import unittest

from fastapi.testclient import TestClient

from voice2ticket.api import create_app
from voice2ticket.store import SessionStore, _restore, _snapshot
from voice2ticket.connectors.memory import MemoryConnector


class HostedVisitTests(unittest.TestCase):
    def test_snapshot_restores_draft_and_operation_identity(self):
        connector = MemoryConnector()
        _, record = SessionStore(connector).create("kn")
        workflow = record.workflow
        workflow.select_work_order("FIELD-1")
        workflow.stage_update(work_done="Measured", parts_used="None", hours=2, outcome="resolved")
        workflow.read_back()
        restored = _restore(_snapshot(record), connector)
        self.assertEqual(_snapshot(restored), _snapshot(record))
        self.assertEqual(restored.workflow.session.operation_id, workflow.session.operation_id)

    @unittest.skipUnless(os.getenv("V2T_TEST_DATABASE_URL"), "requires a disposable PostgreSQL database with the schema installed")
    def test_two_instances_share_voice_visits_and_lock(self):
        url = os.environ["V2T_TEST_DATABASE_URL"]
        first = TestClient(create_app(database_url=url))
        second = TestClient(create_app(database_url=url))
        sid = first.post("/api/sessions?language=kn").json()["session_id"]
        path = f"/api/sessions/{sid}"
        self.assertEqual(second.post(path + "/select", json={"key": "FIELD-1"}).status_code, 200)
        with first.websocket_connect("/ws/live/" + sid) as socket:
            ready = socket.receive_json()["visit"]
            self.assertEqual((ready["language"], ready["ticket_key"]), ("kn", "FIELD-1"))
            self.assertEqual(second.post(path + "/stage", json={"hours": 1}).status_code, 409)
            socket.send_json({"type": "close"})
        self.assertEqual(second.post(path + "/stage", json={"hours": 2}).status_code, 200)
        self.assertEqual(first.get(path).json()["draft"]["hours"], 2)
