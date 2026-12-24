import json
import re
import unittest

from .fakes import make

OPEN = {
    "url": "https://git.example.com/team/app/-/merge_requests/1",
    "ref": ("team/app", 1),
    "number": 1,
    "state": "opened",
    "sha": "abc",
    "merge_sha": None,
    "draft": False,
}


def ticket(f, **kw):
    return f.s.create_issue({"title": "Add thing", "repo": "team/app", "description": "do it", "acceptance": "tests pass", **kw})


def token_of(f, run_id):
    return re.search(r"Bearer (\S+?)'", f.omni.tasks[f.s.get_run(run_id)["omnigent_task"]]["prompt"]).group(1)


class Harnesses(unittest.TestCase):
    def started_task(self, f, i):
        f.reconcile()
        return f.omni.tasks[f.s.runs_for(i["id"])[0]["omnigent_task"]]

    def test_claude_by_default_with_no_model_pin(self):
        f = make()
        i = ticket(f)
        f.build_issues([i["key"]])
        t = self.started_task(f, i)
        self.assertEqual((t["agent"], t["model"]), ("agent-claude", None))

    def test_opencode_pins_the_litellm_model(self):
        f = make(BOARD_OPENCODE_MODEL="my-coder-model")
        i = ticket(f, harness="opencode")
        f.build_issues([i["key"]])
        t = self.started_task(f, i)
        self.assertEqual((t["agent"], t["model"]), ("agent-opencode", "litellm/my-coder-model"))

    def test_full_provider_model_is_used_as_is(self):
        f = make(BOARD_OPENCODE_MODEL="router/big-model")
        i = ticket(f, harness="opencode")
        f.build_issues([i["key"]])
        self.assertEqual(self.started_task(f, i)["model"], "router/big-model")

    def test_board_default_harness_applies_to_tickets_without_one(self):
        f = make(BOARD_DEFAULT_HARNESS="opencode", BOARD_OPENCODE_MODEL="m")
        i = ticket(f)
        f.build_issues([i["key"]])
        self.assertEqual(self.started_task(f, i)["agent"], "agent-opencode")
        j = ticket(f, harness="claude", repo="team/other")  # perRepo=1: a second repository
        f.build_issues([j["key"]])
        self.assertEqual(self.started_task(f, j)["agent"], "agent-claude")

    def test_opencode_without_a_model_is_refused_not_started(self):
        f = make()
        i = ticket(f, harness="opencode")
        r = f.build_issues([i["key"]])
        self.assertEqual(r["queued"], [])
        self.assertIn("credentials.litellm.model", r["skipped"][0])

    def test_unknown_harness_is_rejected(self):
        f = make()
        with self.assertRaises(ValueError):
            ticket(f, harness="codex")
        i = ticket(f)
        with self.assertRaises(ValueError):
            f.s.update_issue(i["id"], {"harness": "codex"}, "admin")
        self.assertEqual(f.s.update_issue(i["id"], {"harness": None}, "admin")["harness"], None)


