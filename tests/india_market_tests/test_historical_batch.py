import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from india_market import historical_batch


class HistoricalBatchTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)

        (self.base / "nse.csv").write_text("test", encoding="utf-8")
        (self.base / "bse.csv").write_text("test", encoding="utf-8")

        self.session = {
            "trade_date": "2026-11-26",
            "nse_csv": "nse.csv",
            "bse_csv": "bse.csv"
        }

    def tearDown(self):
        self.temp.cleanup()

    def write_manifest(self, data):
        (self.base / "manifest.json").write_text(
            json.dumps(data), encoding="utf-8"
        )

    def load(self):
        with patch.object(historical_batch, "BASE", self.base):
            return historical_batch.load_manifest(Path("manifest.json"))

    def test_valid_manifest(self):
        self.write_manifest({
            "version": 1, "top": 20, "sessions": [self.session]
        })
        top, sessions = self.load()
        self.assertEqual(top, 20)
        self.assertEqual(len(sessions), 1)

    def test_invalid_date_is_rejected(self):
        session = dict(self.session, trade_date="2026-13-40")
        self.write_manifest({
            "version": 1, "top": 20, "sessions": [session]
        })
        with self.assertRaises(ValueError):
            self.load()

    def test_duplicate_date_is_rejected(self):
        self.write_manifest({
            "version": 1, "top": 20,
            "sessions": [self.session, self.session]
        })
        with self.assertRaises(ValueError):
            self.load()

    def test_missing_csv_is_rejected(self):
        session = dict(self.session, bse_csv="missing.csv")
        self.write_manifest({
            "version": 1, "top": 20, "sessions": [session]
        })
        with self.assertRaises(FileNotFoundError):
            self.load()

    def test_path_outside_project_is_rejected(self):
        session = dict(self.session, nse_csv="../outside.csv")
        self.write_manifest({
            "version": 1, "top": 20, "sessions": [session]
        })
        with self.assertRaises(ValueError):
            self.load()

    def test_invalid_top_is_rejected(self):
        for value in (0, -1, True, "20"):
            with self.subTest(value=value):
                self.write_manifest({
                    "version": 1, "top": value,
                    "sessions": [self.session]
                })
                with self.assertRaises(ValueError):
                    self.load()

    def write_watchlist(self, data):
        filename = "test_watchlist.json"
        (self.base / filename).write_text(
            json.dumps(data), encoding="utf-8"
        )
        return filename

    def test_valid_paper_watchlist(self):
        filename = self.write_watchlist({
            "exchange": "NSE",
            "trade_date": "2026-11-26",
            "paper_only": True,
            "buy_sell_signals": False,
            "records": [{"symbol": "TEST"}]
        })
        with patch.object(historical_batch, "BASE", self.base):
            count = historical_batch.verify_watchlist(
                filename, "NSE", "2026-11-26"
            )
        self.assertEqual(count, 1)

    def test_buy_sell_signal_is_rejected(self):
        filename = self.write_watchlist({
            "exchange": "NSE",
            "trade_date": "2026-11-26",
            "paper_only": True,
            "buy_sell_signals": True,
            "records": []
        })
        with patch.object(historical_batch, "BASE", self.base):
            with self.assertRaises(ValueError):
                historical_batch.verify_watchlist(
                    filename, "NSE", "2026-11-26"
                )

    def test_wrong_trade_date_is_rejected(self):
        filename = self.write_watchlist({
            "exchange": "NSE",
            "trade_date": "2026-11-27",
            "paper_only": True,
            "buy_sell_signals": False,
            "records": []
        })
        with patch.object(historical_batch, "BASE", self.base):
            with self.assertRaises(ValueError):
                historical_batch.verify_watchlist(
                    filename, "NSE", "2026-11-26"
                )

    def test_wrong_exchange_is_rejected(self):
        filename = self.write_watchlist({
            "exchange": "BSE",
            "trade_date": "2026-11-26",
            "paper_only": True,
            "buy_sell_signals": False,
            "records": []
        })
        with patch.object(historical_batch, "BASE", self.base):
            with self.assertRaises(ValueError):
                historical_batch.verify_watchlist(
                    filename, "NSE", "2026-11-26"
                )

    def test_process_session_runs_both_scanners_and_report(self):
        def fake_run(command):
            script = Path(command[1]).name

            if script in ("eod_scan.py", "bse_eod_scan.py"):
                exchange = "NSE" if script == "eod_scan.py" else "BSE"
                filename = command[command.index("--out") + 1]
                data = {
                    "exchange": exchange,
                    "trade_date": "2026-11-26",
                    "paper_only": True,
                    "buy_sell_signals": False,
                    "records": [{"symbol": "TEST"}]
                }
                (self.base / filename).write_text(
                    json.dumps(data), encoding="utf-8"
                )

            elif script == "combined_report.py":
                data = {
                    "trade_date": "2026-11-26",
                    "paper_only": True,
                    "buy_sell_signals": False,
                    "records": [{"exchange": "NSE"}, {"exchange": "BSE"}]
                }
                (self.base / "combined_india_report_2026-11-26.json").write_text(
                    json.dumps(data), encoding="utf-8"
                )
            else:
                raise AssertionError("Unexpected command: " + script)

        with patch.object(historical_batch, "BASE", self.base):
            with patch.object(
                historical_batch, "run_command", side_effect=fake_run
            ) as mocked:
                result = historical_batch.process_session(
                    self.session, 20
                )

        self.assertEqual(mocked.call_count, 3)
        self.assertEqual(result["combined_records"], 2)


if __name__ == "__main__":
    unittest.main()
