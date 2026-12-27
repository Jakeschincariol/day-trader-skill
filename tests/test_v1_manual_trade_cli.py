"""Version 1 manual intraday workflow tests; instrument eligibility is patched ONLY in-process.
The bundled instrument fixture is synthetic and is never made usable by normal application execution.
"""
import contextlib
import io
import os
import re
import tempfile
import unittest
from unittest import mock

import india_support
from india_market.clock import FixedClock
from india_market.instruments import InstrumentMaster
from india_market.cli import main
from india_market.ledger import PaperLedger

ROOT = india_support.ROOT
FIX = india_support.FIXTURES
NOW = "2030-03-05 10:00:00"


class ManualIntradayWorkflow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = os.path.join(self.tmp.name, "ledger.json")
        self.clock = FixedClock(NOW)
        self.base = ["--ledger", self.ledger, "--calendar", os.path.join(FIX, "calendar-test.json"),
                     "--instruments", os.path.join(FIX, "instruments-test.json"),
                     "--charges", os.path.join(FIX, "charges-test.json")]
        out = io.StringIO()
        self.assertEqual(0, main(["init", "--cash", "1000"] + self.base, clock=self.clock, out=out), out.getvalue())

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, args):
        out = io.StringIO()
        # This is a test-only synthetic-instrument allowance. No runtime env var or CLI option can enable it.
        with mock.patch.object(InstrumentMaster, "verification_problem", return_value=None):
            code = main(args + self.base, clock=self.clock, out=out)
        return code, out.getvalue()

    def test_entry_passes_gate_records_and_exit_realises_pnl(self):
        code, output = self.run_cli(["entry", "--symbol", "TCS", "--qty", "5", "--price", "100",
                                     "--stop", "99", "--target", "130", "--price-time", NOW])
        self.assertEqual(0, code, output)
        self.assertIn("RISK PASS", output)
        self.assertIn("ENTRY RECORDED", output)
        led = PaperLedger.load(self.ledger, __import__("india_market.nse_calendar", fromlist=["NSECalendar"]).NSECalendar.from_file(os.path.join(FIX, "calendar-test.json")),
                               InstrumentMaster.from_file(os.path.join(FIX, "instruments-test.json")),
                               __import__("india_market.charges", fromlist=["ChargesConfig"]).ChargesConfig.from_file(os.path.join(FIX, "charges-test.json")), read_only=True)
        self.assertEqual(1, len(led.holdings()))
        self.assertEqual(5, led.holdings()[0]["qty"])
        self.clock.advance(minutes=5)
        later = "2030-03-05 10:05:00"
        code, output = self.run_cli(["exit", "--symbol", "TCS", "--qty", "5", "--price", "105", "--price-time", later])
        self.assertEqual(0, code, output)
        self.assertIn("EXIT RECORDED", output)
        self.assertIn("this trade net P&L", output)
        self.assertIn("cumulative realised P&L", output)

    def test_exit_reports_each_trade_pnl_and_cumulative_total_after_win_then_loss(self):
        code, output = self.run_cli(["entry", "--symbol", "TCS", "--qty", "5", "--price", "100",
                                     "--stop", "99", "--target", "130", "--price-time", NOW])
        self.assertEqual(0, code, output)
        self.clock.advance(minutes=5)
        first_time = "2030-03-05 10:05:00"
        code, first = self.run_cli(["exit", "--symbol", "TCS", "--qty", "5", "--price", "105",
                                    "--price-time", first_time])
        self.assertEqual(0, code, first)
        self.assertIn("this trade net P&L ₹13.01", first)
        self.assertIn("cumulative realised P&L ₹13.01", first)

        self.clock.advance(minutes=1)
        second_entry_time = "2030-03-05 10:06:00"
        code, second_entry = self.run_cli(["entry", "--symbol", "TCS", "--qty", "5", "--price", "101",
                                           "--stop", "100", "--target", "131", "--price-time", second_entry_time])
        self.assertEqual(0, code, second_entry)
        self.clock.advance(minutes=5)
        second_exit_time = "2030-03-05 10:11:00"
        code, second = self.run_cli(["exit", "--symbol", "TCS", "--qty", "5", "--price", "95",
                                     "--price-time", second_exit_time])
        self.assertEqual(0, code, second)
        values = re.search(r"this trade net P&L (-?₹[\d,]+\.\d{2}); cumulative realised P&L (-?₹[\d,]+\.\d{2})", second)
        self.assertIsNotNone(values, second)
        to_decimal = lambda value: __import__("decimal").Decimal(value.replace("₹", "").replace(",", ""))
        first_pnl = to_decimal(re.search(r"this trade net P&L (-?₹[\d,]+\.\d{2})", first).group(1))
        second_pnl, cumulative = map(to_decimal, values.groups())
        self.assertGreater(first_pnl, 0, first)
        self.assertLess(second_pnl, 0, second)
        self.assertEqual(cumulative, first_pnl + second_pnl)
        self.assertNotEqual(second_pnl, cumulative)

    def test_bad_reward_risk_is_blocked_without_opening_position(self):
        code, output = self.run_cli(["entry", "--symbol", "TCS", "--qty", "1", "--price", "100",
                                     "--stop", "99", "--target", "101", "--price-time", NOW])
        self.assertEqual(2, code, output)
        self.assertIn("RISK BLOCK", output)
        self.assertIn("ENTRY BLOCKED", output)
        cal = __import__("india_market.nse_calendar", fromlist=["NSECalendar"]).NSECalendar.from_file(os.path.join(FIX, "calendar-test.json"))
        cfg = __import__("india_market.charges", fromlist=["ChargesConfig"]).ChargesConfig.from_file(os.path.join(FIX, "charges-test.json"))
        led = PaperLedger.load(self.ledger, cal, InstrumentMaster.from_file(os.path.join(FIX, "instruments-test.json")), cfg, read_only=True)
        self.assertEqual([], led.holdings())
        self.assertEqual(0, len(led.trades()))
        self.assertGreaterEqual(len(led.rejections()), 1)

    def test_exit_cannot_sell_more_than_open_holding(self):
        code, output = self.run_cli(["exit", "--symbol", "TCS", "--qty", "1", "--price", "105", "--price-time", NOW])
        self.assertEqual(1, code, output)
        self.assertIn("INSUFFICIENT_HOLDINGS", output)

    def test_pinned_now_refuses_entry(self):
        out = io.StringIO()
        args = ["entry", "--symbol", "TCS", "--qty", "5", "--price", "100", "--stop", "99", "--target", "130",
                "--price-time", NOW, "--now", NOW] + self.base
        self.assertEqual(1, main(args, out=out))
        self.assertIn("read-only", out.getvalue())


if __name__ == "__main__":
    unittest.main()
