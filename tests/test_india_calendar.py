import datetime as dt
import json
import unittest

import india_support
from india_market.clock import parse_ist
from india_market.errors import CalendarError, InstrumentError, UnknownInstrument
from india_market.instruments import InstrumentMaster
from india_market.nse_calendar import DEFAULT_CALENDAR_PATH, NSECalendar

CAL = india_support.test_calendar()
d = dt.date


def state(text):
    return CAL.market_state(parse_ist(text))


class Sessions(unittest.TestCase):
    def test_weekday_regular_session(self):
        s = CAL.session(d(2030, 3, 5))  # Tuesday
        self.assertEqual((s.kind, s.open.strftime("%H:%M"), s.close.strftime("%H:%M")), ("regular", "09:15", "15:30"))

    def test_weekend_and_holiday_are_closed(self):
        self.assertIsNone(CAL.session(d(2030, 3, 9)))   # Saturday
        self.assertIsNone(CAL.session(d(2030, 3, 10)))  # Sunday
        self.assertIsNone(CAL.session(d(2030, 3, 4)))   # holiday Monday
        self.assertIn("holiday", CAL.closed_reason(d(2030, 3, 4)))
        self.assertEqual(CAL.closed_reason(d(2030, 3, 9)), "weekend")

    def test_special_session_on_a_saturday_and_sunday(self):
        sat = CAL.session(d(2030, 3, 2))
        self.assertEqual((sat.kind, sat.open.strftime("%H:%M"), sat.close.strftime("%H:%M")), ("special", "10:00", "11:00"))
        sun = CAL.session(d(2030, 11, 3))
        self.assertEqual(sun.open.strftime("%H:%M"), "18:15")

    def test_special_session_overrides_a_holiday(self):
        s = CAL.session(d(2030, 11, 4))
        self.assertIsNotNone(s)
        self.assertEqual(s.kind, "special")
        self.assertIsNone(CAL.closed_reason(d(2030, 11, 4)))

    def test_trading_days_skip_closed_dates_and_include_special(self):
        days = CAL.trading_days(d(2030, 3, 1), d(2030, 3, 6))
        self.assertEqual(days, [d(2030, 3, 1), d(2030, 3, 2), d(2030, 3, 5), d(2030, 3, 6)])

    def test_trading_days_refuses_uncovered_dates(self):
        with self.assertRaises(CalendarError):
            CAL.trading_days(d(2029, 12, 28), d(2030, 1, 3))


class MarketState(unittest.TestCase):
    def test_boundaries(self):
        self.assertEqual(state("2030-03-05 08:59")["state"], "before_open")
        self.assertEqual(state("2030-03-05 09:07")["state"], "pre_open")  # order entry window, no matching yet
        self.assertEqual(state("2030-03-05 09:00")["state"], "pre_open")
        self.assertEqual(state("2030-03-05 09:14:59")["state"], "pre_open")
        self.assertEqual(state("2030-03-05 09:15")["state"], "open")
        self.assertEqual(state("2030-03-05 15:29:59")["state"], "open")
        self.assertEqual(state("2030-03-05 15:30")["state"], "after_close")

    def test_special_session_hours_not_regular_hours(self):
        self.assertEqual(state("2030-03-02 10:30")["state"], "open")
        self.assertEqual(state("2030-03-02 09:30")["state"], "before_open")
        self.assertEqual(state("2030-03-02 11:00")["state"], "after_close")

    def test_closed_days(self):
        self.assertEqual(state("2030-03-04 10:00")["state"], "closed")
        self.assertEqual(state("2030-03-09 10:00")["state"], "closed")

    def test_unknown_outside_coverage_is_never_guessed_open(self):
        st = state("2031-01-02 10:00")  # a Thursday, but nobody confirmed 2031
        self.assertEqual(st["state"], "unknown_calendar")
        self.assertFalse(st["calendar_known"])

    def test_utc_input_is_converted(self):
        st = CAL.market_state(parse_ist("2030-03-05 04:45Z"))  # 10:15 IST
        self.assertEqual((st["state"], st["time"]), ("open", "10:15:00"))

    def test_next_session(self):
        n = CAL.next_session(parse_ist("2030-03-01 16:00"))  # Friday after close
        self.assertEqual((n.date, n.kind), (d(2030, 3, 2), "special"))
        n = CAL.next_session(parse_ist("2030-03-02 12:00"))  # after Saturday's special session
        self.assertEqual(n.date, d(2030, 3, 5))              # skips Sunday and holiday Monday
        self.assertEqual(CAL.next_session(parse_ist("2030-03-05 08:00")).date, d(2030, 3, 5))
        self.assertIsNone(CAL.next_session(parse_ist("2030-12-31 16:00")))  # runs out of confirmed data


