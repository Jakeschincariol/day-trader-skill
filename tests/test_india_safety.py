"""Paper-only guarantees, enforced and tested in code (not just in prompts):
no network, no broker, no credentials, no order endpoints, no live switch."""
import ast
import contextlib
import glob
import inspect
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import unittest

import india_support
from india_support import ROOT, fixture
import india_market
from india_market import cli, ledger as ledger_module
from india_market.clock import FixedClock, parse_ist
from india_market.ledger import PaperLedger

PKG = os.path.join(ROOT, "india_market")
SOURCES = sorted(glob.glob(os.path.join(PKG, "*.py")))
DATA = sorted(glob.glob(os.path.join(PKG, "data", "*.json")))

FORBIDDEN_MODULES = {
    "socket", "ssl", "http", "urllib3", "requests", "httpx", "aiohttp", "ftplib", "smtplib", "imaplib", "poplib",
    "telnetlib", "xmlrpc", "asyncio", "subprocess", "ctypes", "multiprocessing", "webbrowser", "paramiko",
    "websocket", "websockets", "selectors", "socketserver", "wsgiref", "pickle", "marshal", "importlib", "shelve",
}
FORBIDDEN_FROM = {("urllib", "request"), ("urllib", "error"), ("urllib", "response"), ("urllib", "robotparser")}
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__", "open_connection"}
FORBIDDEN_ATTRS = {("os", "system"), ("os", "popen"), ("os", "execv"), ("os", "execl"), ("os", "execvp"),
                   ("os", "spawnl"), ("os", "spawnv"), ("os", "fork"), ("os", "startfile")}
BAD_WORDS = re.compile(r"live|broker|submit|place|http|send|connect|socket|api_?key|token|credential|margin|"
                       r"leverage|short|options|futures", re.I)


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def imports_of(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                yield a.name, None
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            for a in node.names:
                yield node.module, a.name


class StaticGuarantees(unittest.TestCase):
    def test_sources_exist(self):
        self.assertGreaterEqual(len(SOURCES), 9)

    def test_no_network_or_process_imports(self):
        for path in SOURCES:
            tree = ast.parse(read(path))
            for module, name in imports_of(tree):
                top = module.split(".")[0]
                self.assertNotIn(top, FORBIDDEN_MODULES, "%s imports %s" % (os.path.basename(path), module))
                self.assertNotIn((module, name), FORBIDDEN_FROM, "%s imports %s.%s" % (path, module, name))
                if module == "urllib":
                    self.assertNotIn(name, {"request", "error", "response", "robotparser"}, path)

    def test_only_urllib_parse_is_used_if_urllib_at_all(self):
        for path in SOURCES:
            for module, name in imports_of(ast.parse(read(path))):
                if module.split(".")[0] == "urllib":
                    self.assertEqual(module, "urllib.parse", path)

    def test_no_dynamic_code_or_process_calls(self):
        for path in SOURCES:
            for node in ast.walk(ast.parse(read(path))):
                if isinstance(node, ast.Call):
                    f = node.func
                    if isinstance(f, ast.Name):
                        self.assertNotIn(f.id, FORBIDDEN_CALLS, "%s calls %s" % (path, f.id))
                    if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
                        self.assertNotIn((f.value.id, f.attr), FORBIDDEN_ATTRS, path)

    def test_no_urls_hostnames_or_order_endpoints_in_code(self):
        patterns = re.compile(r"https?://|ftp://|wss?://|api\.groww|groww\.in|alpaca|place_stock_order|place_order|"
                              r"/orders?\b|order_endpoint", re.I)
        for path in SOURCES:
            text = read(path)
            self.assertIsNone(patterns.search(text), "%s mentions a URL or order endpoint" % path)

    def test_data_files_hold_no_credential_like_keys(self):
        self.assertGreaterEqual(len(DATA), 3)
        for path in DATA:
            def walk(obj):
                if isinstance(obj, dict):
                    for k, v in obj.items():
                        self.assertIsNone(ledger_module._CREDENTIAL_KEY.search(k), "%s has key %s" % (path, k))
                        walk(v)
                elif isinstance(obj, list):
                    for v in obj:
                        walk(v)
            walk(json.loads(read(path)))

    def test_importing_the_package_loads_no_network_module(self):
        code = ("import sys, india_market, india_market.ledger, india_market.cli, india_market.charges;"
                "bad=[m for m in ('socket','ssl','http','http.client','urllib.request','requests','subprocess') if m in sys.modules];"
                "print(','.join(bad))")
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                             env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH="")).stdout.strip()
        self.assertEqual(out, "", "network-capable modules were loaded: %s" % out)


