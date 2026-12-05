import unittest
from dataclasses import dataclass, field

from voice2ticket.connectors.base import WorkOrder, WorkOrderUpdate
from voice2ticket.session import ApprovalRequiredError, VisitState
from voice2ticket.workflow import VisitWorkflow


@dataclass
class FakeConnector:
    writes: list[tuple[str, WorkOrderUpdate]] = field(default_factory=list)

    def search(self, site=None, asset=None, symptom=None):
        return [WorkOrder("FIELD-1", "Test order", "To Do", site, asset)]

    def get(self, key):
        return WorkOrder(key, "Test order", "To Do")

    def available_transitions(self, key):
        return ["Done"]

    def apply_update(self, key, update):
        self.writes.append((key, update))
        return WorkOrder(key, "Test order", "Done")


def ready_workflow() -> tuple[VisitWorkflow, FakeConnector]:
    connector = FakeConnector()
    workflow = VisitWorkflow(connector)
    workflow.select_work_order("FIELD-1")
    workflow.stage_update(
        work_done="Replaced capacitor",
        parts_used="1 capacitor",
        hours=3,
        outcome="resolved",
    )
    workflow.read_back()
    return workflow, connector


class VisitWorkflowTests(unittest.TestCase):
    def test_clear_approval_is_the_only_path_to_connector_write(self) -> None:
        workflow, connector = ready_workflow()

        result = workflow.commit_update("sari maadi")

        self.assertEqual(result.status, "Done")
        self.assertEqual(len(connector.writes), 1)
        self.assertEqual(connector.writes[0][1].approval_quote, "sari maadi")
        self.assertIs(workflow.session.state, VisitState.COMMITTED)

    def test_rejected_approval_never_calls_connector(self) -> None:
        workflow, connector = ready_workflow()

        with self.assertRaises(ApprovalRequiredError):
            workflow.commit_update("beda, not yet")

        self.assertEqual(connector.writes, [])


if __name__ == "__main__":
    unittest.main()
