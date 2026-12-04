"""HTTP API + UI + the factory poller. Standard library only.

  GET  /healthz                      liveness (no auth)
  POST /api/agent                    agents' ticket updates (per-run token; the sandbox gateway exposes this as /board)
  everything else needs  Authorization: Bearer <BOARD_ADMIN_TOKEN>
  GET  /api/status                   health of Omnigent / Git / review model, run counts
  GET  /api/issues[?status=&project=]   POST /api/issues
  GET  /api/issues/KEY               PATCH /api/issues/KEY        POST /api/issues/KEY/comments
  POST /api/issues/KEY/build         queue a factory run (body: {"feedback": "..."} to ask for changes)
  POST /api/tasks                    create a ticket and queue its run in one call (API-only use)
  GET  /api/tasks/KEY                compact progress of that work: status, MR, runs
  POST /api/mcp                      MCP endpoint (streamable HTTP, JSON-RPC) for other agents
The UI is served at / and /factory/ (behind an ingress path prefix) unless BOARD_UI=0; it asks for
the root token once.
"""

import hmac
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources

from . import roottoken
from .config import Config
from .deploycheck import Kube
from .factory import Factory
from .mcp import Mcp
from .omnigent import Omnigent
from .providers import make_provider
from .store import Store

PREFIX = "/factory"
MAX_BODY = 256 * 1024


def task_view(s, i):
    """The parts of a ticket an API caller needs to follow its work."""
    runs = [
        {k: r[k] for k in ("attempt", "status", "harness", "branch", "review_verdict", "error", "started_at", "updated_at") if k in r}
        for r in s.runs_for(i["id"])
    ]
    keys = ("key", "title", "repo", "status", "blocked", "harness", "branch", "mr_url", "resolution", "merge_sha", "post_merge")
    return {**{k: i.get(k) for k in keys}, "runs": runs}


