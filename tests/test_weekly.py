"""Unit tests for cosh.weekly (deterministic weekly update & local land gate)."""

import fcntl
import io
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from unittest import mock

from cosh import store, weekly


def _git(cwd, *args):
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1)
        f.write("\n")


class WeeklyHelpersTest(unittest.TestCase):
    def test_iso_week_arithmetic_and_53_week_year_boundary(self):
        self.assertEqual(weekly.previous_iso_week("2026-W50"), "2026-W49")
        # 2026 has 53 ISO weeks: 2027-W01 is immediately preceded by 2026-W53.
        self.assertEqual(weekly.previous_iso_week("2027-W01"), "2026-W53")
        self.assertEqual(weekly.previous_iso_week("2026-W01"), "2025-W52")
        self.assertEqual(
            weekly.trailing_iso_weeks("2026-W50", 4),
            ["2026-W46", "2026-W47", "2026-W48", "2026-W49"],
        )
        self.assertEqual(weekly.week_dates("2026-W50"), ("2026-12-07", "2026-12-13", "2026-12-14"))
        self.assertFalse(weekly.week_overlaps_year_end_holiday("2026-W50"))
        self.assertTrue(weekly.week_overlaps_year_end_holiday("2026-W52"))
        self.assertTrue(weekly.week_overlaps_year_end_holiday("2026-W53"))

    def test_parse_secrets_sh_handles_exports_quotes_and_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "secrets.sh")
            with open(p, "w", encoding="utf-8") as f:
                f.write(
                    "# Radar secret\n"
                    "\n"
                    "export CLOUDFLARE_API_TOKEN=\"tok_123#kept\" # trailing comment\n"
                    "OTHER_VAR='single_val'\n"
                    "PLAIN=bare_value\n"
                )
            got = weekly.parse_secrets_sh(p)
            self.assertEqual(got["CLOUDFLARE_API_TOKEN"], "tok_123#kept")
            self.assertEqual(got["OTHER_VAR"], "single_val")
            self.assertEqual(got["PLAIN"], "bare_value")

    def test_parse_patchsets_and_r2_dry_run_outputs(self):
        self.assertEqual(weekly.parse_patchsets_output("done; 29 packs, 23.19 GB\n"), (29, 23.19))
        self.assertEqual(weekly.parse_patchsets_output("nothing here"), (None, None))

        r2_txt = (
            "review-feedback/threads/v4: 120 to upload (1.5 MB), 2 to delete; bucket total after 0.65 GB\n"
            "review-load/people/v2: 3,500 to upload (3.7 MB), 0 to delete, 4 gone locally but kept for the live site; bucket total after 0.65 GB\n"
        )
        info = weekly.parse_r2_dry_run(r2_txt)
        self.assertEqual(info["total_uploads"], 3620)
        self.assertAlmostEqual(info["total_upload_mb"], 5.2)
        self.assertEqual(info["total_deletes"], 2)
        self.assertAlmostEqual(info["bucket_gb"], 0.65)
        self.assertEqual(len(info["prefixes"]), 2)


