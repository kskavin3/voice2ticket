"""Create fictional FIELD work orders for the Voice2Ticket demo."""

from __future__ import annotations

from dotenv import load_dotenv

from voice2ticket.config import JiraSettings
from voice2ticket.connectors.jira import JiraConnector


WORK_ORDERS = [
    ("Mylapore", "AC compressor", "Compressor is not starting"),
    ("Indiranagar", "Water pump", "Pump trips after five minutes"),
    ("T Nagar", "Diesel generator", "Generator battery is not charging"),
    ("Whitefield", "Passenger lift", "Lift door closes slowly"),
    ("Adyar", "CCTV camera", "Camera feed flickers at night"),
    ("Koramangala", "Split AC", "Indoor unit is leaking water"),
    ("Anna Nagar", "Sump pump", "Motor makes a grinding noise"),
    ("Jayanagar", "Backup generator", "Generator does not auto-start"),
    ("Velachery", "Freight lift", "Floor sensor is misaligned"),
    ("Hebbal", "CCTV recorder", "Two channels show no signal"),
    ("Guindy", "Chiller", "Outlet temperature is too high"),
    ("Electronic City", "Fire pump", "Pressure drops during testing"),
]


def main() -> None:
    load_dotenv()
    settings = JiraSettings.from_environment()
    connector = JiraConnector(
        base_url=settings.base_url,
        email=settings.email,
        api_token=settings.api_token,
        project_key=settings.project_key,
    )
    existing = connector.seeded_summaries()
    for site, asset, symptom in WORK_ORDERS:
        summary = f"{site}: {asset} - {symptom}"
        if summary in existing:
            print(f"skip {summary}")
            continue
        key = connector.create_work_order(
            summary=summary,
            site=site,
            asset=asset,
            description=(
                "Synthetic work order for the Voice2Ticket hackathon demo. "
                "It contains no customer or employer data."
            ),
        )
        print(f"created {key}: {summary}")


if __name__ == "__main__":
    main()

