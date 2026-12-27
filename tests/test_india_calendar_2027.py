"""The shipped 2027 NSE Capital Market calendar (circular NSE/CMTR/78111, 22 Dec 2026).

The expected dates are typed out here on purpose, separately from the data file.
"""
import datetime as dt
import json
import unittest

import india_support  # noqa: F401  (puts the project on sys.path)
from india_market.clock import parse_ist
from india_market.errors import CalendarError
from india_market.nse_calendar import DEFAULT_CALENDAR_PATH, NSECalendar

d = dt.date
URL = "https://nsearchives.nseindia.com/content/circulars/CMTR78111.pdf"

WEEKDAY = {d(2027, 1, 26): "Republic Day", d(2027, 3, 10): "Id-Ul-Fitr", d(2027, 3, 22): "Holi",
           d(2027, 3, 26): "Good Friday", d(2027, 4, 14): "Ambedkar Jayanti", d(2027, 4, 15): "Ram Navami",
           d(2027, 4, 19): "Mahavir Jayanti", d(2027, 5, 17): "Bakri Id", d(2027, 6, 16): "Muharram",
           d(2027, 10, 29): "Diwali Laxmi Pujan"}
WEEKEND = [d(2027, 3, 6), d(2027, 5, 1), d(2027, 8, 15), d(2027, 9, 4), d(2027, 10, 2),
           d(2027, 10, 9), d(2027, 10, 30), d(2027, 11, 14), d(2027, 12, 25)]
MUHURAT = d(2027, 10, 29)


def every_day(year):
    day = d(year, 1, 1)
    while day.year == year:
        yield day
        day += dt.timedelta(days=1)


class Shipped2027(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cal = NSECalendar.from_file(DEFAULT_CALENDAR_PATH)
        with open(DEFAULT_CALENDAR_PATH, encoding="utf-8") as fh:
            cls.data = json.load(fh)

    def state(self, text):
        return self.cal.market_state(parse_ist(text))

    def test_weekday_holidays_are_exactly_the_circulars_list(self):
        self.assertEqual({x for x in self.cal.holidays if x.year == 2027}, set(WEEKDAY))
        for day, name in WEEKDAY.items():
            with self.subTest(day=day):
                self.assertLess(day.weekday(), 5)
                self.assertIn(name, self.cal.holiday_name(day))
                self.assertIsNone(self.cal.session(day))
                st = self.state("%s 10:15" % day)
                self.assertEqual(st["state"], "closed")
                self.assertIn("market holiday", st["reason"])

    def test_weekend_holidays_are_metadata_only(self):
        listed = sorted(d.fromisoformat(k) for k in self.data["weekend_holidays"])
        self.assertEqual(listed, WEEKEND)
        for day in WEEKEND:
            with self.subTest(day=day):
                self.assertGreaterEqual(day.weekday(), 5)
                self.assertNotIn(day, self.cal.holidays)
                self.assertEqual(self.cal.closed_reason(day), "weekend")

    def test_every_other_weekday_has_a_regular_session(self):
        for day in every_day(2027):
            sess = self.cal.session(day)
            with self.subTest(day=day):
                self.assertTrue(self.cal.is_covered(day))
                if day.weekday() >= 5 or day in WEEKDAY:
                    self.assertIsNone(sess)
                else:
                    self.assertEqual((sess.kind, sess.open, sess.close), ("regular", dt.time(9, 15), dt.time(15, 30)))

    def test_trading_day_count(self):
        # 261 weekdays in 2027, less 10 weekday holidays
        self.assertEqual(len(self.cal.trading_days(d(2027, 1, 1), d(2027, 12, 31))), 251)

    def test_year_boundaries(self):
        for day in ("2026-12-31", "2027-01-01", "2027-12-31"):
            self.assertEqual(self.state(day + " 10:15")["state"], "open", day)
        self.assertEqual(self.cal.next_session(parse_ist("2026-12-31 16:00")).date, d(2027, 1, 1))
        self.assertIsNone(self.cal.next_session(parse_ist("2027-12-31 16:00")))

    def test_muhurat_date_is_marked_and_no_timings_are_invented(self):
        entry = self.data["muhurat_trading"][MUHURAT.isoformat()]
        self.assertEqual(entry["status"], "timings-not-notified")
        self.assertNotIn("open", entry)
        self.assertNotIn("close", entry)
        self.assertNotIn(MUHURAT, self.cal.special)
        self.assertIn("Muhurat", self.cal.closed_reason(MUHURAT))
        for tm in ("09:00", "10:15", "14:00", "18:15", "19:00", "23:59"):
            st = self.state("%s %s" % (MUHURAT, tm))
            self.assertEqual((st["state"], st["session"]), ("closed", None), tm)

    def test_unknown_dates_still_fail_closed(self):
        for day in ("2025-12-31", "2026-11-17", "2028-01-01", "2028-01-03", "2028-10-29"):
            st = self.state(day + " 10:15")
            self.assertEqual((st["state"], st["calendar_known"], st["session"]), ("unknown_calendar", False, None), day)
        with self.assertRaises(CalendarError):
            self.cal.trading_days(d(2027, 12, 31), d(2028, 1, 1))

    def test_provenance_is_recorded(self):
        [entry] = [c for c in self.data["coverage"] if c["from"] == "2027-01-01"]
        self.assertEqual((entry["to"], entry["circular_number"], entry["publication_date"], entry["source_url"],
                          entry["segment"]),
                         ("2027-12-31", "NSE/CMTR/78111", "2026-12-22", URL, "Capital Market"))
        self.assertIn("has not been visually checked", entry["verification_status"])


class Shipped2026Unchanged(unittest.TestCase):
    def test_2026_coverage_holidays_and_sessions(self):
        cal = NSECalendar.from_file(DEFAULT_CALENDAR_PATH)
        self.assertEqual({k: v for k, v in cal.holidays.items() if k.year == 2026},
                         {d(2026, 11, 24): "Guru Nanak Jayanti", d(2026, 12, 25): "Christmas"})
        self.assertEqual([(a, b, i["confidence"]) for a, b, i in cal.coverage if a.year == 2026],
                         [(d(2026, 11, 18), d(2026, 12, 31), "secondary-source")])
        for day in every_day(2026):
            covered = day >= d(2026, 11, 18)
            self.assertEqual(cal.is_covered(day), covered, day)
        self.assertEqual(cal.special, {})


if __name__ == "__main__":
    unittest.main()