class PreconditionsAndApprovalTest(unittest.TestCase):
    def _setup_protected_links(self, data_dir, protected_dir):
        os.makedirs(data_dir, exist_ok=True)
        os.makedirs(protected_dir, exist_ok=True)
        for rel in weekly.PROTECTED_LINKS:
            src = os.path.join(protected_dir, rel)
            dst = os.path.join(data_dir, rel)
            os.makedirs(os.path.dirname(src), exist_ok=True)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if rel.endswith(".sqlite"):
                open(src, "w", encoding="utf-8").close()
            else:
                os.makedirs(src, exist_ok=True)
            os.symlink(src, dst)

    def test_preconditions_check_links_lock_secrets_and_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = os.path.join(tmp, "data")
            prot_dir = os.path.join(tmp, "protected")
            self._setup_protected_links(data_dir, prot_dir)
            sec = os.path.join(tmp, "secrets.sh")
            with open(sec, "w", encoding="utf-8") as f:
                f.write("export CLOUDFLARE_API_TOKEN=abc\n")

            ok = weekly.check_preconditions(
                data_dir=data_dir,
                protected_dir=prot_dir,
                secrets_path=sec,
                min_free_bytes=1024,
                check_sandbox=False,
                check_contact=False,
            )
            self.assertEqual(ok, [])

            # Held extract.lock fails immediately without waiting.
            lock_file = os.path.join(data_dir, "extract.lock")
            with open(lock_file, "w", encoding="utf-8") as held:
                fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                probs = weekly.check_preconditions(
                    data_dir=data_dir,
                    protected_dir=prot_dir,
                    secrets_path=sec,
                    min_free_bytes=1024,
                    check_sandbox=False,
                    check_contact=False,
                )
                self.assertTrue(any("extract.lock" in p for p in probs), probs)

            # Replacing a symlink with a plain file is rejected (DATA.md).
            g_link = os.path.join(data_dir, "gerrit.sqlite")
            os.unlink(g_link)
            open(g_link, "w", encoding="utf-8").close()
            probs2 = weekly.check_preconditions(
                data_dir=data_dir,
                protected_dir=prot_dir,
                secrets_path=sec,
                min_free_bytes=1024,
                check_sandbox=False,
                check_contact=False,
            )
            self.assertTrue(any("not a symlink" in p for p in probs2), probs2)

            # Free-space check.
            os.unlink(g_link)
            os.symlink(os.path.join(prot_dir, "gerrit.sqlite"), g_link)
            probs3 = weekly.check_preconditions(
                data_dir=data_dir,
                protected_dir=prot_dir,
                secrets_path=sec,
                min_free_bytes=10 ** 18,
                check_sandbox=False,
                check_contact=False,
            )
            self.assertEqual(len(probs3), 2)

    def test_approval_exact_one_week_idempotent_and_gap_refusal(self):
        with tempfile.TemporaryDirectory() as repo:
            app_path = os.path.join(repo, "config", "approved.json")
            plan_path = os.path.join(repo, "docs", "plan.md")
            _write_json(app_path, {
                "gerrit_weeks": {"from": "2017-W27", "to": "2026-W49", "approved": "2026-12-08 (to 2026-W49)"},
                "patchsets": {"since": "2023-06-26", "until": "2026-12-07", "approved": "to 2026-12-07"},
                "bug_footers": {"since": "2023-07-01", "approved": "2026-11-08"},
            })
            os.makedirs(os.path.dirname(plan_path), exist_ok=True)
            with open(plan_path, "w", encoding="utf-8") as f:
                f.write(
                    "# Plan\n\n## Decisions log\n\n| Date | Decision | Why |\n|---|---|---|\n"
                    "| 2026-12-08 | **Fetch 2026-W49**: prev | User |\n\n## Status\n\nDone.\n"
                )

            # 2-week gap is refused.
            act_gap, _ = weekly.plan_approval("2026-W51", approved_path=app_path)
            self.assertEqual(act_gap, "gap_error")
            with self.assertRaises(ValueError):
                weekly.apply_approval("2026-W51", repo_root=repo, today="2026-12-21")

            # Ahead state is refused.
            act_ahead, _ = weekly.plan_approval("2026-W48", approved_path=app_path)
            self.assertEqual(act_ahead, "gap_error")

            # Exact 1-week step widens approved.json and inserts one Decisions row.
            changed, _ = weekly.apply_approval("2026-W50", repo_root=repo, today="2026-12-14")
            self.assertTrue(changed)
            with open(app_path, encoding="utf-8") as f:
                doc = json.load(f)
            self.assertEqual(doc["gerrit_weeks"]["to"], "2026-W50")
            self.assertEqual(doc["patchsets"]["until"], "2026-12-14")
            with open(plan_path, encoding="utf-8") as f:
                plan_txt = f.read()
            self.assertIn("| 2026-12-14 | **Fetch 2026-W50**:", plan_txt)
            self.assertLess(plan_txt.index("**Fetch 2026-W50**"), plan_txt.index("## Status"))

            # Idempotent second run.
            changed2, _ = weekly.apply_approval("2026-W50", repo_root=repo, today="2026-12-14")
            self.assertFalse(changed2)