def make_handler(f, cfg):
    s = f.s
    mcp = Mcp(f, task_view)

    class H(BaseHTTPRequestHandler):
        server_version = "factory-board"

        def log_message(self, _fmt, *_a):
            pass

        def _send(self, code, obj, ctype="application/json"):
            data = obj if isinstance(obj, bytes) else (json.dumps(obj) if ctype == "application/json" else obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype != "application/json" else ""))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'")
            self.end_headers()
            self.wfile.write(data)

        def _path(self):
            p = self.path.split("?")[0]
            if p == PREFIX:
                return None
            if p.startswith(PREFIX + "/"):
                p = p[len(PREFIX) :]
            return p

        def _query(self):
            from urllib.parse import parse_qs

            return {k: v[0] for k, v in parse_qs(self.path.partition("?")[2]).items()}

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise ValueError("body too large")
            if not n:
                return {}
            try:
                b = json.loads(self.rfile.read(n))
            except ValueError:
                raise ValueError("body must be JSON") from None
            if not isinstance(b, dict):
                raise ValueError("body must be a JSON object")
            return b

        def _bearer(self):
            return (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()

        def _admin(self):
            tok = self._bearer()
            if cfg.admin_token and tok and hmac.compare_digest(tok, cfg.admin_token):
                return True
            self._send(401, {"error": "admin token required"})
            return False

        def _dispatch(self, method):
            path = self._path()
            if path is None:
                self.send_response(301)
                self.send_header("Location", PREFIX + "/")
                self.end_headers()
                return
            if method == "GET" and path == "/healthz":
                return self._send(200, {"ok": True})
            if method == "GET" and path in ("/", "/index.html"):
                if not cfg.ui:
                    return self._send(404, {"error": "the UI is disabled (board.ui.enabled=false); use the API under /api"})
                return self._send(200, resources.files("omnifleet_board").joinpath("ui.html").read_text(), "text/html")
            if method == "POST" and path == "/api/agent":
                tok = self._bearer()
                if len(tok) < 20:
                    return self._send(401, {"error": "missing token"})
                r = f.agent_update(tok, self._body())
                return self._send(200 if r["ok"] else (403 if r["error"].startswith("unknown") else 400), r)
            if not self._admin():
                return
            seg = [x for x in path.split("/") if x]
            if seg == ["api", "mcp"]:
                if method != "POST":
                    return self._send(405, {"error": "POST JSON-RPC messages; this server sends no stream"})
                n = int(self.headers.get("Content-Length") or 0)
                if n > MAX_BODY:
                    raise ValueError("body too large")
                try:
                    msg = json.loads(self.rfile.read(n) or b"null")
                except ValueError:
                    return self._send(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
                out = mcp.handle(msg)
                if out is None:
                    self.send_response(202)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                return self._send(200, out)
            if seg[:2] == ["api", "status"] and method == "GET":
                return self._send(200, f.health())
            if seg[:2] == ["api", "tasks"]:
                if len(seg) == 2 and method == "POST":
                    b = self._body()
                    if not b.get("repo"):
                        return self._send(400, {"error": "repo is required"})
                    if not f.allow_repo(b["repo"]):
                        return self._send(400, {"error": f"repo {b['repo']} is not allowed (board.repoAllow / repoDeny)"})
                    i = s.create_issue({k: v for k, v in b.items() if k != "feedback"}, "api")
                    r = f.build_issues([i["key"]], "api", b.get("feedback"))
                    return self._send(201, {"key": i["key"], "queued": i["key"] in r["queued"], "skipped": r["skipped"], "task": task_view(s, i)})
                i = s.get_issue(seg[2]) if len(seg) == 3 else None
                if not i:
                    return self._send(404, {"error": "no such task"})
                if method == "GET":
                    return self._send(200, task_view(s, i))
            if seg[:2] == ["api", "issues"]:
                if len(seg) == 2 and method == "GET":
                    q = self._query()
                    return self._send(200, s.list_issues(q.get("status"), q.get("project")))
                if len(seg) == 2 and method == "POST":
                    b = self._body()
                    if b.get("repo") and not f.allow_repo(b["repo"]):
                        return self._send(400, {"error": f"repo {b['repo']} is not allowed (board.repoAllow / repoDeny)"})
                    return self._send(201, s.create_issue(b, "admin"))
                i = s.get_issue(seg[2]) if len(seg) > 2 else None
                if not i:
                    return self._send(404, {"error": "no such issue"})
                if len(seg) == 3 and method == "GET":
                    return self._send(
                        200,
                        {
                            **i,
                            "comments": s.comments(i["id"]),
                            "history": s.history(i["id"]),
                            "runs": [{k: v for k, v in r.items() if k != "agent_token_hash"} for r in s.runs_for(i["id"])],
                        },
                    )
                if len(seg) == 3 and method == "PATCH":
                    from .store import EDITABLE

                    b = self._body()
                    if any(k not in EDITABLE for k in b):
                        return self._send(400, {"error": f"editable fields: {', '.join(EDITABLE)}"})
                    if b.get("repo") and not f.allow_repo(b["repo"]):
                        return self._send(400, {"error": f"repo {b['repo']} is not allowed"})
                    return self._send(200, s.update_issue(i["id"], b, "admin"))
                if len(seg) == 4 and seg[3] == "comments" and method == "POST":
                    body = str(self._body().get("body") or "").strip()
                    if not body:
                        return self._send(400, {"error": "body is required"})
                    s.comment(i["id"], "admin", body)
                    return self._send(201, {"ok": True})
                if len(seg) == 4 and seg[3] == "build" and method == "POST":
                    fb = self._body().get("feedback")
                    return self._send(200, f.build_issues([i["key"]], "admin", fb))
            return self._send(404, {"error": "not found"})

        def _guard(self, method):
            try:
                self._dispatch(method)
            except ValueError as e:
                self._send(400, {"error": str(e)})
            except KeyError:
                self._send(404, {"error": "not found"})
            except Exception as e:  # never leak internals to the client
                print(f"[board] {method} {self.path.split('?')[0]}: {e!r}", file=sys.stderr, flush=True)
                self._send(500, {"error": "internal error"})

        def do_GET(self):
            self._guard("GET")

        def do_POST(self):
            self._guard("POST")

        def do_PATCH(self):
            self._guard("PATCH")

    return H


def build(env=None):
    cfg = Config(env)
    kube = Kube() if os.path.exists("/var/run/secrets/kubernetes.io/serviceaccount/token") else None
    if not cfg.admin_token and cfg.root_token_secret and kube:
        cfg.admin_token = roottoken.seed(kube, roottoken.namespace(), cfg.root_token_secret)
    if not cfg.admin_token:
        sys.exit("no root token: set BOARD_ADMIN_TOKEN, or BOARD_ROOT_TOKEN_SECRET to have one generated in-cluster")
    store = Store(cfg.db)
    omni = Omnigent(cfg.omnigent_url, cfg.act_as, cfg.auth_mode, cfg.auth_header, cfg.session_secret)
    git = make_provider(cfg.git_provider, cfg.git_web, cfg.git_token, cfg.git_api)
    return cfg, Factory(store, cfg, omni, git, kube)


def main():
    cfg, f = build()
    threading.Thread(target=f.poll_forever, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", cfg.port), make_handler(f, cfg))
    print(f"factory-board listening on :{cfg.port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
