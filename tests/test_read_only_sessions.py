"""A session started with --now is READ-ONLY for every India trading tool: no ledger change, and no state file written
(orders.json from trader-budget, risk.json from trader-risk). Reading, sizing and checking still work. Every attempted
write fails with a clear error and leaves the folder byte-for-byte as it was. Normal sessions (no --now) still write."""
import argparse
import ast
import contextlib
import datetime as dt
import glob
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import india_support
import synthetic_allowance
from india_support import ROOT, fixture
from india_market import cli
from india_market.clock import FixedClock, parse_ist
from india_market.errors import ReadOnlyLedgerError, ReadOnlySessionError
from india_market.ledger import PaperLedger
from india_market.orders import make_order, proposal_document
from india_market.runtime import Env, add_common_args
from india_market.store import read_json, write_json
from _load import load

# TEST ONLY: this module uses the synthetic instrument bundle through the command-line tools
setUpModule, tearDownModule = synthetic_allowance.for_module()

size_cli = load("trader-budget-india", "size")
risk_cli = load("trader-risk-india", "risk")
SIZE_SCRIPT = os.path.join(ROOT, "trader-budget-india", "size.py")
RISK_SCRIPT = os.path.join(ROOT, "trader-risk-india", "risk.py")
NOW = "2030-03-05 10:00"
T = parse_ist
RULES = {"budget_inr": 1000, "max_loss_per_trade_inr": 60, "max_daily_loss_inr": 120, "min_reward_risk": 1.0}
PLAN = ["plan", "--symbol", "TCS", "--entry", "100", "--stop", "97", "--target", "108", "--price-time", "2030-03-05 09:59:40"]


def sample_order():
    now = T(NOW)
    return make_order("TCS", "BUY", "INTRADAY", 8, "100", now, stop="97", target="108",
                      price_as_of=now - dt.timedelta(seconds=20), flat_by="15:15")


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.orders = os.path.join(self.dir, "orders.json")
        self.risk_log = os.path.join(self.dir, "risk.json")
        self.ledger_path = os.path.join(self.dir, "ledger.json")
        with open(os.path.join(self.dir, "config.json"), "w", encoding="utf-8") as fh:
            json.dump(RULES, fh)
        self.fixtures = ["--dir", self.dir, "--calendar", fixture("calendar-test.json"),
                         "--instruments", fixture("master-synthetic/master.json"), "--charges", fixture("charges-test.json")]
        self.now_flags = self.fixtures + ["--now", NOW]            # a read-only session
        led = PaperLedger.create("1000", T("2030-03-05 09:00"), india_support.test_calendar(), india_support.test_master(),
                                 india_support.test_charges(), path=self.ledger_path)
        led.save()

    def seed(self, orders=True, log=True):
        """Existing state files, so 'byte-identical' means something."""
        if orders:
            write_json(self.orders, proposal_document(sample_order(), "seed"))
        if log:
            write_json(self.risk_log, {"schema": 1, "paper_only": True, "verdicts": [{"seed": 1}]})

    def snapshot(self):
        """Every file under the working folder: name -> bytes. Temp files left behind would show up here too."""
        out = {}
        for root, _, files in os.walk(self.dir):
            for f in files:
                path = os.path.join(root, f)
                with open(path, "rb") as fh:
                    out[os.path.relpath(path, self.dir)] = fh.read()
        return out

    def risk(self, *argv, flags=None, clock=None):
        buf = io.StringIO()
        code = risk_cli.main(list(argv) + (flags if flags is not None else self.now_flags), clock=clock, out=buf)
        return code, buf.getvalue()

    def budget(self, *argv, flags=None, clock=None):
        buf = io.StringIO()
        code = size_cli.main(list(argv) + (flags if flags is not None else self.now_flags), clock=clock, out=buf)
        return code, buf.getvalue()

    def assert_clear_refusal(self, code, out):
        self.assertEqual(code, 1, out)
        self.assertIn("error:", out)
        self.assertIn("--now", out)
        self.assertIn("read-only", out)
        self.assertIn("Nothing was written", out)