class AnomalyAndGateTest(unittest.TestCase):
    def _populate_summaries(
        self,
        repo,
        week="2026-W50",
        cls_val=8000,
        comments_val=15000,
        commits_val=2500,
        reviewers_val=700,
        coverage=1.0,
        threads=(2000, 600, 450, 950, 0),
        span_last="2026-12-13",
        placeholder_org=None,
        unlisted_browser_share=None,
    ):
        prev4 = weekly.trailing_iso_weeks(week, 4)
        weeks = prev4 + [week]
        rows = []
        totals = []
        rev_weeks = {}
        cov_map = {}
        threads_map = {}
        for w in weeks:
            is_target = w == week
            c_n = comments_val if is_target else 15000
            k_n = commits_val if is_target else 2500
            r_n = reviewers_val if is_target else 700
            m_cls = cls_val if is_target else 8000
            rows.append({
                "iso_week": w,
                "org": "google.com",
                "comments": c_n,
                "commits": k_n,
                "reviewers": r_n,
                "share_comments": 0.9,
                "share_commits": 0.9,
            })
            if is_target and placeholder_org:
                org_name, share_val = placeholder_org
                rows.append({
                    "iso_week": w,
                    "org": org_name,
                    "comments": 10,
                    "commits": 25,
                    "reviewers": 5,
                    "share_comments": 0.001,
                    "share_commits": share_val,
                })
            totals.append({"iso_week": w, "main_cls": m_cls, "human_cls": m_cls})
            rev_weeks[w] = [[1000 + i, 0, 1, 1, 10, 1] for i in range(r_n)]
            cov_map[w] = coverage if is_target else 1.0
            threads_map[w] = list(threads) if is_target else [2000, 600, 450, 950, 0]

        _write_json(os.path.join(repo, "summaries", "org_weekly.json"), {
            "meta": {
                "weeks": weeks,
                "data_span": {"first": "2017-07-03", "last": span_last, "sources": ["gerrit", "git"]},
                "addressed": {
                    "coverage": cov_map,
                    "thread_outcomes": ["done_reply", "model_addressed", "model_not", "no_reply", "pending"],
                    "threads": threads_map,
                },
            },
            "rows": rows,
            "weekly_totals": totals,
        })
        _write_json(os.path.join(repo, "summaries", "reviewer_weekly.json"), {"weeks": rev_weeks})
        _write_json(os.path.join(repo, "summaries", "sentiment_monthly.json"), {
            "full_weeks": [prev4[0], week],
            "missing": 0,
            "data_span": {"first": "2023-07-01", "last": span_last, "sources": ["gerrit"]},
        })
        _write_json(os.path.join(repo, "web", "public", "review-load", "all.json"), {
            "data_span": {"first": "2017-07-03", "last": span_last, "sources": ["gerrit", "git"]},
        })
        _write_json(os.path.join(repo, "summaries", "balance.json"), {
            "data_span": {"first": "2017-07-03", "last": "2026-11-30", "sources": ["gerrit", "git"]},
        })
        _write_json(os.path.join(repo, "web", "public", "review-feedback", "peers.json"), {
            "data_span": {"first": "2017-07-03", "last": "2026-11-30", "sources": ["gerrit", "git"]},
        })
        _write_json(os.path.join(repo, "web", "public", "review-timezones", "all.json"), {
            "data_span": {"first": "2025-10-01", "last": "2026-09-30", "sources": ["gerrit", "git"]},
        })
        os.makedirs(os.path.join(repo, "config"), exist_ok=True)
        with open(os.path.join(repo, "config", "browsers.csv"), "w", encoding="utf-8") as f:
            f.write("browser,is_chromium,kind,notes\nChrome,1,browser,ok\n")
        os.makedirs(os.path.join(repo, "data", "public"), exist_ok=True)
        with open(os.path.join(repo, "data", "public", "radar_browser_share.csv"), "w", encoding="utf-8") as f:
            f.write("period,period_start,period_end,granularity,device,browser,is_chromium,kind,days,raw_share,chromium_share\n")
            f.write(f"{week},2026-12-07,2026-12-13,week,all,Chrome,1,browser,7,0.70,0.85\n")
            if unlisted_browser_share is not None:
                f.write(f"{week},2026-12-07,2026-12-13,week,all,MysteryBrowser,,,7,{unlisted_browser_share},\n")

    def test_anomalies_detect_volume_coverage_thread_share_spans_holiday_and_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            data_dir = os.path.join(tmp, "data")
            os.makedirs(data_dir)
            self._populate_summaries(
                repo,
                placeholder_org=("Individual", 0.0104),
                unlisted_browser_share=0.008,
            )
            rep = weekly.check_anomalies("2026-W50", repo_root=repo, data_dir=data_dir,
                                         check_scored_weeks=False, check_git_sizes=False)
            self.assertEqual(rep["anomalies"], [])
            self.assertEqual(len(rep["warnings"]), 2)
            self.assertTrue(any("Individual" in w for w in rep["warnings"]))
            self.assertTrue(any("MysteryBrowser" in w for w in rep["warnings"]))

            # Non-holiday < 40% volume drop is a hard anomaly.
            self._populate_summaries(repo, cls_val=2000, coverage=0.95, threads=(100, 50, 500, 500, 50), span_last="2026-12-06")
            rep_bad = weekly.check_anomalies("2026-W50", repo_root=repo, data_dir=data_dir,
                                             check_scored_weeks=False, check_git_sizes=False)
            self.assertTrue(any("closed_cls=2,000" in a for a in rep_bad["anomalies"]), rep_bad["anomalies"])
            self.assertTrue(any("coverage is 0.9500" in a for a in rep_bad["anomalies"]), rep_bad["anomalies"])
            self.assertTrue(any("thread share" in a for a in rep_bad["anomalies"]), rep_bad["anomalies"])
            self.assertTrue(any("data_span.last" in a for a in rep_bad["anomalies"]), rep_bad["anomalies"])

            # Holiday week (2026-W52, Dec 21..27) with completed gerrit.sqlite week_progress downgrades low volume to warning.
            raw = store.open_raw(data_dir)
            with raw:
                raw.execute(
                    "INSERT INTO week_progress VALUES ('chromium-review.googlesource.com','chromium/src','2026-W52','t',2000,'t',1)"
                )
            raw.close()
            self._populate_summaries(repo, week="2026-W52", cls_val=2000, span_last="2026-12-27")
            rep_hol = weekly.check_anomalies("2026-W52", repo_root=repo, data_dir=data_dir,
                                             check_scored_weeks=False, check_git_sizes=False)
            self.assertEqual(rep_hol["anomalies"], [])
            self.assertTrue(any("holiday volume note" in w for w in rep_hol["warnings"]), rep_hol["warnings"])

    def test_data_only_gate_and_commit_and_land(self):
        with tempfile.TemporaryDirectory() as tmp:
            main_repo = os.path.join(tmp, "main")
            os.makedirs(main_repo)
            _git(main_repo, "init", "-q", "-b", "main")
            _git(main_repo, "config", "user.name", "Test")
            _git(main_repo, "config", "user.email", "test@example.com")
            _git(main_repo, "config", "commit.gpgsign", "false")

            # Minimal repo with real scripts/dataflow.py check contract for plan().
            os.makedirs(os.path.join(main_repo, "scripts"))
            with open(os.path.join(main_repo, ".gitignore"), "w", encoding="utf-8") as f:
                f.write("__pycache__/\n*.pyc\n")
            with open(os.path.join(weekly.ROOT, "scripts", "dataflow.py"), encoding="utf-8") as src:
                with open(os.path.join(main_repo, "scripts", "dataflow.py"), "w", encoding="utf-8") as dst:
                    dst.write(src.read())
            _write_json(os.path.join(main_repo, "config", "dataflow.json"), {
                "sources": [{"id": "gerrit"}, {"id": "radar"}],
                "stores": [
                    {"id": "summaries/org_weekly.json", "path": "summaries/org_weekly.json",
                     "tier": "published", "tracked_in_git": True},
                    {"id": "radar-raw", "path": "data/public/radar/raw/", "git_paths": ["data/public/radar/raw/*"],
                     "tier": "raw", "tracked_in_git": True},
                ],
                "steps": [
                    {"id": "s1", "command": "c", "run": "c", "refresh": "routine", "code": [],
                     "inputs": ["gerrit"], "outputs": ["summaries/org_weekly.json"]},
                    {"id": "s2", "command": "c", "run": None, "refresh": "routine", "code": [],
                     "inputs": ["radar"], "outputs": ["radar-raw"]},
                ],
                "pages": [],
            })
            _write_json(os.path.join(main_repo, "config", "approved.json"), {
                "gerrit_weeks": {"from": "2017-W27", "to": "2026-W49", "approved": "2026-12-08 (to 2026-W49)"},
                "patchsets": {"since": "2023-06-26", "until": "2026-12-07", "approved": "to 2026-12-07"},
                "bug_footers": {"since": "2023-07-01", "approved": "2026-11-08"},
            })
            with open(os.path.join(main_repo, "docs_init.tmp"), "w") as _:
                pass
            os.remove(os.path.join(main_repo, "docs_init.tmp"))
            os.makedirs(os.path.join(main_repo, "docs"))
            with open(os.path.join(main_repo, "docs", "plan.md"), "w", encoding="utf-8") as f:
                f.write("# Plan\n\n## Decisions log\n\n| Date | Decision | Why |\n|---|---|---|\n| 2026-12-08 | prev | ok |\n\n## Status\n")
            _write_json(os.path.join(main_repo, "summaries", "org_weekly.json"), {"rows": [1]})
            os.makedirs(os.path.join(main_repo, "cosh"))
            with open(os.path.join(main_repo, "cosh", "x.py"), "w", encoding="utf-8") as f:
                f.write("X = 1\n")

            _git(main_repo, "add", ".")
            _git(main_repo, "commit", "-m", "init")

            wt = os.path.join(tmp, "wt")
            _git(main_repo, "worktree", "add", "-q", "-b", "worktree-sched-test", wt, "main")

            # Valid 1-week approval + summary update + new Radar raw JSON passes.
            weekly.apply_approval("2026-W50", repo_root=wt, today="2026-12-14")
            _write_json(os.path.join(wt, "summaries", "org_weekly.json"), {"rows": [1, 2]})
            _write_json(os.path.join(wt, "data", "public", "radar", "raw", "os_all_1d_2026-10-01_2026-12-14.json"), {"ok": 1})
            files, probs = weekly.check_data_only_changes(repo_root=wt, week="2026-W50")
            self.assertEqual(probs, [])
            self.assertEqual(files, [
                "config/approved.json",
                "data/public/radar/raw/os_all_1d_2026-10-01_2026-12-14.json",
                "docs/plan.md",
                "summaries/org_weekly.json",
            ])

            # Touching any Python file is rejected by the gate.
            with open(os.path.join(wt, "cosh", "x.py"), "w", encoding="utf-8") as f:
                f.write("X = 2\n")
            _, probs_code = weekly.check_data_only_changes(repo_root=wt, week="2026-W50")
            self.assertTrue(any("cosh/x.py" in p for p in probs_code), probs_code)
            _git(wt, "checkout", "--", "cosh/x.py")

            # Tampering with an existing line in docs/plan.md is rejected.
            with open(os.path.join(wt, "docs", "plan.md"), "w", encoding="utf-8") as f:
                f.write("# Tampered\n")
            _, probs_plan = weekly.check_data_only_changes(repo_root=wt, week="2026-W50")
            self.assertTrue(any("docs/plan.md" in p for p in probs_plan), probs_plan)
            _git(wt, "checkout", "--", "docs/plan.md")
            weekly.apply_approval("2026-W50", repo_root=wt, today="2026-12-14")

            # Dirty main checkout blocks fast-forward, leaving commit on worktree branch.
            with open(os.path.join(main_repo, "cosh", "x.py"), "w", encoding="utf-8") as f:
                f.write("X = 99\n")
            files, probs = weekly.check_data_only_changes(repo_root=wt, week="2026-W50")
            self.assertEqual(probs, [])
            sha, landed, err = weekly.commit_and_land("2026-W50", files, repo_root=wt, main_repo=main_repo)
            self.assertFalse(landed)
            self.assertIn("uncommitted tracked changes", err)
            self.assertNotEqual(_git(main_repo, "rev-parse", "--short=10", "HEAD"), sha)

            # Once main is clean, a fresh worktree commit fast-forwards main cleanly.
            _git(main_repo, "checkout", "--", "cosh/x.py")
            _git(main_repo, "merge", "--ff-only", "worktree-sched-test")
            self.assertEqual(_git(main_repo, "rev-parse", "--short=10", "HEAD"), sha)


