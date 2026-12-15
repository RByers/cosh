import gzip
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone

from cosh import commits as C
from cosh import review_load as L
from cosh import review_timeline as rt
from cosh.review_feedback import file_name


def read(*path):
    with open(os.path.join(*path)) as f:
        return json.load(f)


def ts(s):
    return int(datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp())


class QuartersTest(unittest.TestCase):
    def test_quarters(self):
        self.assertEqual(L.quarter(ts("2026-09-30 23:59")), "2026Q3")
        self.assertEqual(L.quarter(ts("2026-10-01 00:00")), "2026Q4")
        self.assertEqual(L.quarters("2025Q3", "2026Q1"), ["2025Q3", "2025Q4", "2026Q1"])
        self.assertEqual(L.quarters("2026Q2", "2026Q1"), [])
        self.assertEqual(L.quarter_start("2026Q4"), ts("2026-10-01 00:00"))
        # Only whole quarters: data ending in November shows through Q3; ending on 1 January, through Q4.
        self.assertEqual(L.last_whole_quarter(ts("2026-11-02 00:00")), "2026Q3")
        self.assertEqual(L.last_whole_quarter(ts("2027-01-01 00:00")), "2026Q4")
        self.assertEqual(L.week_floor(ts("2026-10-07 15:30")), ts("2026-10-05 00:00"))
        self.assertEqual(L.week_floor(ts("2026-10-05 00:00")), ts("2026-10-05 00:00"))
        self.assertEqual(L.week_ceil(ts("2026-10-05 00:00")), ts("2026-10-05 00:00"))
        self.assertEqual(L.week_ceil(ts("2026-10-05 00:01")), ts("2026-10-12 00:00"))
        self.assertEqual(L.iso_week(ts("2026-10-05 00:00")), "2026-W41")
        self.assertEqual(L.dir_levels("a/b/c/"), ["a/", "a/b/", "a/b/c/"])
        self.assertEqual(L.dir_levels("(root)/"), ["(root)/"])