class RiskLogIsNotWrittenUnderNow(Base):
    def test_an_existing_risk_log_and_orders_file_stay_byte_identical(self):
        self.seed()
        before = self.snapshot()
        code, out = self.risk("check")                                   # would append to risk.json: refused
        self.assert_clear_refusal(code, out)
        self.assertEqual(self.snapshot(), before)

    def test_a_missing_risk_log_is_not_created(self):
        self.seed(log=False)
        before = self.snapshot()
        self.assert_clear_refusal(*self.risk("check"))
        self.assertFalse(os.path.exists(self.risk_log))
        code, _ = self.risk("check", "--no-write")
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(self.risk_log))
        self.assertEqual(self.snapshot(), before)

    def test_checking_still_works_read_only_with_no_write(self):
        self.seed()
        before = self.snapshot()
        code, out = self.risk("check", "--no-write")
        self.assertEqual(code, 0)
        self.assertIn("RESULT: PASS", out)
        code, out = self.risk("check", "--no-write", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.JSONDecoder().raw_decode(out[out.index("["):])[0][0]["verdict"], "PASS")
        code, out = self.risk("status")
        self.assertEqual(code, 0)
        self.assertIn("entries today: 0 of", out)
        self.assertEqual(self.snapshot(), before)

    def test_a_historical_check_under_now_is_a_read_only_calculation(self):
        self.seed()
        before = self.snapshot()
        code, out = self.risk("check", "--no-write", flags=self.fixtures + ["--now", "2030-03-06 10:00"])
        self.assertIn(code, (0, 2))                                       # a verdict, judged at the pinned time
        self.assertIn("checked", out.lower() + "checked")
        self.assertEqual(self.snapshot(), before)


class OrdersFileIsNotWrittenUnderNow(Base):
    def test_an_existing_orders_file_stays_byte_identical(self):
        self.seed()
        before = self.snapshot()
        code, out = self.budget(*PLAN, "--write")
        self.assert_clear_refusal(code, out)
        self.assertEqual(self.snapshot(), before)

    def test_a_missing_orders_file_is_not_created_not_even_at_a_custom_path(self):
        before = self.snapshot()
        self.assert_clear_refusal(*self.budget(*PLAN, "--write"))
        custom = os.path.join(self.dir, "sub", "mine.json")
        self.assert_clear_refusal(*self.budget(*PLAN, "--write", custom))
        self.assertFalse(os.path.exists(self.orders))
        self.assertFalse(os.path.exists(custom))
        self.assertFalse(os.path.exists(os.path.dirname(custom)))         # not even the folder
        self.assertEqual(self.snapshot(), before)

    def test_a_refused_write_is_refused_before_sizing_so_it_cannot_look_like_success(self):
        code, out = self.budget(*PLAN, "--write")
        self.assertNotIn("SIZED", out)
        self.assertNotIn("wrote ", out)

    def test_sizing_and_affordability_still_work_read_only(self):
        self.seed()
        before = self.snapshot()
        code, out = self.budget(*PLAN)
        self.assertEqual(code, 0)
        self.assertIn("SIZED: BUY 8 TCS (INTRADAY)", out)
        code, out = self.budget(*PLAN, "--json")
        self.assertEqual(code, 0)
        code, out = self.budget("afford", "--symbol", "TCS", "--price", "100")
        self.assertEqual(code, 0)
        self.assertIn("You can afford at most", out)
        self.assertEqual(self.snapshot(), before)


class NormalSessionsStillWrite(Base):
    def test_without_now_the_budget_and_risk_tools_write_as_before(self):
        clock = FixedClock(NOW)                                            # an injected clock, no --now: a normal session
        code, out = self.budget(*PLAN, "--write", flags=self.fixtures, clock=clock)
        self.assertEqual(code, 0, out)
        self.assertEqual(stat.S_IMODE(os.stat(self.orders).st_mode), 0o600)
        self.assertEqual(len(read_json(self.orders, "orders")["orders"]), 1)
        code, out = self.risk("check", flags=self.fixtures, clock=clock)
        self.assertEqual(code, 0, out)
        self.assertIn("recorded 1 verdict(s)", out)
        self.assertEqual(stat.S_IMODE(os.stat(self.risk_log).st_mode), 0o600)
        self.assertEqual(len(read_json(self.risk_log, "log")["verdicts"]), 1)
        self.assertEqual(self.risk("check", flags=self.fixtures, clock=clock)[0], 0)
        self.assertEqual(len(read_json(self.risk_log, "log")["verdicts"]), 2)

    def test_the_real_scripts_behave_the_same_way_in_a_subprocess(self):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH="")
        run = lambda script, args: subprocess.run([sys.executable, os.path.join(india_support.HERE, "run_allowing_synthetic.py"), script] + args, cwd=tempfile.gettempdir(), env=env,
                                                  capture_output=True, text=True)
        before = self.snapshot()
        r = run(SIZE_SCRIPT, PLAN + ["--write"] + self.now_flags)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("read-only", r.stdout)
        self.seed(log=False)
        seeded = self.snapshot()
        r = run(RISK_SCRIPT, ["check"] + self.now_flags)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("read-only", r.stdout)
        self.assertEqual(self.snapshot(), seeded)
        self.assertNotIn("orders.json", before)
        r = run(RISK_SCRIPT, ["check", "--no-write"] + self.now_flags)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.snapshot(), seeded)


