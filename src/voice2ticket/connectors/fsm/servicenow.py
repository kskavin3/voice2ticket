"""ServiceNow FSM work orders and work-note journal entries via the Table API."""

import re

from voice2ticket.connectors.base import WorkOrder
from .common import FsmConnector, pages, segment


class ServiceNow(FsmConnector):
    name = "ServiceNow FSM"
    number_field = "number"
    notes_newest_first = True
    closed_statuses = {"closed complete", "closed incomplete", "closed cancelled", "canceled", "cancelled", "closed"}
    table = "/api/now/table/wm_order"
    fields = "sys_id,number,short_description,description,state,location,asset,assigned_to,priority,active"

    def rows(self, table, fields, query):
        for page in pages():
            result = self.client.request("GET", table, params={
                "sysparm_display_value": "true", "sysparm_exclude_reference_link": "true", "sysparm_fields": fields,
                "sysparm_query": query, "sysparm_limit": 100, "sysparm_offset": (page - 1) * 100,
            })["result"]
            yield from result
            if len(result) < 100:
                return

    def records(self, number=None):
        condition = f"numberENDSWITH{int(number)}^" if number else ""
        yield from self.rows(self.table, self.fields, condition + "ORDERBYDESCsys_created_on^ORDERBYsys_id")

    def order(self, record):
        status = record.get("state", "")
        if str(record.get("active")).lower() == "false":
            status = "Closed"
        return WorkOrder(record["sys_id"], f'{record["number"]} · {record["short_description"]}', status,
                         site=record.get("location"), asset=record.get("asset"),
                         description=record.get("description") or "", assignee=record.get("assigned_to"),
                         priority=record.get("priority"))

    def get(self, key):
        raw = self.client.request("GET", self.table + "/" + segment(key), params={
            "sysparm_display_value": "true", "sysparm_exclude_reference_link": "true", "sysparm_fields": self.fields})
        return self.order(raw["result"])

    def notes(self, key):
        if not re.fullmatch("[0-9a-fA-F]{32}", key):
            raise ValueError("Invalid ServiceNow sys_id.")
        for row in self.rows("/api/now/table/sys_journal_field", "sys_id,sys_created_on,value",
                             f"element_id={key}^element=work_notes^ORDERBYDESCsys_created_on^ORDERBYsys_id"):
            yield {"id": row["sys_id"], "created": row.get("sys_created_on"), "body": row["value"]}

    def add_note(self, key, text):
        self.client.request("PATCH", self.table + "/" + segment(key), body={"work_notes": text})

    def create(self, fields, title, details):
        row = self.client.request("POST", self.table, body={
            **fields, "short_description": title, "description": details})
        return row["result"]["sys_id"]