class ComputeTest(unittest.TestCase):
    """A made-up history: two reviewed commits and what never counts as review."""

    def setUp(self):
        self.old = L.FIRST_QUARTER, L.ATTENTION_FROM, L.MIN_DIR_LINES
        L.FIRST_QUARTER, L.ATTENTION_FROM, L.MIN_DIR_LINES = "2026Q2", "2026Q3", 10
        g = self.gdb = sqlite3.connect(":memory:")
        g.executescript(C.SCHEMA)
        rb = json.dumps(["rev@google.com", "author@chromium.org", "bot@skia-public.iam.gserviceaccount.com"])
        q2, q3 = ts("2026-05-04 12:00"), ts("2026-08-03 12:00")

        def commit(cid, email, at, n, reviewed=rb, bot=0, revert=0, files=1, lsc=0):
            g.execute("INSERT INTO commits VALUES (?,?,?,?,?,?,?,?,?,NULL,?,0,0,?,0,0,?)",
                      (cid, f"sha{cid}", email, "n", at, at, n, bot, reviewed, revert, files, lsc))
        commit(1, "author@chromium.org", q2, 101)                              # reviewed, Q2
        commit(2, "author@chromium.org", q3, 102, json.dumps(["rev@chromium.org", "two@x.org"]))   # reviewed, Q3
        commit(3, "author@chromium.org", q3, 103, None)                        # no reviewer
        commit(4, "author@chromium.org", q3, 104, revert=1)                    # a revert
        commit(5, "author@chromium.org", q3, 105, lsc=1)                       # large-scale change
        commit(6, "author@chromium.org", q3, 106, files=100)                   # mechanical
        commit(7, "chromium-autoroll@skia-public.iam.gserviceaccount.com", q3, 107, bot=1)
        commit(8, "author@chromium.org", ts("2026-10-05 12:00"), 108)          # after the last whole quarter
        # Before the first quarter: two more CLs approved as rev@google.com, which is no Gerrit
        # account's address; account 7 (rev@chromium.org) voted on them, so the two are one person.
        for cid, n in ((9, 109), (10, 110)):
            commit(cid, "author@chromium.org", ts("2025-01-06 12:00"), n, json.dumps(["rev@google.com"]))
        g.executescript("""
            INSERT INTO paths VALUES (1, 'a/b/c/x.cc'), (2, 'a/b/y.cc'), (3, 'z/big.cc');
            INSERT INTO tip_paths VALUES (1), (2), (3);
            INSERT INTO commit_files VALUES (1, 1, 30, 10), (2, 1, 60, 0), (2, 2, 15, 5), (2, 3, 0, -1), (6, 3, 500, 0);
        """)
        d = self.ddb = sqlite3.connect(":memory:")
        d.executescript("""
            CREATE TABLE meta (k TEXT, v TEXT);
            CREATE TABLE accounts (host TEXT DEFAULT 'chromium-review.googlesource.com', account_id INTEGER, email TEXT);
            CREATE TABLE changes (host TEXT DEFAULT 'chromium-review.googlesource.com', change_number INTEGER,
                                  created_at TEXT, updated_at TEXT, is_bot_owned INTEGER, status TEXT, owner_account INTEGER DEFAULT 6,
                                  project TEXT DEFAULT 'chromium/src', branch TEXT DEFAULT 'main');
            CREATE TABLE comments (change_number INTEGER, account_id INTEGER, path TEXT, after_close INTEGER);
            INSERT INTO meta VALUES ('fetched_weeks', '["2026-W18", "2026-W44"]');
            INSERT INTO accounts (account_id, email) VALUES (6, 'author@chromium.org'), (7, 'rev@chromium.org'),
                                                            (8, 'two@x.org'), (9, NULL);
            INSERT INTO changes (change_number, created_at, is_bot_owned, status) VALUES
                (101, '2026-05-04 08:00:00', 0, 'MERGED'), (102, '2026-07-31 12:00:00', 0, 'MERGED'),
                (106, '2026-08-03 08:00:00', 0, 'MERGED');
        """)
        t = self.tdb = rt.connect(":memory:")
        t.executescript(rt.SCHEMA + rt.REVIEWERS_SCHEMA)
        # Account 7 approved every CL whose Reviewed-by names rev@google.com.
        t.executemany("INSERT INTO votes VALUES (?,?,?,?,?)", [(n, 7, 1, 0, 1) for n in (101, 104, 105, 106, 108, 109, 110)])
        # Its newest vote, on a CL outside the data, is after rev@google.com's last footer: rev@chromium.org
        # is the address in use now, which names the identity.
        t.execute("INSERT INTO votes VALUES (111, 7, 1, ?, 1)", (ts("2026-10-06 12:00"),))
        fri = ts("2026-07-31 12:00")
        t.executemany("INSERT INTO cl_reviewers VALUES (?,?,?,?,?,?)", [
            (101, 7, None, ts("2026-05-04 10:00"), None, None),            # before the attention set: 2 h to first review
            (102, 7, fri + 3600, fri + 3 * 86400, 80.0, 30.0),             # asked Friday 13:00, answered Monday 12:00
            (102, 8, fri + 7200, None, 10.0, 10.0),                        # asked, never answered: open at the close
            (102, 9, fri, fri + 60, 1.0, 1.0),                             # no address: not counted
            (106, 7, fri, fri + 60, 5.0, 5.0),                             # a mechanical commit's CL: not counted
        ])
        # Turns' working hours (the reviewer's) count; their weekday hours (99) don't.
        t.executemany("INSERT INTO cl_turns VALUES (?,?,?,?,99.0,?,NULL)", [
            (102, 7, fri + 3600, fri + 86400, 20.0), (102, 7, fri + 2 * 86400, fri + 3 * 86400, 4.0),
            (102, 9, fri, fri + 60, 1.0), (106, 7, fri, fri + 60, 5.0)])
        # Reviewer 7 works 13:00 .. 21:00 UTC (09:00 at UTC-4), fitted in Q2 only: Q3 falls back to it.
        # two@x.org (8) has no window.
        t.execute("INSERT INTO work_windows VALUES (7, '2026Q2', 13, 'quarter', 50)")

    def tearDown(self):
        L.FIRST_QUARTER, L.ATTENTION_FROM, L.MIN_DIR_LINES = self.old

    def test_figures(self):
        data, people, pdirs, aliases, prows = L.compute(self.gdb, self.ddb, self.tdb)
        self.assertEqual(data["quarters"], ["2026Q2", "2026Q3"])
        self.assertEqual(data["commits"], [1, 6])
        self.assertEqual(data["human"], [1, 5])
        self.assertEqual(data["reviewed"], [1, 1])
        # The author's own footer and the bot's don't count; two reviewers count the lines twice.
        self.assertEqual(data["reviewed_lines"], [40, 160])
        self.assertEqual(data["reviewers"], [1, 2])
        # Q3's commit has two reviewers: its 80 lines count twice in reviewed_lines.
        # Without OWNERS, every reviewer is taken to have read every file.
        self.assertEqual(data["reviewers_per_commit"], dict(lines=[40, 80], reviews=[1, 2], multi=[0, 1], every=[40, 160]))
        self.assertNotIn("first", data)
        # Asked Friday 13:00, answered Monday 12:00: 23 weekday hours, but 8 of the reviewer's working
        # hours (all of Friday's, none of Monday's). Nothing before the attention set.
        self.assertEqual(data["reply"], dict(p10=[None, 8.0], p25=[None, 8.0], p50=[None, 8.0], p75=[None, 8.0],
                                             p90=[None, 8.0], p99=[None, 8.0], mean=[None, 8.0], n=[0, 1]))
        # Lines per reviewer: rev's 40 in Q2; rev's and two@x.org's 80 each in Q3.
        q = [40, 80]
        self.assertEqual(data["reviewer_lines"], dict(p10=q, p25=q, p50=q, p75=q, p90=q, p99=q, mean=q, n=[1, 2]))
        # Reviewer 7's turns of 20 and 4 hours.
        self.assertEqual(data["turns"], dict(p10=[None, 5.6], p25=[None, 8.0], p50=[None, 12.0], p75=[None, 16.0],
                                             p90=[None, 18.4], p99=[None, 19.84], mean=[None, 12.0], n=[0, 2]))
        # Spread's 99th percentile on 101 values 0..100 is exactly 99.
        self.assertEqual(L.spread([list(range(101))])["p99"], [99.0])
        # yoy_quantiles returns 99 percentiles for the latest period and `step` periods earlier.
        self.assertIsNone(L.yoy_quantiles([[10], [20]], 4))
        yq = L.yoy_quantiles([list(range(101)), [1], [1], [1], [x * 2 for x in range(101)]], 4)
        self.assertEqual((len(yq["prev"]), len(yq["cur"]), yq["prev"][49], yq["cur"][49], yq["prev"][98], yq["cur"][98]),
                         (99, 99, 50.0, 100.0, 99.0, 198.0))
        self.assertEqual(data["table_quarters"], ["2026Q2", "2026Q3"])
        self.assertIsNone(data["owners"])
        # Each row's weighted percentiles; the CL's turns weigh by its lines (60 of 80 in a/b/c/, 20 in a/b/).
        pc = [4.0, 20.0, 20.0]
        self.assertEqual(data["dirs"], [["a/", [40, 160], [pc], [2.0], pc], ["a/b/", [40, 160], [pc], [2.0], pc],
                                        ["a/b/c/", [40, 120], [pc], [1.5], pc]])
        # a/b/'s own files are its "Other"; a/ has nothing outside a/b/.
        self.assertEqual(data["others"], [["a/", [None], [0], None], ["a/b/", [pc], [0.5], pc]])
        # rev@google.com (the Q2 footer) and account 7 are one identity, by the votes; not by domain.
        rev = "rev@chromium.org"
        self.assertEqual(aliases, {"rev@google.com": rev})
        self.assertEqual(people[rev], {"2026": {"2": [1, 40, 0.0, 0, 0.0, 0], "3": [1, 80, 30.0, 1, 8.0, 1]}})
        self.assertEqual(people["two@x.org"], {"2026": {"3": [1, 80, 10.0, 1, 0.0, 0]}})
        # Directories only for the table's quarters after the first.
        self.assertEqual(pdirs, {"2026Q3": {rev: [["a/b/", 20], ["a/b/c/", 60]],
                                            "two@x.org": [["a/b/", 20], ["a/b/c/", 60]]}})
        self.assertEqual(prows, {rev: {"turns": {"2026Q3": [12.0, 2]},
                                       "rows": {"d:a/": [*pc, 2.0], "d:a/b/": [*pc, 2.0], "d:a/b/c/": [*pc, 1.5],
                                                "o:a/b/": [*pc, 0.5]}}})
        self.assertEqual(L.table_rows("q/r/s/", {"a/"}, set()), ("o:",))
        self.assertEqual(L.weighted_pcts([(1, 1), (2, 1), (3, 1), (9, 0)]), [2, 3, 3])
        # Weekly series: whole weeks inside the range (2026-W15 .. 2026-W40; commit 8 is in incomplete W41).
        w = data["weekly"]
        self.assertEqual((w["weeks"][0], w["weeks"][-1], len(w["weeks"])), ("2026-W15", "2026-W40", 26))
        i19, i32 = w["weeks"].index("2026-W19"), w["weeks"].index("2026-W32")
        self.assertEqual((w["commits"][i19], w["commits"][i32], sum(w["commits"])), (1, 6, 7))
        self.assertEqual((w["human"][i19], w["human"][i32], sum(w["human"])), (1, 5, 6))
        self.assertEqual((w["reviewed"][i19], w["reviewed"][i32]), (1, 1))
        self.assertEqual((w["reviewed_lines"][i19], w["reviewed_lines"][i32]), (40, 160))
        self.assertEqual((w["reviewer_lines"]["p50"][i19], w["reviewer_lines"]["p50"][i32]), (40, 80))
        # W19 is before ATTENTION_FROM (2026Q3); W32 has the reply (8 h) and turns (median 12 h).
        self.assertIsNone(w["reply"]["p50"][i19])
        self.assertEqual((w["reply"]["p50"][i32], w["turns"]["p50"][i32]), (8.0, 12.0))

    def test_weekly_includes_finished_weeks_after_last_quarter_without_touching_people(self):
        before, p0, d0, a0, r0 = L.compute(self.gdb, self.ddb, self.tdb)
        # Advance main into W42 so W41 (commit 8, 2026-10-05, in unfinished Q4) is a complete week,
        # and cap WEEKS to 4 so only the newest four whole weeks are kept.
        self.gdb.execute("INSERT INTO commit_files VALUES (8, 1, 25, 0)")
        self.gdb.execute("INSERT INTO commits VALUES (12,'sha12','author@chromium.org','n',?,?,112,0,NULL,NULL,0,0,0,1,0,0,0)",
                         (ts("2026-10-13 12:00"),) * 2)
        old_w = L.WEEKS
        L.WEEKS = 4
        try:
            after, p1, d1, a1, r1 = L.compute(self.gdb, self.ddb, self.tdb)
        finally:
            L.WEEKS = old_w
        self.assertEqual(after["quarters"], before["quarters"])
        self.assertEqual(after["commits"], before["commits"])
        self.assertEqual((p1, d1, a1, r1), (p0, d0, a0, r0))
        self.assertEqual(after["weekly"]["weeks"], ["2026-W38", "2026-W39", "2026-W40", "2026-W41"])
        self.assertEqual(after["weekly"]["commits"], [0, 0, 0, 1])
        self.assertEqual(after["weekly"]["reviewed_lines"], [0, 0, 0, 25])
        self.assertEqual(after["data_span"]["last"], "2026-10-11")

    def test_owners(self):
        from cosh.owners import Owners
        # A third commit: by new@x.org, who has never voted, approved by rev and two@x.org.
        self.gdb.execute("INSERT INTO commits VALUES (11,'sha11','new@x.org','n',?,?,111,0,?,NULL,0,0,0,1,0,0,0)",
                         (ts("2026-08-04 12:00"),) * 2 + (json.dumps(["rev@chromium.org", "two@x.org"]),))
        self.gdb.execute("INSERT INTO commit_files VALUES (11, 1, 10, 0), (11, 2, 10, 0)")
        seen = []
        own = Owners({"OWNERS": "root@x.org\n", "a/OWNERS": "rev@google.com  # an alias of rev\nidle@x.org\n",
                      "a/b/c/OWNERS": "set noparent\nfile://a/b/C_OWNERS\nper-file x.cc=nobody@x.org\n",
                      "a/b/C_OWNERS": "two@x.org\n", "a/b/c/d/e/OWNERS": "deep@x.org\n"})
        self.assertEqual(own.of("a/b"), ({"root@x.org", "rev@google.com", "idle@x.org"}, False))
        self.assertEqual(own.of("a/b/c"), ({"two@x.org"}, False))
        self.assertEqual(own.of("gone/dir"), ({"root@x.org"}, False))
        # rev commented on commit 2's a/b/c/x.cc; comments after the close or on the change as a whole don't
        # count as reading a file.
        self.ddb.executemany("INSERT INTO comments VALUES (?,?,?,?)", [
            (102, 7, "a/b/c/x.cc", 0), (111, 7, "a/b/c/x.cc", 1), (111, 7, "/PATCHSET_LEVEL", 0)])
        data, *_ = L.compute(self.gdb, self.ddb, self.tdb, lambda sha: seen.append(sha) or own)
        # Each quarter's last commit, for quarters with a commit to split: Q2's has one reviewer.
        self.assertEqual(seen, ["sha11"])
        self.assertEqual(data["owners"]["at"], "2026-08-04")
        # Q3: commit 2 (rev, two: 60 lines in a/b/c, 20 in a/b) and commit 11 (rev, two: 10 and 10).
        # a/b/c is two's alone, a/b is rev's: each reads their own, and rev a/b/c of commit 2 too, having
        # commented there. Every reviewer reading everything would give 160 + 40.
        self.assertEqual(data["reviewed_lines"], [40, 160])
        self.assertEqual(data["reviewers_per_commit"]["every"], [40, 200])
        # author@ has voted nowhere but landed commit 1 with one reviewer, so only new@x.org's commit
        # needed two approvals, and no file had two owners.
        figures = {d[0]: d[5] for d in data["dirs"]}
        self.assertEqual(figures["a/b/c/"], [2, 1, 2, 1, 70, 10, 0])
        self.assertEqual(figures["a/b/"], [2, 1, 2, 1, 100, 20, 0])
        self.assertEqual(figures["a/"], [2, 1, 4, 2, 100, 20, 0])
        self.assertEqual(data["owners"]["all"], [2, 1, 5, 2, 100, 20, 0])
        # Roster: all 5 owners sorted by current identity (rev@google.com -> rev@chromium.org),
        # deep@x.org's 4-level path clamped to a/b/c/, and inherited empty when every listed dir has owners.
        self.assertEqual(data["owners"]["people"],
                         ["deep@x.org", "idle@x.org", "rev@chromium.org", "root@x.org", "two@x.org"])
        self.assertEqual(data["owners"]["dirs"], {"a/": [1, 2], "a/b/c/": [0, 4]})
        self.assertEqual(data["owners"]["inherited"], {})
        # A listed directory with no OWNERS in it or below inherits from its nearest non-root ancestor
        # (stopping before root OWNERS when a closer ancestor has owners), or root OWNERS otherwise.
        roster = L.owner_roster(own, L.exact_identities(self.ddb, self.gdb, self.tdb),
                                {"(root)/", "a/sub/", "z/"})
        self.assertEqual(roster["inherited"], {
            "(root)/": ["(root)/", [3]],
            "a/sub/": ["a/", [1, 2]],
            "z/": ["(root)/", [3]],
        })
        self.assertEqual(L.half_by([5, 1, 1, 1]), 1)
        self.assertEqual(L.half_by([2, 2, 2, 2]), 2)
        self.assertEqual(L.half_by([]), 0)

    def test_quarter_loads(self):
        from cosh.owners import Owners
        # Add host and written_at to comments so quarter_comments streams them.
        self.ddb.executescript("""
            DROP TABLE comments;
            CREATE TABLE comments (
                host TEXT DEFAULT 'chromium-review.googlesource.com',
                change_number INTEGER, account_id INTEGER, written_at TEXT,
                path TEXT, after_close INTEGER DEFAULT 0
            );
        """)
        # CL 102 (owner 6): account 7 (rev@chromium.org) leaves 2 inline comments on a/b/c/x.cc
        # plus 1 patchset-level cover note (anchored to a/b/c/x.cc -> 3 comments in a/, a/b/, a/b/c/).
        # Account 8 (two@x.org) leaves only a bare /PATCHSET_LEVEL stamp (no inline -> 0 comments).
        # Account 6 (the CL owner) replies inline (excluded).
        self.ddb.executemany("INSERT INTO comments (change_number, account_id, written_at, path) VALUES (?,?,?,?)", [
            (102, 7, "2026-08-01 10:00:00", "a/b/c/x.cc"),
            (102, 7, "2026-08-01 10:05:00", "a/b/c/x.cc"),
            (102, 7, "2026-08-01 10:06:00", "/PATCHSET_LEVEL"),
            (102, 8, "2026-08-01 11:00:00", "/PATCHSET_LEVEL"),
            (102, 6, "2026-08-01 12:00:00", "a/b/c/x.cc"),
        ])
        own = Owners({"a/OWNERS": "rev@google.com\n", "a/b/c/OWNERS": "set noparent\ntwo@x.org\n"})
        qloads = {}
        data, people, pdirs, aliases, prows = L.compute(self.gdb, self.ddb, self.tdb, lambda _: own, quarter_loads=qloads)
        self.assertEqual(sorted(qloads), ["2026Q2", "2026Q3"])
        self.assertEqual(qloads["2026Q2"], {
            "v": 1, "quarter": "2026Q2", "people": ["rev@chromium.org"],
            "dirs": ["", "a/", "a/b/", "a/b/c/"],
            "rows": [[0, 1, 0], [0, 1, 0], [0, 1, 0], [0, 1, 0]],
        })
        # In Q3, commit 2 is split: rev owns a/ (reads a/b/) AND commented in a/b/c/ (reads a/b/c/ too);
        # two@x.org owns a/b/c/ (reads a/b/c/, 0 comments).
        self.assertEqual(qloads["2026Q3"], {
            "v": 1, "quarter": "2026Q3", "people": ["rev@chromium.org", "two@x.org"],
            "dirs": ["", "a/", "a/b/", "a/b/c/"],
            "rows": [
                [0, 1, 3, 1, 1, 0],
                [0, 1, 3, 1, 1, 0],
                [0, 1, 3, 1, 1, 0],
                [0, 1, 3, 1, 1, 0],
            ],
        })
        with tempfile.TemporaryDirectory() as out, tempfile.TemporaryDirectory() as pout, \
                tempfile.TemporaryDirectory() as qout:
            open(os.path.join(qout, "2019Q1.json.gz"), "w").close()
            L.write(out, data, people, pdirs, pout, aliases, prows, qout, qloads)
            self.assertEqual(sorted(os.listdir(qout)), ["2026Q2.json.gz", "2026Q3.json.gz"])
            with open(os.path.join(qout, "2026Q3.json.gz"), "rb") as f:
                q3 = json.loads(gzip.decompress(f.read()))
            self.assertEqual(q3, qloads["2026Q3"])

    def test_split(self):
        # Two owners of a/: narrow@ owns a/n too, broad@ only through a/. narrow@ approved first, so
        # broad@, added for a/w, reads only what narrow@ couldn't approve; plain@ owns nothing here and
        # reads everything; z/ is nobody's, so everyone reads it; broad@ commented in a/n.
        own = {"a": {"narrow", "broad"}, "a/n": {"narrow"}, "a/w": {"broad"}, "z": set()}
        files = {("a/n", "n"): 50, ("a/w", "w"): 5, ("a", "a"): 10, ("z", "z"): 1}
        R = ["broad", "narrow", "plain"]
        got = L.split_lines(R, files, lambda p, d: p in own[d], {"narrow": 1, "broad": 2, "plain": 0}, {})
        self.assertEqual({p: dict(v) for p, v in got.items()}, {
            "narrow": {"n": 50, "a": 10, "z": 1}, "broad": {"w": 5, "z": 1},
            "plain": {"n": 50, "w": 5, "a": 10, "z": 1}})
        # broad@ approving first reads all of a/ but a/n; a comment in a/n adds it.
        got = L.split_lines(R, files, lambda p, d: p in own[d], {"narrow": 3, "broad": 2}, {"broad": {"a/n"}})
        self.assertEqual({p: dict(v) for p, v in got.items()}, {
            "narrow": {"n": 50, "z": 1}, "broad": {"n": 50, "w": 5, "a": 10, "z": 1},
            "plain": {"n": 50, "w": 5, "a": 10, "z": 1}})
        # No approval found: the first reviewer listed is taken.
        got = L.split_lines(["narrow", "broad"], {("a", "a"): 10}, lambda p, d: p in own[d], {}, {})
        self.assertEqual({p: dict(v) for p, v in got.items()}, {"narrow": {"a": 10}, "broad": {}})

    def test_files(self):
        data, people, pdirs, aliases, prows = L.compute(self.gdb, self.ddb, self.tdb)
        with tempfile.TemporaryDirectory() as out, tempfile.TemporaryDirectory() as pout:
            os.makedirs(os.path.join(out, "2019"))               # a per-reviewer folder from before R2 goes
            open(os.path.join(out, "2019", "old.json"), "w").close()
            os.makedirs(os.path.join(pout, "2019"))              # so does a stale year's file
            open(os.path.join(pout, "2019", "old.json.gz"), "w").close()
            n = L.write(out, data, people, pdirs, pout, aliases, prows)
            k = file_name("rev@chromium.org")
            self.assertEqual(k, "rev@chromium.org")
            self.assertEqual(n, 3)
            self.assertEqual(sorted(os.listdir(out)), ["all.json"])
            self.assertEqual(sorted(os.listdir(pout)), [f"{k}.json.gz", "rev@google.com.json.gz", "two@x.org.json.gz"])
            gz = lambda *p: json.loads(gzip.decompress(open(os.path.join(pout, *p), "rb").read()))
            # The other address finds them through a stub.
            self.assertEqual(gz("rev@google.com.json.gz"), {"see": k})
            self.assertEqual(gz(f"{k}.json.gz"), {
                "v": 2, "years": {"2026": {"q": {"2": [1, 40, 0.0, 0, 0.0, 0], "3": [1, 80, 30.0, 1, 8.0, 1]}}},
                "turns": {"2026Q3": [12.0, 2]},
                "dirs": {"2026Q3": [["a/b/", 20], ["a/b/c/", 60]]},
                "rows": {"d:a/": [4.0, 20.0, 20.0, 2.0], "d:a/b/": [4.0, 20.0, 20.0, 2.0],
                         "d:a/b/c/": [4.0, 20.0, 20.0, 1.5], "o:a/b/": [4.0, 20.0, 20.0, 0.5]}})
            self.assertEqual(read(out, "all.json")["reviewed_lines"], [40, 160])
            # A second run leaves unchanged files' bytes alone.
            before = open(os.path.join(pout, f"{k}.json.gz"), "rb").read()
            L.write(out, data, people, pdirs, pout, aliases, prows)
            self.assertEqual(open(os.path.join(pout, f"{k}.json.gz"), "rb").read(), before)
            # write_people=False (--no-people) writes all.json without touching or pruning people_out.
            self.assertEqual(L.write(out, data, {}, {}, pout, write_people=False), 0)
            self.assertEqual(sorted(os.listdir(pout)), [f"{k}.json.gz", "rev@google.com.json.gz", "two@x.org.json.gz"])


