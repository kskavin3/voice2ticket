"""ServiceTitan Job Planning and Management v2."""

from voice2ticket.connectors.base import WorkOrder
from .common import FsmConnector, pages, segment


class ServiceTitan(FsmConnector):
    name = "ServiceTitan"
    number_field = "jobNumber"
    closed_statuses = {"completed", "canceled", "cancelled"}

    def rows(self, path, params):
        for page in pages():
            result = self.client.request("GET", path, params={**params, "page": page, "pageSize": 100})
            yield from result["data"]
            if not result["hasMore"]:
                return

    def records(self, number=None):
        yield from self.rows("jobs", {"number": number} if number else {})

    def order(self, row):
        location = str(row.get("locationId") or "")
        site = next((label for label, profile in self.sites.items()
                     if str(profile.get("locationId")) == location), location)
        summary = row.get("summary") or ""
        return WorkOrder(str(row["id"]), f'{row["jobNumber"]} · {summary}', row["jobStatus"],
                         site=site, description=summary, priority=row.get("priority"))

    def get(self, key):
        return self.order(self.client.request("GET", "jobs/" + segment(key)))

    def notes(self, key):
        for row in self.rows(f"jobs/{segment(key)}/notes", {}):
            yield {"created": row["createdOn"], "body": row["text"]}

    def add_note(self, key, text):
        self.client.request("POST", f"jobs/{segment(key)}/notes", body={"text": text, "pinToTop": False})

    def create(self, fields, title, details):
        return self.client.request("POST", "jobs", body={**fields, "summary": title + "\n" + details})["id"]
