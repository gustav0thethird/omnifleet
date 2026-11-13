"""The site-content check must catch what it is meant to catch, and let clean content through."""

import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent

# Stand-in patterns; a real deployment keeps its own list out of the repository.
PATTERNS = "# example\nacme\\.internal\n10\\.99\\.1\\.\njane\\.doe@\n\nbuild-host-7\n"


def run_check(files, env_patterns=PATTERNS):
    with tempfile.TemporaryDirectory() as d:
        d = pathlib.Path(d)
        (d / "ci").mkdir()
        shutil.copy(ROOT / "ci" / "check-no-site-content.sh", d / "ci")
        for name, text in files.items():
            (d / name).write_text(text)
        env = {k: v for k, v in os.environ.items() if not k.startswith("SITE_PATTERNS")}
        if env_patterns is not None:
            env["SITE_PATTERNS"] = env_patterns
        return subprocess.run(["sh", "ci/check-no-site-content.sh"], cwd=d, env=env, capture_output=True, text=True, errors="replace")


class SiteContentCheck(unittest.TestCase):
    def test_clean_content_passes(self):
        r = run_check({"a.yaml": "host: factory.example.com\negress: [10.0.0.0/8, 192.168.0.0/16]\n"})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_flags_each_pattern(self):
        for leak in ("url: http://git.acme.internal/x", "ip: 10.99.1.34", "who: jane.doe@example.org", "on build-host-7"):
            r = run_check({"leak.txt": leak + "\n"})
            self.assertEqual(r.returncode, 1, leak)
            self.assertIn("leak.txt", r.stdout)

    def test_invalid_pattern_fails_loudly(self):
        r = run_check({"a.txt": "clean\n"}, env_patterns="ok\nfoo(?!bar)\n")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def test_allowed_paths_may_name_the_site(self):
        self.assertEqual(run_check({".gitlab-ci.yml": "include: acme.internal\n"}).returncode, 0)
        self.assertEqual(run_check({"catalog-info.yaml": "slug: acme.internal\n"}).returncode, 0)
        self.assertEqual(run_check({"values.yaml": "host: acme.internal\n"}).returncode, 1)

    def test_skips_without_patterns(self):
        r = run_check({"a.txt": "anything\n"}, env_patterns=None)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("skipped", r.stdout)

    def test_reads_private_file_but_never_scans_it(self):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            (d / "ci").mkdir()
            (d / ".private").mkdir()
            shutil.copy(ROOT / "ci" / "check-no-site-content.sh", d / "ci")
            (d / ".private" / "site-patterns.txt").write_text(PATTERNS)
            (d / "clean.txt").write_text("clean\n")
            env = {k: v for k, v in os.environ.items() if not k.startswith("SITE_PATTERNS")}
            run = lambda: subprocess.run(["sh", "ci/check-no-site-content.sh"], cwd=d, env=env, capture_output=True, text=True, errors="replace")
            r = run()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            (d / "leak.txt").write_text("acme.internal\n")
            self.assertEqual(run().returncode, 1)


if __name__ == "__main__":
    unittest.main()
