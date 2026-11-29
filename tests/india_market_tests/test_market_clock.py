import datetime
import unittest

from india_market.market_clock import IST, market_status, to_ist


class IndiaMarketClockTests(unittest.TestCase):

    def setUp(self):
        self.monday = datetime.datetime(
            2026, 11, 30, 10, 0, tzinfo=IST
        )

    def test_nse_open_with_verified_calendar(self):
        result = market_status("NSE", self.monday, holidays=[])
        self.assertTrue(result["is_open"])
        self.assertTrue(result["paper_only"])

    def test_bse_open_with_verified_calendar(self):
        result = market_status("BSE", self.monday, holidays=[])
        self.assertTrue(result["is_open"])

    def test_missing_calendar_fails_closed(self):
        result = market_status("NSE", self.monday)
        self.assertFalse(result["is_open"])
        self.assertFalse(result["calendar_loaded"])

    def test_holiday_blocks_market(self):
        result = market_status(
            "NSE", self.monday, holidays=["2026-11-30"]
        )
        self.assertFalse(result["is_open"])
        self.assertEqual(result["reason"], "exchange holiday")

    def test_weekend_is_closed(self):
        saturday = datetime.datetime(2026, 11, 28, 10, 0, tzinfo=IST)
        result = market_status("NSE", saturday, holidays=[])
        self.assertFalse(result["is_open"])
        self.assertEqual(result["reason"], "weekend")

    def test_before_market_open(self):
        before = self.monday.replace(hour=9, minute=14)
        result = market_status("NSE", before, holidays=[])
        self.assertFalse(result["is_open"])

    def test_at_market_open(self):
        opening = self.monday.replace(hour=9, minute=15)
        result = market_status("NSE", opening, holidays=[])
        self.assertTrue(result["is_open"])

    def test_at_market_close(self):
        closing = self.monday.replace(hour=15, minute=30)
        result = market_status("NSE", closing, holidays=[])
        self.assertFalse(result["is_open"])

    def test_naive_datetime_is_treated_as_ist(self):
        naive = datetime.datetime(2026, 11, 30, 9, 15)
        result = to_ist(naive)
        self.assertEqual(result.hour, 9)
        self.assertEqual(result.minute, 15)
        self.assertEqual(result.utcoffset(), datetime.timedelta(hours=5, minutes=30))

    def test_invalid_exchange_is_rejected(self):
        with self.assertRaises(ValueError):
            market_status("NYSE", self.monday, holidays=[])


if __name__ == "__main__":
    unittest.main()
