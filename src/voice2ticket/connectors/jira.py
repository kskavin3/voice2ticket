"""Minimal Jira Cloud REST API v3 connector."""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from voice2ticket.connectors.base import CreationRejected, WorkOrder, WorkOrderUpdate, numbered_title


class JiraError(RuntimeError):
    """Raised for Jira transport and API errors."""


class ProjectNotVisible(JiraError):
    """The service account cannot browse the configured project."""


def _description(node: Any) -> str:
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return ""
    kind = node.get("type")
    if kind == "text":
        return node.get("text", "")
    if kind == "hardBreak":
        return "\n"
    separator = "" if kind in {"paragraph", "heading"} else "\n"
    return separator.join(_description(child) for child in node.get("content", []))


class HttpTransport(Protocol):
    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
    ) -> tuple[int, Any]: ...


class UrllibTransport:
    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
    ) -> tuple[int, Any]:
        request = Request(url, data=body, headers=headers, method=method)
        try:
            with urlopen(request, timeout=20) as response:  # noqa: S310
                payload = response.read()
                data = json.loads(payload) if payload else None
                return response.status, data
        except HTTPError as error:
            payload = error.read()
            try:
                details = json.loads(payload) if payload else None
            except json.JSONDecodeError:
                details = payload.decode("utf-8", errors="replace")
            return error.code, details
        except URLError as error:
            raise JiraError(f"Could not reach Jira: {error.reason}") from error


def _adf_document(text: str) -> dict[str, Any]:
    paragraphs = []
    for line in text.splitlines():
        content = [{"type": "text", "text": line}] if line else []
        paragraphs.append({"type": "paragraph", "content": content})
    return {"type": "doc", "version": 1, "content": paragraphs}


def _jql_text(value: str) -> str:
    """Quote user-originated text for use in a JQL text-search literal."""

    return value.replace("\\", "\\\\").replace('"', '\\"').strip()


