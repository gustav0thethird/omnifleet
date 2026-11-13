"""SQLite storage and the board: projects, issues, comments, history, factory runs."""

import json
import os
import sqlite3
import threading
import time
import uuid

STATUSES = ("backlog", "todo", "in_progress", "in_review", "done", "cancelled")
TYPES = ("epic", "story", "task", "bug")
PRIORITIES = ("highest", "high", "medium", "low", "lowest")
HARNESSES = ("claude", "opencode")  # empty/None: the board default (BOARD_DEFAULT_HARNESS)
# Allowed moves. Reopening (done -> todo) and cancelling are always possible.
FLOW = {
    "backlog": ("todo", "in_progress", "cancelled"),
    "todo": ("backlog", "in_progress", "cancelled"),
    "in_progress": ("todo", "in_review", "cancelled"),
    "in_review": ("in_progress", "done", "cancelled"),
    "done": ("todo", "in_progress"),
    "cancelled": ("backlog", "todo"),
}

ISSUE_FIELDS = (
    "type",
    "title",
    "description",
    "acceptance",
    "status",
    "blocked",
    "priority",
    "assignee",
    "reporter",
    "labels",
    "parent_id",
    "repo",
    "branch",
    "harness",
    "mr_url",
    "resolution",
    "merge_sha",
    "post_merge",
    "merged_at",
    "deploy_started_at",
)
EDITABLE = ("type", "title", "description", "acceptance", "status", "blocked", "priority", "assignee", "labels", "repo", "harness", "resolution")

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (key TEXT PRIMARY KEY, name TEXT, next_num INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS issues (
  id TEXT PRIMARY KEY, key TEXT UNIQUE NOT NULL, project TEXT NOT NULL, type TEXT NOT NULL DEFAULT 'task',
  title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', acceptance TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'backlog', blocked INTEGER NOT NULL DEFAULT 0, priority TEXT NOT NULL DEFAULT 'medium',
  assignee TEXT, reporter TEXT, labels TEXT NOT NULL DEFAULT '[]', parent_id TEXT, repo TEXT, branch TEXT,
  harness TEXT, mr_url TEXT, resolution TEXT, merge_sha TEXT, post_merge TEXT, merged_at INTEGER,
  deploy_started_at INTEGER, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS comments (id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id TEXT NOT NULL, author TEXT NOT NULL,
  body TEXT NOT NULL, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS history (id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id TEXT NOT NULL, actor TEXT NOT NULL,
  field TEXT NOT NULL, old TEXT, new TEXT, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, issue_id TEXT NOT NULL, attempt INTEGER NOT NULL, repo TEXT NOT NULL, branch TEXT NOT NULL,
  harness TEXT NOT NULL, status TEXT NOT NULL, omnigent_task TEXT, conversation TEXT, agent_token_hash TEXT,
  feedback TEXT, base_sha TEXT, agent_started INTEGER, agent_done INTEGER, review_verdict TEXT, reviewing_at INTEGER,
  error TEXT, infra_retries INTEGER NOT NULL DEFAULT 0, not_before INTEGER NOT NULL DEFAULT 0, started_at INTEGER,
  finished_at INTEGER, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
-- One live run per issue: a double click or a restart cannot start the work twice.
CREATE UNIQUE INDEX IF NOT EXISTS one_live_run ON runs(issue_id) WHERE status IN ('queued','claimed','running','reviewing');
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


def now_ms():
    return int(time.time() * 1000)


class Store:
    def __init__(self, path=":memory:"):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript(SCHEMA)

    # ---- plumbing ------------------------------------------------------------
    def all(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def one(self, sql, args=()):
        rows = self.all(sql, args)
        return rows[0] if rows else None

    def run(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args)

    def kv_get(self, k, default=None):
        r = self.one("SELECT v FROM kv WHERE k=?", (k,))
        return r["v"] if r else default

    def kv_set(self, k, v):
        self.run("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

    # ---- issues --------------------------------------------------------------
    def ensure_project(self, key, name=None):
        key = key.upper()
        self.run("INSERT OR IGNORE INTO projects(key,name) VALUES(?,?)", (key, name or key))
        return key

    def create_issue(self, f, actor="board"):
        title = str(f.get("title") or "").strip()
        if not title:
            raise ValueError("title is required")
        typ = f.get("type", "task")
        if typ not in TYPES:
            raise ValueError(f"type must be one of {', '.join(TYPES)}")
        prio = f.get("priority", "medium")
        if prio not in PRIORITIES:
            raise ValueError(f"priority must be one of {', '.join(PRIORITIES)}")
        if f.get("harness") and f["harness"] not in HARNESSES:
            raise ValueError(f"harness must be one of {', '.join(HARNESSES)} (or empty for the default)")
        status = f.get("status", "backlog")
        if status not in STATUSES:
            raise ValueError("unknown status")
        project = self.ensure_project(str(f.get("project") or "FAC"))
        labels = f.get("labels") or []
        t = now_ms()
        with self.lock:
            n = self.one("SELECT next_num FROM projects WHERE key=?", (project,))["next_num"]
            self.run("UPDATE projects SET next_num=next_num+1 WHERE key=?", (project,))
            iid = str(uuid.uuid4())
            self.run(
                "INSERT INTO issues(id,key,project,type,title,description,acceptance,status,priority,assignee,reporter,labels,"
                "parent_id,repo,harness,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    iid,
                    f"{project}-{n}",
                    project,
                    typ,
                    title[:200],
                    str(f.get("description") or "")[:20000],
                    str(f.get("acceptance") or "")[:5000],
                    status,
                    prio,
                    f.get("assignee"),
                    actor,
                    json.dumps(labels),
                    f.get("parent_id"),
                    f.get("repo"),
                    f.get("harness"),
                    t,
                    t,
                ),
            )
        return self.get_issue(iid)

    def get_issue(self, ref):
        return self.one("SELECT * FROM issues WHERE id=? OR key=?", (ref, str(ref).upper()))

    def list_issues(self, status=None, project=None):
        q, a = "SELECT * FROM issues WHERE 1=1", []
        if status:
            q += " AND status=?"
            a.append(status)
        if project:
            q += " AND project=?"
            a.append(project.upper())
        return self.all(q + " ORDER BY created_at", a)

    def update_issue(self, ref, fields, actor="board", force=False):
        """Apply field changes, record history. force skips the workflow check (system moves)."""
        i = self.get_issue(ref)
        if not i:
            raise KeyError(ref)
        sets, args = [], []
        for k, v in fields.items():
            if k not in ISSUE_FIELDS:
                raise ValueError(f"unknown field {k}")
            if k == "labels":
                v = json.dumps(v if isinstance(v, list) else [])
            if k == "blocked":
                v = 1 if v else 0
            if k == "status":
                if v not in STATUSES:
                    raise ValueError("unknown status")
                if v != i["status"] and not force and v not in FLOW[i["status"]]:
                    raise ValueError(f"cannot move {i['status']} -> {v}")
            if k == "type" and v not in TYPES:
                raise ValueError("unknown type")
            if k == "priority" and v not in PRIORITIES:
                raise ValueError("unknown priority")
            if k == "harness" and v and v not in HARNESSES:
                raise ValueError(f"harness must be one of {', '.join(HARNESSES)} (or empty for the default)")
            if i[k] != v:
                self.run(
                    "INSERT INTO history(issue_id,actor,field,old,new,at) VALUES(?,?,?,?,?,?)",
                    (i["id"], actor, k, None if i[k] is None else str(i[k]), None if v is None else str(v), now_ms()),
                )
                sets.append(f"{k}=?")
                args.append(v)
        if sets:
            self.run(f"UPDATE issues SET {', '.join(sets)}, updated_at=? WHERE id=?", (*args, now_ms(), i["id"]))
        return self.get_issue(i["id"])

    def comment(self, issue_id, author, body):
        self.run("INSERT INTO comments(issue_id,author,body,created_at) VALUES(?,?,?,?)", (issue_id, author, str(body)[:20000], now_ms()))

    def comments(self, issue_id):
        return self.all("SELECT author, body, created_at FROM comments WHERE issue_id=? ORDER BY id", (issue_id,))

    def history(self, issue_id):
        return self.all("SELECT actor, field, old, new, at FROM history WHERE issue_id=? ORDER BY id", (issue_id,))

    # ---- runs ----------------------------------------------------------------
    def runs_for(self, issue_id):
        return self.all("SELECT * FROM runs WHERE issue_id=? ORDER BY attempt", (issue_id,))

    def get_run(self, rid):
        return self.one("SELECT * FROM runs WHERE id=?", (rid,))

    def set_run(self, rid, **fields):
        if not fields:
            return
        keys = list(fields)
        self.run(f"UPDATE runs SET {', '.join(k + '=?' for k in keys)}, updated_at=? WHERE id=?", (*[fields[k] for k in keys], now_ms(), rid))
