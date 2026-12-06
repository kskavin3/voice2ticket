"""Salesforce Field Service WorkOrder and Chatter text posts."""

import re

from voice2ticket.connectors.base import WorkOrder
from .common import FsmConnector, ProviderError, pages, segment


class Salesforce(FsmConnector):
    name = "Salesforce Field Service"
    number_field = "WorkOrderNumber"
    notes_newest_first = True
    closed_statuses = {"closed", "completed", "canceled", "cancelled", "cannot complete", "cannotcomplete"}
    fields = "Id,WorkOrderNumber,Subject,Description,Status,StatusCategory,Street,City,Asset.Name,Priority"

    def query(self, statement):
        path, params = "query", {"q": statement}
        for _ in pages():
            result = self.client.request("GET", path, params=params)
            yield from result["records"]
            if result["done"]:
                return
            locator = result["nextRecordsUrl"].rsplit("/", 1)[-1]
            path, params = "query/" + segment(locator), None

    def records(self, number=None):
        condition = f" WHERE WorkOrderNumber LIKE '%{int(number)}'" if number else ""
        yield from self.query(f"SELECT {self.fields} FROM WorkOrder{condition} ORDER BY CreatedDate DESC,Id")

    def order(self, record):
        return WorkOrder(record["Id"], f'{record["WorkOrderNumber"]} · {record.get("Subject") or ""}',
                         record.get("StatusCategory") or record["Status"],
                         site=" ".join(filter(None, [record.get("Street"), record.get("City")])) or None,
                         asset=(record.get("Asset") or {}).get("Name"),
                         description=record.get("Description") or "", priority=record.get("Priority"))

    def get(self, key):
        self.check_id(key)
        rows = self.query(f"SELECT {self.fields} FROM WorkOrder WHERE Id='{key}' LIMIT 1")
        order = next(rows, None)
        if order is None:
            raise ProviderError("Work order unavailable in this Salesforce organization.")
        return self.order(order)

    @staticmethod
    def check_id(key):
        if not re.fullmatch(r"[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?", key):
            raise ValueError("Invalid Salesforce record ID.")

    def notes(self, key):
        self.check_id(key)
        for row in self.query(f"SELECT Id,Body,CreatedDate FROM WorkOrderFeed WHERE ParentId='{key}' "
                              "AND Type='TextPost' ORDER BY CreatedDate DESC,Id"):
            yield {"id": row["Id"], "body": row.get("Body") or "", "created": row["CreatedDate"]}

    def add_note(self, key, text):
        self.check_id(key)
        self.client.request("POST", "sobjects/FeedItem", body={
            "ParentId": key, "Body": text, "Visibility": "InternalUsers"})

    def create(self, fields, title, details):
        return self.client.request("POST", "sobjects/WorkOrder", body={
            **fields, "Subject": title, "Description": details})["id"]
