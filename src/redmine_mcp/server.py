"""MCP server for a self-hosted Redmine (stdio transport).

Env: REDMINE_URL, REDMINE_API_KEY (required)
     REDMINE_IN_PROGRESS_STATUS_ID, REDMINE_BRANCH_BASE, REDMINE_TIMEOUT_MS,
     REDMINE_CA_BUNDLE, REDMINE_VERIFY_SSL (optional)
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, ToolAnnotations
from pydantic import Field

from . import client
from .client import config
from .formatting import (
    ResponseFormat,
    format_issue,
    format_issue_line,
    format_time_entry,
    issue_url,
    json_result,
    render_page,
    text_result,
)
from .git_branch import branch_name_for, find_in_progress, git

mcp = MCPServer("redmine_mcp", version="1.0.0")

READ = ToolAnnotations(read_only_hint=True, open_world_hint=True)
CREATE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True)
OVERWRITE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True)

# ---- shared parameter types ----

IssueId = Annotated[int, Field(gt=0, description="Redmine issue number, e.g. 1234 for #1234")]
OptId = Annotated[int | None, Field(gt=0)]
ProjectId = Annotated[int | str, Field(description="Project numeric ID or identifier (e.g. 'tripool')")]
UserRef = int | Literal["me"]
Date = Annotated[str | None, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="YYYY-MM-DD")]
Limit = Annotated[int, Field(ge=1, le=100, description="Max items to return (1–100)")]
Offset = Annotated[int, Field(ge=0, description="Number of items to skip, for pagination")]
Format = Annotated[ResponseFormat, Field(description="'markdown' (default) for readable text, 'json' for structured data")]
CustomFields = Annotated[
    list[dict[str, Any]] | None,
    Field(description='Custom field values, e.g. [{"id": 3, "value": "iOS"}]'),
]

ISSUE_INCLUDES = ["journals", "children", "relations", "allowed_statuses"]


def _drop_none(data: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if v is not None}


# ---- issues ----


@mcp.tool(name="redmine_list_issues", title="List Redmine issues", annotations=READ)
async def redmine_list_issues(
    project_id: Annotated[int | str | None, Field(description="Project ID or identifier; omit for all projects")] = None,
    assigned_to: Annotated[UserRef | None, Field(description="'me' or a user ID")] = None,
    author: Annotated[UserRef | None, Field(description="'me' or a user ID of the issue author")] = None,
    status: Annotated[
        Literal["open", "closed", "*"] | int, Field(description="'open' (default), 'closed', '*' for all, or a status ID")
    ] = "open",
    tracker_id: Annotated[OptId, Field(description="Tracker ID (redmine_get_reference_data kind=trackers)")] = None,
    subject_contains: Annotated[str | None, Field(min_length=1, max_length=200, description="Substring of the subject")] = None,
    updated_since: Annotated[Date, Field(description="Only issues updated on/after this date (YYYY-MM-DD)")] = None,
    sort: Annotated[str, Field(description="e.g. 'updated_on:desc', 'priority:desc,id', 'due_date'")] = "updated_on:desc",
    limit: Limit = 25,
    offset: Offset = 0,
    response_format: Format = ResponseFormat.MARKDOWN,
) -> CallToolResult:
    """List/search Redmine issues with filters. Returns one page, most recently updated first by default.

    Examples:
      - "My open issues" -> assigned_to="me"
      - "Open bugs in project tripool" -> project_id="tripool", tracker_id=<Bug id from redmine_get_reference_data>
      - "Issues mentioning 付款, any status" -> subject_contains="付款", status="*"
    Use redmine_get_issue for full details and history of one issue.
    """
    data = await client.request(
        "GET",
        "/issues.json",
        params={
            "project_id": project_id,
            "assigned_to_id": assigned_to,
            "author_id": author,
            "status_id": status,
            "tracker_id": tracker_id,
            "subject": f"~{subject_contains}" if subject_contains else None,
            "updated_on": f">={updated_since}" if updated_since else None,
            "sort": sort,
            "limit": limit,
            "offset": offset,
        },
    )
    return render_page(
        data["issues"], data["total_count"], offset, response_format, "issues", "Redmine issues", format_issue_line
    )


@mcp.tool(name="redmine_get_issue", title="Get Redmine issue", annotations=READ)
async def redmine_get_issue(
    issue_id: IssueId,
    include_history: Annotated[bool, Field(description="Include comments and change history (journals)")] = True,
    response_format: Format = ResponseFormat.MARKDOWN,
) -> CallToolResult:
    """Get one Redmine issue: description, subtasks, relations, comment/change history and the statuses it may move to next.

    Use before updating an issue to see its current state.
    """
    include = ISSUE_INCLUDES if include_history else [i for i in ISSUE_INCLUDES if i != "journals"]
    issue = await client.get_issue(issue_id, include)
    return json_result({"issue": issue}) if response_format == ResponseFormat.JSON else text_result(format_issue(issue))


@mcp.tool(name="redmine_create_issue", title="Create Redmine issue", annotations=CREATE)
async def redmine_create_issue(
    project_id: ProjectId,
    subject: Annotated[str, Field(min_length=1, max_length=255, description="Issue title")],
    description: Annotated[str | None, Field(description="Issue body (Textile or Markdown per Redmine settings)")] = None,
    tracker_id: OptId = None,
    status_id: OptId = None,
    priority_id: OptId = None,
    assigned_to: Annotated[
        int | Literal["me", "none"], Field(description="'me' (default), a user ID, or 'none' to leave unassigned")
    ] = "me",
    parent_issue_id: OptId = None,
    category_id: OptId = None,
    fixed_version_id: Annotated[OptId, Field(description="Target version ID")] = None,
    start_date: Date = None,
    due_date: Date = None,
    estimated_hours: Annotated[float | None, Field(gt=0)] = None,
    is_private: bool | None = None,
    custom_fields: CustomFields = None,
) -> CallToolResult:
    """Create a Redmine issue, assigned to the API key owner ("me") unless assigned_to says otherwise.

    Omitted tracker/status/priority use the project's defaults. Look up IDs with
    redmine_get_reference_data (kind=project lists the project's trackers). Returns the new issue's ID and URL.
    """
    fields = _drop_none(
        {
            "project_id": project_id,
            "subject": subject,
            "description": description,
            "tracker_id": tracker_id,
            "status_id": status_id,
            "priority_id": priority_id,
            "assigned_to_id": None if assigned_to == "none" else await client.resolve_user(assigned_to),
            "parent_issue_id": parent_issue_id,
            "category_id": category_id,
            "fixed_version_id": fixed_version_id,
            "start_date": start_date,
            "due_date": due_date,
            "estimated_hours": estimated_hours,
            "is_private": is_private,
            "custom_fields": custom_fields,
        }
    )
    issue = (await client.request("POST", "/issues.json", json={"issue": fields}))["issue"]
    return text_result(
        f"Created #{issue['id']} [{issue['tracker']['name']}] {issue['subject']}\n{issue_url(issue['id'])}\n"
        f"Status: {issue['status']['name']} · Assignee: {(issue.get('assigned_to') or {}).get('name', 'unassigned')} · "
        f"Project: {issue['project']['name']}"
    )


@mcp.tool(name="redmine_update_issue", title="Update Redmine issue", annotations=OVERWRITE)
async def redmine_update_issue(
    issue_id: IssueId,
    notes: Annotated[str | None, Field(min_length=1, description="Comment to add to the issue history")] = None,
    private_notes: bool | None = None,
    status_id: OptId = None,
    assigned_to: Annotated[
        int | Literal["me", "none"] | None, Field(description="'me', a user ID, or 'none' to unassign")
    ] = None,
    subject: Annotated[str | None, Field(min_length=1, max_length=255)] = None,
    description: Annotated[str | None, Field(description="Replaces the whole description")] = None,
    tracker_id: OptId = None,
    priority_id: OptId = None,
    done_ratio: Annotated[int | None, Field(ge=0, le=100)] = None,
    parent_issue_id: OptId = None,
    category_id: OptId = None,
    fixed_version_id: OptId = None,
    start_date: Date = None,
    due_date: Date = None,
    estimated_hours: Annotated[float | None, Field(ge=0)] = None,
    custom_fields: CustomFields = None,
) -> CallToolResult:
    """Update a Redmine issue's fields and/or add a comment (notes). Only the fields you pass change.

    Examples:
      - Change status -> status_id=<id> (redmine_get_issue lists allowed next statuses)
      - Add a comment -> notes="Deployed to staging"
      - Reassign to me and set 50% -> assigned_to="me", done_ratio=50
    For logging hours use redmine_log_time instead.
    """
    body = _drop_none(
        {
            "notes": notes,
            "private_notes": private_notes,
            "status_id": status_id,
            "subject": subject,
            "description": description,
            "tracker_id": tracker_id,
            "priority_id": priority_id,
            "done_ratio": done_ratio,
            "parent_issue_id": parent_issue_id,
            "category_id": category_id,
            "fixed_version_id": fixed_version_id,
            "start_date": start_date,
            "due_date": due_date,
            "estimated_hours": estimated_hours,
            "custom_fields": custom_fields,
        }
    )
    if assigned_to is not None:
        body["assigned_to_id"] = "" if assigned_to == "none" else await client.resolve_user(assigned_to)
    if not body:
        raise ToolError("Nothing to update: pass at least one field (e.g. notes, status_id, assigned_to).")

    await client.request("PUT", f"/issues/{issue_id}.json", json={"issue": body})
    issue = await client.get_issue(issue_id, [])
    return text_result(
        f"Updated #{issue['id']} {issue['subject']}\n{issue_url(issue['id'])}\n"
        f"Status: {issue['status']['name']} · Assignee: {(issue.get('assigned_to') or {}).get('name', 'unassigned')} · "
        f"Done: {issue.get('done_ratio', 0)}%" + ("\nComment added." if notes else "")
    )


# ---- time tracking ----


@mcp.tool(name="redmine_log_time", title="Log time in Redmine", annotations=CREATE)
async def redmine_log_time(
    hours: Annotated[float, Field(gt=0, le=24, description="Hours spent, e.g. 1.5")],
    issue_id: OptId = None,
    project_id: Annotated[int | str | None, Field(description="Project ID or identifier, when not logging on an issue")] = None,
    activity_id: Annotated[OptId, Field(description="Activity ID; omitted uses Redmine's default activity")] = None,
    spent_on: Annotated[Date, Field(description="Date worked (YYYY-MM-DD); defaults to today")] = None,
    comments: Annotated[str | None, Field(max_length=1024, description="Short description of the work")] = None,
) -> CallToolResult:
    """Record spent time (a time entry) on an issue or project, for the API key owner.

    Pass issue_id or project_id. List activities with redmine_get_reference_data kind=time_entry_activities.
    Example: "log 1.5h of development on #1234" -> issue_id=1234, hours=1.5, activity_id=<Development id>
    """
    if issue_id is None and project_id is None:
        raise ToolError("Pass issue_id (preferred) or project_id to say where the time goes.")
    entry = _drop_none(
        {
            "issue_id": issue_id,
            "project_id": project_id,
            "hours": hours,
            "activity_id": activity_id,
            "spent_on": spent_on,
            "comments": comments,
        }
    )
    data = await client.request("POST", "/time_entries.json", json={"time_entry": entry})
    return text_result(f"Logged time entry {data['time_entry']['id']}:\n{format_time_entry(data['time_entry'])}")


@mcp.tool(name="redmine_list_time_entries", title="List Redmine time entries", annotations=READ)
async def redmine_list_time_entries(
    issue_id: OptId = None,
    project_id: Annotated[int | str | None, Field(description="Project ID or identifier")] = None,
    user: Annotated[UserRef | None, Field(description="'me' or a user ID")] = None,
    from_date: Date = None,
    to_date: Date = None,
    limit: Limit = 25,
    offset: Offset = 0,
    response_format: Format = ResponseFormat.MARKDOWN,
) -> CallToolResult:
    """List spent-time entries, newest first. Example: "what did I log this week" -> user="me", from_date=<Monday>."""
    data = await client.request(
        "GET",
        "/time_entries.json",
        params={
            "issue_id": issue_id,
            "project_id": project_id,
            "user_id": await client.resolve_user(user),
            "from": from_date,
            "to": to_date,
            "limit": limit,
            "offset": offset,
        },
    )
    return render_page(
        data["time_entries"],
        data["total_count"],
        offset,
        response_format,
        "time_entries",
        "Time entries",
        format_time_entry,
        footer=lambda page: f"Total on this page: {round(sum(e['hours'] for e in page), 2)}h",
    )


# ---- reference data ----

MAX_PROJECTS = 1000


async def _all_pages(path: str, key: str, cap: int = MAX_PROJECTS) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    while len(items) < cap:
        data = await client.request("GET", path, params={"limit": 100, "offset": len(items)})
        items += data[key]
        if not data[key] or len(items) >= data.get("total_count", 0):
            break
    return items


def _bullets(items: list[dict[str, Any]], extra=lambda i: "") -> str:
    return "\n".join(f"- {i['name']} (id {i['id']}){extra(i)}" for i in items) or "_(none)_"


@mcp.tool(name="redmine_list_projects", title="List Redmine projects", annotations=READ)
async def redmine_list_projects(
    query: Annotated[str | None, Field(min_length=1, max_length=100, description="Substring of name or identifier")] = None,
    limit: Limit = 50,
    offset: Offset = 0,
    response_format: Format = ResponseFormat.MARKDOWN,
) -> CallToolResult:
    """List Redmine projects visible to the API key owner, with numeric ID and identifier (both work as project_id).

    Optionally filter by a case-insensitive substring of the name or identifier.
    """
    projects = await _all_pages("/projects.json", "projects")
    if query:
        q = query.lower()
        projects = [p for p in projects if q in p["name"].lower() or q in p["identifier"].lower()]

    def fmt(p: dict[str, Any]) -> str:
        parent = f" (sub-project of {p['parent']['name']})" if p.get("parent") else ""
        return f"- **{p['name']}** — identifier `{p['identifier']}`, id {p['id']}{parent}"

    return render_page(
        projects[offset : offset + limit], len(projects), offset, response_format, "projects", "Redmine projects", fmt
    )


@mcp.tool(name="redmine_get_reference_data", title="Get Redmine reference data", annotations=READ)
async def redmine_get_reference_data(
    kind: Literal[
        "trackers",
        "issue_statuses",
        "issue_priorities",
        "time_entry_activities",
        "current_user",
        "project",
        "project_members",
    ],
    project_id: Annotated[int | str | None, Field(description="Required for kind=project and kind=project_members")] = None,
    response_format: Format = ResponseFormat.MARKDOWN,
) -> CallToolResult:
    """Look up IDs needed by other tools.

    kind:
      - trackers / issue_statuses / issue_priorities / time_entry_activities: global lists
      - current_user: the API key owner
      - project: one project's trackers, issue categories, versions and time-entry activities (needs project_id)
      - project_members: users/groups who can be assigned in a project (needs project_id)
    """
    as_json = response_format == ResponseFormat.JSON
    if kind in ("project", "project_members") and project_id is None:
        raise ToolError(f"kind={kind} needs project_id (see redmine_list_projects).")

    if kind == "trackers":
        items = (await client.request("GET", "/trackers.json"))["trackers"]
        return json_result({kind: items}) if as_json else text_result(f"# Trackers\n{_bullets(items)}")
    if kind == "issue_statuses":
        items = await client.issue_statuses()
        closed = lambda s: " — closed" if s.get("is_closed") else ""
        return json_result({kind: items}) if as_json else text_result(f"# Issue statuses\n{_bullets(items, closed)}")
    if kind in ("issue_priorities", "time_entry_activities"):
        items = (await client.request("GET", f"/enumerations/{kind}.json")).get(kind, [])
        default = lambda i: " — default" if i.get("is_default") else ""
        return json_result({kind: items}) if as_json else text_result(f"# {kind}\n{_bullets(items, default)}")
    if kind == "current_user":
        user = await client.current_user()
        if as_json:
            return json_result({"user": user})
        return text_result(f"{user['firstname']} {user['lastname']} (login {user['login']}, id {user['id']})")

    pid = str(project_id)
    if kind == "project":
        project = (
            await client.request(
                "GET", f"/projects/{pid}.json", params={"include": "trackers,issue_categories,time_entry_activities"}
            )
        )["project"]
        try:
            versions = (await client.request("GET", f"/projects/{pid}/versions.json"))["versions"]
        except ToolError:
            versions = []
        if as_json:
            return json_result({"project": project, "versions": versions})
        return text_result(
            "\n".join(
                [
                    f"# {project['name']} (identifier `{project['identifier']}`, id {project['id']})",
                    "## Trackers",
                    _bullets(project.get("trackers", [])),
                    "## Issue categories",
                    _bullets(project.get("issue_categories", [])),
                    "## Versions",
                    _bullets(versions, lambda v: f" — {v.get('status')}"),
                    "## Time entry activities",
                    _bullets(project.get("time_entry_activities", [])),
                ]
            )
        )

    members = await _all_pages(f"/projects/{pid}/memberships.json", "memberships")
    if as_json:
        return json_result({"memberships": members})
    lines = []
    for m in members:
        who, kind_name = (m["user"], "user") if m.get("user") else (m["group"], "group")
        lines.append(f"- {who['name']} ({kind_name} id {who['id']}) — {', '.join(r['name'] for r in m['roles'])}")
    return text_result(f"# Members of {pid}\n" + ("\n".join(lines) or "_(none)_"))


# ---- git branch ----


@mcp.tool(name="redmine_start_issue_branch", title="Start work on a Redmine issue (git branch)", annotations=CREATE)
async def redmine_start_issue_branch(
    issue_id: IssueId,
    repo_path: Annotated[str | None, Field(description="Git working tree; defaults to the server's working directory")] = None,
    base_branch: Annotated[
        str | None, Field(description="Branch/commit to branch from (default REDMINE_BRANCH_BASE or 'develop')")
    ] = None,
    branch_prefix: Annotated[
        str | None, Field(pattern=r"^[\w.-]+$", description="Override the '<tracker>' prefix, e.g. 'feature', 'chore'")
    ] = None,
    branch_name: Annotated[str | None, Field(description="Use this exact branch name instead of the generated one")] = None,
    set_in_progress: Annotated[bool, Field(description="Move the issue to the In Progress status")] = True,
    assign_to_me: Annotated[bool, Field(description="Also assign the issue to the API key owner")] = False,
    dry_run: Annotated[bool, Field(description="Only show what would happen")] = False,
) -> CallToolResult:
    """Start working on a Redmine issue, like bin/git-story does for Pivotal Tracker.

    1. creates and checks out a branch '<tracker>/<id>-<subject>' from base_branch in repo_path;
    2. moves the issue to "In Progress" (REDMINE_IN_PROGRESS_STATUS_ID, else a status named In Progress/進行中);
    3. optionally assigns it to you.
    Use dry_run=true to preview the branch name first.
    """
    cwd = repo_path or os.getcwd()
    base = base_branch or config.branch_base
    issue = await client.get_issue(issue_id, ["allowed_statuses"])
    branch = branch_name or branch_name_for(issue, branch_prefix)

    await git(cwd, "rev-parse", "--is-inside-work-tree")
    await git(cwd, "check-ref-format", "--branch", branch)
    status = None
    if set_in_progress:
        candidates = issue.get("allowed_statuses") or await client.issue_statuses()
        status = find_in_progress(candidates, config.in_progress_status_id)

    if dry_run:
        lines = [f"Dry run for #{issue['id']} {issue['subject']}", f"- Would run: git checkout -b {branch} {base} (in {cwd})"]
        if set_in_progress:
            target = f"{status['name']} ({status['id']})" if status else "no In Progress status found — set REDMINE_IN_PROGRESS_STATUS_ID"
            lines.append(f"- Would set status: {target}")
        if assign_to_me:
            lines.append("- Would assign to you")
        return text_result("\n".join(lines))

    if await git(cwd, "branch", "--list", branch):
        raise ToolError(f"Branch '{branch}' already exists. Check it out with 'git checkout {branch}', or pass branch_name.")
    await git(cwd, "checkout", "-b", branch, base)

    lines = [f"Created and checked out '{branch}' from {base} in {cwd}", issue_url(issue["id"])]
    update: dict[str, Any] = {}
    if status and status["id"] != issue["status"]["id"]:
        update["status_id"] = status["id"]
    if assign_to_me:
        update["assigned_to_id"] = (await client.current_user())["id"]
    if set_in_progress and not status:
        lines.append("⚠️ No In Progress status found; issue status unchanged. Set REDMINE_IN_PROGRESS_STATUS_ID.")

    if update:
        try:
            await client.request("PUT", f"/issues/{issue['id']}.json", json={"issue": update})
            if "status_id" in update:
                lines.append(f"Status: {issue['status']['name']} → {status['name']}")  # type: ignore[index]
            if "assigned_to_id" in update:
                lines.append("Assigned to you.")
        except ToolError as exc:
            # The branch exists now; report the Redmine failure without hiding that
            lines.append(f"⚠️ Branch created, but updating the issue failed: {exc}")
    elif status:
        lines.append(f"Status already {issue['status']['name']}.")
    return text_result("\n".join(lines))


def main() -> None:
    missing = config.missing()
    if missing:
        print(
            f"Missing environment variables: {', '.join(missing)} "
            "(API key: Redmine → My account → API access key).",
            file=sys.stderr,
        )
        sys.exit(1)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # per-request INFO lines are noise
    mcp.run()


if __name__ == "__main__":
    main()
