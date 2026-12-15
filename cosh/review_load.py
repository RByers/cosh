"""The Review Load page's data (web/review-load.html, docs/review-load.md):
how much review work lands on Chromium's reviewers, how long changes wait
for them, and where.

Offline: reads commits.sqlite, reviews.sqlite and review-timeline.sqlite,
read-only, and fetches nothing. No comment text is read.

  nice -n 5 python3 -m cosh.review_load [--out DIR] [--people-out DIR] [--quarters-out DIR] [--no-people]

Writes web/public/review-load/all.json (committed): every quarter's figures,
Writes web/public/review-load/all.json (committed): every quarter's figures,
the directory and OWNERS tables (with the OWNERS roster), the two-year weekly
series, and `prod` (the same restricted to production code, leaving out test
files, non-production directories and unshipped third_party libraries). Under data/private/review-load-people/ and
data/private/review-load-quarters/, gzipped, which `python3 -m cosh.r2 publish`
uploads to the R2 bucket (docs/r2.md):
- review-load-people/<name>.json.gz: one file per reviewer,
  {"v": 2, "years": {year: {"q": {quarter of the year: figures}}},
   "dirs": {quarter: their directories, for the table's four quarters},
   "prod": {...}}   # omitted when identical to all code; {} when test-only
  and {"see": <name>} for each other address of a reviewer, so typing any of
  them finds them. <name> is the Feedback Index's (cosh.review_feedback.file_name:
  the address as typed, lower case). The bucket can't be listed, so the page
  finds a person only when their address is typed.
- review-load-quarters/<quarter>.json.gz: one file per whole quarter, each
  active reviewer's CLs reviewed and review comments added, overall and per
  1-, 2- and 3-level directory (plus `prod` when test files exist), for the
  owners' distribution and table.

 Attention-set figures start in 2021Q1. Whole quarters from 2017Q3, plus the
last two years (104 whole weeks) in `all.json`'s `weekly` for the page's
weekly timeframe option; the directory tables and per-reviewer R2 files cover
whole quarters only, so a week of new data updates `all.json` without rewriting
the per-reviewer files until a quarter completes (docs/goals.md, goals 3 and 4).

Population. Commits: main's first-parent history from 2017-07-01. "Reviewed"
commits: by a person (not a bot), not a revert, not part of a large-scale
change, and not mechanical (100+ files, or 10+ files with a repetition ratio
of 0.8+), with a Reviewed-by footer naming someone other than the author.
Each such reviewer reviewed the commit's lines (insertions plus deletions; a
renamed file counts by the lines changed, binary files 0), so a commit with
two reviewers counts its lines twice: the page measures review work.
Gerrit figures cover the same commits' CLs, by the quarter they landed.

People are exact identities (cosh.people.exact_identities), the same as the
Feedback Index's: addresses merge only on evidence, never by domain.
"""

import argparse
import bisect
import functools
import json
import os
import re
import resource
import shutil
import sqlite3
import statistics
import subprocess
import time
from collections import defaultdict
from datetime import datetime, timezone

from . import classify, commits as C
from . import data_span, owners, paths, r2, review_timeline, store, summarize
from .people import exact_identities, is_bot_email
from .review_feedback import file_name
from . import work_hours

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "web", "public", "review-load")
FIRST_QUARTER = "2017Q3"       # Gerrit and Reviewed-by footers start mid-2017
ATTENTION_FROM = "2021Q1"      # Chromium's Gerrit got the attention set in late 2020
TABLE_QUARTERS = 4             # the directory table's quarters (plus one before, for the first change)
WEEKS = 104                    # two years of whole weeks, for the weekly charts
TOP_REVIEWERS = 50             # top reviewers in the past-year sub-analysis
TOP_WEEKS = 52                 # newest complete weeks shown for the top reviewers
TOP_REVIEWER_DIRS = 5          # top active directories listed per top reviewer
MIN_DIR_LINES = 5_000          # a directory is listed with this many reviewed lines in the table's quarters
MECH_FILES, MECH_REP_FILES, MECH_REP = 100, 10, 0.8      # as commits.mechanical
WEEK = 7 * 86400

_HIT_TEST_RE = re.compile(r"hit[_-]?test(?:ing|s)?", re.I)
_SUBWORD_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|[^A-Za-z]|$)|[A-Z]?[a-z]+")
_NON_TEST_WORDS = frozenset({
    "attest", "attested", "attester", "attesting", "attestation", "attestations",
    "contest", "contested", "contesting", "contests",
    "protest", "protested", "protesting", "protests",
    "detest", "detested", "testament", "testaments",
    "latest", "fastest", "shortest", "nearest", "tightest", "strictest",
    "greatest", "brightest", "lightest", "whitest", "cutest", "mutest",
    "bytestream", "bytestreams", "bytestring", "bytestrings", "bytestr",
    "readablebytestream", "clearwebsitestorage", "clearwebsitestoragedialog",
    "websitestorage", "getlightestimate", "lightestimate",
    "instantiatestreaming", "remotestreams", "remotestream",
    "hittest", "hittesting", "hittests", "hittestsource",
})


def is_test_path(path):
    """True when a directory or file name in `path` carries the word 'test'
    (including compounds such as unittest, browsertest, javatests, testdata,
    web_tests, and CamelCase *Test), excluding non-test words that contain
    those letters (hit_test, attestation, latest, bytestream)."""
    if "test" not in path.lower():
        return False
    cleaned = _HIT_TEST_RE.sub("", path)
    if "test" not in cleaned.lower():
        return False
    for w in _SUBWORD_RE.findall(cleaned):
        wl = w.lower()
        if "test" in wl and wl not in _NON_TEST_WORDS:
            return True
    return False


# Directories that are non-production code even when their path doesn't say
# "test" (docs/review-load.md, "Production code"): CI/infra, coding-agent
# tooling, tools/ (including metrics XML and perf benchmarks), build system,
# documentation, nested dev/build tools, Android/Mojo baselines, Views
# examples, and net test-certificate data.
NON_PROD_PREFIXES = (
    "infra/",
    "agents/",
    "tools/",
    "build/",
    "buildtools/",
    "docs/",
    "styleguide/",
    "ios/agents/",
    "ios/build/",
    "ios/architecture/",
    "components/cronet/gn2bp/",
    "components/cronet/tools/",
    "ui/webui/resources/tools/",
    "android_webview/tools/",
    "third_party/blink/tools/",
    "chrome/android/expectations/",
    "android_webview/expectations/",
    "mojo/golden/",
    "ui/views/examples/",
    "net/data/",
)
# Directory segments excluded at any depth (not filenames, and never bare
# "agents" or "tools" so shipped browser features like chrome/browser/agents/
# and chrome/browser/actor/tools/ stay in production).
NON_PROD_SEGMENTS = frozenset({"_agents", "docs"})

_SHIPPED_RE = re.compile(r"^\s*Shipped(?:\s+in\s+Chromium)?\s*:\s*(\S+)", re.I | re.M)
_RUST_VENDOR_RE = re.compile(r"^(.*)-(v\d+(?:_\d+)*)$")
_RUST_CRATES_PREFIXES = (
    "third_party/rust/chromium_crates_io/vendor/",
    "third_party/rust/chromium_crates_io/patches/",
)


def parse_readme_shipped(text):
    """True when README.chromium marks any entry Shipped: yes, False when every
    Shipped: line is 'no', None when no Shipped: line is present."""
    vals = [m.group(1).lower() for m in _SHIPPED_RE.finditer(text)]
    if not vals:
        return None
    if all(v.startswith("no") for v in vals):
        return False
    if any(v.startswith("yes") for v in vals):
        return True
    return None


class UnshippedThirdParty:
    """Identifies third_party paths whose README.chromium says Shipped: no.

    `shipped` maps directory prefixes with a trailing slash (e.g.
    'third_party/mutter/') to True (shipped) or False (unshipped). Paths look
    up their nearest ancestor with a README.chromium; Rust crates under
    third_party/rust/chromium_crates_io/{vendor,patches}/<crate>-v<ver>/ map to
    third_party/rust/<crate_underscored>/v<ver>/ (falling back to the crate's
    other versions if all agree)."""

    def __init__(self, shipped, tip_dirs=None):
        self.shipped = dict(shipped)
        self.tip_dirs = None if tip_dirs is None else frozenset(tip_dirs)
        crate_vals = defaultdict(set)
        for d, val in self.shipped.items():
            if d.startswith("third_party/rust/"):
                parts = d.split("/")
                if len(parts) >= 5:
                    crate_vals[parts[2]].add(val)
        self._rust_crate = {c: (True if True in vs else False) for c, vs in crate_vals.items()}
        self._memo = {}

    def _dir_unshipped(self, d):
        if d.startswith(_RUST_CRATES_PREFIXES):
            parts = d.split("/")
            if len(parts) >= 5:
                m = _RUST_VENDOR_RE.match(parts[4])
                if m:
                    crate, ver = m.group(1).replace("-", "_"), m.group(2)
                    val = self.shipped.get(f"third_party/rust/{crate}/{ver}/")
                    if val is None:
                        val = self._rust_crate.get(crate)
                    if val is not None:
                        return not val
        cur = d
        while cur:
            if cur in self.shipped:
                return not self.shipped[cur]
            head, sep, _ = cur.rstrip("/").rpartition("/")
            cur = head + "/" if sep else ""
        return False

    def is_unshipped(self, path):
        if "third_party/" not in path:
            return False
        head, sep, _ = path.rpartition("/")
        d = head + "/" if sep else ""
        ans = self._memo.get(d)
        if ans is None:
            ans = self._memo[d] = self._dir_unshipped(d)
        return ans