class Lifecycle(unittest.TestCase):
    def test_happy_path_to_done(self):
        f = make()
        i = ticket(f)
        self.assertEqual(f.build_issues([i["key"]])["queued"], [i["key"]])
        f.reconcile()
        r = f.s.runs_for(i["id"])[0]
        self.assertEqual(r["status"], "running")
        self.assertEqual(f.s.get_issue(i["key"])["status"], "in_progress")
        prompt = f.omni.tasks[r["omnigent_task"]]["prompt"]
        self.assertIn("https://git.example.com/team/app.git", prompt)
        self.assertIn("Never push to the default branch", prompt)
        # the agent reports in with its run token
        tok = token_of(f, r["id"])
        self.assertTrue(f.agent_update(tok, {"action": "start", "note": "plan"})["ok"])
        f.git.mr = dict(OPEN)
        self.assertTrue(f.agent_update(tok, {"action": "done", "mr_url": OPEN["url"], "note": "ok"})["ok"])
        f.reconcile()  # MR found -> sandbox freed -> CI green + review approves
        self.assertEqual(f.omni.ended, ["conv-t1"])
        self.assertEqual(f.s.get_issue(i["key"])["status"], "in_review")
        self.assertTrue(any("AI review" in n for n in f.git.notes))
        self.assertIn(f"{i['key']} ready for review: Add thing", f.notes_sent)
        # a human merges
        f.git.mr = {**OPEN, "state": "merged", "merge_sha": "m" * 40}
        f.reconcile()
        done = f.s.get_issue(i["key"])
        self.assertEqual((done["status"], done["post_merge"]), ("done", "passed"))  # default-branch CI green

    def test_agent_token_is_scoped_to_its_run(self):
        f = make()
        a, b = ticket(f), ticket(f, title="Other", repo="team/other")
        f.build_issues([a["key"], b["key"]])
        f.reconcile()
        ra, rb = f.s.runs_for(a["id"])[0], f.s.runs_for(b["id"])[0]
        ta = token_of(f, ra["id"])
        f.agent_update(ta, {"action": "comment", "note": "hello"})
        self.assertEqual([c["body"] for c in f.s.comments(a["id"]) if "hello" in c["body"]], ["hello"])
        self.assertFalse([c for c in f.s.comments(b["id"]) if "hello" in c["body"]])  # cannot touch another ticket
        self.assertFalse(f.agent_update("x" * 30, {"action": "comment", "note": "n"})["ok"])
        self.assertFalse(f.agent_update(ta, {"action": "delete-everything"})["ok"])
        f.s.set_run(ra["id"], status="succeeded")
        self.assertFalse(f.agent_update(ta, {"action": "comment", "note": "late"})["ok"])  # token dies with the run
        self.assertNotEqual(ta, token_of(f, rb["id"]))

    def test_done_url_must_be_on_the_configured_git_server(self):
        f = make()
        i = ticket(f)
        f.build_issues([i["key"]])
        f.reconcile()
        tok = token_of(f, f.s.runs_for(i["id"])[0]["id"])
        f.agent_update(tok, {"action": "done", "mr_url": "https://evil.example.org/x"})
        self.assertIsNone(f.s.get_issue(i["key"])["mr_url"])

    def test_repo_policy_and_double_build(self):
        f = make()
        for repo, ok in (("team/app", True), ("other/app", False), ("team/secret-keys", False), (None, False)):
            i = ticket(f, repo=repo)
            self.assertEqual(bool(f.build_issues([i["key"]])["queued"]), ok, repo)
        i = ticket(f)
        f.build_issues([i["key"]])
        self.assertIn("already building", f.build_issues([i["key"]])["skipped"][0])
        e = ticket(f, type="epic")
        self.assertIn("epics", f.build_issues([e["key"]])["skipped"][0])

    def test_changes_requested_retries_on_same_branch_then_blocks(self):
        f = make(BOARD_MAX_ATTEMPTS=2)
        f.review_fn = lambda *a: {"verdict": "changes", "summary": "bad", "problems": ["add tests"]}
        i = ticket(f)
        f.build_issues([i["key"]])
        f.reconcile()
        branch = f.s.runs_for(i["id"])[0]["branch"]
        f.git.mr = dict(OPEN)
        for _ in range(2):
            r = [x for x in f.s.runs_for(i["id"]) if x["status"] == "running"][0]
            f.agent_update(token_of(f, r["id"]), {"action": "done"})
            f.reconcile()
            f.reconcile()
            f.reconcile()  # starts the next attempt when one is queued
        runs = f.s.runs_for(i["id"])
        self.assertEqual([x["attempt"] for x in runs], [1, 2])
        self.assertEqual({x["branch"] for x in runs}, {branch})
        self.assertIn("add tests", runs[1]["feedback"])
        self.assertIn("add tests", f.omni.tasks[runs[1]["omnigent_task"]]["prompt"])
        end = f.s.get_issue(i["key"])
        self.assertEqual(end["blocked"], 1)
        self.assertTrue(any("Out of attempts" in c["body"] for c in f.s.comments(i["id"])))

    def test_unreviewed_is_never_an_approval(self):
        f = make()
        f.review_fn = lambda *a: {"verdict": "unreviewed", "summary": "no model", "problems": []}
        i = ticket(f)
        f.build_issues([i["key"]])
        f.reconcile()
        f.git.mr = dict(OPEN)
        f.agent_update(token_of(f, f.s.runs_for(i["id"])[0]["id"]), {"action": "done"})
        f.reconcile()
        f.reconcile()
        issue = f.s.get_issue(i["key"])
        self.assertEqual(issue["status"], "in_review")
        self.assertIn("review-skipped", json.loads(issue["labels"]))
        self.assertTrue(any("NOT REVIEWED" in n for n in f.git.notes))

    def test_failed_ci_requests_changes(self):
        f = make()
        f.git.pipe = ("failed", "abc")
        i = ticket(f)
        f.build_issues([i["key"]])
        f.reconcile()
        f.git.mr = dict(OPEN)
        f.agent_update(token_of(f, f.s.runs_for(i["id"])[0]["id"]), {"action": "done"})
        f.reconcile()
        f.reconcile()
        self.assertEqual(f.s.runs_for(i["id"])[0]["review_verdict"], "ci_failed")

    def test_ci_for_an_older_head_is_not_trusted(self):
        f = make()
        f.git.pipe = ("success", "old-sha")
        i = ticket(f)
        f.build_issues([i["key"]])
        f.reconcile()
        f.git.mr = dict(OPEN)
        f.agent_update(token_of(f, f.s.runs_for(i["id"])[0]["id"]), {"action": "done"})
        f.reconcile()
        f.reconcile()
        self.assertEqual(f.s.get_run(f.s.runs_for(i["id"])[0]["id"])["status"], "reviewing")  # still waiting for CI on abc


