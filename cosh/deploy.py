"""Deploy cosh: publish R2 data, push main, and verify the GitHub Pages deploy.

  python3 -m cosh.deploy [--dry-run] [--wait-only] [--jobs 16]
  python3 -m cosh deploy [--dry-run] [--wait-only] [--jobs 16]

Strictly operator-triggered (never run by `cosh update` or `cosh.weekly`):
  1. Preflight in the main checkout: require `main` checked out with no
     uncommitted changes to tracked files, fetch `origin/main`, and refuse
     if `origin/main` has commits not in `main` (never auto-rebase or force-push).
  2. Upload changed files to Cloudflare R2 (`python3 -m cosh.r2 publish`)
     and wait for it to finish so the live site never precedes its R2 files.
  3. Push `main` to `origin`.
  4. If the pushed commits touch any path in `.github/workflows/pages.yml`,
     monitor the GitHub Pages workflow run via the public Actions API until
     `build` and `deploy` finish; on failure, print the failed job, steps
     and check-run annotations and exit non-zero (docs/r2.md, "Deploying").

Standard library only.
"""

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGES_WORKFLOW = ".github/workflows/pages.yml"
GITHUB_API = "https://api.github.com"
TORONTO = ZoneInfo("America/Toronto")


class DeployError(RuntimeError):
    """Expected preflight, git, R2, or GitHub Pages failure."""


def _now_local():
    return dt.datetime.now(TORONTO).strftime("%Y-%m-%d %H:%M:%S %Z")


def main_checkout(start=ROOT):
    """Resolve the main repository checkout path, even when called from a git worktree."""
    r = subprocess.run(
        ["git", "-C", start, "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, text=True,
    )
    if r.returncode == 0:
        common = r.stdout.strip()
        if os.path.basename(common) == ".git":
            return os.path.dirname(common)
    return os.path.abspath(start)


def parse_github_repo(url):
    """Extract 'owner/repo' from a GitHub SSH or HTTPS remote URL."""
    s = (url or "").strip()
    patterns = (
        r"^(?:git@)?github\.com:([^/]+/[^/]+?)(?:\.git)?/?$",
        r"^ssh://(?:[^@]+@)?github\.com/([^/]+/[^/]+?)(?:\.git)?/?$",
        r"^https?://(?:[^@]+@)?github\.com/([^/]+/[^/]+?)(?:\.git)?/?$",
    )
    for pat in patterns:
        m = re.match(pat, s)
        if m:
            return m.group(1)
    raise DeployError(f"cannot determine GitHub owner/repo from origin URL: {url!r}")


def parse_pages_paths(workflow_file):
    """Read the `on.push.paths` list from `.github/workflows/pages.yml`.

    Returns a list of glob strings, or None if no `paths` filter is declared under
    `on.push` (meaning every push to main triggers the workflow).
    """
    with open(workflow_file, encoding="utf-8") as f:
        lines = f.readlines()

    in_on = False
    on_indent = None
    in_push = False
    push_indent = None
    in_paths = False
    paths_indent = None
    found_paths = False
    patterns = []

    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))

        if not in_on:
            if stripped == "on:" or stripped.startswith("on:"):
                in_on = True
                on_indent = indent
            continue
        if indent <= on_indent:
            break

        if not in_push:
            if re.match(r"^push\s*:", stripped):
                in_push = True
                push_indent = indent
            continue
        if indent <= push_indent:
            break

        if not in_paths:
            m = re.match(r"^paths\s*:\s*(.*)$", stripped)
            if m:
                found_paths = True
                rest = m.group(1).strip()
                if rest.startswith("["):
                    end = rest.rfind("]")
                    inner = rest[1:end if end != -1 else len(rest)]
                    for item in inner.split(","):
                        val = item.strip().strip("'\"")
                        if val:
                            patterns.append(val)
                    return patterns
                in_paths = True
                paths_indent = indent
            continue

        if indent <= paths_indent and not stripped.startswith("-"):
            break
        if stripped.startswith("-"):
            val = stripped[1:].strip()
            # Strip trailing inline comment outside quotes
            if val and val[0] in ("'", '"'):
                q = val[0]
                end = val.find(q, 1)
                val = val[1:end] if end != -1 else val[1:]
            else:
                val = val.split("#", 1)[0].strip()
            if val:
                patterns.append(val)

    return patterns if found_paths else None


