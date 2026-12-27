"""trader-risk as a skill: the risk.py command line, its files, bypass resistance across the code, and its documents.
The rules themselves are tested in test_india_risk.py. (The old US checker is tests/test_risk.py and is untouched.)"""
import ast
import datetime as dt
import glob
import io
import json
import os
import re
import socket
import stat
import subprocess
import sys
import tempfile
import unittest

import india_support
import synthetic_allowance
from india_support import ROOT, fixture
from india_market.clock import FixedClock, parse_ist
from india_market.ledger import PaperLedger, _encode
from india_market.orders import make_order, proposal_document
from india_market.store import write_json
from _load import load

# TEST ONLY: this module uses the synthetic instrument bundle through the command-line tools
setUpModule, tearDownModule = synthetic_allowance.for_module()

risk_cli = load("trader-risk-india", "risk")
SCRIPT = os.path.join(ROOT, "trader-risk-india", "risk.py")
NOW = "2030-03-05 10:00"
T = parse_ist
RULES = {"budget_inr": 1000, "max_loss_per_trade_inr": 60, "max_daily_loss_inr": 120, "min_reward_risk": 1.0}


def sample_order(now=T(NOW), **kw):
    args = dict(qty=8, limit="100", stop="97", target="108", product="INTRADAY", symbol="TCS")
    args.update(kw)
    return make_order(args["symbol"], "BUY", args["product"], args["qty"], args["limit"], now, stop=args["stop"],
                      target=args["target"], price_as_of=now - dt.timedelta(seconds=20), flat_by="15:15")


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.config = os.path.join(self.dir, "config.json")
        with open(self.config, "w", encoding="utf-8") as fh:
            json.dump(RULES, fh)
        self.orders = os.path.join(self.dir, "orders.json")
        self.ledger_path = os.path.join(self.dir, "ledger.json")
        self.flags = ["--dir", self.dir, "--calendar", fixture("calendar-test.json"), "--instruments", fixture("master-synthetic/master.json"),
                      "--charges", fixture("charges-test.json"), "--now", NOW]

    def make_ledger(self, cash="1000"):
        led = PaperLedger.create(cash, T("2030-03-05 09:00"), india_support.test_calendar(), india_support.test_master(),
                                 india_support.test_charges(), path=self.ledger_path)
        led.save()
        return led

    def save_as_legacy(self, led):
        """Write the ledger the way a v1 file looked before integrity records existed (no `integrity` block). The
        trading tools refuse a ledger whose history was recorded without the risk gate, but a legacy file is
        read-only and unattributed, so it is how a position entered without a recorded stop can still be shown."""
        state = led.state
        state.pop("integrity")
        state.pop("journal")
        for leftover in (PaperLedger.journal_path(self.ledger_path), PaperLedger.lock_path(self.ledger_path)):
            if os.path.lexists(leftover):                       # fixture only: a legacy file has no journal beside it
                os.remove(leftover)
        with open(self.ledger_path, "w", encoding="utf-8") as fh:
            json.dump(_encode(state), fh, indent=2)

    def write_orders(self, *orders):
        write_json(self.orders, proposal_document(orders[0], "") if len(orders) == 1 else {
            "schema": 1, "paper_only": True, "disclosure": "", "orders": list(orders)})

    def run_cli(self, *argv, flags=None, writable=False):
        buf = io.StringIO()
        flags, clock = list(flags or self.flags), None
        if writable:
            # a --now session is read-only, so a session that records verdicts is driven by an injected clock instead
            i = flags.index("--now")
            flags, clock = flags[:i] + flags[i + 2:], FixedClock(NOW)
        code = risk_cli.main(list(argv) + flags, clock=clock, out=buf)
        return code, buf.getvalue()

    def read(self, path):
        with open(path, "rb") as fh:
            return fh.read()

    def write_text(self, path, text):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)


