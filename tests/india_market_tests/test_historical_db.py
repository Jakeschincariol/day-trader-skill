import csv
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from india_market import historical_db


class HistoricalDatabaseTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.patcher = patch.object(historical_db, "BASE", self.base)
        self.patcher.start()

        self.columns = historical_db.REQUIRED_COLUMNS
        self.csv_path = self.base / "nse.csv"

        self.row = {
            "TradDt": "2026-11-26",
            "Sgmt": "CM",
            "Src": "NSE",
            "FinInstrmTp": "STK",
            "FinInstrmId": "10001",
            "ISIN": "INE040A01034",
            "TckrSymb": "HDFCBANK",
            "SctySrs": "EQ",
            "FinInstrmNm": "HDFC BANK",
            "OpnPric": "850.00",
            "HghPric": "870.00",
            "LwPric": "845.00",
            "ClsPric": "860.00",
            "PrvsClsgPric": "855.00",
            "TtlTradgVol": "100000",
            "TtlTrfVal": "86000000.00"
        }

        self.write_csv(self.csv_path, [self.row])

        self.conn = sqlite3.connect(":memory:")
        self.conn.execute("PRAGMA foreign_keys = ON")
        historical_db.create_schema(self.conn)

    def tearDown(self):
        self.conn.close()
        self.patcher.stop()
        self.temp.cleanup()

    def write_csv(self, path, rows, columns=None):
        columns = columns or self.columns
        with path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=columns)
            writer.writeheader()
            writer.writerows(rows)

    def import_file(self, exchange="NSE", date="2026-11-26"):
        with self.conn:
            return historical_db.import_csv(
                self.conn, exchange, date, self.csv_path.name
            )

    def test_database_schema_is_created(self):
        names = {
            row[0] for row in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        self.assertIn("imports", names)
        self.assertIn("bhavcopy_records", names)

    def test_valid_csv_is_imported(self):
        count = self.import_file()
        self.assertEqual(count, 1)

        total = self.conn.execute(
            "SELECT COUNT(*) FROM bhavcopy_records"
        ).fetchone()[0]
        self.assertEqual(total, 1)

    def test_raw_source_data_is_preserved(self):
        self.import_file()

        row = self.conn.execute(
            "SELECT symbol, close_price, raw_json "
            "FROM bhavcopy_records"
        ).fetchone()

        self.assertEqual(row[0], "HDFCBANK")
        self.assertEqual(row[1], "860.00")

        raw = json.loads(row[2])
        self.assertEqual(raw["FinInstrmId"], "10001")
        self.assertEqual(raw["SctySrs"], "EQ")

    def test_repeat_import_does_not_duplicate_records(self):
        self.assertEqual(self.import_file(), 1)
        self.assertEqual(self.import_file(), 0)

        total = self.conn.execute(
            "SELECT COUNT(*) FROM bhavcopy_records"
        ).fetchone()[0]
        self.assertEqual(total, 1)

    def test_changed_file_for_existing_date_is_rejected(self):
        self.import_file()

        changed = dict(self.row)
        changed["ClsPric"] = "875.00"
        self.write_csv(self.csv_path, [changed])

        with self.assertRaises(ValueError):
            self.import_file()

        total = self.conn.execute(
            "SELECT COUNT(*) FROM bhavcopy_records"
        ).fetchone()[0]
        self.assertEqual(total, 1)

    def test_wrong_trade_date_is_rejected(self):
        row = dict(self.row)
        row["TradDt"] = "2026-11-27"
        self.write_csv(self.csv_path, [row])

        with self.assertRaises(ValueError):
            self.import_file()

    def test_wrong_exchange_is_rejected(self):
        row = dict(self.row)
        row["Src"] = "BSE"
        self.write_csv(self.csv_path, [row])

        with self.assertRaises(ValueError):
            self.import_file()

    def test_blank_instrument_id_is_rejected(self):
        row = dict(self.row)
        row["FinInstrmId"] = ""
        self.write_csv(self.csv_path, [row])

        with self.assertRaises(ValueError):
            self.import_file()

    def test_missing_required_column_is_rejected(self):
        columns = [c for c in self.columns if c != "FinInstrmId"]
        row = {k: v for k, v in self.row.items() if k in columns}
        self.write_csv(self.csv_path, [row], columns)

        with self.assertRaises(ValueError):
            self.import_file()

    def test_empty_csv_is_rejected(self):
        self.write_csv(self.csv_path, [])

        with self.assertRaises(ValueError):
            self.import_file()

    def test_valid_manifest_is_loaded(self):
        (self.base / "bse.csv").write_text("dummy", encoding="utf-8")

        manifest = {
            "version": 1,
            "sessions": [{
                "trade_date": "2026-11-26",
                "nse_csv": "nse.csv",
                "bse_csv": "bse.csv"
            }]
        }

        (self.base / "manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )

        sessions = historical_db.load_manifest("manifest.json")
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["trade_date"], "2026-11-26")

    def test_duplicate_manifest_date_is_rejected(self):
        (self.base / "bse.csv").write_text("dummy", encoding="utf-8")

        session = {
            "trade_date": "2026-11-26",
            "nse_csv": "nse.csv",
            "bse_csv": "bse.csv"
        }

        manifest = {
            "version": 1,
            "sessions": [session, session]
        }

        (self.base / "manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )

        with self.assertRaises(ValueError):
            historical_db.load_manifest("manifest.json")

    def test_path_outside_project_is_rejected(self):
        (self.base / "manifest.json").write_text(
            json.dumps({
                "version": 1,
                "sessions": [{
                    "trade_date": "2026-11-26",
                    "nse_csv": "../outside.csv",
                    "bse_csv": "bse.csv"
                }]
            }),
            encoding="utf-8"
        )

        with self.assertRaises(ValueError):
            historical_db.load_manifest("manifest.json")


if __name__ == "__main__":
    unittest.main()
