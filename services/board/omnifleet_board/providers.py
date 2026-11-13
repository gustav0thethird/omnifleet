"""Git providers. One interface, GitLab and GitHub implementations; the user brings the token.

A merge request is a dict: {url, ref, number, state: opened|merged|closed, sha, merge_sha, draft}
`ref` is whatever the provider needs to address it again (project path + number).
"""

import urllib.parse

from .httpclient import request_json


def q(s):
    return urllib.parse.quote(str(s), safe="")


class GitLab:
    name = "gitlab"

    def __init__(self, web, token, api=""):
        self.web = web.rstrip("/")
        self.api = (api or f"{self.web}/api/v4").rstrip("/")
        self.token = token

    def _c(self, method, path, body=None):
        if not self.token:
            raise RuntimeError("no Git token for the board (BOARD_GIT_TOKEN)")
        return request_json(method, self.api + path, {"PRIVATE-TOKEN": self.token}, body, timeout=20)

    def clone_url(self, repo):
        return f"{self.web}/{repo}.git"

    def healthy(self):
        try:
            self._c("GET", "/user")
            return True
        except Exception:
            return False

    def find_mr(self, repo, branch):
        mrs = self._c("GET", f"/projects/{q(repo)}/merge_requests?source_branch={q(branch)}&order_by=created_at")
        mr = next((m for m in mrs if m["state"] == "opened"), mrs[0] if mrs else None)
        if not mr:
            return None
        state = {"opened": "opened", "merged": "merged"}.get(mr["state"], "closed")
        return {
            "url": mr["web_url"],
            "ref": (repo, mr["iid"], mr["project_id"]),
            "number": mr["iid"],
            "state": state,
            "sha": mr["sha"],
            "merge_sha": mr.get("squash_commit_sha") or mr.get("merge_commit_sha"),
            "draft": bool(mr.get("draft") or mr.get("work_in_progress")),
        }

    def _mr_path(self, mr):
        return f"/projects/{mr['ref'][2]}/merge_requests/{mr['number']}"

    def pipeline(self, mr):
        """(status, sha) of the MR's head pipeline: pending|running|success|failed|canceled|none."""
        full = self._c("GET", self._mr_path(mr))
        p = full.get("head_pipeline")
        if not p:
            return "none", None
        return {
            "created": "pending",
            "waiting_for_resource": "pending",
            "preparing": "pending",
            "scheduled": "pending",
            "manual": "pending",
            "pending": "pending",
            "running": "running",
            "success": "success",
            "skipped": "success",
            "failed": "failed",
            "canceled": "canceled",
        }.get(p["status"], p["status"]), p.get("sha")

    def diff(self, mr):
        ch = self._c("GET", self._mr_path(mr) + "/changes").get("changes", [])
        return "\n".join(f"### {c['new_path']}\n{c['diff']}" for c in ch)

    def note(self, mr, body):
        self._c("POST", self._mr_path(mr) + "/notes", {"body": body})

    def assign_reviewer(self, mr, username):
        users = self._c("GET", f"/users?username={q(username)}")
        if users:
            self._c("PUT", self._mr_path(mr), {"reviewer_ids": [users[0]["id"]]})

    def merge_state(self, mr):
        f = self._c("GET", self._mr_path(mr) + "?with_merge_status_recheck=true&include_diverged_commits_count=true")
        p = f.get("head_pipeline") or {}
        return {
            "draft": bool(f.get("draft")),
            "status": f.get("detailed_merge_status") or f.get("merge_status", ""),
            "has_conflicts": bool(f.get("has_conflicts")),
            "diverged": f.get("diverged_commits_count") or 0,
            "sha": f["sha"],
            "pipeline_sha": p.get("sha"),
            "pipeline": self._norm_pipeline(p.get("status")),
        }

    @staticmethod
    def _norm_pipeline(s):
        return {None: None, "skipped": "success"}.get(s, s)

    def rebase(self, mr):
        self._c("PUT", self._mr_path(mr) + "/rebase")

    def retry_pipeline(self, mr):
        p = self._c("GET", self._mr_path(mr)).get("head_pipeline")
        if p:
            self._c("POST", f"/projects/{mr['ref'][2]}/pipelines/{p['id']}/retry")

    def merge(self, mr, sha):
        self._c("PUT", self._mr_path(mr) + "/merge", {"sha": sha, "should_remove_source_branch": True})

    def branch_pipeline(self, repo, sha):
        """CI on a commit of the default branch: (status, url, failed_jobs) or None if none ran."""
        pls = self._c("GET", f"/projects/{q(repo)}/pipelines?sha={sha}&per_page=5")
        if not pls:
            return None
        p = pls[0]
        status = {"success": "success", "failed": "failed", "canceled": "canceled", "skipped": "success"}.get(p["status"], "pending")
        jobs = []
        if status in ("failed", "canceled"):
            js = self._c("GET", f"/projects/{q(repo)}/pipelines/{p['id']}/jobs?scope[]=failed&per_page=100")
            jobs = [j["name"] for j in js if not j.get("allow_failure")]
        return status, p.get("web_url", ""), jobs

    def contains(self, repo, deployed, commit):
        mb = self._c("GET", f"/projects/{q(repo)}/repository/merge_base?refs[]={q(deployed)}&refs[]={q(commit)}")
        return bool(mb.get("id")) and mb["id"].lower().startswith(commit[:7].lower())