class ProductionCodeTest(unittest.TestCase):
    def test_is_test_path(self):
        for p in (
            "chrome/test/base/in_process_browser_test.cc",
            "third_party/blink/web_tests/external/wpt/dom/node.html",
            "chrome/android/javatests/src/org/chromium/Foo.java",
            "content/browser/foo_unittest.cc",
            "chrome/browser/ui/bar_browsertest.cc",
            "chrome/android/java/src/org/chromium/chrome/browser/tab/TabFaviconTest.java",
            "components/signin/public/android/java/AccountManagerFacadeTest.java",
            "ui/webui/resources/js/util.test.ts",
            "testing/gtest/include/gtest/gtest.h",
            "base/testdata/sample.json",
            "components/viz/common/hit_test/hit_test_query_unittest.cc",
            "cc/surfaces/surface_hittest_unittest.cc",
            "device/fido/enclave/attestation_unittest.cc",
        ):
            self.assertTrue(L.is_test_path(p), p)

        for p in (
            "content/browser/renderer_host/render_frame_host_impl.cc",
            "components/viz/common/hit_test/hit_test_query.cc",
            "third_party/WebKit/Source/core/layout/HitTestResult.cpp",
            "cc/surfaces/surface_hittest.cc",
            "components/privacy_sandbox/privacy_sandbox_attestations/privacy_sandbox_attestations.cc",
            "device/fido/enclave/attestation.cc",
            "device/fido/AuthenticatorAttestationResponse.cpp",
            "infra/config/latest.json",
            "net/base/bytestream.cc",
            "third_party/blink/renderer/core/streams/ReadableByteStreamController.js",
        ):
            self.assertFalse(L.is_test_path(p), p)

    def test_is_non_prod_path_and_roll_subject(self):
        for s in (
            "Roll src/third_party/libaom/source/libaom/ abc..def",
            "[roll] Roll abseil_revision",
            "Roll cc: 1.0 -> 1.1",
            "Roll tflite/litert to latest",
            "  roll wpt",
        ):
            self.assertTrue(L.is_roll_subject(s), s)
        for s in (
            "",
            None,
            "Roll out new feature flag",
            "Roll back broken experiment",
            "Roll over quota window",
            "Roll forward migration",
            "Fix scroll behavior",
        ):
            self.assertFalse(L.is_roll_subject(s), repr(s))

        for p in (
            "infra/config/generated/luci/cr-buildbucket.cfg",
            "agents/skills/foo/SKILL.md",
            "ios/agents/knowledge_base/rule.md",
            "components/webapps/_agents/designs/plan.md",
            "remoting/_agents/note.md",
            "tools/metrics/histograms/metadata/net/histograms.xml",
            "tools/perf/core/bot_platforms.py",
            "build/android/gyp/util.py",
            "buildtools/clang_format/script.py",
            "ios/build/bots/scripts/run.py",
            "docs/security/faq.md",
            "styleguide/c++/c++.md",
            "ios/architecture/coordinators.md",
            "chrome/browser/web_applications/docs/design.md",
            "components/cronet/gn2bp/gen_android_bp.py",
            "components/cronet/tools/utils.py",
            "ui/webui/resources/tools/webui_eslint_plugin.js",
            "android_webview/tools/pinlist/gen.py",
            "third_party/blink/tools/blinkpy/presubmit/audit.py",
            "chrome/android/expectations/lint-baseline.xml",
            "android_webview/expectations/system.expected",
            "mojo/golden/generate.py",
            "ui/views/examples/json_view_builder.cc",
            "net/data/ssl/certificates/client_1.pem",
            "ui/gl/gl_bindings_autogen_gl.h",
            "ui/gl/gl_bindings_autogen_gl.cc",
            "ui/gl/gl_enums_implementation_autogen.h",
            "gpu/command_buffer/client/gles2_cmd_helper_autogen.h",
            "third_party/khronos/noninclude/GL/glext.h",
            "third_party/liblouis/wasm/en.data",
            "third_party/mutter/src/wayland.c",
            "third_party/lottie/lottie_worker.js",
            "third_party/d3/src/d3.js",
            "third_party/android_deps/libs/runtime/Bar.java",
            "base/third_party/double_conversion/double-conversion/string-to-double.cc",
            "ios/third_party/earl_grey2/Grey.mm",
            "third_party/rust/chromium_crates_io/vendor/harfrust-v0_16/src/lib.rs",
            "third_party/rust/chromium_crates_io/patches/xxhash-rust-v0_8/0001.patch",
            "third_party/blink/renderer/third_party/vendor/foo.cc",
            "third_party/OWNERS",
        ):
            self.assertTrue(L.is_non_prod_path(p), p)

        for p in (
            "chrome/browser/agents/agent_service.cc",
            "chrome/browser/ui/views/agents/agent_button.cc",
            "chrome/browser/resources/skills/skills_dialog_app.ts",
            "chrome/browser/actor/tools/click_tool.cc",
            "ios/chrome/browser/intelligence/actor/tools/nav.mm",
            "ios/chrome/browser/ai_prototyping/ttc/model/foo.mm",
            "mojo/public/tools/bindings/generators/mojom_rust_generator.py",
            "chrome/browser/foo/docs.cc",
            "chrome/common/themes/autogenerated_theme_util.cc",
            "chrome/browser/themes/autogenerated_theme_supplier.cc",
            "ui/gl/generate_bindings.py",
            "third_party/blink/renderer/core/dom/node.cc",
            "third_party/WebKit/Source/core/dom/Node.cpp",
            "third_party/ipcz/src/ipcz/node.cc",
            "third_party/jni_zero/java/src/org/jni_zero/JniInit.java",
            "DEPS",
        ):
            self.assertFalse(L.is_non_prod_path(p), p)

        ex = L.excluded_summary()
        self.assertIn("agents/", ex["dirs"])
        self.assertEqual(ex["segments"], ["_agents", "docs"])
        self.assertEqual(ex["third_party_kept"], sorted(L.FIRST_PARTY_THIRD_PARTY_PREFIXES))

    def test_production_filtering_split_and_owners(self):
        from cosh.owners import Owners
        old = L.FIRST_QUARTER, L.ATTENTION_FROM, L.MIN_DIR_LINES
        L.FIRST_QUARTER, L.ATTENTION_FROM, L.MIN_DIR_LINES = "2026Q2", "2026Q3", 10
        self.addCleanup(lambda: setattr(L, "FIRST_QUARTER", old[0]) or setattr(L, "ATTENTION_FROM", old[1])
                        or setattr(L, "MIN_DIR_LINES", old[2]))
        g = sqlite3.connect(":memory:")
        self.addCleanup(g.close)
        g.executescript(C.SCHEMA)
        q2, q3 = ts("2026-05-04 12:00"), ts("2026-08-03 12:00")

        def commit(cid, email, at, n, reviewed):
            g.execute("INSERT INTO commits VALUES (?,?,?,?,?,?,?,0,?,NULL,0,0,0,1,0,0,0)",
                      (cid, f"sha{cid}", email, "n", at, at, n, json.dumps(reviewed)))

        # Commit 1 (Q2): pure-production, reviewed by pure@x.org alone.
        commit(1, "author@x.org", q2, 101, ["pure@x.org"])
        # Commit 2 (Q3): mixed commit touching prod (a/b/x.cc: 50, a/b/hit_test.cc: 10), a test file in the
        # same prod dir (a/b/x_unittest.cc: 30), and a test dir (a/test/helper.cc: 40). Approved by rev@x.org
        # (owns a/b) and testown@x.org (owns only a/test). Because split_lines runs on the full commit first,
        # testown@x.org is NOT treated as a plain non-owner reviewer of a/b/x.cc.
        commit(2, "new@x.org", q3 + 60, 102, ["rev@x.org", "testown@x.org"])
        # Commit 3 (Q3): pure-test commit in a/test/only_browsertest.cc, reviewed by testown@x.org.
        commit(3, "author@x.org", q3 + 120, 103, ["testown@x.org"])
        # Commit 4 (Q4): advances main past Q3 so 2026Q3 is a finished quarter.
        commit(4, "author@x.org", ts("2026-10-05 12:00"), 104, ["pure@x.org"])

        g.executescript("""
            INSERT INTO paths VALUES
                (1, 'a/b/x.cc'),
                (2, 'a/b/hit_test.cc'),
                (3, 'a/b/x_unittest.cc'),
                (4, 'a/test/helper.cc'),
                (5, 'a/test/only_browsertest.cc');
            INSERT INTO tip_paths VALUES (1), (2), (3), (4), (5);
            INSERT INTO commit_files VALUES
                (1, 1, 25, 5),
                (2, 1, 50, 0),
                (2, 2, 10, 0),
                (2, 3, 30, 0),
                (2, 4, 40, 0),
                (3, 5, 80, 20);
        """)
        d = sqlite3.connect(":memory:")
        self.addCleanup(d.close)
        d.executescript("""
            CREATE TABLE meta (k TEXT, v TEXT);
            CREATE TABLE accounts (host TEXT DEFAULT 'chromium-review.googlesource.com', account_id INTEGER, email TEXT);
            CREATE TABLE changes (host TEXT DEFAULT 'chromium-review.googlesource.com', change_number INTEGER,
                                  created_at TEXT, updated_at TEXT, is_bot_owned INTEGER, status TEXT, owner_account INTEGER DEFAULT 1,
                                  project TEXT DEFAULT 'chromium/src', branch TEXT DEFAULT 'main');
            CREATE TABLE comments (host TEXT DEFAULT 'chromium-review.googlesource.com',
                                   change_number INTEGER, account_id INTEGER, written_at TEXT, path TEXT, after_close INTEGER);
            INSERT INTO meta VALUES ('fetched_weeks', '["2026-W18", "2026-W44"]');
            INSERT INTO accounts (account_id, email) VALUES
                (1, 'author@x.org'), (2, 'pure@x.org'), (3, 'rev@x.org'), (4, 'testown@x.org'), (5, 'new@x.org');
            INSERT INTO changes (change_number, created_at, is_bot_owned, status) VALUES
                (101, '2026-05-04 08:00:00', 0, 'MERGED'),
                (102, '2026-08-03 08:00:00', 0, 'MERGED'),
                (103, '2026-08-03 09:00:00', 0, 'MERGED');
        """)
        t = rt.connect(":memory:")
        self.addCleanup(t.close)
        t.executescript(rt.SCHEMA + rt.REVIEWERS_SCHEMA)
        t.executemany("INSERT INTO votes VALUES (?,?,1,?,1)", [
            (101, 2, q2), (102, 3, q3 + 10), (102, 4, q3 + 20), (103, 4, q3 + 30)])
        t.executemany("INSERT INTO cl_turns VALUES (?,?,0,60,1.0,?,NULL)", [
            (102, 3, 4.0),   # mixed CL turn: 4 h
            (103, 4, 1.0),   # pure-test CL turn: 1 h (excluded from prod)
        ])

        d.executemany("INSERT INTO comments (change_number, account_id, written_at, path, after_close) VALUES (?,?,?,?,0)", [
            (102, 3, "2026-08-03 08:30:00", "a/b/x.cc"),
            (102, 3, "2026-08-03 08:35:00", "a/b/x_unittest.cc"),
            (103, 4, "2026-08-03 09:30:00", "a/test/only_browsertest.cc"),
        ])
        own = Owners({
            "a/b/OWNERS": "rev@x.org\npure@x.org\n",
            "a/test/OWNERS": "set noparent\ntestown@x.org\n*\n",
        })
        qloads = {}
        data, people, pdirs, aliases, pmore = L.compute(g, d, t, lambda _sha: own, quarter_loads=qloads)
        # All code: Q2 has 1 commit (30 lines), Q3 has 2 commits (130 + 100 = 230 lines).
        self.assertEqual(data["commits"], [1, 2])
        self.assertEqual(data["reviewed"], [1, 2])
        self.assertEqual(data["reviewed_lines"], [30, 230])
        self.assertEqual([row[0] for row in data["dirs"]], ["a/", "a/b/", "a/test/"])

        # Production code: commit 3 (pure test) is dropped; commit 2 keeps only its 60 prod lines (x.cc + hit_test.cc),
        # read solely by rev@x.org; a/test/ disappears from dirs and its OWNERS don't inflate listed owners.
        prod = data["prod"]
        self.assertEqual(prod["commits"], [1, 1])
        self.assertEqual(prod["human"], [1, 1])
        self.assertEqual(prod["reviewed"], [1, 1])
        self.assertEqual(prod["reviewed_lines"], [30, 60])
        self.assertEqual(prod["reviewers"], [1, 1])
        self.assertEqual(prod["reviewers_per_commit"], dict(lines=[30, 60], reviews=[1, 1], multi=[0, 0], every=[30, 60]))
        self.assertEqual(prod["turns"]["n"], [0, 1])
        self.assertEqual(prod["turns"]["p50"], [None, 4.0])
        self.assertEqual([row[0] for row in prod["dirs"]], ["a/", "a/b/"])
        # Listed owners in prod exclude a/test/OWNERS (testown@x.org), leaving only rev@x.org and pure@x.org (2).
        self.assertEqual(data["owners"]["all"][2], 3)
        self.assertEqual(data["owners"]["all"][4], 230)
        self.assertEqual(data["owners"]["people"], ["pure@x.org", "rev@x.org", "testown@x.org"])
        self.assertEqual(prod["owners"]["all"][2], 2)
        self.assertEqual(prod["owners"]["people"], ["pure@x.org", "rev@x.org"])
        self.assertEqual(prod["owners"]["dirs"], {"a/b/": [0, 1]})
        # Non-committer commit 2 had 130 lines total (60 prod + 70 test), none with two prod owners.
        self.assertEqual(prod["owners"]["all"][4:], [60, 60, 0])
        # Quarter load files: Q2 is pure production so "prod" is omitted; Q3 carries "prod" without test files/dirs.
        self.assertNotIn("prod", qloads["2026Q2"])
        self.assertEqual(qloads["2026Q3"]["people"], ["rev@x.org", "testown@x.org"])
        self.assertEqual(qloads["2026Q3"]["prod"], {
            "dirs": ["", "a/", "a/b/"],
            "rows": [[0, 1, 1], [0, 1, 1], [0, 1, 1]],
        })

        # Per-reviewer R2 payloads: pure@x.org reviewed no test files, so "prod" is omitted;
        # rev@x.org gets their 60 prod lines (down from 90); testown@x.org gets {} (no prod reviews).
        self.assertNotIn("prod", pmore.get("pure@x.org", {}))
        self.assertEqual(pmore["rev@x.org"]["prod"]["years"], {"2026": {"q": {"3": [1, 60, 0.0, 0, 0.0, 0]}}})
        self.assertEqual(pmore["rev@x.org"]["prod"]["dirs"], {"2026Q3": [["a/b/", 60]]})
        self.assertEqual(pmore["testown@x.org"]["prod"], {})

    def test_production_excludes_vendored_third_party_autogen_rolls_and_oversized(self):
        from cosh.owners import Owners
        old = L.FIRST_QUARTER, L.ATTENTION_FROM, L.MIN_DIR_LINES
        L.FIRST_QUARTER, L.ATTENTION_FROM, L.MIN_DIR_LINES = "2026Q2", "2026Q3", 10
        self.addCleanup(lambda: setattr(L, "FIRST_QUARTER", old[0]) or setattr(L, "ATTENTION_FROM", old[1])
                        or setattr(L, "MIN_DIR_LINES", old[2]))
        g = sqlite3.connect(":memory:")
        self.addCleanup(g.close)
        g.executescript(C.SCHEMA)
        q3 = ts("2026-08-03 12:00")

        def commit(cid, at, n, reviewed):
            g.execute("INSERT INTO commits VALUES (?,?,?,?,?,?,?,0,?,NULL,0,0,0,1,0,0,0)",
                      (cid, f"sha{cid}", "author@x.org", "n", at, at, n, json.dumps(reviewed)))

        # Commit 1: agents/ + vendored third_party/khronos/ only -> drops out of prod completely.
        commit(1, q3, 201, ["agentown@x.org"])
        # Commit 2: first-party third_party/blink/ + autogen + tools/metrics/ -> keeps only blink in prod.
        commit(2, q3 + 60, 202, ["rev@x.org"])
        # Commit 3: oversized CL (5,000+ rename-adjusted lines) -> excluded from both all and prod.
        commit(3, q3 + 120, 203, ["rev@x.org"])
        # Commit 4: pure rename of a 6,000-line file with 15 edited lines -> rename-adjusted < 5,000, stays in.
        commit(4, q3 + 180, 204, ["rev@x.org"])
        # Commit 5: human-reviewed dependency roll -> excluded from both all and prod.
        commit(5, q3 + 240, 205, ["rev@x.org"])
        # Commit 6: "Roll out" feature CL (not a dependency roll) -> stays in.
        commit(6, q3 + 300, 206, ["rev@x.org"])
        # Commit 7: advances main past Q3.
        commit(7, ts("2026-10-05 12:00"), 207, ["rev@x.org"])
        g.executescript("""
            INSERT INTO paths VALUES
                (1, 'agents/skills/foo/SKILL.md'),
                (2, 'third_party/khronos/GLES2/gl2ext.h'),
                (3, 'third_party/blink/renderer/core/node.cc'),
                (4, 'tools/metrics/histograms/metadata/net/histograms.xml'),
                (5, 'ui/gl/gl_bindings_autogen_gl.h'),
                (6, 'chrome/browser/old_big.cc'),
                (7, 'chrome/browser/new_big.cc');
            INSERT INTO tip_paths VALUES (1), (2), (3), (4), (5), (7);
            INSERT INTO commit_files VALUES
                (1, 1, 50, 0), (1, 2, 0, 70),
                (2, 3, 40, 0), (2, 4, 30, 0), (2, 5, 200, 0),
                (3, 3, 5000, 0),
                (4, 6, 0, 6000), (4, 7, 6015, 0),
                (5, 3, 80, 0),
                (6, 3, 25, 0);
            INSERT INTO renames VALUES (4, 6, 7, 15, 0);
        """)
        d = sqlite3.connect(":memory:")
        self.addCleanup(d.close)
        d.executescript("""
            CREATE TABLE meta (k TEXT, v TEXT);
            CREATE TABLE accounts (host TEXT DEFAULT 'chromium-review.googlesource.com', account_id INTEGER, email TEXT);
            CREATE TABLE changes (host TEXT DEFAULT 'chromium-review.googlesource.com', change_number INTEGER,
                                  created_at TEXT, updated_at TEXT, is_bot_owned INTEGER, status TEXT,
                                  owner_account INTEGER DEFAULT 1, subject TEXT,
                                  project TEXT DEFAULT 'chromium/src', branch TEXT DEFAULT 'main');
            CREATE TABLE comments (host TEXT DEFAULT 'chromium-review.googlesource.com',
                                   change_number INTEGER, account_id INTEGER, written_at TEXT, path TEXT, after_close INTEGER);
            INSERT INTO meta VALUES ('fetched_weeks', '["2026-W18", "2026-W44"]');
            INSERT INTO accounts (account_id, email) VALUES (1, 'author@x.org'), (2, 'agentown@x.org'), (3, 'rev@x.org');
            INSERT INTO changes (change_number, created_at, is_bot_owned, status, subject) VALUES
                (201, '2026-08-03 08:00:00', 0, 'MERGED', 'Cleanup'),
                (202, '2026-08-03 09:00:00', 0, 'MERGED', 'Update blink and bindings'),
                (203, '2026-08-03 10:00:00', 0, 'MERGED', 'Huge data table'),
                (204, '2026-08-03 11:00:00', 0, 'MERGED', 'Move big file'),
                (205, '2026-08-03 12:00:00', 0, 'MERGED', 'Roll src/third_party/libaom/ abc..def'),
                (206, '2026-08-03 13:00:00', 0, 'MERGED', 'Roll out new feature');
        """)
        t = rt.connect(":memory:")
        self.addCleanup(t.close)
        t.executescript(rt.SCHEMA + rt.REVIEWERS_SCHEMA)
        own = Owners({
            "agents/OWNERS": "agentown@x.org\n",
            "third_party/khronos/OWNERS": "khronosown@x.org\n",
            "third_party/blink/OWNERS": "rev@x.org\n",
        })
        data, *_ = L.compute(g, d, t, lambda _sha: own)
        # Reviewed in all: commits 1 (120), 2 (270), 4 (15), 6 (25) = 4 commits, 430 lines; 3 (oversized) & 5 (roll) dropped.
        self.assertEqual(data["reviewed"], [0, 4])
        self.assertEqual(data["reviewed_lines"], [0, 430])
        prod = data["prod"]
        # Reviewed in prod: commits 2 (40), 4 (15), 6 (25) = 3 commits, 80 lines; commit 1 dropped.
        self.assertEqual(prod["reviewed"], [0, 3])
        self.assertEqual(prod["reviewed_lines"], [0, 80])
        self.assertEqual([r[0] for r in prod["dirs"]],
                         ["chrome/", "chrome/browser/", "third_party/", "third_party/blink/", "third_party/blink/renderer/"])
        # agents/OWNERS and third_party/khronos/OWNERS are excluded from prod owners.
        self.assertEqual(prod["owners"]["people"], ["rev@x.org"])
        self.assertIn("agents/", prod["excluded"]["dirs"])
        self.assertEqual(prod["excluded"]["segments"], ["_agents", "docs"])
        self.assertEqual(prod["excluded"]["third_party_kept"], sorted(L.FIRST_PARTY_THIRD_PARTY_PREFIXES))



