import json
import unittest
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlparse

from voice2ticket.connectors.base import WorkOrderUpdate
from voice2ticket.connectors.jira import JiraConnector, JiraError


@dataclass
class FakeTransport:
    responses: list[tuple[int, Any]]
    calls: list[tuple[str, str, dict[str, str], Any]] = field(default_factory=list)

    def request(self, method, url, headers, body):
        decoded = json.loads(body) if body else None
        self.calls.append((method, url, headers, decoded))
        return self.responses.pop(0)


def connector_with(*responses: tuple[int, Any]) -> tuple[JiraConnector, FakeTransport]:
    transport = FakeTransport(list(responses))
    connector = JiraConnector(
        base_url="https://demo.atlassian.net",
        email="tech@example.com",
        api_token="secret-token",
        transport=transport,
    )
    return connector, transport


class JiraConnectorTests(unittest.TestCase):
    def test_voice_creates_one_jira_order_then_selects_it_for_the_visit(self):
        from voice2ticket.voice_tools import VoiceToolExecutor
        from voice2ticket.workflow import VisitWorkflow

        issue = {"key": "FIELD-42", "fields": {"summary": "Inspect leak", "status": {"name": "To Do"}}}
        connector, transport = connector_with((201, {"key": "FIELD-42"}), (200, issue))
        executor = VoiceToolExecutor(VisitWorkflow(connector), [])
        executor.start_audio_turn()
        self.assertEqual(executor.execute("draft_work_order", {"summary": "Inspect leak"})["result"]["missing_fields"], ["site"])
        self.assertFalse(executor.execute("read_back")["ok"])
        executor.execute("draft_work_order", {"site": "Indiranagar"})
        self.assertTrue(executor.execute("read_back")["ok"])
        executor.observe_final_transcript("Yes")
        self.assertFalse(executor.execute("commit_update")["ok"])
        executor.start_audio_turn()
        executor.observe_final_transcript("No, wait.")
        self.assertFalse(executor.execute("commit_update")["ok"])
        executor.execute("draft_work_order", {"description": "Inspect the pump"})
        self.assertTrue(executor.execute("read_back")["ok"])
        self.assertEqual(transport.calls, [])
        executor.start_audio_turn()
        executor.observe_final_transcript("Yes, create it.")
        response = executor.execute("commit_update")
        self.assertTrue(response["ok"], response)
        self.assertEqual(response["visit"]["ticket_key"], "FIELD-42")
        self.assertEqual(response["visit"]["state"], "MATCHED")
        self.assertFalse(executor.execute("commit_update")["ok"])
        self.assertTrue(executor.execute("stage_update", {"hours": 2})["ok"])
        self.assertEqual([c[0] for c in transport.calls], ["POST", "GET"])
        fields = transport.calls[0][3]["fields"]
        self.assertEqual(fields["summary"], "Inspect leak")
        self.assertNotIn("voice2ticket_seed", fields["labels"])

    def test_uncertain_creation_recovers_by_marker_without_another_post(self):
        from voice2ticket.store import SessionStore, _snapshot, _restore
        issue = {"key": "FIELD-42", "fields": {"summary": "Inspect pump"}}
        connector, transport = connector_with((503, {}), (200, {"issues": []}), (200, {"issues": [issue]}))
        _, record = SessionStore(connector).create()
        wf = record.workflow
        wf.stage_new_order(summary="Inspect pump", site="Indiranagar")
        wf.read_back()
        with self.assertRaises(JiraError):
            wf.commit_update("I approve")
        recovered = _restore(_snapshot(record), connector).workflow
        with self.assertRaisesRegex(RuntimeError, "could not be confirmed"):
            recovered.commit_approved_update()
        self.assertEqual(recovered.commit_approved_update().key, "FIELD-42")
        self.assertEqual([c[0] for c in transport.calls], ["POST", "GET", "GET"])

    def test_selected_ticket_comments_read_embedded_jira_report_without_writes(self):
        from voice2ticket.voice_tools import VoiceToolExecutor
        from voice2ticket.workflow import VisitWorkflow

        issue = {"key": "FIELD-2", "fields": {}}
        page = {"total": 1, "comments": [{"id": "77", "body": {"type": "doc", "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "Hours: 2"}]}]}}]}
        connector, transport = connector_with((200, issue), (200, {"fields": {"comment": page}}))
        workflow = VisitWorkflow(connector)
        executor = VoiceToolExecutor(workflow, [])
        self.assertFalse(executor.execute("read_ticket_comments")["ok"])
        workflow.select_work_order("FIELD-2")
        result = executor.execute("read_ticket_comments")
        self.assertEqual(result["result"]["comments"][0]["body"], "Hours: 2")
        self.assertFalse(result["visit"]["approval_captured"])
        self.assertEqual([c[0] for c in transport.calls], ["GET", "GET"])

    def test_partial_comment_page_fetches_latest_visible_activity(self):
        connector, transport = connector_with((200, {"fields": {"comment": {"comments": [], "total": 2}}}),
            (200, {"total": 2, "comments": [{"id": "2", "body": "Checked valve"}]}))
        self.assertEqual(connector.recent_comments("FIELD-2")["comments"][0]["id"], "2")
        self.assertEqual(parse_qs(urlparse(transport.calls[-1][1]).query)["orderBy"], ["-created"])

    def test_spoken_title_number_returns_hose_and_required_quantity(self):
        from voice2ticket.voice_tools import VoiceToolExecutor
        from voice2ticket.workflow import VisitWorkflow

        summary = "Work Order - 123   Water Hose Details - 10 units required"
        issue = {"key": "FIELD-47", "fields": {"summary": summary, "description": {
            "type": "doc", "content": [{"type": "paragraph", "content": [
                {"type": "text", "text": "Water hose"}, {"type": "hardBreak"},
                {"type": "text", "text": "10 units required"}]}]}}}
        connector, transport = connector_with(
            (200, {"issues": [{"key": "FIELD-123", "fields": {"summary": "Work Order - 1234"}}],
                   "nextPageToken": "next"}),
            (200, {"issues": [issue]}), (200, {"fields": {"comment": {
                "total": 1, "comments": [{"id": "4", "body": "Visit took two hours."}]}}}))
        tools = VoiceToolExecutor(VisitWorkflow(connector), [])
        search = tools.execute("search_work_orders", {"work_order_number": "123"})
        self.assertEqual([item["key"] for item in search["result"]], ["FIELD-47"])
        selected = search["visit"]["selected_order"]
        self.assertEqual(search["visit"]["ticket_key"], "FIELD-47")
        self.assertEqual(selected["activity"]["comments"][0]["body"], "Visit took two hours.")
        self.assertEqual(selected["summary"], summary)
        self.assertEqual(selected["description"], "Water hose\n10 units required")
        for _, url, _, _ in transport.calls[:-1]:
            self.assertIn("description", parse_qs(urlparse(url).query)["fields"][0])

    def test_invisible_project_is_distinct_from_no_match(self):
        from voice2ticket.connectors.jira import ProjectNotVisible
        connector, _ = connector_with((200, {"issues": []}), (200, {"permissions": {
            "BROWSE_PROJECTS": {"havePermission": False}}}))
        with self.assertRaises(ProjectNotVisible):
            connector.search(work_order_number="123")

    def test_search_uses_new_jql_endpoint_and_parses_results(self) -> None:
        connector, transport = connector_with(
            (
                200,
                {
                    "issues": [
                        {
                            "key": "FIELD-1",
                            "fields": {
                                "summary": "Mylapore: AC compressor - not starting",
                                "status": {"name": "To Do"},
                                "labels": ["site_mylapore", "asset_ac-compressor"],
                            },
                        }
                    ]
                },
            )
        )

        results = connector.search("Mylapore", "AC compressor", "not starting")

        self.assertEqual(results[0].key, "FIELD-1")
        self.assertEqual(results[0].site, "mylapore")
        self.assertEqual(results[0].asset, "ac compressor")
        parsed = urlparse(transport.calls[0][1])
        self.assertEqual(parsed.path, "/rest/api/3/search/jql")
        jql = parse_qs(parsed.query)["jql"][0]
        self.assertIn('summary ~ "Mylapore"', jql)
        self.assertIn("statusCategory != Done", jql)

    def test_apply_update_adds_comment_transitions_and_refetches(self) -> None:
        connector, transport = connector_with(
            (200, {"key": "FIELD-1", "fields": {"status": {"name": "To Do"}}}),
            (200, {"transitions": [{"id": "31", "name": "Done"}]}),
            (204, None),
            (204, None),
            (
                200,
                {
                    "key": "FIELD-1",
                    "fields": {
                        "summary": "AC compressor",
                        "status": {"name": "Done"},
                        "labels": ["voice2ticket"],
                    },
                },
            ),
        )
        update = WorkOrderUpdate(
            work_done="Replaced capacitor",
            parts_used="1 capacitor",
            hours=3,
            outcome="resolved",
            approval_quote="ಹೌದು ಮಾಡಿ",
        )

        result = connector.apply_update("FIELD-1", update)

        self.assertEqual(result.status, "Done")
        self.assertEqual([call[0] for call in transport.calls], ["GET", "GET", "PUT", "POST", "GET"])
        comment = transport.calls[2][3]["update"]["comment"][0]["add"]["body"]
        comment_text = "\n".join(
            node["text"]
            for paragraph in comment["content"]
            for node in paragraph["content"]
        )
        self.assertIn("Hours: 3", comment_text)
        self.assertIn('Spoken approval: "ಹೌದು ಮಾಡಿ"', comment_text)
        self.assertEqual(transport.calls[3][3]["transition"], {"id": "31"})

    def test_retry_after_report_or_transition_acknowledgment_is_lost(self):
        update = WorkOrderUpdate("Inspected", "none", 1, "resolved")
        marker = "voice2ticket.visit." + update.operation_id
        for phase in ("reported", "complete"):
            issue = {"key": "FIELD-1", "fields": {"status": {"name": "To Do"}},
                     "properties": {marker: phase}}
            connector, transport = connector_with((200, issue),
                (200, {"transitions": [{"id": "31", "name": "Done"}]}), (204, None), (200, issue))
            connector.apply_update("FIELD-1", update)
            methods = [call[0] for call in transport.calls]
            self.assertEqual(methods, ["GET"] if phase == "complete" else ["GET", "GET", "POST", "GET"])

    def test_missing_transition_stops_before_transition_write(self) -> None:
        connector, transport = connector_with(
            (200, {"key": "FIELD-1", "fields": {"status": {"name": "To Do"}}}),
            (200, {"transitions": [{"id": "11", "name": "To Do"}]}),
        )

        with self.assertRaisesRegex(JiraError, "No transition"):
            connector.apply_update(
                "FIELD-1",
                WorkOrderUpdate("Checked", "none", 1, "resolved"),
            )

        self.assertEqual([call[0] for call in transport.calls], ["GET", "GET"])

    def test_create_work_order_uses_only_synthetic_labels(self) -> None:
        connector, transport = connector_with((201, {"key": "FIELD-12"}))

        key = connector.create_work_order(
            summary="Mylapore: AC compressor - not starting",
            site="Mylapore",
            asset="AC compressor",
            description="Synthetic test ticket.",
        )

        self.assertEqual(key, "FIELD-12")
        labels = transport.calls[0][3]["fields"]["labels"]
        self.assertEqual(
            labels,
            ["voice2ticket_seed", "site_mylapore", "asset_ac-compressor"],
        )

    def test_api_error_does_not_include_credentials(self) -> None:
        connector, _ = connector_with((401, {"errorMessages": ["Unauthorized"]}))

        with self.assertRaises(JiraError) as raised:
            connector.get("FIELD-1")

        self.assertNotIn("secret-token", str(raised.exception))

    def test_non_https_base_url_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            JiraConnector("http://example.com", "a@example.com", "token")

    def test_personal_scoped_token_uses_basic_auth_on_gateway(self) -> None:
        import base64

        connector = JiraConnector("https://api.atlassian.com/ex/jira/test", "tech@example.com", "scoped-token")
        expected = base64.b64encode(b"tech@example.com:scoped-token").decode("ascii")
        self.assertEqual(connector._headers["Authorization"], f"Basic {expected}")

    def test_service_account_gateway_uses_bearer_authentication(self) -> None:
        transport = FakeTransport([(200, {"issues": []}), (200, {"permissions": {
            "BROWSE_PROJECTS": {"havePermission": True}}})])
        connector = JiraConnector(
            base_url="https://api.atlassian.com/ex/jira/abc-123",
            email="service@serviceaccount.atlassian.com",
            api_token="scoped-token",
            transport=transport,
        )

        connector.search()

        self.assertEqual(
            transport.calls[0][2]["Authorization"], "Bearer scoped-token"
        )


if __name__ == "__main__":
    unittest.main()

