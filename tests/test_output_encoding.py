"""A character the terminal cannot encode (the rupee sign) must not change what a command does or reports.

The commands run in real interpreters with an ASCII standard output, produced two ways: the C locale with UTF-8 mode
and locale coercion off, and a strict ASCII PYTHONIOENCODING."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

import india_support
import synthetic_allowance
from india_support import ROOT, fixture
from india_market.clock import parse_ist
from india_market.ledger import PaperLedger
from india_market.runtime import line_writer
from india_market.store import read_json

# TEST ONLY: this module uses the synthetic instrument bundle through the command-line tools
setUpModule, tearDownModule = synthetic_allowance.for_module()

CFG = (india_support.test_calendar(), india_support.test_master(), india_support.test_charges())
RUPEE = "\\u20b9"                      # the six ASCII characters that stand for the sign
NOW = "2030-03-05 10:00"
PLAN = ["plan", "--symbol", "TCS", "--entry", "100", "--stop", "97", "--target", "108",
        "--price-time", "2030-03-05 09:59:40"]
RULES = {"budget_inr": 1000, "max_loss_per_trade_inr": 60, "max_daily_loss_inr": 120, "min_reward_risk": 1.0}
DATA = ["--calendar", fixture("calendar-test.json"), "--instruments", fixture("master-synthetic/master.json"),
        "--charges", fixture("charges-test.json")]


class AsciiOutput(unittest.TestCase):
    ENCODING = {"LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}

    @classmethod
    def environment(cls):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH="")
        env.pop("PYTHONIOENCODING", None)
        env.update(cls.ENCODING)
        return env

    @classmethod
    def setUpClass(cls):
        """The control: here, writing the rupee sign the plain way really does fail."""
        r = subprocess.run([sys.executable, "-c", "import sys; sys.stdout.write(chr(0x20b9))"],
                           env=cls.environment(), capture_output=True)
        if r.returncode == 0 or b"UnicodeEncodeError" not in r.stderr:
            raise unittest.SkipTest("this platform does not give an ASCII stdout with %r" % cls.ENCODING)

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.ledger = os.path.join(self.dir, "ledger.json")
        with open(os.path.join(self.dir, "config.json"), "w", encoding="utf-8") as fh:
            json.dump(RULES, fh)

    def run_tool(self, tool, args, now="2030-03-05 09:00", before=""):
        """Run a command's main() with a fixed clock, writing to the interpreter's real stdout."""
        code = textwrap.dedent("""
            import sys
            sys.path[:0] = [%r, %r]
            from india_market.clock import FixedClock
            from _load import load
            import synthetic_allowance
            synthetic_allowance.allowance().start()          # test-only, this child process
            if %r == "cli":
                from india_market import cli as module
            else:
                module = load(*%r)
            %s
            sys.exit(module.main(sys.argv[1:], clock=FixedClock(%r)))
        """) % (ROOT, os.path.join(ROOT, "tests"), tool, {"cli": None, "size": ("trader-budget-india", "size"),
                "risk": ("trader-risk-india", "risk")}[tool], before, now)
        r = subprocess.run([sys.executable, "-c", code] + args, env=self.environment(), capture_output=True)
        out, err = r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")
        self.assertEqual(err, "", out + err)
        return r.returncode, out

    def ledger_cmd(self, *args, **kw):
        return self.run_tool("cli", list(args) + ["--ledger", self.ledger] + DATA, **kw)

    def tool(self, name, *args, **kw):
        return self.run_tool(name, list(args) + ["--dir", self.dir] + DATA, **kw)

    def files(self):
        out = {}
        for n in os.listdir(self.dir):
            p = os.path.join(self.dir, n)
            if os.path.isfile(p):
                with open(p, "rb") as fh:
                    out[n] = fh.read()
        return out

    def use_a_non_ascii_folder(self):
        """recover and migrate print no rupee sign, but they do print the path of the copy they made."""
        # made from bytes, so the test can create it even when its own interpreter runs with an ASCII locale
        name = os.fsdecode(b"kh\xc4\x81ta")
        self.assertRaises(UnicodeEncodeError, name.encode, "ascii")     # really not ASCII
        folder = os.path.join(self.dir, name)
        os.mkdir(folder)
        self.ledger = os.path.join(folder, "ledger.json")

    def new_ledger(self):
        PaperLedger.create("1000", parse_ist("2030-03-05 09:00"), *CFG, path=self.ledger).save()

    # ---- commands that change state ----
    def test_init_from_the_real_command_reports_success(self):
        r = subprocess.run([sys.executable, "-m", "india_market", "init", "--cash", "1000", "--ledger", self.ledger]
                           + DATA, cwd=ROOT, env=self.environment(), capture_output=True)
        self.assertEqual((r.returncode, r.stderr), (0, b""), r.stdout)
        self.assertIn(b"created paper ledger", r.stdout)
        self.assertIn(RUPEE.encode("ascii"), r.stdout)
        self.assertEqual(PaperLedger.inspect(self.ledger, *CFG)["kind"], "chained")

    def test_a_second_init_is_still_refused(self):
        self.assertEqual(self.ledger_cmd("init", "--cash", "1000")[0], 0)
        before = self.files()
        code, out = self.ledger_cmd("init", "--cash", "1000")
        self.assertEqual(code, 1, out)
        self.assertIn("already exists", out)
        self.assertNotIn("created paper ledger", out)
        self.assertEqual(self.files(), before)

    def test_recover_apply_reports_success_even_for_a_path_the_output_cannot_encode(self):
        self.use_a_non_ascii_folder()
        self.new_ledger()
        with open(PaperLedger.journal_path(self.ledger), "ab") as fh:
            fh.write(b'{"torn')
        code, out = self.ledger_cmd("recover", "--apply")
        self.assertEqual(code, 0, out)
        self.assertIn("DONE", out)
        self.assertIn("quarantined in", out)
        self.assertIsNone(PaperLedger.inspect(self.ledger, *CFG)["recovery"])

    def test_migrate_apply_reports_success_even_for_a_path_the_output_cannot_encode(self):
        self.use_a_non_ascii_folder()
        self.new_ledger()
        with open(self.ledger, encoding="utf-8") as fh:
            record = json.load(fh)
        record.pop("journal")
        with open(self.ledger, "w", encoding="utf-8") as fh:
            json.dump(record, fh)
        os.remove(PaperLedger.journal_path(self.ledger))
        code, out = self.ledger_cmd("migrate", "--apply")
        self.assertEqual(code, 0, out)
        self.assertIn("MIGRATED", out)
        self.assertEqual(PaperLedger.inspect(self.ledger, *CFG)["kind"], "chained")

    def test_sizing_with_write_writes_and_reports_success(self):
        self.new_ledger()
        code, out = self.tool("size", *PLAN, "--write", now=NOW)
        self.assertEqual(code, 0, out)
        self.assertIn(RUPEE, out)
        self.assertIn("wrote ", out)
        self.assertEqual(len(read_json(os.path.join(self.dir, "orders.json"), "orders")["orders"]), 1)

    def test_a_risk_check_records_and_keeps_both_its_exit_codes(self):
        self.new_ledger()
        self.assertEqual(self.tool("size", *PLAN, "--write", now=NOW)[0], 0)
        log = os.path.join(self.dir, "risk.json")
        for now, expected, result, count in ((NOW, 0, "RESULT: PASS", 1),
                                             ("2030-03-05 10:30", 2, "RESULT: BLOCKED", 2)):
            code, out = self.tool("risk", "check", now=now)
            self.assertEqual(code, expected, out)
            self.assertIn(result, out)
            self.assertIn("recorded 1 verdict(s)", out)
            self.assertEqual(len(read_json(log, "log")["verdicts"]), count)

    # ---- refusals and errors keep their own exit codes ----
    def test_a_sizing_refusal_still_exits_2_and_writes_nothing(self):
        self.new_ledger()
        before = self.files()
        code, out = self.tool("size", "plan", "--symbol", "TCS", "--entry", "5000", "--stop", "4900", "--target",
                              "5500", "--price-time", "2030-03-05 09:59:40", "--write", now=NOW)
        self.assertEqual(code, 2, out)
        self.assertIn("NO ORDER", out)
        self.assertEqual(self.files(), before)

    def test_a_damaged_ledger_is_still_an_error(self):
        self.new_ledger()
        with open(self.ledger, "w", encoding="utf-8") as fh:
            fh.write("{")
        code, out = self.ledger_cmd("verify")
        self.assertEqual(code, 1, out)
        self.assertIn("error:", out)

    def test_a_save_that_fails_is_still_reported_as_failed(self):
        code, out = self.ledger_cmd("init", "--cash", "1000", before=textwrap.dedent("""\
            import india_market.ledger as L
            from india_market.errors import LedgerCommitError
            def fail(*a, **k):
                raise LedgerCommitError("injected: nothing was written for " + chr(0x20b9))
            L.journal_append = fail"""))
        self.assertEqual(code, 1, out)
        self.assertIn("error:", out)
        self.assertIn("injected", out)
        self.assertNotIn("created paper ledger", out)
        self.assertFalse(os.path.exists(self.ledger))


class StrictAsciiOutput(AsciiOutput):
    ENCODING = {"PYTHONIOENCODING": "ascii:strict"}




class LineWriter(unittest.TestCase):
    def stream(self, encoding):
        raw = io.BytesIO()
        return raw, io.TextIOWrapper(raw, encoding=encoding, newline="\n")

    def test_what_can_be_encoded_is_written_unchanged(self):
        raw, out = self.stream("utf-8")
        line_writer(out)("cash \u20b91,000.00")
        out.flush()
        self.assertEqual(raw.getvalue(), "cash \u20b91,000.00\n".encode("utf-8"))

    def test_what_cannot_be_encoded_is_escaped_once(self):
        for encoding in ("ascii", "latin-1", "cp1252"):
            raw, out = self.stream(encoding)
            line_writer(out)("cash \u20b91,000.00")
            out.flush()
            self.assertEqual(raw.getvalue(), b"cash \\u20b91,000.00\n", encoding)

    def test_any_other_failure_to_write_is_not_swallowed(self):
        class Broken(object):
            def write(self, text):
                raise OSError(28, "No space left on device")
        with self.assertRaises(OSError):
            line_writer(Broken())("cash")

    def test_every_india_command_writes_through_it(self):
        for name in ("india_market/cli.py", "trader-risk-india/risk.py", "trader-budget-india/size.py"):
            with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
                source = fh.read()
            self.assertIn("say = line_writer(out)", source, name)
            self.assertNotIn("out.write(", source, name)
            self.assertNotIn("print(", source, name)


if __name__ == "__main__":
    unittest.main()