class IdentityTest(unittest.TestCase):
    def test_exact_addresses(self):
        from cosh import people as P
        self.assertEqual(P.address(" A@Chromium.ORG "), "a@chromium.org")
        self.assertEqual(P.address("x@chromium.org@0039d316-1c4b-4281-b951-d872f2087c98"), "x@chromium.org")
        ids = P.Ids(P.address)
        self.assertNotEqual(ids.find("a@chromium.org"), ids.find("a@google.com"))
        ids.union("a@google.com", "b@x.org")
        self.assertEqual(ids.groups()["a@google.com"], {"a@google.com", "b@x.org"})

    def test_named_by_newest_address(self):
        from cosh import people as P
        # Someone who changed their address is named by the newer one, never
        # the alphabetically first, however the merges chain.
        ids = P.Ids(P.address, {"old@x.org": 100, "new@x.org": 300, "mid@chromium.org": 200})
        ids.union("old@x.org", "mid@chromium.org")
        self.assertEqual(ids.find("old@x.org"), "mid@chromium.org")
        ids.union("new@x.org", "OLD@x.org")
        self.assertEqual({ids.find(e) for e in ("old@x.org", "mid@chromium.org", "new@x.org")}, {"new@x.org"})
        # An address never seen in use falls back to alphabetical order.
        ids.union("b@y.org", "a@y.org")
        self.assertEqual(ids.find("b@y.org"), "a@y.org")

    def test_vote_links(self):
        from cosh import people as P
        accounts = {1: "new@google.com", 2: "other@x.org", 3: "third@x.org"}
        rb = [(1, ["old@chromium.org"]), (2, ["old@chromium.org"]), (3, ["old@chromium.org", "other@x.org"]),
              # Two unknown addresses on one CL: no link from it.
              (4, ["old@chromium.org", "gone@x.org"])]
        voters = {1: {1}, 2: {1}, 3: {1, 2}, 4: {1, 3}}
        self.assertEqual(P.vote_links(rb, accounts, voters), [("old@chromium.org", "new@google.com")])
        # One CL isn't enough.
        self.assertEqual(P.vote_links(rb[:1], accounts, voters), [])
        # An account with no address (a deleted one) is linked by its id.
        accounts[1] = None
        self.assertEqual(P.vote_links(rb, accounts, voters), [("old@chromium.org", 1)])

    def test_owner_links(self):
        from cosh import people as P
        accounts = {1: None, 2: None, 3: "has@x.org"}
        owned = [(1, "a@x.org")] * 3 + [(1, "b@x.org"), (2, "c@x.org")] * 2 + [(3, "d@x.org")] * 5
        # 1's CLs are mostly a@x.org's; 2 has too few; 3 has an address of its own.
        self.assertEqual(P.owner_links(owned, accounts), {1: "a@x.org"})

    def test_linked_accounts(self):
        """people.linked_accounts reads only the address-less accounts' CLs, and finds what
        exact_identities finds."""
        from cosh import people as P
        d = sqlite3.connect(":memory:")
        d.executescript("""
            CREATE TABLE accounts (host TEXT DEFAULT 'chromium-review.googlesource.com', account_id INTEGER, email TEXT);
            CREATE TABLE changes (host TEXT DEFAULT 'chromium-review.googlesource.com', change_number INTEGER,
                                  owner_account INTEGER, status TEXT DEFAULT 'MERGED', is_bot_owned INTEGER DEFAULT 0,
                                  project TEXT DEFAULT 'chromium/src', branch TEXT DEFAULT 'main',
                                  updated_at TEXT DEFAULT '2026-01-01 00:00:00');
            INSERT INTO accounts (account_id, email) VALUES (1, NULL), (2, NULL), (3, 'has@x.org'), (4, NULL);
        """)
        g = sqlite3.connect(":memory:")
        g.executescript(C.SCHEMA)
        t = rt.connect(":memory:")
        t.executescript(rt.SCHEMA)
        cid = 0

        def cl(n, owner, author, rb=(), voters=()):
            nonlocal cid
            cid += 1
            d.execute("INSERT INTO changes (change_number, owner_account) VALUES (?, ?)", (n, owner))
            g.execute("INSERT INTO commits VALUES (?,?,?,?,?,?,?,?,?,NULL,0,0,0,1,0,0,0)",
                      (cid, f"s{cid}", author, "n", 1, 1, n, 0, json.dumps(list(rb)) if rb else None))
            for v in voters:
                t.execute("INSERT INTO votes VALUES (?,?,1,?,1)", (n, v, cid))
        for n in (1, 2, 3):              # 1 owns three CLs authored as a@x.org: linked by its CLs
            cl(n, 1, "a@x.org")
        for n in (4, 5):                 # 2 approves twice as gone@x.org, no other voter: linked by its votes
            cl(n, 3, "has@x.org", ["gone@x.org"], [2])
        cl(6, 3, "has@x.org", ["gone2@x.org"], [4])     # 4: once only, not linked
        self.assertEqual(P.linked_accounts(d, g, t), {1, 2})
        self.assertEqual(P.linked_accounts(d, g, t), P.exact_identities(d, g, t).linked)

    def test_exact_identities(self):
        from cosh import people as P
        at = ts("2026-01-05 12:00")
        g = sqlite3.connect(":memory:")
        g.executescript(C.SCHEMA)

        def commit(cid, email, n, reviewed=None):
            g.execute("INSERT INTO commits VALUES (?,?,?,?,?,?,?,0,?,NULL,0,0,0,1,0,0,0)",
                      (cid, f"sha{cid}", email, "n", at + cid, at + cid, n, json.dumps(reviewed) if reviewed else None))
        # a2 lands three of account 1's CLs: one person. author lands two, plus 204, which
        # other@x.org relanded: a CL counts once, by its last commit, so author has too few.
        for cid, n in ((1, 205), (2, 206), (3, 207)):
            commit(cid, "a2@chromium.org", n)
        commit(4, "author@chromium.org", 201, ["rev@google.com"])
        commit(5, "author@chromium.org", 202, ["rev@google.com"])
        commit(6, "author@chromium.org", 204)
        commit(7, "other@x.org", 204)
        # Account 2 has no address (deleted); gone@x.org landed its CLs.
        for cid, n in ((8, 301), (9, 302), (10, 303)):
            commit(cid, "gone@x.org", n)
        d = sqlite3.connect(":memory:")
        d.executescript("""
            CREATE TABLE accounts (host TEXT DEFAULT 'chromium-review.googlesource.com', account_id INTEGER, email TEXT);
            CREATE TABLE changes (host TEXT DEFAULT 'chromium-review.googlesource.com', change_number INTEGER,
                                  updated_at TEXT DEFAULT '2026-01-01 00:00:00', is_bot_owned INTEGER DEFAULT 0,
                                  status TEXT DEFAULT 'MERGED', owner_account INTEGER,
                                  project TEXT DEFAULT 'chromium/src', branch TEXT DEFAULT 'main');
            INSERT INTO accounts (account_id, email) VALUES (1, 'owner@google.com'), (2, NULL), (3, 'rev@chromium.org');
            INSERT INTO changes (change_number, owner_account) VALUES
                (201, 1), (202, 1), (204, 1), (205, 1), (206, 1), (207, 1), (301, 2), (302, 2), (303, 2);
        """)
        t = rt.connect(":memory:")
        t.executescript(rt.SCHEMA)
        # Account 3 approved both CLs whose Reviewed-by names rev@google.com, no account's
        # address, and voted later elsewhere: its address now names the person.
        t.executemany("INSERT INTO votes VALUES (?,?,?,?,?)", [(201, 3, 1, at, 1), (202, 3, 1, at, 1),
                                                               (999, 3, 1, at + 10**6, 1)])
        ids = P.exact_identities(d, g, t)
        self.assertEqual(ids.find("a2@chromium.org"), ids.find("owner@google.com"))
        self.assertNotEqual(ids.find("author@chromium.org"), ids.find("owner@google.com"))
        self.assertEqual(ids.find("rev@google.com"), "rev@chromium.org")
        self.assertEqual((ids.accounts[2], ids.linked), ("gone@x.org", {2}))
        self.assertEqual(ids.find(ids.accounts[2]), "gone@x.org")
        # Without review-timeline.sqlite there are no vote links.
        self.assertNotEqual(P.exact_identities(d, g).find("rev@google.com"), "rev@chromium.org")


