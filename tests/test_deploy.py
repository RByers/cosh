"""Unit tests for cosh.deploy (R2 publish -> git push -> GitHub Pages wait)."""

import io
import os
import subprocess
import tempfile
import unittest
import urllib.error

from cosh import deploy


class FakeClock:
    """Deterministic monotonic clock + sleep replacement (tests never sleep)."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class DeployParsingTest(unittest.TestCase):
    def test_parse_github_repo(self):
        self.assertEqual(deploy.parse_github_repo("git@github.com:RByers/cosh.git"), "RByers/cosh")
        self.assertEqual(deploy.parse_github_repo("github.com:RByers/cosh.git"), "RByers/cosh")
        self.assertEqual(deploy.parse_github_repo("ssh://git@github.com/RByers/cosh.git"), "RByers/cosh")
        self.assertEqual(deploy.parse_github_repo("https://github.com/RByers/cosh.git"), "RByers/cosh")
        self.assertEqual(deploy.parse_github_repo("https://github.com/RByers/cosh"), "RByers/cosh")
        with self.assertRaises(deploy.DeployError):
            deploy.parse_github_repo("https://example.com/foo/bar.git")

    def test_parse_real_pages_workflow(self):
        wf = os.path.join(deploy.ROOT, deploy.PAGES_WORKFLOW)
        paths = deploy.parse_pages_paths(wf)
        self.assertIsInstance(paths, list)
        self.assertIn("web/**", paths)
        self.assertIn("summaries/**", paths)
        self.assertIn(".github/workflows/pages.yml", paths)
        self.assertTrue(deploy.matches_pages_paths(["web/test/browser.test.ts"], paths))
        self.assertTrue(deploy.matches_pages_paths(["summaries/balance.json"], paths))
        self.assertTrue(deploy.matches_pages_paths(["config/dataflow.json"], paths))
        self.assertFalse(deploy.matches_pages_paths(["docs/r2.md", "cosh/deploy.py", "AGENTS.md"], paths))

    def test_parse_block_style_and_no_paths_workflow(self):
        with tempfile.TemporaryDirectory() as td:
            block = os.path.join(td, "block.yml")
            with open(block, "w", encoding="utf-8") as f:
                f.write(
                    "name: Pages\n"
                    "on:\n"
                    "  push:\n"
                    "    branches: [main]\n"
                    "    paths:\n"
                    "      - 'web/**'\n"
                    "      - docs/site.md # comment\n"
                    "  pull_request:\n"
                    "    paths: ['ignored/**']\n"
                )
            paths = deploy.parse_pages_paths(block)
            self.assertEqual(paths, ["web/**", "docs/site.md"])
            self.assertTrue(deploy.matches_pages_paths(["web/a/b/c.ts"], paths))
            self.assertTrue(deploy.matches_pages_paths(["docs/site.md"], paths))
            self.assertFalse(deploy.matches_pages_paths(["ignored/x.txt"], paths))

            no_paths = os.path.join(td, "all.yml")
            with open(no_paths, "w", encoding="utf-8") as f:
                f.write("name: Pages\non:\n  push:\n    branches: [main]\n")
            self.assertIsNone(deploy.parse_pages_paths(no_paths))
            self.assertTrue(deploy.matches_pages_paths(["anything.txt"], None))
            self.assertFalse(deploy.matches_pages_paths([], None))


class WaitForPagesTest(unittest.TestCase):
    def test_waits_for_run_and_reports_success(self):
        clock = FakeClock()
        sha = "82c839f1a2378607dcad956fa0fcd45e13a7f81d"
        run_id = 49394497184
        calls = []

        runs_seq = [
            {"workflow_runs": []},
            {"workflow_runs": [{
                "id": run_id, "run_number": 38, "name": "Pages",
                "path": ".github/workflows/pages.yml",
                "status": "in_progress", "conclusion": None,
                "html_url": f"https://github.com/RByers/cosh/actions/runs/{run_id}",
            }]},
        ]
        run_status_seq = [
            {"id": run_id, "run_number": 38, "status": "in_progress", "conclusion": None,
             "html_url": f"https://github.com/RByers/cosh/actions/runs/{run_id}"},
            {"id": run_id, "run_number": 38, "status": "completed", "conclusion": "success",
             "html_url": f"https://github.com/RByers/cosh/actions/runs/{run_id}"},
        ]
        jobs_seq = [
            {"jobs": [{"id": 1, "name": "build", "status": "in_progress", "conclusion": None}]},
            {"jobs": [
                {"id": 1, "name": "build", "status": "completed", "conclusion": "success"},
                {"id": 2, "name": "deploy", "status": "in_progress", "conclusion": None},
            ]},
            {"jobs": [
                {"id": 1, "name": "build", "status": "completed", "conclusion": "success"},
                {"id": 2, "name": "deploy", "status": "completed", "conclusion": "success"},
            ]},
        ]

        def fake_fetch(url):
            calls.append(url)
            if "/actions/runs?" in url:
                return runs_seq.pop(0)
            if url.endswith(f"/actions/runs/{run_id}/jobs"):
                return jobs_seq.pop(0) if jobs_seq else {"jobs": []}
            if url.endswith(f"/actions/runs/{run_id}"):
                return run_status_seq.pop(0)
            raise AssertionError(f"unexpected URL: {url}")

        buf = io.StringIO()
        ok, run, jobs = deploy.wait_for_pages(
            "RByers/cosh", sha,
            fetch_json_fn=fake_fetch, sleep_fn=clock.sleep, monotonic_fn=clock.monotonic,
            poll_interval=10.0, appear_timeout=60.0, timeout=300.0, out=buf,
        )
        self.assertTrue(ok)
        self.assertEqual(run["conclusion"], "success")
        self.assertEqual(len(jobs), 2)
        self.assertEqual(clock.sleeps, [10.0, 10.0])
        out = buf.getvalue()
        self.assertIn("Pages run #38:", out)
        self.assertIn("build: in_progress", out)
        self.assertIn("build: success", out)
        self.assertIn("deploy: success", out)
        self.assertIn("GitHub Pages deployed successfully", out)

    def test_failure_prints_failed_step_and_annotations(self):
        clock = FakeClock()
        sha = "055964d81217e871ad5d551defa20f997400cfb6"
        run_id = 49389239102
        job_id = 152008580533

        def fake_fetch(url):
            if "/actions/runs?" in url:
                return {"workflow_runs": [{
                    "id": run_id, "run_number": 37, "name": "Pages",
                    "path": ".github/workflows/pages.yml",
                    "status": "completed", "conclusion": "failure",
                    "html_url": f"https://github.com/RByers/cosh/actions/runs/{run_id}",
                }]}
            if url.endswith(f"/actions/runs/{run_id}/jobs"):
                return {"jobs": [
                    {
                        "id": job_id, "name": "build", "status": "completed", "conclusion": "failure",
                        "html_url": f"https://github.com/RByers/cosh/actions/runs/{run_id}/job/{job_id}",
                        "steps": [
                            {"name": "Run npm ci", "conclusion": "success"},
                            {"name": "Run npm test", "conclusion": "failure"},
                        ],
                    },
                    {"id": job_id + 1, "name": "deploy", "status": "completed", "conclusion": "skipped", "steps": []},
                ]}
            if url.endswith(f"/check-runs/{job_id}/annotations"):
                return [
                    {
                        "path": "web/test/browser.test.ts", "start_line": 3206,
                        "annotation_level": "failure",
                        "title": "CSP test",
                        "message": "AssertionError: review-load.html 404",
                    }
                ]
            raise AssertionError(f"unexpected URL: {url}")

        buf = io.StringIO()
        ok, _, _ = deploy.wait_for_pages(
            "RByers/cosh", sha,
            fetch_json_fn=fake_fetch, sleep_fn=clock.sleep, monotonic_fn=clock.monotonic,
            poll_interval=10.0, out=buf,
        )
        self.assertFalse(ok)
        self.assertEqual(clock.sleeps, [])
        out = buf.getvalue()
        self.assertIn("conclusion=failure", out)
        self.assertIn("failed step: Run npm test", out)
        self.assertIn("web/test/browser.test.ts:3206", out)
        self.assertIn("AssertionError: review-load.html 404", out)
        self.assertIn("staged-land", out)

    def test_transient_error_retries_and_appear_timeout_raises(self):
        clock = FakeClock()
        calls = [0]

        def flaky_fetch(url):
            calls[0] += 1
            if calls[0] == 1:
                raise urllib.error.URLError("temporary dns glitch")
            return {"workflow_runs": []}

        buf = io.StringIO()
        with self.assertRaises(deploy.DeployError) as ctx:
            deploy.wait_for_pages(
                "RByers/cosh", "a" * 40,
                fetch_json_fn=flaky_fetch, sleep_fn=clock.sleep, monotonic_fn=clock.monotonic,
                poll_interval=15.0, appear_timeout=30.0, out=buf,
            )
        self.assertIn("timed out", str(ctx.exception))
        self.assertEqual(clock.sleeps, [15.0, 15.0])
        self.assertIn("temporary dns glitch", buf.getvalue())


class DeployFlowTest(unittest.TestCase):
    def _make_repo(self, td, *, changed_file="web/src/foo.ts", behind=False, dirty=False, branch="main"):
        origin = os.path.join(td, "origin.git")
        main = os.path.join(td, "main")
        subprocess.run(["git", "init", "--bare", "-b", "main", origin], check=True, capture_output=True)
        subprocess.run(["git", "clone", origin, main], check=True, capture_output=True)
        git = lambda *a: subprocess.run(
            ["git", "-C", main, "-c", "user.name=Test", "-c", "user.email=t@e", "-c", "commit.gpgsign=false", *a],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        os.makedirs(os.path.join(main, ".github", "workflows"), exist_ok=True)
        with open(os.path.join(main, ".github", "workflows", "pages.yml"), "w", encoding="utf-8") as f:
            f.write("name: Pages\non:\n  push:\n    branches: [main]\n    paths: ['web/**']\n")
        git("add", ".github/workflows/pages.yml")
        git("commit", "-m", "initial")
        git("push", "-u", "origin", "main")

        if behind:
            other = os.path.join(td, "other")
            subprocess.run(["git", "clone", origin, other], check=True, capture_output=True)
            with open(os.path.join(other, "remote.txt"), "w", encoding="utf-8") as f:
                f.write("remote\n")
            subprocess.run(
                ["git", "-C", other, "-c", "user.name=Test", "-c", "user.email=t@e", "-c", "commit.gpgsign=false",
                 "add", "remote.txt"], check=True, capture_output=True)
            subprocess.run(
                ["git", "-C", other, "-c", "user.name=Test", "-c", "user.email=t@e", "-c", "commit.gpgsign=false",
                 "commit", "-m", "remote commit"], check=True, capture_output=True)
            subprocess.run(["git", "-C", other, "push", "origin", "main"], check=True, capture_output=True)

        if changed_file:
            p = os.path.join(main, changed_file)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write("change\n")
            git("add", changed_file)
            git("commit", "-m", f"touch {changed_file}")

        if dirty:
            with open(os.path.join(main, ".github", "workflows", "pages.yml"), "a", encoding="utf-8") as f:
                f.write("# dirty\n")

        if branch != "main":
            git("checkout", "-b", branch)

        return origin, main

    def test_refuses_dirty_non_main_and_behind(self):
        with tempfile.TemporaryDirectory() as td:
            _, main = self._make_repo(td, dirty=True)
            with self.assertRaises(deploy.DeployError) as ctx:
                deploy.deploy(main, out=io.StringIO())
            self.assertIn("uncommitted changes", str(ctx.exception))

        with tempfile.TemporaryDirectory() as td:
            _, main = self._make_repo(td, branch="feature")
            with self.assertRaises(deploy.DeployError) as ctx:
                deploy.deploy(main, out=io.StringIO())
            self.assertIn("expected branch 'main'", str(ctx.exception))

        with tempfile.TemporaryDirectory() as td:
            _, main = self._make_repo(td, behind=True)
            with self.assertRaises(deploy.DeployError) as ctx:
                deploy.deploy(main, out=io.StringIO())
            self.assertIn("ahead of main", str(ctx.exception))

    def test_aborts_before_push_if_r2_fails(self):
        with tempfile.TemporaryDirectory() as td:
            _, main = self._make_repo(td)
            ran = []

            def fake_run(cmd, capture=False, cwd=None):
                ran.append(cmd)
                if "cosh.r2" in cmd:
                    raise deploy.DeployError("r2 upload failed")
                return subprocess.run(cmd, cwd=cwd, check=True, capture_output=capture, text=True).stdout or ""

            with self.assertRaises(deploy.DeployError) as ctx:
                deploy.deploy(main, run_cmd=fake_run, out=io.StringIO())
            self.assertIn("r2 upload failed", str(ctx.exception))
            self.assertFalse(any("push" in c for c in ran))

    def test_dry_run_skips_push_and_polling(self):
        with tempfile.TemporaryDirectory() as td:
            _, main = self._make_repo(td, changed_file="web/src/a.ts")
            ran = []
            buf = io.StringIO()

            def fake_run(cmd, capture=False, cwd=None):
                ran.append(cmd)
                if "cosh.r2" in cmd:
                    return ""
                return subprocess.run(cmd, cwd=cwd, check=True, capture_output=capture, text=True).stdout or ""

            rc = deploy.deploy(
                main, dry_run=True, run_cmd=fake_run,
                fetch_json_fn=lambda u: (_ for _ in ()).throw(AssertionError(f"should not poll {u}")),
                out=buf,
            )
            self.assertEqual(rc, 0)
            self.assertTrue(any("cosh.r2" in c and "--dry-run" in c for c in ran))
            self.assertFalse(any("push" in c for c in ran))
            self.assertIn("would trigger", buf.getvalue())

    def test_non_pages_push_skips_github_wait(self):
        with tempfile.TemporaryDirectory() as td:
            _, main = self._make_repo(td, changed_file="docs/notes.md")
            ran = []
            buf = io.StringIO()

            def fake_run(cmd, capture=False, cwd=None):
                ran.append(cmd)
                if "cosh.r2" in cmd:
                    return ""
                return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout or ""

            rc = deploy.deploy(
                main, run_cmd=fake_run,
                fetch_json_fn=lambda u: (_ for _ in ()).throw(AssertionError(f"should not poll {u}")),
                out=buf,
            )
            self.assertEqual(rc, 0)
            self.assertTrue(any("push" in c for c in ran))
            self.assertIn("no GitHub Pages deploy will run", buf.getvalue())

    def test_up_to_date_skips_push_and_wait_only_monitors_head(self):
        with tempfile.TemporaryDirectory() as td:
            _, main = self._make_repo(td, changed_file=None)
            ran = []
            buf = io.StringIO()

            def fake_run(cmd, capture=False, cwd=None):
                ran.append(cmd)
                if "cosh.r2" in cmd:
                    return ""
                if cmd[-3:] == ["remote", "get-url", "origin"]:
                    return "https://github.com/RByers/cosh.git\n"
                return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout or ""

            rc = deploy.deploy(
                main, run_cmd=fake_run,
                fetch_json_fn=lambda u: (_ for _ in ()).throw(AssertionError(f"should not poll {u}")),
                out=buf,
            )
            self.assertEqual(rc, 0)
            self.assertTrue(any("cosh.r2" in c for c in ran))
            self.assertFalse(any("push" in c for c in ran))
            self.assertIn("nothing to push", buf.getvalue())

            ran.clear()
            buf_wait = io.StringIO()
            clock = FakeClock()

            def fake_fetch(url):
                if "/actions/runs?" in url:
                    return {"workflow_runs": [{
                        "id": 101, "run_number": 41, "name": "Pages",
                        "path": ".github/workflows/pages.yml",
                        "status": "completed", "conclusion": "failure",
                        "html_url": "https://github.com/RByers/cosh/actions/runs/101",
                    }]}
                if url.endswith("/actions/runs/101/jobs"):
                    return {"jobs": [{"id": 5, "name": "build", "status": "completed", "conclusion": "failure", "steps": []}]}
                if url.endswith("/check-runs/5/annotations"):
                    return []
                raise AssertionError(f"unexpected URL: {url}")

            rc_wait = deploy.deploy(
                main, wait_only=True, run_cmd=fake_run, fetch_json_fn=fake_fetch,
                sleep_fn=clock.sleep, monotonic_fn=clock.monotonic, out=buf_wait,
            )
            self.assertEqual(rc_wait, 1)
            self.assertFalse(any("cosh.r2" in c for c in ran))
            self.assertFalse(any("push" in c for c in ran))
            self.assertIn("conclusion=failure", buf_wait.getvalue())

    def test_happy_path_runs_r2_then_push_then_pages_wait(self):
        with tempfile.TemporaryDirectory() as td:
            _, main = self._make_repo(td, changed_file="web/src/ok.ts")
            order = []
            clock = FakeClock()
            buf = io.StringIO()

            def fake_run(cmd, capture=False, cwd=None):
                if "cosh.r2" in cmd:
                    order.append("r2")
                    return ""
                if cmd[-3:] == ["remote", "get-url", "origin"]:
                    return "git@github.com:RByers/cosh.git\n"
                if "push" in cmd:
                    order.append("push")
                return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout or ""

            def fake_fetch(url):
                order.append("github")
                if "/actions/runs?" in url:
                    return {"workflow_runs": [{
                        "id": 99, "run_number": 40, "name": "Pages",
                        "path": ".github/workflows/pages.yml",
                        "status": "completed", "conclusion": "success",
                        "html_url": "https://github.com/RByers/cosh/actions/runs/99",
                    }]}
                if url.endswith("/actions/runs/99/jobs"):
                    return {"jobs": [
                        {"id": 1, "name": "build", "status": "completed", "conclusion": "success"},
                        {"id": 2, "name": "deploy", "status": "completed", "conclusion": "success"},
                    ]}
                raise AssertionError(f"unexpected URL: {url}")

            rc = deploy.deploy(
                main, run_cmd=fake_run, fetch_json_fn=fake_fetch,
                sleep_fn=clock.sleep, monotonic_fn=clock.monotonic, out=buf,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(order[:3], ["r2", "push", "github"])
            self.assertIn("GitHub Pages deployed successfully", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