def _glob_to_regex(pattern):
    """Compile a GitHub Actions path filter glob (`**`, `*`, `?`) to a regex."""
    i, n = 0, len(pattern)
    parts = ["^"]
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                if i + 2 < n and pattern[i + 2] == "/":
                    parts.append("(?:.*/)?")
                    i += 3
                else:
                    parts.append(".*")
                    i += 2
            else:
                parts.append("[^/]*")
                i += 1
        elif c == "?":
            parts.append("[^/]")
            i += 1
        else:
            parts.append(re.escape(c))
            i += 1
    parts.append("$")
    return re.compile("".join(parts))


def matches_pages_paths(changed_files, patterns):
    """Whether any path in `changed_files` matches the Pages workflow `paths` filter."""
    if not changed_files:
        return False
    if patterns is None:
        return True
    compiled = [_glob_to_regex(p) for p in patterns]
    return any(rx.match(f) for f in changed_files for rx in compiled)


def fetch_json(url, timeout=30):
    """GET JSON from GitHub's public REST API."""
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "cosh-deploy",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _git_capture(repo_dir, *args, run_cmd=None):
    cmd = ["git", "-C", repo_dir, *args]
    if run_cmd is not None:
        return run_cmd(cmd, capture=True)
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        msg = (r.stderr or r.stdout).strip() or f"exit {r.returncode}"
        raise DeployError(f"{' '.join(cmd)}: {msg}")
    return r.stdout


def _run_streaming(cmd, cwd=None, run_cmd=None):
    if run_cmd is not None:
        return run_cmd(cmd, capture=False, cwd=cwd)
    r = subprocess.run(cmd, cwd=cwd)
    if r.returncode != 0:
        raise DeployError(f"{' '.join(cmd)} failed with exit {r.returncode}")
    return ""


def _pick_pages_run(runs, workflow_path=PAGES_WORKFLOW):
    matches = [
        r for r in runs
        if r.get("path") == workflow_path or r.get("name") == "Pages"
    ]
    if not matches:
        return None
    return max(matches, key=lambda r: (r.get("run_number", 0), r.get("id", 0)))


def format_failure(repo, run, jobs, fetch_json_fn=fetch_json):
    """Build a human- and agent-readable summary of a failed Pages run and its annotations."""
    lines = [
        f"Pages run #{run.get('run_number', '?')} finished with conclusion={run.get('conclusion')}: "
        f"{run.get('html_url', '')}",
    ]
    failed_jobs = [
        j for j in (jobs or [])
        if j.get("conclusion") not in (None, "success", "skipped")
    ]
    for job in failed_jobs:
        lines.append(
            f"  job {job.get('name')}: {job.get('conclusion')} ({job.get('html_url', '')})"
        )
        for step in job.get("steps") or []:
            if step.get("conclusion") not in (None, "success", "skipped"):
                lines.append(f"    failed step: {step.get('name')} ({step.get('conclusion')})")
        job_id = job.get("id")
        if job_id is not None:
            ann_url = f"{GITHUB_API}/repos/{repo}/check-runs/{job_id}/annotations"
            try:
                anns = fetch_json_fn(ann_url)
            except Exception as e:
                lines.append(f"    (could not fetch annotations: {e})")
                anns = []
            for ann in anns or []:
                if ann.get("annotation_level") == "notice":
                    continue
                loc = ann.get("path") or ""
                if ann.get("start_line"):
                    loc = f"{loc}:{ann['start_line']}"
                title = ann.get("title") or ""
                msg = (ann.get("message") or "").strip()
                header = f"    [{ann.get('annotation_level', 'error')}] {loc}"
                if title:
                    header += f" — {title}"
                lines.append(header)
                if msg:
                    for ml in msg.splitlines()[:25]:
                        lines.append(f"      {ml}")
    lines.append("Fix the failure, run tests, land with staged-land, and rerun `python3 -m cosh.deploy`.")
    return "\n".join(lines)


