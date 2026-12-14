Weekly cosh update and deploy (scheduled-agent job `cosh-weekly`)

This prompt runs unattended every Monday morning (03:00 local, after the ISO week closes at Monday
`00:00 UTC`) from argus-config's scheduled-agent (`~/projects/argus-config/scheduled-agent.md`) on
Antigravity (`agy`). Nobody is watching: follow `AGENTS.md` and `SECURITY.md` strictly, and
anywhere `AGENTS.md` says to ask the user, stop instead and report status `needs_attention`.

This run is the user's standing weekly authorization (`AGENTS.md`, "Scheduled weekly update") to
auto-approve at most the single newest complete ISO week, fetch it, run the sandboxed Antigravity
model steps (`classify` and `sentiment score`) for that week, rebuild, verify, check for anomalies,
land, and deploy — within the hard limits below and nothing more. Never deploy on doubt.

You are in a fresh worktree of `main`, with `COSH_DATA_DIR` pointing at the main checkout's
`~/projects/cosh/data/private`. This is the real weekly update: update the shared stores there, not
scratch copies.

1. **Safety pre-checks (stop immediately on contention or broken storage).**
   - Check that no other extractor holds `$COSH_DATA_DIR/extract.lock`
     (`flock -n "$COSH_DATA_DIR/extract.lock" python3 -c "pass"`). Do not wait if it is held.
   - Check that the `/protected` symlinks listed in `DATA.md`
     (`notedb/chromium_src.git`, `gerrit.sqlite`, `git/chromium-patchsets.git`,
     `addressed.sqlite`, `sentiment.sqlite`, `ai_predict`, `bugs`, `chrome_releases`,
     `feedback-coach`) are intact symlinks (`test -L` and `test -e`), and that both
     `$COSH_DATA_DIR` and `/protected` have at least 25 GB free (`df -BG`).
   - Any failure here: stop with `needs_attention`.

2. **Auto-approve the newest complete ISO week `<W>`, and at most one week.**
   - Compute `<W>` and its closing Monday date (`YYYY-MM-DD`, matching `config/approved.json`'s
     `patchsets.until`, e.g. `"2026-12-14"`):
     `python3 -c "from cosh import extract; w = extract.last_complete_week(); print(w, extract.iso_week_bounds(w)[1].strftime('%Y-%m-%d'))"`
     (`<W>` is the Monday-to-Sunday UTC week whose closing Monday `00:00 UTC` is at or before now).
   - Read `config/approved.json`:
     - If `gerrit_weeks.to` already equals `<W>` and `patchsets.until` covers `<W>`'s closing
       Monday (`>= extract.iso_week_bounds(W)[1].strftime('%Y-%m-%d')`), skip widening.
     - If `gerrit_weeks.to` equals the ISO week immediately before `<W>` (an exact 1-week step),
       widen `gerrit_weeks.to` to `<W>` and `patchsets.until` to `<W>`'s closing Monday date
       `YYYY-MM-DD` (from `extract.iso_week_bounds(W)[1].strftime('%Y-%m-%d')`), and add a
       `docs/plan.md` Decisions row like the `Fetch 2026-W45` one, naming
       `scheduled-agent cosh-weekly` as the standing authorization.
     - Any gap larger than 1 week (or `gerrit_weeks.to` ahead of `<W>`): stop with
       `needs_attention` without fetching.

3. **Run the fetches for `<W>`, obeying `AGENTS.md` load rules.**
   Run one fetch at a time and wait for each to finish before starting the next:
   - `python3 -m cosh backfill --weeks 1 --newest <W> --go`
   - `python3 -m cosh extract-open`
   - `python3 -m cosh fetch-git`
   - `source ~/.secrets/cosh/secrets.sh && python3 -m cosh radar`
   A fetch that fails twice, or sustained HTTP 429s that do not clear with built-in backoff, is
   `needs_attention`.

4. **Derive reviews, collect sentiment inputs, and fetch patch sets.**
   Run only what `patchsets`, `classify`, and `sentiment score` read (leaving the full
   `python3 -m cosh update` for Step 5 once `<W>`'s patch sets, addressed labels, and sentiment
   scores are all ready):
   - `python3 -m cosh derive` (updates `reviews.sqlite` so `patchsets` and `classify` see `<W>`'s
     reviewed CLs).
   - `python3 -m cosh.sentiment collect --missing` (writes `comments/comments-<W>.jsonl` for
     `sentiment score`).
   - `python3 -m cosh patchsets --go --jobs 7` (stages `<W>`'s reviewed CLs' patch sets and
     publishes a single pack into `chromium-patchsets.git`). Note the pack count printed; if it
     reaches 55 or more, mention in your final summary that the yearly manual chunked repack
     (`docs/plan.md`) is due soon.