class CheckCommand(Base):
    def test_a_passing_proposal(self):
        self.make_ledger()
        self.write_orders(sample_order())
        code, out = self.run_cli("check", writable=True)
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("PAPER TRADING ONLY"))
        self.assertIn("not financial advice", lines[0])
        self.assertTrue(lines[1].startswith("*** UNVERIFIED CHARGE RATES"))
        for text in ("PASS  O", "ok   max_loss      all-in loss at the stop ₹36.05 = price ₹24.00 + buy charges ₹5.94 + sell charges at the stop ₹6.11",
                     "ok   reward_risk   net reward ₹51.90 / all-in risk ₹36.05 = 1.440 after charges", "ok   daily_loss",
                     "ok   max_trades    0 of 2 entries used today", "RESULT: PASS. This holds as of 10:00:00 IST",
                     "nothing has been bought, even on paper"):
            self.assertIn(text, out)
        self.assertTrue(lines[-1].startswith("NOTE: every charge"))

    def test_a_blocked_proposal_lists_every_reason_and_changes_nothing(self):
        self.make_ledger()
        self.write_orders(sample_order(stop="92", target="104"))
        orders_before, config_before, ledger_before = self.read(self.orders), self.read(self.config), self.read(self.ledger_path)
        code, out = self.run_cli("check", writable=True)
        self.assertEqual(code, 2)
        self.assertIn("BLOCK  O", out)
        self.assertIn("FAIL max_loss      [MAX_LOSS_EXCEEDED]", out)
        self.assertIn("FAIL reward_risk   [POOR_RISK_REWARD]", out)
        self.assertIn("RESULT: BLOCKED. Nothing was changed: your stop, size and limits are exactly as you set them.", out)
        self.assertEqual((self.read(self.orders), self.read(self.config), self.read(self.ledger_path)),
                         (orders_before, config_before, ledger_before))
        self.assertEqual(json.loads(orders_before.decode())["orders"][0]["stop"], "92.00")

    def test_the_audit_log_is_private_append_only_and_is_not_an_approval(self):
        self.make_ledger()
        self.write_orders(sample_order())
        self.run_cli("check", writable=True)
        self.run_cli("check", writable=True)
        log = os.path.join(self.dir, "risk.json")
        self.assertEqual(stat.S_IMODE(os.stat(log).st_mode), 0o600)
        doc = json.loads(self.read(log).decode())
        self.assertEqual((doc["schema"], doc["paper_only"], len(doc["verdicts"])), (1, True, 2))
        rec = doc["verdicts"][0]
        self.assertEqual((rec["verdict"], rec["blocks"], rec["max_loss_all_in"]), ("PASS", [], "36.05"))
        self.assertNotIn("approved", json.dumps(doc).lower())
        self.assertEqual([f for f in os.listdir(self.dir) if f.startswith(".state")], [])

    def test_the_log_is_capped_and_no_write_writes_nothing(self):
        self.make_ledger()
        self.write_orders(sample_order())
        log = os.path.join(self.dir, "risk.json")
        self.run_cli("check", "--no-write")
        self.assertFalse(os.path.exists(log))
        write_json(log, {"schema": 1, "paper_only": True, "verdicts": [{"n": i} for i in range(520)]})
        self.run_cli("check", writable=True)
        self.assertEqual(len(json.loads(self.read(log).decode())["verdicts"]), 500)

    def test_a_missing_ledger_is_a_block_not_a_guess(self):
        self.write_orders(sample_order())
        code, out = self.run_cli("check", writable=True)
        self.assertEqual(code, 2)
        self.assertIn("[LEDGER_MISSING]", out)
        self.assertIn("python3 -m india_market init", out)

    def test_two_copies_of_one_proposal(self):
        self.make_ledger()
        o = sample_order()
        self.write_orders(o, dict(o))
        code, out = self.run_cli("check", writable=True)
        self.assertEqual(code, 2)
        self.assertIn("[DUPLICATE_IN_FILE]", out)
        self.assertEqual(out.count("PASS  O"), 1)

    def test_json_output(self):
        self.make_ledger()
        self.write_orders(sample_order())
        code, out = self.run_cli("check", "--json", "--no-write")
        docs = json.loads(out[out.index("["):out.rindex("]") + 1])
        self.assertEqual((code, docs[0]["verdict"], docs[0]["figures"]["max_loss_all_in"][:5]), (0, "PASS", "36.05"))

    def test_bad_input_is_a_plain_error_exit_1(self):
        self.make_ledger()
        for label, writer in (("missing file", lambda: None),
                              ("malformed json", lambda: self.write_text(self.orders, "{not json")),
                              ("not written by the budget", lambda: write_json(self.orders, {"schema": 1, "orders": [sample_order()]})),
                              ("no proposals", lambda: write_json(self.orders, {"schema": 1, "paper_only": True, "orders": []})),
                              ("orders not a list", lambda: write_json(self.orders, {"schema": 1, "paper_only": True, "orders": "x"})),
                              ("credential in file", lambda: write_json(self.orders, {"schema": 1, "paper_only": True, "api_key": "x", "orders": []}))):
            if os.path.exists(self.orders):
                os.remove(self.orders)
            writer()
            code, out = self.run_cli("check", "--no-write")
            self.assertEqual(code, 1, label)
            self.assertIn("error:", out, label)
        self.write_orders(sample_order())
        code, out = self.run_cli("check", "--price", "TCS98", writable=True)
        self.assertEqual(code, 1)
        self.assertIn("should look like TCS=98.50", out)

    def test_the_sample_instrument_master_is_refused_and_announced_first(self):
        self.make_ledger()
        self.write_orders(sample_order())
        flags = [f for f in self.flags]
        i = flags.index("--instruments")
        del flags[i:i + 2]
        code, out = self.run_cli("check", "--no-write", flags=flags)
        self.assertEqual(code, 2)
        self.assertTrue(out.splitlines()[1].startswith("*** INSTRUMENT DATA NOT VERIFIED"))
        self.assertIn("[UNVERIFIED_INSTRUMENT_DATA]", out)