class TopReviewersTest(unittest.TestCase):
    """Past-year top reviewers: bot exclusion, prod filtering, regex + model addressed labels."""

    def test_top_reviewers_all_and_prod(self):
        from cosh import classify
        old = L.FIRST_QUARTER, L.ATTENTION_FROM, L.MIN_DIR_LINES
        L.FIRST_QUARTER, L.ATTENTION_FROM, L.MIN_DIR_LINES = "2026Q2", "2026Q3", 10
        try:
            g = sqlite3.connect(":memory:")
            g.executescript(C.SCHEMA)
            w1 = ts("2026-07-06 12:00")  # 2026-W28
            w2 = ts("2026-07-13 12:00")  # 2026-W29
            w_end = ts("2026-10-05 12:00")

            def commit(cid, email, at, n, reviewed, bot=0):
                g.execute("INSERT INTO commits VALUES (?,?,?,?,?,?,?,?,?,NULL,0,0,0,1,0,0,0)",
                          (cid, f"sha{cid}", email, "n", at, at, n, bot, json.dumps(reviewed)))

            # alice reviews 2 prod commits (W28, W29); bob reviews 1 test-only commit (W28) + 1 bot commit (ignored)
            commit(1, "author@chromium.org", w1, 201, ["alice@chromium.org"])
            commit(2, "author@chromium.org", w2, 202, ["alice@chromium.org"])
            commit(3, "author@chromium.org", w1, 203, ["bob@chromium.org"])
            commit(4, "chromium-autoroll@skia-public.iam.gserviceaccount.com", w1, 204, ["bob@chromium.org"], bot=1)
            commit(5, "author@chromium.org", w_end, 205, ["alice@chromium.org"])  # completes 2026Q3
            g.executescript("""
                INSERT INTO paths VALUES (1, 'base/foo.cc'), (2, 'base/foo_unittest.cc');
                INSERT INTO tip_paths VALUES (1), (2);
                INSERT INTO commit_files VALUES (1, 1, 80, 20), (1, 2, 30, 10), (2, 1, 50, 0),
                                                (3, 2, 200, 0), (4, 1, 900, 0);
            """)

            d = sqlite3.connect(":memory:")
            d.executescript("""
                CREATE TABLE meta (k TEXT, v TEXT);
                CREATE TABLE accounts (host TEXT DEFAULT 'chromium-review.googlesource.com',
                                       account_id INTEGER, email TEXT, name TEXT, is_bot INTEGER DEFAULT 0);
                CREATE TABLE changes (host TEXT DEFAULT 'chromium-review.googlesource.com',
                                      change_number INTEGER, created_at TEXT, updated_at TEXT,
                                      is_bot_owned INTEGER, status TEXT, owner_account INTEGER,
                                      project TEXT DEFAULT 'chromium/src', branch TEXT DEFAULT 'main');
                CREATE TABLE comments (host TEXT DEFAULT 'chromium-review.googlesource.com',
                                       change_number INTEGER, comment_id TEXT, account_id INTEGER,
                                       written_at TEXT, iso_week TEXT, path TEXT,
                                       chars INTEGER DEFAULT 10, is_ai INTEGER DEFAULT 0,
                                       after_close INTEGER DEFAULT 0, root_uuid TEXT);
                CREATE TABLE threads (host TEXT DEFAULT 'chromium-review.googlesource.com',
                                      change_number INTEGER, root_uuid TEXT, root_account INTEGER,
                                      n_comments INTEGER, last_owner_reply_at TEXT,
                                      input_hash INTEGER, regex_addressed INTEGER);
                INSERT INTO meta VALUES ('fetched_weeks', '["2026-W18", "2026-W44"]');
                INSERT INTO accounts (account_id, email, name, is_bot) VALUES
                    (1, 'author@chromium.org', 'Author', 0),
                    (2, 'alice@chromium.org', 'Alice Reviewer', 0),
                    (3, 'bob@chromium.org', 'Bob Reviewer', 0),
                    (4, 'chromium-autoroll@skia-public.iam.gserviceaccount.com', 'Roll Bot', 1);
                INSERT INTO changes (change_number, created_at, updated_at, is_bot_owned, status, owner_account) VALUES
                    (201, '2026-07-06 08:00:00', '2026-07-06 12:00:00', 0, 'MERGED', 1),
                    (202, '2026-07-13 08:00:00', '2026-07-13 12:00:00', 0, 'MERGED', 1),
                    (203, '2026-07-06 08:00:00', '2026-07-06 12:00:00', 0, 'MERGED', 1),
                    (204, '2026-07-06 08:00:00', '2026-07-06 12:00:00', 1, 'MERGED', 4);
                INSERT INTO threads (change_number, root_uuid, root_account, n_comments, last_owner_reply_at, input_hash, regex_addressed) VALUES
                    (201, 'r1', 2, 2, '2026-07-06 10:00:00', 111, 1),
                    (201, 'r2', 2, 2, '2026-07-06 10:00:00', 222, 0),
                    (201, 'r3', 2, 2, '2026-07-06 10:00:00', 333, 0),
                    (202, 'r4', 2, 2, '2026-07-13 10:00:00', 444, 1);
                INSERT INTO comments (change_number, comment_id, account_id, written_at, iso_week, path, root_uuid) VALUES
                    (201, 'r1', 2, '2026-07-06 09:00:00', '2026-W28', 'base/foo.cc', 'r1'),
                    (201, 'r2', 2, '2026-07-06 09:05:00', '2026-W28', 'base/foo_unittest.cc', 'r2'),
                    (201, 'r3', 2, '2026-07-06 09:10:00', '2026-W28', 'base/foo.cc', 'r3'),
                    (201, 'c_late', 2, '2026-07-06 11:00:00', '2026-W28', 'base/foo.cc', 'r1'),
                    (202, 'r4', 2, '2026-07-13 09:00:00', '2026-W29', '/PATCHSET_LEVEL', 'r4'),
                    (203, 'c_bob', 3, '2026-07-06 09:00:00', '2026-W28', 'base/foo_unittest.cc', NULL),
                    (204, 'c_botcl', 2, '2026-07-06 09:00:00', '2026-W28', 'base/foo.cc', NULL);
            """)
            t = rt.connect(":memory:")
            t.executescript(rt.SCHEMA + rt.REVIEWERS_SCHEMA)

            with tempfile.TemporaryDirectory() as tmp:
                lpath = os.path.join(tmp, "addressed.sqlite")
                ldb = classify.open_labels(path=lpath)
                ldb.execute("INSERT INTO classifiers VALUES (1, 'test-model', ?, ?, '2026-07-01')",
                            (classify.DEF_VERSION, classify.PROMPT_SHA))
                # r2 (test file) labeled addressed=1 by model; r3 (prod file) labeled addressed=0
                ldb.executemany("INSERT INTO labels VALUES (?,?,?,?,?,1)", [
                    (201, "r2", 1, 222, 1),
                    (201, "r3", 1, 333, 0),
                ])
                ldb.commit()
                ldb.close()

                data, *_ = L.compute(g, d, t, labels_path=lpath)

            self.assertEqual(L.TOP_REVIEWERS, 50)
            tr = data["top_reviewers"]
            w28 = tr["weeks"].index("2026-W28")
            w29 = tr["weeks"].index("2026-W29")
            # All code: alice (2 CLs) first, bob (1 CL; bot commit 4 excluded) second.
            self.assertEqual([p["email"] for p in tr["people"]], ["alice@chromium.org", "bob@chromium.org"])
            alice, bob = tr["people"]
            self.assertEqual(alice["name"], "Alice Reviewer")
            self.assertEqual(alice["cls"], 2)
            self.assertEqual(alice["dirs"], ["base/"])
            # W28: 100 prod + 40 test = 140 lines; W29: 50 lines.
            self.assertEqual((alice["lines"][w28], alice["lines"][w29]), (140, 50))
            # W28 comments: r1 (addressed via regex), r2 (addressed via model), r3 (not addressed),
            # c_late (after owner reply -> not addressed). Bot CL 204 excluded.
            # W29 comment: r4 is unanchored /PATCHSET_LEVEL -> excluded.
            self.assertEqual((alice["comments"][w28], alice["addressed"][w28]), (4, 2))
            self.assertEqual((alice["comments"][w29], alice["addressed"][w29]), (0, 0))
            # Bob: 1 test-only commit (200 lines), 1 comment, 0 addressed; bot commit 4 (900 lines) excluded.
            self.assertEqual((bob["cls"], bob["lines"][w28], bob["comments"][w28], bob["addressed"][w28]),
                             (1, 200, 1, 0))

            # Prod code: bob drops out (his only human commit was test-only); alice's test file lines & r2 comment drop out.
            tr_prod = data["prod"]["top_reviewers"]
            self.assertNotIn("weeks", tr_prod)
            self.assertEqual([p["email"] for p in tr_prod["people"]], ["alice@chromium.org"])
            pa = tr_prod["people"][0]
            self.assertEqual((pa["cls"], pa["lines"][w28], pa["lines"][w29]), (2, 100, 50))
            self.assertEqual((pa["comments"][w28], pa["addressed"][w28]), (3, 1))

            # Overall quarterly and weekly comment/addressed series match all-code and prod-code totals.
            self.assertEqual((data["comments"], data["addressed"]), ([0, 5], [0, 2]))
            self.assertEqual((data["prod"]["comments"], data["prod"]["addressed"]), ([0, 3], [0, 1]))
            gw28 = data["weekly"]["weeks"].index("2026-W28")
            gw29 = data["weekly"]["weeks"].index("2026-W29")
            self.assertEqual((data["weekly"]["comments"][gw28], data["weekly"]["addressed"][gw28]), (5, 2))
            self.assertEqual((data["weekly"]["comments"][gw29], data["weekly"]["addressed"][gw29]), (0, 0))
            self.assertEqual((data["prod"]["weekly"]["comments"][gw28], data["prod"]["weekly"]["addressed"][gw28]), (3, 1))
            self.assertEqual((data["prod"]["weekly"]["comments"][gw29], data["prod"]["weekly"]["addressed"][gw29]), (0, 0))
        finally:
            L.FIRST_QUARTER, L.ATTENTION_FROM, L.MIN_DIR_LINES = old


if __name__ == "__main__":
    unittest.main()
