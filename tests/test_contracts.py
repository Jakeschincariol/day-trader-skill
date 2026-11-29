"""The JSON files the skills pass to each other (SCHEMAS.md): every writer stamps "schema": 1,
every reader accepts a file without the key, and refuses a newer or malformed one by name."""

import glob
import importlib.util
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest import mock

from _load import load, ROOT, FIX

scan = load("trader-scanner", "scan")
entry = load("trader-entry", "entry")
exitp = load("trader-exit", "exit")
size = load("trader-budget", "size")
check = load("trader-risk", "check")
ticket = load("trader-broker", "ticket")
alerts = load("trader-alerts", "alerts")
news = load("trader-news", "news")
facts = load("trader-analyst", "facts")
ptr = load("trader-pelosi", "ptr")

CFG_PATH = os.path.join(ROOT, "trader-budget", "config.example.json")
PLAN_PATH = os.path.join(FIX, "trader-budget", "plan-tsla.json")          # an old file: no "schema"
ORDERS_PATH = os.path.join(FIX, "trader-risk", "orders-tsla.json")        # an old file: no "schema"
TARGETS_PATH = os.path.join(FIX, "trader-budget", "berkshire-q2-2026-top5.json")
TSLA = os.path.join(FIX, "trader-entry", "TSLA-2026-10-19-5m.json")
WALL = os.path.join(FIX, "trader-scanner", "wall5m-2026-10-19.json.gz")
DAILY = os.path.join(FIX, "trader-scanner", "daily-spark-2026-10-19.json")
QDIR = os.path.join(FIX, "trader-alerts")
PTR_TEXT = os.path.join(FIX, "trader-pelosi", "ptr-20035143.txt")
NOW = "2026-10-19 10:15"
TODAY = "2026-10-19"

MODULES = {"scan": scan, "entry": entry, "exit": exitp, "size": size, "check": check, "ticket": ticket,
           "alerts": alerts, "news": news, "facts": facts, "ptr": ptr}
BAD_VALUES = [True, False, 0, -1, "1", 1.5, None, [1]]


