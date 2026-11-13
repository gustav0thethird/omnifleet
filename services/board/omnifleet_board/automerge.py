"""Auto-merge decisions for factory merge requests. Off unless BOARD_AUTOMERGE=1.

For an issue in review with an open MR, every reconcile pass:
  1. waits while another merge in the same repo is still being verified, so merges
     land one at a time per repo;
  2. optionally (Argo CD) waits while a previously healthy app is unhealthy;
  3. brings the branch up to date with the default branch, once per MR head;
  4. on a conflict, sends the ticket back to its agent to merge the default branch in;
  5. waits for the pipeline on the CURRENT head to pass;
  6. merges that exact sha. The post-merge watcher (and deploy check) then verifies
     the default branch before the next merge in that repo.
A review that requested changes never reaches in_review, so it is never merged here.
"""

PENDING = {"created", "waiting_for_resource", "preparing", "pending", "running", "scheduled", "manual"}


def decide(s):
    """Pure decision: what to do next with this MR. `s` is a dict, see Store/providers.merge_state."""
    if s["draft"]:
        return ("wait", "draft")
    if s["repo_busy"]:
        return ("wait", "another merge in this repo is still being verified")
    if not s["cluster_ok"]:
        return ("wait", "cluster not healthy (a previously healthy Argo app is not)")
    if s["status"] in ("checking", "unchecked", "preparing", "approvals_syncing"):
        return ("wait", f"git server is {s['status']}")
    if s["status"] == "conflict" or s["has_conflicts"]:
        if s["conflict_sha"] == s["sha"]:
            return ("wait", "conflict: the agent is merging the default branch in")
        return ("revise", "conflicts with the default branch")
    if s["diverged"] > 0 or s["status"] == "need_rebase":
        return ("wait", "rebase requested, waiting") if s["rebased_sha"] == s["sha"] else ("rebase", "")
    if s["pipeline_sha"] and s["pipeline_sha"] != s["sha"]:
        return ("wait", "pipeline for the new head has not started")
    if not s["pipeline"] or s["pipeline"] in PENDING:
        return ("wait", f"pipeline {s['pipeline'] or 'not started'}")
    if s["pipeline"] in ("failed", "canceled"):
        return ("retry-pipeline", "")
    if s["status"] != "mergeable":
        return ("wait", f"not mergeable yet ({s['status']})")
    if s["pipeline"] == "success":
        return ("merge", s["sha"])
    return ("wait", f"pipeline {s['pipeline']}")


def unhealthy_apps(apps):
    """Argo CD applications that are not Synced+Healthy right now."""
    out = []
    for a in apps:
        st = a.get("status", {})
        if st.get("sync", {}).get("status") != "Synced" or st.get("health", {}).get("status") != "Healthy":
            out.append(a.get("metadata", {}).get("name", "?"))
    return sorted(out)


def cluster_gate(now, baseline, ignore=()):
    """Every currently unhealthy app must have been unhealthy at the baseline (or be ignored)."""
    if baseline is None:
        return True, []
    allowed = set(baseline) | set(ignore)
    newly = [a for a in now if a not in allowed]
    return not newly, newly


def glob_match(pattern, repo):
    """Repo allow/deny globs: '*' within a path segment, '**' across segments."""
    import re

    rx = re.escape(pattern.strip()).replace(r"\*\*", ".*").replace(r"\*", "[^/]*")
    return re.fullmatch(rx, repo) is not None


def repo_allowed(repo, allow, deny):
    """Deny wins. An empty allow list allows nothing."""
    a = [p for p in (allow or "").split(",") if p.strip()]
    d = [p for p in (deny or "").split(",") if p.strip()]
    return any(glob_match(p, repo) for p in a) and not any(glob_match(p, repo) for p in d)
