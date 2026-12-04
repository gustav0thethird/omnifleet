"""MCP (Model Context Protocol) endpoint, so another agent (Claude, opencode, a planner) can drive the
factory as tools. Streamable HTTP transport, JSON responses only: POST /api/mcp with a JSON-RPC
message, root token as the bearer. No server-initiated messages, so GET has nothing to stream.

  claude mcp add --transport http omnifleet https://<host>/api/mcp --header "Authorization: Bearer <token>"
"""

import json

from .store import HARNESSES

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "omnifleet", "version": "1"}
INSTRUCTIONS = (
    "Omnifleet runs coding agents in sandboxes. Create a task with a repository, a description and "
    "acceptance criteria; an agent works on a branch and opens a merge request, CI and an AI review "
    "check it, and a person (or auto-merge) merges it. Tasks take minutes to hours: follow them with "
    "omnifleet_get_task rather than waiting. When a task is blocked with a question, answer it with "
    "omnifleet_comment, then omnifleet_build to continue."
)

_STR = {"type": "string"}
TOOLS = [
    {
        "name": "omnifleet_create_task",
        "description": "Create a task for a coding agent and queue its first run. Returns the task key (e.g. FAC-12) and its state.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "What to do, in a few words."},
                "repo": {"type": "string", "description": "Repository path, e.g. team/app. Must be allowed by board.repoAllow."},
                "description": {"type": "string", "description": "The full instructions for the agent."},
                "acceptance": {"type": "string", "description": "How a reviewer can tell it is done."},
                "harness": {"type": "string", "enum": list(HARNESSES), "description": "Agent to use; omit for the board default."},
                "type": {"type": "string", "enum": ["task", "bug", "story", "epic"]},
                "priority": {"type": "string", "enum": ["highest", "high", "medium", "low", "lowest"]},
            },
            "required": ["title", "repo", "description"],
        },
    },
    {
        "name": "omnifleet_get_task",
        "description": "A task's progress: status, blocked, branch, merge request URL, post-merge state and its runs (attempt, status, review verdict, error).",
        "inputSchema": {"type": "object", "properties": {"key": {"type": "string", "description": "Task key, e.g. FAC-12."}}, "required": ["key"]},
    },
    {
        "name": "omnifleet_list_tasks",
        "description": "List tasks, newest first, optionally by status (backlog, todo, in_progress, in_review, done, cancelled).",
        "inputSchema": {"type": "object", "properties": {"status": _STR, "project": _STR, "limit": {"type": "integer", "minimum": 1, "maximum": 200}}},
    },
    {
        "name": "omnifleet_comment",
        "description": "Add a comment to a task, e.g. to answer an agent's question. Comments are shown to the next run.",
        "inputSchema": {"type": "object", "properties": {"key": _STR, "body": _STR}, "required": ["key", "body"]},
    },
    {
        "name": "omnifleet_build",
        "description": "Queue another run of a task, optionally with feedback for the agent (changes to make). Clears the blocked flag.",
        "inputSchema": {"type": "object", "properties": {"key": _STR, "feedback": _STR}, "required": ["key"]},
    },
    {
        "name": "omnifleet_status",
        "description": "Whether Omnigent and the Git server are reachable, the default agent, and how many runs are in each state.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


class ToolError(Exception):
    """A tool failed for a reason the calling model should see (isError result), not a protocol error."""


def _err(mid, code, message):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def _ok(mid, result):
    return {"jsonrpc": "2.0", "id": mid, "result": result}


class Mcp:
    def __init__(self, factory, task_view):
        self.f, self.s, self.task_view = factory, factory.s, task_view

    def handle(self, message):
        """One JSON-RPC message or a batch. Returns the response(s), or None when only notifications came in."""
        if isinstance(message, list):
            out = [r for r in (self._one(m) for m in message) if r is not None]
            return out or None
        return self._one(message)

    def _one(self, m):
        if not isinstance(m, dict) or m.get("jsonrpc") != "2.0" or not isinstance(m.get("method"), str):
            return _err(m.get("id") if isinstance(m, dict) else None, -32600, "invalid request")
        mid, method, params = m.get("id"), m["method"], m.get("params") or {}
        if "id" not in m:  # a notification (e.g. notifications/initialized): nothing to answer
            return None
        if method == "initialize":
            asked = params.get("protocolVersion")
            version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
            return _ok(
                mid, {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}}, "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS}
            )
        if method == "ping":
            return _ok(mid, {})
        if method == "tools/list":
            return _ok(mid, {"tools": TOOLS})
        if method == "tools/call":
            name, args = params.get("name"), params.get("arguments") or {}
            if name not in self._tools():
                return _err(mid, -32602, f"unknown tool {name}")
            try:
                data = self._tools()[name](args)
                return _ok(mid, {"content": [{"type": "text", "text": json.dumps(data, indent=1, default=str)}], "structuredContent": data, "isError": False})
            except (ToolError, ValueError, KeyError) as e:
                return _ok(mid, {"content": [{"type": "text", "text": str(e)}], "isError": True})
        return _err(mid, -32601, f"method {method} not found")

    # ---- tools ----------------------------------------------------------------
    def _tools(self):
        return {
            "omnifleet_create_task": self._create_task,
            "omnifleet_get_task": self._get_task,
            "omnifleet_list_tasks": self._list_tasks,
            "omnifleet_comment": self._comment,
            "omnifleet_build": self._build,
            "omnifleet_status": self._status,
        }

    def _issue(self, key):
        i = self.s.get_issue(str(key or ""))
        if not i:
            raise ToolError(f"no task {key}")
        return i

    def _create_task(self, a):
        if not a.get("repo") or not self.f.allow_repo(a["repo"]):
            raise ToolError(f"repo {a.get('repo')} is not allowed (board.repoAllow / repoDeny)")
        fields = {k: a[k] for k in ("title", "repo", "description", "acceptance", "harness", "type", "priority") if a.get(k)}
        i = self.s.create_issue(fields, "mcp")
        r = self.f.build_issues([i["key"]], "mcp")
        return {"key": i["key"], "queued": i["key"] in r["queued"], "skipped": r["skipped"], "task": self.task_view(self.s, i)}

    def _get_task(self, a):
        i = self._issue(a.get("key"))
        return {**self.task_view(self.s, i), "comments": self.s.comments(i["id"])[-10:]}

    def _list_tasks(self, a):
        items = self.s.list_issues(a.get("status"), a.get("project"))
        items = sorted(items, key=lambda i: i.get("created_at") or 0, reverse=True)[: int(a.get("limit") or 50)]
        keys = ("key", "title", "repo", "status", "blocked", "harness", "mr_url")
        return {"tasks": [{k: i.get(k) for k in keys} for i in items]}

    def _comment(self, a):
        i = self._issue(a.get("key"))
        body = str(a.get("body") or "").strip()
        if not body:
            raise ToolError("body is required")
        self.s.comment(i["id"], "mcp", body)
        return {"ok": True, "key": i["key"]}

    def _build(self, a):
        i = self._issue(a.get("key"))
        return self.f.build_issues([i["key"]], "mcp", a.get("feedback"))

    def _status(self, a):
        return self.f.health()