def run(mod, argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = mod.main(argv)
    return code, out.getvalue(), err.getvalue()


def read(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)


class Dir(unittest.TestCase):
    """A scratch project folder; every path is explicit so messages can be matched."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        self.p = {k: os.path.join(self.d, v) for k, v in {
            "config": "config.json", "watchlist": "watchlist.json", "entry": "entry.json", "plan": "plan.json",
            "orders": "orders.json", "risk": "state/risk.json", "prices": "prices.json",
            "portfolio": "portfolio.json", "state": "state/broker.json"}.items()}
        shutil.copy(CFG_PATH, self.p["config"])

    def pipeline(self, strip=False):
        """entry -> plan -> orders -> risk, with the real scripts. Returns the ticket.py show --json result."""
        P = self.p
        self.assertEqual(run(entry, ["check", "TSLA", "--offline", TSLA, "--now", NOW, "--write", P["entry"],
                                     "--config", P["config"]])[0], 0)
        code, _, err = run(exitp, ["plan", "--from", P["entry"], "--stop", "or-mid", "--target", "1R",
                                   "--now", "2026-10-19 10:16", "--write", P["plan"], "--config", P["config"]])
        self.assertEqual(code, 0, err)
        code, _, err = run(size, ["--plan", P["plan"], "--config", P["config"], "--portfolio", P["portfolio"],
                                  "--now", NOW, "--write", P["orders"]])
        self.assertEqual(code, 0, err)
        code, _, err = run(check, ["--orders", P["orders"], "--config", P["config"], "--portfolio", P["portfolio"],
                                   "--prices", P["prices"], "--state", P["state"], "--now", NOW, "--out", P["risk"]])
        self.assertEqual(code, 0, err)
        return code


def ticket_show(p, now=NOW):
    return run(ticket, ["show", "--json", "--orders", p["orders"], "--config", p["config"], "--risk", p["risk"],
                        "--state", p["state"], "--now", now])


class WritersStampTheVersion(Dir):
    def test_scanner_orb_and_daily(self):
        code, _, err = run(scan, ["orb", "--offline", WALL, "--now", NOW, "--min-price", "0", "--out",
                                  self.p["watchlist"]])
        self.assertEqual(code, 0, err)
        doc = read(self.p["watchlist"])
        self.assertEqual((doc["schema"], doc["mode"]), (1, "orb"))
        self.assertNotIn("schema", doc["hits"][0])
        code, _, err = run(scan, ["daily", "--offline", DAILY, "--now", "2026-10-19 09:00", "--out",
                                  self.p["watchlist"]])
        self.assertIn(code, (0, 1), err)
        doc = read(self.p["watchlist"])
        self.assertEqual((doc["schema"], doc["mode"]), (1, "daily"))

    def test_entry_and_plan(self):
        self.pipeline()
        self.assertEqual(read(self.p["entry"])["schema"], 1)
        plan = read(self.p["plan"])
        self.assertEqual(plan["schema"], 1)
        self.assertEqual(plan["stop"], 358.32)

    def test_exit_json_output_carries_it_too(self):
        code, text, _ = run(exitp, ["plan", "--symbol", "TSLA", "--entry", "364.18", "--or-high", "362.18",
                                    "--or-low", "354.47", "--date", TODAY, "--json", "--now", NOW])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text)["schema"], 1)

    def test_orders_in_plan_mode_and_weights_mode(self):
        self.pipeline()
        doc = read(self.p["orders"])
        self.assertEqual(doc["schema"], 1)
        for o in doc["orders"]:
            self.assertNotIn("schema", o)
        w = os.path.join(self.d, "w-orders.json")
        frac = os.path.join(self.d, "fractional.json")
        write(frac, dict(read(CFG_PATH), fractional=True))
        code, _, err = run(size, ["--targets", TARGETS_PATH, "--config", frac, "--budget", "5000",
                                  "--now", NOW, "--write", w])
        self.assertEqual(code, 0, err)
        doc = read(w)
        self.assertEqual(doc["schema"], 1)
        self.assertGreater(len(doc["orders"]), 1)
        for o in doc["orders"]:
            self.assertNotIn("schema", o)

    def test_risk_record(self):
        self.pipeline()
        rec = read(self.p["risk"])
        self.assertEqual(rec["schema"], 1)
        self.assertEqual(rec["results"][0]["verdict"], "PASS")
        self.assertNotIn("schema", rec["results"][0])

    def test_prices_and_the_merge_keeps_what_was_there(self):
        pr = self.p["prices"]
        code, _, err = run(alerts, ["quote", "AAPL", "KO", "--offline", QDIR, "--write", pr,
                                    "--now", "2026-10-13T20:00:01Z"])
        self.assertEqual(code, 0, err)
        self.assertEqual(read(pr)["schema"], 1)
        # an old file without the key, with an extra top-level key, is merged and stamped
        old = read(pr)
        del old["schema"]
        old["my_note"] = "keep me"
        write(pr, old)
        run(alerts, ["quote", "BAC", "--offline", QDIR, "--write", pr])
        doc = read(pr)
        self.assertEqual(doc["schema"], 1)
        self.assertEqual(sorted(doc["prices"]), ["AAPL", "BAC", "KO"])

    def test_broker_state_portfolio_and_flatten(self):
        self.pipeline()
        P = self.p
        base = ["--orders", P["orders"], "--config", P["config"], "--risk", P["risk"], "--state", P["state"],
                "--now", NOW]
        self.assertEqual(run(ticket, ["approve", "--index", "1", "--reply", "yes"] + base)[0], 0)
        self.assertEqual(read(P["state"])["schema"], 1)
        code, _, err = run(ticket, ["result", "--index", "1", "--status", "placed", "--filled-qty", "8",
                                    "--filled-price", "364.18", "--portfolio", P["portfolio"]] + base)
        self.assertEqual(code, 0, err)
        state = read(P["state"])
        self.assertEqual(state["schema"], 1)
        self.assertEqual(list(state)[0], "schema")
        pf = read(P["portfolio"])
        self.assertEqual(pf["schema"], 1)
        self.assertNotIn("schema", pf["positions"][0])
        flat = os.path.join(self.d, "flat.json")
        code, _, err = run(ticket, ["flatten", "--symbol", "TSLA", "--portfolio", P["portfolio"], "--plan", P["plan"],
                                    "--config", P["config"], "--orders", flat, "--now", NOW])
        self.assertEqual(code, 0, err)
        doc = read(flat)
        self.assertEqual(doc["schema"], 1)
        self.assertNotIn("schema", doc["orders"][0])
        self.assertEqual(run(ticket, ["decline", "--index", "1", "--reply", "no"] + base)[0], 0)
        self.assertEqual(read(P["state"])["schema"], 1)

    def test_fill_command(self):
        code, _, err = run(ticket, ["fill", "--symbol", "TSLA", "--side", "buy", "--qty", "8", "--price", "364.18",
                                    "--date", TODAY, "--now", NOW, "--portfolio", self.p["portfolio"],
                                    "--config", self.p["config"], "--state", self.p["state"]])
        self.assertEqual(code, 0, err)
        self.assertEqual(read(self.p["portfolio"])["schema"], 1)
        self.assertEqual(read(self.p["state"])["schema"], 1)


class UnknownKeysSurvive(Dir):
    def test_portfolio_and_broker_log_keep_keys_they_do_not_know(self):
        P = self.p
        write(P["portfolio"], {"cash": 3000, "owner": "me", "positions": [
            {"ticker": "KO", "shares": 2, "name": "Coca-Cola", "tag": "core",
             "lots": [{"id": "KO-1", "date": "2026-10-01", "shares": 2, "cost": 180.0}]}]})
        write(P["state"], {"orders": [], "note_to_self": "x"})
        code, _, err = run(ticket, ["fill", "--symbol", "TSLA", "--side", "buy", "--qty", "1", "--price", "100",
                                    "--date", TODAY, "--now", NOW, "--portfolio", P["portfolio"],
                                    "--config", P["config"], "--state", P["state"]])
        self.assertEqual(code, 0, err)
        pf = read(P["portfolio"])
        self.assertEqual((pf["schema"], pf["owner"]), (1, "me"))
        self.assertEqual(pf["positions"][0]["tag"], "core")
        self.assertEqual(pf["positions"][0]["name"], "Coca-Cola")
        self.assertEqual(read(P["state"])["note_to_self"], "x")

    def test_a_document_key_never_changes_an_order_fingerprint(self):
        orders = read(ORDERS_PATH)
        stamped = dict(orders, schema=1)
        fp = [check.fingerprint(o) for o in orders["orders"]]
        self.assertEqual(fp, [check.fingerprint(o) for o in stamped["orders"]])
        self.assertEqual(fp, [ticket.fingerprint(o) for o in orders["orders"]])
        self.assertNotIn("schema", check.ALPACA_FIELDS)
        self.assertNotIn("schema", ticket.ALPACA_FIELDS)
        # and the one the real pipeline writes matches what trader-risk recorded
        self.pipeline()
        doc = read(self.p["orders"])
        res = read(self.p["risk"])["results"][0]
        self.assertEqual(res["fingerprint"], ticket.fingerprint(doc["orders"][0]))


class TheChain(Dir):
    """exit plan -> budget size -> risk check -> broker ticket show."""

    def ready(self):
        code, text, err = ticket_show(self.p)
        self.assertEqual(code, 0, err + text)
        out = json.loads(text)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0]["ready"], out[0]["status"])
        self.assertTrue(out[0]["status"].startswith("READY"), out[0]["status"])
        return out[0]

    def test_ready_with_the_schema_keys_present(self):
        self.pipeline()
        for k in ("entry", "plan", "orders", "risk"):
            self.assertEqual(read(self.p[k])["schema"], 1, k)
        t = self.ready()
        self.assertEqual(t["tool_input"]["qty"], "8")
        self.assertNotIn("schema", t["tool_input"])

    def test_ready_with_old_files_that_lack_the_key(self):
        self.pipeline()
        for k in ("entry", "plan", "orders", "risk"):
            doc = read(self.p[k])
            del doc["schema"]
            write(self.p[k], doc)
        self.ready()                                           # the old risk.json, as is
        # and re-run size, check and ticket from an old plan and an old config
        write(self.p["plan"], read(PLAN_PATH))
        self.assertNotIn("schema", read(self.p["plan"]))
        write(self.p["config"], read(CFG_PATH))
        code, _, err = run(size, ["--plan", self.p["plan"], "--config", self.p["config"], "--portfolio",
                                  self.p["portfolio"], "--now", NOW, "--write", self.p["orders"]])
        self.assertEqual(code, 0, err)
        self.assertEqual(run(check, ["--orders", self.p["orders"], "--config", self.p["config"], "--portfolio",
                                     self.p["portfolio"], "--prices", self.p["prices"], "--state", self.p["state"],
                                     "--now", NOW, "--out", self.p["risk"]])[0], 0)
        self.ready()

    def test_the_old_fixture_orders_file_still_checks_and_tickets(self):
        shutil.copy(ORDERS_PATH, self.p["orders"])
        self.assertNotIn("schema", read(self.p["orders"]))
        code, _, err = run(check, ["--orders", self.p["orders"], "--config", self.p["config"], "--portfolio",
                                   self.p["portfolio"], "--prices", self.p["prices"], "--state", self.p["state"],
                                   "--now", NOW, "--out", self.p["risk"]])
        self.assertEqual(code, 0, err)
        self.ready()

    def test_a_new_risk_file_still_readies_an_old_orders_file(self):
        # the order fingerprint ignores the document keys, so schema on one file and not the other is fine
        self.pipeline()
        doc = read(self.p["orders"])
        del doc["schema"]
        write(self.p["orders"], doc)
        self.ready()

    def test_approve_then_a_second_show_is_done_not_ready(self):
        self.pipeline()
        P = self.p
        base = ["--orders", P["orders"], "--config", P["config"], "--risk", P["risk"], "--state", P["state"],
                "--now", NOW]
        self.assertEqual(run(ticket, ["approve", "--index", "1", "--reply", "yes"] + base)[0], 0)
        code, text, _ = ticket_show(P)
        self.assertEqual(code, 1)
        self.assertIn("APPROVED", json.loads(text)[0]["status"])


class EveryReaderRefusesWhatItCannotRead(Dir):
    """A file with a newer or malformed "schema" stops the reader, by file name, in the reader's own words."""

    def setUp(self):
        super().setUp()
        P = self.p
        self.pipeline()
        write(P["watchlist"], {"hits": [{"symbol": "TSLA", "setups": ["orb"], "price": 364.18}]})
        write(P["portfolio"], {"cash": 5000, "positions": [{"ticker": "KO", "shares": 1}]})
        write(P["prices"], {"as_of": "2026-10-19T14:15:00Z", "prices": {"TSLA": 364.0}})
        write(P["state"], {"orders": []})
        self.empty = os.path.join(self.d, "empty")
        os.makedirs(self.empty)
        self.text = os.path.join(self.d, "cfg-less")

    def cases(self):
        """(label, module, argv, key of the file to poison, expected exit code)"""
        P = self.p
        chk = ["--orders", P["orders"], "--config", P["config"], "--portfolio", P["portfolio"],
               "--prices", P["prices"], "--state", P["state"], "--now", NOW, "--no-write"]
        tk = ["--orders", P["orders"], "--config", P["config"], "--risk", P["risk"], "--state", P["state"],
              "--now", NOW]
        sz = ["--plan", P["plan"], "--config", P["config"], "--portfolio", P["portfolio"], "--prices", P["prices"],
              "--now", NOW]
        fillargs = ["--symbol", "TSLA", "--side", "buy", "--qty", "1", "--price", "100", "--date", TODAY,
                    "--now", NOW, "--portfolio", P["portfolio"], "--config", P["config"], "--state", P["state"]]
        out = []
        for key in ("orders", "config", "portfolio", "prices", "state"):
            out.append(("check/" + key, check, chk, key, 1))
        for key in ("orders", "config", "risk", "state"):
            out.append(("ticket show/" + key, ticket, ["show"] + tk, key, 1))
        out.append(("ticket fill/portfolio", ticket, ["fill"] + fillargs, "portfolio", 1))
        out.append(("ticket fill/state", ticket, ["fill"] + fillargs, "state", 1))
        out.append(("ticket fill/config", ticket, ["fill"] + fillargs, "config", 1))
        out.append(("ticket flatten/portfolio", ticket, ["flatten", "--symbol", "KO", "--portfolio", P["portfolio"],
                                                         "--plan", P["plan"], "--config", P["config"],
                                                         "--orders", os.path.join(self.d, "flat.json"),
                                                         "--now", NOW], "portfolio", 1))
        out.append(("ticket flatten/plan", ticket, ["flatten", "--symbol", "KO", "--qty", "1", "--plan", P["plan"],
                                                    "--config", P["config"], "--orders",
                                                    os.path.join(self.d, "flat.json"), "--now", NOW], "plan", 1))
        for key in ("plan", "config", "portfolio", "prices"):
            out.append(("size/" + key, size, sz, key, 1))
        out.append(("exit plan/entry", exitp, ["plan", "--from", P["entry"], "--now", NOW, "--config", P["config"]],
                    "entry", 1))
        out.append(("exit plan/config", exitp, ["plan", "--from", P["entry"], "--now", NOW, "--config", P["config"]],
                    "config", 1))
        out.append(("exit show/plan", exitp, ["show", "--plan", P["plan"], "--now", NOW], "plan", 1))
        out.append(("entry check/config", entry, ["check", "TSLA", "--offline", TSLA, "--now", NOW,
                                                  "--config", P["config"]], "config", 1))
        out.append(("entry watchlist/watchlist", entry, ["watchlist", "--offline", self.empty, "--now", NOW,
                                                          "--watchlist", P["watchlist"], "--config", P["config"]],
                    "watchlist", 1))
        out.append(("entry watchlist/config", entry, ["watchlist", "--offline", self.empty, "--now", NOW,
                                                      "--watchlist", P["watchlist"], "--config", P["config"]],
                    "config", 1))
        out.append(("scan orb/config", scan, ["orb", "--offline", WALL, "--now", NOW, "--no-write",
                                              "--config", P["config"]], "config", 1))
        out.append(("scan orb/watchlist", scan, ["orb", "--offline", WALL, "--now", NOW, "--no-write",
                                                 "--watchlist", P["watchlist"]], "watchlist", 1))
        out.append(("alerts quote --write/prices", alerts, ["quote", "AAPL", "--offline", QDIR, "--write",
                                                            P["prices"]], "prices", 1))
        out.append(("alerts quote --holdings/portfolio", alerts, ["quote", "--holdings", "--offline", QDIR,
                                                                 "--portfolio", P["portfolio"], "--plan", P["plan"]],
                    "portfolio", 1))
        out.append(("alerts quote --holdings/plan", alerts, ["quote", "--holdings", "--offline", QDIR,
                                                            "--portfolio", P["portfolio"], "--plan", P["plan"]],
                    "plan", 1))
        out.append(("alerts add --from-plan/plan", alerts, ["add", "--from-plan", "--plan", P["plan"],
                                                           "--rules", os.path.join(self.d, "rules.json"),
                                                           "--state", os.path.join(self.d, "astate.json"),
                                                           "--config", P["config"]], "plan", 1))
        out.append(("alerts add --from-plan/config", alerts, ["add", "--from-plan", "--plan", P["plan"],
                                                             "--rules", os.path.join(self.d, "rules.json"),
                                                             "--state", os.path.join(self.d, "astate.json"),
                                                             "--config", P["config"]], "config", 1))
        newsargs = ["--portfolio", P["portfolio"], "--watchlist", P["watchlist"], "--plan", P["plan"],
                    "--config", P["config"], "--offline", self.empty, "--dry-run", "--now", "2026-10-19T14:15:00Z",
                    "--state", os.path.join(self.d, "news-state.json")]
        for key in ("portfolio", "watchlist", "plan"):
            out.append(("news/" + key, news, newsargs, key, 2))
        out.append(("news/config", news, ["--tickers", "AAPL"] + newsargs[6:], "config", 2))
        out.append(("facts/config", facts, ["AAPL", "--config", P["config"], "--offline", self.empty], "config", 2))
        out.append(("ptr parse/portfolio", ptr, ["parse", PTR_TEXT, "--portfolio", P["portfolio"]], "portfolio", 2))
        return out

    def poison(self, key, value):
        doc = read(self.p[key])
        doc["schema"] = value
        write(self.p[key], doc)

    def call(self, mod, argv):
        env = {k: v for k, v in os.environ.items() if k != "SEC_USER_AGENT"}
        with mock.patch.dict(os.environ, env, clear=True):
            return run(mod, argv)

    def test_a_newer_schema_is_refused_naming_the_file_and_both_versions(self):
        self.assertGreaterEqual(len(self.cases()), 35)
        for label, mod, argv, key, want in self.cases():
            with self.subTest(label):
                self.setUp_files_again()
                self.poison(key, 2)
                code, out, err = self.call(mod, argv)
                self.assertEqual(code, want, (out, err))
                self.assertIn(self.p[key], err)
                self.assertIn("schema 2", err)
                self.assertIn("knows schema 1", err)
                self.assertIn("Update the plugin", err)

    def test_the_same_commands_are_fine_with_schema_1_and_without_the_key(self):
        for label, mod, argv, key, want in self.cases():
            for how in (1, None):
                with self.subTest(label, how=how):
                    self.setUp_files_again()
                    doc = read(self.p[key])
                    if how is None:
                        doc.pop("schema", None)
                    else:
                        doc["schema"] = 1
                    write(self.p[key], doc)
                    code, out, err = self.call(mod, argv)
                    self.assertNotIn("knows schema", err, (label, out))
                    self.assertNotIn("not a whole number", err, (label, out))

    def test_a_malformed_schema_is_refused(self):
        for label, mod, argv, key, want in self.cases():
            for bad in (True, 0, "1"):
                with self.subTest(label, bad=bad):
                    self.setUp_files_again()
                    self.poison(key, bad)
                    code, out, err = self.call(mod, argv)
                    self.assertEqual(code, want, (out, err))
                    self.assertIn(self.p[key], err)
                    self.assertIn("not a whole number from 1 up", err)

    def setUp_files_again(self):
        """Fresh valid copies of every file before each poisoning (the pipeline files are re-made)."""
        for k in list(self.p):
            if os.path.exists(self.p[k]):
                os.remove(self.p[k])
        shutil.copy(CFG_PATH, self.p["config"])
        self.pipeline()
        P = self.p
        write(P["watchlist"], {"hits": [{"symbol": "TSLA", "setups": ["orb"], "price": 364.18}]})
        write(P["portfolio"], {"cash": 5000, "positions": [{"ticker": "KO", "shares": 1}]})
        write(P["prices"], {"as_of": "2026-10-19T14:15:00Z", "prices": {"TSLA": 364.0}})
        write(P["state"], {"orders": []})


class SchemaProblem(unittest.TestCase):
    def test_the_rule_in_every_script(self):
        for name, mod in MODULES.items():
            with self.subTest(name):
                self.assertEqual(mod.SCHEMA_VERSION, 1)
                self.assertIsNone(mod.schema_problem({}, "f.json"))
                self.assertIsNone(mod.schema_problem({"schema": 1}, "f.json"))
                self.assertIsNone(mod.schema_problem([1, 2], "f.json"))       # a bare list is version 1
                self.assertIsNone(mod.schema_problem({"schema_x": 5}, "f.json"))
                msg = mod.schema_problem({"schema": 2}, "trader/plan.json")
                self.assertIn("trader/plan.json", msg)
                self.assertIn("schema 2", msg)
                self.assertIn("knows schema 1", msg)
                self.assertIn("Update the plugin", msg)
                for bad in BAD_VALUES:
                    m = mod.schema_problem({"schema": bad}, "f.json")
                    self.assertIsNotNone(m, bad)
                    self.assertIn("f.json", m)
                self.assertIsNotNone(mod.schema_problem({"schema": 99}, "f.json"))

    def test_a_bare_price_map_may_not_turn_the_key_into_a_ticker(self):
        flat = os.path.join(tempfile.mkdtemp(), "prices.json")
        self.addCleanup(shutil.rmtree, os.path.dirname(flat))
        write(flat, {"schema": 1, "TSLA": 364.0})
        self.assertEqual(size.load_prices(flat), {"TSLA": 364.0})
        self.assertEqual(check.load_prices(read(flat))[0], {"TSLA": 364.0})


class CopiesStayIdentical(unittest.TestCase):
    def test_every_script_carries_the_canonical_schema_block(self):
        spec = importlib.util.spec_from_file_location("sync_calendar", os.path.join(ROOT, "tools", "sync_calendar.py"))
        sync = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sync)
        with open(os.path.join(ROOT, "tools", "schema_block.py"), encoding="utf-8") as fh:
            block = fh.read()
        self.assertTrue(block.startswith("# >>> schema-version"))
        self.assertTrue(block.endswith("# <<< schema-version\n"))
        must = set(sync.SCHEMA_TARGETS)
        found = set()
        for path in sorted(glob.glob(os.path.join(ROOT, "trader-*", "*.py"))):
            rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            if ">>> schema-version" not in src:
                continue
            found.add(rel)
            m = sync.SCHEMA_RE.search(src)
            self.assertIsNotNone(m, rel)
            self.assertEqual(m.group(0), block, "%s drifted: run python3 tools/sync_calendar.py" % rel)
            self.assertEqual(len(sync.SCHEMA_RE.findall(src)), 1, rel)
        self.assertTrue(must <= found, sorted(must - found))

    def test_every_script_that_reads_or_writes_a_contract_file_has_the_block(self):
        # a script outside trader-timemachine that touches json files must carry the block
        for path in sorted(glob.glob(os.path.join(ROOT, "trader-*", "*.py"))):
            rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
            if rel.startswith("trader-timemachine/"):
                continue
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            if "json.load(" in src or "json.dump(" in src:
                self.assertIn(">>> schema-version", src, rel)

    def test_the_block_sits_after_the_imports(self):
        for path in sorted(glob.glob(os.path.join(ROOT, "trader-*", "*.py"))):
            with open(path, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
            if not any(l.startswith("# >>> schema-version") for l in lines):
                continue
            at = next(i for i, l in enumerate(lines) if l.startswith("# >>> schema-version"))
            imports = [i for i, l in enumerate(lines) if l.startswith(("import ", "from "))]
            self.assertTrue(imports and max(imports) < at, path)


class SchemasMd(unittest.TestCase):
    def test_every_contract_file_is_documented_with_the_rule(self):
        with open(os.path.join(ROOT, "SCHEMAS.md"), encoding="utf-8") as fh:
            text = fh.read()
        for f in ("trader/watchlist.json", "trader/entry.json", "trader/plan.json", "trader/orders.json",
                  "trader/state/risk.json", "trader/prices.json", "trader/portfolio.json",
                  "trader/state/broker.json", "trader/timemachine.json", "trader/config.json"):
            self.assertIn("## " + f, text)
        self.assertIn('"schema": 1', text)
        self.assertIn("Update the plugin", text)


if __name__ == "__main__":
    unittest.main()
