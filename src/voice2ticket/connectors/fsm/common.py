"""Shared conventions for the optional field-service adapters."""

import json
import re
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from heapq import nlargest
from itertools import islice
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from voice2ticket.connectors.base import CreationRejected, WorkOrder, numbered_title


class ProviderError(RuntimeError):
    """A provider request failed or returned an unexpected response."""


class ProviderHTTPError(ProviderError):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


class WriteRejected(ProviderError):
    """The provider explicitly rejected the write."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class JsonClient:
    def __init__(self, base, headers):
        parsed = urlsplit(base)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("Configure an HTTPS provider URL without credentials, query or fragment.")
        self.base = base.rstrip("/")
        self.headers = headers
        self.opener = build_opener(_NoRedirect())

    def request(self, method, path, *, params=None, body=None, form=None):
        url = self.base + "/" + path.lstrip("/") if path else self.base
        if params:
            url += "?" + urlencode(params)
        payload = json.dumps(body).encode() if body is not None else None
        if form is not None:
            payload = urlencode(form).encode()
        request = Request(url, method=method, headers={"Accept": "application/json", **self.headers()},
                          data=payload)
        if body is not None:
            request.add_header("Content-Type", "application/json")
        elif form is not None:
            request.add_header("Content-Type", "application/x-www-form-urlencoded")
        try:
            with self.opener.open(request, timeout=15) as response:
                data = response.read()
        except HTTPError as exc:
            # Vendor errors can contain customer records and echoed credentials.
            raise ProviderHTTPError(exc.code, f"{urlsplit(url).hostname} returned HTTP {exc.code} for {method}.") from None
        except (URLError, OSError) as exc:
            raise ProviderError("Could not confirm the provider response.") from exc
        try:
            return json.loads(data) if data.strip() else None
        except ValueError as exc:
            raise ProviderError("The provider returned invalid JSON.") from exc


def segment(value):
    value = str(value)
    if not value or value in {".", ".."}:
        raise ValueError("Missing or invalid provider record ID.")
    return quote(value, safe="")


def marker(operation_id):
    return f"[Voice2Ticket:{operation_id}]"


def report(update):
    lines = [marker(update.operation_id), "Work done: " + update.work_done,
             "Parts used: " + update.parts_used, f"Hours: {update.hours:g}",
             "Outcome: " + update.outcome.replace("_", " ")]
    if update.followup:
        lines.append("Follow-up: " + update.followup)
    if update.approval_quote:
        lines.append("Spoken approval: " + update.approval_quote)
    return "\n".join(lines)


def pages():
    # Never silently report zero matches when an integration scan was incomplete.
    yield from range(1, 101)
    raise ProviderError("Provider pagination limit reached. Narrow the search or check the record in the provider.")


def note_time(note):
    try:
        date = datetime.fromisoformat(note.get("created"))
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)
    return date if date.tzinfo else date.replace(tzinfo=timezone.utc)


class FsmConnector(ABC):
    """Adapters normalize provider jobs, persist reports as notes and keep native job state."""
    number_field: str
    closed_statuses: set[str]
    name: str
    notes_newest_first = False

    def __init__(self, client, sites=None):
        self.client = client
        self.sites = {key.strip().casefold(): value for key, value in (sites or {}).items()}

    @abstractmethod
    def records(self, number=None):
        """Yield raw provider records, with pagination."""

    @abstractmethod
    def order(self, record) -> WorkOrder: ...

    @abstractmethod
    def get(self, key) -> WorkOrder: ...

    @abstractmethod
    def notes(self, key):
        """Yield visible notes with id, created and plain-text body."""

    @abstractmethod
    def add_note(self, key, text): ...

    @abstractmethod
    def create(self, fields, title, details):
        """Create a native record and return its provider ID."""

    def search(self, site=None, asset=None, symptom=None, work_order_number=None):
        clues = [term.strip().casefold() for term in (site, asset, symptom) if term and term.strip()]
        if work_order_number is not None:
            numbered_title(work_order_number)  # same digits-only contract as Jira
        matches = []
        for raw in self.records(work_order_number):
            order = self.order(raw)
            if order.status.casefold() in self.closed_statuses:
                continue
            if work_order_number is not None:
                number = re.search(r"([0-9]+)$", str(raw.get(self.number_field, "")))
                if not number or int(number[1]) != int(work_order_number):
                    continue
            haystack = " ".join(filter(None, [order.summary, order.description, order.site, order.asset])).casefold()
            if all(term in haystack for term in clues):
                matches.append(order)
                if len(matches) == 3:
                    break
        return matches

    def recent_comments(self, key):
        notes = self.notes(key)
        items = list(islice(notes, 21)) if self.notes_newest_first else nlargest(21, notes, key=note_time)
        comments = [{**item, "body": item["body"][:3000], "truncated": len(item["body"]) > 3000}
                    for item in items[:20]]
        return {"comments": comments, "total": len(items) if len(items) <= 20 else None,
                "has_more": len(items) > 20}

    def available_transitions(self, key):
        return []  # Report filing does not dispatch, invoice or close a native job.

    def create_visit_order(self, operation_id, summary, site, description=None):
        fields = self.sites.get(site.strip().casefold())
        if fields is None:
            raise CreationRejected(f"No {self.name} creation profile is configured for this site.")
        details = "\n".join(filter(None, [description, "Site: " + site, marker(operation_id)]))
        try:
            key = self.create(dict(fields), summary, details)
        except (WriteRejected, ProviderHTTPError) as exc:
            if isinstance(exc, WriteRejected) or exc.status in (400, 401, 403, 404, 422, 429):
                raise CreationRejected(str(exc)) from exc
            raise
        return self.get(str(key))

    def find_created_order(self, operation_id):
        for raw in self.records():
            order = self.order(raw)
            if marker(operation_id) in order.description:
                return order
        return None

    def find_report(self, key, operation_id):
        if any(marker(operation_id) in note["body"] for note in self.notes(key)):
            return self.get(key)
        return None

    def apply_update(self, key, update):
        try:
            self.add_note(key, report(update))
        except ProviderHTTPError as exc:
            if exc.status in (400, 401, 403, 404, 422, 429):
                raise WriteRejected(str(exc)) from exc
            raise
        return self.get(key)
