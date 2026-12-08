"""config/approved.json bounds what the fetchers may request."""
import datetime
import unittest

from cosh import approved


def next_week(week):
    """The ISO week after `week` ("2026-W49" -> "2026-W50")."""
    y, w = week.split("-W")
    d = datetime.date.fromisocalendar(int(y), int(w), 1) + datetime.timedelta(7)
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


class ApprovedTest(unittest.TestCase):
    def test_gerrit_weeks(self):
        r = approved.load()["gerrit_weeks"]
        approved.check_weeks([r["from"], r["to"], "2024-W01"])
        with self.assertRaises(approved.NotApproved):
            approved.check_weeks([next_week(r["to"])])
        with self.assertRaises(approved.NotApproved):
            approved.check_weeks(["2017-W26"])

    def test_patchsets(self):
        r = approved.load()["patchsets"]
        self.assertEqual(approved.patchsets_range(), (r["since"], r["until"]))
        self.assertEqual(approved.patchsets_range("2025-01-01"), ("2025-01-01", r["until"]))
        with self.assertRaises(approved.NotApproved):
            approved.patchsets_range("2020-01-01")


if __name__ == "__main__":
    unittest.main()
