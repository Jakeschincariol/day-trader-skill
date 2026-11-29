import csv
import tempfile
import unittest
from pathlib import Path

from india_market.bse_eod_scan import scan_bse_eod, REQUIRED


class BSEScannerTests(unittest.TestCase):

    def make_row(self, symbol, isin, group, code, value=500000):
        row = {field: "" for field in REQUIRED}
        row.update({
            "TradDt": "2026-11-27",
            "Sgmt": "CM",
            "Src": "BSE",
            "FinInstrmTp": "STK",
            "FinInstrmId": code,
            "ISIN": isin,
            "TckrSymb": symbol,
            "SctySrs": group,
            "FinInstrmNm": symbol + " LIMITED",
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
            return scan_bse_eod(path)

    def test_a_b_x_company_candidates_are_kept(self):
        rows = [
            self.make_row("ABB", "INE117A01022", "A", "500002"),
            self.make_row("AEGISLOG", "INE208C01025", "B", "500003"),
            self.make_row("ARE&M", "INE885A01032", "X", "500008"),
        ]
        result = self.run_scan(rows)
        self.assertEqual(result["total_mainboard_candidates"], 3)

    def test_mutual_fund_and_etf_units_are_excluded(self):
        rows = [
            self.make_row("GOLDIETF", "INF109KC1NT3", "E", "590001"),
            self.make_row("LIQUIDETF", "INF740KA1EU7", "F", "590002"),
        ]
        result = self.run_scan(rows)
        self.assertEqual(result["total_mainboard_candidates"], 0)
        self.assertEqual(
            result["classification_counts"]["mutual_fund_units"], 2
        )

    def test_different_rights_equity_is_excluded(self):
        result = self.run_scan([
            self.make_row("JISLDVREQS", "IN9175A01010", "B", "500010")
        ])
        self.assertEqual(result["total_mainboard_candidates"], 0)
        self.assertEqual(
            result["classification_counts"]["different_rights_equity"], 1
        )

    def test_government_securities_are_excluded(self):
        result = self.run_scan([
            self.make_row("SGBDEC26", "IN0020180389", "G", "990001")
        ])
        self.assertEqual(result["total_mainboard_candidates"], 0)
        self.assertEqual(
            result["classification_counts"]["government_securities"], 1
        )

    def test_reit_invit_units_are_separate(self):
        result = self.run_scan([
            self.make_row("IRBINVIT", "INE183W23014", "IF", "540001")
        ])
        self.assertEqual(result["total_mainboard_candidates"], 0)
        self.assertEqual(
            result["classification_counts"]["invit_reit_units"], 1
        )

    def test_sme_groups_are_separate(self):
        rows = [
            self.make_row("SME1", "INE100A01010", "M", "600001"),
            self.make_row("SME2", "INE101A01010", "MS", "600002"),
            self.make_row("SME3", "INE102A01010", "MT", "600003"),
            self.make_row("SME4", "INE103A01010", "TS", "600004"),
        ]
        result = self.run_scan(rows)
        self.assertEqual(result["total_mainboard_candidates"], 0)
        self.assertEqual(result["classification_counts"]["sme_equity"], 4)
        self.assertEqual(
            result["classification_counts"]["sme_trade_to_trade_subset"], 2
        )

    def test_trade_to_trade_groups_are_excluded(self):
        rows = [
            self.make_row("TT1", "INE104A01010", "T", "610001"),
            self.make_row("TT2", "INE105A01010", "XT", "610002"),
            self.make_row("TT3", "INE106A01010", "P", "610003"),
            self.make_row("TT4", "INE107A01010", "Z", "610004"),
            self.make_row("TT5", "INE108A01010", "ZP", "610005"),
        ]
        result = self.run_scan(rows)
        self.assertEqual(result["total_mainboard_candidates"], 0)
        self.assertEqual(
            result["classification_counts"]["trade_to_trade_equity"], 5
        )

    def test_group_r_requires_manual_review(self):
        result = self.run_scan([
            self.make_row("REVIEW", "INE109A01010", "R", "620001")
        ])
        self.assertEqual(result["total_mainboard_candidates"], 0)
        self.assertEqual(
            result["classification_counts"]["manual_review_R"], 1
        )

    def test_mainboard_candidates_sorted_by_value(self):
        rows = [
            self.make_row("LOW", "INE110A01010", "A", "630001", 100000),
            self.make_row("HIGH", "INE111A01010", "B", "630002", 900000),
        ]
        result = self.run_scan(rows)
        self.assertEqual(result["records"][0]["symbol"], "HIGH")

    def test_wrong_source_is_skipped(self):
        row = self.make_row("OTHER", "INE112A01010", "A", "640001")
        row["Src"] = "NSE"
        result = self.run_scan([row])
        self.assertEqual(result["total_mainboard_candidates"], 0)

    def test_empty_watchlist_is_valid(self):
        row = self.make_row("ETF", "INF109KC1NT3", "E", "650001")
        result = self.run_scan([row])
        self.assertEqual(result["records"], [])
        self.assertEqual(result["total_mainboard_candidates"], 0)


if __name__ == "__main__":
    unittest.main()