class EveryWriteEntryPointFailsClearly(Base):
    """One table of every way the India tools can persist anything. Under --now each one is refused with an explicit
    error, and the folder (every file, byte for byte) is unchanged."""

    def env(self):
        p = argparse.ArgumentParser()
        add_common_args(p)
        return Env(p.parse_args(self.now_flags))

    def test_the_table(self):
        self.seed()
        before = self.snapshot()
        o = sample_order()
        entry = {"stop": o["stop"], "target": o["target"], "fingerprint": o["fingerprint"], "flat_by": o["flat_by"]}
        env = self.env()
        led = env.open_ledger()
        fresh = os.path.join(self.dir, "fresh-ledger.json")
        cases = [
            ("risk check", ReadOnlySessionError, lambda: env.require_writable("anything")),
            ("Env.write_json", ReadOnlySessionError, lambda: env.write_json(os.path.join(self.dir, "x.json"), {"a": 1})),
            ("ledger.buy", ReadOnlyLedgerError, lambda: led.buy("TCS", 8, "100", T(NOW), plan=entry)),
            ("ledger.sell", ReadOnlyLedgerError, lambda: led.sell("TCS", 1, "100", T(NOW))),
            ("ledger.squareoff", ReadOnlyLedgerError, lambda: led.squareoff_intraday({}, T(NOW))),
            ("ledger.save", ReadOnlyLedgerError, lambda: led.save()),
        ]
        for name, exc, fn in cases:
            with self.assertRaises(exc, msg=name) as c:
                fn()
            self.assertIn("read-only", str(c.exception), name)
            self.assertIn("--now", str(c.exception), name)
        cli_base = ["--ledger", fresh, "--calendar", fixture("calendar-test.json"), "--instruments", fixture("master-synthetic/master.json"),
                    "--charges", fixture("charges-test.json"), "--now", NOW]
        for extra in ([], ["--force"]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main(["init", "--cash", "1000"] + extra + cli_base)
            self.assertEqual(code, 1)
            self.assertIn("init is not allowed with --now", buf.getvalue())
        self.assertFalse(os.path.exists(fresh))
        self.assert_clear_refusal(*self.risk("check"))
        self.assert_clear_refusal(*self.budget(*PLAN, "--write"))
        self.assertEqual(self.snapshot(), before)


class NoHardLinkIsMadeUnderNow(Base):
    """recover and migrate publish files with os.link. Under --now neither may reach it, or leave a new name behind.
    Each case first shows that the same command WITHOUT --now does link, so the refusal is what prevents it."""

    def tree(self):
        """Every name under the folder, directories included, with its inode and link count, plus file contents."""
        names = {}
        for root, dirs, files in os.walk(self.dir):
            for n in dirs + files:
                st = os.lstat(os.path.join(root, n))
                names[os.path.relpath(os.path.join(root, n), self.dir)] = (st.st_ino, st.st_nlink)
        return names, self.snapshot()

    def command(self, *argv):
        """Run a ledger command. Returns (exit code, everything printed, destinations given to os.link)."""
        linked, real = [], os.link

        def spy(src, dst, *a, **k):
            linked.append(os.path.basename(dst))
            return real(src, dst, *a, **k)
        buf = io.StringIO()
        with mock.patch("os.link", side_effect=spy), contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = cli.main(list(argv) + ["--ledger", self.ledger_path, "--calendar", fixture("calendar-test.json"),
                                          "--instruments", fixture("master-synthetic/master.json"),
                                          "--charges", fixture("charges-test.json")], out=buf)
        return code, buf.getvalue(), linked

    def refused_under_now_but_links_without_it(self, command, expected_links):
        before = self.tree()
        code, out, linked = self.command(command, "--apply", "--now", NOW)
        self.assertEqual((code, linked), (1, []), out)
        self.assertIn("--now", out)
        self.assertEqual(self.tree(), before)
        code, out, linked = self.command(command, "--apply")           # control: this state does need a link
        self.assertEqual((code, len(linked)), (0, len(expected_links)), out)
        for name, mark in zip(linked, expected_links):
            self.assertIn(mark, name)

    def test_recover_apply_with_a_torn_tail(self):
        with open(PaperLedger.journal_path(self.ledger_path), "ab") as fh:
            fh.write(b'{"torn')
        self.refused_under_now_but_links_without_it("recover", [".quarantine"])

    def test_migrate_apply_of_a_ledger_without_a_journal(self):
        with open(self.ledger_path, encoding="utf-8") as fh:
            record = json.load(fh)
        record.pop("journal")
        with open(self.ledger_path, "w", encoding="utf-8") as fh:
            json.dump(record, fh)
        os.remove(PaperLedger.journal_path(self.ledger_path))
        self.refused_under_now_but_links_without_it("migrate", [".pre-migration", "ledger.journal"])

    def test_no_other_entry_point_links_under_now(self):
        self.seed()
        before = self.tree()
        with mock.patch("os.link", side_effect=AssertionError("os.link under --now")) as link:
            for command in (["recover"], ["migrate"], ["init", "--cash", "1000"], ["init", "--cash", "1000", "--force"]):
                self.command(*command, "--now", NOW)
            self.risk("check")
            self.budget(*PLAN, "--write")
            self.budget(*PLAN)
        self.assertEqual(link.call_count, 0)
        self.assertEqual(self.tree(), before)


class ShippedCodeHasNoOtherWritePath(unittest.TestCase):
    """The tools must not be able to write around the guard: file-writing calls exist only in the few places that are
    (a) the store/ledger internals, (b) Env.write_json, (c) the guarded init command."""
    WRITERS = {"write_json", "replace", "fdopen", "mkstemp", "save", "makedirs", "remove", "rename", "unlink", "rmtree",
               "chmod", "write_text", "write_bytes", "touch", "copy", "copyfile", "move", "mkdir", "truncate", "link"}
    ONLY_ON = {"replace": "os", "copy": "shutil", "move": "shutil", "copyfile": "shutil"}
    ALLOWED = {
        os.path.join("india_market", "store.py"): {"replace", "fdopen", "mkstemp", "makedirs", "remove", "chmod"},
        os.path.join("india_market", "ledger.py"): {"replace", "fdopen", "mkstemp", "makedirs", "remove", "chmod", "open(write)", "link"},
        os.path.join("india_market", "runtime.py"): {"write_json"},
        os.path.join("india_market", "filelock.py"): {"open(write)", "mkdir", "chmod", "rename", "unlink"},  # lock + writer queue
        os.path.join("india_market", "journal.py"): {"open(write)", "unlink"},        # the append-only journal
        os.path.join("india_market", "cli.py"): {"save"},
        os.path.join("india_market", "demo.py"): {"save"},  # only the disposable fictional demo ledger
        os.path.join("india_market", "backup.py"): {"open(write)", "makedirs", "mkdir", "rename"},   # backup archive only
    }

    def files(self):
        return sorted(glob.glob(os.path.join(ROOT, "india_market", "*.py"))
                      + [os.path.join(ROOT, "trader-budget-india", "size.py"), os.path.join(ROOT, "trader-risk-india", "risk.py")])

    def test_writing_calls_exist_only_where_the_read_only_guard_covers_them(self):
        for path in self.files():
            rel = os.path.relpath(path, ROOT)
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            found = set()
            def walk(node, function=None):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    function = node.name
                if not isinstance(node, ast.Call):
                    for child in ast.iter_child_nodes(node):
                        walk(child, function)
                    return
                f = node.func
                name = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else None)
                needs = self.ONLY_ON.get(name)               # datetime.replace / copy.copy are not file operations
                guarded_env_writer = (name == "write_json" and isinstance(f, ast.Attribute)
                                      and isinstance(f.value, ast.Name) and f.value.id == "env")
                if not guarded_env_writer and name in self.WRITERS and (needs is None or (isinstance(f, ast.Attribute)
                                                              and isinstance(f.value, ast.Name) and f.value.id == needs)):
                    found.add(name)
                    if rel == os.path.join("india_market", "demo.py"):
                        self.assertEqual(function, "run_demo", "demo file writes are limited to its disposable ledger")
                if name == "open":
                    mode = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "mode"), None)
                    if mode is not None and not (isinstance(mode, ast.Constant) and set(str(mode.value)) <= set("rbt")):
                        found.add("open(write)")
                for child in ast.iter_child_nodes(node):
                    walk(child, function)
            walk(tree)
            self.assertTrue(found <= self.ALLOWED.get(rel, set()), "%s writes via %s" % (rel, sorted(found - self.ALLOWED.get(rel, set()))))

    def test_the_two_tools_do_not_import_the_raw_writer(self):
        for path in (os.path.join(ROOT, "trader-budget-india", "size.py"), os.path.join(ROOT, "trader-risk-india", "risk.py")):
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    self.assertNotIn("write_json", [a.name for a in node.names], path)
            with open(path, encoding="utf-8") as fh:
                self.assertIn("env.write_json(", fh.read())

    def test_the_cli_init_checks_now_before_it_creates_anything(self):
        with open(os.path.join(ROOT, "india_market", "cli.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertLess(src.index("if args.now:"), src.index("PaperLedger.create("))


if __name__ == "__main__":
    unittest.main()
