"""Self-check: runs the server over stdio against a fake Redmine and a throwaway git repo.

Run with: uv run python tests/smoke.py
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, stdio_client

sys.path.insert(0, str(Path(__file__).parent))
from mock_redmine import API_KEY, MockRedmine


def text(result) -> str:
    return "\n".join(c.text for c in result.content)


async def session_for(mock: MockRedmine, repo: str, api_key: str):
    env = {**os.environ, "REDMINE_URL": mock.url + "/", "REDMINE_API_KEY": api_key}
    params = StdioServerParameters(command=sys.executable, args=["-m", "redmine_mcp.server"], env=env, cwd=repo)
    return stdio_client(params)


async def run(mock: MockRedmine, repo: str) -> None:
    git = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    async with await session_for(mock, repo, API_KEY) as (read, write), ClientSession(read, write) as s:
        await s.initialize()
        call = s.call_tool

        tools = sorted(t.name for t in (await s.list_tools()).tools)
        assert tools == [
            "redmine_create_issue",
            "redmine_get_issue",
            "redmine_get_reference_data",
            "redmine_list_issues",
            "redmine_list_projects",
            "redmine_list_time_entries",
            "redmine_log_time",
            "redmine_start_issue_branch",
            "redmine_update_issue",
        ], tools

        # list issues: filters map onto Redmine query params; pagination hint
        r = await call("redmine_list_issues", {"assigned_to": "me", "subject_contains": "crash", "limit": 2})
        assert not r.is_error, text(r)
        q = mock.last("GET", "/issues.json").query
        assert q["assigned_to_id"] == ["me"] and q["subject"] == ["~crash"] and q["status_id"] == ["open"], q
        assert "#101" in text(r) and "offset=2" in text(r), text(r)

        r = await call("redmine_list_issues", {"response_format": "json", "status": 3})
        assert r.structured_content["total"] == 30 and r.structured_content["next_offset"] == 2, r.structured_content
        assert mock.last("GET", "/issues.json").query["status_id"] == ["3"]

        # get issue
        r = await call("redmine_get_issue", {"issue_id": 101})
        assert not r.is_error and "Reproduced on 17.2" in text(r) and "In Progress (2)" in text(r), text(r)
        r = await call("redmine_get_issue", {"issue_id": 999})
        assert r.is_error and "Not found" in text(r), text(r)

        # create: defaults to assigning "me" (resolved to numeric id)
        r = await call("redmine_create_issue", {"project_id": "tripool", "subject": "New thing"})
        assert not r.is_error and "Created #102" in text(r), text(r)
        assert mock.last("POST", "/issues.json").body == {
            "issue": {"project_id": "tripool", "subject": "New thing", "assigned_to_id": 5}
        }

        # update
        r = await call("redmine_update_issue", {"issue_id": 101})
        assert r.is_error and "Nothing to update" in text(r), text(r)
        r = await call("redmine_update_issue", {"issue_id": 101, "notes": "Deployed", "assigned_to": "none"})
        assert not r.is_error, text(r)
        assert mock.last("PUT", "/issues/101.json").body == {"issue": {"notes": "Deployed", "assigned_to_id": ""}}

        # time
        r = await call("redmine_log_time", {"hours": 1})
        assert r.is_error and "issue_id" in text(r), text(r)
        r = await call("redmine_log_time", {"issue_id": 101, "hours": 1.5, "comments": "debug"})
        assert not r.is_error and "1.5h · #101" in text(r), text(r)
        r = await call("redmine_log_time", {"issue_id": 101, "hours": 30})
        assert r.is_error, "hours > 24 must fail validation"

        # reference data
        r = await call("redmine_list_projects", {"query": "tripool"})
        assert "of 2" in text(r), text(r)
        r = await call("redmine_get_reference_data", {"kind": "time_entry_activities"})
        assert "Development (id 9) — default" in text(r), text(r)
        r = await call("redmine_get_reference_data", {"kind": "project"})
        assert r.is_error and "project_id" in text(r), text(r)

        # branch: dry run, then real
        r = await call("redmine_start_issue_branch", {"issue_id": 101, "dry_run": True})
        assert not r.is_error, text(r)
        assert "git checkout -b bug/101-登入頁-crash-on-iOS develop" in text(r), text(r)
        assert git("branch", "--show-current") == "develop"

        r = await call("redmine_start_issue_branch", {"issue_id": 101, "assign_to_me": True})
        assert not r.is_error, text(r)
        assert git("branch", "--show-current") == "bug/101-登入頁-crash-on-iOS"
        assert mock.last("PUT", "/issues/101.json").body == {"issue": {"status_id": 2, "assigned_to_id": 5}}

        r = await call("redmine_start_issue_branch", {"issue_id": 101})
        assert r.is_error and "already exists" in text(r), text(r)

    # bad key -> actionable error
    async with await session_for(mock, repo, "wrong") as (read, write), ClientSession(read, write) as s:
        await s.initialize()
        r = await s.call_tool("redmine_get_issue", {"issue_id": 101})
        assert r.is_error and re.search("REDMINE_API_KEY", text(r)), text(r)


def main() -> None:
    mock = MockRedmine()
    with tempfile.TemporaryDirectory(prefix="redmine-mcp-smoke-") as repo:
        subprocess.run(["git", "init", "-q", "-b", "develop"], cwd=repo, check=True)
        subprocess.run(
            ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "init"],
            cwd=repo,
            check=True,
        )
        try:
            asyncio.run(run(mock, repo))
        finally:
            mock.close()
    print("Smoke test passed", file=sys.stderr)


if __name__ == "__main__":
    main()
