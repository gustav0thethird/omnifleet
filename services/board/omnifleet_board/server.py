"""HTTP API + UI + the factory poller. Standard library only.

  GET  /healthz                      liveness (no auth)
  POST /api/agent                    agents' ticket updates (per-run token; the sandbox gateway exposes this as /board)
  everything else needs  Authorization: Bearer <BOARD_ADMIN_TOKEN>
  GET  /api/status                   health of Omnigent / Git / review model, run counts
  GET  /api/issues[?status=&project=]   POST /api/issues
  GET  /api/issues/KEY               PATCH /api/issues/KEY        POST /api/issues/KEY/comments
  POST /api/issues/KEY/build         queue a factory run (body: {"feedback": "..."} to ask for changes)
The UI is served at / and /factory/ (behind an ingress path prefix); it asks for the admin token once.
"""

import hmac
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources

from .config import Config
from .deploycheck import Kube
from .factory import Factory
from .omnigent import Omnigent
from .providers import make_provider
from .store import Store

PREFIX = "/factory"
MAX_BODY = 256 * 1024


def make_handler(f, cfg):
    s = f.s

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
            if seg[:2] == ["api", "status"] and method == "GET":
                return self._send(200, f.health())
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
    if not cfg.admin_token:
        sys.exit("BOARD_ADMIN_TOKEN is not set")
    store = Store(cfg.db)
    omni = Omnigent(cfg.omnigent_url, cfg.act_as, cfg.auth_mode, cfg.auth_header, cfg.session_secret)
    git = make_provider(cfg.git_provider, cfg.git_web, cfg.git_token, cfg.git_api)
    kube = Kube() if os.path.exists("/var/run/secrets/kubernetes.io/serviceaccount/token") else None
    return cfg, Factory(store, cfg, omni, git, kube)


def main():
    cfg, f = build()
    threading.Thread(target=f.poll_forever, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", cfg.port), make_handler(f, cfg))
    print(f"factory-board listening on :{cfg.port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
