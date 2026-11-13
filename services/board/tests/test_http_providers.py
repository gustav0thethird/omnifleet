import base64
import hashlib
import hmac
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from omnifleet_board import deploycheck
from omnifleet_board.omnigent import Omnigent, bearer
from omnifleet_board.providers import GitHub, GitLab, make_provider
from omnifleet_board.review import extract_json, review
from omnifleet_board.server import make_handler

from .fakes import cfg, make, stub

ADMIN = "admin-token-for-tests"


def call(base, method, path, body=None, token=ADMIN):
    req = urllib.request.Request(
        base + path, method=method, data=None if body is None else json.dumps(body).encode(), headers={"Authorization": f"Bearer {token}"} if token else {}
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if r.headers.get("Content-Type", "").startswith("application/json") else raw.decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = make()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.f, cls.f.cfg))
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def test_health_is_open_everything_else_needs_the_admin_token(self):
        self.assertEqual(call(self.base, "GET", "/healthz", token=None)[0], 200)
        for path in ("/api/issues", "/api/status"):
            self.assertEqual(call(self.base, "GET", path, token=None)[0], 401)
            self.assertEqual(call(self.base, "GET", path, token="wrong")[0], 401)

    def test_ticket_crud_and_build(self):
        c, i = call(self.base, "POST", "/api/issues", {"title": "T", "repo": "team/web", "description": "d"})
        self.assertEqual(c, 201)
        self.assertEqual(call(self.base, "PATCH", f"/api/issues/{i['key']}", {"status": "todo"})[0], 200)
        self.assertEqual(call(self.base, "PATCH", f"/api/issues/{i['key']}", {"status": "done"})[0], 400)  # workflow
        self.assertEqual(call(self.base, "PATCH", f"/api/issues/{i['key']}", {"merge_sha": "x"})[0], 400)  # not an editable field
        self.assertEqual(call(self.base, "POST", f"/api/issues/{i['key']}/comments", {"body": "hi"})[0], 201)
        c, b = call(self.base, "POST", f"/api/issues/{i['key']}/build", {})
        self.assertEqual(b["queued"], [i["key"]])
        c, d = call(self.base, "GET", f"/api/issues/{i['key']}")
        self.assertEqual(len(d["runs"]), 1)
        self.assertNotIn("agent_token_hash", d["runs"][0])
        self.assertEqual(call(self.base, "POST", "/api/issues", {"title": "bad", "repo": "elsewhere/x"})[0], 400)
        self.assertEqual(call(self.base, "GET", "/api/issues/NOPE-1")[0], 404)
        self.assertEqual(call(self.base, "POST", "/api/issues", {"title": ""})[0], 400)

    def test_agent_endpoint_uses_run_tokens_not_the_admin_token(self):
        self.assertEqual(call(self.base, "POST", "/api/agent", {"action": "start"}, token=ADMIN)[0], 403)
        self.assertEqual(call(self.base, "POST", "/api/agent", {"action": "start"}, token="short")[0], 401)
        self.assertEqual(call(self.base, "POST", "/api/agent", {"action": "start"}, token=None)[0], 401)

    def test_ui_served_at_root_and_prefix(self):
        for p in ("/", "/factory/"):
            c, body = call(self.base, "GET", p, token=None)
            self.assertEqual(c, 200)
            self.assertIn("Factory board", body)
        self.assertEqual(call(self.base, "GET", "/factory/api/issues")[0], 200)

    def test_oversized_and_malformed_bodies(self):
        req = urllib.request.Request(self.base + "/api/issues", method="POST", data=b"not json", headers={"Authorization": f"Bearer {ADMIN}"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        self.assertEqual(e.exception.code, 400)


class ProviderTests(unittest.TestCase):
    def test_gitlab_requests(self):
        mr = {"web_url": "http://g/mr/1", "iid": 1, "project_id": 7, "state": "opened", "sha": "s1", "draft": False}
        srv, base = stub(
            {
                ("GET", "/api/v4/projects/team%2Fapp/merge_requests?source_branch=b"): (200, [mr]),
                ("PUT", "/api/v4/projects/7/merge_requests/1/merge"): (200, {}),
                ("GET", "/api/v4/projects/7/merge_requests/1/changes"): (200, {"changes": [{"new_path": "a.py", "diff": "+x"}]}),
                ("GET", "/api/v4/projects/7/merge_requests/1"): (
                    200,
                    {
                        "sha": "s1",
                        "head_pipeline": {"status": "success", "sha": "s1", "id": 5},
                        "detailed_merge_status": "mergeable",
                        "diverged_commits_count": 0,
                    },
                ),
            }
        )
        g = GitLab(base, "tok")
        m = g.find_mr("team/app", "b")
        self.assertEqual((m["state"], m["sha"], m["number"]), ("opened", "s1", 1))
        self.assertEqual(g.pipeline(m), ("success", "s1"))
        self.assertIn("### a.py", g.diff(m))
        self.assertEqual(g.merge_state(m)["status"], "mergeable")
        g.merge(m, "s1")
        meth, path, headers, body = srv.seen[-1]
        self.assertEqual((meth, body), ("PUT", {"sha": "s1", "should_remove_source_branch": True}))  # pinned to the reviewed sha
        self.assertEqual(headers["private-token"], "tok")

    def test_github_requests(self):
        pr = {"html_url": "http://gh/pr/3", "number": 3, "state": "open", "merged_at": None, "head": {"sha": "h1"}, "draft": False, "mergeable_state": "behind"}
        srv, base = stub(
            {
                ("GET", "/repos/team/app/pulls?head=team%3Ab"): (200, [pr]),
                ("GET", "/repos/team/app/pulls/3"): (200, pr),
                ("GET", "/repos/team/app/commits/h1/check-runs"): (200, {"check_runs": [{"name": "ci", "status": "completed", "conclusion": "success"}]}),
                ("GET", "/repos/team/app/commits/h1/status"): (200, {"state": "success", "statuses": []}),
                ("PUT", "/repos/team/app/pulls/3/merge"): (200, {}),
                ("PUT", "/repos/team/app/pulls/3/update-branch"): (202, {}),
            }
        )
        g = GitHub("https://github.com", "tok", api=base)
        m = g.find_mr("team/app", "b")
        self.assertEqual((m["state"], m["sha"]), ("opened", "h1"))
        self.assertEqual(g.pipeline(m), ("success", "h1"))
        ms = g.merge_state(m)
        self.assertEqual((ms["status"], ms["diverged"]), ("need_rebase", 1))
        g.rebase(m)
        self.assertEqual(srv.seen[-1][3], {"expected_head_sha": "h1"})
        g.merge(m, "h1")
        self.assertEqual(srv.seen[-1][3], {"sha": "h1", "merge_method": "squash"})
        self.assertEqual(srv.seen[-1][2]["authorization"], "Bearer tok")

    def test_github_failed_check_run_is_a_failure(self):
        srv, base = stub(
            {
                ("GET", "/repos/o/r/commits/x/check-runs"): (200, {"check_runs": [{"name": "lint", "status": "completed", "conclusion": "failure"}]}),
                ("GET", "/repos/o/r/commits/x/status"): (200, {"state": "pending", "statuses": []}),
            }
        )
        g = GitHub("https://github.com", "t", api=base)
        self.assertEqual(g._ci("o/r", "x"), ("failed", ["lint"]))
        self.assertEqual(g.branch_pipeline("o/r", "x")[0], "failed")

    def test_provider_choice(self):
        self.assertIsInstance(make_provider("gitlab", "https://gitlab.example.com", "t"), GitLab)
        self.assertEqual(make_provider("gitlab", "https://gitlab.example.com", "t").api, "https://gitlab.example.com/api/v4")
        self.assertEqual(make_provider("github", "https://github.com", "t").api, "https://api.github.com")
        with self.assertRaises(ValueError):
            make_provider("bitbucket", "x", "t")


class OmnigentAndReview(unittest.TestCase):
    def test_bearer_is_a_valid_hs256_jwt(self):
        secret = "ab" * 32
        tok = bearer("me@example.com", secret, now=1000)
        h, b, sig = tok.split(".")
        pad = lambda x: x + "=" * (-len(x) % 4)
        self.assertEqual(json.loads(base64.urlsafe_b64decode(pad(b))), {"sub": "me@example.com", "iat": 1000, "exp": 1300, "provider": "oidc"})
        want = base64.urlsafe_b64encode(hmac.new(bytes.fromhex(secret), f"{h}.{b}".encode(), hashlib.sha256).digest()).rstrip(b"=").decode()
        self.assertEqual(sig, want)

    def test_header_and_oidc_auth(self):
        srv, base = stub({("GET", "/v1/agents"): (200, {"data": [{"id": "A", "harness": "claude-native"}, {"id": "B", "harness": "opencode-native"}]})})
        o = Omnigent(base, "me@example.com", "header", "X-Forwarded-Email")
        self.assertEqual((o.agent_for("claude"), o.agent_for("opencode")), ("A", "B"))
        self.assertEqual(srv.seen[0][2]["x-forwarded-email"], "me@example.com")
        o2 = Omnigent(base, "me@example.com", "oidc", session_secret="cd" * 32)
        o2.agent_for("claude")
        self.assertTrue(srv.seen[-1][2]["authorization"].startswith("Bearer ey"))
        with self.assertRaises(RuntimeError):
            Omnigent(base, "", "header").agent_for("claude")

    def test_review_anthropic_and_openai_formats(self):
        verdict = json.dumps({"verdict": "changes", "summary": "s", "problems": ["p"]})
        srv, base = stub(
            {
                ("POST", "/v1/messages"): (200, {"content": [{"type": "text", "text": f"```json\n{verdict}\n```"}]}),
                ("POST", "/v1/chat/completions"): (200, {"choices": [{"message": {"content": verdict}}]}),
            }
        )
        a = review(cfg(BOARD_REVIEW_BASE_URL=base), "FAC-1", "t", "success", "diff")
        self.assertEqual(a["verdict"], "changes")
        m, path, headers, body = srv.seen[-1]
        self.assertEqual((headers["x-api-key"], body["model"]), ("k", "m"))
        o = review(cfg(BOARD_REVIEW_BASE_URL=base + "/v1", BOARD_REVIEW_FORMAT="openai"), "FAC-1", "t", "success", "diff")
        self.assertEqual(o["problems"], ["p"])
        self.assertEqual(srv.seen[-1][2]["authorization"], "Bearer k")

    def test_review_that_cannot_run_is_unreviewed_not_approved(self):
        for c in (cfg(BOARD_REVIEW_API_KEY=""), cfg(BOARD_REVIEW_ENABLED=0), cfg(BOARD_REVIEW_BASE_URL="http://127.0.0.1:9")):
            self.assertEqual(review(c, "K-1", "t", "success", "d")["verdict"], "unreviewed")
        srv, base = stub({("POST", "/v1/messages"): (200, {"content": [{"type": "text", "text": "looks fine to me"}]})})
        self.assertEqual(review(cfg(BOARD_REVIEW_BASE_URL=base), "K-1", "t", "success", "d")["verdict"], "unreviewed")
        self.assertIsNone(extract_json("no json"))


class FakeKube:
    def __init__(self, deploy, app=None):
        self.deploy, self.app = deploy, app

    def get(self, path):
        if "/deployments/" in path:
            return self.deploy
        if "/applications/" in path:
            return self.app
        return {"items": []}


def deployment(image="reg/app:abc12345", ready=1, want=1, progressing=None):
    conds = [{"type": "Progressing", "status": "False", "reason": "ProgressDeadlineExceeded", "message": "x"}] if progressing else []
    return {
        "metadata": {"generation": 1},
        "spec": {"replicas": want, "selector": {"matchLabels": {"a": "b"}}, "template": {"spec": {"containers": [{"image": image}]}}},
        "status": {
            "observedGeneration": 1,
            "replicas": want,
            "updatedReplicas": ready,
            "readyReplicas": ready,
            "availableReplicas": ready,
            "conditions": conds,
        },
    }


class DeployCheckTests(unittest.TestCase):
    T = {"workload": "app", "namespace": "ns"}
    SHA = "abc12345" + "0" * 32

    def test_targets_for(self):
        raw = json.dumps({"g/r": [{"workload": "w", "namespace": "n"}, {"nope": 1}]})
        self.assertEqual(len(deploycheck.targets_for("g/r", raw)), 1)
        self.assertEqual(deploycheck.targets_for("g/r", "not json"), [])
        self.assertEqual(deploycheck.targets_for("other", raw), [])

    def test_ok_when_image_has_the_merge_and_rollout_complete(self):
        self.assertEqual(deploycheck.check_target(FakeKube(deployment()), self.T, self.SHA, 0)[0], "ok")

    def test_waits_when_old_image_or_rollout_incomplete(self):
        self.assertEqual(deploycheck.check_target(FakeKube(deployment("reg/app:old")), self.T, self.SHA, 0)[0], "wait")
        self.assertEqual(deploycheck.check_target(FakeKube(deployment(ready=0)), self.T, self.SHA, 0)[0], "wait")

    def test_stuck_rollout_fails_and_deadline_turns_waiting_into_failure(self):
        self.assertEqual(deploycheck.check_target(FakeKube(deployment(progressing=True)), self.T, self.SHA, 0)[0], "failed")
        k = FakeKube(deployment("reg/app:old"))
        self.assertEqual(deploycheck.check_deploy(k, [self.T], self.SHA, 0, 10**15, 60_000)[0], "wait")
        self.assertEqual(deploycheck.check_deploy(k, [self.T], self.SHA, 0, 0, 60_000)[0], "failed")

    def test_later_build_that_contains_the_merge_counts(self):
        k = FakeKube(deployment("reg/app:fffffff1"))
        self.assertEqual(deploycheck.check_target(k, self.T, self.SHA, 0, contains=lambda tag, sha: True)[0], "ok")
        self.assertEqual(deploycheck.check_target(k, self.T, self.SHA, 0, contains=lambda tag, sha: False)[0], "wait")

    def test_argo_must_be_healthy_and_synced(self):
        t = {**self.T, "argoApp": "app"}
        app = lambda sync, health, rev="abc12345": {"status": {"sync": {"status": sync, "revision": rev}, "health": {"status": health}}}
        self.assertEqual(deploycheck.check_target(FakeKube(deployment(), app("Synced", "Healthy")), t, self.SHA, 0)[0], "ok")
        self.assertEqual(deploycheck.check_target(FakeKube(deployment(), app("OutOfSync", "Healthy")), t, self.SHA, 0)[0], "wait")
        self.assertEqual(deploycheck.check_target(FakeKube(deployment(), app("Synced", "Degraded")), t, self.SHA, 0)[0], "failed")

    def test_smoke_url(self):
        srv, base = stub({("GET", "/healthz"): (200, {}), ("GET", "/bad"): (500, {})})
        self.assertEqual(deploycheck.check_target(FakeKube(deployment()), {**self.T, "url": base + "/healthz"}, self.SHA, 0)[0], "ok")
        self.assertEqual(deploycheck.check_target(FakeKube(deployment()), {**self.T, "url": base + "/bad"}, self.SHA, 0)[0], "wait")


if __name__ == "__main__":
    unittest.main()
