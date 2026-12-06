import unittest
from dataclasses import dataclass, field
from unittest.mock import AsyncMock

from voice2ticket.connectors.base import WorkOrder, WorkOrderUpdate
from voice2ticket.connectors.memory import MemoryConnector
from voice2ticket.session import VisitState
from voice2ticket.voice_tools import VoiceToolExecutor
from voice2ticket.workflow import VisitWorkflow


@dataclass
class FakeConnector:
    writes: list[tuple[str, WorkOrderUpdate]] = field(default_factory=list)

    def search(self, site=None, asset=None, symptom=None):
        return [WorkOrder("FIELD-1", "Mylapore compressor", "To Do", site, asset)]

    def get(self, key):
        return WorkOrder(key, "Mylapore compressor", "To Do")

    def recent_comments(self, key):
        return {"comments": [], "total": 0}

    def available_transitions(self, key):
        return ["Done"]

    def apply_update(self, key, update):
        self.writes.append((key, update))
        return WorkOrder(key, "Mylapore compressor", "Done")


def ready_executor():
    connector = FakeConnector()
    executor = VoiceToolExecutor(VisitWorkflow(connector), [])
    executor.execute("search_work_orders", {"site": "Mylapore"})
    executor.execute("select_work_order", {"key": "FIELD-1"})
    executor.execute("stage_update", {
        "work_done": "Replaced capacitor", "parts_used": "one capacitor",
        "hours": 2, "outcome": "resolved",
    })
    executor.execute("read_back")
    return executor, connector


class ConversationalApprovalTests(unittest.IsolatedAsyncioTestCase):
    async def test_conversational_reply_can_create_the_reviewed_order(self):
        classifier = AsyncMock(return_value=True)
        executor = VoiceToolExecutor(VisitWorkflow(MemoryConnector()), [], classifier)
        executor.execute("draft_work_order", {"summary": "Inspect leaking hose", "site": "Indiranagar"})
        executor.execute("read_back")
        executor.start_audio_turn()
        reply = "That covers it, let's get the job on the books."
        executor.observe_final_transcript(reply)
        executor.audio_ended = True
        await executor.resolve_spoken_approval()
        classifier.assert_awaited_once_with(reply, "create the work order")
        self.assertTrue(executor.execute("commit_update")["ok"])
        self.assertEqual(executor.workflow.session.state, VisitState.MATCHED)

    async def test_conversational_assent_saves_once_with_the_actual_words(self):
        executor, connector = ready_executor()
        executor.classifier = AsyncMock(return_value=True)
        executor.start_audio_turn()
        reply = "That covers everything, let's get it filed."
        executor.observe_final_transcript(reply)
        await executor.resolve_spoken_approval()
        executor.classifier.assert_not_called()
        executor.audio_ended = True
        await executor.resolve_spoken_approval()
        executor.classifier.assert_awaited_once_with(reply, "save the visit report")
        self.assertEqual(executor.workflow.session.approval_quote, reply)
        self.assertTrue(executor.execute("commit_update")["ok"])
        self.assertFalse(executor.execute("commit_update")["ok"])
        self.assertEqual(len(connector.writes), 1)

    async def test_correction_or_unavailable_interpreter_keeps_the_draft(self):
        for failure in (None, TimeoutError()):
            executor, connector = ready_executor()
            executor.classifier = AsyncMock(return_value=False, side_effect=failure)
            executor.start_audio_turn()
            executor.observe_final_transcript("Yes")
            executor.observe_final_transcript("but change the hours to two.")
            executor.audio_ended = True
            await executor.resolve_spoken_approval()
            executor.classifier.assert_awaited_once_with("Yes but change the hours to two.", "save the visit report")
            self.assertFalse(executor.execute("commit_update")["ok"])
            self.assertIsNotNone(executor.workflow.session.draft)
            self.assertFalse(connector.writes)