class StatusCommand(Base):
    def test_numbers_and_unknown_risk_are_both_shown(self):
        led = self.make_ledger("5000")
        led.buy("TCS", 8, "100", T("2030-03-05 09:40"), plan={"stop": "97", "target": "108", "fingerprint": "f" * 64})
        led.buy("RELIANCE", 1, "100", T("2030-03-05 09:41"))                                   # entered with no recorded stop
        self.save_as_legacy(led)
        code, out = self.run_cli("status")
        self.assertEqual(code, 0)
        for text in ("market: OPEN | calendar confirmed", "entry window 09:30 to 14:30: inside | flat by 15:15", "entries today: 2 of 2",
                     "open: TCS INTRADAY x8, risk ₹36.05 at its stop ₹97", "no current price given",
                     "open: RELIANCE INTRADAY x1, risk UNKNOWN (no stop was recorded when it was entered)",
                     "room for a new trade today: UNKNOWN until every open position has a recorded stop"):
            self.assertIn(text, out)

    def test_status_with_a_price_values_a_position_below_its_stop(self):
        led = self.make_ledger("5000")
        led.buy("TCS", 8, "100", T("2030-03-05 09:40"), plan={"stop": "97", "target": "108", "fingerprint": "f" * 64})
        self.save_as_legacy(led)
        code, out = self.run_cli("status", "--price", "TCS=90")
        self.assertIn("at the price you gave (₹90.00), which is below its stop", out)

    def test_status_without_a_ledger_says_unknown(self):
        code, out = self.run_cli("status")
        self.assertEqual(code, 0)
        self.assertIn("UNKNOWN", out)
        self.assertIn("python3 -m india_market init", out)


class RunsAsAScript(Base):
    def test_from_another_directory_with_exit_codes(self):
        self.make_ledger()
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH="")
        self.write_orders(sample_order())
        ok = subprocess.run([sys.executable, os.path.join(india_support.HERE, "run_allowing_synthetic.py"), SCRIPT, "check", "--no-write"] + self.flags, cwd=tempfile.gettempdir(), env=env,
                            capture_output=True, text=True)
        self.assertEqual((ok.returncode, "RESULT: PASS" in ok.stdout), (0, True), ok.stderr)
        self.write_orders(sample_order(stop="92", target="104"))
        no = subprocess.run([sys.executable, os.path.join(india_support.HERE, "run_allowing_synthetic.py"), SCRIPT, "check", "--no-write"] + self.flags, cwd=tempfile.gettempdir(), env=env,
                            capture_output=True, text=True)
        self.assertEqual(no.returncode, 2)
        os.remove(self.orders)
        bad = subprocess.run([sys.executable, os.path.join(india_support.HERE, "run_allowing_synthetic.py"), SCRIPT, "check", "--no-write"] + self.flags, cwd=tempfile.gettempdir(), env=env, capture_output=True, text=True)
        self.assertEqual(bad.returncode, 1)