class Infra(unittest.TestCase):
    def test_launch_failure_retries_without_using_an_attempt_then_blocks(self):
        f = make(BOARD_MAX_INFRA_RETRIES=2)
        f.omni.fail_create = True
        i = ticket(f)
        f.build_issues([i["key"]])
        for _ in range(4):
            f.reconcile()
        runs = f.s.runs_for(i["id"])
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["attempt"], 1)
        self.assertEqual(runs[0]["status"], "failed")
        self.assertTrue(f.s.get_issue(i["key"])["blocked"])
        self.assertTrue(any("blocked" in n for n in f.notes_sent))

    def test_recovers_after_infra_failure(self):
        f = make()
        f.omni.fail_create = True
        i = ticket(f)
        f.build_issues([i["key"]])
        f.reconcile()
        self.assertEqual(f.s.runs_for(i["id"])[0]["status"], "queued")
        f.omni.fail_create = False
        f.reconcile()
        self.assertEqual(f.s.runs_for(i["id"])[0]["status"], "running")

    def test_crash_between_create_and_save_is_adopted_not_duplicated(self):
        f = make()
        i = ticket(f)
        f.build_issues([i["key"]])
        r = f.s.runs_for(i["id"])[0]
        f.s.set_run(r["id"], status="claimed", started_at=f.clock() - 200_000)  # claimed, then the process died
        f.omni.create_task(f"factory:{r['id']}", "p", "a", 1, "claude")
        f.reconcile()
        self.assertEqual(f.s.get_run(r["id"])["omnigent_task"], "t1")
        self.assertEqual(len(f.omni.tasks), 1)

    def test_capacity_limits(self):
        f = make(BOARD_MAX_RUNNING=1, BOARD_PER_REPO=1)
        a, b = ticket(f), ticket(f, title="B")
        f.build_issues([a["key"], b["key"]])
        f.reconcile()
        self.assertEqual(sorted(r["status"] for i in (a, b) for r in f.s.runs_for(i["id"])), ["queued", "running"])

    def test_agent_blocked_fails_attempt(self):
        f = make()
        i = ticket(f)
        f.build_issues([i["key"]])
        f.reconcile()
        r = f.s.runs_for(i["id"])[0]
        f.agent_update(token_of(f, r["id"]), {"action": "blocked", "note": "no access to repo"})
        runs = f.s.runs_for(i["id"])
        self.assertEqual([x["status"] for x in runs], ["failed", "queued"])
        self.assertIn("no access to repo", runs[1]["feedback"])