class VoiceToolExecutorTests(unittest.TestCase):
    def test_screenshot_approval_and_recovery_after_a_rejected_turn(self):
        for recover in (False, True):
            with self.subTest(recover=recover):
                executor, connector = ready_executor()
                executor.start_audio_turn()
                if recover:
                    executor.observe_final_transcript("Wait until tomorrow.")
                    self.assertFalse(executor.execute("commit_update")["ok"])
                    self.assertFalse(connector.writes)
                    executor.start_audio_turn()
                    executor.observe_final_transcript("I approve.")
                    blocked = executor.execute("commit_update")
                    self.assertFalse(blocked["ok"])
                    self.assertEqual(blocked["read_back"], executor.state_payload()["draft"])
                    self.assertEqual(blocked["visit"]["state"], "READBACK")
                    self.assertFalse(connector.writes)
                    executor.start_audio_turn()
                executor.observe_final_transcript("Yes, I approve.")
                self.assertTrue(executor.should_finish_voice_save())
                self.assertTrue(executor.execute("commit_update")["ok"])
                self.assertEqual(len(connector.writes), 1)

    def test_fallback_requires_complete_unqualified_approval(self):
        for fragments, expected in [
            (["Yes, please submit the report to Jira."], True),
            (["Yes", "but wait"], False),
            (["Don't submit this report."], False),
        ]:
            with self.subTest(fragments=fragments):
                executor, _ = ready_executor()
                executor.start_audio_turn()
                for fragment in fragments:
                    executor.observe_final_transcript(fragment)
                self.assertEqual(executor.should_finish_voice_save(), expected)

    def test_lets_save_it_after_readback_submits_one_report(self):
        executor, connector = ready_executor()
        executor.start_audio_turn()
        executor.observe_final_transcript("Let's save it.")
        self.assertTrue(executor.execute("commit_update")["ok"])
        self.assertFalse(executor.execute("commit_update")["ok"])
        self.assertEqual(len(connector.writes), 1)

    def test_readback_cannot_consume_the_utterance_that_requested_it(self):
        executor, connector = ready_executor()
        executor.workflow.stage_update(hours=3)
        executor.start_audio_turn()
        executor.execute("read_back")
        executor.observe_final_transcript("yes")
        self.assertFalse(executor.execute("commit_update")["ok"])
        executor.start_audio_turn()
        executor.observe_final_transcript("yes")
        self.assertTrue(executor.execute("commit_update")["ok"])
        self.assertEqual(len(connector.writes), 1)

    def test_repeated_readback_accepts_approval_on_next_turn(self):
        executor, connector = ready_executor()
        executor.start_audio_turn()
        executor.observe_final_transcript("Wait.")
        self.assertFalse(executor.execute("commit_update")["ok"])
        self.assertTrue(executor.execute("read_back")["ok"])
        executor.start_audio_turn()
        executor.observe_final_transcript("Let's save it.")
        self.assertTrue(executor.execute("commit_update")["ok"])
        self.assertEqual(len(connector.writes), 1)

    def test_voice_fields_are_validated_before_changing_approved_draft(self):
        executor, _ = ready_executor()
        before = executor.state_payload()
        for args in ({"hours": -1}, {"hours": True}, {"work_done": "  "},
                     {"hours": float("nan")}, {"outcome": "unknown"}, "{"):
            self.assertFalse(executor.execute("stage_update", args)["ok"])
            self.assertEqual(before, executor.state_payload())

    def test_select_requires_a_current_search_match(self):
        executor = VoiceToolExecutor(VisitWorkflow(FakeConnector()), [])
        self.assertFalse(executor.execute("select_work_order", {"key": "FIELD-1"})["ok"])
        executor.execute("search_work_orders", {})
        self.assertFalse(executor.execute("select_work_order", {"key": "OTHER-2"})["ok"])

    def test_language_switch_preserves_draft_and_needs_fresh_readback(self):
        executor, connector = ready_executor()
        draft = executor.state_payload()["draft"]
        executor.observe_final_transcript("yes")
        response = executor.execute("set_language", {"language": "ml"})
        self.assertTrue(response["ok"])
        self.assertEqual(response["visit"]["draft"], draft)
        self.assertEqual(response["visit"]["ticket_key"], "FIELD-1")
        self.assertFalse(executor.execute("commit_update")["ok"])
        self.assertEqual(connector.writes, [])
        reconnected = VoiceToolExecutor(executor.workflow, [])
        self.assertEqual(reconnected.state_payload()["language"], "ml")
        self.assertTrue(reconnected.execute("read_back")["ok"])
        reconnected.observe_final_transcript("അതെ")
        self.assertTrue(reconnected.execute("commit_update")["ok"])

    def test_invalid_language_does_not_change_visit(self):
        executor, _ = ready_executor()
        original = executor.state_payload()
        self.assertFalse(executor.execute("set_language", {"language": "invalid"})["ok"])
        self.assertEqual(executor.state_payload(), original)

    def test_commit_requires_observed_real_transcript(self):
        executor, connector = ready_executor()

        response = executor.execute("commit_update")

        self.assertFalse(response["ok"])
        self.assertEqual(response["code"], "approvalRequired")
        self.assertEqual(connector.writes, [])

    def test_clear_observed_approval_allows_one_write(self):
        executor, connector = ready_executor()

        executor.observe_final_transcript("ಹೌದು ಮಾಡಿ")
        response = executor.execute("commit_update")

        self.assertTrue(response["ok"])
        self.assertEqual(len(connector.writes), 1)
        self.assertEqual(connector.writes[0][1].approval_quote, "ಹೌದು ಮಾಡಿ")

    def test_refusal_blocks_write_and_requires_new_readback(self):
        executor, connector = ready_executor()

        executor.observe_final_transcript("beda, not yet")
        response = executor.execute("commit_update")

        self.assertFalse(response["ok"])
        self.assertEqual(connector.writes, [])
        self.assertIs(executor.workflow.session.state, VisitState.COLLECTING)

    def test_restart_discards_in_memory_visit(self):
        executor, _ = ready_executor()
        executor.execute("restart_visit")
        self.assertEqual(executor.state_payload()["state"], "IDLE")
        self.assertIsNone(executor.state_payload()["draft"])


if __name__ == "__main__":
    unittest.main()
