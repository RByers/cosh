"""cosh/review_feedback.py helpers: the file names and reviewer keys the page shares,
periods, bins, the AFR model, quantiles, the per-person file. No data is read."""

import os
import sqlite3
import tempfile
import unittest

from cosh import classify, review_feedback as R


class ReviewFeedbackTest(unittest.TestCase):
    def test_names_match_the_page(self):
        # web/test/unit.test.ts checks personFile() and reviewerKey() against these same values.
        # No domains are merged (people.address): a person's other addresses get {"see"} files.
        self.assertEqual(R.file_name("Foo.Bar@Chromium.org"), "foo.bar@chromium.org")
        self.assertEqual(R.file_name("  someone@Microsoft.com "), "someone@microsoft.com")
        self.assertEqual(R.file_name("a+b/c@x.org"), "a~2bb~2fc@x.org")
        self.assertEqual(R.file_name("é~@x.org"), "~c3~a9~7e@x.org")
        self.assertEqual(R.reviewer_key("Foo.Bar@Chromium.org"), "197146830d20")
        self.assertEqual(R.reviewer_key("foo.bar@google.com"), "fb3b9e32f56a")
        self.assertEqual(R.reviewer_key("  someone@microsoft.com "), "5005b7c30306")

    def test_periods_and_bands(self):
        t = 1767225600 + 200 * 86400          # 2026-07-20
        self.assertEqual(R.periods_of(t), ("all", "2026H2"))
        self.assertEqual(R.day_of("1970-01-02 03:00:00"), 1)
        self.assertEqual(R.epoch_day(86400 * 3 + 5), 3)

    def test_experience_bins(self):
        # Doublings of earlier commits: <8, 8–15, 16–31, ..., 2k–4k, 4k+.
        self.assertEqual([R.xbin(n) for n in (0, 7, 8, 15, 16, 1023, 1024, 2047, 2048, 4095, 4096, 50000)],
                         [0, 0, 1, 1, 2, 7, 8, 8, 9, 9, 10, 10])
        self.assertEqual(len(R.BIN_LABELS), len(R.BIN_EDGES) + 1)
        self.assertEqual((R.dir2("chrome/browser/ui/"), R.dir1("chrome/browser/ui/")), ("chrome/browser/", "chrome/"))
        self.assertEqual((R.dir2("(root)/"), R.dir1("ui/")), ("(root)/", "ui/"))
        # By lines, or equally where the landed commit inserted none.
        self.assertEqual(R.unit_fracs([30, 10]), [0.75, 0.25])
        self.assertEqual(R.unit_fracs([0, 0]), [0.5, 0.5])
        self.assertEqual(R.unit_order({"b/": 5, "a/": 5, "c/": 9}), [("c/", 9), ("a/", 5), ("b/", 5)])

    def test_growth(self):
        # Halving per bin (doubling of changes landed): -50%.
        cells = {1: (10, 40, 1000), 2: (10, 20, 1000), 3: (10, 10, 1000)}
        self.assertEqual(R.growth(cells), -50.0)
        # Bins with too few CLs don't count, and two bins aren't enough.
        self.assertIsNone(R.growth({1: (10, 40, 1000), 2: (10, 20, 1000), 3: (R.MIN_BIN_CLS - 1, 10, 1000)}))
        # Zero feedback counts as FR_FLOOR (0.1 per 100 lines): 1.0 -> 0.1 -> 0.1, weighted by CLs.
        g = R.growth({0: (5, 10, 1000), 1: (5, 0, 1000), 2: (5, 0, 1000)})
        self.assertAlmostEqual(g, round(100 * (2 ** (-0.5 * R.math.log2(10)) - 1), 1))
        d = R.growth_dist([-50.0, -20.0, 0.0, 10.0])
        self.assertEqual((d["n"], d["median"]), (4, -10.0))
        self.assertEqual(len(d["curve"]), len(R.GROWTH_GRID))
        # The smoothed curve sums to about 100% over steps of 0.05 (it is per 0.1 of log2).
        self.assertAlmostEqual(sum(y for _, y in d["curve"]) / 2, 100, delta=1)
        # Everyone's index: on a log2 grid, indexes under 1/8 counted as 1/8.
        f = R.fi_dist([0.0, 0.5, 1.0, 1.0, 2.0])
        self.assertEqual((f["n"], f["q"][10]), (5, 1.0))
        self.assertEqual((f["curve"][0][0], f["curve"][60][0]), (0.125, 1.0))
        self.assertEqual(max(f["curve"], key=lambda c: c[1])[0], 1.0)
        self.assertEqual(R.BIN_LABELS[:3] + R.BIN_LABELS[-2:], ["8", "16", "32", "4k", ">4k"])

    def test_rate_model(self):
        # Twenty people with 40 CLs of 100 lines each, all in ui/a/ at one experience: half approved by a
        # strict reviewer (4 addressed threads), half by an easy one (2), every person alike; then 10 CLs
        # each without an approver, which draw nothing.
        def row(pid, i):
            if i >= 40:
                return R.Row(pid, 0, 100, 8, 1, "o", 0, [("ui/a/", 1.0, 0, 0)], "ui/a/", ())
            strict = i % 2 == 0
            a = 4 if strict else 2
            return R.Row(pid, 0, 100, 8, 1, "o", a, [("ui/a/", 1.0, a, a)], "ui/a/",
                         ("strict@x.com",) if strict else ("easy@x.com",))
        rows = [row(pid, i) for pid in range(20) for i in range(50)]
        m = R.rate_model(rows)
        self.assertNotIn("_ue", {k for k in m if not k.startswith("_")})
        self.assertNotIn("rates", m)
        # Everyone's AFR at experience bin 1: 20 × 120 threads over 20 × 5,000 lines.
        self.assertEqual(m["rate_bin"][1], 2.4)
        # Reviewers: strict draws twice what easy does; over all CLs the factors average to 1, and CLs
        # without an approver, which drew nothing, take a factor near 0.
        f = m["_rev_factors"]
        # (a little under 2: each factor is shrunk toward 1 with FACTOR_SHRINK expected threads).
        self.assertAlmostEqual(f["strict@x.com"] / f["easy@x.com"], 2.0, delta=0.08)
        self.assertGreater(f["strict@x.com"] / f["easy@x.com"], 1.9)
        self.assertLess(m["rev_none"], 0.1)
        total = sum(r.lines / 100 * m["rate_bin"][r.bin] for r in rows)
        weighted = sum(r.lines / 100 * m["rate_bin"][r.bin] * R.rev_factor(r, f, m["rev_none"]) for r in rows)
        self.assertAlmostEqual(weighted / total, 1.0, delta=0.002)
        # Everyone is alike, so every index is 1 after scaling, and each CL's expected threads are its
        # lines / 100 × the rate × its reviewer's factor × the scale, both without the owner's CLs,
        # which here barely differ from everyone's.
        r = rows[0]
        own = m["_own"][r.pid]
        self.assertAlmostEqual(own["rate_bin"][1], 2.4)
        self.assertAlmostEqual(own["f"]["strict@x.com"], f["strict@x.com"], delta=0.01)
        self.assertEqual(set(own["f"]), {"strict@x.com", "easy@x.com"})
        self.assertAlmostEqual(R.expected(r, m), 100 / 100 * 2.4 * own["f"]["strict@x.com"] * m["scale"])
        self.assertEqual(R.unit_expected(r, m), [R.expected(r, m)])
        ex = [R.expected(x, m) for x in rows if x.pid == 3]
        self.assertAlmostEqual(sum(x.addr for x in rows if x.pid == 3) / sum(ex), 1.0, places=3)
        # The methodology: a size factor per bucket, the peer groups compared, drift per half-year.
        meth = R.method_compare(rows)
        self.assertEqual([k for k, _, _ in meth], ["e", "d", "r", "dr", "rd"])
        self.assertEqual(meth[0][2], 0.0)
        # Everyone works in ui/a/, so the directory explains nothing and the reviewer a lot.
        self.assertAlmostEqual(meth[1][2], 0.0, places=1)
        self.assertGreater(meth[2][2], 20)
        drift = R.drift_series(rows, m)
        self.assertEqual([d[0] for d in drift], ["1970H1"])
        self.assertAlmostEqual(drift[0][2], 1.0, places=3)
        self.assertEqual(R.size_deviance(rows[:1], [4.0]), 0.0)

    def test_own_changes_left_out(self):
        # Twenty people alike, as above, with one reviewer for everyone; person 99 draws three times as
        # much feedback, with a reviewer who approves only their CLs. With person 99's CLs in, that
        # reviewer would look strict and person 99's index would be pulled toward 1; without them, the
        # reviewer is the typical one and the index shows all of it.
        def row(pid, rev, a):
            return R.Row(pid, 0, 100, 8, 1, "o", a, [("ui/a/", 1.0, a, a)], "ui/a/", (rev,))
        rows = [row(pid, "all@x.com", 2) for pid in range(20) for _ in range(40)]
        rows += [row(99, "solo@x.com", 6) for _ in range(40)]
        m = R.rate_model(rows)
        self.assertGreater(m["_rev_factors"]["solo@x.com"], 1.3)
        own = m["_own"][99]
        self.assertEqual(set(own["f"]), {"solo@x.com"})
        self.assertAlmostEqual(own["f"]["solo@x.com"], own["rev_none"], places=3)
        # Everyone else's rate: 2 threads per 100 lines.
        self.assertAlmostEqual(own["rate_bin"][1], 2.0)
        mine = [r for r in rows if r.pid == 99]
        fi = sum(r.addr for r in mine) / sum(R.expected(r, m) for r in mine)
        others = [r for r in rows if r.pid == 0]
        fi0 = sum(r.addr for r in others) / sum(R.expected(r, m) for r in others)
        self.assertAlmostEqual(fi / fi0, 3.0, delta=0.15)
        # Reviewers within directories (2 levels): ui/a/ has only two reviewers, too few to list.
        self.assertEqual(R.dir_reviewers(rows), [])
        old = R.MIN_PEERS
        R.MIN_PEERS = 2
        try:
            dr = R.dir_reviewers(rows)
        finally:
            R.MIN_PEERS = old
        self.assertEqual([(d[0], d[2]) for d in dr], [("ui/a/", 2)])
        self.assertAlmostEqual(dr[0][1], 1.0, delta=0.01)

    def test_peer_rate_for_the_methodology(self):
        # A directory left under the minimum without the person falls back to its parent, then to
        # everyone's, however few.
        cells = lambda x: [list(x) for _ in R.BIN_LABELS]
        small = {"": cells([30, 3000, 30]), "ui/": cells([100, 5000, 150])}
        mine = lambda n: {"ui/": cells([n, 1000, 50])}
        self.assertEqual(R.MIN_RATE_CLS, 50)
        self.assertEqual(R.peer_rate(small, None, "ui/x/", 0), 3.0)
        self.assertEqual(R.peer_rate(small, mine(20), "ui/x/", 0), 2.5)
        self.assertEqual(R.peer_rate(small, mine(60), "ui/x/", 0), 1.0)

    def test_dir_table(self):
        # Lines and threads split by lines; small directories pooled per level, with how many.
        rows = [R.Row(1, 0, 100, 0, 0, "o", 3, [("a/b/c/", 0.75, 2, 3), ("a/", 0.25, 1, 2)], "a/b/c/")] * 150
        rows += [R.Row(1, 0, 10, 0, 0, "o", 1, [("a/x/", 1.0, 1, 1)], "a/x/")] * 5
        old = R.MIN_DIR_CLS
        R.MIN_DIR_CLS = 100
        try:
            t = R.dir_table(rows)
        finally:
            R.MIN_DIR_CLS = old
        self.assertEqual(t, [["a/", 0, 15050, 755, 455], ["a/", 1, 3750, 300, 150],
                             ["a/b/", 0, 11250, 450, 300], ["a/b/c/", 0, 11250, 450, 300],
                             ["a/", 2, 50, 5, 5, 1]])

    def test_quantiles(self):
        q = R.quantiles(range(21))
        self.assertEqual(q, [float(i) for i in range(21)])
        self.assertEqual(R.quantiles([5]), [5] * 21)
        self.assertIsNone(R.quantiles([]))

    def test_person_file(self):
        # Three CLs: the first in two directories with two approvers, the second wholly in one
        # directory with none, the third in a later half-year. Units [directory, fraction of lines,
        # addressed threads, threads]; each thread's root and the unit it counts in.
        def cl(n, day, prior, units, ulines, revs=(), roots=(), rdir=(), acov=True):
            return R.Row("p", 86400 * day, sum(ulines), prior, R.xbin(prior), "x.com", sum(u[2] for u in units),
                         units, units[0][0], revs, n=n, ulines=ulines, acov=acov, roots=roots, rdir=rdir)
        c1 = cl(1007, 20000, 0, (("a/b/c/", 0.75, 1, 3), ("a/", 0.25, 1, 1)), (9, 3), ("b@x.com", "a@x.com"),
                ("r2", "r1", "r3", "r4"), (0, 0, 0, 1))
        c2 = cl(1010, 20003, 8, (("a/", 1.0, 1, 1),), (5,), roots=("r5",), rdir=(0,))
        c3 = cl(1020, 20300, 9, (("a/", 1.0, 0, 0),), (4,), ("a@x.com",))
        # An unlabelled CL counts for when a bin was reached, not in the cells or the days.
        c4 = cl(1030, 20400, 300, (("a/", 1.0, 0, 1),), (7,), roots=("r6",), rdir=(0,), acov=False)
        doc = R.person_doc([c1, c2, c3, c4], 86400 * 19000, "x.com")
        self.assertEqual(doc["reached"][6], [20400, False])
        self.assertEqual((doc["v"], doc["first"], doc["first_day"], doc["org"]), (8, "2022-01", 19000, "x.com"))
        # The first bin on the first commit; the second (9–16) when 1010 landed, exactly (its 9th commit).
        self.assertEqual(doc["reached"][:3], [[19000, True], [20003, True], None])
        self.assertEqual(doc["days"], [20000, 20300])
        self.assertEqual(sorted(doc["halves"]), ["2024H2", "2025H2"])
        h = doc["halves"]["2024H2"]
        self.assertEqual(h["dirs"], ["a/", "a/b/c/"])
        self.assertEqual(h["revs"], ["a@x.com", "b@x.com"])
        # [bin, directory, approvers, CLs in thousandths, lines, threads, addressed]: 1007 is 3/4 in
        # a/b/c/ and 1/4 in a/.
        self.assertEqual(h["cells"], [[0, 0, [0, 1], 250, 3, 1, 1], [0, 1, [0, 1], 750, 9, 3, 1],
                                      [1, 0, [], 1000, 5, 1, 1]])
        self.assertEqual(doc["halves"]["2025H2"]["cells"], [[1, 0, [0], 1000, 4, 0, 0]])
        # The CLs behind it, for cosh.review_threads.
        dirs = {}
        ix = R.cl_index([c1, c2, c3], dirs)
        self.assertEqual(ix["2024H2"][0], [1007, ["b@x.com", "a@x.com"], {"r2": 0, "r1": 0, "r3": 0, "r4": 1}])
        self.assertEqual(ix["2025H2"], [[1020, ["a@x.com"], {}]])
        self.assertEqual(list(dirs), ["a/b/c/", "a/"])
        # Thousandths always add up to one CL.
        self.assertEqual(R.milli_fracs([1, 1, 1]), [334, 333, 333])
        self.assertEqual(sum(R.milli_fracs([7, 0, 13, 2])), 1000)
        self.assertEqual(R.milli_fracs([0, 0]), [500, 500])
        # The page puts a file's threads in its directory when that is a unit, else the main one.
        self.assertEqual(R.page_dir("a/b/c/d/y.cc", {"a/b/c/": 1}, "x/"), "a/b/c/")
        self.assertEqual(R.page_dir("/COMMIT_MSG", {"a/": 1}, "x/"), "x/")

    def test_iter_threads_multiple_active_classifiers(self):
        H = "chromium-review.googlesource.com"
        with tempfile.TemporaryDirectory() as d:
            dpath = os.path.join(d, "reviews.sqlite")
            ddb = sqlite3.connect(dpath)
            ddb.executescript("""
                CREATE TABLE comments (host TEXT, change_number INTEGER, comment_id TEXT, path TEXT);
                CREATE TABLE threads (host TEXT, change_number INTEGER, root_uuid TEXT,
                  root_account INTEGER, last_owner_reply_at TEXT, regex_addressed INTEGER, input_hash INTEGER);
            """)
            ddb.executemany("INSERT INTO comments VALUES (?,?,?,?)", [
                (H, 10, "r1", "a.cc"), (H, 11, "r2", "a.cc"), (H, 12, "r3", "a.cc"),
                (H, 13, "r4", "a.cc"), (H, 14, "r5", "a.cc"),
            ])
            ddb.executemany("INSERT INTO threads VALUES (?,?,?,?,?,?,?)", [
                (H, 10, "r1", 2, "2026-12-01 00:00:00", 0, 101),  # only older active classifier (1)
                (H, 11, "r2", 2, "2026-12-08 00:00:00", 0, 102),  # only newer active classifier (2)
                (H, 12, "r3", 2, "2026-12-08 00:00:00", 0, 103),  # both active classifiers; newer (2) wins
                (H, 13, "r4", 2, "2026-12-08 00:00:00", 0, 104),  # only inactive classifier (3)
                (H, 14, "r5", 2, "2026-12-08 00:00:00", 0, 105),  # stale input_hash
            ])
            ddb.commit()
            ddb.close()

            lpath = classify.labels_path(d)
            ldb = classify.open_labels(d)
            ldb.executemany(
                "INSERT INTO classifiers(classifier_id, model, definition_version, prompt_sha256, created_at) "
                "VALUES (?,?,?,?,?)", [
                    (1, "claude-haiku-5-5", classify.DEF_VERSION, classify.PROMPT_SHA, "2026-11-01"),
                    (2, "gemini-4-hydrogen-low", classify.DEF_VERSION, classify.PROMPT_SHA, "2026-12-14"),
                    (3, "other-model", classify.DEF_VERSION, "different-prompt-sha", "2026-12-14"),
                ])
            ldb.executemany(
                "INSERT INTO labels(change_number, root_uuid, classifier_id, input_hash, addressed, run_id) "
                "VALUES (?,?,?,?,?,?)", [
                    (10, "r1", 1, 101, 1, 1),
                    (11, "r2", 2, 102, 0, 2),
                    (12, "r3", 1, 103, 0, 1),
                    (12, "r3", 2, 103, 1, 2),
                    (13, "r4", 3, 104, 1, 3),
                    (14, "r5", 1, 999, 1, 1),
                ])
            ldb.commit()
            ldb.close()

            ro_ddb = sqlite3.connect(f"file:{dpath}?mode=ro", uri=True)
            try:
                got = {(n, root): label for n, root, *_rest, label in R.iter_threads(ro_ddb, lpath)}
                # Calling twice confirms `lab` was cleanly detached.
                got2 = {(n, root): label for n, root, *_rest, label in R.iter_threads(ro_ddb, lpath)}
            finally:
                ro_ddb.close()
            self.assertEqual(got, {(10, "r1"): 1, (11, "r2"): 0, (12, "r3"): 1, (13, "r4"): None, (14, "r5"): None})
            self.assertEqual(got2, got)

    def test_rate_model_empty_rows_exits_clearly(self):
        with self.assertRaises(SystemExit) as cm:
            R.rate_model([])
        self.assertIn("cosh classify", str(cm.exception))

if __name__ == "__main__":
    unittest.main()