def read_unshipped_third_party(repo, revs):
    """Read README.chromium files from `revs` (ordered newest to oldest) in the
    local Chromium clone (offline, GIT_NO_LAZY_FETCH=1). The newest rev's
    Shipped: line wins for each directory; earlier revs fill in directories
    deleted before tip."""
    shipped = {}
    tip_dirs = set()
    seen_revs = set()
    first = True
    for rev in revs:
        if not rev or rev in seen_revs:
            continue
        seen_revs.add(rev)
        names = []
        with subprocess.Popen(["git", "--git-dir", repo, "ls-tree", "-r", "--name-only", "-z", rev],
                              stdout=subprocess.PIPE, env=C.ENV) as p:
            rest = b""
            for chunk in iter(lambda: p.stdout.read(1 << 20), b""):
                *done, rest = (rest + chunk).split(b"\0")
                for x in done:
                    if b"readme.chromium" in x.lower():
                        n = x.decode("utf-8", "replace")
                        if os.path.basename(n).lower() == "readme.chromium":
                            head, sep, _ = n.rpartition("/")
                            d = head + "/" if sep else ""
                            if d not in shipped:
                                names.append((n, d))
        if p.returncode:
            raise subprocess.CalledProcessError(p.returncode, p.args)
        if not names:
            first = False
            continue
        out = subprocess.run(["git", "--git-dir", repo, "cat-file", "--batch"],
                             stdout=subprocess.PIPE, env=C.ENV, check=True,
                             input="".join(f"{rev}:{n}\n" for n, _ in names).encode()).stdout
        pos = 0
        for _, d in names:
            nl = out.index(b"\n", pos)
            head = out[pos:nl].split()
            if head[-1] == b"missing":
                pos = nl + 1
                continue
            size = int(head[2])
            val = parse_readme_shipped(out[nl + 1:nl + 1 + size].decode("utf-8", "replace"))
            pos = nl + 1 + size + 1
            if val is not None and d not in shipped:
                shipped[d] = val
                if first:
                    tip_dirs.add(d)
        first = False
    return UnshippedThirdParty(shipped, tip_dirs=tip_dirs)


def excluded_summary(unshipped=None):
    """Excluded directory rules for all.json's `prod.excluded` (shown in the
    Review Load page's info popup). Drops child directories already covered by
    test/non-production rules or by an unshipped parent README.chromium."""
    unshipped_cur, unshipped_hist = [], []
    if unshipped is not None:
        raw_no = sorted(d for d, val in unshipped.shipped.items()
                        if not val and not is_non_prod_path(d + "x", None))
        keep = []
        for d in raw_no:
            cur = d.rstrip("/").rpartition("/")[0]
            covered = False
            while cur:
                anc = cur + "/"
                if anc in unshipped.shipped:
                    covered = not unshipped.shipped[anc]
                    break
                cur = cur.rpartition("/")[0]
            if not covered:
                keep.append(d)
        if unshipped.tip_dirs is None:
            unshipped_cur = keep
        else:
            unshipped_cur = [d for d in keep if d in unshipped.tip_dirs]
            unshipped_hist = [d for d in keep if d not in unshipped.tip_dirs]
    out = dict(dirs=sorted(NON_PROD_PREFIXES), segments=sorted(NON_PROD_SEGMENTS), unshipped=unshipped_cur)
    if unshipped_hist:
        out["unshipped_historical"] = unshipped_hist
    return out


def is_non_prod_path(path, unshipped=None):
    """True when `path` is excluded from Production code: a test path, under a
    non-production directory (NON_PROD_PREFIXES or NON_PROD_SEGMENTS), or in a
    third_party directory whose README.chromium says Shipped: no."""
    if is_test_path(path):
        return True
    if path.startswith(NON_PROD_PREFIXES):
        return True
    head, sep, _ = path.rpartition("/")
    if sep and any(seg in NON_PROD_SEGMENTS for seg in head.split("/")):
        return True
    return bool(unshipped is not None and unshipped.is_unshipped(path))


def quarter(t):
    d = datetime.fromtimestamp(t, timezone.utc)
    return f"{d.year}Q{(d.month - 1) // 3 + 1}"


def reviewer_windows(tdb):
    """A function (account, time) -> the start hour (UTC) of the account's
    working window (work_windows, cosh/work_hours.py) in that time's quarter;
    failing that their latest earlier one, or their earliest; None without any."""
    by = defaultdict(list)
    for a, q, s in tdb.execute("SELECT account_id, quarter, start_h FROM work_windows ORDER BY account_id, quarter"):
        by[a].append((q, s))

    def at(account, t):
        ws = by.get(account)
        if not ws:
            return None
        i = bisect.bisect_right(ws, (quarter(t), 24))
        return ws[i - 1][1] if i else ws[0][1]
    return at


def quarter_start(q):
    return int(datetime(int(q[:4]), (int(q[5]) - 1) * 3 + 1, 1, tzinfo=timezone.utc).timestamp())


def next_quarter(q):
    y, n = int(q[:4]), int(q[5])
    return f"{y + 1}Q1" if n == 4 else f"{y}Q{n + 1}"


def quarters(first, last):
    out = [first]
    while out[-1] < last:
        out.append(next_quarter(out[-1]))
    return out if first <= last else []


def last_whole_quarter(end):
    """The newest quarter that ends at or before `end` (unix seconds)."""
    q = quarter(end)
    y, n = int(q[:4]), int(q[5])
    return f"{y - 1}Q4" if n == 1 else f"{y}Q{n - 1}"