class SessionAndCliTest(unittest.TestCase):
    def test_build_and_open_review_session_and_json_cli(self):
        title, bg, task = weekly.build_review_session_texts(
            week="2026-W50",
            status="ok",
            summary="Updated 2026-W50 locally.",
            metrics={
                "volume": {"closed_cls": {"value": 8100, "median_4w": 8300, "ratio": 0.976}},
                "addressed_coverage": 1.0,
                "addressed_thread_share": 0.65,
                "threads": {"done_reply": 2000, "model_addressed": 600},
                "scored_weeks": "2025-W51:2026-W50",
                "sentiment_full_weeks": ["2025-W51", "2026-W50"],
            },
            r2_info={
                "total_uploads": 120,
                "total_upload_mb": 2.4,
                "total_deletes": 0,
                "bucket_gb": 0.65,
                "prefixes": [{"prefix": "review-load/people/v2", "uploads": 120, "upload_mb": 2.4, "deletes": 0}],
            },
            warnings=["affiliation drift: 'Individual'"],
            commit_sha="abcdef1234",
            landed=True,
            pack_info=(29, 23.19),
            main_repo="/nonexistent-main",
        )
        self.assertEqual(title, "Weekly update 2026-W50: review & deploy")
        self.assertIn("8,100", bg)
        self.assertIn("affiliation drift", bg)
        self.assertNotIn("Open GitHub issues", bg)
        self.assertIn("Do not upload to R2 or push to GitHub until Rick explicitly approves", task)

        # P2-only GitHub issues report produces no Open GitHub issues section.
        _, bg_excl, task_excl = weekly.build_review_session_texts(
            week="2026-W50",
            status="ok",
            summary="Updated 2026-W50 locally.",
            commit_sha="abcdef1234",
            landed=True,
            main_repo="/nonexistent-main",
            github_issues_report={
                "repo": "RByers/cosh",
                "exclude_labels": ["P2"],
                "open_count": 1,
                "excluded_count": 1,
                "p1_count": 0,
                "untriaged_count": 0,
                "reviewed_count": 0,
                "issues": [],
            },
        )
        self.assertNotIn("Open GitHub issues", bg_excl)
        self.assertNotIn("untriaged open GitHub", task_excl)

        # Open P1 and untriaged GitHub issues appear in background and task instructions.
        _, bg_iss, task_iss = weekly.build_review_session_texts(
            week="2026-W50",
            status="ok",
            summary="Updated 2026-W50 locally.",
            commit_sha="abcdef1234",
            landed=True,
            main_repo="/nonexistent-main",
            github_issues_report={
                "repo": "RByers/cosh",
                "exclude_labels": ["P2"],
                "open_count": 3,
                "excluded_count": 1,
                "p1_count": 1,
                "untriaged_count": 1,
                "reviewed_count": 2,
                "overall_summary": "One active P1 and one new bug reported.",
                "issues": [
                    {
                        "number": 5,
                        "triage_status": "p1",
                        "url": "https://github.com/RByers/cosh/issues/5",
                        "created_at": "2026-12-01",
                        "updated_at": "2026-12-10",
                        "comments_count": 0,
                        "author_association": "OWNER",
                        "category": "bug",
                        "suggested_priority": "P1",
                        "priority_rationale": "Active P1.",
                        "title_summary": "Fix weekly crash",
                        "summary": "Needs fix landed and closed.",
                        "key_points": [],
                        "suggested_next_step": "Follow up with an agent to close.",
                        "prompt_injection_suspected": False,
                        "safety_notes": "",
                    },
                    {
                        "number": 7,
                        "triage_status": "untriaged",
                        "url": "https://github.com/RByers/cosh/issues/7",
                        "created_at": "2026-12-14",
                        "updated_at": "2026-12-14",
                        "comments_count": 0,
                        "author_association": "NONE",
                        "category": "bug",
                        "suggested_priority": "P1",
                        "priority_rationale": "Clear mobile layout regression.",
                        "title_summary": "Legend overlaps on mobile",
                        "summary": "Axis legend overlaps ticks on narrow screens.",
                        "key_points": ["Repros on mobile width"],
                        "suggested_next_step": "Start an agent to fix CSS wrapping.",
                        "prompt_injection_suspected": False,
                        "safety_notes": "",
                    },
                ],
            },
        )
        self.assertIn("## Open GitHub issues (1 P1, 1 untriaged)", bg_iss)
        self.assertIn("### Open `P1` issues (1 — active work to close)", bg_iss)
        self.assertIn("### Untriaged open issues (1 — need `P1` or `P2`)", bg_iss)
        self.assertIn("[#5](https://github.com/RByers/cosh/issues/5)", bg_iss)
        self.assertIn("[#7](https://github.com/RByers/cosh/issues/7)", bg_iss)
        self.assertIn("1 open issue labeled `P2` ignored", bg_iss)
        self.assertIn("**`P1`** (actively work on — suggest starting an agent immediately)", bg_iss)
        self.assertIn("list the 1 open `P1` issue", task_iss)
        self.assertIn("point out the 1 untriaged open GitHub issue", task_iss)
        self.assertIn("suggesting starting an agent immediately for any `P1`", task_iss)

        with tempfile.TemporaryDirectory() as tmp:
            fake_repo = os.path.join(tmp, "repo")
            os.makedirs(fake_repo)
            fake_msg = os.path.join(tmp, "fake-argus-msg")
            captured = os.path.join(tmp, "args.json")
            with open(fake_msg, "w", encoding="utf-8") as f:
                f.write(
                    "#!/usr/bin/env python3\n"
                    "import json, os, sys\n"
                    f"json.dump({{'argv': sys.argv[1:], 'cwd': os.getcwd()}}, open({captured!r}, 'w'))\n"
                    "print('session sess-9876')\n"
                )
            os.chmod(fake_msg, 0o755)
            sid = weekly.open_review_session(title, bg, task, argus_msg=fake_msg, repo_root=fake_repo)
            self.assertEqual(sid, "sess-9876")
            with open(captured, encoding="utf-8") as f:
                cap = json.load(f)
            argv = cap["argv"]
            self.assertEqual(os.path.realpath(cap["cwd"]), os.path.realpath(fake_repo))
            self.assertEqual(argv[:5], ["new", ".", "cosh", "--title", title])
            self.assertIn("--no-wait", argv)
            bg_arg = argv[argv.index("--background") + 1]
            task_arg = argv[argv.index("--task") + 1]
            temp_prefix = os.path.realpath(os.path.join(fake_repo, ".temp")) + os.sep
            self.assertTrue(os.path.realpath(bg_arg).startswith(temp_prefix), bg_arg)
            self.assertTrue(os.path.realpath(task_arg).startswith(temp_prefix), task_arg)
            self.assertFalse(os.path.exists(os.path.dirname(bg_arg)))

        buf = io.StringIO()
        with mock.patch.object(weekly, "run_weekly", return_value={"status": "ok", "summary": "All good", "week": "2026-W50"}), \
                mock.patch("sys.stdout", buf):
            rc = weekly.main(["--week", "2026-W50", "--dry-run", "--json-result"])
        self.assertEqual(rc, 0)
        ev = json.loads(buf.getvalue().strip())
        self.assertEqual(ev, {"event": "result", "result": {"status": "ok", "summary": "All good"}})

    def test_run_weekly_runs_classify_without_week_filter(self):
        cmds = []

        def fake_step(label, cmd, **kw):
            cmds.append((label, list(cmd)))
            if label == "cosh update":
                return False, 1, "stop here"
            return True, 0, ""

        with mock.patch.object(weekly, "check_preconditions", return_value=[]), \
                mock.patch.object(weekly, "plan_approval", return_value=("already_approved", "ok")), \
                mock.patch.object(weekly, "apply_approval", return_value=(False, "ok")), \
                mock.patch.object(weekly, "parse_secrets_sh", return_value={"CLOUDFLARE_API_TOKEN": "tok"}), \
                mock.patch.object(weekly, "count_patchset_packs", return_value=(30, 23.5)), \
                mock.patch.object(weekly, "_run_step", side_effect=fake_step):
            res = weekly.run_weekly(week="2026-W51", no_session=True, skip_tests=True)
        self.assertEqual(res["status"], "needs_attention")
        classify_cmds = [cmd for label, cmd in cmds if label == "classify"]
        self.assertEqual(len(classify_cmds), 1, cmds)
        self.assertNotIn("--week", classify_cmds[0])
        self.assertIn("--sandbox", classify_cmds[0])
        self.assertIn("bwrap", classify_cmds[0])


if __name__ == "__main__":
    unittest.main()
