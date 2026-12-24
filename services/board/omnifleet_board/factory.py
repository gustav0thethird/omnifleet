"""The factory: tickets -> Omnigent sandbox sessions -> merge requests -> review -> (auto-)merge -> deploy check.

Runs are the only thing that changes state here, and only in `reconcile()`:

  queued --claim--> claimed --Omnigent task created--> running --MR found--> reviewing
     ^                                                     |                    |
     |  retry with backoff (attempts / infra retries)      |                    |-- CI + AI review -> approved: issue in_review, human merges
     +-----------------------------------------------------+                    |-- changes requested -> next attempt on the same branch

Omnigent tasks are named factory:<runId>, so a run that crashed between "created in Omnigent" and
"saved here" is adopted, never re-created.
"""

import hashlib
import json
import re
import secrets
import threading
import time

from . import automerge, deploycheck
from .httpclient import HttpError, request_json
from .review import review as ai_review
from .store import HARNESSES, now_ms

INFRA_RE = re.compile(r"did not create a child pod|sandbox|ECONNREFUSED|ENOTFOUND|connection refused|timed? ?out|aborted|: (50\d|429|0) ", re.I)
PENDING_CI = ("pending", "running", "created", "waiting_for_resource", "preparing")


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:36] or "change"


def sha256(s):
    return hashlib.sha256(s.encode()).hexdigest()


