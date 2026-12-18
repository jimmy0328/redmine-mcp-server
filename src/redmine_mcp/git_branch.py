"""Git helpers for redmine_start_issue_branch (the bin/git-story equivalent)."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

IN_PROGRESS_NAMES = re.compile(r"^(in[ _-]?progress|doing|進行中|进行中|處理中|处理中|執行中)$", re.IGNORECASE)

# Same sanitising as bin/git-story: characters git refuses in branch names become '-'
_INVALID = re.compile(r"\.\.|\.lock$|[\x00-\x20\x7f ~^:?*\[\]@\\/-]+|@\{")


def _sanitize(text: str) -> str:
    return re.sub(r"-+", "-", _INVALID.sub("-", text)).strip("-")


def branch_name_for(issue: dict[str, Any], prefix: str | None = None) -> str:
    kind = prefix or _sanitize(issue["tracker"]["name"].lower()) or "issue"
    slug = _sanitize(issue["subject"])[:60].rstrip("-")
    return f"{kind}/{issue['id']}" + (f"-{slug}" if slug else "")


async def git(cwd: str, *args: str) -> str:
    try:
        proc = await asyncio.create_subprocess_exec(
            "git", *args, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise ToolError(f"Cannot run git in {cwd}: {exc}") from exc
    out, err = await proc.communicate()
    if proc.returncode != 0:
        raise ToolError(f"git {' '.join(args)} failed in {cwd}: {(err or out).decode().strip()}")
    return out.decode().strip()


def find_in_progress(statuses: list[dict[str, Any]], configured_id: int | None) -> dict[str, Any] | None:
    if configured_id is not None:
        return next((s for s in statuses if s["id"] == configured_id), {"id": configured_id, "name": f"status {configured_id}"})
    return next((s for s in statuses if IN_PROGRESS_NAMES.match(s["name"].strip())), None)
