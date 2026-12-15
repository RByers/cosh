# Review Load

`web/review-load.html` shows how much code review lands on Chromium's
reviewers, how long changes wait for them, and where. Its purpose is to
show how overloaded reviewers are and to help spread the load: where
existing reviewers could take more, where more reviewers are needed, and
(not built yet) where people who aren't OWNERS could give the second +1 a
non-committer's change needs. It is judged by `docs/goals.md`.

Kept current, like `docs/data-architecture.md`: this describes the page as
it is. Decisions are logged in `docs/plan.md`.

## What the page shows

Whole quarters from 2017Q3 (Gerrit and `Reviewed-by` footers start
mid-2017), with two switches at the top:

- **Timeframe** (`#period=week` in the URL) draws every time-series chart over
  the last two years (104 whole weeks) up to the newest whole week that both
  the fetched Gerrit weeks and main's history cover. The directory tables and
  per-reviewer R2 files stay on whole quarters.
- **Code** (`Production code` by default; `#code=all` in the URL switches to
  **All code**, combinable with `#period=week`) switches every chart, both
  directory tables, the owners' distribution and list, and the reviewer overlay
  between **Production code** (removing test files, non-production directories
  and unshipped `third_party/` libraries; below, "Production code") and **All
  code**. An info (`i`) button beside the legend opens a scrollable dialog
  listing every excluded directory from `all.json`'s `prod.excluded`.

1. **Commits landed per quarter / week**: every first-parent commit on `main`, and
   those excluding bots (no `Bot-Commit` footer, author not in
   `config/bots.txt`).
2. **Lines reviewed per reviewer**: the spread of each reviewer's lines
   reviewed in the quarter or week, over the people who reviewed anything in it,
   on a log scale: median line, middle half and 10th–90th percentile shaded,
   and the 99th percentile as a dashed line. The tooltip gives the median's and
   99th percentile's change on the period before and on a year before; the note
   also gives the mean. Directly below, a **Year-over-year growth** cumulative
   distribution line chart compares the latest period against a year earlier
   across the full reviewer percentile spectrum (`1st` through `99th`, from
   `reviewer_lines.yoy`), with a point for `You` when a reviewer is looked up
   and active in both periods.
3. **Reviewer's turn to first answer** (the same spread, from 2021Q1,
   weekends left out): a reviewer entering the attention set to their own
   first vote or comment. The chart starts in 2021Q1. (Upload
   to first review was dropped on 2026-11-14: its clock includes the
   owner's own time before asking for review.)
4. **Reviewer response time** (from 2021Q1, weekends left out): the
   hours of every reviewer turn on the CLs landed in the quarter, drawn as
   the Feedback Index draws a spread: the median a line, the middle half
   (25th–75th percentile) and the 10th–90th percentile shaded. It replaced
   the mean attention-set hours per reviewer on 2026-11-15, a load figure
   whose scale didn't sit with the waits. On 2026Q3: 80,259 turns, median
   2.8 h, middle half 0.4–17 h, 10th–90th 0.1–35 h, mean 16 h.
5. **Where the load is**: a table by directory (three levels, opened level
   by level) for the last four quarters: lines reviewed (shaded on a log
   scale, white to dark blue, from the listing threshold to the biggest
   top-level directory), each quarter's
   change in lines reviewed on the quarter before, and each quarter's
   reviewer response time at the percentile chosen above the table (the
   90th by default, or the median or 75th), shaded against all of
   Chromium's same percentile in that quarter (red: twice as long or more;
   green: half or less).
6. **Who could share the load**: for the same directories and four quarters,
   review concentration (`Half the review done by`), listed owners who
   reviewed, the share of lines reviewed by an owner, and non-committers'
   lines approved by two owners; followed by **Owners' review load**, a
   cumulative distribution line chart and sortable table of every listed
   owner's CLs reviewed and review comments added over any chosen range of
   whole quarters, filterable to any directory by selecting it in the
   directory table or typing its path.