def week_floor(t):
    """Monday 00:00 UTC on or before `t` (unix seconds; 1970-01-01 was Thursday)."""
    return ((t + 3 * 86400) // WEEK) * WEEK - 3 * 86400


def week_ceil(t):
    """Monday 00:00 UTC on or after `t` (unix seconds)."""
    f = week_floor(t)
    return f if f == t else f + WEEK


def iso_week(t):
    y, w, _ = datetime.fromtimestamp(t, timezone.utc).isocalendar()
    return f"{y}-W{w:02d}"


def data_end(ddb, gdb):
    """Where both sources end: the Monday after the last fetched Gerrit week,
    and the newest commit on main."""
    row = ddb.execute("SELECT v FROM meta WHERE k = 'fetched_weeks'").fetchone()
    weeks = sorted(json.loads(row[0])) if row and row[0] else []
    if not weeks:
        raise SystemExit("reviews.sqlite records no fetched weeks")
    y, w = weeks[-1].split("-W")
    gerrit = int(datetime.fromisocalendar(int(y), int(w), 1).replace(tzinfo=timezone.utc).timestamp()) + WEEK
    return min(gerrit, gdb.execute("SELECT max(landed_at) FROM commits").fetchone()[0])


def r1(x):
    return round(x, 1)


def table_rows(d, listed, parents):
    """The keys of the table rows a 3-level directory's turns count in, as the page's tree has them:
    "d:<dir>" for each listed directory it is in; "o:<dir>" for the "Other" of the deepest one when that
    has listed children (files directly in it count there too); "o:" when none is listed (shown only
    for a looked-up reviewer)."""
    up = [x for x in dir_levels(d) if x in listed]
    if not up:
        return ("o:",)
    return (*(f"d:{x}" for x in up), *((f"o:{up[-1]}",) if up[-1] in parents else ()))


PCTS = (0.5, 0.75, 0.9)


def weighted_pcts(hw, fs=PCTS):
    """The weighted percentiles `fs` of [(hours, weight)], rounded; None without any."""
    hw = sorted(x for x in hw if x[1] > 0)
    if not hw:
        return None
    tot, out, acc, k = sum(w for _, w in hw), [], 0.0, 0
    for f in fs:
        while k < len(hw) - 1 and acc + hw[k][1] < f * tot - 1e-9:
            acc += hw[k][1]
            k += 1
        out.append(r1(hw[k][0]))
    return out


def yoy_quantiles(lists, step):
    """For the latest period and `step` periods earlier, the 1st..99th percentiles (99 values each)
    as `dict(prev=[...], cur=[...])`, or None without both periods."""
    if len(lists) <= step:
        return None
    prev, cur = lists[-1 - step], lists[-1]
    if not prev or not cur:
        return None
    q = lambda xs: [round(v, 2) for v in (statistics.quantiles(xs, n=100, method="inclusive") if len(xs) > 1 else xs * 99)]
    return dict(prev=q(prev), cur=q(cur))


def spread(lists, shown=None):
    """Percentiles (10th, 25th, 50th, 75th, 90th, 99th), mean and count of each quarter's values
    (all None where `shown` is false)."""
    shown = shown or [True] * len(lists)
    out = {k: [] for k in ("p10", "p25", "p50", "p75", "p90", "p99", "mean", "n")}
    for xs, ok in zip(lists, shown):
        qs = (statistics.quantiles(xs, n=100, method="inclusive") if len(xs) > 1 else xs * 99) if ok and xs else None
        for k, i in (("p10", 9), ("p25", 24), ("p50", 49), ("p75", 74), ("p90", 89), ("p99", 98)):
            out[k].append(round(qs[i], 2) if qs else None)
        out["mean"].append(round(statistics.fmean(xs), 2) if ok and xs else None)
        out["n"].append(len(xs) if ok else 0)
    return out


def dir_levels(d):
    """A 3-level directory and its parents: 'a/b/c/' -> ['a/', 'a/b/', 'a/b/c/']."""
    parts = d.rstrip("/").split("/")
    return ["/".join(parts[:i]) + "/" for i in range(1, len(parts) + 1)]


def load_commits(gdb, start, end, ids, with_cid=False):
    """(every commit's (landed_at, by a person) — or (commit_id, landed_at, by a person)
    when `with_cid` — and the reviewed commits {commit_id: dict(at, n, reviewers)}) of [start, end)."""
    rep = dict(gdb.execute("SELECT commit_id, ratio FROM repetition"))
    landed, reviewed = [], {}
    for cid, email, at, n, bot, rb, revert, files, lsc in gdb.execute(
            "SELECT commit_id, author_email, landed_at, change_number, is_bot, reviewed_by, "
            "is_revert OR reverts_sha IS NOT NULL, files, is_lsc FROM commits "
            "WHERE commit_id > 0 AND landed_at >= ? AND landed_at < ?", (start, end)):
        human = not bot and not is_bot_email(email)
        landed.append((cid, at, human) if with_cid else (at, human))
        if not human or revert or lsc or not rb or files >= MECH_FILES \
                or (files >= MECH_REP_FILES and (rep.get(cid) or 0) >= MECH_REP):
            continue
        author = ids.find(email)
        who = sorted({ids.find(x) for x in json.loads(rb) if not is_bot_email(x)} - {author})
        if who:
            reviewed[cid] = dict(at=at, n=n, reviewers=who, author=author)
    return landed, reviewed


def commit_dir_lines(gdb, ids, detail=(), track_ids=(), current=None, unshipped=None):
    """({commit_id: {3-level directory: lines}}, the same for production files
    only, {commit_id: {(directory then, directory today, is_non_prod): lines}} for
    `detail`, and the subset of `track_ids | ids` whose changed files are all
    non-production files), in today's directories, a renamed file counted by
    the lines changed."""
    own_current = current is None
    current = C.current_paths(gdb) if own_current else current
    moved = C.moved_lines(gdb)
    dirs, full, test_pids, same = {}, {}, set(), {}     # `same`: one copy of each directory and tuple
    for pid, p in gdb.execute("SELECT path_id, path FROM paths"):
        now = current.get(p, p)
        is_t = is_non_prod_path(p, unshipped) or (now != p and is_non_prod_path(now, unshipped))
        if is_t:
            test_pids.add(pid)
        d3 = C.dir_of(now, 3)
        dirs[pid] = same.setdefault(d3, d3)
        triple = (os.path.dirname(p), os.path.dirname(now), is_t)
        full[pid] = same.setdefault(triple, triple)
    if own_current:
        del current
    del same
    watch = set(ids) | set(track_ids)
    has_prod, has_test = set(), set()
    out, out_prod = defaultdict(lambda: defaultdict(int)), defaultdict(lambda: defaultdict(int))
    files = defaultdict(lambda: defaultdict(int))
    for cid, pid, ins, dels in gdb.execute("SELECT commit_id, path_id, ins, dels FROM commit_files WHERE commit_id > 0"):
        if cid in watch:
            is_t = pid in test_pids
            (has_test if is_t else has_prod).add(cid)
            if cid in ids:
                ins, dels = moved.get((cid, pid), (ins, dels))
                ln = max(ins, 0) + max(dels, 0)
                d3 = dirs[pid]
                out[cid][d3] += ln
                if not is_t:
                    out_prod[cid][d3] += ln
                if cid in detail:
                    files[cid][full[pid]] += ln
    return out, out_prod, files, has_test - has_prod


def dir3(d):
    """The 3-level directory of a file's directory `d` ("" for the root)."""
    return C.dir_of(d + "/x" if d else "x", 3)


def split_lines(reviewers, files, owns, approved, commented):
    """Who read which files of a commit with two or more reviewers, since
    nothing records it (docs/review-load.md, "Who read what"). A file is
    read by the first of its owners among the reviewers to approve
    (`owns(person, directory)`, `approved`: {person: time of their first
    approval}), by every reviewer who owns none of the commit's files, and
    by anyone who commented in its directory (`commented`: {person:
    directories}); a file none of them owns, by everyone. `files`:
    {(directory as the commit named it, key): lines}. Returns {reviewer:
    {key: lines}}."""
    owned = {d: [p for p in reviewers if owns(p, d)] for d, _ in files}
    owners_any = {p for ps in owned.values() for p in ps}
    plain = {p for p in reviewers if p not in owners_any}
    order = {p: (approved.get(p, float("inf")), i) for i, p in enumerate(reviewers)}
    out = {p: defaultdict(int) for p in reviewers}
    for (d, k), n in files.items():
        ps = owned[d]
        rs = ({min(ps, key=order.get)} | plain) if ps else set(reviewers)
        rs |= {p for p in reviewers if d in commented.get(p, ())}
        for p in rs:
            out[p][k] += n
    return out


def first_approvals(tdb, emails, ids, numbers):
    """{change number: {person: time of their first Code-Review approval}} of the CLs in `numbers`."""
    out = defaultdict(dict)
    for table in ("votes", "listing_votes"):
        for n, acct, at in tdb.execute(f"SELECT change_number, voter, at FROM {table} WHERE value > 0"):
            if n in numbers and emails.get(acct):
                p, x = ids.find(emails[acct]), out[n]
                x[p] = min(at, x.get(p, at))
    return out


def comment_dirs(ddb, emails, ids, numbers):
    """{change number: {person: directories of the files they commented on before it closed}}."""
    out = defaultdict(lambda: defaultdict(set))
    for n, acct, path in ddb.execute("SELECT change_number, account_id, path FROM comments "
                                     "WHERE after_close = 0 AND path NOT LIKE '/%'"):
        if n in numbers and emails.get(acct):
            out[n][ids.find(emails[acct])].add(os.path.dirname(path))
    return out


def quarter_comments(ddb, emails, ids, qi, current, levels_of, unshipped=None):
    """Streams reviewer comments one CL at a time (primary-key order):
    ([quarter_idx -> {dir_level_or_empty: {person: comments}}] for all code,
    and the same for production files only). Inline comments sit on their own
    file (mapped to today's path via `current`); patchset-level and
    commit-message comments go to the reviewer's own inline anchor on that CL,
    so bare LGTM stamps without inline comments don't count (cosh/paths.py)."""
    out = [defaultdict(lambda: defaultdict(int)) for _ in range(len(qi))]
    out_prod = [defaultdict(lambda: defaultdict(int)) for _ in range(len(qi))]
    cols = {r[1] for r in ddb.execute("PRAGMA table_info(comments)")}
    if not {"host", "written_at"} <= cols:
        return out, out_prod
    acct_cols = {r[1] for r in ddb.execute("PRAGMA table_info(accounts)")}
    bots = {a for (a,) in ddb.execute("SELECT account_id FROM accounts WHERE is_bot != 0")} \
        if "is_bot" in acct_cols else set()
    who_cache = {}

    def person_of(acct):
        if acct not in who_cache:
            e = None if acct in bots else emails.get(acct)
            who_cache[acct] = ids.find(e) if e and not is_bot_email(e) else None
        return who_cache[acct]

    cur_key = None
    per_p, inline = defaultdict(list), defaultdict(lambda: defaultdict(int))

    def flush():
        for p, items in per_p.items():
            anc = paths.anchor(inline.get(p, {}))
            for w, path in items:
                placed = paths.place(path, anc)
                if placed is None or not w or len(w) < 7:
                    continue
                m = w[5:7]
                if not m.isdigit():
                    continue
                i = qi.get(f"{w[:4]}Q{(int(m) - 1) // 3 + 1}")
                if i is None:
                    continue
                now = current.get(placed, placed)
                is_t = is_non_prod_path(placed, unshipped) or (now != placed and is_non_prod_path(now, unshipped))
                d3 = C.dir_of(now, 3)
                lvs = levels_of(d3)
                qmap = out[i]
                qmap[""][p] += 1
                for lv in lvs:
                    qmap[lv][p] += 1
                if not is_t:
                    pmap = out_prod[i]
                    pmap[""][p] += 1
                    for lv in lvs:
                        pmap[lv][p] += 1
        per_p.clear()
        inline.clear()

    sql = ("SELECT c.host, c.change_number, c.owner_account, x.account_id, x.written_at, x.path "
           "FROM changes c CROSS JOIN comments x ON x.host = c.host AND x.change_number = c.change_number "
           "WHERE c.project = 'chromium/src' AND c.branch = 'main' AND c.is_bot_owned = 0 "
           "ORDER BY c.host, c.change_number")
    owner_p = None
    for host, cl, owner_acct, acct, w, path in ddb.execute(sql):
        key = (host, cl)
        if key != cur_key:
            if cur_key is not None:
                flush()
            cur_key = key
            owner_e = emails.get(owner_acct)
            owner_p = ids.find(owner_e) if owner_e else None
        if acct == owner_acct:
            continue
        p = person_of(acct)
        if p is None or p == owner_p:
            continue
        per_p[p].append((w, path))
        if paths.is_file(path):
            inline[p][path] += 1
    if cur_key is not None:
        flush()
    return out, out_prod


def _load_addressed_labels(ddb, labels_path):
    """Fill temp.lab on `ddb` from `labels_path` (addressed.sqlite) for active classifiers."""
    ddb.execute("CREATE TEMP TABLE IF NOT EXISTS lab (change_number INTEGER, root_uuid TEXT, input_hash INTEGER, "
                "addressed INTEGER, PRIMARY KEY (change_number, root_uuid, input_hash)) WITHOUT ROWID")
    ddb.execute("DELETE FROM temp.lab")
    if not labels_path or not os.path.exists(labels_path):
        return False
    ldb = sqlite3.connect(f"file:{labels_path}?mode=ro", uri=True)
    try:
        if not store.has_table(ldb, "classifiers"):
            return False
        active = classify.active_classifiers(ldb)
        if not active:
            return False
        cids = [c[0] for c in active]
        ddb.executemany("INSERT OR REPLACE INTO temp.lab VALUES (?,?,?,?)", ldb.execute(
            f"SELECT change_number, root_uuid, input_hash, addressed FROM labels "
            f"WHERE classifier_id IN ({','.join('?' * len(cids))}) ORDER BY classifier_id ASC",
            cids))
        return True
    finally:
        ldb.close()


def top_reviewer_comments(ddb, emails, ids, ws, targets, current, labels_path=None, unshipped=None):
    """Weekly comments added and addressed over `ws` for `targets` (set of exact identities),
    across all of chromium/src on main (excluding bot-owned CLs, bot commenters, and unanchored
    patchset-level/commit-message stamps), for all code and production code only.
    Returns (comm_all, addr_all, comm_prod, addr_prod, names)."""
    nw = len(ws)
    comm_all = {p: [0] * nw for p in targets}
    addr_all = {p: [0] * nw for p in targets}
    comm_prod = {p: [0] * nw for p in targets}
    addr_prod = {p: [0] * nw for p in targets}
    names = {}
    if not ws or not targets:
        return comm_all, addr_all, comm_prod, addr_prod, names

    cols = {r[1] for r in ddb.execute("PRAGMA table_info(comments)")}
    if not {"host", "iso_week", "path"} <= cols:
        return comm_all, addr_all, comm_prod, addr_prod, names
    acct_cols = {r[1] for r in ddb.execute("PRAGMA table_info(accounts)")}
    bots = {a for (a,) in ddb.execute("SELECT account_id FROM accounts WHERE is_bot != 0")} \
        if "is_bot" in acct_cols else set()
    if "name" in acct_cols:
        by_email = {}
        order = "ORDER BY is_bot, account_id DESC" if "is_bot" in acct_cols else "ORDER BY account_id DESC"
        where = "WHERE is_bot = 0" if "is_bot" in acct_cols else ""
        for email, name in ddb.execute(f"SELECT email, name FROM accounts {where} {order}"):
            if email and name:
                by_email.setdefault(email.strip().lower(), name.strip())
        groups = ids.groups()
        for p in targets:
            if p in by_email:
                names[p] = by_email[p]
            else:
                for alias in sorted(groups.get(p, ())):
                    if alias in by_email:
                        names[p] = by_email[alias]
                        break

    has_threads = store.has_table(ddb, "threads") and {"root_uuid", "written_at"} <= cols
    if has_threads:
        _load_addressed_labels(ddb, labels_path)
        ra_bot = "WHEN ra.is_bot = 1 THEN 0" if "is_bot" in acct_cols else ""
        point_sql = f"""CASE WHEN x.root_uuid IS NULL THEN NULL
                             WHEN t.root_uuid IS NULL THEN 0
                             WHEN t.last_owner_reply_at IS NULL OR x.written_at > t.last_owner_reply_at THEN 0
                             WHEN t.regex_addressed = 1 THEN 1
                             {ra_bot}
                             ELSE l.addressed END"""
        point_joins = summarize.POINT_JOINS
    else:
        point_sql = "0"
        point_joins = ""

    wi_of = {w: i for i, w in enumerate(ws)}
    who_cache = {}

    def person_of(acct):
        if acct not in who_cache:
            e = None if acct in bots else emails.get(acct)
            who_cache[acct] = ids.find(e) if e and not is_bot_email(e) else None
        return who_cache[acct]

    cur_key = None
    per_p, inline = defaultdict(list), defaultdict(lambda: defaultdict(int))

    def flush():
        for p, items in per_p.items():
            anc = paths.anchor(inline.get(p, {}))
            ca, aa = comm_all[p], addr_all[p]
            cp, ap = comm_prod[p], addr_prod[p]
            for wi, path, pt in items:
                placed = paths.place(path, anc)
                if placed is None:
                    continue
                ca[wi] += 1
                if pt == 1:
                    aa[wi] += 1
                now = current.get(placed, placed)
                if not (is_non_prod_path(placed, unshipped) or (now != placed and is_non_prod_path(now, unshipped))):
                    cp[wi] += 1
                    if pt == 1:
                        ap[wi] += 1
        per_p.clear()
        inline.clear()

    sql = (f"SELECT c.host, c.change_number, c.owner_account, x.account_id, x.iso_week, x.path, {point_sql} "
           f"FROM comments x CROSS JOIN changes c ON c.host = x.host AND c.change_number = x.change_number "
           f"{point_joins} "
           "WHERE c.project = 'chromium/src' AND c.branch = 'main' AND c.is_bot_owned = 0 "
           "AND x.iso_week >= ? AND x.iso_week <= ? "
           "ORDER BY c.host, c.change_number")
    owner_p, skip_cl = None, False
    for host, cl, owner_acct, acct, w, path, pt in ddb.execute(sql, (ws[0], ws[-1])):
        key = (host, cl)
        if key != cur_key:
            if cur_key is not None:
                flush()
            cur_key = key
            owner_e = emails.get(owner_acct)
            skip_cl = bool(owner_e and is_bot_email(owner_e))
            owner_p = None if skip_cl else (ids.find(owner_e) if owner_e else None)
        if skip_cl or acct == owner_acct:
            continue
        p = person_of(acct)
        if p is None or p == owner_p or p not in targets:
            continue
        wi = wi_of.get(w)
        if wi is None:
            continue
        per_p[p].append((wi, path, pt))
        if paths.is_file(path):
            inline[p][path] += 1
    if cur_key is not None:
        flush()
    return comm_all, addr_all, comm_prod, addr_prod, names


def committer_since(tdb, emails, ids, reviewed):
    """{person: when they could first be seen to approve changes}: their
    first Code-Review vote, or their first commit that landed with a single
    reviewer (a non-committer's needs two). Before that, and for people with
    neither, they count as not yet a committer."""
    since = {}
    for table in ("votes", "listing_votes"):
        for acct, t in tdb.execute(f"SELECT voter, min(at) FROM {table} WHERE value != 0 GROUP BY voter"):
            if emails.get(acct):
                p = ids.find(emails[acct])
                since[p] = min(t, since.get(p, t))
    for c in reviewed.values():
        if len(c["reviewers"]) == 1:
            since[c["author"]] = min(c["at"], since.get(c["author"], c["at"]))
    return since


def half_by(lines):
    """How many of the biggest values make up half the total."""
    need, n = sum(lines) / 2, 0
    for v in sorted(lines, reverse=True):
        if need <= 0:
            break
        need -= v
        n += 1
    return n


def owner_figures(commits, files, reads, own, ids, since, prod=False, unshipped=None):
    """Who reviewed `commits` (the table's four quarters), against the OWNERS
    files `own`: per directory level and "" for everything,
    [reviewers, how many of them did half the review, people listed in an
    OWNERS file there or below, how many of those reviewed there, lines
    reviewed by an owner of the file, lines of changes by people not yet
    committers (two approvals needed), those lines that two owners approved].
    `files`: {commit: {(directory then, directory today): lines}}; `reads`:
    {commit: {reviewer: {directory today: lines they read}}} (split_lines).
    With `prod`, OWNERS files inside non-production directories are left out of `listed`."""
    people = {}

    def owns(p, d):
        if d not in people:
            addresses, anyone = own.of(d)
            people[d] = ({ids.find(e) for e in addresses}, anyone)
        return people[d][1] or p in people[d][0]
    by = defaultdict(lambda: defaultdict(int))        # 3-level directory -> reviewer -> lines
    sums = defaultdict(lambda: [0, 0, 0])             # 3-level directory -> [by an owner, non-committers', two owners]
    for cid, c in commits.items():
        two = len(c["reviewers"]) >= 2 and since.get(c["author"], float("inf")) > c["at"]
        for p, ds in reads[cid].items():
            for d, n in ds.items():
                if n:
                    by[dir3(d)][p] += n
                    sums[dir3(d)][0] += n * owns(p, d)
        if two:
            today = defaultdict(int)
            for (_, d), n in files.get(cid, {}).items():
                today[d] += n
            for d, n in today.items():
                s = sums[dir3(d)]
                s[1] += n
                s[2] += n * (sum(owns(p, d) for p in c["reviewers"]) >= 2)
    listed = defaultdict(set)
    for d, (addresses, _, _) in own.direct.items():
        if prod and d and is_non_prod_path(f"{d}/OWNERS", unshipped):
            continue
        who = {ids.find(e) for e in addresses}
        listed[""] |= who
        if d:
            for level in dir_levels(C.dir_of(d + "/x", 3)):
                listed[level] |= who
    tree_by, tree = defaultdict(lambda: defaultdict(int)), defaultdict(lambda: [0, 0, 0])
    for d3, ps in by.items():
        for level in [""] + dir_levels(d3):
            for p, n in ps.items():
                tree_by[level][p] += n
            for k in range(3):
                tree[level][k] += sums[d3][k]
    out = {level: [len(ps), half_by(ps.values()), len(listed[level]), len(listed[level] & ps.keys()), *tree[level]]
           for level, ps in tree_by.items()}
    out.setdefault("", [0, 0, len(listed[""]), 0, 0, 0, 0])
    return out


class _ViewAcc:
    """Accumulates one code scope ('all' or 'prod') across the single pass in `compute`."""

    def __init__(self, qs, qi, q_end, ws, ws_ts, w_start, w_end, att_start, table_qs, ti, levels_of=None):
        self.qs, self.qi, self.q_end = qs, qi, q_end
        self.ws, self.ws_ts, self.w_start, self.w_end = ws, ws_ts, w_start, w_end
        self.att_start, self.table_qs, self.ti = att_start, table_qs, ti
        self.levels_of = levels_of
        nq, nw = len(qs), len(ws)
        self.q_cls = [defaultdict(lambda: defaultdict(int)) for _ in qs] if levels_of is not None else None
        self.n_commits, self.n_human = [0] * nq, [0] * nq
        self.wn_commits, self.wn_human = [0] * nw, [0] * nw
        self.rev_lines, self.rev_commits = [0] * nq, [0] * nq
        self.commit_lines, self.reviews, self.multi, self.every = [0] * nq, [0] * nq, [0] * nq, [0] * nq
        self.w_rev_lines, self.w_rev_commits = [0] * nw, [0] * nw
        self.w_commit_lines, self.w_reviews, self.w_multi, self.w_every = [0] * nw, [0] * nw, [0] * nw, [0] * nw
        self.w_people = [defaultdict(int) for _ in ws]
        self.w_cls = [defaultdict(int) for _ in ws]
        self.top_off = max(0, nw - TOP_WEEKS)
        self.top_dirs = defaultdict(lambda: defaultdict(int))
        self.per = defaultdict(lambda: defaultdict(lambda: [0, 0, 0.0, 0, 0.0, 0]))
        self.people_q = [set() for _ in qs]
        self.dirs = defaultdict(lambda: [0] * len(table_qs))
        self.pdirs = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
        self.by_cl = {}
        self.reply_h, self.w_reply_h = [[] for _ in qs], [[] for _ in ws]
        self.turn_h, self.w_turn_h = [[] for _ in qs], [[] for _ in ws]
        self.pturns = defaultdict(lambda: defaultdict(list))
        self.ntq = len(table_qs) - 1
        self.row_t = defaultdict(lambda: [[] for _ in range(self.ntq)])
        self.prow_t = defaultdict(lambda: defaultdict(list))
        self.tree = defaultdict(lambda: [0] * len(table_qs))
        self.listed, self.parents, self.rows_of = set(), set(), None

    def add_landed(self, at, human):
        if at < self.q_end:
            i = self.qi[quarter(at)]
            self.n_commits[i] += 1
            self.n_human[i] += human
        if self.w_start <= at < self.w_end:
            wi = (at - self.w_start) // WEEK
            self.wn_commits[wi] += 1
            self.wn_human[wi] += human

    def add_reviewed(self, n_cl, q, i, wi, dl, reviewers, got):
        lines = sum(dl.values())
        if n_cl is not None:
            self.by_cl[n_cl] = dict(q=q, wi=wi, lines=lines, dirs=dl)
        nr = len(reviewers)
        if i is not None:
            self.rev_commits[i] += 1
            self.commit_lines[i] += lines
            self.reviews[i] += nr
            self.multi[i] += nr > 1
            self.every[i] += lines * nr
        if wi is not None:
            self.w_rev_commits[wi] += 1
            self.w_commit_lines[wi] += lines
            self.w_reviews[wi] += nr
            self.w_multi[wi] += nr > 1
            self.w_every[wi] += lines * nr
        for p in reviewers:
            mine = got.get(p, {})
            mlines = sum(mine.values())
            if i is not None:
                self.rev_lines[i] += mlines
                self.people_q[i].add(p)
                x = self.per[p][q]
                x[0] += 1
                x[1] += mlines
                if self.q_cls is not None:
                    qc = self.q_cls[i]
                    qc[""][p] += 1
                    for lv in {lv for d3, ln in mine.items() if ln for lv in self.levels_of(d3)}:
                        qc[lv][p] += 1
                if q in self.ti:
                    for d, n in mine.items():
                        if n:
                            self.dirs[d][self.ti[q]] += n
                            if q != self.table_qs[0]:
                                self.pdirs[q][p][d] += n
            if wi is not None:
                self.w_rev_lines[wi] += mlines
                self.w_people[wi][p] += mlines
                self.w_cls[wi][p] += 1
                if wi >= self.top_off:
                    td = self.top_dirs[p]
                    for d, n in mine.items():
                        if n:
                            td[d] += n

    def build_tree(self):
        for d, v in self.dirs.items():
            for level in dir_levels(d):
                for j in range(len(self.table_qs)):
                    self.tree[level][j] += v[j]
        self.listed = {d for d, v in self.tree.items() if sum(v[1:]) >= MIN_DIR_LINES}
        self.parents = {dir_levels(d)[-2] for d in self.listed if len(dir_levels(d)) > 1} & self.listed
        self.rows_of = functools.lru_cache(maxsize=None)(lambda d: table_rows(d, self.listed, self.parents))

    def add_reply(self, n_cl, p, asked, wd, h):
        c = self.by_cl.get(n_cl)
        if c is None:
            return
        q, wi = c["q"], c["wi"]
        if q in self.qi:
            x = self.per[p][q]
            if asked is not None and q >= ATTENTION_FROM:
                x[2] += wd
                x[3] += 1
                if h is not None:
                    self.reply_h[self.qi[q]].append(h)
                    x[4] += h
                    x[5] += 1
        if wi is not None and self.ws_ts[wi] >= self.att_start and h is not None:
            self.w_reply_h[wi].append(h)

    def add_turn(self, n_cl, p, h):
        c = self.by_cl.get(n_cl)
        if c is None or c["q"] < ATTENTION_FROM:
            return
        q, wi = c["q"], c["wi"]
        if q in self.qi:
            self.turn_h[self.qi[q]].append(h)
            self.pturns[p][q].append(h)
            if q in self.ti and q != self.table_qs[0] and c["lines"]:
                ws_row = defaultdict(float)
                for d, ln in c["dirs"].items():
                    for k in self.rows_of(d) if ln else ():
                        ws_row[k] += ln / c["lines"]
                for k, w in ws_row.items():
                    if k != "o:":
                        self.row_t[k][self.ti[q] - 1].append((h, w))
                    self.prow_t[p][k].append((h, w))
        if wi is not None and self.ws_ts[wi] >= self.att_start:
            self.w_turn_h[wi].append(h)

    def finish(self, own, own_at, include_weeks=True, roster=None):
        def row(k):
            t = self.row_t.get(k, [[] for _ in range(self.ntq)])
            return [weighted_pcts(x) for x in t], [round(sum(w for _, w in x), 2) for x in t], weighted_pcts(sum(t, []))
        w_att = [t >= self.att_start for t in self.ws_ts]
        w_lines = [list(d.values()) for d in self.w_people]
        w_rev_spread = spread(w_lines)
        w_yoy = yoy_quantiles(w_lines, 52)
        if w_yoy is not None:
            w_rev_spread["yoy"] = w_yoy
        weekly = dict(
            **({"weeks": self.ws} if include_weeks else {}),
            commits=self.wn_commits, human=self.wn_human,
            reviewed=self.w_rev_commits, reviewed_lines=self.w_rev_lines,
            reviewers=[len(d) for d in self.w_people],
            reviewers_per_commit=dict(lines=self.w_commit_lines, reviews=self.w_reviews,
                                      multi=self.w_multi, every=self.w_every),
            reviewer_lines=w_rev_spread,
            reply=spread(self.w_reply_h, w_att),
            turns=spread(self.w_turn_h, w_att),
        )
        q_lines = [[byq[q][1] for byq in self.per.values() if q in byq and byq[q][0]] for q in self.qs]
        q_rev_spread = spread(q_lines)
        q_yoy = yoy_quantiles(q_lines, 4)
        if q_yoy is not None:
            q_rev_spread["yoy"] = q_yoy
        view = dict(
            commits=self.n_commits, human=self.n_human,
            reviewed=self.rev_commits, reviewed_lines=self.rev_lines,
            reviewers=[len(s) for s in self.people_q],
            reviewers_per_commit=dict(lines=self.commit_lines, reviews=self.reviews,
                                      multi=self.multi, every=self.every),
            reviewer_lines=q_rev_spread,
            reply=spread(self.reply_h, [q >= ATTENTION_FROM for q in self.qs]),
            turns=spread(self.turn_h, [q >= ATTENTION_FROM for q in self.qs]),
            weekly=weekly,
            dirs=[[d, self.tree[d], *row(f"d:{d}"), *([own[d]] if d in own else [])] for d in sorted(self.listed)],
            others=[[d, *row(f"o:{d}")] for d in sorted(self.parents)],
            owners=(dict(at=datetime.fromtimestamp(own_at, timezone.utc).strftime("%Y-%m-%d"), all=own[""],
                         **(roster or {}))
                    if own else None),
        )
        people = {}
        for p, byq in self.per.items():
            years = defaultdict(dict)
            for q, x in byq.items():
                if x[0] or x[3]:
                    years[q[:4]][q[5]] = [x[0], x[1], r1(x[2]), x[3], r1(x[4]), x[5]]
            if years:
                people[p] = dict(years)
        person_dirs = {q: {p: sorted([d, v] for d, v in ds.items() if v) for p, ds in byp.items()}
                       for q, byp in self.pdirs.items()}
        person_more = defaultdict(dict)
        for p, byq in self.pturns.items():
            person_more[p]["turns"] = {q: [r1(statistics.median(t)), len(t)] for q, t in sorted(byq.items())}
        for p, rs in self.prow_t.items():
            person_more[p]["rows"] = {k: [*weighted_pcts(x), round(sum(w for _, w in x), 2)]
                                      for k, x in sorted(rs.items())}
        return view, people, person_dirs, person_more


def owner_roster(own, ids, listed_dirs, prod=False, unshipped=None):
    """Who is listed in OWNERS (sorted exact identities), which 3-level
    directories' OWNERS files list them (`dirs`: {dir: [person_idx]}), and for
    any `listed_dirs` directory with none in it or below, the owners it
    inherits from above (`inherited`: {dir: [from_dir, [person_idx]]}, stopping
    before root OWNERS when a closer ancestor has owners). With `prod`, OWNERS
    files inside non-production directories are left out, matching
    `owner_figures`."""
    kept = {d: addrs for d, (addrs, _, _) in own.direct.items()
            if not (prod and d and is_non_prod_path(f"{d}/OWNERS", unshipped))}
    people = sorted({ids.find(e) for addrs in kept.values() for e in addrs})
    idx = {p: i for i, p in enumerate(people)}
    by_d3 = defaultdict(set)
    for d, addrs in kept.items():
        if d and addrs:
            by_d3[C.dir_of(d + "/x", 3)] |= {idx[ids.find(e)] for e in addrs}
    dirs = {d3: sorted(ixs) for d3, ixs in sorted(by_d3.items()) if ixs}
    inherited = {}
    for ld in sorted(listed_dirs):
        if any(d3.startswith(ld) for d3 in dirs):
            continue
        if ld == "(root)/":
            ixs = sorted({idx[ids.find(e)] for e in kept.get("", ())})
            if ixs:
                inherited[ld] = ["(root)/", ixs]
            continue
        found, from_dir, cur_d = set(), None, ld.rstrip("/")
        while True:
            _, noparent, _ = own.direct.get(cur_d, (frozenset(), False, False))
            addrs = kept.get(cur_d, frozenset())
            if not cur_d and found:
                break
            if addrs:
                found |= {idx[ids.find(e)] for e in addrs}
                if from_dir is None:
                    from_dir = f"{cur_d}/" if cur_d else "(root)/"
            if not cur_d or noparent:
                break
            cur_d = os.path.dirname(cur_d)
        if found and from_dir:
            inherited[ld] = [from_dir, sorted(found)]
    return dict(people=people, dirs=dirs, inherited=inherited)


def _top_reviewers_select(acc, top_n=TOP_REVIEWERS, top_weeks=TOP_WEEKS, top_dirs=TOP_REVIEWER_DIRS):
    """Top `top_n` reviewers over the newest `top_weeks` whole weeks in `acc`,
    ranked by reviewed CLs (ties by reviewed lines, then address).
    Returns (weeks, [(person, total_cls, weekly_lines, top_active_dirs)])."""
    if not acc.ws:
        return [], []
    n_w = min(top_weeks, len(acc.ws))
    off = len(acc.ws) - n_w
    cls_tot, line_tot = defaultdict(int), defaultdict(int)
    for j in range(n_w):
        for p, k in acc.w_cls[off + j].items():
            cls_tot[p] += k
        for p, ln in acc.w_people[off + j].items():
            line_tot[p] += ln
    ranked = sorted(cls_tot, key=lambda p: (-cls_tot[p], -line_tot[p], p))[:top_n]
    rows = []
    for p in ranked:
        dirs = [d for d, _ in sorted(acc.top_dirs.get(p, {}).items(), key=lambda kv: (-kv[1], kv[0]))[:top_dirs]]
        rows.append((p, cls_tot[p], [acc.w_people[off + j].get(p, 0) for j in range(n_w)], dirs))
    return acc.ws[off:], rows


def _readme_revs(gdb, qs, table_qs):
    """Commits to sample README.chromium from, newest first: tip of commits,
    end of each table quarter, and end of each year in `qs` (so third_party
    directories deleted before tip still get their last known Shipped: status)."""
    revs = []
    tip = gdb.execute("SELECT sha FROM commits WHERE commit_id > 0 ORDER BY landed_at DESC, commit_id DESC LIMIT 1").fetchone()
    if tip:
        revs.append(tip[0])
    sample_qs = list(reversed(table_qs[1:])) + [q for q in reversed(qs) if q.endswith("Q4")]
    for q in sample_qs:
        row = gdb.execute("SELECT sha FROM commits WHERE landed_at < ? ORDER BY landed_at DESC, commit_id DESC LIMIT 1",
                          (quarter_start(next_quarter(q)),)).fetchone()
        if row and row[0] not in revs:
            revs.append(row[0])
    return revs


def compute(gdb, ddb, tdb, owners_at=None, quarter_loads=None, labels_path=None, unshipped=None):
    """`owners_at(sha)` gives the cosh.owners.Owners of that commit's tree;
    without it the OWNERS figures are left out, and every reviewer of a
    commit is taken to have read all of it. When `quarter_loads` (a dict) is
    passed, fills {quarter: QuarterLoadFile} for each whole quarter.
    `labels_path`, when given, points to addressed.sqlite for the past-year
    top reviewers' addressed comment counts. `unshipped` is an
    UnshippedThirdParty or a callable `revs -> UnshippedThirdParty`."""
    end = data_end(ddb, gdb)
    last = last_whole_quarter(end)
    qs = quarters(FIRST_QUARTER, last)
    if not qs:
        raise SystemExit(f"no whole quarter from {FIRST_QUARTER} in the data (it ends {quarter(end)})")
    qi = {q: i for i, q in enumerate(qs)}
    q_start, q_end = quarter_start(qs[0]), quarter_start(next_quarter(last))
    w_end = week_floor(end)
    w_start = max(w_end - WEEKS * WEEK, week_ceil(q_start))
    ws_ts = list(range(w_start, w_end, WEEK)) if w_start < w_end else []
    ws = [iso_week(t) for t in ws_ts]
    att_start = quarter_start(ATTENTION_FROM)
    table_qs = qs[-(TABLE_QUARTERS + 1):]
    ti = {q: i for i, q in enumerate(table_qs)}
    if callable(unshipped):
        unshipped = unshipped(_readme_revs(gdb, qs, table_qs))
    ids = exact_identities(ddb, gdb, tdb)
    hi = max(q_end, w_end)
    landed, reviewed = load_commits(gdb, q_start, hi, ids, with_cid=True)
    print(f"review-load: {qs[0]}..{last}" + (f" ({ws[0]}..{ws[-1]})" if ws else "") +
          f", {len(landed):,} commits, {len(reviewed):,} reviewed", flush=True)
    table_commits = {cid: c for cid, c in reviewed.items() if quarter(c["at"]) in table_qs[1:]} if owners_at else {}
    split = {cid for cid, c in reviewed.items() if len(c["reviewers"]) > 1}
    current = C.current_paths(gdb)
    dir_lines, dir_lines_prod, file_lines, pure_test = commit_dir_lines(
        gdb, reviewed.keys(), split | table_commits.keys(),
        {cid for cid, _, _ in landed}, current=current, unshipped=unshipped)
    emails = ids.accounts          # with the addresses found for accounts Gerrit shows without one
    levels_of = functools.lru_cache(maxsize=None)(lambda d: tuple(dir_levels(d)))
    q_comm_all, q_comm_prod = (quarter_comments(ddb, emails, ids, qi, current, levels_of, unshipped=unshipped)
                               if quarter_loads is not None else (None, None))
    # Who read which files of a commit with two or more reviewers: OWNERS as they stood at the end of
    # its quarter, the reviewers' approvals and the directories they commented on.
    numbers = {reviewed[cid]["n"] for cid in split} - {None}
    approved, commented = first_approvals(tdb, emails, ids, numbers), comment_dirs(ddb, emails, ids, numbers)
    # One quarter's OWNERS at a time (commits are walked in date order): 37 quarters' at once took 1 GB.
    cur, saved_last = dict(q=None, own=None, at=None, memo={}), {}

    def quarter_owners(q):
        if q == last and saved_last:
            return saved_last
        if cur["q"] != q:
            row = gdb.execute("SELECT sha, landed_at FROM commits WHERE landed_at < ? ORDER BY landed_at DESC, "
                              "commit_id DESC LIMIT 1", (quarter_start(next_quarter(q)),)).fetchone()
            cur.update(q=q, own=owners_at(row[0]) if owners_at and row else None, at=row and row[1], memo={})
            if q == last:
                saved_last.update(cur)
        return cur

    def owner_set(q, d):
        o = quarter_owners(q)
        if d not in o["memo"]:
            addresses, anyone = o["own"].of(d) if o["own"] else ((), False)
            o["memo"][d] = (frozenset(ids.find(e) for e in addresses), anyone)
        return o["memo"][d]

    def reads(c, fl):
        """{reviewer: {(directory then, directory today, is_test): lines they read}}."""
        if len(c["reviewers"]) == 1:
            return {c["reviewers"][0]: fl}

        def owns(p, d):
            o, anyone = owner_set(c["q"], d)
            return anyone or p in o
        return split_lines(c["reviewers"], {(k[0], k): v for k, v in fl.items()}, owns,
                           approved.get(c["n"], {}), commented.get(c["n"], {}))

    q_levels = levels_of if quarter_loads is not None else None
    acc_all = _ViewAcc(qs, qi, q_end, ws, ws_ts, w_start, w_end, att_start, table_qs, ti, levels_of=q_levels)
    acc_prod = _ViewAcc(qs, qi, q_end, ws, ws_ts, w_start, w_end, att_start, table_qs, ti, levels_of=q_levels)
    for cid, at, human in landed:
        acc_all.add_landed(at, human)
        if cid not in pure_test:
            acc_prod.add_landed(at, human)

    table_files_all, table_files_prod = {}, {}
    table_reads_all, table_reads_prod = {}, {}
    table_commits_prod = {}
    for cid, c in sorted(reviewed.items(), key=lambda x: (x[1]["at"], x[0])):
        q = quarter(c["at"])
        c["q"] = q
        i = qi.get(q)
        wi = (c["at"] - w_start) // WEEK if w_start <= c["at"] < w_end else None
        dl_all = dir_lines.pop(cid, {})
        dl_prod = dir_lines_prod.pop(cid, {})
        is_prod_commit = cid not in pure_test
        fl = file_lines.pop(cid, {}) if cid in split or cid in table_commits else None
        r = reads(c, fl) if fl is not None else None
        if cid in split:
            has_files = bool(fl)
            got_all, got_prod, prod_rs = {}, {}, []
            for p in c["reviewers"]:
                pfl = r.get(p, {})
                ga = got_all[p] = defaultdict(int)
                gp = defaultdict(int)
                read_prod = not has_files
                for (_, d_now, is_t), v in pfl.items():
                    d3 = dir3(d_now)
                    ga[d3] += v
                    if not is_t:
                        gp[d3] += v
                        read_prod = True
                if read_prod:
                    prod_rs.append(p)
                    got_prod[p] = gp
        else:
            got_all = {c["reviewers"][0]: dl_all}
            got_prod = {c["reviewers"][0]: dl_prod}
            prod_rs = c["reviewers"]
        if cid in table_commits:
            tfa = table_files_all[cid] = defaultdict(int)
            for (d_then, d_now, _), v in fl.items():
                tfa[(d_then, d_now)] += v
            tra = table_reads_all[cid] = {}
            for p, pfl in r.items():
                pa = tra[p] = defaultdict(int)
                for (_, d_now, _), v in pfl.items():
                    pa[d_now] += v
            if is_prod_commit:
                table_commits_prod[cid] = c
                tfp = table_files_prod[cid] = defaultdict(int)
                for (d_then, d_now, is_t), v in fl.items():
                    if not is_t:
                        tfp[(d_then, d_now)] += v
                trp = table_reads_prod[cid] = {}
                for p in prod_rs:
                    pp = trp[p] = defaultdict(int)
                    for (_, d_now, is_t), v in r.get(p, {}).items():
                        if not is_t:
                            pp[d_now] += v
        acc_all.add_reviewed(c["n"], q, i, wi, dl_all, c["reviewers"], got_all)
        if is_prod_commit:
            acc_prod.add_reviewed(c["n"], q, i, wi, dl_prod, prod_rs, got_prod)

    acc_all.build_tree()
    acc_prod.build_tree()
    # Gerrit: the same commits' CLs (by_cl of acc_prod is a subset of acc_all's).
    merged = {n for (n,) in ddb.execute(
        "SELECT change_number FROM changes WHERE is_bot_owned = 0 AND status = 'MERGED'") if n in acc_all.by_cl}
    window_at = reviewer_windows(tdb)
    for n, acct, asked, responded, wd in tdb.execute(
            "SELECT change_number, account_id, asked_at, responded_at, attention_weekday_h FROM cl_reviewers"):
        c = acc_all.by_cl.get(n)
        if c is None or n not in merged or not emails.get(acct):
            continue
        p = ids.find(emails[acct])
        w = window_at(acct, asked) if asked is not None and c["q"] >= ATTENTION_FROM else None
        h = (work_hours.work_seconds(asked, responded, w) / 3600
             if w is not None and responded is not None and responded >= asked else None)
        acc_all.add_reply(n, p, asked, wd, h)
        acc_prod.add_reply(n, p, asked, wd, h)
    for n, acct, h in tdb.execute("SELECT change_number, account_id, work_h FROM cl_turns WHERE work_h IS NOT NULL"):
        if n not in merged or n not in acc_all.by_cl or not emails.get(acct):
            continue
        p = ids.find(emails[acct])
        acc_all.add_turn(n, p, h)
        acc_prod.add_turn(n, p, h)

    # OWNERS as they stood at the last quarter's last commit, so the figures move only with a new quarter.
    own_all, own_prod, own_at, roster_all, roster_prod = {}, {}, None, None, None
    if owners_at:
        o = quarter_owners(last)
        latest, own_at = o["own"], o["at"]
        since = committer_since(tdb, emails, ids, reviewed)
        own_all = owner_figures(table_commits, table_files_all, table_reads_all, latest, ids, since)
        own_prod = owner_figures(table_commits_prod, table_files_prod, table_reads_prod, latest, ids, since,
                                 prod=True, unshipped=unshipped)
        roster_all = owner_roster(latest, ids, acc_all.listed)
        roster_prod = owner_roster(latest, ids, acc_prod.listed, prod=True, unshipped=unshipped)
    view_all, people, person_dirs, person_more = acc_all.finish(own_all, own_at, include_weeks=True, roster=roster_all)
    view_prod, prod_people, prod_pdirs, prod_pmore = acc_prod.finish(own_prod, own_at, include_weeks=False, roster=roster_prod)
    view_prod["excluded"] = excluded_summary(unshipped)

    top_ws, top_all_rows = _top_reviewers_select(acc_all)
    _, top_prod_rows = _top_reviewers_select(acc_prod)
    targets = {p for p, _, _, _ in top_all_rows} | {p for p, _, _, _ in top_prod_rows}
    if top_ws and targets:
        comm_all, addr_all, comm_prod, addr_prod, top_names = top_reviewer_comments(
            ddb, emails, ids, top_ws, targets, current, labels_path=labels_path, unshipped=unshipped)
        def _pack_top(rows, comm_map, addr_map, with_weeks):
            items = []
            for p, cls_n, lines_w, dirs in rows:
                entry = dict(email=p, cls=cls_n, dirs=dirs, lines=lines_w, comments=comm_map[p], addressed=addr_map[p])
                if top_names.get(p):
                    entry["name"] = top_names[p]
                items.append(entry)
            return dict(weeks=top_ws, people=items) if with_weeks else dict(people=items)
        if top_all_rows:
            view_all["top_reviewers"] = _pack_top(top_all_rows, comm_all, addr_all, True)
        if top_prod_rows:
            view_prod["top_reviewers"] = _pack_top(top_prod_rows, comm_prod, addr_prod, False)
    del current

    data = dict(
        # cosh.data_span: Gerrit's first week to the end of the newest quarter or week published
        data_span=data_span.of_data(end=max(q_end, w_end), ddb=ddb, cdb=gdb),
        quarters=qs, attention_from=ATTENTION_FROM, min_dir_lines=MIN_DIR_LINES,
        table_quarters=table_qs,
        **view_all,
        prod=view_prod,
    )

    if quarter_loads is not None:
        def pack_slice(cd, md, p_idx):
            sdirs = sorted(set(cd) | set(md))
            srows = []
            for d in sdirs:
                dc, dm = cd.get(d, {}), md.get(d, {})
                flat = []
                for p in sorted(set(dc) | set(dm), key=p_idx.__getitem__):
                    flat.extend((p_idx[p], dc.get(p, 0), dm.get(p, 0)))
                srows.append(flat)
            return sdirs, srows

        for i, q in enumerate(qs):
            cd_a, md_a = acc_all.q_cls[i], q_comm_all[i]
            cd_p, md_p = acc_prod.q_cls[i], q_comm_prod[i]
            q_people = sorted({p for src in (cd_a, md_a, cd_p, md_p) for d in src for p in src[d]})
            p_idx = {p: k for k, p in enumerate(q_people)}
            all_dirs, rows = pack_slice(cd_a, md_a, p_idx)
            prod_dirs, prod_rows = pack_slice(cd_p, md_p, p_idx)
            extra = {"prod": dict(dirs=prod_dirs, rows=prod_rows)} if (prod_dirs, prod_rows) != (all_dirs, rows) else {}
            quarter_loads[q] = dict(v=1, quarter=q, people=q_people, dirs=all_dirs, rows=rows, **extra)
            acc_all.q_cls[i] = acc_prod.q_cls[i] = q_comm_all[i] = q_comm_prod[i] = None

    def payload(p, ppl, pds, pm):
        ds = {q: byp[p] for q, byp in sorted(pds.items()) if byp.get(p)}
        return dict(years={y: dict(q=q) for y, q in ppl.get(p, {}).items()}, dirs=ds, **pm.get(p, {}))

    all_p_set = set(people) | {p for byp in person_dirs.values() for p, rows in byp.items() if rows} | set(person_more)
    for p in all_p_set:
        pa = payload(p, people, person_dirs, person_more)
        pp = payload(p, prod_people, prod_pdirs, prod_pmore)
        if pp != pa:
            person_more[p]["prod"] = (pp if (pp["years"] or pp["dirs"] or "turns" in pp or "rows" in pp) else {})
    # Each reviewer's other addresses, for the page's lookup stubs (never in all.json).
    aliases = {e: p for p, es in ids.groups().items() if p in people for e in es if e != p}
    return data, people, person_dirs, aliases, dict(person_more)


def dumps(x):
    return json.dumps(x, separators=(",", ":"), ensure_ascii=False, sort_keys=True)


def write(out, data, people, person_dirs, people_out=None, aliases=None, person_more=None,
          quarters_out=None, quarter_loads=None, write_people=True, data_dir=None):
    """Writes all.json to out and (when `write_people`) the per-reviewer files
    (gzipped) to people_out with a {"see": name} stub per alias, and (when
    `quarter_loads` is given) the per-quarter reviewer load files (gzipped) to
    quarters_out, removing files no longer written. Unchanged files keep their
    bytes, so the R2 sync uploads only what changed."""
    os.makedirs(out, exist_ok=True)
    for name in os.listdir(out):       # per-reviewer folders from before they moved to R2
        if re.fullmatch(r"\d{4}|dirs", name):
            shutil.rmtree(os.path.join(out, name))
    with open(os.path.join(out, "all.json"), "w") as f:
        f.write(dumps(data))
    if not write_people:
        return 0
    if people_out is None or (quarter_loads is not None and quarters_out is None):
        r2.hold(data_dir)
    pout = people_out or r2.local_dir("review-load-people", data_dir)
    keep = set()
    person_more = person_more or {}
    for p in sorted(set(people) | {p for byp in person_dirs.values() for p, rows in byp.items() if rows} | set(person_more)):
        dirs = {q: byp[p] for q, byp in sorted(person_dirs.items()) if byp.get(p)}
        path = os.path.join(pout, f"{file_name(p)}.json.gz")
        r2.write_gz(path, dumps(dict(v=2, years={y: dict(q=q) for y, q in people.get(p, {}).items()}, dirs=dirs,
                                     **person_more.get(p, {}))))
        keep.add(path)
    for e, p in sorted((aliases or {}).items()):
        path = os.path.join(pout, f"{file_name(e)}.json.gz")
        if path not in keep:
            r2.write_gz(path, dumps(dict(see=file_name(p))))
            keep.add(path)
    os.makedirs(pout, exist_ok=True)
    r2.prune(pout, keep)
    if quarter_loads is not None:
        qout = quarters_out or r2.local_dir("review-load-quarters", data_dir)
        qkeep = set()
        for q, payload in sorted(quarter_loads.items()):
            path = os.path.join(qout, f"{q}.json.gz")
            r2.write_gz(path, dumps(payload))
            qkeep.add(path)
        os.makedirs(qout, exist_ok=True)
        r2.prune(qout, qkeep)
    return len(keep)


def main(argv=None):
    t0 = time.monotonic()
    ap = argparse.ArgumentParser(prog="cosh.review_load")
    ap.add_argument("--data-dir", default=store.DATA_DIR, help="stores directory (default: $COSH_DATA_DIR or data/private)")
    ap.add_argument("--out", default=OUT, help="all.json (committed)")
    ap.add_argument("--people-out", help="the per-reviewer files, published to R2 (default <data>/review-load-people)")
    ap.add_argument("--quarters-out",
                    help="the per-quarter load files, published to R2 (default <data>/review-load-quarters)")
    ap.add_argument("--no-people", action="store_true", help="write all.json only")
    args = ap.parse_args(argv)
    ro = lambda p: sqlite3.connect(f"file:{p}?mode=ro", uri=True)   # noqa: E731
    tpath = os.environ.get("COSH_REVIEW_TIMELINE") or os.path.join(args.data_dir, review_timeline.FILE)
    quarter_loads = None if args.no_people else {}
    data, people, person_dirs, aliases, person_more = compute(
        ro(C.db_path(args.data_dir)), ro(os.path.join(args.data_dir, store.DERIVED_FILE)), review_timeline.open_ro(tpath),
        lambda sha: owners.Owners(owners.read(C.repo_path(), sha)), quarter_loads=quarter_loads,
        labels_path=classify.labels_path(args.data_dir),
        unshipped=lambda revs: read_unshipped_third_party(C.repo_path(), revs))
    files = write(args.out, data, people, person_dirs, args.people_out, aliases, person_more,
                  args.quarters_out, quarter_loads, write_people=not args.no_people, data_dir=args.data_dir)
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024)
    if args.no_people:
        print(f"review-load: wrote all.json ({len(data['dirs']):,} directories) to {args.out} "
              f"({time.monotonic() - t0:.1f} s, {rss:.2f} GB)", flush=True)
    else:
        print(f"review-load: wrote all.json ({len(data['dirs']):,} directories) to {args.out}, {files:,} files of "
              f"{len(people):,} reviewers to {args.people_out or r2.local_dir('review-load-people', args.data_dir)}, "
              f"and {len(quarter_loads):,} quarter files to "
              f"{args.quarters_out or r2.local_dir('review-load-quarters', args.data_dir)} "
              f"({time.monotonic() - t0:.1f} s, {rss:.2f} GB)", flush=True)


if __name__ == "__main__":
    from cosh import memcap
    memcap.join()   # about 1.9 GB: take turns in the shared cap (AGENTS.md)
    main()
