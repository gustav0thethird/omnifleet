"""Root-token seeding (generate mode) and API-only use."""

import base64
import threading
import unittest
from http.server import ThreadingHTTPServer

from omnifleet_board import roottoken, server
from omnifleet_board.deploycheck import KubeError
from omnifleet_board.server import make_handler

from .fakes import make
from .test_http_providers import call


class FakeKube:
    """Secrets in one namespace; `race` makes the first create lose to another start."""

    def __init__(self, secrets=None, race=False):
        self.secrets, self.race, self.created = dict(secrets or {}), race, []

    def get(self, path):
        name = path.rsplit("/", 1)[-1]
        if name not in self.secrets:
            raise KubeError(path, 404)
        return {"data": self.secrets[name]}

    def post(self, path, body):
        name = body["metadata"]["name"]
        if self.race:
            self.race = False
            self.secrets[name] = {"BOARD_ADMIN_TOKEN": base64.b64encode(b"theirs-" + b"x" * 40).decode()}
            raise KubeError(path, 409)
        if name in self.secrets:
            raise KubeError(path, 409)
        self.created.append(body)
        self.secrets[name] = {k: base64.b64encode(v.encode()).decode() for k, v in body["stringData"].items()}
        return body


class RootToken(unittest.TestCase):
    def test_first_start_generates_and_later_starts_reuse(self):
        kube, logs = FakeKube(), []
        first = roottoken.seed(kube, "factory", "factory-board-root", logs.append)
        self.assertGreaterEqual(len(first), 40)
        self.assertEqual(kube.created[0]["metadata"]["namespace"], "factory")
        self.assertTrue(any("kubectl -n factory get secret factory-board-root" in line for line in logs))
        self.assertFalse(any(first in line for line in logs), "the token must never be logged")
        self.assertEqual(roottoken.seed(kube, "factory", "factory-board-root", logs.append), first)
        self.assertEqual(len(kube.created), 1)

    def test_losing_the_create_race_uses_the_winner(self):
        tok = roottoken.seed(FakeKube(race=True), "factory", "factory-board-root", lambda _: None)
        self.assertTrue(tok.startswith("theirs-"))

    def test_existing_secret_without_the_key_is_an_error_not_overwritten(self):
        kube = FakeKube({"factory-board-root": {"OTHER": "eA=="}})
        with self.assertRaises(SystemExit):
            roottoken.seed(kube, "factory", "factory-board-root", lambda _: None)
        self.assertEqual(kube.created, [])

    def test_other_errors_propagate(self):
        class Forbidden(FakeKube):
            def get(self, path):
                raise KubeError(path, 403)

        with self.assertRaises(KubeError):
            roottoken.seed(Forbidden(), "factory", "x", lambda _: None)

    def test_build_refuses_to_start_without_any_token(self):
        with self.assertRaises(SystemExit):
            server.build({"BOARD_DB": ":memory:"})


class ApiOnly(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = make(BOARD_UI="0")
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.f, cls.f.cfg))
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def test_ui_is_off_api_is_on(self):
        self.assertEqual(call(self.base, "GET", "/", token=None)[0], 404)
        self.assertEqual(call(self.base, "GET", "/api/status")[0], 200)

    def test_task_in_one_call_then_follow_it(self):
        c, t = call(self.base, "POST", "/api/tasks", {"title": "Add a badge", "repo": "team/web", "acceptance": "badge shows"})
        self.assertEqual(c, 201)
        self.assertTrue(t["queued"])
        self.assertEqual(t["task"]["runs"][0]["status"], "queued")
        c, v = call(self.base, "GET", f"/api/tasks/{t['key']}")
        self.assertEqual((c, v["key"], v["repo"]), (200, t["key"], "team/web"))
        self.assertNotIn("agent_token_hash", v["runs"][0])

    def test_task_needs_an_allowed_repo_and_a_token(self):
        self.assertEqual(call(self.base, "POST", "/api/tasks", {"title": "x"})[0], 400)
        self.assertEqual(call(self.base, "POST", "/api/tasks", {"title": "x", "repo": "elsewhere/x"})[0], 400)
        self.assertEqual(call(self.base, "POST", "/api/tasks", {"title": "x", "repo": "team/web"}, token=None)[0], 401)
        self.assertEqual(call(self.base, "GET", "/api/tasks/NOPE-9")[0], 404)


if __name__ == "__main__":
    unittest.main()