7. **Top 20 reviewers over the past year** (collapsed by default): for the 20
   reviewers who approved the most reviewed CLs over the newest 52 whole weeks
   (bot-authored CLs, reverts, large-scale changes and mechanical commits left
   out, respecting the **Code** switch), one dual-axis chart per reviewer
   showing weekly lines reviewed (left axis) alongside total and addressed
   comments per 100 lines reviewed (both on the right axis, computed from each
   window's sums), with the reviewer's top five active directories (by lines
   reviewed), a 4-week average / weekly toggle, and first-half vs second-half
   summary stats.

Typing an address adds that reviewer: a line on each quarterly chart (commits they
reviewed, lines they reviewed, their turn-to-answer time, the hours CLs
spent in their attention set) and two table columns (their lines reviewed
and the chosen percentile of their turns in each directory over the four
quarters, shaded against everyone's there). The reviewer overlay stays
quarterly so the per-reviewer R2 files don't change each week.

## Definitions

- **Reviewed commit**: not by a bot, not a revert, not part of a large-scale
  change (`is_lsc`), not mechanical (100+ files, or 10+ files with a
  repetition ratio of 0.8+, as `commits.mechanical`), with a `Reviewed-by`
  footer naming a person other than the author.
- **Approver**: a person in a commit's `Reviewed-by` footers. Gerrit
  writes one footer for each positive Code-Review vote (+1 or +2) standing
  on the patch set that is submitted, so the footers are the approvers,
  not everyone added as a reviewer: someone added who never voted is left
  out, and so is someone whose vote a later patch set cleared. Checked on
  2026-11-15 against `review-timeline.sqlite`'s votes, for human commits
  (no reverts or large-scale changes) landed in 2018, 2021 and 2025: 99.4%,
  99.1% and 99.8% of footer names had a positive vote standing at submit;
  every sampled exception voted under another address (a changed address,
  or an account with no address in Gerrit's data). Of the
  reviewers added to those changes (`cl_reviewers`), 5%, 15% and 16% are
  in no footer, and 93%, 97% and 81% of those never voted: it is common
  for one reviewer to approve before another gets to the change. Counting
  every +1 ever cast instead would have added at most 4% more names in
  2025, people
  whose vote a new patch set cleared; the footers are kept. Lines reviewed
  and the owner figures use approvers; the Gerrit review times count
  everyone asked, approver or not, since being asked is load.
- **Lines reviewed**: a reviewed commit's insertions plus deletions (a
  renamed file by the lines changed in it, a binary file 0), once for each
  such reviewer who read the file (see "Who read what"). A commit whose two
  reviewers both read a file counts its lines twice: the measure is
  review work. Reviewers who commented without approving are not in
  `Reviewed-by` and don't count here (see **Approver**).
- **Reviewer** (Gerrit figures): a human account other than the CL's owner.
  The CLs are those of the reviewed commits, in the quarter they landed.
- **Answer**: a Code-Review vote (not a removal) or a comment before the
  CL closed. CLs without comments have no local NoteDb ref (extract
  fetches NoteDb only for CLs with comments), so for them only the votes
  standing in the listing are known; a vote that a later patch set cleared
  is missed there.
- **Attention-set hours**: the union of a reviewer's attention-set
  intervals on a CL, from its creation to its close, without Saturdays and
  Sundays (UTC). Elapsed time a CL waited on someone, not time spent
  reviewing. CLs without comments (about a fifth) have no attention-set
  history locally and are not counted.
- **Turn**: one stay of a reviewer in a CL's attention set (overlapping
  intervals merged), from being added to leaving it: about five in six
  end with the reviewer's own vote or comment, the rest because the owner
  or someone else took them out. **Reviewer response time** is the
  working hours (below) of turns that ended before the CL closed. A turn still open when
  the CL landed (within a minute of its close) is left out: the CL didn't
  wait on that reviewer. Per turn rather than per CL, so a directory whose
  changes go back and forth more (more careful reviewers, more complex
  code) isn't marked slow for it. Measured over 2025Q4 .. 2026Q3
  (2026-11-14): a reviewer had 1.69 turns per CL, 1.3 to 2.5 across
  2-level directories, which explained little of their spread (log
  variance 0.026 of 0.372; per turn 0.325), so the switch barely reranks
  directories. Leaving out the turns open at the close mattered more:
  5% of turns but 15% of the hours (mean 52 h, against 15 h for turns a
  reviewer ended by answering). `mojo/public/`, for one, had 63% of its
  hours in them.
- **Working hours** (since 2026-11-16): both wait charts and the
  directory table count only the hours inside the **reviewer's** working
  window: the 8 hours of the day holding most of their Gerrit activity,
  Monday to Friday where it starts at 09:00, fitted per quarter
  (`work_windows`; `docs/review-timezones.md`, "Working hours"). A turn's
  are `cl_turns.work_h`; the time to first answer is computed here from
  the reviewer's window in the quarter they were asked (else their latest
  earlier one, else their earliest). The page measures how quickly
  reviewers answer, so a night in the reviewer's timezone isn't counted
  against them; what the overlap costs the author is Review Timezones'
  subject. Until then they were weekday hours (Saturdays and Sundays UTC
  left out). On 2026Q3: the median turn 2.78 → 1.14 h, the 90th
  percentile 35 → 11 h, the median first answer 3.91 → 1.47 h; every
  turn and answer still counts (all have a window). Directories' 90th
  percentiles over the four quarters keep their order (Spearman rank
  correlation 0.98 over 752 directories); their medians move more (0.86), since a turn
  spanning a night or a weekend now counts near zero. The per-person
  file's attention-set hours (`years`, third figure) are still weekday
  hours; the page doesn't show them.