class Factory:
    def __init__(self, store, cfg, omni, git, kube=None, review_fn=ai_review, notify=None, clock=now_ms):
        self.s, self.cfg, self.omni, self.git, self.kube = store, cfg, omni, git, kube
        self.review_fn, self.clock = review_fn, clock
        self._notify = notify or self._webhook
        self._busy = threading.Lock()

    # ---- helpers -------------------------------------------------------------
    def say(self, issue_id, author, body):
        self.s.comment(issue_id, author, body)

    def notify(self, title, body=""):
        try:
            self._notify(title, body)
        except Exception as e:  # a notification must never break the loop
            print(f"[factory] notify failed: {str(e)[:100]}", flush=True)

    def _webhook(self, title, body):
        if self.cfg.notify_webhook:
            request_json("POST", self.cfg.notify_webhook, None, {"text": f"{title}\n{body}".strip()}, timeout=10)

    def allow_repo(self, repo):
        return automerge.repo_allowed(repo, self.cfg.repo_allow, self.cfg.repo_deny)

    def health(self):
        runs = {r["status"]: r["n"] for r in self.s.all("SELECT status, COUNT(*) n FROM runs GROUP BY status")}
        return {
            "omnigent": self.omni.healthy(),
            "identity": bool(self.cfg.act_as),
            "git": self.git.healthy(),
            "review_model": bool(self.cfg.review_enabled and self.cfg.review_model and self.cfg.review_api_key),
            "automerge": self.cfg.automerge,
            "default_harness": self.cfg.default_harness,
            "opencode": bool(self.cfg.opencode_model),
            "runs": runs,
        }

    # ---- 1. Build: queue runs ------------------------------------------------
    def build_issues(self, refs, actor="admin", feedback=None):
        queued, skipped = [], []
        for ref in refs:
            i = self.s.get_issue(ref)
            if not i:
                skipped.append(f"{ref} (not found)")
                continue
            if i["type"] == "epic":
                skipped.append(f"{i['key']} (epics are not built; build their tasks)")
                continue
            if i["status"] in ("done", "cancelled"):
                skipped.append(f"{i['key']} ({i['status']})")
                continue
            if not i["repo"] or not self.allow_repo(i["repo"]):
                skipped.append(f"{i['key']} (repo {i['repo'] or '-'} is not allowed: see board.repoAllow / repoDeny)")
                continue
            last = self.s.one("SELECT * FROM runs WHERE issue_id=? ORDER BY attempt DESC LIMIT 1", (i["id"],))
            attempt = (last["attempt"] if last else 0) + 1
            branch = i["branch"] or f"{self.cfg.branch_prefix}{i['key'].lower()}-{slug(i['title'])}"
            harness = i["harness"] if i["harness"] in HARNESSES else self.cfg.default_harness
            if harness == "opencode" and not self.cfg.opencode_model:
                skipped.append(f"{i['key']} (opencode needs a model: set credentials.litellm.model or runner.opencode.config.model)")
                continue
            try:
                self.s.run(
                    "INSERT INTO runs(id,issue_id,attempt,repo,branch,harness,status,feedback,not_before,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,0,?,?)",
                    (secrets.token_hex(8), i["id"], attempt, i["repo"], branch, harness, "queued", feedback, self.clock(), self.clock()),
                )
            except Exception as e:
                if "UNIQUE" in str(e).upper():
                    skipped.append(f"{i['key']} (already building)")
                    continue
                raise
            self.s.update_issue(i["id"], {"branch": branch, "blocked": False}, actor, force=True)
            if i["status"] in ("backlog",):
                self.s.update_issue(i["id"], {"status": "todo"}, actor, force=True)
            self.say(i["id"], actor, f"Build queued (attempt {attempt}){': ' + feedback if feedback else ''}")
            queued.append(i["key"])
        return {"queued": queued, "skipped": skipped}

    def task_prompt(self, i, r, token):
        prior = ""
        if r["attempt"] > 1:
            prior = (
                f"\nThis is attempt {r['attempt']}. The branch {r['branch']} may already exist with earlier work and an open merge request: "
                f"check it out and continue on it (do not start over or open a second one)."
            )
            if r["feedback"]:
                prior += f"\nFeedback to address:\n{r['feedback']}"
            prior += "\n"
        title = i["title"].replace('"', "'")
        return f"""You are working ticket {i["key"]}: {i["title"]}

Repository: {self.git.clone_url(i["repo"])} (clone it).
Branch: {r["branch"]} (from the default branch). Never push to the default branch.
{prior}
What to do:
{i["description"]}

Done when:
{i["acceptance"] or "The repo's own checks pass."}

Keep the board updated as you work (this ticket only; the token is single-use for this run):
  curl -s -X POST {self.cfg.agent_url} -H 'Authorization: Bearer {token}' -H 'Content-Type: application/json' -d '{{"action":"start","note":"<your plan in one line>"}}'
  ... -d '{{"action":"comment","note":"<progress>"}}'
  ... -d '{{"action":"question","note":"<what you need a human to decide; they answer on the ticket>"}}'
  ... -d '{{"action":"done","mr_url":"<merge request url>","note":"<what changed, how tested>"}}'   (or {{"action":"blocked","note":"<why>"}})

Follow the house rules in /etc/claude-code/CLAUDE.md. Run the repo's checks, then open the merge request (target: the default branch, title: "{i["key"]}: {title}") and describe what changed, how it was tested and anything a human must do. End with one line: MR: <url>  (or BLOCKED: <reason>)."""

    # ---- 2. Attempt bookkeeping ----------------------------------------------
    def end_session(self, r):
        if r.get("conversation"):
            self.omni.end_session(r["conversation"])

    def fail_run(self, r, why, infra=False, now=False):
        """A failed attempt: retry with backoff on the same branch, or block the issue.
        infra / now: not the agent's fault, so it does not use up an attempt (infra is capped)."""
        i = self.s.get_issue(r["issue_id"])
        self.end_session(r)
        scale = self.cfg.backoff_scale
        if infra or now:
            n = (r.get("infra_retries") or 0) + (1 if infra else 0)
            if n > self.cfg.max_infra_retries:
                self.s.set_run(r["id"], status="failed", error=f"infra: {why}", finished_at=self.clock())
                self.s.update_issue(i["id"], {"blocked": True}, "factory", force=True)
                self.say(
                    i["id"],
                    "factory",
                    f"{n} launches in a row failed before the agent started ({why}). Blocked: check Omnigent, the sandbox namespace quota and the cluster, then unblock.",
                )
                self.notify(f"{i['key']} blocked: infrastructure", why)
                return
            delay = 0 if now else [2, 5, 10, 20][min(n - 1, 3)] * 60_000 * scale
            self.s.set_run(
                r["id"],
                status="queued",
                error=f"infra: {why}",
                infra_retries=n,
                omnigent_task=None,
                conversation=None,
                agent_token_hash=None,
                agent_started=None,
                agent_done=None,
                not_before=int(self.clock() + delay),
            )
            self.say(i["id"], "factory", f"Attempt {r['attempt']} could not run ({why}). Retrying{'' if not delay else f' in {round(delay / 60000)} min'}.")
            return
        self.s.set_run(r["id"], status="failed", error=why[:500], finished_at=self.clock())
        if r["attempt"] >= self.cfg.max_attempts:
            self.s.update_issue(i["id"], {"status": "todo", "blocked": True}, "factory", force=True)
            self.say(i["id"], "factory", f"Attempt {r['attempt']} failed: {why}. Out of attempts: blocked until a human looks.")
            self.notify(f"{i['key']} blocked, out of attempts: {i['title']}", why[:400])
            return
        delay = [0, 5 * 60_000, 20 * 60_000][min(r["attempt"], 2)] * scale
        self.say(i["id"], "factory", f"Attempt {r['attempt']} failed: {why}. Next attempt{'' if not delay else f' in {round(delay / 60000)} min'}.")
        self.s.run(
            "INSERT INTO runs(id,issue_id,attempt,repo,branch,harness,status,feedback,not_before,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                secrets.token_hex(8),
                i["id"],
                r["attempt"] + 1,
                r["repo"],
                r["branch"],
                r["harness"],
                "queued",
                r.get("feedback") or why,
                int(self.clock() + delay),
                self.clock(),
                self.clock(),
            ),
        )

    # ---- 3. Start a run ------------------------------------------------------
    def start_run(self, r):
        i = self.s.get_issue(r["issue_id"])
        if not i or i["status"] in ("done", "cancelled"):
            self.s.set_run(r["id"], status="cancelled", finished_at=self.clock())
            return
        token = secrets.token_urlsafe(24)
        cur = self.s.run(
            "UPDATE runs SET status='claimed', agent_token_hash=?, started_at=?, updated_at=? WHERE id=? AND status='queued'",
            (sha256(token), self.clock(), self.clock(), r["id"]),
        )
        if not cur.rowcount:
            return
        r = {**r, "status": "claimed"}
        try:
            prior = self.git.find_mr(r["repo"], r["branch"])
            if prior and prior["state"] == "opened":
                self.s.set_run(r["id"], base_sha=prior["sha"])
        except Exception:
            pass
        try:
            agent = self.omni.agent_for(r["harness"])
            # opencode runs pin the configured provider/model; Claude Code uses its own default (or ANTHROPIC_MODEL).
            model = self.cfg.opencode_model if r["harness"] == "opencode" and self.cfg.opencode_model else None
            created = self.omni.create_task(f"factory:{r['id']}", self.task_prompt(i, r, token), agent, self.cfg.max_cost_usd, r["harness"], model)
            self.s.set_run(r["id"], status="running", omnigent_task=created["id"])
            self.omni.run_task(created["id"])
            self.s.update_issue(i["id"], {"status": "in_progress", "assignee": f"{r['harness']} agent", "blocked": False}, "factory", force=True)
            self.say(i["id"], "factory", f"Attempt {r['attempt']} started: {r['harness']} in an Omnigent sandbox on {r['branch']}.")
        except Exception as e:
            cur = self.s.get_run(r["id"])
            # The agent has not run yet, so whatever stopped the launch is infrastructure.
            if cur["status"] == "claimed":
                self.fail_run(cur, f"could not start: {str(e)[:200]}", infra=True)

    # ---- 4. Review -----------------------------------------------------------
    def review_step(self, r, mr):
        i = self.s.get_issue(r["issue_id"])
        pipe, psha = self.git.pipeline(mr)
        current = pipe != "none" and (not psha or psha == mr["sha"])
        age = self.clock() - (r.get("reviewing_at") or r["updated_at"] or 0)
        if not current and age < self.cfg.ci_wait_ms:
            return "wait"
        if not current:
            pipe = "none"
        if pipe in PENDING_CI and age < self.cfg.ci_wait_ms:
            return "wait"
        ticket = f"{i['key']}: {i['title']}\n\n{i['description']}\n\nAcceptance:\n{i['acceptance'] or '(none given)'}"
        v = self.review_fn(self.cfg, i["key"], ticket, pipe, self.git.diff(mr))
        failed_ci = pipe in ("failed", "canceled")
        unreviewed = v.get("verdict") == "unreviewed"
        want_changes = failed_ci or v.get("verdict") == "changes"
        problems = ([f"CI pipeline {pipe}: fix it"] if failed_ci else []) + list(v.get("problems") or [])
        labels = json.loads(i["labels"] or "[]")
        if unreviewed and not want_changes:
            if "review-skipped" not in labels:
                self.s.update_issue(i["id"], {"labels": labels + ["review-skipped"]}, "factory", force=True)
        elif not want_changes and "review-skipped" in labels:
            # A real approval on a later attempt: the earlier skipped review no longer applies.
            self.s.update_issue(i["id"], {"labels": [x for x in labels if x != "review-skipped"]}, "factory", force=True)
        head = "changes requested" if want_changes else ("NOT REVIEWED (CI only), review fully" if unreviewed else "looks good")
        body = f"**AI review** ({i['key']}, attempt {r['attempt']}): {head}\nCI: {pipe}\n{v.get('summary', '')}" + "".join(f"\n- {p}" for p in problems)
        self.say(i["id"], "reviewer", body)
        try:
            self.git.note(mr, body)
        except Exception:
            pass
        self.s.set_run(r["id"], review_verdict="ci_failed" if failed_ci else "changes" if want_changes else "unreviewed" if unreviewed else "approved")
        if want_changes:
            self.s.set_run(r["id"], feedback="\n".join(problems) or v.get("summary") or "see the review")
            return "changes"
        return "approved"

    # ---- 5. Reconcile --------------------------------------------------------
    def reconcile(self):
        if not self._busy.acquire(blocking=False):
            return
        try:
            for step in (self._adopt, self._running, self._reviewing, self._in_review, self._post_merge, self._deploying, self._epics, self._start_queued):
                try:
                    step()
                except Exception as e:
                    print(f"[factory] {step.__name__}: {str(e)[:200]}", flush=True)
        finally:
            self._busy.release()

    def _adopt(self):
        """Claims that never reached 'running' (crash mid-start): adopt or release."""
        for r in self.s.all("SELECT * FROM runs WHERE status='claimed' AND started_at < ?", (self.clock() - self.cfg.claim_stale_ms,)):
            try:
                t = self.omni.find_task(f"factory:{r['id']}")
            except Exception:
                continue  # Omnigent unreachable: decide later, never guess
            if t:
                self.s.set_run(r["id"], status="running", omnigent_task=t["id"])
            else:
                self.s.set_run(r["id"], status="queued", started_at=None)

    def _running(self):
        for r in self.s.all("SELECT * FROM runs WHERE status='running'"):
            i = self.s.get_issue(r["issue_id"])
            try:
                mr = self.git.find_mr(r["repo"], r["branch"])
            except Exception:
                mr = None
            gone, st = False, None
            if r["omnigent_task"]:
                try:
                    st = self.omni.get_task(r["omnigent_task"])
                except HttpError as e:
                    gone = e.status == 404
                except Exception:
                    pass
            conv = (st or {}).get("last_run_conversation_id")
            if conv and conv != r["conversation"]:
                self.s.set_run(r["id"], conversation=conv)
                r["conversation"] = conv
            started = r["agent_started"] or r["agent_done"]
            if not started and not mr and self.clock() - (r["started_at"] or r["created_at"]) > self.cfg.start_timeout_ms:
                self.fail_run(r, f"the agent had not started after {round(self.cfg.start_timeout_ms / 60000)} min", infra=True)
                continue
            run_done = bool(re.search(r"succe|complet|finish", (st or {}).get("last_run_status") or "", re.I))
            if mr and mr["state"] == "opened" and (r["agent_done"] or (run_done and mr["sha"] != r["base_sha"])):
                # The review only needs the MR, not the sandbox: free the slot now.
                self.end_session(r)
                self.s.set_run(r["id"], status="reviewing", reviewing_at=self.clock())
                self.s.update_issue(i["id"], {"mr_url": mr["url"]}, "factory", force=True)
                self.say(i["id"], "factory", f"Merge request opened: {mr['url']}. Waiting for CI, then the AI review.")
                continue
            status = (st or {}).get("last_run_status") or ""
            if gone:
                self.fail_run(r, "Omnigent deleted the task before it ran (see the Omnigent server log)", infra=not started)
            elif re.search(r"fail|error|cancel", status, re.I):
                self.fail_run(r, f"Omnigent run {status}", infra=(not started) and self._agent_silent(r, status))
            elif self.clock() - (r["started_at"] or r["created_at"]) > self.cfg.run_timeout_ms:
                self.fail_run(r, "no merge request before the time limit")

    def _agent_silent(self, r, status):
        """A failed run whose agent never reported is the sandbox's fault when the session holds nothing from the agent."""
        if INFRA_RE.search(status) or not r["conversation"]:
            return True
        try:
            items = self.omni.items(r["conversation"]).get("data", [])
        except Exception:
            return True
        return not any(x.get("role") != "user" for x in items)

    def _reviewing(self):
        for r in self.s.all("SELECT * FROM runs WHERE status='reviewing'"):
            try:
                mr = self.git.find_mr(r["repo"], r["branch"])
            except Exception:
                continue
            if not mr:
                continue
            i = self.s.get_issue(r["issue_id"])
            if mr["state"] == "merged":
                self.s.set_run(r["id"], status="succeeded", finished_at=self.clock())
                continue
            if mr["state"] == "closed":
                self.s.set_run(r["id"], status="cancelled", finished_at=self.clock())
                self.say(i["id"], "factory", f"{mr['url']} was closed without merging.")
                continue
            try:
                v = self.review_step(r, mr)
            except Exception as e:
                print(f"[factory] review: {str(e)[:150]}", flush=True)
                continue
            if v == "wait":
                continue
            if v == "approved":
                self.s.set_run(r["id"], status="succeeded", finished_at=self.clock())
                if self.cfg.reviewer:
                    try:
                        self.git.assign_reviewer(mr, self.cfg.reviewer)
                    except Exception as e:
                        print(f"[factory] reviewer: {str(e)[:100]}", flush=True)
                self.s.update_issue(i["id"], {"status": "in_review", "assignee": self.cfg.reviewer or None}, "reviewer", force=True)
                self.notify(f"{i['key']} ready for review: {i['title']}", f"CI passed and the AI review is done: {mr['url']}")
            else:
                self.fail_run(self.s.get_run(r["id"]), "review requested changes")

    def _in_review(self):
        for i in self.s.all("SELECT * FROM issues WHERE status='in_review' AND mr_url IS NOT NULL AND branch IS NOT NULL AND repo IS NOT NULL"):
            mr = self.git.find_mr(i["repo"], i["branch"])
            if not mr:
                continue
            if mr["state"] == "merged":
                self.s.update_issue(
                    i["id"],
                    {"status": "done", "resolution": "merged", "merge_sha": mr["merge_sha"], "post_merge": "pending", "merged_at": self.clock()},
                    "factory",
                    force=True,
                )
                self.say(i["id"], "factory", f"Merged: {mr['url']}. Watching the pipeline on the default branch.")
                self.notify(f"{i['key']} merged: {i['title']}", mr["url"])
            elif mr["state"] == "closed":
                self.s.update_issue(i["id"], {"status": "todo", "blocked": True}, "factory", force=True)
                self.say(i["id"], "factory", f"{mr['url']} was closed without merging.")
                self.notify(f"{i['key']} blocked: merge request closed", mr["url"])
            elif self.cfg.automerge and self.allow_repo(i["repo"]) and "review-skipped" not in json.loads(i["labels"] or "[]"):
                # A review that could not run is never an approval, so it is never merged by the factory:
                # a person merges it, or removes the review-skipped label after reviewing it themselves.
                self.automerge_step(i, mr)

    def automerge_step(self, i, mr):
        ms = self.git.merge_state(mr)
        busy = self.s.one("SELECT 1 FROM issues WHERE repo=? AND id!=? AND post_merge IN ('pending','deploying')", (i["repo"], i["id"]))
        ok = True
        if self.cfg.gate_argo and self.kube and self.s.kv_get("argo_baseline") is not None:
            try:
                apps = self.kube.get(f"/apis/argoproj.io/v1alpha1/namespaces/{self.cfg.argo_ns}/applications").get("items", [])
                ok, _ = automerge.cluster_gate(automerge.unhealthy_apps(apps), json.loads(self.s.kv_get("argo_baseline")))
            except Exception:
                ok = True
        state = {
            **ms,
            "repo_busy": bool(busy),
            "cluster_ok": ok,
            "rebased_sha": self.s.kv_get(f"rebased:{i['id']}"),
            "conflict_sha": self.s.kv_get(f"conflict:{i['id']}"),
        }
        action, why = automerge.decide(state)
        if action == "rebase":
            self.s.kv_set(f"rebased:{i['id']}", ms["sha"])
            self.git.rebase(mr)
            self.say(i["id"], "factory", "Auto-merge: asked the git server to bring the branch up to date with the default branch.")
        elif action == "revise":
            self.s.kv_set(f"conflict:{i['id']}", ms["sha"])
            self.s.update_issue(i["id"], {"status": "in_progress"}, "factory", force=True)
            self.build_issues([i["key"]], "factory", f"The branch {why}: merge the default branch into it, resolve the conflicts, run the checks, push.")
        elif action == "retry-pipeline":
            self.git.retry_pipeline(mr)
            self.say(i["id"], "factory", "Auto-merge: the pipeline failed, retried it once.")
        elif action == "merge":
            if self.cfg.gate_argo and self.kube:
                try:
                    apps = self.kube.get(f"/apis/argoproj.io/v1alpha1/namespaces/{self.cfg.argo_ns}/applications").get("items", [])
                    self.s.kv_set("argo_baseline", json.dumps(automerge.unhealthy_apps(apps)))
                except Exception:
                    pass
            self.git.merge(mr, why)
            self.say(i["id"], "factory", f"Auto-merged {mr['url']} at {why[:8]} (CI green on that exact commit, review approved).")

    def _post_merge(self):
        for i in self.s.all("SELECT * FROM issues WHERE post_merge='pending' AND repo IS NOT NULL"):
            if not i["merge_sha"]:
                self.s.update_issue(i["id"], {"post_merge": "unknown"}, "factory", force=True)
                continue
            p = self.git.branch_pipeline(i["repo"], i["merge_sha"])
            if p is None:
                if self.clock() - (i["merged_at"] or 0) > self.cfg.post_merge_wait_ms:
                    self.s.update_issue(i["id"], {"post_merge": "none"}, "factory", force=True)
                    self.say(i["id"], "factory", "No pipeline ran on the merge commit.")
                continue
            status, url, jobs = p
            if status == "pending":
                continue
            real = [j for j in jobs if j not in self.cfg.post_merge_ignore]
            if status == "success" or (status in ("failed", "canceled") and jobs and not real):
                deploys = bool(deploycheck.targets_for(i["repo"], self.cfg.deploy_checks))
                self.s.update_issue(i["id"], {"post_merge": "deploying" if deploys else "passed", "deploy_started_at": self.clock()}, "factory", force=True)
                self.say(i["id"], "factory", f"Pipeline on the default branch passed: {url}" + (". Waiting for the deploy." if deploys else ""))
                continue
            self.s.update_issue(i["id"], {"post_merge": "failed", "status": "todo", "blocked": True}, "factory", force=True)
            self.say(
                i["id"],
                "factory",
                f"The merge broke the default branch: pipeline {status} {url} (failed jobs: {', '.join(real) or 'unknown'}). Reopened and blocked.",
            )
            self.notify(f"{i['key']} broke the default branch: {i['title']}", f"Pipeline {status}: {url}. Decide: fix forward or revert the merge.")

    def _deploying(self):
        for i in self.s.all("SELECT * FROM issues WHERE post_merge='deploying' AND repo IS NOT NULL"):
            targets = deploycheck.targets_for(i["repo"], self.cfg.deploy_checks)
            if not targets or not i["merge_sha"] or not self.kube:
                self.s.update_issue(i["id"], {"post_merge": "passed"}, "factory", force=True)
                continue
            state, reason = deploycheck.check_deploy(
                self.kube,
                targets,
                i["merge_sha"],
                i["merged_at"] or 0,
                i["deploy_started_at"] or i["merged_at"] or self.clock(),
                self.cfg.deploy_wait_ms,
                lambda dep, c, repo=i["repo"]: self.git.contains(repo, dep, c),
                self.cfg.argo_ns,
            )
            if state == "wait":
                continue
            if state == "ok":
                self.s.update_issue(i["id"], {"post_merge": "deployed"}, "factory", force=True)
                self.say(i["id"], "factory", f"Deployed and verified: {reason}.")
                continue
            self.s.update_issue(i["id"], {"post_merge": "deploy_failed", "blocked": True}, "factory", force=True)
            self.say(
                i["id"],
                "factory",
                f"The merge did not deploy cleanly: {reason}\nProposal: revert merge commit {i['merge_sha']} on the default branch. Nothing was reverted; that needs a human.",
            )
            self.notify(f"{i['key']} merged but the deploy failed: {i['title']}", reason[:600])

    def _epics(self):
        for e in self.s.all(
            "SELECT * FROM issues WHERE type='epic' AND status NOT IN ('done','cancelled') AND EXISTS (SELECT 1 FROM issues c WHERE c.parent_id=issues.id)"
        ):
            n = self.s.one("SELECT COUNT(*) n FROM issues WHERE parent_id=? AND status NOT IN ('done','cancelled')", (e["id"],))["n"]
            if not n:
                self.s.update_issue(e["id"], {"status": "done"}, "factory", force=True)

    def _start_queued(self):
        running = lambda: self.s.one("SELECT COUNT(*) n FROM runs WHERE status IN ('claimed','running')")["n"]
        for r in self.s.all("SELECT * FROM runs WHERE status='queued' AND not_before <= ? ORDER BY created_at", (self.clock(),)):
            if running() >= self.cfg.max_running:
                break
            if (
                self.s.one("SELECT COUNT(*) n FROM runs WHERE repo=? AND status IN ('claimed','running') AND id!=?", (r["repo"], r["id"]))["n"]
                >= self.cfg.per_repo
            ):
                continue
            self.start_run(r)

    # ---- 6. Agents update their own ticket (from the sandbox, via the gateway) -
    def agent_update(self, token, body):
        r = self.s.one("SELECT * FROM runs WHERE agent_token_hash=? AND status IN ('claimed','running','reviewing')", (sha256(token),))
        if not r:
            return {"ok": False, "error": "unknown or finished run"}
        i = self.s.get_issue(r["issue_id"])
        who = f"{r['harness']} agent ({i['key']} #{r['attempt']})"
        note = str(body.get("note") or "")[:4000]
        act = body.get("action")
        if act == "start":
            self.s.set_run(r["id"], agent_started=1)
            self.say(i["id"], who, f"Started{': ' + note if note else ''}")
        elif act == "comment":
            if note:
                self.say(i["id"], who, note)
        elif act == "question":
            if not note:
                return {"ok": False, "error": "a question needs a note"}
            self.say(i["id"], who, f"Question: {note}")
            self.notify(f"{i['key']} needs an answer: {i['title']}", note[:600])
        elif act == "blocked":
            self.say(i["id"], who, f"Blocked: {note or 'no reason given'}")
            self.fail_run(r, f"the agent reported it is blocked: {(note or 'no reason given')[:300]}")
        elif act == "done":
            mr = str(body.get("mr_url") or "")
            if mr.startswith(self.cfg.git_web + "/") or mr.startswith("https://github.com/"):
                self.s.update_issue(i["id"], {"mr_url": mr}, who, force=True)
            self.s.set_run(r["id"], agent_done=1)
            self.say(i["id"], who, f"Done{': ' + mr if mr else ''}" + (f"\n{note}" if note else ""))
        else:
            return {"ok": False, "error": "action must be start, comment, question, blocked or done"}
        return {"ok": True, "key": i["key"]}

    def poll_forever(self):
        while True:
            time.sleep(self.cfg.poll_seconds)
            self.reconcile()
