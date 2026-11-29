import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from india_market import combined_report


class CombinedReportTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)

        self.nse = {
            "trade_date": "2026-11-27",
            "paper_only": True,
            "buy_sell_signals": False,
            "total_valid_equities": 2416,
            "records": [{
                "symbol": "HDFCBANK",
                "isin": "INE040A01034",
                "trade_date": "2026-11-27",
                "open": "857.90",
                "high": "866.25",
                "low": "855.30",
                "close": "857.25",
                "previous_close": "862.00",
                "change_pct": -0.551,
                "range_pct": 1.27,
                "volume": "32950848",
                "traded_value": "28405937529.55"
            }]
        }

        self.bse = {
            "trade_date": "2026-11-27",
            "paper_only": True,
            "buy_sell_signals": False,
            "total_mainboard_candidates": 3397,
            "classification_counts": {},
            "records": [{
                "exchange": "BSE",
                "symbol": "TEST",
                "scrip_code": "500001",
                "trade_date": "2026-11-27",
                "open": "100.00",
                "high": "105.00",
                "low": "99.00",
                "close": "104.00",
                "previous_close": "100.00",
                "change_pct": 4.0,
                "range_pct": 6.0,
                "volume": "1000",
                "traded_value": "104000.00"
            }]
        }

        self.write_sources()

    def tearDown(self):
        self.temp_dir.cleanup()

    def write_sources(self):
        (self.base / "nse_daily_watchlist.json").write_text(
            json.dumps(self.nse), encoding="utf-8"
        )
        (self.base / "bse_daily_watchlist.json").write_text(
            json.dumps(self.bse), encoding="utf-8"
        )

    def run_report(self):
        with patch.object(combined_report, "BASE", self.base):
            combined_report.main()

    def test_combines_nse_and_bse_records(self):
        self.run_report()
        path = self.base / "combined_india_report_2026-11-27.json"
        report = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(report["records"]), 2)
        self.assertEqual(report["summary"]["nse_records"], 1)
        self.assertEqual(report["summary"]["bse_records"], 1)

    def test_generates_markdown_report(self):
        self.run_report()
        path = self.base / "combined_india_report_2026-11-27.md"
        self.assertTrue(path.exists())
        self.assertIn("HDFCBANK", path.read_text(encoding="utf-8"))
        self.assertIn("TEST", path.read_text(encoding="utf-8"))

    def test_paper_only_must_be_true(self):
        self.nse["paper_only"] = False
        self.write_sources()
        with self.assertRaises(ValueError):
            self.run_report()

    def test_buy_sell_signals_must_be_false(self):
        self.bse["buy_sell_signals"] = True
        self.write_sources()
        with self.assertRaises(ValueError):
            self.run_report()

    def test_trade_date_must_match(self):
        self.bse["trade_date"] = "2026-11-28"
        self.write_sources()
        with self.assertRaises(ValueError):
            self.run_report()

    def test_missing_required_record_field_is_rejected(self):
        del self.nse["records"][0]["close"]
        self.write_sources()
        with self.assertRaises(ValueError):
            self.run_report()


if __name__ == "__main__":
    unittest.main()
