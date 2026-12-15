# cosh web UI

A static site (Vite + TypeScript, Chart.js as the only runtime dependency),
served from GitHub Pages by `.github/workflows/pages.yml`. It has one page
per dashboard plus a landing page; each is an entry in
`build.rolldownOptions.input` in `vite.config.ts`.

| Page | What | Script | Styles |
|---|---|---|---|
| `index.html` | Landing page: an illustration and one card per dashboard | none | `src/home.css` |
| `value.html` | Value Exchange dashboard (the rest of this file) | `src/main.ts` | `src/style.css` |
| `sentiment.html` | Review Tone: the tone trend (with estimated comments per month), the distribution of every comment of the chosen dates (all, a calendar year or month), praise and "who makes whom happy" boards, sample comments and an anonymous AI-friction list, from `summaries/sentiment_*.json` (`docs/sentiment.md`). Names appear only for praise (`docs/plan.md`, ground rule 5) | `src/sentiment.ts`, `src/tone.ts` | `src/style.css` |
| `balance.html` | Review Balance (draft; its landing-page card has an "In development" box). It opens with a narrative, "Chromium code review load analysis": an intro with a contents list, then eight sections (`#burden`, `#value`, `#quality-nuance`, `#value-sources`, `#capacity`, `#inflection`, `#ai-review`, `#monitor`) whose charts are the earlier analysis's charts drawn again into canvases of their own (ids starting `n-`, `narrative()` in the script) plus the narrative datasets' charts (percentile fans, `fan()`). A full-width "Earlier analysis" break follows, and below it the previous page, unchanged: authors and reviewers, latency, rework, learning curves, cohorts, growth paths and the training chain. All from `summaries/balance.json` (aggregates only; `docs/balance.md`). Figures in its text are `<b data-src data-field data-where data-fmt>` placeholders that the script fills | `src/balance.ts` | `src/style.css` |
| `feedback-index.html` | Feedback Index: the addressed feedback rate (AFR, addressed review comments per 100 lines) by changes landed before; type an email address to see that person's rate and feedback index against their peers', from `public/review-feedback/peers.json` and one file per person named by the normalised address, in the R2 bucket (`src/r2.ts`; on localhost Vite serves the local copies under `r2/`; `cosh/review_feedback.py`, `docs/review-feedback.md`, `docs/r2.md`). The lookup offers no completions. Tone is praise only. Browser tests serve `test/feedback-fixture.ts` | `src/review-feedback.ts`, `src/feedback.ts` | `src/style.css` |
| `review-load.html` | Review Load: commits landed and lines reviewed per reviewer per quarter since 2017 (or per week over the last two years, `#period=week`), with a **Code** switch (**Production code** by default, leaving out tests, non-production directories and unshipped third-party code, with an info popup listing every excluded directory from `all.json`'s `prod.excluded`; `#code=all` for **All code**); turn to first answer and reviewer response time (in the reviewer's working hours), a directory table of the last four quarters shaded by how long changes wait on reviewers, an OWNERS section with a directory table plus a cumulative distribution line chart and sortable list of listed owners' CLs reviewed and comments added (filterable by quarter range and directory, from per-quarter files in R2), and a collapsed **Top 50 reviewers over the past year** section with per-reviewer dual-axis weekly charts of lines reviewed against total and addressed comments per 100 lines and each reviewer's top five active directories; type an email address to add that reviewer's quarterly lines and Yours columns, from one file per reviewer named by the normalised address in the R2 bucket (`src/r2.ts`; on localhost the local copies; `cosh/review_load.py`, `docs/review-load.md`). The lookup offers no completions. Browser tests serve made-up data | `src/review-load.ts`, `src/load.ts` | `src/style.css` |
| `dataflow.html` | Data flow (linked from the landing page's footer, not a card: it is about this project, not Chromium): first a top-to-bottom graph in inline SVG of the flow of the pages ticked in the sticky page filter (sources at the top, pages at the bottom; config files and the model as chips beside each reader; edges routed between boxes with as few crossings as the graph allows, `route` in `src/dataflow-graph.ts`; never wider than its box, shrinking a little or, on a phone, wrapping wide layers, so it never scrolls inside the page), whose nodes light up their lineage when clicked (`#n=<id>` in the URL); then that item's facts, a "what to rerun" planner, and every source, store, step and page in `config/dataflow.json` as tables. The page filter narrows all of them to what the ticked pages need; steps no page needs (analyses, maintenance) appear only when asked, and the search box narrows the tables. Graph rules, the planner and the layout are in `src/dataflow-graph.ts` (no DOM, unit-tested against the real file); `scripts/dataflow.py` has the same rules for the command line | `src/dataflow.ts`, `src/dataflow-graph.ts` | `src/style.css` |
| `404.html` | Page not found: shown for any unknown URL, by GitHub Pages on its own and by `vite preview` through the `cosh-404` plugin in `vite.config.ts`. Its stylesheet and link are relative, so at a made-up path in a subdirectory it shows unstyled | none | `src/home.css` |

To add a dashboard, add its page and an `input` entry in the Vite config,
add a card in `index.html`, a feedback link (below; ask the user to create
its label), a data span subtitle (below), and browser tests that open it. The landing
page's illustration is original: don't use the Chromium or Chrome logos.

Each card's `<p class="sources">` lists every data source its page uses
(Gerrit code review, Chromium git history, Cloudflare Radar …).
Models such as Claude Haiku are tools, not data sources, so they aren't listed.
When a page starts or stops using a source, update its card in the same
change.

## Value Exchange (`value.html`)

It reads only committed, public files, which Vite emits as hashed assets at
build time:

- `summaries/org_weekly.json` and `summaries/weekly_totals.csv`
- `summaries/reviewer_weekly.json` (every reviewer's weekly counts: the
  per-reviewer distribution, the leaderboard and distinct reviewer counts)
- `summaries/area_weekly.json` (every comment by directory and org, in scope
  or not, as a directory tree, plus the path rules: the "Contribution by
  directory" and "Contribution by directory over time" sections, and the
  organization chart when it shows one directory)
- `summaries/area_reviewers.json` (who wrote each directory bucket's comments:
  the Gerrit links and "most active" lines of both directory sections; fetched
  after the first render, so it holds nothing up)
- `data/public/radar_browser_share.csv`
- `config/org_browsers.csv`
- For the Commits metric and the organization chart's Ratio only, fetched
  the first time either is chosen (or on load, if the URL asks for one):
  `summaries/author_weekly.json` (every commit author's weekly commits, like
  `reviewer_weekly.json`) and `summaries/area_commits.json` (commits by
  directory, in `area_weekly.json`'s node and org indexes), then
  `summaries/area_authors.json` (who made them, for the directory links).
  `authorBoard` and `commitBoard` in `src/data.ts` turn them into boards
  shaped like the review ones, with commits in column 6, so the per-person
  and directory code reads either. They're separate because commits touch
  many more directories than comments do: folded into the review files they
  would double what every visit loads.

Loading order: the header (title and intro) is static HTML, so it shows as
soon as the page arrives, with a "Loading…" note under it. `<main>` (the
controls and every section) stays hidden until all the files above except
`area_reviewers.json` have arrived; it's then revealed and rendered in one go,
so no empty chart boxes appear. `area_reviewers.json` is fetched after that
first render, and its arrival rebuilds the two directory sections with links.

Re-rendering: only the controls at the top (the metric, the date range) and
a theme change re-render every section. Every other control re-renders only
the section it sits in (`update(...)` with a `Section` in `src/main.ts`).
Smoothing, for example, rebuilds just the two charts it smooths, and the
heatmap's toggles rebuild just the heatmap. Picking a reviewer builds only
their monthly chart: the leaderboard's pressed row and the spread charts'
ring are updated in place. When adding a control, give it the narrowest
sections it affects. A browser test checks which parts each control
rebuilds.

The join (value ratio = review share ÷ usage share) happens in the browser, in
`src/data.ts`. Radar rows used: `granularity=week`, `device=all`, `days=7`,
`chromium_share`. That share includes Android WebView (credited to Google)
and in-app browsers (Facebook and Instagram credited to Meta, Microsoft 365 to Microsoft), and excludes
iOS; the usage card's fine print says so. Orgs whose browsers have under 0.1%
of Chromium usage get no ratio.

Addressed comments (comments in review threads that led the CL owner to
change the CL; `docs/comment-classifier.md`) is offered once some week is
classified with `cosh classify`. While it is selected, every section shows
only the classified weeks of the range, and a note under the metric picker
says so. It becomes the default once the whole default range is classified.

The contribution metric (review comments by default, or review characters or
reviewed CLs, all counted from comments) covers only the paths
`config/paths.txt` includes. Python applies the scope in `summarize`; the page
only reads the result.

The metric picker sits in a bar (`.metric-bar`) that sticks to the top of
the window (`position: sticky`), so the metric can be switched from anywhere
on the page. `scroll-padding-top` is set from the bar's measured height
(`--metric-bar-h`, kept current by a `ResizeObserver` in `src/main.ts`), so
anchor jumps land just below it.

### Known browser bugs

**Chrome on macOS: the stuck metric bar's buttons jitter while scrolling**
(found 2026-11-04, not yet reported or reduced; to follow up). On a Mac at
device scale factor 2, scrolling with the trackpad makes the toggle buttons
(Addressed comments, Review comments, …) jitter up and down a little, while
the "Contribution metric" legend in the same bar holds steady. Safari on the
same Mac is smooth. Nothing on the page moves the bar: it is plain
`position: sticky; top: 0`, and there are no scroll listeners.

What we know so far:

- Not reproducible in headless Chrome on Linux at 1x, 2x or 200% zoom, using
  wheel scrolling, `scrollTo` in ¼px steps (including with the bar's resting
  position forced to fractional offsets), or compositor-thread scroll
  gestures (`Input.synthesizeScrollGesture`) captured frame by frame. Every
  frame has the bar's text and border on the same device-pixel row. There,
  the bar gets its own composited layer, with a sticky position constraint.
- In the buttons, each `<label>` has `position: relative` and holds an
  `opacity: 0`, absolutely positioned radio stretched over it. Making the labels
  static and hiding the radios with a 1px clip instead (commit 0094ff6,
  reverted in f19167d) did not stop the jitter on the Mac.
- `will-change: transform` on the bar did not help on the Mac either. In
  headless Chrome it made things worse: during compositor scrolling the bar
  was drawn a device pixel low, with page content showing above it in about
  a third of frames, and its layer no longer reported a sticky constraint.
  So the bar has no `will-change`.

Next steps: reduce it to a minimal sticky bar with segmented radio labels,
check it in Chrome on macOS at 2x (trackpad, then mouse wheel), and file a
crbug with the reduction if it still reproduces.

## Date range

One date range (From / To, plus presets) applies to every section. Each date
selects the ISO week it falls in, so a range is always whole weeks; the inputs
snap to that week's Monday and Sunday. Week labels such as `2026-W44` are only
for the URL and the data: the page itself names weeks by their dates (see
"Text and styling"). The pickers span every week any data
covers (Radar goes back to 2023), and the default is the range where review and
usage data both exist.

Over a range:

- Counts (comments, AI and post-merge comments, CLs) are summed.
- Share = the org's summed count ÷ everyone's summed count.
- Usage share = the mean of the org's weekly usage shares, over the range's
  review weeks that have Radar data. Ratio = review share ÷ usage share.
- Reviewers are distinct people over the range, counted from
  `reviewer_weekly.json` (every reviewer, per week and org); a reviewer who
  reviewed for two orgs counts once in each org's row.
- Leaderboard totals are exact sums from the same file. A reviewer's org is
  the one most of their comments in the range resolve to.

## Data span subtitle

Each analysis page has a subtitle under its title saying which data it is
based on and the dates it covers: `<p id="data-span" hidden>` plus a
`<template data-msg="data-span">` with the wording (which names the
sources) and `first` and `last` slots. `src/data-span.ts`'s
`showDataSpan()` fills it from the `data_span` the publishing step wrote
into the page's first file, combining several into the window they all
cover, latest start to earliest end (Value Exchange adds Radar's weeks). The dates follow the data; see
`docs/data-architecture.md`, "Data spans".

## Feedback links

Every page links to a new GitHub issue labelled with the page's name, so
reports arrive sorted: `https://github.com/RByers/cosh/issues/new?labels=<page>`,
where `<page>` is the HTML file's name without `.html` (`home` for the
landing page; `404.html` has none). Put it with the page's caveat or intro
("Please report any issues"), with `target="_blank" rel="noopener"`.
GitHub silently drops a label that doesn't exist in the repository, so a new
page needs its label created first (by the user; agents can't):
`gh label create <page> -R RByers/cosh --description "Feedback on the <title> page"`.
A unit test (`test/unit.test.ts`) fails for a page whose link is missing or
names another label.

## Text and styling

The page's wording lives in each page's HTML (`value.html`, `index.html`), so it can be reviewed and tweaked
there alone; presentation in `src/style.css` (`src/home.css` for the landing page).

- Fixed controls (the metric, smoothing and chart toggles, the range presets,
  the fixed select options, the tiles) are plain markup; the scripts only
  wire them up. The metric buttons also give each metric's name.
- Sentences that depend on the data (section subtitles, captions, notes) are
  `<template data-msg="…">` elements next to the element they fill, with
  `<slot name="…">` values and `data-if` conditions; `src/text.ts` renders
  them (`fill`, `msg`). The opening comment in `value.html` has the syntax.
- Short formats stay in the scripts: hover titles, chart tooltips and axis
  titles, legend counts such as `google.com (12)`, directory row names such
  as `3 more`.
- Name weeks and ranges by their dates, never by ISO week labels
  (`2026-W44`, `2026-W14 to 2026-W44`) or as "ISO weeks": `rangeDates` in
  `src/main.ts` gives `26 Oct – 1 Nov 2026`, `weekTitle` in `src/data.ts`
  gives tooltip titles, and a single week mid-sentence is `week of 26 Oct
  2026`. Labels stay in the URL, the data and the code. A browser test fails
  if one shows in the page's text, hover titles or accessible names.
- Captions don't repeat the selected range: the date picker shows it, and
  the axes and legends make it plain. Say "in the range" or "in this range".
- Scripts don't set inline styles. They set custom properties (`--color`,
  `--share`, `--fill`, `--at`, `--depth`, `--rows`, `--t`) that `style.css`
  turns into colours, widths and heights. Chart.js drawing options are the
  exception, though the charts take their colours and font from CSS.
- Every link off the site opens in a new tab (Gerrit, GitHub, Radar,
  sample-comment links …): `target="_blank" rel="noopener"` on static links
  in the HTML, `a.target = '_blank'` on links the scripts build (SVG links
  too). Links within the site (the crumb, `#` anchors, the landing page's
  cards) stay in the same tab. A browser test checks every page.
- The built pages carry a Content Security Policy (`CSP` in
  `vite.config.ts`; SECURITY.md, "Script injection on the site"). So the
  HTML has no inline scripts, `<style>`, `style=` or `on…=` handlers (add
  listeners in the script), and no script uses `innerHTML` or other HTML
  sinks: the browser refuses them. Data loads only from the site itself.
  The dev server runs without the policy, so check a change against `npm
  test` or `npm run serve`, which use the build.

## Layout

1. **Value ratio**: one dot per browser-owning org, its share of the
   selected metric (addressed comments by default) over the range against its
   mean usage share, both on log axes over the same decades in a square plot
   (`renderParityChart`). The diagonal y = x is a 1.0× ratio: above it, more
   review than usage share. Orgs with none of the metric in the range (e.g.
   samsung.com's addressed comments in some short ranges) still get a dot: as
   on the review chart, both axes then start a power of ten lower and that
   bottom y tick, labelled 0, holds them. Labels dodge each other and the
   dots. Same numbers as the
   table (`orgRangeShares` in `src/main.ts`); smoothing doesn't apply.
2. **Value ratio over time** per org per week in the range. 1× is the vertical middle: the
   lower half is linear 0–1×, the upper half linear 1×–max (`src/scale.ts`).
   Smoothing (default 4 weeks; also off or 3 months, i.e. 13 weeks) plots a trailing running
   average: mean review share ÷ mean usage share over the weeks ending each
   week, using weeks before the range too (`smoothRatios` in `src/data.ts`).
   The usage denominator leaves out Radar's ChromeDerivative bucket
   (`RATIO_EXCLUDED_BROWSERS`), whose 2026-W37 jump is not yet explained.
3. **Contribution by organization**: weekly review comments over the range
   (smoothed like the ratio), one line each for the top 7 orgs and then
   "Other". A toggle switches from the default log axis to a linear axis with
   google.com left out entirely (the next-ranked org takes its slot). The
   Directory field limits the chart to one directory and everything below it
   (`dirWeeklyCounts`): typed with or without the trailing slash, or picked
   from the 3,000 busiest. It then counts every comment there from
   `area_weekly.json`, in scope or not, and the subtitle says how much of it
   the rest of the page leaves out. For reviewed CLs, a CL with comments in
   two of its subdirectories counts in each; likewise for commits.
   **Ratio** (Off by default, `ratio=1` in the URL) plots the chosen review
   metric over commits instead, org by org and week by week (a ratio of the
   running means; `ratioSeries`). With Commits chosen, it plots addressed
   comments over commits. Both halves fold the same orgs into Other
   (`ratioOrgs`); weeks with no commits, or (for addressed comments) no
   classified week in the window, are gaps. A note under the toggles says
   "Ratio shows … over commits".
4. **Chromium browser usage** from Cloudflare Radar, per browser, over the range,
   with a marker and a note on the 2026-W37 ChromeDerivative jump.
5. Totals for the range, plus a table with every value shown in the charts.
6. **Contribution by directory** (`src/areas.ts`, `dirRows` in `src/data.ts`):
   every comment in the range, in scope or not, as a tree for the selected
   metric. The top level lists the 20 largest top-level directories (plus
   `area` prefixes from `config/paths.txt`, such as `third_party/blink/`),
   then an "N more" row. Re-included directories such as `components/viz/`
   stay inside their parents. ▸ opens a directory into its subdirectories, plus a "rest of"
   row for files directly in it and subdirectories too small to keep, so
   children add up to their parent. Each level lists 20 entries, then
   "N more"; opening that lists the next 20 one level deeper (and another
   "more" if any are left). ▾ closes anything again; what is open isn't kept
   in the URL. Each row has a bar for its volume on a shared scale set by the
   top level, solid for the part in scope and hatched for the part the scope
   leaves out (a partly included directory, like `components/`, has both;
   each name is tagged "included", "excluded" or "mixed"), a
   100% bar of its split across the top 7 coloured orgs plus "Other", and the share
   not from google.com. For reviewed CLs, a CL with comments in two
   directories counts in each. A note lists the path rules (from the
   summary's metadata) and how comments are placed on files.
7. **Contribution by directory over time** (`src/heatmap.ts`, `heatGrid` in
   `src/data.ts`): the same drill-down rows against time bins of 1 week, 4
   weeks (default), 3 months (13 weeks) or 1 year (52 weeks), lined up
   with the range's end. The Organization selector picks every org, every org but google.com, or one org (the 25
   busiest in the range); rows are ranked by what it selects. With several
   orgs each cell is a small stacked column of the org mix, its height the
   cell's volume against the row's busiest bin ("Volume") or full height
   ("Share"). With one org each cell is shaded in that org's colour by its
   volume against the busiest cell, on a square-root scale, or by its share of
   the directory's review. A cell's hover text gives the numbers and the
   emails of its three most active reviewers; clicking it opens those reviewers' CLs in the
   directory and weeks on Gerrit (`gerritDirUrl`). Each directory row's
   "chart" button shows it in the organization chart. A table, so cells have
   row and column headers; the directory column stays put while the bins
   scroll sideways on narrow screens.
8. **Review complexity by directory over time** (`src/complexity.ts`,
   `complexityGrid` in `src/data.ts`): just above Per review, to show how
   review complexity varies across the codebase. The same table, month ticks
   and expandable directory rows as Contribution by directory over time (shared
   helpers in `src/heatmap.ts`). Each cell is the metric per review in that
   directory and time bin; under Reviewed CLs the metric is review comments,
   as in Per review. A review is one org's comments on one CL in the
   directory: area_weekly's `cls` column, summed over orgs. Cells shade from
   the surface to the accent colour, on a scale from the 5th to the 95th
   percentile of the shaded cells (`complexityScale`): the figures sit in a
   narrow band well above 0. Cells with under 10 reviews (`COMPLEXITY_MIN`)
   stay grey. Rows are ordered by reviews over the range, and each shows its
   figure over the whole range. Columns default to 3 months (`cxb` in the
   URL), as weekly figures rest on few reviews. Show: Complexity (the
   default) or Volume (`cxv=volume`), which shades each cell by its reviews
   against the busiest cell on a square-root scale, like the org heatmap's
   Volume, and totals rows in reviews: what the figures rest on. The legend
   is only the ramp; the grey cells are explained in the caption. It covers every directory,
   in scope or not, but leaves out `(no file)`: those comments are mostly
   sign-offs and a third of all reviews. Comments count in the week written,
   CLs in the week closed. From `area_weekly.json`; no extra data.
9. **Contribution depth** (`orgPerReviewSpreads` in `src/data.ts`, the same
   `renderSpreadChart`, on a linear axis from 0): just above the per-reviewer
   spread and on the same org rows, each reviewer's metric over the range divided by their reviewed
   CLs (CLs they commented on), or review comments per review under the
   Reviewed CLs metric. Under Commits it shows each author's files changed
   per commit instead (`orgFilesPerCommitSpreads`, from `author_weekly.json`'s
   files column: every file their counted commits change), on a log axis, for
   authors with at least 3 commits. Its heading, “Contribution depth”, stays
   the same whatever the metric, like every section's.
   Only reviewers with at least 3 reviewed CLs (`PER_REVIEW_MIN`) and a
   review comment count; under addressed comments those with none addressed
   sit at 0. The table gives each row's reviewers, quartiles and “All
   reviews”, the row's pooled total ÷ its reviews. Comments count in the
   week written and CLs in the week closed, so a range's edges are
   approximate. From `reviewer_weekly.json`; no extra data.
10. **Contribution per person** (`orgSpreads` in `src/data.ts`,
   `renderSpreadChart` in `src/charts.ts`): a strip plot of each reviewer's
   total for the metric over the range, one dot per reviewer on a log axis,
   one row per org: the 10 orgs with the largest total, then everyone else
   (gmail.com included) as Other. Each row with at least 5 reviewers has a
   box over its middle half (25th to 75th percentile) and a line at the
   median. Hovering a dot gives the reviewer's email; clicking it opens their monthly
   chart, as on the leaderboard. A table under the chart gives each org's
   reviewers, quartiles, top 10%'s share and total. Reviewers with 0 of the
   metric are left out, except under addressed comments, where everyone who
   wrote a review comment counts and those with none addressed sit at 0.
   From `reviewer_weekly.json`; no extra data.
11. **Leaderboard**: the top 25 (or 50, 100, 200, or all) reviewers by review
   comments over the range, for every organization, all but google.com, or
   one organization (the 25 with the most review in the range), one
   compact bar each, coloured by org. Orgs with a colour get a legend
   entry; the rest are muted and named on their rows, not in the legend. Clicking a
   reviewer opens their monthly chart over the picked range: one bar per
   calendar month (by each week's Thursday, `monthlyTotals`) of review
   comments, with addressed comments filled in from the month's classified
   weeks. Hovering a month gives its totals, and says when the range covers
   only part of it. The chart comes
   from `reviewer_weekly.json` (no extra data) and has the link to the CLs
   they commented on, on Gerrit. Under Commits, the leaderboard and the
   per-person spread rank commit authors (`author_weekly.json`), and the
   monthly chart adds their commits per month as a curved line on an axis of
   its own; hovering a month shows its point and total. It also links to
   their merged CLs.
   **Find a person** (`src/personsearch.ts`, `findPeople` in `src/data.ts`)
   opens anyone's chart by name or email, ranked or not. It suggests nothing
   until something is typed, then at most 10 people: those whose name or
   email starts with the text, then those with a word that does, then any
   other match, the most active in the range first. It searches every
   reviewer and, once loaded (the first keystroke fetches them), every commit
   author. Arrow keys and Enter, or a click, pick one; Escape closes the list.
12. **How review threads are classified** (once some week is classified):
   one bar splitting the range's classified reviewer-started threads by how
   each was decided (owner's "Done", Haiku addressed, Haiku no change, no
   owner reply), and example threads per outcome with Gerrit links. The
   examples come from `summaries/thread_examples.json`, which is fetched
   the first time a list is opened. It never shows an acceptance rate:
   threads without a change aren't bad review (`docs/comment-classifier.md`,
   "UI principle").

**Org colours are worked out from the data, and the same in every chart.** One
map (`orgColorSlots`) colours orgs everywhere: the value charts and table,
and every review section (the organization chart, both directory charts,
the per-review and per-reviewer spreads, the leaderboard and the reviewer
chart). It has 12 colours, `--org-1..12` in `style.css`: six vivid hues for
the 6 orgs with the most review comments over all the data, then the same
six hues muted. The muted ones go first to the value charts' orgs without a
vivid colour, then to the next orgs by review comments. No two orgs share a
colour, and the range, metric and filters never repaint an org. An org the
review charts name (`namedOrgs`: at least 0.25% of review comments over the
range) but that has no colour is never folded into "Other": it gets its own
series, legend entry and row in grey, dashed in the organization chart so it
reads apart from "Other". With today's data that happens only in short
ranges (4 weeks or less), for small orgs such as januschka.com.

The map is computed when the page loads, from the data the page ships with,
so it is fixed for a given data build but not across builds: an org that
grows enough over all the data takes a colour on its own, and that can move
other orgs' colours. That is deliberate (user's choice, 2026-11-05) over a
hand-kept org → colour list.

The metric, range, smoothing and review-chart scale are kept in the URL hash
(`#metric=cls&from=2026-W14&to=2026-W44&smooth=4`; `from`/`to` are left out
while "All data" is picked, so that link follows new data, plus `&rscale=linear` for
the linear review chart, `&lbn=100` (or `&lbn=all`) for a longer leaderboard, `&lbo=<org>` for
its organization (`*-google.com` for all but google.com; old `&lbg=0` links
still work), `&dir=<path>` for the organization chart's directory,
and `&hm=<org>` (`*-google.com` for all but google.com), `&hmb=1|13|52` and
`&hmv=share` for the heatmap, and
`&lbr=<account id>` for the reviewer chart). Old `#week=2026-W44` links open that one week, and
an old `dirs=` parameter is ignored.

Each card (`section.card` in `value.html`, with an `id`) starts with a blue `#`
link. Clicking it adds `&card=<id>` to the hash, keeping the rest of the state,
so the URL can be shared; opening it scrolls to that card once the page has
rendered. A bare `#<id>` (e.g. `#leaderboard`) works too, with the default state.
A new card needs an `id` and its own `<a class="card-anchor">` before its `<h2>`.

Collapsed `<details>` sections (the methodology `<details id="method">` on the
Feedback Index, Review Load and Review Timezones, and `<details id="top-reviewers">`
on Review Load) can be linked into too: each section or methodology heading or
paragraph has an `id` and starts with an `<a class="section-anchor">` to itself.
`src/anchors.ts` opens every `<details>` around the element a `#<id>` names
(including the `<details>` itself), on load, when the hash changes, or when an
already-active `#<id>` link is clicked again, and keeps scrolling to it as the
page's data and charts render, until the reader scrolls, types or clicks. A new
collapsed section or methodology part gets an `id` and its own `section-anchor`
the same way.

## Commands

In a worktree, don't run `npm ci` or `npm install`: symlink the main
checkout's dependencies with `ln -s /home/rbagent/projects/cosh/web/node_modules
web/node_modules`, and leave the link in place (git ignores it, and `git
worktree remove` cleans it up; removing it yourself triggers a permission
prompt).

```
cd web
npm ci
npm run serve      # for the user: http://localhost:7212 (landing page), /value.html (Value Exchange)
npm run dev        # dev server with hot reload, random port: for agents' own checks
npm run build      # -> web/dist
npm run preview    # serves web/dist once, without rebuilding
npm test           # build + unit tests + headless Chrome tests
```

`npm run serve` (`serve.mjs`) builds once, then runs `vite build --watch`
and `vite preview` together. An edit is rebuilt within seconds: reload the
page to see it (there is no hot reload). Preview starts only after the first
build succeeds, and Ctrl-C or killing it stops both.

The watch build reads the config once and watches only files the build
imported, so `serve.mjs` restarts it (a full build under the current config)
when new files could change what is built:

- `vite.config.ts`, `package.json` or `tsconfig.json` changes;
- an `.html` file appears in or leaves `web/`;
- anything under `public/` changes, once it has been quiet for 5 seconds.

So a new page (its `.html` plus its `input` entry) and new files in
`public/` show up without restarting the server. If the build can't start,
for instance on a config that doesn't parse, preview keeps serving the last
build and the build is tried again at the next such change. A new npm
dependency still needs `npm install` and a restart.

The user's server on cosh's user port (`7212`, `~/projects/argus-config/ports.md`)
runs from the main checkout as the systemd user service `cosh-serve.service`
([`cosh-serve.service`](cosh-serve.service)) inside `python3 -m cosh.web_sandbox --serve`
(`SECURITY.md`, "Sandboxing third-party web tooling and the weekly update";
`MemoryMax=2G`, `MemorySwapMax=0`), so it outlives sessions and reboots while
keeping credentials, `/protected` and raw databases unmounted. One-off sandboxed
builds run without network via `python3 -m cosh.web_sandbox npm run build`.
Install and start the service once from the main checkout with:

```
systemctl --user enable --now /home/rbagent/projects/cosh/web/cosh-serve.service
```

It takes a few seconds to build before the port answers. Restart it (after
`npm install`, or when the page looks stale) with:

```
systemctl --user restart cosh-serve.service
systemctl --user status cosh-serve.service   # state and the last build's output
```

### Dev server ports

Ports follow `~/projects/argus-config/ports.md`. 7212 is cosh's user port,
forwarded to the laptop over SSH, and only `vite preview` (`npm run serve`)
uses it, with `strictPort` so a clash fails loudly.

- **The dev server (`npm run dev`) always takes a random port** in
  20000–32767, whoever runs it. It is for agents' own checks, never for the
  user's browser: it serves source files on request, and every account on
  argus can reach it (SECURITY.md, "Dev servers and the forwarded user port").
- **Preview** takes the user port for the user (outside an agent session).
  Started under Claude Code (`CLAUDECODE=1`) or Antigravity
  (`ANTIGRAVITY_AGENT`) it gets a random port too, unless `DEV_PORT=user` is
  set: an agent hands the user a server with `DEV_PORT=user npm run serve`
  (also `! DEV_PORT=user npm run serve` at the Claude prompt). If the user port
  is taken, it fails; tell the user rather than stopping a server you didn't
  start.
- Both listen on `localhost` only. Never pass `--port 0`: Vite treats it as
  unset and falls back to 5173, another project's user port.
- `server.fs.allow` lists only what the pages import (`web/`, `summaries/`,
  `data/public/`, `config/`, `scripts/sentiment_prompts/`), and `fs.deny`
  blocks `secrets*` and `data/private/**`. A page that imports from a new
  folder needs it added there; the dev server logs "outside of Vite serving
  allow list" otherwise.

The browser tests always use a random port in that range.

The browser tests use `puppeteer-core` with an installed Chrome
(`/usr/bin/google-chrome`, override with `CHROME_PATH`); they download no
browser. Run them with `SCREENSHOT_DIR=/some/dir` to also save light and dark
full-page screenshots, or with `CPU_THROTTLE=3` to slow each page down 3x and
shake out timing races that a slower GitHub Actions runner could hit. (Run a
few tests at a time at 6x; the longest exceed their 30 s timeout there.)
Vitest is capped at 4 workers, with test files run
serially.

### Writing browser tests

- **Never sleep.** Wait for something the page does: `body[data-ready]`,
  `body[data-area-links]` (the late Gerrit-link data, which rebuilds the
  directory rows), `body:not([data-pending])` (`pickMetric`), a selector, or a
  `waitForFunction` condition. `open()` waits for the first two.
- **Every page open costs a full data load and render** (about 1 s), and so
  does every control change that re-renders the page (about 0.4 s). A test
  that only reads the default page uses `defaultPage()`, one page shared by
  all such tests; it fails a test that leaves it changed (URL, scroll or a
  pending render). Change state through the page's controls rather than
  opening it again with another URL.
- URL state: each control's test checks what it writes to the URL, and one
  test opens a URL with every setting and checks it is read back. Add a new
  setting to that test rather than reloading in its own.
- Don't assert the wording of static notes in `value.html`; the tests check
  behaviour and data, not copy.
