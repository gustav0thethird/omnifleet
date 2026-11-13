# AUDIT (security review of this file; redo it whenever the file changes):
#   * Scope: deletes only Jobs matching SELECTOR in the one NAMESPACE it is given, with the verbs the
#     reaper Role grants (list/delete jobs); it never creates or edits anything.
#   * Fail safe: if the live-session lookup fails, live=None and ONLY the age backstop runs. An unknown
#     session state is never read as "no sessions", so a database outage cannot reap running work.
#   * The database is opened read-only (default_transaction_read_only=on); no secret is printed.
#   * Exit code is non-zero when the lookup or any delete fails, so the CronJob shows red.
#   * Tests: tests/test_reaper.py covers the age, orphan and lookup-failure paths (run in CI, job board-tests).
"""Sandbox Job reaper (CronJob, server image, stdlib + the server's psycopg).

Deletes sandbox Jobs that are past MAX_AGE_S, and Jobs older than ORPHAN_MIN_AGE_S
whose host has no live Omnigent session.

Identity mapping (omnigent v0.20.0, onboarding/sandboxes/kubernetes.py): the Job's
metadata.name is the id minted by KubernetesSandboxLauncher.provision() and passed
to start_host(sandbox_id=...) as job_name, and the server stores that same string
in hosts.sandbox_id. So Job name == hosts.sandbox_id.

A session is live while its omnigent_conversation_metadata row exists: that row is
paired 1-to-1 with the conversation and deleted with it (there is no ended flag;
"archived" lives on conversations and only hides a session from the sidebar).
"""

import json
import os
import re
import ssl
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone

SELECTOR = "app.kubernetes.io/managed-by=omnigent,omnigent.ai/role=sandbox-host"

LIVE_SQL = (
    "SELECT h.sandbox_id FROM hosts h WHERE h.sandbox_id IS NOT NULL AND h.deleted_at IS NULL "
    "AND EXISTS (SELECT 1 FROM omnigent_conversation_metadata m "
    "WHERE m.workspace_id = h.workspace_id AND m.host_id = h.host_id)"
)


def normalize_db_url(url):
    """Turn a SQLAlchemy URL (postgresql+psycopg://, postgres+asyncpg://, ...) into a libpq URL."""
    out, n = re.subn(r"^(postgres(?:ql)?)(\+[A-Za-z0-9_]+)?://", "postgresql://", url.strip(), count=1)
    if not n:
        raise ValueError("DATABASE_URL is not a postgres URL")
    return out


def live_sandboxes(database_url, connect=None):
    """Return the set of sandbox ids (Job names) that still have a session bound.

    Raises on any failure: the caller must never read "unknown" as "no sessions".
    """
    if connect is None:
        import psycopg  # ships in the server image (the server connects with the same URL)

        connect = psycopg.connect
    url = normalize_db_url(database_url)
    with connect(url, connect_timeout=10, options="-c default_transaction_read_only=on") as c:
        return {r[0] for r in c.execute(LIVE_SQL).fetchall()}


def job_age_s(job, now):
    ts = job["metadata"]["creationTimestamp"]
    return (now - datetime.fromisoformat(ts.replace("Z", "+00:00"))).total_seconds()


def select_deletions(jobs, live, now, max_age, orphan_age):
    """Return [(job_name, reason)]. live=None means the session lookup failed: age only."""
    out = []
    for j in jobs:
        name = j["metadata"]["name"]
        age = job_age_s(j, now)
        if age >= max_age:
            out.append((name, "age %dh >= max" % (age // 3600)))
        elif live is not None and age >= orphan_age and name not in live:
            out.append((name, "no live session, age %dm" % (age // 60)))
    return out


def main(env=os.environ, now=None, live_fn=live_sandboxes, call=None):
    sa = "/var/run/secrets/kubernetes.io/serviceaccount/"
    ns, max_age = env["NAMESPACE"], int(env["MAX_AGE_S"])
    orphan_age = int(env["ORPHAN_MIN_AGE_S"])
    base = "https://%s:%s/apis/batch/v1/namespaces/%s/jobs" % (env["KUBERNETES_SERVICE_HOST"], env["KUBERNETES_SERVICE_PORT"], ns)
    if call is None:
        ctx = ssl.create_default_context(cafile=sa + "ca.crt")
        with open(sa + "token") as f:
            tok = f.read().strip()

        def call(url, method="GET", body=None):
            req = urllib.request.Request(url, method=method, data=body, headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"})
            return json.load(urllib.request.urlopen(req, context=ctx, timeout=20))

    now, failed = now or datetime.now(timezone.utc), 0
    jobs = call(base + "?labelSelector=" + urllib.parse.quote(SELECTOR))["items"]
    try:
        live = live_fn(env["DATABASE_URL"])
    except BaseException as e:  # incl. ImportError/ValueError: every failure must be loud
        if isinstance(e, (KeyboardInterrupt, SystemExit)):
            raise
        live, failed = None, failed + 1
        print(
            "ERROR: session lookup failed (%s: %s); orphan check SKIPPED, only the age "
            "backstop ran. Fix this or leaked sandboxes will pile up." % (type(e).__name__, e),
            file=sys.stderr,
            flush=True,
        )
    for name, why in select_deletions(jobs, live, now, max_age, orphan_age):
        print("deleting job %s (%s)" % (name, why), flush=True)
        try:
            call(base + "/" + name, "DELETE", json.dumps({"propagationPolicy": "Foreground"}).encode())
        except Exception as e:
            failed += 1
            print("ERROR: delete %s failed: %s" % (name, e), file=sys.stderr, flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
