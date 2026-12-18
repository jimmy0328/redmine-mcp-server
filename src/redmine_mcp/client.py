"""Thin async client for the Redmine REST API (JSON format).

Docs: https://www.redmine.org/projects/redmine/wiki/Rest_api
"""

from __future__ import annotations

import os
from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError


class Config:
    def __init__(self) -> None:
        self.url = os.environ.get("REDMINE_URL", "").rstrip("/")
        self.api_key = os.environ.get("REDMINE_API_KEY", "")
        self.timeout = float(os.environ.get("REDMINE_TIMEOUT_MS", "30000")) / 1000
        status = os.environ.get("REDMINE_IN_PROGRESS_STATUS_ID")
        self.in_progress_status_id = int(status) if status else None
        self.branch_base = os.environ.get("REDMINE_BRANCH_BASE", "develop")
        # REDMINE_CA_BUNDLE: CA file for a self-signed certificate; REDMINE_VERIFY_SSL=false disables checks
        self.verify: bool | str = os.environ.get("REDMINE_CA_BUNDLE") or (
            os.environ.get("REDMINE_VERIFY_SSL", "true").lower() not in ("0", "false", "no")
        )

    def missing(self) -> list[str]:
        return [name for name, value in (("REDMINE_URL", self.url), ("REDMINE_API_KEY", self.api_key)) if not value]


config = Config()
_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            base_url=config.url,
            headers={"X-Redmine-API-Key": config.api_key, "Accept": "application/json"},
            timeout=config.timeout,
            verify=config.verify,
        )
    return _client


def _error_message(status: int, path: str, detail: str) -> str:
    if status == 401:
        return (
            "Redmine rejected the API key. Check REDMINE_API_KEY and that 'Enable REST web service' is on "
            "(Administration → Settings → API)."
        )
    if status == 403:
        return f"Permission denied for {path}: this Redmine user lacks the required role/permission in that project."
    if status == 404:
        return (
            f"Not found: {path}. Check the ID or project identifier "
            "(redmine_list_projects / redmine_list_issues return valid ones)."
        )
    if status == 422:
        return (
            f"Redmine validation failed: {detail or 'unknown error'}. "
            "Use redmine_get_reference_data to look up valid tracker/status/priority/activity IDs."
        )
    return f"Redmine returned HTTP {status} for {path}" + (f": {detail}" if detail else ".")


async def request(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json: Any = None,
) -> dict[str, Any]:
    """Calls Redmine and returns the parsed JSON body ({} for 204). Raises ToolError with a recoverable message."""
    query = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    try:
        response = await _http().request(method, path, params=query, json=json)
    except httpx.TimeoutException as exc:
        raise ToolError(f"Redmine did not respond within {config.timeout:g}s ({config.url}). Check the server or VPN, then retry.") from exc
    except httpx.HTTPError as exc:
        raise ToolError(
            f"Could not reach Redmine at {config.url}: {exc}. Check REDMINE_URL "
            "(for a self-signed certificate set REDMINE_CA_BUNDLE)."
        ) from exc

    if response.is_error:
        try:
            detail = "; ".join(response.json().get("errors", []))
        except ValueError:
            detail = response.text[:200]
        raise ToolError(_error_message(response.status_code, path, detail))

    # PUT/DELETE answer 204 (or 200 with an empty body)
    return response.json() if response.content.strip() else {}


_current_user: dict[str, Any] | None = None


async def current_user() -> dict[str, Any]:
    global _current_user
    if _current_user is None:
        _current_user = (await request("GET", "/users/current.json"))["user"]
    return _current_user


async def resolve_user(value: int | str | None) -> int | None:
    """Turns 'me' into the API key owner's numeric ID; passes IDs through."""
    if value == "me":
        return (await current_user())["id"]
    return value  # type: ignore[return-value]


async def get_issue(issue_id: int, include: list[str]) -> dict[str, Any]:
    data = await request("GET", f"/issues/{issue_id}.json", params={"include": ",".join(include) or None})
    return data["issue"]


async def issue_statuses() -> list[dict[str, Any]]:
    return (await request("GET", "/issue_statuses.json"))["issue_statuses"]