class ApiSurface(unittest.TestCase):
    def test_paper_only_is_a_constant_not_a_switch(self):
        self.assertIs(india_market.PAPER_ONLY, True)
        for fn in (PaperLedger.__init__, PaperLedger.create, PaperLedger.load):
            names = set(inspect.signature(fn).parameters)
            self.assertFalse(names & {"paper", "live", "paper_only", "dry_run", "real", "broker", "mode",
                                      "margin", "leverage", "allow_short", "allow_margin", "enforce_session"}, names)

    def test_no_public_name_suggests_live_trading_or_a_connection(self):
        public = [n for n in dir(PaperLedger) if not n.startswith("_")]
        public += [n for m in (ledger_module, cli) for n in dir(m) if not n.startswith("_")
                   and getattr(getattr(m, n), "__module__", "").startswith("india_market")]
        for name in public:
            self.assertIsNone(BAD_WORDS.search(name), "public name %r suggests a live/broker capability" % name)

    def test_products_are_only_the_two_cash_ones(self):
        from india_market.charges import PRODUCTS
        self.assertEqual(sorted(PRODUCTS), ["DELIVERY", "INTRADAY"])

    def test_cli_has_no_order_sending_or_credential_options(self):
        parser = cli.build_parser()
        parsers = [parser] + list(parser._subparsers._group_actions[0].choices.values())
        flags = set(f for p in parsers for a in p._actions for f in a.option_strings)
        self.assertIn("--ledger", flags)
        for flag in flags:
            self.assertIsNone(re.search(r"key|token|pass|secret|broker|live|margin|leverage|short|send|submit|url|host",
                                        flag, re.I), "CLI option %s suggests a live capability" % flag)
        self.assertIn("paper", parser.format_help().lower())


class NoNetworkAtRuntime(unittest.TestCase):
    """Run a complete session with the socket layer booby-trapped."""

    def setUp(self):
        self.attempts = []
        self.saved = (socket.socket.connect, socket.create_connection, socket.getaddrinfo, socket.gethostbyname)

        def trap(*a, **k):
            self.attempts.append(a[:2])
            raise AssertionError("network access attempted: %r" % (a[:2],))
        socket.socket.connect, socket.create_connection, socket.getaddrinfo, socket.gethostbyname = trap, trap, trap, trap

    def tearDown(self):
        socket.socket.connect, socket.create_connection, socket.getaddrinfo, socket.gethostbyname = self.saved

    def test_full_ledger_session_makes_no_network_calls(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "l.json")
        cal, master, cfg = india_support.test_calendar(), india_support.test_master(), india_support.test_charges()
        led = PaperLedger.create("1000", parse_ist("2030-03-05 09:00"), cal, master, cfg, path=path)
        led.buy("RELIANCE", 1, "500", parse_ist("2030-03-05 10:00"))
        led.mark_to_market({"RELIANCE": "505"})
        led.squareoff_intraday({"RELIANCE": "505"}, parse_ist("2030-03-05 15:00"))
        led.save()
        PaperLedger.load(path, cal, master, cfg).verify()
        self.assertEqual(self.attempts, [])

    def test_cli_session_makes_no_network_calls(self):
        d = tempfile.mkdtemp()
        base = ["--ledger", os.path.join(d, "l.json"), "--calendar", fixture("calendar-test.json"),
                "--instruments", fixture("master-synthetic/master.json"), "--charges", fixture("charges-test.json")]
        for argv in (["status"], ["init", "--cash", "1000"], ["portfolio"], ["history"],
                     ["costs", "--qty", "1", "--buy", "500", "--sell", "512"]):
            with contextlib.redirect_stdout(io.StringIO()):
                cli.main(argv + base + ["--now", "2030-03-05 10:00"])
        self.assertEqual(self.attempts, [])

    def test_the_trap_really_traps(self):
        with self.assertRaises(AssertionError):
            socket.create_connection(("example.com", 80))
        self.assertEqual(len(self.attempts), 1)


