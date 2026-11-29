import datetime
import unittest

from india_market.market_clock import IST, market_status_from_calendar


class CalendarLoaderTests(unittest.TestCase):

    def test_nse_normal_day_opens(self):
        now = datetime.datetime(2026, 11, 30, 10, 0, tzinfo=IST)
        result = market_status_from_calendar("NSE", now)
        self.assertTrue(result["is_open"])
        self.assertTrue(result["calendar_loaded"])

    def test_bse_normal_day_opens(self):
        now = datetime.datetime(2026, 11, 30, 10, 0, tzinfo=IST)
        result = market_status_from_calendar("BSE", now)
        self.assertTrue(result["is_open"])

    def test_nse_january_15_holiday(self):
        now = datetime.datetime(2026, 1, 15, 10, 0, tzinfo=IST)
        result = market_status_from_calendar("NSE", now)
        self.assertFalse(result["is_open"])
        self.assertEqual(result["reason"], "exchange holiday")

    def test_bse_january_15_holiday(self):
        now = datetime.datetime(2026, 1, 15, 10, 0, tzinfo=IST)
        result = market_status_from_calendar("BSE", now)
        self.assertFalse(result["is_open"])

    def test_christmas_holiday(self):
        now = datetime.datetime(2026, 12, 25, 10, 0, tzinfo=IST)
        result = market_status_from_calendar("NSE", now)
        self.assertFalse(result["is_open"])
        self.assertEqual(result["reason"], "exchange holiday")

    def test_weekend_closed(self):
        now = datetime.datetime(2026, 11, 28, 10, 0, tzinfo=IST)
        result = market_status_from_calendar("NSE", now)
        self.assertFalse(result["is_open"])
        self.assertEqual(result["reason"], "weekend")

    def test_missing_2027_calendar_fails_closed(self):
        now = datetime.datetime(2027, 1, 4, 10, 0, tzinfo=IST)
        result = market_status_from_calendar("NSE", now)
        self.assertFalse(result["is_open"])
        self.assertFalse(result["calendar_loaded"])
        self.assertIn("calendar_error", result)


if __name__ == "__main__":
    unittest.main()
