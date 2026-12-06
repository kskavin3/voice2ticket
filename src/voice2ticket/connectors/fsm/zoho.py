"""Zoho FSM Work_Orders and related Notes."""

from voice2ticket.connectors.base import WorkOrder
from .common import FsmConnector, ProviderError, WriteRejected, pages, segment


class Zoho(FsmConnector):
    name = "Zoho FSM"
    number_field = "Name"
    closed_statuses = {"completed", "closed", "cancelled", "canceled", "terminated"}

    def rows(self, path, params=None):
        for page in pages():
            result = self.client.request("GET", path, params={**(params or {}), "page": page, "per_page": 100})
            if result is None:  # 204 when there are no matching records
                return
            if "data" not in result:
                raise ProviderError("Zoho did not return a record list.")
            yield from result["data"]
            if not result.get("info", {}).get("more_records", len(result["data"]) == 100):
                return

    def records(self, number=None):
        if number:
            yield from self.rows("Work_Orders/search", {"api_name": "Name", "value": str(int(number)),
                                                       "comparator": "contains"})
        else:
            yield from self.rows("Work_Orders")

    def order(self, row):
        addr = row.get("Service_Address") or {}
        return WorkOrder(str(row["id"]), f'{row["Name"]} · {row.get("Summary") or ""}', row["Status"],
                         site=" ".join(filter(None, [addr.get("Service_Street_1"), addr.get("Service_City")])),
                         asset=(row.get("Asset") or {}).get("name"), priority=row.get("Priority"),
                         description=row.get("Description") or "")

    def get(self, key):
        data = self.client.request("GET", "Work_Orders/" + segment(key))
        if not data or not data.get("data"):
            raise ProviderError("Zoho work order unavailable.")
        return self.order(data["data"][0])

    def notes(self, key):
        for row in self.rows(f"Work_Orders/{segment(key)}/Notes"):
            yield {"id": str(row["id"]), "created": row.get("Created_Time"),
                   "body": row.get("Note_Content") or ""}

    def add_note(self, key, text):
        result = self.client.request("POST", f"Work_Orders/{segment(key)}/Notes",
                                     body={"data": [{"Note_Title": "Visit report", "Note_Content": text}]})
        if result["data"][0]["status"] != "success":
            raise WriteRejected("Zoho rejected the visit note.")

    def create(self, fields, title, details):
        result = self.client.request("POST", "Work_Orders", body={"data": [
            {**fields, "Summary": title, "Description": details}]})
        if result.get("result") == "error" or result.get("status") == "error":
            raise WriteRejected("Zoho rejected the work order. Check the site's required fields.")
        return result["data"]["Work_Orders"][0]["id"]
