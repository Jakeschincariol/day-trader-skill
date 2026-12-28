import importlib.util
import os
import unittest
from datetime import datetime, timedelta, timezone

from _load import ROOT


SPEC = importlib.util.spec_from_file_location(
    "fetch_tadawul", os.path.join(ROOT, "fetch_tadawul.py"))
fetch_tadawul = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fetch_tadawul)


AST = timezone(timedelta(hours=3))


def chart_payload(meta):
    return {"chart": {"result": [{"meta": meta}], "error": None}}


def orb_data(day="2026-12-28"):
    starts = [(10, 0), (10, 5), (10, 10), (10, 15)]
    timestamps = [
        int(datetime.strptime(day, "%Y-%m-%d").replace(
            hour=hour, minute=minute, tzinfo=AST).timestamp())
        for hour, minute in starts
    ]
    bars = [(12.00, 11.79, 11.95), (12.05, 11.90, 12.02),
            (12.10, 11.95, 12.05), (12.25, 12.05, 12.20)]
    return {"timestamp": timestamps, "indicators": {"quote": [{
        "high": [bar[0] for bar in bars],
        "low": [bar[1] for bar in bars],
        "close": [bar[2] for bar in bars],
    }]}}


class Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class TadawulQuotes(unittest.TestCase):
    def test_watchlist_has_23_unique_yahoo_symbols(self):
        stocks = fetch_tadawul.load_watchlist()
        self.assertEqual(len(stocks), 23)
        self.assertEqual(len(set(s["symbol"] for s in stocks)), 23)
        self.assertTrue(all(s["yahoo_symbol"].endswith(".SR") for s in stocks))

    def test_quote_requires_sar_price_and_exchange_timestamp(self):
        meta = {
            "regularMarketPrice": 13.82,
            "regularMarketTime": 1798452000,
            "currency": "SAR",
            "chartPreviousClose": 13.7,
            "regularMarketVolume": 12345,
        }
        calls = []

        def get(url, **kwargs):
            calls.append((url, kwargs))
            return Response(chart_payload(meta))

        quote = fetch_tadawul.fetch_yahoo_quote("4020.SR", "4020", "Saudi Real Estate", get=get)
        self.assertEqual(quote["price"], 13.82)
        self.assertEqual(quote["currency"], "SAR")
        self.assertTrue(quote["quote_time_utc"].endswith("Z"))
        self.assertEqual(calls[0][0], "https://query1.finance.yahoo.com/v8/finance/chart/4020.SR")
        self.assertEqual(calls[0][1]["params"], {"range": "1d", "interval": "5m"})
        self.assertEqual(quote["exit_plan"]["status"], "unavailable")

    def test_quote_rejects_non_sar_and_missing_timestamp(self):
        def get_usd(url, **kwargs):
            return Response(chart_payload({
                "regularMarketPrice": 10, "regularMarketTime": 1798452000, "currency": "USD"}))

        with self.assertRaisesRegex(ValueError, "expected SAR"):
            fetch_tadawul.fetch_yahoo_quote("4020.SR", "4020", "Company", get=get_usd)

        def get_no_time(url, **kwargs):
            return Response(chart_payload({"regularMarketPrice": 10, "currency": "SAR"}))

        with self.assertRaisesRegex(ValueError, "timestamp"):
            fetch_tadawul.fetch_yahoo_quote("4020.SR", "4020", "Company", get=get_no_time)

    def test_no_yahoo_result_is_not_replaced_with_a_fallback_price(self):
        def get_empty(url, **kwargs):
            return Response({"chart": {"result": [], "error": None}})

        with self.assertRaisesRegex(ValueError, "no quote"):
            fetch_tadawul.fetch_yahoo_quote("4020.SR", "4020", "Company", get=get_empty)

    def test_confirmed_breakout_uses_midpoint_stop_and_two_r_target(self):
        data = orb_data()
        plan = fetch_tadawul.calculate_exit_plan(
            data, datetime(2026, 12, 28, 7, 25, tzinfo=timezone.utc))
        self.assertEqual(plan["status"], "triggered")
        self.assertEqual(plan["entry"], 12.20)
        self.assertEqual(plan["entry_time_ast"], "10:20")
        self.assertEqual(plan["entry_time_utc"], "2026-12-28T07:20:00Z")
        self.assertEqual(plan["opening_range"], {"high": 12.10, "low": 11.79, "minutes": 15})
        self.assertEqual(plan["stop"], 11.94)
        self.assertEqual(plan["risk_per_share"], 0.26)
        self.assertEqual(plan["target"], 12.72)
        self.assertEqual(plan["reward_risk"], 2.0)
        self.assertEqual(plan["signal_age_minutes"], 5)
        self.assertFalse(plan["late_trigger"])

    def test_in_progress_trigger_bar_does_not_count(self):
        plan = fetch_tadawul.calculate_exit_plan(
            orb_data(), datetime(2026, 12, 28, 7, 19, tzinfo=timezone.utc))
        self.assertEqual(plan["status"], "waiting")
        self.assertNotIn("entry", plan)

    def test_late_signal_keeps_exit_levels_but_is_marked_stale(self):
        plan = fetch_tadawul.calculate_exit_plan(
            orb_data(), datetime(2026, 12, 28, 7, 26, tzinfo=timezone.utc))
        self.assertEqual(plan["status"], "triggered")
        self.assertEqual(plan["signal_age_minutes"], 6)
        self.assertTrue(plan["late_trigger"])
        self.assertEqual(plan["stop"], 11.94)
        self.assertEqual(plan["target"], 12.72)

    def test_no_breakout_and_missing_opening_range_do_not_make_a_plan(self):
        data = orb_data()
        data["indicators"]["quote"][0]["close"][3] = 12.09
        plan = fetch_tadawul.calculate_exit_plan(
            data, datetime(2026, 12, 28, 7, 25, tzinfo=timezone.utc))
        self.assertEqual(plan["status"], "waiting")
        self.assertNotIn("stop", plan)

        data["timestamp"] = data["timestamp"][1:]
        for values in data["indicators"]["quote"][0].values():
            del values[0]
        plan = fetch_tadawul.calculate_exit_plan(
            data, datetime(2026, 12, 28, 7, 25, tzinfo=timezone.utc))
        self.assertEqual(plan["status"], "unavailable")
        self.assertNotIn("target", plan)

    def test_entries_after_cutoff_and_weekends_do_not_create_plans(self):
        data = orb_data()
        data["indicators"]["quote"][0]["close"][3] = 12.09
        plan = fetch_tadawul.calculate_exit_plan(
            data, datetime(2026, 12, 28, 11, 31, tzinfo=timezone.utc))
        self.assertEqual(plan["status"], "expired")
        plan = fetch_tadawul.calculate_exit_plan(
            orb_data(day="2026-12-26"), datetime(2026, 12, 26, 7, 25, tzinfo=timezone.utc))
        self.assertEqual(plan["status"], "market_closed")


if __name__ == "__main__":
    unittest.main()