class GitHub:
    name = "github"

    def __init__(self, web, token, api=""):
        self.web = web.rstrip("/")
        self.api = (api or ("https://api.github.com" if "github.com" in self.web else f"{self.web}/api/v3")).rstrip("/")
        self.token = token

    def _c(self, method, path, body=None):
        if not self.token:
            raise RuntimeError("no Git token for the board (BOARD_GIT_TOKEN)")
        h = {"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        return request_json(method, self.api + path, h, body, timeout=20)

    def clone_url(self, repo):
        return f"{self.web}/{repo}.git"

    def healthy(self):
        try:
            self._c("GET", "/rate_limit")
            return True
        except Exception:
            return False

    def _pr(self, mr):
        return self._c("GET", f"/repos/{mr['ref'][0]}/pulls/{mr['number']}")

    def find_mr(self, repo, branch):
        owner = repo.split("/")[0]
        prs = self._c("GET", f"/repos/{repo}/pulls?head={q(owner + ':' + branch)}&state=all&sort=created&direction=desc")
        pr = next((p for p in prs if p["state"] == "open"), prs[0] if prs else None)
        if not pr:
            return None
        state = "opened" if pr["state"] == "open" else ("merged" if pr.get("merged_at") else "closed")
        return {
            "url": pr["html_url"],
            "ref": (repo, pr["number"]),
            "number": pr["number"],
            "state": state,
            "sha": pr["head"]["sha"],
            "merge_sha": pr.get("merge_commit_sha") if state == "merged" else None,
            "draft": bool(pr.get("draft")),
        }

    def _ci(self, repo, sha):
        """Combine check runs and commit statuses on a sha: pending|running|success|failed|none."""
        runs = self._c("GET", f"/repos/{repo}/commits/{sha}/check-runs?per_page=100").get("check_runs", [])
        st = self._c("GET", f"/repos/{repo}/commits/{sha}/status")
        bad = [r["name"] for r in runs if r["status"] == "completed" and r["conclusion"] not in ("success", "neutral", "skipped")]
        if bad or st.get("state") in ("failure", "error"):
            return "failed", bad
        if any(r["status"] != "completed" for r in runs) or (st.get("statuses") and st.get("state") == "pending"):
            return "running", []
        if not runs and not st.get("statuses"):
            return "none", []
        return "success", []

    def pipeline(self, mr):
        pr = self._pr(mr)
        return self._ci(mr["ref"][0], pr["head"]["sha"])[0], pr["head"]["sha"]

    def diff(self, mr):
        files = self._c("GET", f"/repos/{mr['ref'][0]}/pulls/{mr['number']}/files?per_page=100")
        return "\n".join(f"### {f['filename']}\n{f.get('patch', '')}" for f in files)

    def note(self, mr, body):
        self._c("POST", f"/repos/{mr['ref'][0]}/issues/{mr['number']}/comments", {"body": body})

    def assign_reviewer(self, mr, username):
        self._c("POST", f"/repos/{mr['ref'][0]}/pulls/{mr['number']}/requested_reviewers", {"reviewers": [username]})

    def merge_state(self, mr):
        pr = self._pr(mr)
        ms = pr.get("mergeable_state") or "unknown"
        status = {"clean": "mergeable", "dirty": "conflict", "behind": "need_rebase", "unknown": "checking"}.get(ms, ms)
        pipe, _ = self._ci(mr["ref"][0], pr["head"]["sha"])
        return {
            "draft": bool(pr.get("draft")),
            "status": status,
            "has_conflicts": ms == "dirty",
            "diverged": 1 if ms == "behind" else 0,
            "sha": pr["head"]["sha"],
            "pipeline_sha": pr["head"]["sha"],
            "pipeline": None if pipe == "none" else pipe,
        }

    def rebase(self, mr):
        # GitHub's closest equivalent: merge the base branch into the PR branch.
        self._c("PUT", f"/repos/{mr['ref'][0]}/pulls/{mr['number']}/update-branch", {"expected_head_sha": mr["sha"]})

    def retry_pipeline(self, mr):
        runs = self._c("GET", f"/repos/{mr['ref'][0]}/actions/runs?head_sha={mr['sha']}&status=failure").get("workflow_runs", [])
        for r in runs[:3]:
            self._c("POST", f"/repos/{mr['ref'][0]}/actions/runs/{r['id']}/rerun-failed-jobs")

    def merge(self, mr, sha):
        self._c("PUT", f"/repos/{mr['ref'][0]}/pulls/{mr['number']}/merge", {"sha": sha, "merge_method": "squash"})
        # Branch cleanup: enable "Automatically delete head branches" in the repository settings.

    def branch_pipeline(self, repo, sha):
        status, bad = self._ci(repo, sha)
        if status == "none":
            return None
        return {"running": "pending"}.get(status, status), f"{self.web}/{repo}/commit/{sha}/checks", bad

    def contains(self, repo, deployed, commit):
        c = self._c("GET", f"/repos/{repo}/compare/{q(commit)}...{q(deployed)}")
        return c.get("status") in ("ahead", "identical")


def make_provider(kind, web, token, api=""):
    if kind == "gitlab":
        return GitLab(web, token, api)
    if kind == "github":
        return GitHub(web, token, api)
    raise ValueError("BOARD_GIT_PROVIDER must be gitlab or github")