class Merge(unittest.TestCase):
    def in_review(self, **cfg):
        f = make(**cfg)
        i = ticket(f)
        f.build_issues([i["key"]])
        f.reconcile()
        f.git.mr = dict(OPEN)
        f.agent_update(token_of(f, f.s.runs_for(i["id"])[0]["id"]), {"action": "done"})
        f.git.ms["pipeline"] = "running"  # automerge waits for CI on the head
        f.reconcile()
        f.reconcile()
        self.assertEqual(f.s.get_issue(i["key"])["status"], "in_review")
        f.git.ms["pipeline"] = "success"
        return f, i

    def test_automerge_is_off_by_default(self):
        f, i = self.in_review()
        f.reconcile()
        self.assertEqual(f.git.merged, [])

    def test_automerge_merges_the_exact_reviewed_sha_then_verifies(self):
        f, i = self.in_review(BOARD_AUTOMERGE=1)
        f.reconcile()
        self.assertEqual(f.git.merged, ["abc"])
        f.reconcile()  # sees the merge
        self.assertEqual(f.s.get_issue(i["key"])["status"], "done")
        f.reconcile()
        self.assertEqual(f.s.get_issue(i["key"])["post_merge"], "passed")

    def test_automerge_waits_for_pipeline_and_rebases_and_respects_deny(self):
        f, i = self.in_review(BOARD_AUTOMERGE=1)
        f.git.ms["pipeline"] = "running"
        f.reconcile()
        self.assertEqual(f.git.merged, [])
        f.git.ms.update(pipeline="success", diverged=3, status="need_rebase")
        f.reconcile()
        f.reconcile()
        self.assertEqual((f.git.rebased, f.git.merged), (1, []))  # asked once per head
        f.git.ms.update(diverged=0, status="mergeable")
        f.s.update_issue(i["id"], {"repo": "team/secret-keys"}, force=True)
        f.reconcile()
        self.assertEqual(f.git.merged, [])  # deny-listed repo is never auto-merged

    def test_automerge_never_merges_a_skipped_review(self):
        f = make(BOARD_AUTOMERGE=1)
        f.review_fn = lambda *a: {"verdict": "unreviewed", "summary": "no model", "problems": []}
        i = ticket(f)
        f.build_issues([i["key"]])
        f.reconcile()
        f.git.mr = dict(OPEN)
        f.agent_update(token_of(f, f.s.runs_for(i["id"])[0]["id"]), {"action": "done"})
        f.reconcile()
        f.reconcile()
        self.assertEqual(f.s.get_issue(i["key"])["status"], "in_review")
        f.git.ms["pipeline"] = "success"
        f.reconcile()
        f.reconcile()
        self.assertEqual(f.git.merged, [])  # CI is green, auto-merge is on, but nobody reviewed it
        labels = [x for x in json.loads(f.s.get_issue(i["key"])["labels"]) if x != "review-skipped"]
        f.s.update_issue(i["id"], {"labels": labels}, force=True)  # a person reviewed it and cleared the label
        f.reconcile()
        self.assertEqual(f.git.merged, ["abc"])

    def test_a_later_real_approval_clears_review_skipped(self):
        f = make()
        f.review_fn = lambda *a: {"verdict": "approve", "summary": "", "problems": []}
        i = ticket(f)
        f.s.update_issue(i["id"], {"labels": ["review-skipped"]}, force=True)  # left by an earlier attempt
        f.build_issues([i["key"]])
        f.reconcile()
        f.git.mr = dict(OPEN)
        f.agent_update(token_of(f, f.s.runs_for(i["id"])[0]["id"]), {"action": "done"})
        f.reconcile()
        f.reconcile()
        issue = f.s.get_issue(i["key"])
        self.assertEqual(issue["status"], "in_review")
        self.assertNotIn("review-skipped", json.loads(issue["labels"]))

    def test_automerge_sends_conflicts_back_to_the_agent(self):
        f, i = self.in_review(BOARD_AUTOMERGE=1)
        f.git.ms.update(status="conflict", has_conflicts=True)
        f.reconcile()
        self.assertEqual(f.s.get_issue(i["key"])["status"], "in_progress")
        new = f.s.runs_for(i["id"])[-1]
        self.assertEqual(new["attempt"], 2)
        self.assertIn("conflict", new["feedback"])

    def test_post_merge_failure_reopens_and_blocks(self):
        f, i = self.in_review()
        f.git.mr = {**OPEN, "state": "merged", "merge_sha": "m" * 40}
        f.git.branch_ci = ("failed", "http://ci/9", ["build"])
        f.reconcile()
        f.reconcile()
        x = f.s.get_issue(i["key"])
        self.assertEqual((x["status"], x["blocked"], x["post_merge"]), ("todo", 1, "failed"))

    def test_post_merge_ignores_listed_jobs(self):
        f, i = self.in_review(BOARD_POST_MERGE_IGNORE_JOBS="mirror,docs")
        f.git.mr = {**OPEN, "state": "merged", "merge_sha": "m" * 40}
        f.git.branch_ci = ("failed", "http://ci/9", ["mirror"])
        f.reconcile()
        f.reconcile()
        self.assertEqual(f.s.get_issue(i["key"])["post_merge"], "passed")


if __name__ == "__main__":
    unittest.main()
