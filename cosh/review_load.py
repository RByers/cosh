"""The Review Load page's data (web/review-load.html, docs/review-load.md):
how much review work lands on Chromium's reviewers, how long changes wait
for them, and where.

Offline: reads commits.sqlite, reviews.sqlite and review-timeline.sqlite,
read-only, and fetches nothing. No comment text is read.

  nice -n 5 python3 -m cosh.review_load [--out DIR] [--people-out DIR] [--no-people]

Writes web/public/review-load/all.json (committed): every quarter's figures
and the directory table. Under data/private/review-load-people/, gzipped,
which `python3 -m cosh.r2 publish` uploads to the R2 bucket (docs/r2.md),
one file per reviewer, <name>.json.gz:
  {"v": 2, "years": {year: {"q": {quarter of the year: figures}}},
   "dirs": {quarter: their directories, for the table's four quarters}}
and {"see": <name>} for each other address of a reviewer, so typing any of
them finds them. <name> is the Feedback Index's (cosh.review_feedback.file_name:
the address as typed, lower case). The bucket can't be listed, so the page
finds a person only when their address is typed.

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
import math
import os
import re
import resource
import shutil
import sqlite3
import statistics
import time
from collections import defaultdict
from datetime import date, datetime, timezone

from . import commits as C
from . import data_span, owners, r2, review_timeline, store
from .people import exact_identities, is_bot_email
from .review_feedback import file_name
from . import work_hours

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "web", "public", "review-load")
FIRST_QUARTER = "2017Q3"       # Gerrit and Reviewed-by footers start mid-2017
ATTENTION_FROM = "2021Q1"      # Chromium's Gerrit got the attention set in late 2020
TABLE_QUARTERS = 4             # the directory table's quarters (plus one before, for the first change)
WEEKS = 104                    # two years of whole weeks, for the weekly charts
MIN_DIR_LINES = 5_000          # a directory is listed with this many reviewed lines in the table's quarters
MECH_FILES, MECH_REP_FILES, MECH_REP = 100, 10, 0.8      # as commits.mechanical
WEEK = 7 * 86400
OUTLOOK_FROM = "2023Q1"        # four years of history for the drivers and one-year outlook
OUTLOOK_TENURE_YRS = 2         # recent contributors: within two years of their first commit on main
OUTLOOK_PARTIAL_DAYS = 28      # include the in-progress quarter once it covers at least four weeks
OUTLOOK_PROJ_QUARTERS = 4      # project four quarters (one year) ahead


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


def spread(lists, shown=None):
    """Percentiles (10th, 25th, 50th, 75th, 90th), mean and count of each quarter's values (all
    None where `shown` is false)."""
    shown = shown or [True] * len(lists)
    out = {k: [] for k in ("p10", "p25", "p50", "p75", "p90", "mean", "n")}
    for xs, ok in zip(lists, shown):
        qs = (statistics.quantiles(xs, n=20, method="inclusive") if len(xs) > 1 else xs * 19) if ok and xs else None
        for k, i in (("p10", 1), ("p25", 4), ("p50", 9), ("p75", 14), ("p90", 17)):
            out[k].append(round(qs[i], 2) if qs else None)
        out["mean"].append(round(statistics.fmean(xs), 2) if ok and xs else None)
        out["n"].append(len(xs) if ok else 0)
    return out


def dir_levels(d):
    """A 3-level directory and its parents: 'a/b/c/' -> ['a/', 'a/b/', 'a/b/c/']."""
    parts = d.rstrip("/").split("/")
    return ["/".join(parts[:i]) + "/" for i in range(1, len(parts) + 1)]


def load_commits(gdb, start, end, ids):
    """(every commit's (landed_at, by a person), the reviewed commits
    {commit_id: dict(at, n, reviewers)}) of [start, end)."""
    rep = dict(gdb.execute("SELECT commit_id, ratio FROM repetition"))
    landed, reviewed = [], {}
    for cid, email, at, n, bot, rb, revert, files, lsc in gdb.execute(
            "SELECT commit_id, author_email, landed_at, change_number, is_bot, reviewed_by, "
            "is_revert OR reverts_sha IS NOT NULL, files, is_lsc FROM commits "
            "WHERE commit_id > 0 AND landed_at >= ? AND landed_at < ?", (start, end)):
        human = not bot and not is_bot_email(email)
        landed.append((at, human))
        if not human or revert or lsc or not rb or files >= MECH_FILES \
                or (files >= MECH_REP_FILES and (rep.get(cid) or 0) >= MECH_REP):
            continue
        author = ids.find(email)
        who = sorted({ids.find(x) for x in json.loads(rb) if not is_bot_email(x)} - {author})
        if who:
            reviewed[cid] = dict(at=at, n=n, reviewers=who, author=author)
    return landed, reviewed


def commit_dir_lines(gdb, ids, detail=()):
    """{commit_id: {3-level directory: lines}} of the commits in `ids`, in
    today's directories, a renamed file counted by the lines changed; and,
    for the commits in `detail`, {commit_id: {(file's directory as the
    commit named it, its directory today): lines}}."""
    current, moved = C.current_paths(gdb), C.moved_lines(gdb)
    dirs, full, same = {}, {}, {}     # `same`: one copy of each directory and pair (1.6M paths, far fewer directories)
    for pid, p in gdb.execute("SELECT path_id, path FROM paths"):
        now = current.get(p, p)
        d3 = C.dir_of(now, 3)
        dirs[pid] = same.setdefault(d3, d3)
        pair = (os.path.dirname(p), os.path.dirname(now))
        full[pid] = same.setdefault(pair, pair)
    del current, same
    out, files = defaultdict(lambda: defaultdict(int)), defaultdict(lambda: defaultdict(int))
    for cid, pid, ins, dels in gdb.execute("SELECT commit_id, path_id, ins, dels FROM commit_files WHERE commit_id > 0"):
        if cid in ids:
            ins, dels = moved.get((cid, pid), (ins, dels))
            out[cid][dirs[pid]] += max(ins, 0) + max(dels, 0)
            if cid in detail:
                files[cid][full[pid]] += max(ins, 0) + max(dels, 0)
    return out, files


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


def compute_outlook(gdb, end, last, ids, reviewed):
    """Reviewed commits per day since OUTLOOK_FROM, split into veterans (2+ years since first commit
    on main) at their pre-2025 per-author pace, veterans' excess velocity above that pace, and recent
    contributors (<2 years); plus a four-quarter projection unthrottled vs throttled at today's rate.
    Includes the in-progress quarter at its daily rate once it has OUTLOOK_PARTIAL_DAYS of data.
    Returns None when fewer than four quarters exist."""
    after_last = quarter_start(next_quarter(last))
    has_partial = (end - after_last) >= OUTLOOK_PARTIAL_DAYS * 86400
    obs_end = end if has_partial else after_last
    obs_last = quarter(obs_end - 1)
    start_q = max(FIRST_QUARTER, OUTLOOK_FROM) if FIRST_QUARTER <= obs_last else FIRST_QUARTER
    obs_qs = quarters(start_q, obs_last)
    if len(obs_qs) < 4:
        return None
    merged_rev = {cid: c for cid, c in reviewed.items() if (quarter_start(obs_qs[0]) - 92 * 86400) <= c["at"] < obs_end}
    if has_partial:
        for cid, c in load_commits(gdb, after_last, obs_end, ids)[1].items():
            merged_rev.setdefault(cid, c)
    all_rev = list(merged_rev.values())
    first_c = {}
    for em, mn in gdb.execute("SELECT author_email, min(landed_at) FROM commits WHERE is_bot = 0 GROUP BY author_email"):
        if not is_bot_email(em):
            p = ids.find(em)
            if p not in first_c or mn < first_c[p]:
                first_c[p] = mn
    tenure_cut = OUTLOOK_TENURE_YRS * 365.25 * 86400
    raw = []
    for q in obs_qs:
        qs_t = quarter_start(q)
        qe_t = min(quarter_start(next_quarter(q)), obs_end)
        days = (qe_t - qs_t) / 86400.0
        q_cs = [c for c in all_rev if qs_t <= c["at"] < qe_t]
        new_c = sum(1 for c in q_cs if c["at"] - first_c.get(c["author"], c["at"]) < tenure_cut)
        vet_c = len(q_cs) - new_c
        win_s = qe_t - 91.25 * 86400 if days < 85 else qs_t
        vet_au = {c["author"] for c in all_rev
                  if win_s <= c["at"] < qe_t and c["at"] - first_c.get(c["author"], c["at"]) >= tenure_cut}
        raw.append((q, qs_t, qe_t, days, len(q_cs), vet_c, new_c, len(vet_au)))
    pre_idx = [i for i, r in enumerate(raw) if r[0] < "2025Q1"] or list(range(len(raw) // 2))
    vet_per_au = [(raw[i][5] / raw[i][3]) / max(1, raw[i][7]) for i in pre_idx if raw[i][7] > 0]
    r0 = statistics.fmean(vet_per_au) if vet_per_au else 0.0
    base_rate = statistics.fmean(raw[i][4] / raw[i][3] for i in pre_idx)
    est_base, est_faster, new_rates, totals = [], [], [], []
    for _, _, _, days, tot_c, _, new_c, n_vet in raw:
        tot_r = r1(tot_c / days)
        new_r = r1(new_c / days)
        vet_r = round(max(0.0, tot_r - new_r), 1)
        eb = r1(min(vet_r, n_vet * r0))
        ef = r1(max(0.0, vet_r - eb))
        est_base.append(eb)
        est_faster.append(ef)
        new_rates.append(new_r)
        totals.append(tot_r)
    # Within-author velocity multiplier (75th percentile of pre-rise authors active in the latest quarter)
    # sets the diffusion ceiling, clamped to [2.2, 4.0] so sparse data cannot blow up.
    ref_s, ref_e = raw[pre_idx[0]][1], raw[pre_idx[-1]][2]
    last_s, last_e, last_d = raw[-1][1], raw[-1][2], raw[-1][3]
    ref_d = max(1.0, (ref_e - ref_s) / 86400.0)
    c_ref, c_now = defaultdict(int), defaultdict(int)
    for c in all_rev:
        if ref_s <= c["at"] < ref_e:
            c_ref[c["author"]] += 1
        if last_s <= c["at"] < last_e:
            c_now[c["author"]] += 1
    ratios = [((c_now[a] / last_d) / (cb / ref_d)) for a, cb in c_ref.items() if cb >= 8 and c_now.get(a)]
    if len(ratios) < 4:
        ratios = [((c_now[a] / last_d) / (cb / ref_d)) for a, cb in c_ref.items() if cb >= 2 and c_now.get(a)]
    p75_mult = statistics.quantiles(ratios, n=4, method="inclusive")[2] if len(ratios) >= 4 else 3.0
    ceil_mult = max(2.2, min(4.0, p75_mult))
    curr_u = max(0.5, totals[-1] - base_rate)
    u_max = max(base_rate * (ceil_mult - 1.0), curr_u * 1.65, 1.0)
    post_start = pre_idx[-1] + 1 if pre_idx[-1] + 1 < len(raw) else len(raw) // 2
    pts = [(i, math.log(u / (u_max - u)))
           for i in range(post_start, len(totals))
           if 0.02 * u_max < (u := totals[i] - base_rate) < 0.95 * u_max]
    if len(pts) >= 2:
        mt = statistics.fmean(t for t, _ in pts)
        ml = statistics.fmean(lv for _, lv in pts)
        den = sum((t - mt) ** 2 for t, _ in pts)
        k = sum((t - mt) * (lv - ml) for t, lv in pts) / den if den > 0 else 0.55
    else:
        k = 0.55
    k = max(0.25, min(0.85, k))
    t_last = len(totals) - 1
    u_anchor = min(0.95 * u_max, max(0.01 * u_max, totals[-1] - base_rate))
    t0 = t_last - math.log(u_anchor / (u_max - u_anchor)) / k
    r28 = sum(1 for c in all_rev if obs_end - 28 * 86400 <= c["at"] < obs_end) / 28.0
    throttle_rate = r1(max(totals[-1], r28))
    proj_qs = []
    q_cur = obs_last
    for _ in range(OUTLOOK_PROJ_QUARTERS):
        q_cur = next_quarter(q_cur)
        proj_qs.append(q_cur)
    unthrottled = [r1(base_rate + u_max / (1.0 + math.exp(-k * (t_last + j - t0))))
                   for j in range(1, OUTLOOK_PROJ_QUARTERS + 1)]
    throttled = [r1(min(u, throttle_rate)) for u in unthrottled]
    return dict(
        quarters=obs_qs,
        partial_through=datetime.fromtimestamp(obs_end - 1, timezone.utc).strftime("%Y-%m-%d") if has_partial else None,
        est_base=est_base,
        est_faster=est_faster,
        new_authors=new_rates,
        total=totals,
        proj_quarters=proj_qs,
        unthrottled=unthrottled,
        throttled=throttled,
        throttle_rate=throttle_rate,
        base_rate=r1(base_rate),
        ceiling_mult=round(ceil_mult, 2),
    )


def owner_figures(commits, files, reads, own, ids, since):
    """Who reviewed `commits` (the table's four quarters), against the OWNERS
    files `own`: per directory level and "" for everything,
    [reviewers, how many of them did half the review, people listed in an
    OWNERS file there or below, how many of those reviewed there, lines
    reviewed by an owner of the file, lines of changes by people not yet
    committers (two approvals needed), those lines that two owners approved].
    `files`: {commit: {(directory then, directory today): lines}}; `reads`:
    {commit: {reviewer: {directory today: lines they read}}} (split_lines)."""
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
    return {level: [len(ps), half_by(ps.values()), len(listed[level]), len(listed[level] & ps.keys()), *tree[level]]
            for level, ps in tree_by.items()}


def compute(gdb, ddb, tdb, owners_at=None):
    """`owners_at(sha)` gives the cosh.owners.Owners of that commit's tree;
    without it the OWNERS figures are left out, and every reviewer of a
    commit is taken to have read all of it."""
    end = data_end(ddb, gdb)
    last = last_whole_quarter(end)
    qs = quarters(FIRST_QUARTER, last)
    if not qs:
        raise SystemExit(f"no whole quarter from {FIRST_QUARTER} in the data (it ends {quarter(end)})")
    qi = {q: i for i, q in enumerate(qs)}
    nq = len(qs)
    q_start, q_end = quarter_start(qs[0]), quarter_start(next_quarter(last))
    w_end = week_floor(end)
    w_start = max(w_end - WEEKS * WEEK, week_ceil(q_start))
    ws_ts = list(range(w_start, w_end, WEEK)) if w_start < w_end else []
    ws = [iso_week(t) for t in ws_ts]
    nw = len(ws)
    att_start = quarter_start(ATTENTION_FROM)
    table_qs = qs[-(TABLE_QUARTERS + 1):]
    ti = {q: i for i, q in enumerate(table_qs)}
    ids = exact_identities(ddb, gdb, tdb)
    landed, reviewed = load_commits(gdb, q_start, max(q_end, w_end), ids)
    print(f"review-load: {qs[0]}..{last}" + (f" ({ws[0]}..{ws[-1]})" if ws else "") +
          f", {len(landed):,} commits, {len(reviewed):,} reviewed", flush=True)
    table_commits = {cid: c for cid, c in reviewed.items() if quarter(c["at"]) in table_qs[1:]} if owners_at else {}
    split = {cid for cid, c in reviewed.items() if len(c["reviewers"]) > 1}
    dir_lines, file_lines = commit_dir_lines(gdb, reviewed.keys(), split | table_commits.keys())
    emails = ids.accounts          # with the addresses found for accounts Gerrit shows without one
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

    def reads(cid, c):
        """{reviewer: {(directory then, directory today): lines they read}}; each commit is read once, and
        its files are dropped after unless the OWNERS figures need them."""
        fl = file_lines.get(cid, {}) if cid in table_commits else file_lines.pop(cid, {})
        if len(c["reviewers"]) == 1:
            return {c["reviewers"][0]: fl}

        def owns(p, d):
            o, anyone = owner_set(c["q"], d)
            return anyone or p in o
        return split_lines(c["reviewers"], {(k[0], k): v for k, v in fl.items()}, owns,
                           approved.get(c["n"], {}), commented.get(c["n"], {}))

    n_commits, n_human = [0] * nq, [0] * nq
    wn_commits, wn_human = [0] * nw, [0] * nw
    for at, human in landed:
        if at < q_end:
            i = qi[quarter(at)]
            n_commits[i] += 1
            n_human[i] += human
        if w_start <= at < w_end:
            wi = (at - w_start) // WEEK
            wn_commits[wi] += 1
            wn_human[wi] += human
    # Git: lines reviewed, per quarter (and recent week), person and directory.
    rev_lines, rev_commits = [0] * nq, [0] * nq
    commit_lines, reviews, multi = [0] * nq, [0] * nq, [0] * nq   # reviewed commits' own lines, reviewers, 2+ reviewers
    every = [0] * nq                                              # lines if every reviewer had read every file
    w_rev_lines, w_rev_commits = [0] * nw, [0] * nw
    w_commit_lines, w_reviews, w_multi, w_every = [0] * nw, [0] * nw, [0] * nw, [0] * nw
    w_people = [defaultdict(int) for _ in ws]
    table_reads = {}                                              # table commit -> reviewer -> directory today -> lines
    per = defaultdict(lambda: defaultdict(lambda: [0, 0, 0.0, 0, 0.0, 0]))   # person -> quarter -> figures
    people_q = [set() for _ in qs]
    dirs = defaultdict(lambda: [0] * len(table_qs))           # 3-level directory -> lines per table quarter
    pdirs = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))  # quarter -> person -> directory -> lines
    by_cl = {}
    for cid, c in sorted(reviewed.items(), key=lambda x: (x[1]["at"], x[0])):
        q = quarter(c["at"])
        i = qi.get(q)
        wi = (c["at"] - w_start) // WEEK if w_start <= c["at"] < w_end else None
        dl = dir_lines.get(cid, {})
        lines = sum(dl.values())
        c["lines"], c["q"], c["wi"], c["dirs"] = lines, q, wi, dl
        if c["n"] is not None:
            by_cl[c["n"]] = c
        if i is not None:
            rev_commits[i] += 1
            commit_lines[i] += lines
            reviews[i] += len(c["reviewers"])
            multi[i] += len(c["reviewers"]) > 1
            every[i] += lines * len(c["reviewers"])
        if wi is not None:
            w_rev_commits[wi] += 1
            w_commit_lines[wi] += lines
            w_reviews[wi] += len(c["reviewers"])
            w_multi[wi] += len(c["reviewers"]) > 1
            w_every[wi] += lines * len(c["reviewers"])
        r = reads(cid, c) if cid in split or cid in table_commits else None
        if cid in split:
            got = {}
            for p, fl in r.items():
                g = got[p] = defaultdict(int)
                for (_, d), v in fl.items():
                    g[dir3(d)] += v
        else:
            got = {c["reviewers"][0]: dl}
        if cid in table_commits:
            table_reads[cid] = {p: {d: v for (_, d), v in fl.items()} for p, fl in r.items()}
        for p in c["reviewers"]:
            mine = got.get(p, {})
            mlines = sum(mine.values())
            if i is not None:
                rev_lines[i] += mlines
                people_q[i].add(p)
                x = per[p][q]
                x[0] += 1
                x[1] += mlines
                if q in ti:
                    for d, n in mine.items():
                        if n:
                            dirs[d][ti[q]] += n
                            if q != table_qs[0]:
                                pdirs[q][p][d] += n
            if wi is not None:
                w_rev_lines[wi] += mlines
                w_people[wi][p] += mlines
    # The directory tree: every level's lines; listed with MIN_DIR_LINES in the table's four quarters.
    tree = defaultdict(lambda: [0] * len(table_qs))
    for d, v in dirs.items():
        for level in dir_levels(d):
            for j in range(len(table_qs)):
                tree[level][j] += v[j]
    listed = {d for d, v in tree.items() if sum(v[1:]) >= MIN_DIR_LINES}
    parents = {dir_levels(d)[-2] for d in listed if len(dir_levels(d)) > 1} & listed
    rows_of = functools.lru_cache(maxsize=None)(lambda d: table_rows(d, listed, parents))
    # Gerrit: the same commits' CLs.
    merged = {n for (n,) in ddb.execute(
        "SELECT change_number FROM changes WHERE is_bot_owned = 0 AND status = 'MERGED'") if n in by_cl}
    reply_h, w_reply_h = [[] for _ in qs], [[] for _ in ws]
    window_at = reviewer_windows(tdb)
    for n, acct, asked, responded, wd in tdb.execute(
            "SELECT change_number, account_id, asked_at, responded_at, attention_weekday_h FROM cl_reviewers"):
        c = by_cl.get(n)
        if c is None or n not in merged or not emails.get(acct):
            continue
        q, wi, p = c["q"], c["wi"], ids.find(emails[acct])
        w = window_at(acct, asked) if asked is not None and q >= ATTENTION_FROM else None
        h = (work_hours.work_seconds(asked, responded, w) / 3600
             if w is not None and responded is not None and responded >= asked else None)
        if q in qi:
            x = per[p][q]
            if asked is not None and q >= ATTENTION_FROM:
                x[2] += wd
                x[3] += 1
                if h is not None:
                    reply_h[qi[q]].append(h)
                    x[4] += h
                    x[5] += 1
        if wi is not None and ws_ts[wi] >= att_start and h is not None:
            w_reply_h[wi].append(h)
    # Reviewers' turns: every one per quarter (and recent week); in the table, per row and quarter,
    # weighted by the CL's share of lines there.
    turn_h, w_turn_h = [[] for _ in qs], [[] for _ in ws]
    pturns = defaultdict(lambda: defaultdict(list))                       # person -> quarter -> hours
    ntq = len(table_qs) - 1
    row_t = defaultdict(lambda: [[] for _ in range(ntq)])                 # row -> table quarter -> [(hours, weight)]
    prow_t = defaultdict(lambda: defaultdict(list))                       # person -> row -> [(hours, weight)]
    for n, acct, h in tdb.execute("SELECT change_number, account_id, work_h FROM cl_turns WHERE work_h IS NOT NULL"):
        c = by_cl.get(n)
        if c is None or n not in merged or not emails.get(acct) or c["q"] < ATTENTION_FROM:
            continue
        q, wi, p = c["q"], c["wi"], ids.find(emails[acct])
        if q in qi:
            turn_h[qi[q]].append(h)
            pturns[p][q].append(h)
            if q in ti and q != table_qs[0] and c["lines"]:
                ws_row = defaultdict(float)
                for d, ln in c["dirs"].items():
                    for k in rows_of(d) if ln else ():
                        ws_row[k] += ln / c["lines"]
                for k, w in ws_row.items():
                    if k != "o:":
                        row_t[k][ti[q] - 1].append((h, w))
                    prow_t[p][k].append((h, w))
        if wi is not None and ws_ts[wi] >= att_start:
            w_turn_h[wi].append(h)

    def row(k):
        """A table row's percentiles per quarter, its turns per quarter, and its percentiles over the four."""
        t = row_t.get(k, [[] for _ in range(ntq)])
        return [weighted_pcts(x) for x in t], [round(sum(w for _, w in x), 2) for x in t], weighted_pcts(sum(t, []))
    # OWNERS as they stood at the last quarter's last commit, so the figures move only with a new quarter.
    own, own_at = {}, None
    if owners_at:
        o = quarter_owners(last)
        latest, own_at = o["own"], o["at"]
        own = owner_figures(table_commits, file_lines, table_reads, latest, ids,
                            committer_since(tdb, emails, ids, reviewed))
    w_att = [t >= att_start for t in ws_ts]
    weekly = dict(
        weeks=ws, commits=wn_commits, human=wn_human,
        reviewed=w_rev_commits, reviewed_lines=w_rev_lines, reviewers=[len(d) for d in w_people],
        reviewers_per_commit=dict(lines=w_commit_lines, reviews=w_reviews, multi=w_multi, every=w_every),
        reviewer_lines=spread([list(d.values()) for d in w_people]),
        reply=spread(w_reply_h, w_att),
        turns=spread(w_turn_h, w_att),
    )
    outlook = compute_outlook(gdb, end, last, ids, reviewed)
    span_end = (date.fromisoformat(outlook["partial_through"]) + data_span.DAY
                if (outlook and outlook["partial_through"]) else max(q_end, w_end))
    data = dict(
        # cosh.data_span: Gerrit's first week to the end of the newest quarter, week or outlook window published
        data_span=data_span.of_data(end=span_end, ddb=ddb, cdb=gdb),
        quarters=qs, attention_from=ATTENTION_FROM, min_dir_lines=MIN_DIR_LINES,
        commits=n_commits, human=n_human,
        reviewed=rev_commits, reviewed_lines=rev_lines, reviewers=[len(s) for s in people_q],
        # Reviewers per reviewed commit: its lines once, its reviewers, the commits with two or more, and
        # the lines reviewed had every reviewer read every file (reviewed_lines splits them: split_lines).
        reviewers_per_commit=dict(lines=commit_lines, reviews=reviews, multi=multi, every=every),
        # Lines reviewed per reviewer: the spread over the people who reviewed anything in the quarter.
        reviewer_lines=spread([[byq[q][1] for byq in per.values() if q in byq and byq[q][0]] for q in qs]),
        # A reviewer's turn to first answer and every turn's hours, in the reviewer's working hours
        # (work_windows): their spread per quarter.
        reply=spread(reply_h, [q >= ATTENTION_FROM for q in qs]),
        # Reviewers' turns: percentiles, mean and count per quarter.
        turns=spread(turn_h, [q >= ATTENTION_FROM for q in qs]),
        weekly=weekly,
        table_quarters=table_qs,
        # [directory, lines reviewed per table quarter (5), its turns' [50th, 75th, 90th percentile] hours per
        #  quarter (the last 4; null without turns), turns per quarter, the percentiles over the four quarters,
        #  with OWNERS: owner_figures' seven over the last 4]
        dirs=[[d, tree[d], *row(f"d:{d}"), *([own[d]] if d in own else [])] for d in sorted(listed)],
        # Each listed directory with listed children: its "Other" row's [directory, percentiles per quarter,
        # turns per quarter, percentiles over the four].
        others=[[d, *row(f"o:{d}")] for d in sorted(parents)],
        # The OWNERS figures of everything, and the day of the OWNERS files read.
        owners=dict(at=datetime.fromtimestamp(own_at, timezone.utc).strftime("%Y-%m-%d"), all=own[""]) if own else None,
        outlook=outlook,
    )
    people = {}
    for p, byq in per.items():
        years = defaultdict(dict)
        for q, x in byq.items():
            if x[0] or x[3]:
                # [commits reviewed, lines reviewed, attention weekday hours, CLs counted in them,
                #  asked-to-answer hours (the reviewer's working hours), answers]
                years[q[:4]][q[5]] = [x[0], x[1], r1(x[2]), x[3], r1(x[4]), x[5]]
        if years:
            people[p] = years
    person_dirs = {q: {p: sorted([d, v] for d, v in ds.items() if v) for p, ds in byp.items()}
                   for q, byp in pdirs.items()}
    # Each reviewer's turns: {quarter: [median hours, turns]}; and their table rows over the four
    # quarters: {row key: [50th, 75th, 90th percentile, turns]}.
    person_more = defaultdict(dict)
    for p, byq in pturns.items():
        person_more[p]["turns"] = {q: [r1(statistics.median(t)), len(t)] for q, t in sorted(byq.items())}
    for p, rs in prow_t.items():
        person_more[p]["rows"] = {k: [*weighted_pcts(x), round(sum(w for _, w in x), 2)] for k, x in sorted(rs.items())}
    # Each reviewer's other addresses, for the page's lookup stubs (never in all.json).
    aliases = {e: p for p, es in ids.groups().items() if p in people for e in es if e != p}
    return data, people, person_dirs, aliases, dict(person_more)


def dumps(x):
    return json.dumps(x, separators=(",", ":"), ensure_ascii=False, sort_keys=True)


def write(out, data, people, person_dirs, people_out=None, aliases=None, person_more=None, write_people=True):
    """Writes all.json to out and (when `write_people`) the per-reviewer files,
    gzipped, to people_out, with a {"see": name} file for each other address of a
    reviewer (`aliases`: address -> identity), removing the ones no longer
    written. Unchanged files keep their bytes, so the R2 sync uploads only what
    changed."""
    os.makedirs(out, exist_ok=True)
    for name in os.listdir(out):       # per-reviewer folders from before they moved to R2
        if re.fullmatch(r"\d{4}|dirs", name):
            shutil.rmtree(os.path.join(out, name))
    with open(os.path.join(out, "all.json"), "w") as f:
        f.write(dumps(data))
    if not write_people:
        return 0
    if people_out is None:
        r2.hold()
    pout = people_out or r2.local_dir("review-load-people")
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
    return len(keep)


def main(argv=None):
    t0 = time.monotonic()
    ap = argparse.ArgumentParser(prog="cosh.review_load")
    ap.add_argument("--data-dir", default=store.DATA_DIR, help="stores directory (default: $COSH_DATA_DIR or data/private)")
    ap.add_argument("--out", default=OUT, help="all.json (committed)")
    ap.add_argument("--people-out", help="the per-reviewer files, published to R2 (default <data>/review-load-people)")
    ap.add_argument("--no-people", action="store_true", help="write all.json only")
    args = ap.parse_args(argv)
    ro = lambda p: sqlite3.connect(f"file:{p}?mode=ro", uri=True)   # noqa: E731
    tpath = os.environ.get("COSH_REVIEW_TIMELINE") or os.path.join(args.data_dir, review_timeline.FILE)
    data, people, person_dirs, aliases, person_more = compute(
        ro(C.db_path(args.data_dir)), ro(os.path.join(args.data_dir, store.DERIVED_FILE)), review_timeline.open_ro(tpath),
        lambda sha: owners.Owners(owners.read(C.repo_path(), sha)))
    files = write(args.out, data, people, person_dirs, args.people_out, aliases, person_more,
                  write_people=not args.no_people)
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024)
    if args.no_people:
        print(f"review-load: wrote all.json ({len(data['dirs']):,} directories) to {args.out} "
              f"({time.monotonic() - t0:.1f} s, {rss:.2f} GB)", flush=True)
    else:
        print(f"review-load: wrote all.json ({len(data['dirs']):,} directories) to {args.out} and {files:,} files of "
              f"{len(people):,} reviewers to {args.people_out or r2.local_dir('review-load-people')} "
              f"({time.monotonic() - t0:.1f} s, {rss:.2f} GB)", flush=True)


if __name__ == "__main__":
    from cosh import memcap
    memcap.join()   # about 1.9 GB: take turns in the shared cap (AGENTS.md)
    main()