def wait_for_pages(
    repo,
    head_sha,
    workflow_path=PAGES_WORKFLOW,
    *,
    fetch_json_fn=fetch_json,
    sleep_fn=time.sleep,
    monotonic_fn=time.monotonic,
    poll_interval=15.0,
    appear_timeout=120.0,
    timeout=900.0,
    out=sys.stderr,
):
    """Poll GitHub Actions until the Pages workflow for `head_sha` completes.

    Returns (ok, run, jobs). Never sleeps without calling `sleep_fn` so tests can
    fake time cleanly.
    """
    start = monotonic_fn()
    runs_url = (
        f"{GITHUB_API}/repos/{repo}/actions/runs?"
        + urllib.parse.urlencode({"head_sha": head_sha, "event": "push", "per_page": 10})
    )
    run = None
    print(f"Waiting for GitHub Pages workflow for {head_sha[:10]} ...", file=out, flush=True)
    while run is None:
        try:
            data = fetch_json_fn(runs_url)
            run = _pick_pages_run(data.get("workflow_runs") or [], workflow_path)
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                raise DeployError(f"GitHub API returned HTTP {e.code} for {runs_url}: {e.reason}") from e
            print(f"  warning: GitHub API HTTP {e.code}, retrying ...", file=out, flush=True)
        except (urllib.error.URLError, OSError) as e:
            print(f"  warning: GitHub API error ({e}), retrying ...", file=out, flush=True)
        if run is not None:
            break
        elapsed = monotonic_fn() - start
        if elapsed >= appear_timeout:
            raise DeployError(
                f"timed out after {int(elapsed)}s waiting for Pages workflow run for {head_sha[:10]}"
            )
        sleep_fn(min(poll_interval, max(0.0, appear_timeout - elapsed)))

    run_id = run["id"]
    print(f"Pages run #{run.get('run_number', '?')}: {run.get('html_url', '')}", file=out, flush=True)

    run_url = f"{GITHUB_API}/repos/{repo}/actions/runs/{run_id}"
    jobs_url = f"{GITHUB_API}/repos/{repo}/actions/runs/{run_id}/jobs"
    seen_jobs = {}
    jobs = []

    while True:
        try:
            jobs_data = fetch_json_fn(jobs_url)
            jobs = jobs_data.get("jobs") or []
            for j in jobs:
                name = j.get("name", "?")
                state = j.get("conclusion") or j.get("status") or "?"
                if seen_jobs.get(name) != state:
                    seen_jobs[name] = state
                    print(f"  {name}: {state}", file=out, flush=True)
            if run.get("status") != "completed":
                run = fetch_json_fn(run_url)
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                raise DeployError(f"GitHub API returned HTTP {e.code} while monitoring run {run_id}") from e
            print(f"  warning: GitHub API HTTP {e.code}, retrying ...", file=out, flush=True)
        except (urllib.error.URLError, OSError) as e:
            print(f"  warning: GitHub API error ({e}), retrying ...", file=out, flush=True)

        if run.get("status") == "completed":
            # Re-fetch jobs once after completion so the deploy job's final state is captured.
            try:
                jobs = (fetch_json_fn(jobs_url).get("jobs") or [])
                for j in jobs:
                    name = j.get("name", "?")
                    state = j.get("conclusion") or j.get("status") or "?"
                    if seen_jobs.get(name) != state:
                        seen_jobs[name] = state
                        print(f"  {name}: {state}", file=out, flush=True)
            except Exception:
                pass
            break

        elapsed = monotonic_fn() - start
        if elapsed >= timeout:
            raise DeployError(
                f"timed out after {int(elapsed)}s waiting for Pages run #{run.get('run_number', '?')} "
                f"({run.get('html_url', '')})"
            )
        sleep_fn(min(poll_interval, max(0.0, timeout - elapsed)))

    all_jobs_ok = all(j.get("conclusion") in ("success", "skipped") for j in jobs)
    if run.get("conclusion") == "success" and all_jobs_ok:
        elapsed = int(monotonic_fn() - start)
        print(
            f"GitHub Pages deployed successfully in {elapsed}s ({_now_local()}): {run.get('html_url', '')}",
            file=out, flush=True,
        )
        return True, run, jobs

    print(format_failure(repo, run, jobs, fetch_json_fn=fetch_json_fn), file=out, flush=True)
    return False, run, jobs


