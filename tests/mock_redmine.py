"""Minimal fake Redmine for the smoke test. Records every request for assertions."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

API_KEY = "test-key"


@dataclass
class Recorded:
    method: str
    path: str
    query: dict[str, list[str]]
    body: Any


def _named(id_: int, name: str) -> dict[str, Any]:
    return {"id": id_, "name": name}


def _issue(id_: int, subject: str) -> dict[str, Any]:
    return {
        "id": id_,
        "project": _named(1, "Tripool"),
        "tracker": _named(1, "Bug"),
        "status": _named(1, "New"),
        "priority": _named(2, "Normal"),
        "author": _named(5, "Jimmy Dev"),
        "assigned_to": _named(5, "Jimmy Dev"),
        "subject": subject,
        "description": "Steps to reproduce…",
        "done_ratio": 0,
        "created_on": "2026-12-01T08:00:00Z",
        "updated_on": "2026-12-10T09:30:00Z",
    }


def _route(rec: Recorded) -> tuple[int, Any]:
    route = f"{rec.method} {rec.path}"
    if route == "GET /users/current.json":
        return 200, {"user": {"id": 5, "login": "jimmy", "firstname": "Jimmy", "lastname": "Dev"}}
    if route == "GET /issues.json":
        return 200, {"issues": [_issue(101, "登入頁 crash on iOS"), _issue(100, "Fix payment rounding")], "total_count": 30}
    if route == "GET /issues/101.json":
        issue = _issue(101, "登入頁 crash on iOS")
        issue["journals"] = [
            {"id": 1, "user": _named(5, "Jimmy Dev"), "notes": "Reproduced on 17.2", "created_on": "2026-12-02T00:00:00Z", "details": []}
        ]
        issue["allowed_statuses"] = [_named(1, "New"), _named(2, "In Progress"), {**_named(5, "Closed"), "is_closed": True}]
        return 200, {"issue": issue}
    if route == "POST /issues.json":
        return 201, {"issue": _issue(102, rec.body["issue"]["subject"])}
    if route == "PUT /issues/101.json":
        return 204, None
    if route == "GET /issue_statuses.json":
        return 200, {"issue_statuses": [{**_named(1, "New"), "is_closed": False}, {**_named(2, "In Progress"), "is_closed": False}]}
    if route == "GET /trackers.json":
        return 200, {"trackers": [_named(1, "Bug"), _named(2, "Feature")]}
    if route == "GET /enumerations/time_entry_activities.json":
        return 200, {"time_entry_activities": [{**_named(9, "Development"), "is_default": True}]}
    if route == "GET /projects.json":
        return 200, {
            "projects": [
                {"id": 1, "name": "Tripool", "identifier": "tripool"},
                {"id": 2, "name": "Admin", "identifier": "tripool-admin"},
                {"id": 3, "name": "Website", "identifier": "web"},
            ],
            "total_count": 3,
        }
    if route == "POST /time_entries.json":
        te = rec.body["time_entry"]
        if "issue_id" not in te and "project_id" not in te:
            return 422, {"errors": ["Project cannot be blank"]}
        return 201, {
            "time_entry": {
                "id": 77,
                "project": _named(1, "Tripool"),
                "issue": {"id": te.get("issue_id")},
                "user": _named(5, "Jimmy Dev"),
                "activity": _named(9, "Development"),
                "hours": te["hours"],
                "comments": te.get("comments", ""),
                "spent_on": te.get("spent_on", "2026-12-17"),
            }
        }
    return 404, None


class MockRedmine:
    def __init__(self) -> None:
        self.requests: list[Recorded] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _handle(self) -> None:
                url = urlparse(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                rec = Recorded(self.command, url.path, parse_qs(url.query), json.loads(raw) if raw else None)
                outer.requests.append(rec)
                status, data = (401, None) if self.headers.get("X-Redmine-API-Key") != API_KEY else _route(rec)
                body = json.dumps(data).encode() if data is not None else b""
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = do_PUT = do_DELETE = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def last(self, method: str, path: str) -> Recorded:
        return next(r for r in reversed(self.requests) if r.method == method and r.path == path)

    def close(self) -> None:
        self.server.shutdown()