- **Directory**: of the lines changed, as the directory is named today
  (`commits.current_paths`). A commit counts in each directory by its lines
  there; a CL's turns count in each by the same share, as weights of the
  directory's percentiles (weighted: the turn whose cumulative weight
  first reaches the share). The percentiles are computed in
  `cosh.review_load` for every row the page can show (each directory, its
  "Other", and a looked-up reviewer's rows), since percentiles don't add
  up the way the lines do. A directory is
  listed with 5,000 lines reviewed in the four quarters; the rest of its
  parent is "Other".
- **People**: exact identities, the Feedback Index's
  (`cosh.people.exact_identities`; docs/review-feedback.md, "Who is who"):
  addresses merge only on evidence, never by domain. Gerrit accounts map
  through their address. A person is named by the address they used most
  recently, never one they left behind (docs/goals.md, goal 2). Accounts
  that Gerrit shows with no address (mostly deleted ones) are mapped
  through the address their votes or CLs tie them to (`Ids.accounts`), so
  their attention, turns and answers count. Each other
  address of a reviewer gets a `{"see": <name>}` file, so typing any of
  them finds them.
- **Production code** (`is_non_prod_path`, `is_test_path`, `NON_PROD_PREFIXES`,
  `NON_PROD_SEGMENTS` and `UnshippedThirdParty` in `cosh/review_load.py`):
  removes changes to files whose path (as committed or as named today) matches
  any of three rules:
  1. **Test paths** (`is_test_path`): a directory or file name carrying the
     word `test` (case-insensitive, including compounds and CamelCase tokens
     such as `test/`, `tests/`, `testing/`, `web_tests/`, `javatests/`,
     `testdata/`, `*_unittest.cc`, `*_browsertest.cc` and `*Test.java`), while
     exempting non-test English words that merely contain those letters
     (`hit_test` / `hittest`, `attest*`, `contest*`, `protest*`, `detest*`,
     `testament*`, `latest` and `…est` superlatives, `bytestream` /
     `bytestring`, `websitestorage`, `lightestimate`, `instantiatestreaming`,
     `remotestream`; `hit_test_*_unittest.cc` still matches `_unittest`).
  2. **Non-production directories** (`NON_PROD_PREFIXES`, `NON_PROD_SEGMENTS`,
     added 2026-12-15): CI/infra (`infra/`), coding-agent tooling (`agents/`,
     `ios/agents/`, and any `_agents/` directory segment such as
     `components/webapps/_agents/` and `remoting/_agents/`—never bare `agents`
     or `tools`, so shipped browser features like `chrome/browser/agents/` and
     `chrome/browser/actor/tools/` stay in), developer and build tooling
     (`tools/` including `tools/metrics/` and `tools/perf/`, `build/`,
     `buildtools/`, `ios/build/`, `components/cronet/gn2bp/`,
     `components/cronet/tools/`, `ui/webui/resources/tools/`,
     `android_webview/tools/`, `third_party/blink/tools/`), documentation
     (`docs/`, `styleguide/`, `ios/architecture/`, and any `**/docs/`
     directory), Android/Mojo baselines (`chrome/android/expectations/`,
     `android_webview/expectations/`, `mojo/golden/`), `ui/views/examples/`,
     and `net/data/`.
  3. **Unshipped `third_party/` libraries** (`read_unshipped_third_party`,
     added 2026-12-15): any `third_party/` path (including `base/third_party/`
     and `ios/third_party/`) whose nearest ancestor `README.chromium` sets
     `Shipped: no` on every `Shipped:` entry (mixed files such as
     `third_party/node/README.chromium` stay shipped). Vendored Rust crates
     and patches under `third_party/rust/chromium_crates_io/{vendor,patches}/<crate>-v<ver>/`
     are matched to `third_party/rust/<crate_underscored>/v<ver>/README.chromium`
     (falling back to the crate's other versions if all agree). `README.chromium`
     files are read offline from the shared clone across tip, the four table
     quarter ends and each year end (newest wins; earlier snapshots cover
     unshipped directories deleted before tip such as `third_party/lcov/` and
     `third_party/pycoverage/`).

  Commits whose changed files are all non-production drop out of commit counts
  and review waits. Commits touching both production and non-production files
  stay in commit counts and review waits, with only their production files and
  lines counted: `split_lines` runs on the full commit first so an approver
  added solely for a non-production directory isn't treated as a non-owner
  reviewer of its production files, and only approvers credited with at least
  one production file count as reviewing the commit's production code.
  `OWNERS` files inside excluded directories are left out of `listed` owners
  in the production view, which also removes wildcard `*` test trees
  (`chrome/test/` 964k lines, `third_party/blink/web_tests/` 699k lines) from
  the owner-review and two-owner shares. Measured on 2026-12-15 (expanding
  from test-only on 2026-12-11): in 2026Q3, production code reduces reviewed
  commits from `37,522` to `30,353` (`32,175` with test-only), reviewed lines
  from `8.19M` to `3.94M` (`4.36M` with test-only), median lines reviewed per
  reviewer from `2,034` to `992.5` (mean `6,446` → `3,355`, across `1,174` vs
  `1,270` active reviewers), trims listed directories over 2025Q4..2026Q3 from
  `756` to `458` (`517` with test-only) and listed OWNERS from `1,386` to
  `1,246`, nudges median response time from `1.14 h` to `1.20 h`, and cuts
  non-committers' lines needing two approvals from `1.41M` to `724k` (`46.9%`
  approved by two owners vs `48.3%`).

## Who read what

Nothing in git or Gerrit records which files of a change each of its
reviewers read, and crediting every reviewer with every line overstates
lines reviewed wherever reviewers share a change. Chromium needs an owner's
approval for every file, so `split_lines` (`cosh/review_load.py`) guesses
for each file of a commit with two or more approvers:

- The **first of the file's owners among the approvers to approve** reads
  it (OWNERS at the last commit of the commit's quarter, by the file's path
  in that commit; first Code-Review vote above 0 in the timeline's `votes`
  and `listing_votes`; with no vote found, the first approver listed). A
  common pattern: the owner of a narrow directory reviews most of a change
  and a broader owner is added for a few more files. The narrow owner
  approves first and is credited with everything they own; the broader one
  only with the files nobody before them could approve.
- **Approvers who own none of the commit's files** read all of it: a
  teammate's review before an owner's stamp.
- **Anyone who commented** on a file in that directory before the CL
  closed read it (`reviews.sqlite` `comments`, file comments only).
- A file **no approver owns** is read by all of them.

`per-file` rules are not read, so an owner by `per-file` alone counts as no
owner. `reviewers_per_commit.every` keeps the lines had every reviewer read
every file, the upper bound; the lower bound is each line read once.

Measured on 2026-11-15: each changed line was read by 1.36 reviewers in
2017Q3 and 1.28 in 2026Q3 (between 1.19 and 1.50 in every quarter),
against 1.74 and 1.59 had every reviewer read every file (1.44 to 1.90);
1.48 and 1.38 reviewers per commit, 33% and 30% of commits with two or
more. Lines reviewed per reviewer in 2026Q3 came to a median of 2,034
(2,668 crediting every line to everyone), a 90th percentile of 18,103
(23,166) and a mean of 6,446 (7,988). So per reviewer the figures are at
most 28% too high (had each line been read once) and 24% too low (had
everyone read everything), and the estimate moved 6% from 2017Q3 to
2026Q3, against 9% for the upper bound: how reviewers share changes
barely moves the trend.

Approvals that name what they cover ("third_party/blink LGTM", "//content
lgtm") could replace the guess where they exist, but they are rare: in
1,500 sampled commits with two or more approvers from each of 2018Q3,
2022Q3 and 2026Q3, 3%, 2% and 1% of approvals named a directory of the
commit (by regex over the vote's message and the reviewer's patch-set
comments within a minute of it; scratch script, 2026-11-15). As a check on
the guess: of those 212 approvals, the guess credited the reviewer with
exactly the named directories in 129 (61%), with more in 40, fewer in 23,
nothing in 11 and a different set in 9. So the page doesn't read approval
text.

## OWNERS and second approvals

The second table, "Who could share the load", covers the same four
quarters and directories. It is there to show where reviewers who are
already present could take more, where a directory depends on its owners
alone, and how much of the review of newcomers' changes owners do that
any committer could.

- **OWNERS files** are read from the shared clone (`cosh/owners.py`,
  offline) at the last commit of the last quarter shown, so the figures
  move only when a quarter completes. A file's owners are the addresses in
  its directory's `OWNERS` and in those of the directories above, up to one
  with `set noparent`; `file://` and `include` lines are followed; `*`
  makes everyone an owner; `per-file` rules are not read. Directories are
  today's names, and the OWNERS are one snapshot: someone made an owner in
  the last quarter counts as one for all four.
- **Half the review done by**: the fewest reviewers whose lines reviewed
  there add up to half of the directory's, next to how many reviewed there
  at all.
- **Owners who reviewed**: of the people listed in an OWNERS file in the
  directory or below (owners inherited from above aren't counted as
  listed there), how many are among its reviewers.
- **Reviewed by an owner**: the share of lines reviewed whose reviewer
  owns the file.
- **Lines needing two approvals**: a change by someone who is not a
  committer needs two committers' approval, one of them an owner. A person
  counts as a committer from their first Code-Review vote (the timeline's
  `votes` and `listing_votes`) or their first commit that landed with one
  reviewer, whichever is first; `reviews.sqlite`'s `committers` table is not
  used, because it is today's status. A commit by anyone else with two or
  more reviewers counts here, its lines once. With votes alone, over the
  four quarters to 2026Q3, 996 of 13,400 commits by such authors had landed
  with a single reviewer, 933 of them by people who can vote today
  (committers who hadn't voted yet): hence the single-reviewer rule.
- **Both approvals by owners**: the share of those lines that two or more
  owners of the file approved. The second of those approvals didn't have to
  come from an owner.

On 2026-12-11, for 2025Q4 .. 2026Q3: 1,550 reviewers, 122 of whom did half
the review; 1,124 of 1,386 listed owners reviewed something; 72% of lines
were reviewed by an owner of the file (66% before lines were split among
a change's reviewers, "Who read what"); non-committers' changes came to 1.41M
lines, 48% of them approved by two owners (on production code alone: 1,512
reviewers, 115 doing half; 1,108 of 1,352 listed owners active; 71% of lines
reviewed by an owner; 795k non-committer lines, 46% approved by two owners).

### Owners' review load

Below the directory table, "Owners' review load" lists the individuals in the
current `OWNERS` snapshot (`owners.people` in `all.json`, named by their most
recent address via `exact_identities`) so directory leads can see how review
is spread across owners and identify who has spare capacity to step up:

- **Time range**: presets (`Past quarter`, `Past year` — the default four
  quarters, matching the table above — and `Past 2 years`) plus `From` and
  `To` quarter selectors spanning every whole quarter since 2017Q3.
- **Metrics**:
  - **CLs reviewed**: reviewed commits landed in the chosen quarters that the
    person approved (`Reviewed-by`), counted in a directory whenever
    `split_lines` ("Who read what") credits them with reading changed lines
    there. Over the default four quarters, the count of owners with at least
    one CL reviewed matches `Owners who reviewed` in the directory table
    above.
  - **Comments added**: review comments written in the chosen quarters on
    human-owned `chromium/src` `main` CLs (excluding comments on one's own
    CLs and bot accounts), placed on today's directories as `cosh/paths.py`
    places them: inline comments on their file, and patchset-level or
    commit-message comments on the reviewer's own inline anchor on that CL.
    Bare `LGTM` sign-offs without inline comments therefore don't inflate
    comment counts.
- **Directory filter**: selecting a directory name in the "Who could share
  the load" table (or typing/picking one in the Directory field) narrows the
  table and distribution chart to the people listed in an `OWNERS` file in that
  directory or below (`owners.dirs`), showing the full list with no 50-row
  cutoff (unfiltered All Chromium still paginates after 50 rows). When a listed
  directory has no `OWNERS` file in it or below (194 of 755 directories on
  2026Q3, such as `base/containers/`), it falls back to the nearest ancestor
  `OWNERS` file up to `set noparent` (`owners.inherited`, stopping before root
  `OWNERS` when a closer ancestor has owners) and notes where those owners are
  inherited from.
- **Distribution chart**: continuous cumulative distribution line chart of
  either CLs reviewed or comments added across listed owners (lightest to
  busiest, `0%` through `100%`) on a `log10(1 + count)` Y-axis so zero-review
  owners sit cleanly at `0`, drawn as a single series for all Chromium owners
  or for the selected directory's owners in that directory.
- **Per-owner table and factor vs mean**: a single-section table showing each
  owner's CLs reviewed, comments added, and factor compared to the mean per
  listed owner (`CLs vs mean` or `Comments vs mean`, e.g. `5×`, `0.5×`) for
  either all of Chromium or the selected directory. When filtered to a
  directory, an **All Chromium vs mean** column compares each owner's total
  review load across all of Chromium against the all-Chromium owner mean,
  separating owners who carry heavy load elsewhere from active owners with
  lighter overall load. Every column sorts ascending or descending. In the
  unfiltered view, each owner's `Listed in OWNERS` directories are ordered by
  their review volume in the selected range and metric (most reviewed first,
  then alphabetically), so the first three shown before truncation are where
  they review most.

## Data flow

```
gerrit.sqlite + notedb/ ─┐
reviews.sqlite ──────────┴─ review-timeline ─▶ review-timeline.sqlite ─┬─▶ balance-interdiff, balance-cl, …
commits.sqlite, reviews.sqlite, addressed.sqlite, OWNERS ─────────────┴─ review-load ─▶ web/public/review-load/all.json
                                                                                      ├▶ data/private/review-load-people/ ───┬─ r2 publish ─▶ R2
                                                                                      └▶ data/private/review-load-quarters/ ─┘
```

- `python3 -m cosh.review_timeline` (`cosh/review_timeline.py`) writes
  `data/private/review-timeline.sqlite`. It was the Review Balance stage
  `cosh.balance timeline`; both pages read it now, so it is its own step
  and store, and Review Load updates without rebuilding anything of
  balance. One run: the NoteDb walk (`uploads`, `attention`, `votes`;
  incremental by meta-ref tip), the listings' votes for CLs without
  comments (`listing_votes`; incremental by listing body), then
  `cl_reviewers` (per CL and reviewer: `asked_at`, `responded_at`,
  attention hours; and `cl_turns`, each turn that ended before the close
  with its weekday hours and its working hours, the reviewer's and the
  owner's, from each person's working window per quarter in `work_windows`:
  `docs/review-timezones.md`, "Working hours"; each CL redone only when
  its inputs, a working window it used or its accounts' bot status changed:
  `reviewers_done`, `reviewers_bots`). Balance's `cl` stage takes `sent_at` and
  `cl_attention` from `cl_reviewers`. The walk and the listing stages each
  keep a fingerprint of their code in `meta` (`walk_fingerprint`,
  `listing_fingerprint`; `cosh/codefp.py`): when it changes, that stage's
  rows are deleted and it reads every CL or listing again.
- `nice -n 5 python3 -m cosh.review_load` (`cosh/review_load.py`) writes
  the page's files. `python3 -m cosh update` runs both.

Published files: `all.json` in `web/public/review-load/` (committed), the
per-reviewer files in `data/private/review-load-people/`, and the per-quarter
reviewer load files in `data/private/review-load-quarters/`, uploaded when
deploying by `python3 -m cosh.r2 publish review-load/people/v2 review-load/quarters/v1`
to the R2 bucket (`docs/r2.md`; until 2026-11-14 the per-reviewer files were
committed next to `all.json`). On localhost the page reads the local copies:

| File | Holds |
|---|---|
| `all.json` | per quarter: commits, reviewed commits and lines, reviewers, `reviewers_per_commit` (the reviewed commits' own lines, their reviewers summed, those with two or more, and `every`: the lines reviewed had every reviewer read every file), `reviewer_lines` (lines reviewed per reviewer), `reply` (the reviewer's turn to first answer) and `turns` (reviewer response time), each a spread: 10th, 25th, 50th, 75th, 90th, 99th percentile, mean and count; `weekly`: the same aggregate series over `weeks` (the last 104 whole weeks); the table's directories at every level with five quarters of lines, four of the 50th/75th/90th percentile and turns, and the percentiles over the four; `others`: the same for each directory's "Other"; with OWNERS, each directory's seven figures (reviewers, how many did half, owners listed, owners who reviewed, lines reviewed by an owner, non-committers' lines, those two owners approved) and `owners`: the same for everything, the day of the OWNERS files, and the roster (`people`, `dirs`, `inherited`); `top_reviewers`: the top 20 reviewers by CLs reviewed over the newest 52 whole weeks (`weeks` and each reviewer's email, name, CL count, top five active directories, and weekly lines reviewed, comments added and addressed comments); and `prod`: the same series, `weekly` (sharing top-level `weeks`), `dirs`, `others`, `owners` and `top_reviewers` (sharing top-level `weeks`) restricted to production code |
| `<name>.json` | one reviewer, in one file (version 2), fetched in one request: `years`, by year, `{"q": {quarter number: [commits reviewed, lines reviewed, attention weekday hours, CLs counted in them, asked-to-answer hours (summed; the reviewer's working hours since 2026-11-16), answers]}}`; `dirs`, by quarter (the table's four), their 3-level directories `[directory, lines]` (until 2026-11-15 also attention hours and CLs); `turns`, by quarter, `[median working hours, turns]`; `rows`, by table row (`d:<dir>`, `o:<dir>` for its "Other", `o:` for what no listed directory covers), their turns over the four quarters `[50th, 75th, 90th percentile, turns]`; and `prod`, the same four fields restricted to production code (omitted when identical to all code, `{}` when the reviewer reviewed only test files) |
| `<quarter>.json` | one whole quarter (`review-load/quarters/v1/<quarter>.json`, version 1): `people` (active exact-identity addresses), `dirs` (`""` for all of Chromium, then sorted 1-, 2- and 3-level directories), `rows` (parallel flat integer triples `[person_index, cls_reviewed, comments_added, ...]`), and `prod` (`{dirs, rows}` restricted to production code, omitted when identical to all code), independent of today's OWNERS snapshot so finished quarters never change |

`<name>` is the address as typed, lower case, as the Feedback Index names its files
(`cosh.review_feedback.file_name`). The bucket can't be listed, so a
non-owner reviewer's detail is found only by typing their address, while the
owners' subsection lists public `OWNERS` addresses (`docs/plan.md`, ground
rule 3). Until 2026-11-14 a
reviewer's data was one file per year and per table quarter
(`review-load/people/v1/`, named by a salted hash), up to 14 requests of
about 100 bytes each for one lookup.

## Against the goals (`docs/goals.md`)

- **A clean, constructive page (goal 1).** Four trend charts, two directory
  tables and an owners' distribution chart and list. Waits are described
  as time a change waited, not as a reviewer's fault, and the owners' table
  pairs in-directory counts with all-Chromium counts and notes that people
  sit in `OWNERS` files for varied roles, so leads can spot spare capacity
  constructively rather than treat low counts in one directory as neglect.
- **Figures about an individual (goal 2).** Identities use
  `cosh.people.exact_identities`, naming each person by their most recent
  address, and the page computes every range total and histogram bin directly
  from the published quarterly files. A non-owner reviewer's figures appear
  only after their address is typed. The directory table compares like with
  like (a looked-up reviewer's hours per turn against everyone's in the same
  directory). The trend charts don't yet: their lines and waits are drawn
  against all of Chromium's spread, whatever directories they review in.
- **Weekly update (goal 3).** The timeline step reads only CLs and listings
  that are new or changed, then redoes `cl_reviewers` and `cl_turns` for
  those CLs and any whose working windows moved (22 s for a week of CLs); `review-load` takes 172 s and
  3.0 GB (2026-12-12), computing both all-code and production-code views in one pass over the
  37 quarters' OWNERS files (one quarter's at a time), the files of every commit with two or more
  approvers, and streaming `reviews.sqlite`'s comments in primary-key order. A new week updates
  `all.json`'s rolling 104-week aggregate series; because per-reviewer and per-quarter R2 files
  cover only whole quarters and `<quarter>.json` doesn't depend on today's OWNERS snapshot,
  finished quarters never change and no R2 file changes until a quarter completes.
- **Repository volume (goal 4).** `all.json` is 734 KB (223 KB gzipped) on 2026-12-15,
  including the 104-week aggregate series, the OWNERS roster, the past-year top 20 reviewers, and `prod`.
  Per-reviewer files (`review-load/people/v2/`, 3.8 MB gzipped across 6,345 files; `prod`
  omitted for the 37% of reviewers with no test files) and per-quarter files
  (`review-load/quarters/v1/`, 6.6 MB gzipped across 37 files, 229 KB for 2026Q3) live in R2: a completed
  quarter adds one new `<quarter>.json` object and rewrites only the per-reviewer files
  of people active in it.
- **Tokens (goal 5).** None: no model calls.
- **Data flow (goal 6).** One shared store (`review-timeline.sqlite`), one
  publish step, three published stores (`all.json` and two R2 prefixes).

## Not done yet

- The OWNERS figures for one reviewer after their address is typed: what
  they own and review, and the second approvals they gave as a non-owner.
- `per-file` OWNERS rules, and OWNERS as they stood when each commit landed.
- When review was requested before the attention set (2017–2020): NoteDb
  records reviewer additions, which the walk doesn't read, so the wait
  charts start in 2021Q1.

Tests: `tests.test_review_timeline`, `tests.test_review_load`; the page's
in `web/test/` ("review load").