def deploy(
    repo_dir=None,
    *,
    dry_run=False,
    wait_only=False,
    no_fetch=False,
    jobs=16,
    poll_interval=15.0,
    appear_timeout=120.0,
    timeout=900.0,
    run_cmd=None,
    fetch_json_fn=fetch_json,
    sleep_fn=time.sleep,
    monotonic_fn=time.monotonic,
    out=sys.stderr,
):
    """Run the full 3-step deploy (R2 publish -> push main -> wait for GitHub Pages).

    Returns 0 on success, 1 if the Pages workflow failed. Raises DeployError on
    preflight, R2, git, or API timeout errors.
    """
    main_dir = os.path.abspath(repo_dir) if repo_dir else main_checkout()

    branch = _git_capture(main_dir, "rev-parse", "--abbrev-ref", "HEAD", run_cmd=run_cmd).strip()
    if branch != "main":
        raise DeployError(f"{main_dir}: expected branch 'main', found '{branch}'")

    if wait_only:
        head_sha = _git_capture(main_dir, "rev-parse", "HEAD", run_cmd=run_cmd).strip()
        origin_url = _git_capture(main_dir, "remote", "get-url", "origin", run_cmd=run_cmd).strip()
        gh_repo = parse_github_repo(origin_url)
        ok, _, _ = wait_for_pages(
            gh_repo, head_sha,
            fetch_json_fn=fetch_json_fn, sleep_fn=sleep_fn, monotonic_fn=monotonic_fn,
            poll_interval=poll_interval, appear_timeout=appear_timeout, timeout=timeout, out=out,
        )
        return 0 if ok else 1

    dirty = _git_capture(main_dir, "status", "--porcelain", "--untracked-files=no", run_cmd=run_cmd).strip()
    if dirty:
        raise DeployError(f"{main_dir}: main checkout has uncommitted changes:\n{dirty}")

    if not (dry_run and no_fetch):
        print("Fetching origin/main ...", file=out, flush=True)
        _git_capture(main_dir, "fetch", "origin", "main", run_cmd=run_cmd)

    counts = _git_capture(
        main_dir, "rev-list", "--left-right", "--count", "origin/main...main", run_cmd=run_cmd
    ).strip().split()
    behind, ahead = int(counts[0]), int(counts[1])
    if behind > 0:
        raise DeployError(
            f"origin/main is {behind} commit(s) ahead of main; "
            f"rebase unpushed commits onto origin/main first, then rerun."
        )

    old_sha = _git_capture(main_dir, "rev-parse", "origin/main", run_cmd=run_cmd).strip()
    new_sha = _git_capture(main_dir, "rev-parse", "main", run_cmd=run_cmd).strip()
    unpushed = (
        _git_capture(main_dir, "log", "--oneline", "origin/main..main", run_cmd=run_cmd).strip().splitlines()
        if ahead > 0 else []
    )
    changed_files = (
        _git_capture(main_dir, "diff", "--name-only", f"{old_sha}..{new_sha}", run_cmd=run_cmd).strip().splitlines()
        if ahead > 0 else []
    )

    wf_file = os.path.join(main_dir, PAGES_WORKFLOW)
    pages_patterns = parse_pages_paths(wf_file) if os.path.isfile(wf_file) else None
    will_trigger_pages = matches_pages_paths(changed_files, pages_patterns)

    # Step 1: Publish to Cloudflare R2 (must finish before git push).
    r2_cmd = [sys.executable, "-m", "cosh.r2", "publish", "--jobs", str(jobs)]
    if dry_run:
        r2_cmd.append("--dry-run")
    print(f"Step 1/3: R2 publish{' (dry-run)' if dry_run else ''} in {main_dir} ...", file=out, flush=True)
    _run_streaming(r2_cmd, cwd=main_dir, run_cmd=run_cmd)

    if dry_run:
        if ahead == 0:
            print(f"Git: main is up to date with origin/main ({new_sha[:10]}); nothing to push.", file=out, flush=True)
        else:
            print(f"Git: would push {ahead} commit(s) ({old_sha[:10]}..{new_sha[:10]}):", file=out, flush=True)
            for line in unpushed[:20]:
                print(f"  {line}", file=out, flush=True)
            if len(unpushed) > 20:
                print(f"  ... and {len(unpushed) - 20} more", file=out, flush=True)
            print(
                f"GitHub Pages: {'would trigger' if will_trigger_pages else 'would NOT trigger (no matching paths)'}.",
                file=out, flush=True,
            )
        return 0

    # Step 2: Push main to GitHub.
    if ahead == 0:
        print(
            f"Step 2/3: main is already up to date with origin/main ({new_sha[:10]}); nothing to push. "
            f"Run with --wait-only to check its Pages run.",
            file=out, flush=True,
        )
        return 0

    print(f"Step 2/3: Pushing {ahead} commit(s) ({old_sha[:10]}..{new_sha[:10]}) to origin/main ...",
          file=out, flush=True)
    _run_streaming(["git", "-C", main_dir, "push", "origin", "main"], cwd=main_dir, run_cmd=run_cmd)

    # Step 3: Monitor GitHub Pages deploy until it finishes.
    if not will_trigger_pages:
        print(
            f"Step 3/3: Pushed {ahead} commit(s); no changed files match {PAGES_WORKFLOW}, "
            f"so no GitHub Pages deploy will run.",
            file=out, flush=True,
        )
        return 0

    origin_url = _git_capture(main_dir, "remote", "get-url", "origin", run_cmd=run_cmd).strip()
    gh_repo = parse_github_repo(origin_url)
    print(f"Step 3/3: Monitoring GitHub Pages deploy on {gh_repo} ...", file=out, flush=True)
    ok, _, _ = wait_for_pages(
        gh_repo, new_sha,
        fetch_json_fn=fetch_json_fn, sleep_fn=sleep_fn, monotonic_fn=monotonic_fn,
        poll_interval=poll_interval, appear_timeout=appear_timeout, timeout=timeout, out=out,
    )
    return 0 if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true",
                    help="preview R2 changes and unpushed commits without uploading, pushing, or polling")
    ap.add_argument("--no-fetch", action="store_true",
                    help="with --dry-run: skip `git fetch origin main` (for offline checks)")
    ap.add_argument("--wait-only", action="store_true",
                    help="skip R2 publish and git push; monitor the Pages run for main's current HEAD")
    ap.add_argument("--jobs", type=int, default=16, help="R2 upload concurrency (default 16)")
    ap.add_argument("--poll-interval", type=float, default=15.0,
                    help="seconds between GitHub Actions polls (default 15)")
    ap.add_argument("--appear-timeout", type=float, default=120.0,
                    help="seconds to wait for a newly triggered Pages run to appear (default 120)")
    ap.add_argument("--timeout", type=float, default=900.0,
                    help="total seconds to wait for the Pages run to complete (default 900)")
    ap.add_argument("--repo", default=None, help="override main checkout path (default: auto-detected)")
    a = ap.parse_args(argv)
    if a.no_fetch and not a.dry_run:
        ap.error("--no-fetch is only valid with --dry-run")
    try:
        os.nice(5)
    except OSError:
        pass
    try:
        rc = deploy(
            repo_dir=a.repo,
            dry_run=a.dry_run,
            wait_only=a.wait_only,
            no_fetch=a.no_fetch,
            jobs=a.jobs,
            poll_interval=a.poll_interval,
            appear_timeout=a.appear_timeout,
            timeout=a.timeout,
        )
    except DeployError as e:
        print(f"deploy: error: {e}", file=sys.stderr)
        return 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
