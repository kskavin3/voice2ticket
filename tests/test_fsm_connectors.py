"""Native wire contracts, voice approval, source routing and interrupted writes."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from voice2ticket.api import create_configured_app
from voice2ticket.connectors.base import CreationRejected, WorkOrderUpdate
from voice2ticket.connectors.fsm.common import ProviderError, ProviderHTTPError, WriteRejected
from voice2ticket.connectors.fsm.router import ADAPTERS, FsmRouter, auth_headers, load_router
from voice2ticket.connectors.jira import JiraConnector
from voice2ticket.connectors.memory import MemoryConnector
from voice2ticket.session import InvalidTransitionError
from voice2ticket.store import SessionStore, _restore, _snapshot
from voice2ticket.voice_tools import VoiceToolExecutor


class Wire:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def jobber_page(row):
    return {"nodes": [row], "pageInfo": {"hasNextPage": False, "endCursor": None}}


SN_ID = "a" * 32
SF_ID = "0WO000000000001"
SN = {"sys_id": SN_ID, "number": "WO000123", "short_description": "Leaking valve", "state": "Open"}
SF = {"Id": SF_ID, "WorkOrderNumber": "000123", "Subject": "Leaking valve", "Status": "New"}
ST = {"id": 12, "jobNumber": "123", "jobStatus": "Scheduled", "summary": "Leaking valve"}
JB = {"id": "RW5jb2RlZElE", "jobNumber": 123, "jobStatus": "active", "title": "Leaking valve"}
SP = {"ID": 123, "Name": "Leaking valve", "Stage": "Progress"}
ZH = {"id": "991", "Name": "WO123", "Summary": "Leaking valve", "Status": "New"}


class NativeContracts(unittest.TestCase):
    def test_native_search_history_create_and_report(self):
        # Each row supplies native vendor envelopes, never normalized work orders.
        text = "Checked valve"
        cases = [
            ("servicenow", SN_ID, {"result": [SN]}, {"result": SN},
             {"result": [{"sys_id": "n", "value": text}]}, {"result": SN},
             {"result": SN}, "/api/now/table/wm_order", "short_description", "work_notes"),
            ("salesforce", SF_ID, {"records": [SF], "done": True}, {"records": [SF], "done": True},
             {"records": [{"Id": "post", "CreatedDate": "today", "Body": text}], "done": True},
             {"id": SF_ID}, {"id": "post"}, "sobjects/WorkOrder", "Subject", "Body"),
            ("servicetitan", "12", {"data": [ST], "hasMore": False}, ST,
             {"data": [{"createdOn": "today", "text": text}], "hasMore": False},
             ST, {"text": text}, "jobs", "summary", "text"),
            ("jobber", JB["id"], {"data": {"jobs": jobber_page(JB)}}, {"data": {"job": JB}},
             {"data": {"job": {"notes": jobber_page({"id": "note", "message": text, "createdAt": "today"})}}},
             {"data": {"jobCreate": {"userErrors": [], "job": {"id": JB["id"]}}}},
             {"data": {"jobCreateNote": {"userErrors": []}}}, "", "title", "text"),
            ("simpro", "123", SP, SP, [{"ID": 1, "Note": "<p>Checked valve</p>"}], SP, None,
             "jobs/", "Name", "Note"),
            ("zoho", "991", {"data": [ZH]}, {"data": [ZH]}, {"data": [{"id": "note", "Note_Content": text}]},
             {"result": "success", "code": "SUCCESS", "data": {"Work_Orders": [{"id": "991"}]}},
             {"data": [{"status": "success"}]}, "Work_Orders", "Summary", "Note_Content"),
        ]
        for name, key, search, get, notes, created, saved, create_path, title_field, note_field in cases:
            with self.subTest(name=name):
                wire = Wire(search, notes, created, get, saved, get)
                connector = ADAPTERS[name](wire, {"Depot": {}})
                matches = connector.search(symptom="valve", work_order_number="123")
                self.assertEqual([x.key for x in matches], [key])
                self.assertEqual(connector.recent_comments(key)["comments"][0]["body"], text)
                self.assertEqual(connector.create_visit_order("abc", "Repair", "Depot", "Confirm flow").key, key)
                method, path, options = wire.calls[2]
                self.assertEqual((method, path), ("POST", create_path))
                body = options["body"]
                if name == "jobber":
                    body = body["variables"]["input"]
                if name == "zoho":
                    body = body["data"][0]
                self.assertIn("Repair", body[title_field])
                self.assertIn("[Voice2Ticket:abc]", str(body))
                update = WorkOrderUpdate("Fixed", "Coupling", 0.5, "needs_followup", "Check Tuesday",
                                         "Go ahead", "op")
                self.assertEqual(connector.apply_update(key, update).key, key)
                body = wire.calls[4][2]["body"]
                if name == "jobber":
                    body = body["variables"]
                if name == "zoho":
                    body = body["data"][0]
                for expected in ("Fixed", "Coupling", "0.5", "needs followup", "Check Tuesday",
                                 "Go ahead", "[Voice2Ticket:op]"):
                    self.assertIn(expected, body[note_field])
                self.assertEqual(wire.responses, [])

    def test_search_follows_pages_and_skips_closed_and_wrong_number(self):
        wire = Wire({"hasMore": True, "data": [dict(ST, jobStatus="Completed"), dict(ST, jobNumber="1234")]},
                    {"hasMore": False, "data": [ST]})
        matches = ADAPTERS["servicetitan"](wire).search(work_order_number="123")
        self.assertEqual([x.key for x in matches], ["12"])
        self.assertEqual(wire.calls[1][2]["params"]["page"], 2)
        self.assertEqual(wire.calls[0][2]["params"]["number"], "123")

    def test_provider_errors_never_become_successful_writes(self):
        zb = ADAPTERS["zoho"](Wire({"data": [{"status": "error"}]}))
        with self.assertRaises(WriteRejected):
            zb.add_note("991", "Test")
        jb = ADAPTERS["jobber"](Wire({"data": {"jobCreateNote": {"userErrors": [{"message": "Invalid"}]}}}))
        with self.assertRaises(WriteRejected):
            jb.add_note("key", "Test")
        sn = ADAPTERS["servicenow"](Wire(ProviderHTTPError(403, "Forbidden")), {"depot": {}})
        with self.assertRaises(CreationRejected):
            sn.create_visit_order("op", "Repair", "depot")
        with self.assertRaises(CreationRejected):
            sn.create_visit_order("op", "Repair", "different depot")
        self.assertEqual(len(sn.client.calls), 1)

    def test_recent_notes_include_newest_even_on_later_pages(self):
        first = [{"createdOn": f"2026-03-{day:02}T08:00:00Z", "text": str(day)} for day in range(1, 23)]
        wire = Wire({"data": first, "hasMore": True},
                    {"data": [{"createdOn": "2026-03-23T07:30:00+01:00", "text": "Latest"}], "hasMore": False})
        history = ADAPTERS["servicetitan"](wire).recent_comments("12")
        self.assertEqual(len(history["comments"]), 20)
        self.assertTrue(history["has_more"])
        self.assertEqual(history["comments"][0]["body"], "Latest")

    def test_jobber_sandbox_check_skips_the_write(self):
        wire = Wire({"data": {}})
        ADAPTERS["jobber"](wire).check_note_schema(JB["id"])
        body = wire.calls[0][2]["body"]
        self.assertIn("@skip(if: $validateOnly)", body["query"])
        self.assertIs(body["variables"]["validateOnly"], True)


class RoutingAndApproval(unittest.TestCase):
    def test_creation_readback_and_lost_response_only_use_approved_provider(self):
        simpro_wire = Wire(ProviderError("Lost response"))
        simpro = ADAPTERS["simpro"](simpro_wire, {"Depot": {"Customer": 50, "Site": 77}})
        zoho = ADAPTERS["zoho"](Wire(), {"Plant": {}})
        router = FsmRouter({"simpro": simpro, "zoho": zoho}, {"depot": "simpro", "plant": "zoho"}, "sandbox")
        _, record = SessionStore(router).create()
        workflow = record.workflow
        workflow.stage_new_order(summary="Inspect pump", site="Depot")
        readback = workflow.read_back()
        self.assertEqual(readback["provider"], "simpro")
        self.assertEqual(readback["site_defaults"], {"Customer": 50, "Site": 77})
        with self.assertRaises(ProviderError):
            workflow.commit_update("Yes, save it.")
        restored = _restore(_snapshot(record), router).workflow
        simpro_wire.responses.append([dict(SP, Description=simpro_wire.calls[0][2]["body"]["Description"])])
        self.assertEqual(restored.commit_approved_update().key, "simpro:123")
        self.assertEqual([call[0] for call in simpro_wire.calls], ["POST", "GET"])
        self.assertEqual(zoho.client.calls, [])

    def test_duplicate_native_ids_are_disambiguated_and_writes_stay_at_source(self):
        a = ADAPTERS["simpro"](Wire(SP))
        b = ADAPTERS["servicetitan"](Wire({"data": [dict(ST, id=123)], "hasMore": False},
                                            dict(ST, id=123), {"data": [], "hasMore": False},
                                            {"text": "created"}, dict(ST, id=123)))
        router = FsmRouter({"simpro": a, "servicetitan": b}, {}, "sandbox")
        _, record = SessionStore(router).create()
        tools = VoiceToolExecutor(record.workflow, [])
        matches = tools.execute("search_work_orders", {"work_order_number": "123"})
        self.assertEqual([x["key"] for x in matches["result"]], ["simpro:123", "servicetitan:123"])
        self.assertIsNone(matches["visit"]["selected_order"])
        self.assertTrue(tools.execute("select_work_order", {"key": "servicetitan:123"})["ok"])
        tools.execute("stage_update", {"work_done": "Repaired valve", "parts_used": "None",
                                       "hours": 1, "outcome": "resolved"})
        self.assertFalse(tools.execute("commit_update")["ok"])
        tools.execute("read_back")
        tools.start_audio_turn()
        tools.observe_final_transcript("Yes, save it.")
        self.assertTrue(tools.execute("commit_update")["ok"])
        self.assertEqual([c[0] for c in a.client.calls], ["GET"])
        self.assertEqual([c[1] for c in b.client.calls if c[0] == "POST"], ["jobs/123/notes"])

    def test_interrupted_note_submission_reconciles_without_a_second_post(self):
        wire = Wire({"data": [ZH]}, ProviderError("Lost response"))
        router = FsmRouter({"zoho": ADAPTERS["zoho"](wire)}, {}, "tenant-one")
        _, record = SessionStore(router).create()
        w = record.workflow
        w.select_work_order("zoho:991")
        w.stage_update(work_done="Fixed", parts_used="Valve", hours=1, outcome="resolved")
        w.read_back()
        with self.assertRaises(ProviderError):
            w.commit_update("I approve")
        fresh = _restore(_snapshot(record), router).workflow
        self.assertTrue(fresh.session.report_submitted)
        with self.assertRaises(InvalidTransitionError):
            fresh.stage_update(hours=2)
        wire.responses.append({"data": []})
        with self.assertRaises(InvalidTransitionError):
            fresh.commit_approved_update()
        body = wire.calls[1][2]["body"]["data"][0]["Note_Content"]
        wire.responses.extend([{"data": [{"id": "note", "Note_Content": body}]}, {"data": [ZH]}])
        self.assertEqual(fresh.commit_approved_update().key, "zoho:991")
        self.assertEqual([c[0] for c in wire.calls].count("POST"), 1)
        with self.assertRaises(HTTPException):
            _restore(_snapshot(record), MemoryConnector())

    def test_unavailable_provider_never_yields_a_false_unique_match(self):
        router = FsmRouter({"simpro": ADAPTERS["simpro"](Wire(SP)),
                            "zoho": ADAPTERS["zoho"](Wire(ProviderHTTPError(401, "Unauthorized")))}, {}, "demo")
        with self.assertRaises(ProviderHTTPError):
            router.search(work_order_number="123")

    def test_opt_in_selection_and_secrets(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {}, clear=True):
            def configured():
                return create_configured_app().state.session_store._connector
            self.assertIsInstance(configured(), MemoryConnector)
            os.environ.update(JIRA_BASE_URL="https://example.atlassian.net", JIRA_EMAIL="u", JIRA_API_TOKEN="private")
            self.assertIsInstance(configured(), JiraConnector)
            path = Path(temp, "providers.json")
            path.write_text(json.dumps({"providers": {"jobber": {"api_version": "2026-09-25", "account": "test"}}}))
            os.environ["VOICE2TICKET_FSM_CONFIG"] = str(path)
            with self.assertRaisesRegex(ValueError, "JOBBER_ACCESS_TOKEN"):
                configured()
            token_file = Path(temp, "token")
            os.environ["JOBBER_ACCESS_TOKEN_FILE"] = str(token_file)
            token_file.write_text("first")
            router = configured()
            client = router.providers["jobber"].client
            self.assertEqual(client.headers()["Authorization"], "Bearer first")
            token_file.write_text("second")
            self.assertEqual(client.headers()["Authorization"], "Bearer second")
            self.assertEqual(client.headers()["X-JOBBER-GRAPHQL-VERSION"], "2026-09-25")
            self.assertEqual(load_router(path).identity, router.identity)
            path.write_text(path.read_text().replace("test", "another tenant"))
            self.assertNotEqual(load_router(path).identity, router.identity)

    def test_oauth_client_credentials_are_cached(self):
        with patch.dict(os.environ, {"SERVICETITAN_CLIENT_ID": "client", "SERVICETITAN_CLIENT_SECRET": "secret",
                                     "SERVICETITAN_APP_KEY": "app"}), patch(
                "voice2ticket.connectors.fsm.router.JsonClient") as issuer:
            issuer.return_value.request.return_value = {"access_token": "first", "expires_in": 300}
            headers = auth_headers("servicetitan", {"token_url": "https://auth.example/token"})
            self.assertEqual(headers(), {"ST-App-Key": "app", "Authorization": "Bearer first"})
            self.assertEqual(headers()["Authorization"], "Bearer first")
            issuer.return_value.request.assert_called_once_with("POST", "", form={
                "grant_type": "client_credentials", "client_id": "client", "client_secret": "secret"})