class SanctionedLoader(Base):
    """runtime.Env.open_ledger is the one way tools open the ledger, and it always installs the risk gate."""

    def env(self):
        import argparse
        from india_market.runtime import Env, add_common_args
        p = argparse.ArgumentParser()
        add_common_args(p)
        # --now makes a session read-only, so a session that records entries is driven by an injected clock instead
        flags = list(self.flags)
        del flags[flags.index("--now"):flags.index("--now") + 2]
        return Env(p.parse_args(["--config", self.config] + flags), clock=FixedClock(NOW))

    def test_the_ledger_it_returns_carries_the_gate_and_refuses_an_entry_with_no_plan(self):
        from india_market.errors import OrderRejected
        self.make_ledger()
        led = self.env().open_ledger()
        self.assertIsNotNone(led.entry_gate)
        with self.assertRaises(OrderRejected) as ctx:
            led.buy("TCS", 8, "100", T(NOW), price_as_of=T("2030-03-05 09:59:40"))
        self.assertEqual(ctx.exception.code, "RISK_PLAN_REQUIRED")
        o = sample_order()
        t = led.buy("TCS", 8, "100", T(NOW), price_as_of=T("2030-03-05 09:59:40"),
                    plan={"stop": o["stop"], "target": o["target"], "fingerprint": o["fingerprint"], "flat_by": o["flat_by"]})
        self.assertEqual(t["plan"]["stop"], "97.00")

    def test_the_gate_uses_the_users_own_rules_from_their_config(self):
        from india_market.errors import OrderRejected
        with open(self.config, "w", encoding="utf-8") as fh:
            json.dump(dict(RULES, max_loss_per_trade_inr=30), fh)          # tighter than this trade's 36.05
        self.make_ledger()
        led = self.env().open_ledger()
        o = sample_order()
        with self.assertRaises(OrderRejected) as ctx:
            led.buy("TCS", 8, "100", T(NOW), price_as_of=T("2030-03-05 09:59:40"),
                    plan={"stop": o["stop"], "target": o["target"], "fingerprint": o["fingerprint"], "flat_by": o["flat_by"]})
        self.assertEqual(ctx.exception.code, "MAX_LOSS_EXCEEDED")

    def test_missing_ledger(self):
        from india_market.errors import IndiaMarketError
        env = self.env()
        self.assertIsNone(env.open_ledger(missing_ok=True))
        with self.assertRaises(IndiaMarketError) as ctx:
            env.open_ledger()
        self.assertIn("python3 -m india_market init", str(ctx.exception))

    def test_a_damaged_ledger_is_an_error_not_an_empty_one(self):
        from india_market.errors import LedgerError
        self.make_ledger()
        doc = json.loads(self.read(self.ledger_path).decode())
        doc["cash"] = "99999.00"
        with open(self.ledger_path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        with self.assertRaises(LedgerError):
            self.env().open_ledger()


SOURCES = ([os.path.join(ROOT, "trader-risk-india", "risk.py"), os.path.join(ROOT, "trader-budget-india", "size.py")]
           + sorted(glob.glob(os.path.join(ROOT, "india_market", "*.py"))))
FORBIDDEN = {"socket", "ssl", "http", "urllib3", "requests", "httpx", "aiohttp", "ftplib", "smtplib", "telnetlib", "xmlrpc", "asyncio",
             "subprocess", "ctypes", "multiprocessing", "webbrowser", "pickle", "importlib"}


def parse(path):
    with open(path, encoding="utf-8") as fh:
        return ast.parse(fh.read(), feature_version=(3, 8))


class BypassResistance(unittest.TestCase):
    """The ledger is the chokepoint. These checks make sure no shipped code path can record an entry around it."""

    def calls(self):
        for path in SOURCES:
            for node in ast.walk(parse(path)):
                if isinstance(node, ast.Call):
                    yield path, node

    def test_only_manual_record_trade_calls_the_gated_buy_and_squareoff_is_never_called(self):
        cli_buy_calls = []
        demo_buy_calls = []
        gated_loader_calls = []

        def walk(node, function=None):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                function = node.name
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "buy":
                    self.assertIsInstance(node.func.value, ast.Name)
                    if path.endswith(os.path.join("india_market", "cli.py")):
                        cli_buy_calls.append((node, function))
                        self.assertEqual(function, "_record_trade")
                        self.assertEqual(node.func.value.id, "led")
                    elif path.endswith(os.path.join("india_market", "demo.py")):
                        demo_buy_calls.append((node, function))
                        self.assertEqual(function, "run_demo")
                        self.assertEqual(node.func.value.id, "ledger")
                    else:
                        self.fail("%s calls .buy() outside the sanctioned CLI or isolated demo" % path)
                elif node.func.attr == "open_ledger" and path.endswith(os.path.join("india_market", "cli.py")):
                    gated_loader_calls.append((node, function))
                    self.assertTrue(path.endswith(os.path.join("india_market", "cli.py")), path)
                    self.assertEqual(function, "_record_trade")
                    self.assertIsInstance(node.func.value, ast.Name)
                    self.assertEqual(node.func.value.id, "env")
                else:
                    self.assertNotEqual(node.func.attr, "squareoff_intraday",
                                        "%s calls .squareoff_intraday()" % path)
            for child in ast.iter_child_nodes(node):
                walk(child, function)

        for path in SOURCES:
            walk(parse(path))
        # Normal entry writes still use Env.open_ledger. Demo writes are confined to
        # run_demo's private allowlist and disposable ledger, never to normal commands.
        self.assertEqual(len(gated_loader_calls), 1)
        self.assertEqual(len(cli_buy_calls), 2)
        self.assertEqual(len(demo_buy_calls), 3)

    def test_only_the_sanctioned_loader_builds_a_gated_ledger_and_only_it_and_the_read_only_cli_open_one(self):
        demo_creates = []

        def walk(path, node, function=None):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                function = node.name
            if isinstance(node, ast.Call):
                f = node.func
                is_ledger_ctor = (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name)
                                  and f.value.id == "PaperLedger" and f.attr in ("load", "create"))
                if any(k.arg == "entry_gate" for k in node.keywords):
                    if path.endswith(os.path.join("india_market", "runtime.py")):
                        self.assertEqual(function, "open_ledger")
                    elif path.endswith(os.path.join("india_market", "demo.py")):
                        self.assertEqual(function, "run_demo")
                        self.assertTrue(is_ledger_ctor and f.attr == "create")
                        self.assertTrue(any(isinstance(n, ast.Name) and n.id == "gate" for n in ast.walk(node)))
                        demo_creates.append(node)
                    else:
                        self.fail("%s builds a gated ledger outside the sanctioned loader or isolated demo" % path)
                if is_ledger_ctor:
                    allowed = (path.endswith(os.path.join("india_market", "runtime.py")) or
                               path.endswith(os.path.join("india_market", "cli.py")) or
                               (path.endswith(os.path.join("india_market", "demo.py")) and
                                f.attr == "create" and function == "run_demo"))
                    self.assertTrue(allowed, path)
            for child in ast.iter_child_nodes(node):
                walk(path, child, function)

        for path in SOURCES:
            walk(path, parse(path))
        self.assertEqual(len(demo_creates), 1)

    def test_command_line_trade_recording_is_limited_to_manual_entry_and_exit(self):
        from india_market import cli
        parser = cli.build_parser()
        names = set(parser._subparsers._group_actions[0].choices)
        self.assertEqual(names, {"demo", "status", "entry", "exit", "costs", "init", "portfolio", "history",
                                 "verify", "recover", "migrate", "backup"})

    def test_no_network_process_or_dynamic_code_in_any_of_it(self):
        for path in SOURCES:
            for node in ast.walk(parse(path)):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    names = [node.module]
                for n in names:
                    self.assertNotIn(n.split(".")[0], FORBIDDEN, "%s imports %s" % (path, n))
                    self.assertFalse(n.startswith("urllib") and n != "urllib.parse", path)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, {"eval", "exec", "compile", "__import__"}, path)
        pattern = re.compile(r"https?://|wss?://|api\.groww|groww\.in|alpaca|place_stock_order|place_order|order_endpoint", re.I)
        for path in SOURCES:
            with open(path, encoding="utf-8") as fh:
                self.assertIsNone(pattern.search(fh.read()), path)

    def test_the_risk_command_has_no_switch_for_anything_dangerous(self):
        parser = risk_cli.build_parser()
        flags = set(f for p in [parser] + list(parser._subparsers._group_actions[0].choices.values()) for a in p._actions for f in a.option_strings)
        self.assertIn("--orders", flags)
        for flag in flags:
            self.assertIsNone(re.search(r"key|token|pass|secret|broker|live|margin|leverage|short|send|submit|url|host|paper|force|skip|ignore|override|relax",
                                        flag, re.I), flag)

    def test_no_network_calls_are_possible_at_runtime(self):
        attempts, saved = [], (socket.socket.connect, socket.create_connection, socket.getaddrinfo, socket.gethostbyname)

        def trap(*a, **k):
            attempts.append(a[:2])
            raise AssertionError("network access attempted")
        socket.socket.connect = socket.create_connection = socket.getaddrinfo = socket.gethostbyname = trap
        try:
            case = CheckCommand("test_a_passing_proposal")
            case.setUp()
            case.make_ledger()
            case.write_orders(sample_order())
            case.run_cli("check", writable=True)
            case.run_cli("status")
        finally:
            socket.socket.connect, socket.create_connection, socket.getaddrinfo, socket.gethostbyname = saved
        self.assertEqual(attempts, [])