class Loading(unittest.TestCase):
    def good(self):
        with open(india_support.fixture("calendar-test.json"), encoding="utf-8") as fh:
            return json.load(fh)

    def test_shipped_calendar_loads_and_is_honestly_partial(self):
        c = NSECalendar.from_file(DEFAULT_CALENDAR_PATH)
        self.assertEqual(c.market_state(parse_ist("2026-12-17 10:15"))["state"], "open")      # Thursday
        self.assertEqual(c.market_state(parse_ist("2026-12-25 10:15"))["state"], "closed")    # Christmas
        self.assertEqual(c.market_state(parse_ist("2026-11-24 10:15"))["state"], "closed")
        self.assertEqual(c.market_state(parse_ist("2028-01-03 10:15"))["state"], "unknown_calendar")
        self.assertEqual(c.market_state(parse_ist("2026-11-10 10:15"))["state"], "unknown_calendar")
        self.assertIsNone(c.session(d(2026, 11, 8)))   # the Muhurat claim was removed: it was outside coverage
        self.assertEqual(c.market_state(parse_ist("2026-11-08 14:30"))["state"], "unknown_calendar")

    def test_bad_files_are_rejected(self):
        for mutate in (lambda x: x.update(schema=2), lambda x: x.update(exchange="BSE"),
                       lambda x: x["regular_session"].update(open="16:00"),
                       lambda x: x["holidays"].update({"not-a-date": "x"}),
                       lambda x: x["coverage"][0].update({"to": "2029-01-01"}),
                       lambda x: x["special_sessions"].append(x["special_sessions"][0]),
                       lambda x: x["special_sessions"][0].update(open="12:00"),
                       lambda x: x["holidays"].update({"2031-01-01": "outside coverage"}),
                       lambda x: x["special_sessions"].append({"date": "2031-01-04", "open": "10:00",
                                                               "close": "11:00", "name": "outside coverage"})):
            data = self.good()
            mutate(data)
            with self.assertRaises(CalendarError):
                NSECalendar.from_dict(data)

    def test_missing_file(self):
        with self.assertRaises(CalendarError):
            NSECalendar.from_file("/nonexistent/calendar.json")


class Instruments(unittest.TestCase):
    M = india_support.test_master()

    def test_lookup_and_tick(self):
        self.assertEqual(str(self.M.get("RELIANCE").tick_size), "0.05")
        self.assertEqual(str(self.M.get("PENNYONE").tick_size), "0.01")
        self.assertEqual(self.M.get("M&M").symbol, "M&M")

    def test_unknown_instrument_is_an_error_not_a_guess(self):
        with self.assertRaises(UnknownInstrument):
            self.M.get("NOSUCHCO")

    def test_tradability_rules(self):
        self.assertTrue(self.M.get("RELIANCE").paper_tradable()[0])
        ok, why = self.M.get("TESTBE").paper_tradable()
        self.assertFalse(ok)
        self.assertIn("BE", why)
        ok, why = self.M.get("TESTASM").paper_tradable()
        self.assertFalse(ok)
        self.assertIn("ASM-2", why)

    def test_sample_master_is_flagged_as_sample(self):
        sample = InstrumentMaster.from_file()
        self.assertTrue(sample.sample)
        self.assertIn("RELIANCE", sample.codes())

    def test_bad_master_rows_rejected(self):
        for row in ({"symbol": "X", "tick_size": "0.001", "series": "EQ"}, {"symbol": "X"}, {"tick_size": "0.05"},
                    {"symbol": "NIFTY24DECFUT", "tick_size": "0.05", "series": "EQ"}):
            with self.assertRaises(InstrumentError):
                InstrumentMaster.from_dict({"schema": 1, "instruments": [row]})


if __name__ == "__main__":
    unittest.main()