5. **Sandboxed Antigravity model labels for `<W>`, then full rebuild.**
   Keep `--jobs 4` so parallel `agy` workers fit comfortably within `scheduled-agent@.service`'s
   4 GB memory cap:
   - `python3 -m cosh classify --week <W> --jobs 4`
   - `python3 -m cosh.sentiment score --week <W> --jobs 4`
   - `python3 -m cosh update` (rebuilds `summarize`, `tone-publish`, `review-feedback`,
     `review-threads`, `review-load`, `review-timezones`, and `balance-*` with `<W>`'s new patch
     sets, addressed labels, and tone scores).

6. **Verify tests, check for anomalies, and perform bounded light investigation if needed.**
   - Run `python3 scripts/dataflow.py check` and the Python unit-test suite listed in `AGENTS.md`
     (plus `npx tsc --noEmit -p web` if any TypeScript file was touched).
   - Check `<W>`'s outputs against the trailing 4 complete weeks (`<W-4> .. <W-1>`):
     - **Volume**: `<W>`'s closed CLs, review comments, active reviewers, and `main` commits
       compared with the trailing 4-week median. Flag if any drops below 40% of the 4-week median
       (unless `<W>` spans Dec 24 – Jan 1 and raw fetch logs show 0 missing NoteDb refs / errors).
     - **Model coverage & calibration**: `<W>`'s addressed-label coverage in
       `summaries/org_weekly.json` (or `addressed.sqlite` vs `reviews.sqlite`) is at least `0.99`,
       `<W>`'s addressed thread share lies in `[0.42, 0.72]`, and `cosh.sentiment.scored_weeks`
       reaches `<W>`.
     - **Spans & file sizes**: `git diff --stat` shows no summary file shrank unexpectedly, and the
       weekly dashboards' `data_span` end dates advanced through `<W>`.
     - **Config drift**: if `config/affiliations.json5` changed, check that no non-organization
       placeholder (such as `"Individual"` or `"Unknown"`) crossed the 0.25% named-org threshold;
       check `radar` output / `data/public/radar_browser_share.csv` against `config/browsers.csv`
       for any unlisted browser reaching `>= 0.5%` share.
   - **Light investigation rules**:
     - If a step, test, or check fails, diagnose with read-only SQLite aggregate queries,
       `git diff`, and log tails (`$COSH_DATA_DIR/logs/`). **Never** read raw review comment
       bodies, NoteDb messages, `sentiment.sqlite` model reasons, or bug titles in bulk into this
       tool-enabled session (`SECURITY.md`).
     - If a failure is caused by a small, obvious code or test bug, fix it in its own commit,
       rerun verification, and note it in the summary.
     - For anything larger or ambiguous, leave clear findings in the worktree (kept automatically
       by `scheduled-agent` when unlanded) and stop with `needs_attention` without deploying.

7. **Commit, land on `main`, and deploy.**
   - Inspect `git status` and stage only intended tracked outputs (`config/approved.json`,
     `docs/plan.md`, `config/affiliations.json5`, `config/affiliations.source.txt`, and
     `config/org-list.txt` if refreshed, `data/public/`, `summaries/`, and `web/public/` —
     `web/public/review-feedback/`, `web/public/review-load/`, `web/public/review-timezones/`).
     Commit on the worktree branch.
   - Rebase onto local `main` if needed (`git rebase main`), then fast-forward local `main`:
     `git -C ~/projects/cosh merge --ff-only <branch>`. If uncommitted changes in
     `~/projects/cosh` block the fast-forward, leave them untouched and stop with
     `needs_attention`.
   - Deploy from `~/projects/cosh` in strict order (`AGENTS.md`, "Deploying"):
     1. `cd ~/projects/cosh && python3 -m cosh.r2 publish` — wait for it to finish cleanly.
     2. `git -C ~/projects/cosh fetch origin main`, rebase only unpushed commits onto
        `origin/main` if it moved, then `git -C ~/projects/cosh push origin main`. Never
        force-push.

Report `ok` only after `git push origin main` succeeds. Your summary should name `<W>`, key
counts and coverage, any notable drift or maintenance reminder (such as pack count), any small fix
made, and the commit hash pushed.