def source(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
        return fh.read()


class SkillDocument(unittest.TestCase):
    def test_the_shared_safety_block_is_untouched_and_the_india_rules_override_it_visibly(self):
        doc = source("trader-risk-india", "SKILL.md")
        entry, exit_ = source("trader-entry", "SKILL.md"), source("trader-exit", "SKILL.md")
        tail = lambda t: t[t.index("## Safety"):]
        self.assertEqual(tail(doc), tail(entry))
        self.assertEqual(tail(doc), tail(exit_))
        self.assertEqual(doc.count("## Safety"), 1)
        override = doc.index("## India pack rules")
        self.assertLess(override, doc.index("## Safety"))
        text = " ".join(doc[override:doc.index("## Safety")].split())
        for phrase in ("There is no live mode", "no broker connection", "No configuration allows margin", "Entries are recorded only through the paper ledger's risk gate",
                       "legacy `check.py`", "Do not use it"):
            self.assertIn(phrase, text)

    def test_documented_block_codes_all_exist_in_the_code(self):
        doc = source("trader-risk-india", "SKILL.md")
        code_text = source("india_market", "risk.py") + source("india_market", "instruments.py")
        codes = set(re.findall(r"`([A-Z][A-Z_]{5,})`", doc))
        self.assertGreater(len(codes), 30)
        for c in codes:
            self.assertIn('"%s"' % c, code_text, c)

    def test_every_code_the_rules_can_emit_is_documented(self):
        doc = source("trader-risk-india", "SKILL.md")
        emitted = set(re.findall(r'_f\("[a-z_]+", False, "([A-Z_]+)"', source("india_market", "risk.py")))
        emitted |= set(re.findall(r'code = "([A-Z_]+)"', source("india_market", "risk.py")))
        for c in emitted:
            self.assertIn("`%s`" % c, doc, "undocumented block code %s" % c)

    def test_the_document_makes_no_unbuilt_claims_and_keeps_the_basics(self):
        text = " ".join(source("trader-risk-india", "SKILL.md").split())
        for phrase in ("not financial advice", "never edits a proposal", "A PASS holds for this moment only",
                       "Unknown is not zero", "Without a price a gap through the stop is not captured"):
            self.assertIn(phrase, text)
        self.assertNotIn("\u2014", text)
        self.assertNotRegex(text.lower(), r"risk-free|guaranteed profit|guaranteed return|cannot lose|can't lose|no risk\b")

    def test_the_legacy_us_checker_is_still_there_for_the_unadapted_broker_tests(self):
        self.assertTrue(os.path.isfile(os.path.join(ROOT, "trader-risk", "check.py")))


if __name__ == "__main__":
    unittest.main()
