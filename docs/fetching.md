# Fetching: approvals, resume commands and repo rules

Read this before running or changing anything that fetches (Gerrit,
googlesource git, the bug tracker, Radar) or touches the git repos in
`~/cache/chromium` and `data/private/git/`. The load rules every fetch
follows are in AGENTS.md ("Hard rules"); the approved ranges are data in
`config/approved.json`, and the reasons for each approval are in
`docs/plan.md`'s decisions log. Everything here runs from the main
checkout.

## Gerrit backfills (NoteDb)

All are resumable by rerunning the same command.

- **2025-W45 .. 2026-W44** (approved 2026-11-03, started that day):
  `python3 -m cosh backfill --weeks 52 --go`.
- **2023-W26 .. 2026-W44**, back to Radar's first data (approved
  2026-11-04): `backfill --weeks 175 --newest 2026-W44`, log
  `data/private/logs/backfill-3y-*.log`.
- **2020-W27 .. 2023-W25** (approved 2026-11-08): `backfill --weeks 156
  --newest 2023-W25`, NoteDb only. 6 fetches in flight were allowed only
  until Monday 2026-11-09 00:00 Toronto (`--jobs 6 --jobs-until
  2026-11-09T00:00-05:00`); resume with `--jobs 1` (the default). Log
  `data/private/logs/backfill-2020-*.log`, PID in
  `data/private/logs/backfill-2020.pid`.
- **2017-W27 .. 2023-W25** (approved 2026-11-09, so the balance analysis
  can match the git history; Gerrit starts mid-2017, earlier reviews were
  on Rietveld): NoteDb only, serial, newest first: `backfill --weeks 312
  --newest 2023-W25 --jobs 1 --go`, which also finishes the 2020–23 range.
  Log `data/private/logs/backfill-2017-*.log`, PID in
  `data/private/logs/backfill-2017.pid`. Run it as its own user service so
  it outlives the session (a `setsid nohup` start died with its session):
  `systemd-run --user --unit=cosh-backfill-2017 --nice=5
  --working-directory=$PWD -p StandardOutput=append:$PWD/<log> -p
  StandardError=append:$PWD/<log> python3 -m cosh backfill ...`. A stop
  skipped `derive` for 2021-W36, so run a full `derive` after it ends.
  The branch was `master` until 2021-W14: listings before 2021-05-01 query
  `master` too (`extract.branches_for`) and `derive` records it as `main`
  (those weeks were reset and refetched from 2026-11-11).
- Patch sets of the 2017–2023 weeks still need approval. Addressed labels
  (`cosh classify`) for 2017 .. 2021 were approved and done on 2026-11-13
  (about 408k threads, 119M Haiku tokens, 2.5 h; log
  `data/private/logs/classify-2017-*.log`). `classify --stop-at 0.99 --wait`
  pauses at 99% of the Max 5-hour or weekly limit and resumes after the
  reset.

**Open-CL snapshot** (approved 2026-11-03): `python3 -m cosh extract-open`
lists open CLs updated since the oldest fetched week (after the first full
run, only since the last snapshot), plus CLs closed after the newest one,
and fetches their NoteDb refs. Run it only after a backfill has finished,
never alongside one. Rerunning it to refresh is fine.

A new week: `docs/data-architecture.md`, "Running it".

## Chromium git history

Approved 2026-11-06, file contents 2026-11-07: one bare clone of
`chromium/src` `main` only, no dependencies, no working tree, in
`~/cache/chromium` (argus's cache of recreatable data; rules in its
README.md), so it must stay a clean mirror of `main`: no cosh refs, no
local edits. Its full blobs were fetched on 2026-11-07 (`fetch --refetch`
without a filter), so `-p`, `--numstat` and `blame` work there.
`python3 -m cosh fetch-git` brings `main` up to date (one fetch, under the
extract lock); run it before `cosh commits` when a new week is processed.

## Patch sets of reviewed CLs

