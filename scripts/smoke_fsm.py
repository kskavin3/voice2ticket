"""Read-only check against configured FSM tenants. Does not stage or write a report."""

import argparse
import os

from voice2ticket.connectors.fsm.router import load_router
from voice2ticket.connectors.fsm.jobber import Jobber


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=os.getenv("VOICE2TICKET_FSM_CONFIG"))
    parser.add_argument("--number", required=True, help="Known open job number")
    args = parser.parse_args()
    if not args.config:
        parser.error("provide --config or VOICE2TICKET_FSM_CONFIG")
    connector = load_router(args.config)
    matches = connector.search(work_order_number=args.number)
    if not matches:
        raise SystemExit("No open job matched.")
    for match in matches:
        order = connector.get(match.key)
        history = connector.recent_comments(order.key)
        _, source, native_key = connector.route(order.key)
        if isinstance(source, Jobber):
            source.check_note_schema(native_key)
        print(f"{order.key}  {order.status}  {len(history['comments'])} visible notes loaded")


if __name__ == "__main__":
    main()
