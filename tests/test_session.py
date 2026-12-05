import unittest

from voice2ticket.session import (
    ApprovalRequiredError,
    IncompleteDraftError,
    VisitSession,
    VisitState,
)


def complete_session() -> VisitSession:
    session = VisitSession()
    session.match_ticket("FIELD-1")
    session.stage_update(
        work_done="Replaced the capacitor",
        parts_used="1 capacitor",
        hours=2,
        outcome="resolved",
    )
    return session


class VisitSessionTests(unittest.TestCase):
    def test_happy_path_requires_readback_then_next_turn_approval(self) -> None:
        session = complete_session()
        session.read_back()
        session.accept_approval_turn("ಹೌದು ಮಾಡಿ")
        session.assert_commit_allowed()
        session.mark_committed()

        self.assertIs(session.state, VisitState.COMMITTED)
        self.assertEqual(session.approval_quote, "ಹೌದು ಮಾಡಿ")

    def test_incomplete_draft_cannot_be_read_back(self) -> None:
        session = VisitSession()
        session.match_ticket("FIELD-2")
        session.stage_update(work_done="Inspected the pump")

        with self.assertRaises(IncompleteDraftError):
            session.read_back()

    def test_refusal_consumes_approval_turn_and_requires_new_readback(self) -> None:
        session = complete_session()
        session.read_back()

        with self.assertRaises(ApprovalRequiredError):
            session.accept_approval_turn("wait, not yet")

        self.assertIs(session.state, VisitState.COLLECTING)
        with self.assertRaises(ApprovalRequiredError):
            session.accept_approval_turn("yes")

    def test_correction_after_readback_invalidates_prior_approval(self) -> None:
        session = complete_session()
        session.read_back()
        session.accept_approval_turn("yes")
        session.stage_update(hours=3)

        with self.assertRaises(ApprovalRequiredError):
            session.assert_commit_allowed()
        self.assertIs(session.state, VisitState.COLLECTING)

    def test_followup_details_are_required_for_followup_outcome(self) -> None:
        session = VisitSession()
        session.match_ticket("FIELD-3")
        missing = session.stage_update(
            work_done="Refilled refrigerant",
            parts_used="none",
            hours=1.5,
            outcome="needs_followup",
        )

        self.assertEqual(missing, ["followup"])


if __name__ == "__main__":
    unittest.main()
