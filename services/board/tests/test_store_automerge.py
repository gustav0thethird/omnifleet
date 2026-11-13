import sqlite3
import unittest

from omnifleet_board import automerge
from omnifleet_board.store import Store


class StoreTests(unittest.TestCase):
    def test_keys_flow_and_history(self):
        s = Store()
        a, b = s.create_issue({"title": "one"}), s.create_issue({"title": "two", "project": "ops"})
        self.assertEqual((a["key"], b["key"]), ("FAC-1", "OPS-1"))
        s.update_issue("FAC-1", {"status": "todo"}, "me")
        with self.assertRaises(ValueError):
            s.update_issue("FAC-1", {"status": "done"})  # todo -> done is not allowed
        s.update_issue("FAC-1", {"status": "done"}, force=True)  # system moves can
        self.assertEqual([h["field"] for h in s.history(a["id"])], ["status", "status"])

    def test_validation(self):
        s = Store()
        for bad in ({"title": " "}, {"title": "x", "type": "saga"}, {"title": "x", "priority": "urgent"}):
            with self.assertRaises(ValueError):
                s.create_issue(bad)

    def test_one_live_run_per_issue(self):
        s = Store()
        i = s.create_issue({"title": "x"})
        ins = "INSERT INTO runs(id,issue_id,attempt,repo,branch,harness,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,0,0)"
        s.run(ins, ("r1", i["id"], 1, "g/r", "b", "claude", "queued"))
        with self.assertRaises(sqlite3.IntegrityError):
            s.run(ins, ("r2", i["id"], 2, "g/r", "b", "claude", "running"))
        s.set_run("r1", status="failed")
        s.run(ins, ("r2", i["id"], 2, "g/r", "b", "claude", "queued"))


class AutomergeTests(unittest.TestCase):
    base = dict(
        draft=False,
        status="mergeable",
        has_conflicts=False,
        diverged=0,
        sha="a",
        pipeline_sha="a",
        pipeline="success",
        repo_busy=False,
        cluster_ok=True,
        rebased_sha=None,
        conflict_sha=None,
    )

    def d(self, **kw):
        return automerge.decide({**self.base, **kw})[0]

    def test_decisions(self):
        self.assertEqual(self.d(), "merge")
        self.assertEqual(self.d(draft=True), "wait")
        self.assertEqual(self.d(repo_busy=True), "wait")
        self.assertEqual(self.d(cluster_ok=False), "wait")
        self.assertEqual(self.d(diverged=2), "rebase")
        self.assertEqual(self.d(diverged=2, rebased_sha="a"), "wait")
        self.assertEqual(self.d(status="conflict", has_conflicts=True), "revise")
        self.assertEqual(self.d(has_conflicts=True, conflict_sha="a"), "wait")
        self.assertEqual(self.d(pipeline_sha="old"), "wait")  # CI result is for another commit
        self.assertEqual(self.d(pipeline="running"), "wait")
        self.assertEqual(self.d(pipeline=None), "wait")
        self.assertEqual(self.d(pipeline="failed"), "retry-pipeline")
        self.assertEqual(self.d(status="blocked"), "wait")

    def test_merge_pins_exact_sha(self):
        self.assertEqual(automerge.decide({**self.base, "sha": "deadbeef", "pipeline_sha": "deadbeef"}), ("merge", "deadbeef"))

    def test_repo_globs(self):
        ok = lambda r: automerge.repo_allowed(r, "team/**,tools/*", "team/secret-*,**/vault")
        self.assertTrue(ok("team/app"))
        self.assertTrue(ok("team/sub/app"))
        self.assertTrue(ok("tools/x"))
        self.assertFalse(ok("tools/x/y"))
        self.assertFalse(ok("team/secret-keys"))
        self.assertFalse(ok("team/sub/vault"))
        self.assertFalse(ok("other/app"))
        self.assertFalse(automerge.repo_allowed("team/app", "", ""))  # empty allow list allows nothing

    def test_cluster_gate(self):
        self.assertEqual(automerge.cluster_gate(["a"], None), (True, []))
        self.assertEqual(automerge.cluster_gate(["a"], ["a"]), (True, []))
        self.assertEqual(automerge.cluster_gate(["a", "b"], ["a"]), (False, ["b"]))
        self.assertEqual(automerge.cluster_gate(["a", "b"], ["a"], ["b"]), (True, []))
        apps = [
            {"metadata": {"name": "x"}, "status": {"sync": {"status": "Synced"}, "health": {"status": "Healthy"}}},
            {"metadata": {"name": "y"}, "status": {"sync": {"status": "OutOfSync"}, "health": {"status": "Healthy"}}},
        ]
        self.assertEqual(automerge.unhealthy_apps(apps), ["y"])


if __name__ == "__main__":
    unittest.main()