def _slug(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return normalized[:80]


def _label_value(labels: list[str], prefix: str) -> str | None:
    label_prefix = f"{prefix}_"
    for label in labels:
        if label.startswith(label_prefix):
            return label.removeprefix(label_prefix).replace("-", " ")
    return None


@dataclass(slots=True)
class JiraConnector:
    base_url: str
    email: str
    api_token: str
    project_key: str = "FIELD"
    transport: HttpTransport | None = None

    def __post_init__(self) -> None:
        self.base_url = self.base_url.rstrip("/")
        if not self.base_url.startswith("https://"):
            raise ValueError("JIRA_BASE_URL must use HTTPS.")
        if not self.email or not self.api_token:
            raise ValueError("Jira email and API token are required.")
        if self.transport is None:
            self.transport = UrllibTransport()

    @property
    def _headers(self) -> dict[str, str]:
        if (self.base_url.startswith("https://api.atlassian.com/ex/jira/")
                and self.email.casefold().endswith("@serviceaccount.atlassian.com")):
            authorization = f"Bearer {self.api_token}"
        else:
            credentials = base64.b64encode(
                f"{self.email}:{self.api_token}".encode("utf-8")
            ).decode("ascii")
            authorization = f"Basic {credentials}"
        return {
            "Accept": "application/json",
            "Authorization": authorization,
            "Content-Type": "application/json",
            "User-Agent": "Voice2Ticket/0.1",
        }

    def _request(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, str | int] | None = None,
        payload: dict[str, Any] | None = None,
        expected: tuple[int, ...] = (200,),
    ) -> Any:
        url = f"{self.base_url}{path}"
        if query:
            url = f"{url}?{urlencode(query)}"
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        assert self.transport is not None
        status, data = self.transport.request(method, url, self._headers, body)
        if status not in expected:
            message = data
            if isinstance(data, dict):
                message = data.get("errorMessages") or data.get("errors") or data
            detail = f"Jira {method} {path} failed with HTTP {status}: {message}"
            if method == "POST" and path == "/rest/api/3/issue" and status in (400, 401, 403, 404, 422, 429):
                raise CreationRejected(detail)
            raise JiraError(detail)
        return data

    def search(
        self,
        site: str | None = None,
        asset: str | None = None,
        symptom: str | None = None,
        work_order_number: str | None = None,
    ) -> list[WorkOrder]:
        terms = [term for term in (asset, symptom) if term and term.strip()]
        filters = [f'project = "{_jql_text(self.project_key)}"', "statusCategory != Done"]
        if site and site.strip():
            term = _jql_text(site)
            filters.append(f'(summary ~ "{term}" OR description ~ "{term}")')
        filters.extend(f'summary ~ "{_jql_text(term)}"' for term in terms)
        title_pattern = numbered_title(work_order_number) if work_order_number is not None else None
        if title_pattern:
            filters.append(f'summary ~ "{work_order_number}"')
        jql = " AND ".join(filters) + " ORDER BY updated DESC"
        query = {"jql": jql, "maxResults": 50 if title_pattern else 3,
                 "fields": "summary,status,labels,description,assignee,priority"}
        matches = []
        while True:
            data = self._request("GET", "/rest/api/3/search/jql", query=query)
            for issue in data.get("issues", []):
                order = self._work_order(issue)
                if title_pattern is None or title_pattern.search(order.summary):
                    matches.append(order)
                    if len(matches) == 3:
                        return matches
            page = data.get("nextPageToken")
            if not title_pattern or not page or data.get("isLast"):
                break
            query["nextPageToken"] = page
        if not matches:
            permissions = self._request("GET", "/rest/api/3/mypermissions", query={
                "projectKey": self.project_key, "permissions": "BROWSE_PROJECTS",
            })
            if permissions.get("permissions", {}).get("BROWSE_PROJECTS", {}).get("havePermission") is False:
                raise ProjectNotVisible(f"The configured Jira account cannot browse project {self.project_key}.")
        return matches

    def get(self, key: str) -> WorkOrder:
        data = self._request(
            "GET",
            f"/rest/api/3/issue/{key}",
            query={"fields": "summary,status,labels,description,assignee,priority"},
        )
        return self._work_order(data)

    def recent_comments(self, key: str) -> dict:
        path = f"/rest/api/3/issue/{key}"
        fields = self._request("GET", path, query={"fields": "comment"})["fields"]
        page = fields.get("comment")
        if page is None or len(page["comments"]) < page["total"]:
            page = self._request("GET", path + "/comment", query={"orderBy": "-created", "maxResults": 20})
        items = sorted(page["comments"], key=lambda item: item.get("created", ""), reverse=True)
        comments = []
        for item in items[:20]:
            body = _description(item["body"]).strip()
            comments.append({"id": item["id"], "created": item.get("created"),
                             "body": body[:3000], "truncated": len(body) > 3000})
        return {"comments": comments, "total": page["total"]}

    def available_transitions(self, key: str) -> list[str]:
        data = self._request("GET", f"/rest/api/3/issue/{key}/transitions")
        return [transition["name"] for transition in data.get("transitions", [])]

    def seeded_summaries(self) -> set[str]:
        data = self._request(
            "GET",
            "/rest/api/3/search/jql",
            query={
                "jql": (
                    f'project = "{_jql_text(self.project_key)}" '
                    'AND labels = "voice2ticket_seed"'
                ),
                "maxResults": 100,
                "fields": "summary",
            },
        )
        return {
            issue.get("fields", {}).get("summary", "")
            for issue in data.get("issues", [])
        }

    def apply_update(self, key: str, update: WorkOrderUpdate) -> WorkOrder:
        target_status = "Done" if update.outcome == "resolved" else "In Progress"
        path = f"/rest/api/3/issue/{key}"
        marker = f"voice2ticket.visit.{update.operation_id}"
        issue = self._request("GET", path, query={
            "fields": "summary,status,labels", "properties": marker,
        })
        order = self._work_order(issue)
        progress = issue.get("properties", {}).get(marker)
        if progress == "complete":
            return order
        needs_transition = order.status.casefold() != target_status.casefold()
        transition = self._transition_id(key, target_status) if needs_transition else None
        complete = [{"key": marker, "value": "complete"}]
        if progress != "reported":
            edits = {"comment": [{"add": {"body": _adf_document(self._visit_report(update))}}]}
            if "voice2ticket" not in order.labels:
                edits["labels"] = [{"add": "voice2ticket"}]
            self._request("PUT", path, payload={
                "update": edits,
                "properties": [{"key": marker, "value": "reported"}] if transition else complete,
            }, expected=(204,))
        if transition:
            self._request("POST", f"{path}/transitions", payload={
                "transition": {"id": transition}, "properties": complete,
            }, expected=(204,))
        elif progress == "reported":
            self._request("PUT", path, payload={"properties": complete}, expected=(204,))
        return self.get(key)

    def find_created_order(self, operation_id):
        data = self._request("GET", "/rest/api/3/search/jql", query={
            "jql": f'project = "{_jql_text(self.project_key)}" AND labels = "v2t-{_jql_text(operation_id)}"',
            "maxResults": 1, "fields": "summary,status,labels,description",
        })
        return self._work_order(data["issues"][0]) if data["issues"] else None

    def create_visit_order(self, operation_id, summary, site, description):
        body = f"Site: {site}"
        if description:
            body += f"\n{description}"
        result = self._request("POST", "/rest/api/3/issue", payload={"fields": {
            "project": {"key": self.project_key}, "issuetype": {"name": "Task"},
            "summary": summary, "description": _adf_document(body),
            "labels": ["voice2ticket", f"v2t-{operation_id}"],
        }}, expected=(201,))
        return self.get(result["key"])

    def create_work_order(
        self,
        *,
        summary: str,
        site: str,
        asset: str,
        description: str,
    ) -> str:
        data = self._request(
            "POST",
            "/rest/api/3/issue",
            payload={
                "fields": {
                    "project": {"key": self.project_key},
                    "issuetype": {"name": "Task"},
                    "summary": summary,
                    "description": _adf_document(description),
                    "labels": [
                        "voice2ticket_seed",
                        f"site_{_slug(site)}",
                        f"asset_{_slug(asset)}",
                    ],
                }
            },
            expected=(201,),
        )
        return data["key"]

    def _transition_id(self, key: str, target_status: str) -> str:
        data = self._request("GET", f"/rest/api/3/issue/{key}/transitions")
        transition = next(
            (
                item
                for item in data.get("transitions", [])
                if item.get("name", "").casefold() == target_status.casefold()
                or item.get("to", {}).get("name", "").casefold()
                == target_status.casefold()
            ),
            None,
        )
        if transition is None:
            available = [item.get("name", "") for item in data.get("transitions", [])]
            raise JiraError(
                f"No transition to {target_status!r} for {key}. Available: {available}"
            )
        return transition["id"]

    @staticmethod
    def _work_order(issue: dict[str, Any]) -> WorkOrder:
        fields = issue.get("fields", {})
        labels = fields.get("labels") or []
        return WorkOrder(
            key=issue["key"],
            summary=fields.get("summary", ""),
            status=fields.get("status", {}).get("name", "Unknown"),
            site=_label_value(labels, "site"),
            asset=_label_value(labels, "asset"),
            labels=tuple(labels),
            description=_description(fields.get("description")).strip(),
            assignee=(fields.get("assignee") or {}).get("displayName"),
            priority=(fields.get("priority") or {}).get("name"),
        )

    @staticmethod
    def _visit_report(update: WorkOrderUpdate) -> str:
        lines = [
            "Voice2Ticket visit report",
            f"Work done: {update.work_done}",
            f"Parts used: {update.parts_used}",
            f"Hours: {update.hours:g}",
            f"Outcome: {update.outcome.replace('_', ' ')}",
        ]
        if update.followup:
            lines.append(f"Follow-up: {update.followup}")
        if update.approval_quote:
            lines.append(f'Spoken approval: "{update.approval_quote}"')
        return "\n".join(lines)

