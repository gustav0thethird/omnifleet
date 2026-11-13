import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from omnifleet_board.config import Config
from omnifleet_board.factory import Factory
from omnifleet_board.store import Store


class FakeOmni:
    def __init__(self):
        self.tasks, self.ended, self.fail_create = {}, [], False

    def healthy(self):
        return True

    def agent_for(self, h):
        return f"agent-{h}"

    def create_task(self, name, prompt, agent, cost, harness, model=None):
        if self.fail_create:
            raise RuntimeError("did not create a child pod")
        t = {
            "id": f"t{len(self.tasks) + 1}",
            "name": name,
            "prompt": prompt,
            "agent": agent,
            "model": model,
            "last_run_status": None,
            "last_run_conversation_id": None,
        }
        self.tasks[t["id"]] = t
        return t

    def find_task(self, name):
        return next((t for t in self.tasks.values() if t["name"] == name), None)

    def run_task(self, tid):
        self.tasks[tid]["last_run_conversation_id"] = f"conv-{tid}"

    def get_task(self, tid):
        return self.tasks[tid]

    def items(self, conv, limit=30):
        return {"data": [{"role": "assistant"}]}

    def end_session(self, conv):
        self.ended.append(conv)


class FakeGit:
    name = "fake"

    def __init__(self):
        self.mr, self.pipe, self.diffs, self.notes, self.merged, self.rebased = None, ("success", None), "diff", [], [], 0
        self.branch_ci = ("success", "http://ci/1", [])
        self.ms = {"draft": False, "status": "mergeable", "has_conflicts": False, "diverged": 0, "sha": "abc", "pipeline_sha": "abc", "pipeline": "success"}

    def clone_url(self, repo):
        return f"https://git.example.com/{repo}.git"

    def healthy(self):
        return True

    def find_mr(self, repo, branch):
        return dict(self.mr) if self.mr else None

    def pipeline(self, mr):
        return self.pipe

    def diff(self, mr):
        return self.diffs

    def note(self, mr, body):
        self.notes.append(body)

    def assign_reviewer(self, mr, u):
        self.notes.append(f"reviewer {u}")

    def merge_state(self, mr):
        return dict(self.ms)

    def rebase(self, mr):
        self.rebased += 1

    def retry_pipeline(self, mr):
        self.retried = True

    def merge(self, mr, sha):
        self.merged.append(sha)
        self.mr = {**self.mr, "state": "merged", "merge_sha": "m" * 40}

    def branch_pipeline(self, repo, sha):
        return self.branch_ci

    def contains(self, repo, d, c):
        return True


def cfg(**over):
    env = {
        "BOARD_ADMIN_TOKEN": "admin-token-for-tests",
        "OMNIGENT_ACT_AS": "board@example.com",
        "BOARD_GIT_WEB": "https://git.example.com",
        "BOARD_REPO_ALLOW": "team/**",
        "BOARD_REPO_DENY": "team/secret-*",
        "BOARD_REVIEW_MODEL": "m",
        "BOARD_REVIEW_API_KEY": "k",
        "BOARD_BACKOFF_SCALE": "0",
    }
    env.update({k: str(v) for k, v in over.items()})
    return Config(env)


class Clock:
    def __init__(self):
        self.t = 1_000_000_000

    def __call__(self):
        return self.t


def make(**over):
    clock = Clock()
    notes = []
    f = Factory(
        Store(),
        cfg(**over),
        FakeOmni(),
        FakeGit(),
        review_fn=lambda c, k, t, p, d: {"verdict": "approve", "summary": "fine", "problems": []},
        notify=lambda t, b: notes.append(t),
        clock=clock,
    )
    f.clock_obj, f.notes_sent = clock, notes
    return f


class Stub(BaseHTTPRequestHandler):
    """A scripted HTTP server: Stub.routes maps (METHOD, path-prefix) -> (status, json) and records requests."""

    def log_message(self, *a):
        pass

    def _do(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else None
        self.server.seen.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        for (m, prefix), resp in self.server.routes.items():
            if m == self.command and self.path.startswith(prefix):
                code, obj = resp(body) if callable(resp) else resp
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
        self.send_response(404)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _do


def stub(routes):
    srv = HTTPServer(("127.0.0.1", 0), Stub)
    srv.routes, srv.seen = routes, []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}"