Approved 2026-11-07, with blobs: every patch set of CLs in `reviews.sqlite`
with a comment from a human other than the owner (about 282k CLs and 2.0M
patch sets), up to the end of the range in `config/approved.json` (the
command refuses an earlier `--since`). Patch sets of CLs without human review, and beyond
the approved range, need approval.

- `python3 -m cosh patchsets --go --jobs 7`
  (`cosh/patchsets.py`) fetches them for
  `data/private/git/chromium-patchsets.git` (alternates on the shared
  clone, reftable refs), newest first, 1,000 CLs or 5,000 patch sets per
  fetch, under the extract lock. Resumable; a CL is fetched again when
  Gerrit has more patch sets than were fetched. Log
  `data/private/logs/patchsets-reviewed-*.log`, PID in
  `data/private/logs/patchsets.pid`.
- `--jobs 7` was approved on 2026-11-07: at most 7 git fetches in flight
  (8 drew HTTP 429s). On a 429 all workers pause together and one fewer
  runs; after 10 min without one, one more runs again, up to 7.
- **One pack per run** (2026-12-10). Fetches go into a staging repo on the
  main disk, `data/private/git/chromium-patchsets-staging.git`, whose
  alternates are the shared clone and the patch-set repo. At the end of
  the run (and every `--stage-gb`, default 2, in a big fetch) `publish`
  merges the staged packs into one with `pack-objects --stdin-packs
  --local`, dropping every object either repo already holds, copies that
  pack into the patch-set repo, checks the new refs' objects are all
  there, moves the refs and the fetched-CL record, and deletes the staging
  repo. So `/protected` gets one pack a week without the copies of `main`
  (about two thirds of what the server sends), and nothing is lost:
  those objects are in the shared clone. A run that stops publishes what
  it staged; the next run publishes anything left before fetching. Each
  fetch's pack size no longer matters, so `--jobs` doesn't change the
  pack count.
- **Repack by hand once a year** (next: November 2027, or sooner when a run
  prints that there are 60+ packs), only the packs added since the last
  repack, in groups: `scripts/patchsets_chunked_repack.sh`, then
  `scripts/patchsets_pack_coverage.sh` (`docs/plan.md`, 2026-11-09). A
  whole-repo repack runs out of memory on argus, and on `/protected` adds
  18 GB that is never freed (`DATA.md`). Keep old packs until checked.
- The W44 pilot repo (`data/private/git/chromium-src.git`) was retired on
  2026-11-13: its objects are in `chromium-patchsets.git` or the shared
  clone, its ref names in `data/private/git/chromium-src-pilot-refs.txt`,
  and the repo sits in `data/private/backup-20261113/` until the user
  deletes it.

## Rules for both repos

- Run every git command with `GIT_NO_LAZY_FETCH=1`. Lazy fetches request
  one object at a time, and fetching blobs by ID that are reachable only
  from `refs/changes/*` is expensive for the server (2,000 ran for 10 min,
  then a 502).
- For patch-set refs use glob refspecs
  (`+refs/changes/NN/N/*:refs/patchsets/N/*` with `^refs/changes/NN/N/meta`),
  never `git ls-remote` with patterns: that sends no ref prefix and streams
  every ref in chromium/src.
- Both set `log.mailmap false`, `gc.auto 0` and `maintenance.auto false`.
  Never delete or prune either one.
- Every fetch into either takes the extract lock (`flock
  data/private/extract.lock` in the main checkout).
- Fetching other branches or other repos needs approval.

## Bug tracker

Approved 2026-11-08 (`docs/bugs.md`): metadata of the bugs in
`Bug:`/`Fixed:` footers on `main` since 2023-07-01 plus Chrome Releases
security bugs, from issues.chromium.org (and bugs.chromium.org stubs for
Monorail-era IDs). Searches serial with no wait, lookups up to 4 at once
with no wait, backing off on any 429, 5xx or network error, under their
own locks in `data/private/bugs/`. Resume:

```
nice -n 5 python3 -m cosh.bugs fetch --go && nice -n 5 python3 -m cosh.bugs monorail --go && nice -n 5 python3 -m cosh.bugs fetch --go
```