class CommandLine(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.ledger = os.path.join(self.dir, "l.json")
        self.base = ["--ledger", self.ledger, "--calendar", fixture("calendar-test.json"),
                     "--instruments", fixture("master-synthetic/master.json"), "--charges", fixture("charges-test.json")]

    def run_cli(self, *argv, now="2030-03-05 10:00"):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            if argv and argv[0] == "init":
                # init creates the ledger file, which a --now session may not do (it is read-only), so the clock is
                # injected here instead; every other command is still run with --now exactly as before
                code = cli.main(list(argv) + self.base, clock=FixedClock(now))
            else:
                code = cli.main(list(argv) + self.base + ["--now", now])
        return code, buf.getvalue()

    def populate(self):
        """Trades go in through the library (the only way left), never through this command line."""
        led = PaperLedger.load(self.ledger, india_support.test_calendar(), india_support.test_master(), india_support.test_charges())
        led.buy("RELIANCE", 1, "500", parse_ist("2030-03-05 10:00"))
        led.sell("RELIANCE", 1, "506", parse_ist("2030-03-05 11:00"))
        led.save()

    def test_read_only_session_and_exit_codes(self):
        self.assertEqual(self.run_cli("init", "--cash", "1000")[0], 0)
        self.assertEqual(self.run_cli("init", "--cash", "1000")[0], 1)                 # refuses to overwrite
        self.populate()
        code, out = self.run_cli("portfolio")
        self.assertEqual(code, 0)
        self.assertIn("₹994.01", out)
        self.assertIn("-₹5.99", out)
        code, out = self.run_cli("history")
        self.assertIn("SELL 1 x RELIANCE @ ₹506.00", out)

    def test_this_command_line_cannot_record_trades_at_all(self):
        # buy/sell/squareoff used to exist here and bypassed every risk rule; they are gone, not disabled
        self.run_cli("init", "--cash", "1000")
        for argv in (["buy", "RELIANCE", "1", "500"], ["sell", "RELIANCE", "1", "500"], ["squareoff", "--price", "RELIANCE=500"]):
            with self.assertRaises(SystemExit) as ctx, contextlib.redirect_stderr(io.StringIO()):
                cli.main(argv + self.base + ["--now", "2030-03-05 10:00"])
            self.assertEqual(ctx.exception.code, 2, argv[0])
        led = PaperLedger.load(self.ledger, india_support.test_calendar(), india_support.test_master(), india_support.test_charges())
        self.assertEqual((led.trades(), str(led.cash)), ([], "1000.00"))

    def test_costs_command(self):
        code, out = self.run_cli("costs", "--qty", "1", "--buy", "500", "--sell", "512")
        self.assertEqual(code, 0)
        self.assertIn("break-even sell price ₹512.00", out)

    def test_status_and_missing_ledger(self):
        code, out = self.run_cli("status", now="2030-03-05 10:00")
        self.assertIn("OPEN", out)
        self.assertEqual(self.run_cli("portfolio")[0], 1)  # no ledger yet: a clear error, not a crash

    def test_cli_warns_when_using_sample_or_unverified_data(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(["status", "--now", "2026-12-17 10:00"])
        self.assertIn("SAMPLE", buf.getvalue())
        self.assertIn("NOT VERIFIED", buf.getvalue())
        self.assertIn("UNVERIFIED CHARGE RATES", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
