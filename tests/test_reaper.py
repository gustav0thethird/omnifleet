import importlib.util
import json
import pathlib
import unittest
from datetime import datetime, timedelta, timezone

spec = importlib.util.spec_from_file_location("reaper", pathlib.Path(__file__).parent.parent / "chart/omnifleet/files/reaper.py")
reaper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reaper)

NOW = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
ENV = {
    "NAMESPACE": "omnigent-sandboxes",
    "MAX_AGE_S": "21600",
    "ORPHAN_MIN_AGE_S": "900",
    "KUBERNETES_SERVICE_HOST": "k",
    "KUBERNETES_SERVICE_PORT": "443",
    "DATABASE_URL": "postgresql+psycopg://u:p@h/d",
}


def job(name, age_s):
    ts = (NOW - timedelta(seconds=age_s)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"metadata": {"name": name, "creationTimestamp": ts}}


JOBS = [job("omnigent-live-aaaaaa", 3600), job("omnigent-fresh-bbbbbb", 300), job("omnigent-orphan-cccccc", 3600), job("omnigent-old-dddddd", 7 * 3600)]
LIVE = {"omnigent-live-aaaaaa", "omnigent-old-dddddd"}


class Select(unittest.TestCase):
    def pick(self, live):
        return dict(reaper.select_deletions(JOBS, live, NOW, 21600, 900))

    def test_orphan_reaped_live_and_fresh_kept(self):
        got = self.pick(LIVE)
        self.assertEqual(set(got), {"omnigent-orphan-cccccc", "omnigent-old-dddddd"})
        self.assertIn("no live session", got["omnigent-orphan-cccccc"])
        self.assertIn("age", got["omnigent-old-dddddd"])

    def test_fresh_orphan_kept(self):
        self.assertNotIn("omnigent-fresh-bbbbbb", self.pick(set()))

    def test_lookup_failure_only_age_backstop(self):
        self.assertEqual(set(self.pick(None)), {"omnigent-old-dddddd"})

    def test_no_live_sessions_reaps_all_old_enough(self):
        self.assertEqual(set(self.pick(set())), {"omnigent-live-aaaaaa", "omnigent-orphan-cccccc", "omnigent-old-dddddd"})


class Boundaries(unittest.TestCase):
    def test_exact_thresholds_are_inclusive(self):
        jobs = [job("at-max", 21600), job("just-under-max", 21599), job("at-orphan", 900), job("just-under-orphan", 899)]
        got = dict(reaper.select_deletions(jobs, set(), NOW, 21600, 900))
        self.assertEqual(set(got), {"at-max", "just-under-max", "at-orphan"})
        self.assertIn("age", got["at-max"])
        self.assertIn("no live session", got["just-under-max"])

    def test_old_job_with_live_session_still_hits_age_backstop(self):
        self.assertEqual([n for n, _ in reaper.select_deletions([job("x", 30000)], {"x"}, NOW, 21600, 900)], ["x"])

    def test_lookup_failure_keeps_young_jobs_even_if_orphans(self):
        self.assertEqual(reaper.select_deletions([job("young", 3000)], None, NOW, 21600, 900), [])

    def test_job_age_parses_zulu_timestamp(self):
        self.assertEqual(reaper.job_age_s(job("x", 120), NOW), 120)


class Url(unittest.TestCase):
    def test_prefixes(self):
        for u in (
            "postgresql+psycopg://a@h/d",
            "postgresql+asyncpg://a@h/d",
            "postgresql+psycopg2://a@h/d",
            "postgres+psycopg://a@h/d",
            "postgresql://a@h/d",
            "postgres://a@h/d",
        ):
            self.assertEqual(reaper.normalize_db_url(u), "postgresql://a@h/d")

    def test_rejects_non_postgres(self):
        with self.assertRaises(ValueError):
            reaper.normalize_db_url("sqlite:///x.db")


class FakeConn:
    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql):
        assert "omnigent_conversation_metadata" in sql and "deleted_at IS NULL" in sql
        return self

    def fetchall(self):
        return self.rows


class Live(unittest.TestCase):
    def test_live_set_and_url(self):
        seen = {}

        def connect(url, **kw):
            seen["url"], seen["kw"] = url, kw
            return FakeConn([("a",), ("b",)])

        self.assertEqual(reaper.live_sandboxes("postgresql+psycopg://u@h/d", connect), {"a", "b"})
        self.assertEqual(seen["url"], "postgresql://u@h/d")
        self.assertIn("read_only", seen["kw"]["options"])


class Main(unittest.TestCase):
    def run_main(self, live_fn):
        deleted = []

        def call(url, method="GET", body=None):
            if method == "GET":
                return {"items": JOBS}
            deleted.append((url.rsplit("/", 1)[1], json.loads(body)))
            return {}

        return reaper.main(ENV, NOW, live_fn, call), deleted

    def test_orphan_deleted_foreground_exit_zero(self):
        rc, deleted = self.run_main(lambda url: LIVE)
        self.assertEqual(rc, 0)
        self.assertEqual({n for n, _ in deleted}, {"omnigent-orphan-cccccc", "omnigent-old-dddddd"})
        self.assertTrue(all(b == {"propagationPolicy": "Foreground"} for _, b in deleted))

    def test_lookup_failure_is_nonzero_and_loud(self):
        def boom(url):
            raise ImportError("No module named 'psycopg'")

        rc, deleted = self.run_main(boom)
        self.assertEqual(rc, 1)
        self.assertEqual([n for n, _ in deleted], ["omnigent-old-dddddd"])

    def test_lookup_failure_for_each_error_type_is_loud(self):
        for exc in (ValueError("DATABASE_URL is not a postgres URL"), OSError("connection refused"), RuntimeError("boom")):

            def boom(url, exc=exc):
                raise exc

            rc, deleted = self.run_main(boom)
            self.assertEqual(rc, 1, exc)
            self.assertEqual([n for n, _ in deleted], ["omnigent-old-dddddd"])

    def test_lookup_failure_message_on_stderr(self):
        import contextlib
        import io

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.run_main(lambda url: (_ for _ in ()).throw(OSError("db down")))
        self.assertIn("session lookup failed", err.getvalue())
        self.assertIn("orphan check SKIPPED", err.getvalue())

    def test_keyboard_interrupt_is_not_swallowed(self):
        def stop(url):
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.run_main(stop)

    def test_delete_failure_is_nonzero_and_others_still_deleted(self):
        tried = []

        def call(url, method="GET", body=None):
            if method == "GET":
                return {"items": JOBS}
            tried.append(url.rsplit("/", 1)[1])
            if tried[-1] == "omnigent-orphan-cccccc":
                raise OSError("403")
            return {}

        self.assertEqual(reaper.main(ENV, NOW, lambda url: LIVE, call), 1)
        self.assertEqual(set(tried), {"omnigent-orphan-cccccc", "omnigent-old-dddddd"})

    def test_nothing_to_reap(self):
        self.assertEqual(reaper.main(ENV, NOW, lambda url: {j["metadata"]["name"] for j in JOBS}, lambda *a, **k: {"items": [JOBS[0], JOBS[1]]}), 0)


if __name__ == "__main__":
    unittest.main()
