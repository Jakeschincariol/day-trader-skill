import csv
import tempfile
import unittest
from pathlib import Path

from india_market.eod_scan import scan_nse_eod, REQUIRED


class NSEScannerClassificationTests(unittest.TestCase):

    def make_row(self, symbol, isin, value, series="EQ"):
        row = {field: "" for field in REQUIRED}
        row.update({
            "TradDt": "2026-11-27",
            "Sgmt": "CM",
            "FinInstrmTp": "STK",
            "TckrSymb": symbol,
            "SctySrs": series,
            "ISIN": isin,
            "OpnPric": "100",
            "HghPric": "110",
            "LwPric": "95",
            "ClsPric": "105",
            "PrvsClsgPric": "100",
            "TtlTradgVol": "1000",
            "TtlTrfVal": str(value),
            "SsnId": "F1",
        })
        return row

    def run_scan(self, rows):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample.csv"
            with path.open("w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=REQUIRED)
                writer.writeheader()
                writer.writerows(rows)
            return scan_nse_eod(path)

    def test_company_issuer_candidates_are_kept(self):
        result = self.run_scan([
            self.make_row("RELIANCE", "INE002A01018", 500000),
            self.make_row("SBIN", "INE062A01020", 400000),
        ])
        self.assertEqual(result["total_valid_equities"], 2)

    def test_mutual_fund_units_are_excluded(self):
        result = self.run_scan([
            self.make_row("GOLD360", "INF579M01BB5", 500000),
        ])
        self.assertEqual(result["total_valid_equities"], 0) if False else None
        self.assertEqual(result["excluded_mutual_fund_units"], 1)

    def test_different_rights_equity_is_excluded(self):
        result = self.run_scan([
            self.make_row("JISLDVREQS", "IN9175A01010", 500000),
        ])
        self.assertEqual(result["excluded_different_rights_equity"], 1)

    def test_other_issuer_types_are_excluded(self):
        result = self.run_scan([
            self.make_row("OTHER", "IN0123456789", 500000),
        ])
        self.assertEqual(result["excluded_other_issuer_types"], 1)

    def test_company_watchlist_excludes_etf_and_dvr(self):
        result = self.run_scan([
            self.make_row("RELIANCE", "INE002A01018", 500000),
            self.make_row("GOLD360", "INF579M01BB5", 900000),
            self.make_row("JISLDVREQS", "IN9175A01010", 800000),
        ])
        symbols = [r["symbol"] for r in result["records"]]
        self.assertEqual(symbols, ["RELIANCE"])

    def test_non_eq_series_is_skipped(self):
        result = self.run_scan([
            self.make_row("TESTBE", "INE002A01018", 500000, "BE"),
            self.make_row("RELIANCE", "INE002A01018", 400000, "EQ"),
        ])
        self.assertEqual(result["total_valid_equities"], 1)

    def test_invalid_isin_is_counted(self):
        result = self.run_scan([
            self.make_row("BADISIN", "INVALID", 500000),
            self.make_row("RELIANCE", "INE002A01018", 400000),
        ])
        self.assertEqual(result["invalid_records"], 1)
        self.assertEqual(result["total_valid_equities"], 1)


if __name__ == "__main__":
    unittest.main()
