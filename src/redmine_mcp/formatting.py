"""Markdown/JSON rendering shared by the tools."""

from __future__ import annotations

import json
from collections.abc import Callable
from enum import Enum
from typing import Any, TypeVar

from mcp.types import CallToolResult, TextContent

from .client import config

CHARACTER_LIMIT = 25_000
T = TypeVar("T")


class ResponseFormat(str, Enum):
    MARKDOWN = "markdown"
    JSON = "json"


def text_result(text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)])


def json_result(data: dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(data, ensure_ascii=False, indent=2))],
        structured_content=data,
    )


def issue_url(issue_id: int) -> str:
    return f"{config.url}/issues/{issue_id}"


def _date(value: str | None) -> str:
    return value.replace("T", " ") if value else "—"


def _name(ref: dict[str, Any] | None, fallback: str = "unassigned") -> str:
    return ref["name"] if ref else fallback


def format_issue_line(issue: dict[str, Any]) -> str:
    return (
        f"- **#{issue['id']}** [{issue['tracker']['name']}] {issue['subject']}\n"
        f"  {issue['project']['name']} · {issue['status']['name']} · {issue['priority']['name']} · "
        f"{_name(issue.get('assigned_to'))} · {issue.get('done_ratio', 0)}% · updated {_date(issue.get('updated_on'))}"
    )


def _format_journal(journal: dict[str, Any]) -> str:
    private = " (private)" if journal.get("private_notes") else ""
    lines = [f"### {journal['user']['name']} — {_date(journal.get('created_on'))}{private}"]
    for d in journal.get("details", []):
        lines.append(f"- {d['property']}.{d['name']}: {d.get('old_value') or '∅'} → {d.get('new_value') or '∅'}")
    if journal.get("notes"):
        lines += ["", journal["notes"]]
    return "\n".join(lines)


def format_issue(issue: dict[str, Any]) -> str:
    ref = lambda key: f"{issue[key]['name']} ({issue[key]['id']})"
    assignee = ref("assigned_to") if issue.get("assigned_to") else "unassigned"
    lines = [
        f"# #{issue['id']} {issue['subject']}",
        issue_url(issue["id"]),
        "",
        f"- Project: {ref('project')}",
        f"- Tracker: {ref('tracker')}",
        f"- Status: {ref('status')}",
        f"- Priority: {ref('priority')}",
        f"- Author: {ref('author')}",
        f"- Assignee: {assignee}",
        f"- Done: {issue.get('done_ratio', 0)}%",
    ]
    if issue.get("parent"):
        lines.append(f"- Parent: #{issue['parent']['id']}")
    for key, label in (("start_date", "Start"), ("due_date", "Due")):
        if issue.get(key):
            lines.append(f"- {label}: {issue[key]}")
    for key, label in (("estimated_hours", "Estimated"), ("spent_hours", "Spent")):
        if issue.get(key) is not None:
            lines.append(f"- {label}: {issue[key]}h")
    lines.append(f"- Created: {_date(issue.get('created_on'))} · Updated: {_date(issue.get('updated_on'))}")
    if issue.get("allowed_statuses"):
        allowed = ", ".join(f"{s['name']} ({s['id']})" for s in issue["allowed_statuses"])
        lines.append(f"- Allowed next statuses: {allowed}")

    lines += ["", "## Description", "", (issue.get("description") or "").strip() or "_(empty)_"]

    if issue.get("children"):
        lines += ["", "## Subtasks"] + [f"- #{c['id']} [{c['tracker']['name']}] {c['subject']}" for c in issue["children"]]
    if issue.get("relations"):
        lines += ["", "## Relations"]
        for r in issue["relations"]:
            other = r["issue_to_id"] if r["issue_id"] == issue["id"] else r["issue_id"]
            lines.append(f"- {r['relation_type']}: #{other}")
    if issue.get("journals"):
        lines += ["", "## History"] + [_format_journal(j) for j in issue["journals"]]
    return "\n".join(lines)


def format_time_entry(entry: dict[str, Any]) -> str:
    where = f"#{entry['issue']['id']}" if entry.get("issue") else entry["project"]["name"]
    comment = f" — {entry['comments']}" if entry.get("comments") else ""
    return (
        f"- {entry['spent_on']} · {entry['hours']}h · {where} · {entry['activity']['name']} · "
        f"{entry['user']['name']}{comment} (id {entry['id']})"
    )


def render_page(
    items: list[T],
    total: int,
    offset: int,
    fmt: ResponseFormat,
    key: str,
    heading: str,
    format_item: Callable[[T], str],
    footer: Callable[[list[T]], str] | None = None,
) -> CallToolResult:
    """Renders one page, halving it until it fits CHARACTER_LIMIT so next_offset stays accurate."""

    def render(page: list[T]) -> CallToolResult:
        nxt = offset + len(page)
        has_more = total > nxt
        if fmt == ResponseFormat.JSON:
            data: dict[str, Any] = {"total": total, "count": len(page), "offset": offset, "has_more": has_more}
            if has_more:
                data["next_offset"] = nxt
            data[key] = page
            return json_result(data)
        if not page:
            return text_result(f"{heading}: no results.")
        lines = [f"{heading} — showing {offset + 1}–{nxt} of {total}", "", *map(format_item, page)]
        if footer:
            lines += ["", footer(page)]
        if has_more:
            lines += ["", f"More results: call again with offset={nxt}."]
        return text_result("\n".join(lines))

    page = items
    result = render(page)
    while len(page) > 1 and len(result.content[0].text) > CHARACTER_LIMIT:  # type: ignore[union-attr]
        page = page[: (len(page) + 1) // 2]
        result = render(page)
    return result
