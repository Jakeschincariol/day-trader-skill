import datetime
import os
import re
import unittest

from _load import load, ROOT

COPIES = [("trader-alerts", "alerts"), ("trader-entry", "entry"), ("trader-exit", "exit"),
          ("trader-risk", "check"), ("trader-scanner", "scan"), ("trader-timemachine", "timemachine")]
mods = {name: load(folder, name) for folder, name in COPIES}
check = mods["check"]

# The calendars NYSE actually published for 2022 to 2025 (past years, every weekday layout), written out
# by hand so the rule code is not graded against itself. 2026 and 2027 are the lists read from
# https://www.nyse.com/markets/hours-calendars on 2026-10-13. Years after that are derived by rule.
HOLIDAYS = {
    2022: ["01-17", "02-21", "04-15", "05-30", "06-20", "07-04", "09-05", "11-24", "12-26"],
    2023: ["01-02", "01-16", "02-20", "04-07", "05-29", "06-19", "07-04", "09-04", "11-23", "12-25"],
    2024: ["01-01", "01-15", "02-19", "03-29", "05-27", "06-19", "07-04", "09-02", "11-28", "12-25"],
    2025: ["01-01", "01-09", "01-20", "02-17", "04-18", "05-26", "06-19", "07-04", "09-01", "11-27", "12-25"],
    2026: ["01-01", "01-19", "02-16", "04-03", "05-25", "06-19", "07-03", "09-07", "11-26", "12-25"],
    2027: ["01-01", "01-18", "02-15", "03-26", "05-31", "06-18", "07-05", "09-06", "11-25", "12-24"],
}
EARLY = {
    2022: ["11-25"],
    2023: ["07-03", "11-24"],
    2024: ["07-03", "11-29", "12-24"],
    2025: ["07-03", "11-28", "12-24"],
    2026: ["11-27", "12-24"],
    2027: ["11-26"],
}


def dates(year, md):
    return ["%d-%s" % (year, d) for d in md]


class RuleCalendar(unittest.TestCase):
    def test_rules_reproduce_the_published_calendars(self):
        for name, mod in mods.items():
            for year, md in HOLIDAYS.items():
                got = sorted(d for d in mod.NYSE_HOLIDAYS if d.startswith(str(year)))
                self.assertEqual(got, dates(year, md), "%s %d holidays" % (name, year))
            for year, md in EARLY.items():
                got = sorted(d for d in mod.NYSE_EARLY_CLOSE if d.startswith(str(year)))
                self.assertEqual(got, dates(year, md), "%s %d early closes" % (name, year))

    def test_known_holiday_names_keep_their_wording(self):
        h = mods["alerts"].NYSE_HOLIDAYS
        self.assertEqual(h["2026-07-03"], "Independence Day (observed)")
        self.assertEqual(h["2027-06-18"], "Juneteenth National Independence Day (observed)")
        self.assertEqual(h["2027-12-24"], "Christmas Day (observed)")
        self.assertEqual(h["2026-11-26"], "Thanksgiving Day")

    def test_new_years_day_on_a_saturday_is_not_moved(self):
        for name, mod in mods.items():
            self.assertNotIn("2027-12-31", mod.NYSE_HOLIDAYS, name)
            self.assertNotIn("2021-12-31", mod.NYSE_HOLIDAYS, name)
            self.assertNotIn("2028-01-01", mod.NYSE_HOLIDAYS, name)

    def test_2028_is_covered_so_the_old_failure_is_gone(self):
        for name, mod in mods.items():
            h = mod.NYSE_HOLIDAYS
            for d in ("2028-01-17", "2028-02-21", "2028-04-14", "2028-05-29", "2028-07-04", "2028-11-23"):
                self.assertIn(d, h, "%s %s" % (name, d))
            self.assertIn("2028-07-03", mod.NYSE_EARLY_CLOSE)
            self.assertIn("2028-11-24", mod.NYSE_EARLY_CLOSE)
            if hasattr(mod, "trading_day"):
                self.assertFalse(mod.trading_day(datetime.date(2028, 1, 17))[0], name)

    def test_no_holiday_falls_on_a_weekend(self):
        for name, mod in mods.items():
            for d in list(mod.NYSE_HOLIDAYS) + list(mod.NYSE_EARLY_CLOSE):
                self.assertLess(datetime.date.fromisoformat(d).weekday(), 5, "%s %s" % (name, d))

    def test_easter(self):
        e = check._easter
        self.assertEqual(e(2026), datetime.date(2026, 4, 5))
        self.assertEqual(e(2027), datetime.date(2027, 3, 28))
        self.assertEqual(e(2028), datetime.date(2028, 4, 16))


class CopiesStayIdentical(unittest.TestCase):
    def test_every_script_carries_the_canonical_block(self):
        with open(os.path.join(ROOT, "tools", "calendar_block.py"), encoding="utf-8") as fh:
            block = fh.read()
        for folder, name in COPIES:
            path = os.path.join(ROOT, folder, name + ".py")
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            m = re.search(r"^# >>> nyse-calendar.*?^# <<< nyse-calendar\n", src, re.S | re.M)
            self.assertIsNotNone(m, path)
            self.assertEqual(m.group(0), block, "%s drifted: run python3 tools/sync_calendar.py" % path)

    def test_the_fingerprint_is_the_same_function_in_risk_and_broker(self):
        ticket = load("trader-broker", "ticket")
        self.assertEqual(ticket.ALPACA_FIELDS, check.ALPACA_FIELDS)
        order = {"symbol": "TSLA", "side": "buy", "qty": "8", "type": "market", "time_in_force": "day",
                 "order_class": "bracket", "take_profit_limit_price": "370.04", "stop_loss_stop_price": "358.32"}
        self.assertEqual(ticket.fingerprint(order), check.fingerprint(order))


class RiskGateOnClosedDays(unittest.TestCase):
    NO_WINDOW = {"no_entries_before": None, "no_entries_after": None}

    def reasons(self, when, cfg=None):
        return check.window_check(when, cfg if cfg is not None else self.NO_WINDOW)[0]

    def test_holiday_blocks_even_with_the_entry_window_off(self):
        r = self.reasons(datetime.datetime(2026, 11, 26, 10, 15))
        self.assertTrue(r and "NYSE holiday: Thanksgiving Day" in r[0], r)
        r = self.reasons(datetime.datetime(2028, 1, 17, 10, 15))
        self.assertTrue(r and "NYSE holiday" in r[0], r)

    def test_weekend_and_after_hours_block_with_the_window_off(self):
        self.assertTrue(self.reasons(datetime.datetime(2026, 10, 17, 10, 15)))
        self.assertTrue(self.reasons(datetime.datetime(2026, 10, 19, 17, 0)))
        self.assertEqual(self.reasons(datetime.datetime(2026, 10, 19, 10, 15)), [])

    def test_an_open_day_with_the_window_on_still_passes(self):
        cfg = {"no_entries_before": "09:45", "no_entries_after": "15:30"}
        self.assertEqual(self.reasons(datetime.datetime(2026, 10, 19, 10, 15), cfg), [])
        self.assertTrue(self.reasons(datetime.datetime(2026, 10, 19, 15, 45), cfg))

    def test_a_year_outside_the_calendar_fails_closed(self):
        for cfg in (self.NO_WINDOW, {"no_entries_before": "09:45", "no_entries_after": "15:30"}):
            r = self.reasons(datetime.datetime(2031, 3, 3, 10, 15), cfg)
            self.assertTrue(r and "cannot tell whether the market is open" in r[0], r)


if __name__ == "__main__":
    unittest.main()
