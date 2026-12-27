"""The portfolio presentation is fictional and cannot enable normal orders."""
import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

import india_support
from india_market.clock import FixedClock
from india_market.instruments import DEFAULT_MASTER_PATH, InstrumentMaster
from india_market.cli import main

NOW = "2030-03-05 10:00:00"


class PortfolioDemo(unittest.TestCase):
    def test_demo_runs_three_scripted_outcomes_with_only_fictional_names(self):
        out = io.StringIO()
        with mock.patch.object(InstrumentMaster, "from_file", side_effect=AssertionError("demo must not load a master file")):
            code = main(["demo"], out=out)
        self.assertEqual(0, code, out.getvalue())
        text = out.getvalue()
        for name in ("MOONMINT", "PAPERFOX", "CLOUDKITE"):
            self.assertIn(name, text)
        for label in ("BLOCKED trade", "WINNING trade", "LOSING trade", "FICTIONAL SYMBOLS ONLY", "temporary ledger"):
            self.assertIn(label, text)
        self.assertIn("this trade net P&L ₹13.01", text)
        self.assertIn("this trade net P&L -₹16.98", text)
        self.assertNotIn("TCS", text)
        self.assertNotIn("RELIANCE", text)

    def test_demo_command_has_no_user_supplied_symbol_or_data_file_options(self):
        for argv in (["demo", "--symbol", "TCS"], ["demo", "--instruments", DEFAULT_MASTER_PATH]):
            with self.assertRaises(SystemExit) as raised:
                main(argv, out=io.StringIO())
            self.assertEqual(2, raised.exception.code)

    def test_normal_entry_still_refuses_fictional_and_real_symbols_with_sample_master(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        ledger = os.path.join(temp.name, "ledger.json")
        cal = os.path.join(india_support.FIXTURES, "calendar-test.json")
        charges = os.path.join(india_support.FIXTURES, "charges-test.json")
        flags = ["--ledger", ledger, "--calendar", cal, "--instruments", DEFAULT_MASTER_PATH, "--charges", charges]
        out = io.StringIO()
        clock = FixedClock(NOW)
        self.assertEqual(0, main(["init", "--cash", "1000"] + flags, clock=clock, out=out), out.getvalue())

        for symbol in ("MOONMINT", "TCS"):
            out = io.StringIO()
            code = main(["entry", "--symbol", symbol, "--qty", "5", "--price", "100", "--stop", "99",
                         "--target", "130", "--price-time", NOW] + flags, clock=clock, out=out)
            self.assertEqual(2, code, out.getvalue())
            self.assertIn("UNVERIFIED_INSTRUMENT_DATA", out.getvalue())
            self.assertIn("SAMPLE instrument master", out.getvalue())
            self.assertIn("ENTRY BLOCKED", out.getvalue())


if __name__ == "__main__":
    unittest.main()
