import csv
import tempfile
import unittest
from pathlib import Path

from india_market.universe import (
    load_nse_security_master,
    load_bse_security_master,
    UniverseError,
)


class UniverseTests(unittest.TestCase):

    def make_csv(self, headers, rows):
        temp = tempfile.NamedTemporaryFile(
            mode="w", suffix=".csv", newline="",
            encoding="utf-8", delete=False
        )
        writer = csv.writer(temp)
        writer.writerow(headers)
        writer.writerows(rows)
        temp.close()
        self.addCleanup(Path(temp.name).unlink, missing_ok=True)
        return temp.name

    def test_nse_keeps_eligible_eq(self):
        path = self.make_csv(
            ["TckrSymb", "SctySrs", "FinInstrmNm", "ISIN",
             "SctyTpFlg", "PrtdToTrad", "SctyStsNrmlMkt",
             "ElgbItyNrmlMkt", "DelFlg"],
            [
                ["RELIANCE", "EQ", "Reliance Industries",
                 "INE002A01018", "0", "1", "2", "1", "N"],
                ["TESTBE", "BE", "Test BE", "INE000A00000",
                 "0", "1", "2", "1", "N"],
            ],
        )
        result = load_nse_security_master(path)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["symbol"], "RELIANCE")
        self.assertTrue(result[0]["paper_only"])

    def test_nse_rejects_unpermitted_security(self):
        path = self.make_csv(
            ["TckrSymb", "SctySrs", "FinInstrmNm", "ISIN",
             "SctyTpFlg", "PrtdToTrad", "SctyStsNrmlMkt",
             "ElgbItyNrmlMkt", "DelFlg"],
            [
                ["BLOCKED", "EQ", "Blocked Ltd", "INE000A00000",
                 "0", "0", "2", "1", "N"],
            ],
        )
        with self.assertRaises(UniverseError):
            load_nse_security_master(path)

    def test_nse_rejects_missing_required_header(self):
        path = self.make_csv(
            ["TckrSymb", "SctySrs"],
            [["RELIANCE", "EQ"]],
        )
        with self.assertRaises(UniverseError):
            load_nse_security_master(path)

    def test_bse_reads_equity_candidates(self):
        path = self.make_csv(
            ["Scrip Code", "Security ID", "Group Name",
             "Scrip Name", "ISIN CODE", "Security Type Flag"],
            [
                ["500325", "RELIANCE", "A", "Reliance Industries",
                 "INE002A01018", "EQ"],
                ["500326", "TEST", "A", "Test Security",
                 "INE000A00000", "DEBT"],
            ],
        )
        result = load_bse_security_master(path)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["symbol"], "RELIANCE")
        self.assertIsNone(result[0]["master_eligible"])
        self.assertTrue(result[0]["requires_live_eligibility_check"])

    def test_bse_accepts_alternate_headers(self):
        path = self.make_csv(
            ["FinInstrmId", "TckrSymb", "SctySrs",
             "FinInstrmNm", "ISIN", "SctyTpFlg"],
            [["500325", "RELIANCE", "A", "Reliance Industries",
              "INE002A01018", "EQ"]],
        )
        result = load_bse_security_master(path)
        self.assertEqual(result[0]["scrip_code"], "500325")

    def test_bse_rejects_missing_required_header(self):
        path = self.make_csv(
            ["Security ID", "Group Name"],
            [["RELIANCE", "A"]],
        )
        with self.assertRaises(UniverseError):
            load_bse_security_master(path)


if __name__ == "__main__":
    unittest.main()
