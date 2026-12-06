"""Simpro Premium company jobs and job notes."""

from html import escape, unescape
import re

from voice2ticket.connectors.base import WorkOrder
from .common import FsmConnector, ProviderHTTPError, pages, segment


def plain(value):
    value = re.sub(r"<(?:br\s*/?|/p|/div)>", "\n", value or "", flags=re.I)
    return unescape(re.sub(r"<[^>]+>", "", value)).strip()


class Simpro(FsmConnector):
    name = "Simpro"
    number_field = "ID"
    notes_newest_first = True
    closed_statuses = {"complete", "completed", "invoiced", "archived", "closed"}
    fields = "ID,Name,Description,Stage,Site,Customer,Status"

    def rows(self, path, columns, order):
        for page in pages():
            rows = self.client.request("GET", path, params={
                "page": page, "pageSize": 100, "columns": columns, "orderby": order})
            yield from rows
            if len(rows) < 100:
                return

    def records(self, number=None):
        if number is None:
            yield from self.rows("jobs/", self.fields, "-ID")
            return
        try:
            yield self.client.request("GET", f"jobs/{int(number)}")
        except ProviderHTTPError as exc:
            if exc.status != 404:
                raise

    def order(self, row):
        return WorkOrder(str(row["ID"]), f'{row["ID"]} · {row.get("Name") or ""}',
                         row.get("Stage") or (row.get("Status") or {}).get("Name") or "",
                         site=(row.get("Site") or {}).get("Name"), description=plain(row.get("Description")))

    def get(self, key):
        return self.order(self.client.request("GET", f"jobs/{segment(key)}"))

    def notes(self, key):
        for row in self.rows(f"jobs/{segment(key)}/notes/", "ID,Note,Subject,DateCreated", "-ID"):
            yield {"id": str(row["ID"]), "body": plain(row.get("Note")), "created": row.get("DateCreated")}

    def add_note(self, key, text):
        self.client.request("POST", f"jobs/{segment(key)}/notes/", body={
            "Subject": "Visit report", "Note": escape(text).replace("\n", "<br>")})

    def create(self, fields, title, details):
        return self.client.request("POST", "jobs/", body={
            **fields, "Name": title, "Description": escape(details).replace("\n", "<br>")})["ID"]
