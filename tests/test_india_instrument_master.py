"""The offline instrument master: synthetic source files only. Nothing here is NSE data or NSE's format."""
import ast
import contextlib
import copy
import glob
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import india_support
import synthetic_allowance
import synthetic_master as syn
from india_support import ROOT, fixture
from india_market import cli, master_bundle as mb, master_import
from india_market.clock import parse_ist
from india_market.errors import InstrumentError, OrderRejected, UnknownInstrument
from india_market.instruments import DEFAULT_MASTER_PATH, InstrumentMaster
from india_market.ledger import PaperLedger
from india_market.orders import make_order, proposal_document
from india_market.store import write_json

T = parse_ist
DURING = T("2030-03-05 10:00")


class Base(unittest.TestCase):
    allow_synthetic = True      # TEST ONLY, per test; RuntimeRefusesSynthetic turns it off

    def setUp(self):
        if self.allow_synthetic:
            patcher = synthetic_allowance.allowance()
            patcher.start()
            self.addCleanup(patcher.stop)
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.out = os.path.join(self.dir, "master")

    def build(self, **kw):
        return syn.build(self.dir, **kw)

    def load(self):
        return InstrumentMaster.from_file(os.path.join(self.out, mb.MANIFEST_NAME))

    def manifest(self):
        with open(os.path.join(self.out, mb.MANIFEST_NAME), encoding="utf-8") as fh:
            return json.load(fh)

    def save(self, data):
        with open(os.path.join(self.out, mb.MANIFEST_NAME), "w", encoding="utf-8") as fh:
            json.dump(data, fh)

    def snapshot(self):
        out = {}
        for name in sorted(os.listdir(self.out)):
            with open(os.path.join(self.out, name), "rb") as fh:
                out[name] = fh.read()
        return out

    def refused(self, securities=None, surveillance=None, message="", **changes):
        base = syn.sources()
        with self.assertRaises(InstrumentError) as ctx:
            self.build(securities_raw=base[0] if securities is None else securities,
                       surveillance_raw=base[1] if surveillance is None else surveillance, **changes)
        self.assertIn(message, str(ctx.exception))
        self.assertFalse(os.path.exists(os.path.join(self.out, mb.MANIFEST_NAME)))

    def refused_rows(self, rows, message):
        self.refused(*syn.sources(securities=rows), message=message)


class Parsing(Base):
    def test_eligible_ordinary_eq_shares_are_included_exactly_as_written(self):
        self.build()
        m = self.load()
        self.assertEqual(m.codes(), ["BAJAJ-AUTO", "M&M", "PENNYONE", "RELIANCE", "TCS"])
        inst = m.get("PENNYONE")
        self.assertEqual((str(inst.tick_size), inst.series, inst.lot_size, inst.isin), ("0.01", "EQ", 1, syn.isin(5)))
        self.assertEqual(self.manifest()["excluded"], {"TESTASM": "under surveillance or restriction",
                                                       "TESTBE": "series is not EQ",
                                                       "TESTETF": "not an ordinary equity share"})

    def test_unsupported_series_segments_kinds_and_states_are_left_out(self):
        cases = {"series": ("BE", "BZ", "SM", "ST", "GS"), "segment": ("FO", "CD", "INDEX", "BSE"),
                 "kind": ("ETF", "SME_SHARE", "REIT", "SOMETHING_NEW"), "lot": ("2", "1500"), "permitted": ("N",),
                 "status": ("SUSPENDED", "INACTIVE"), "eligible": ("N",), "deleted": ("Y",)}
        for field, values in cases.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    rows = [syn.row("GOOD", 1), syn.row("ODD", 2, **{field: value})]
                    _, _, items, excluded = mb.build_records(*syn.sources(securities=rows))
                    self.assertEqual(([i["symbol"] for i in items], list(excluded)), (["GOOD"], ["ODD"]))

    def test_surveillance_flag_or_missing_record_leaves_the_security_out(self):
        rows = [syn.row("GOOD", 1), syn.row("ODD", 2)]
        for surveillance in (syn.flags(rows, ODD="ASM-1"), syn.flags(rows, ODD="0"), syn.flags(rows)[:1]):
            _, _, items, excluded = mb.build_records(*syn.sources(securities=rows, surveillance=surveillance))
            self.assertEqual(([i["symbol"] for i in items], list(excluded)), (["GOOD"], ["ODD"]))

    def test_unknown_instrument_is_refused_not_guessed(self):
        self.build()
        for symbol in ("NOSUCHCO", "TESTBE", "TESTETF", "TESTASM"):
            with self.assertRaises(UnknownInstrument):
                self.load().get(symbol)

    def test_nothing_eligible_is_refused(self):
        self.refused_rows([syn.row("ODD", 1, series="BE")], "no eligible instrument")


class Duplicates(Base):
    def test_duplicate_symbol_or_isin_refuses_the_whole_import(self):
        for second, message in ((syn.row("AAA", 2), "duplicate symbol"), (syn.row("AAA", 2, series="BE"), "duplicate symbol"),
                                (syn.row("BBB", 1), "duplicate ISIN")):
            rows = [syn.row("AAA", 1), second]
            # surveillance lists the first row only, so the securities file's own check is what refuses
            self.refused(*syn.sources(securities=rows, surveillance=syn.flags(rows[:1])),
                         message="securities file line 4: " + message)

    def test_duplicate_surveillance_rows_are_refused(self):
        rows = [syn.row("AAA", 1)]
        self.refused(*syn.sources(securities=rows, surveillance=syn.flags(rows) * 2), message="duplicate")

    def test_hand_written_dictionaries_reject_duplicates_too(self):
        row = {"symbol": "AAA", "series": "EQ", "tick_size": "0.05", "isin": "ZZX"}
        for second, message in ((dict(row, isin="ZZY"), "duplicate symbol"), (dict(row, symbol="BBB"), "duplicate ISIN")):
            with self.assertRaises(InstrumentError) as ctx:
                InstrumentMaster.from_dict({"schema": 1, "instruments": [row, second]})
            self.assertIn(message, str(ctx.exception))


class MalformedInput(Base):
    def test_every_field_is_required(self):
        for index, name in enumerate(mb.SECURITIES_HEADER):
            with self.subTest(name=name):
                bad = syn.row("AAA", 1)
                bad[index] = ""
                with self.assertRaises(InstrumentError):
                    mb.build_records(*syn.sources(securities=[syn.row("BBB", 2), bad]))

    def test_bad_values(self):
        for field, value, message in (("tick", "0", "tick"), ("tick", "0.005", "tick"), ("tick", "-0.05", "tick"),
                                      ("tick", "1e-2", "tick"), ("tick", "NaN", "tick"), ("lot", "0", "lot"),
                                      ("lot", "1.0", "lot"), ("isin", "INE002A01018", "synthetic ISIN"),
                                      ("isin", "ZZ0000000000", "synthetic ISIN"), ("symbol", "aaa", "plain"),
                                      ("symbol", "NSE:AAA", "plain"), ("symbol", "AAA$", "ticker"),
                                      ("name", " padded", "malformed"), ("status", "MAYBE", "ambiguous"),
                                      ("permitted", "2", "ambiguous"), ("eligible", "y", "ambiguous"),
                                      ("deleted", "?", "ambiguous")):
            with self.subTest(field=field, value=value):
                row = syn.row("AAA", 1)
                row[mb.SECURITIES_HEADER.index("SYN_" + field.upper())] = value
                self.refused_rows([row, syn.row("BBB", 2)], message)

    def test_invalid_truncated_and_unexpected_files(self):
        good, _ = syn.sources()
        lines = good.splitlines(True)
        for raw, message in ((b"", "empty"), (good[:-1], "truncated"), (b"".join(lines[:-1]), "truncated"),
                             (b"".join(lines[:4] + lines[5:]), "truncated"), (good + b"x,y\n", "truncated"),
                             (b"\xff\xfe" + good, "UTF-8"), (good + b"\x00\n", "NUL"),
                             (b"<html>Access denied</html>\n" * 5, "synthetic-v1"),
                             (b"SYMBOL,NAME OF COMPANY, SERIES\nA,B,EQ\nC,D,EQ\nE,F,EQ\n", "synthetic-v1"),
                             (good.replace(b"SYN_TICK", b"TICK"), "header"), (good.replace(b",Y,", b',"Y,'), "malformed"),
                             (good.replace(b",CM,", b",CM,extra,", 1), "fields")):
            with self.subTest(message=message):
                self.refused(securities=raw, message=message)

    def test_oversized_file(self):
        with mock.patch.object(mb, "MAX_SOURCE_BYTES", 100):
            self.refused(message="larger than 100 bytes")

    def test_links_and_missing_files_are_refused(self):
        self.build()
        link = os.path.join(self.dir, "link")
        os.symlink(os.path.join(self.dir, "securities.csv"), link)
        for path in (link, self.dir, os.path.join(self.dir, "absent")):
            with self.assertRaises(InstrumentError):
                mb.read_regular(path)

    def test_the_two_files_must_agree(self):
        rows = [syn.row("AAA", 1), syn.row("BBB", 2)]
        other = [["AAA", syn.isin(9), "NONE"], ["BBB", syn.isin(2), "NONE"]]
        self.refused(*syn.sources(securities=rows, surveillance=other), message="different ISINs")
        extra = syn.flags(rows) + [["CCC", syn.isin(3), "NONE"]]
        self.refused(*syn.sources(securities=rows, surveillance=extra), message="does not")
        self.refused(surveillance=syn.sources(data_date="2030-03-05")[1], message="different dates")


class Freshness(Base):
    def test_valid_for_one_session_only(self):
        self.build()
        m = self.load()
        for when in ("2030-03-05 00:00", "2030-03-05 09:15", "2030-03-05 15:29:59"):
            self.assertIsNone(m.verification_problem(T(when)), when)
        for when in ("2030-03-05 15:30", "2030-03-05 23:59", "2030-03-06 10:00", "2031-01-01 10:00"):
            self.assertEqual(m.verification_problem(T(when))[0], "STALE_INSTRUMENT_DATA", when)
        for when in ("2030-03-04 10:00", "2030-03-02 10:00"):
            self.assertEqual(m.verification_problem(T(when))[0], "UNVERIFIED_INSTRUMENT_DATA", when)
        self.assertEqual(m.verification_problem(DURING.date())[0], "UNVERIFIED_INSTRUMENT_DATA")

    def test_utc_time_is_judged_in_ist(self):
        self.build()
        self.assertIsNone(self.load().verification_problem(T("2030-03-05 09:59Z")))         # 15:29 IST
        self.assertIsNotNone(self.load().verification_problem(T("2030-03-05 10:00Z")))      # 15:30 IST

    def test_stale_source_data_cannot_be_imported(self):
        for date, retrieved in (("2030-03-01", "2030-03-02 18:00"), ("2030-03-06", "2030-03-05 18:00")):
            message = "must be dated" if date < "2030-03-05" else "retrieved before"
            self.refused(*syn.sources(data_date=date), retrieved_at=retrieved, message=message)

    def test_the_session_must_be_a_confirmed_regular_one(self):
        for session in ("2030-03-04", "2030-03-09", "2030-03-02", "2031-03-05"):
            with self.subTest(session=session):
                self.refused(*syn.sources(data_date="2030-03-01", session=session), session=session,
                             retrieved_at="2030-03-02 18:00" if session > "2030-03-02" else "2030-03-01 18:00",
                             message="confirmed regular")

    def test_the_requested_session_must_match_the_files(self):
        self.refused(session="2030-03-06", message="not 2030-03-06")

    def test_retrieval_time_must_make_sense(self):
        self.refused(retrieved_at="2030-03-06 09:00", message="after the session")
        self.refused(retrieved_at="2030-03-01 09:00", message="before the date")
        for text in ("yesterday", "2030-03-02 18:00+99:00"):
            with self.assertRaises(Exception):
                self.build(retrieved_at=text)

    def test_stale_master_blocks_a_ledger_order_and_changes_nothing(self):
        self.build()
        cal, cfg, master = india_support.test_calendar(), india_support.test_charges(), self.load()
        led = PaperLedger.create("1000", T("2030-03-05 09:00"), cal, master, cfg)
        led.buy("RELIANCE", 1, "500", DURING)
        cash = led.cash
        with self.assertRaises(OrderRejected) as ctx:
            led.buy("TCS", 1, "100", T("2030-03-06 10:00"))
        self.assertEqual((ctx.exception.code, led.cash, len(led.trades())), ("STALE_INSTRUMENT_DATA", cash, 1))
        # exits need a current master as well
        with self.assertRaises(OrderRejected) as ctx:
            led.sell("RELIANCE", 1, "505", T("2030-03-06 10:00"))
        self.assertEqual((ctx.exception.code, led.cash, len(led.trades())), ("STALE_INSTRUMENT_DATA", cash, 1))


class Provenance(Base):
    def test_manifest_records_source_time_hash_and_parser(self):
        self.build()
        m = self.manifest()
        self.assertEqual((m["parser"], m["source_type"], m["valid_session"]), ("synthetic-v1", "synthetic", "2030-03-05"))
        entry = m["sources"]["securities"]
        self.assertEqual((entry["source_url"], entry["retrieved_at"]),
                         ("synthetic://securities", "2030-03-02T18:00:00+05:30"))
        with open(os.path.join(self.dir, "securities.csv"), "rb") as fh:
            original = fh.read()
        self.assertEqual(self.snapshot()[entry["file"]], original)
        self.assertEqual(entry["sha256"], mb.hashlib.sha256(original).hexdigest())

    def test_changed_or_missing_originals_are_refused(self):
        self.build()
        for role in mb.ROLES:
            path = os.path.join(self.out, self.manifest()["sources"][role]["file"])
            with open(path, "rb") as fh:
                original = fh.read()
            with open(path, "ab") as fh:
                fh.write(b"\n")
            with self.assertRaises(InstrumentError, msg=role):
                self.load()
            os.remove(path)
            with self.assertRaises(InstrumentError, msg=role):
                self.load()
            with open(path, "wb") as fh:
                fh.write(original)
        self.assertEqual(len(self.load().codes()), 5)

    def test_editing_the_manifest_achieves_nothing(self):
        self.build()
        good = self.manifest()
        edits = [lambda m: m["instruments"][0].update(tick_size="1.00"),
                 lambda m: m["instruments"].append(dict(m["instruments"][0], symbol="ADDED")),
                 lambda m: m.update(valid_session="2030-03-06"), lambda m: m.update(verified=True),
                 lambda m: m.update(source_type="nse"), lambda m: m.update(parser="nse-v1"),
                 lambda m: m.update(excluded={}), lambda m: m.pop("sources"),
                 lambda m: m["sources"].pop("calendar")]
        for key in ("file", "sha256", "bytes", "source_url", "retrieved_at"):
            edits.append(lambda m, key=key: m["sources"]["securities"].pop(key))
        edits += [lambda m: m["sources"]["securities"].update(source_url=" "),
                  lambda m: m["sources"]["securities"].update(file="../securities.csv"),
                  lambda m: m["sources"]["securities"].update(retrieved_at="2030-03-02T18:00:00+00:00")]
        for number, edit in enumerate(edits):
            with self.subTest(number=number):
                data = copy.deepcopy(good)
                edit(data)
                self.save(data)
                with self.assertRaises(InstrumentError):
                    self.load()


class NeverVerifiedByLabel(Base):
    def write(self, data):
        path = os.path.join(self.dir, "hand.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        return path

    def sample(self):
        with open(DEFAULT_MASTER_PATH, encoding="utf-8") as fh:
            return json.load(fh)

    def test_a_relabelled_sample_is_refused(self):
        data = self.sample()
        data.update(sample=False, verified=True, source="x", verified_by="x")
        with self.assertRaises(InstrumentError):
            InstrumentMaster.from_file(self.write(data))

    def test_a_relabelled_sample_with_every_marker_stripped_is_still_unusable(self):
        data = self.sample()
        data.pop("WARNING")
        data.update(sample=False, verified=True, source="x", verified_by="x")
        for row in data["instruments"]:
            row.pop("verified")
            row["name"] = row["name"].replace("[SAMPLE] ", "")
        m = InstrumentMaster.from_file(self.write(data))
        self.assertEqual(m.verification_problem(T("2026-12-18 10:00"))[0], "UNVERIFIED_INSTRUMENT_DATA")

    def test_a_hand_written_verified_file_is_unusable(self):
        m = InstrumentMaster.from_file(fixture("instruments-test.json"))
        self.assertTrue(m.verified)
        self.assertEqual(m.verification_problem(DURING)[0], "UNVERIFIED_INSTRUMENT_DATA")

    def test_no_shipped_command_builds_a_master_from_a_dictionary(self):
        for path in glob.glob(os.path.join(ROOT, "*", "*.py")):
            if os.path.basename(path) == "instruments.py" or os.sep + "tests" + os.sep in path:
                continue
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            names = [n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                     and isinstance(n.func.value, ast.Name) and n.func.value.id == "InstrumentMaster"]
            self.assertNotIn("from_dict", names, path)


class RuntimeRefusesSynthetic(Base):
    """The application as a user runs it: real processes, nothing patched. This module only patches per test, and
    not here, so the in-process checks see the real behaviour too."""
    allow_synthetic = False
    OLD_VARIABLE = "INDIA_SYNTHETIC_MASTER_FOR_TESTING"

    def environment(self):
        # the old variable and a few look-alikes, all set the way a shell would set them
        names = (self.OLD_VARIABLE, "SYNTHETIC_MASTER_FOR_TESTING", "INDIA_ALLOW_SYNTHETIC", "INDIA_TESTING", "TESTING")
        return dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH="", **{n: "1" for n in names})

    def run_app(self, *args):
        r = subprocess.run([sys.executable] + list(args), cwd=ROOT, env=self.environment(), capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        self.assertNotIn("Traceback", r.stderr)
        return r.returncode, r.stdout

    def flags(self):
        config = os.path.join(self.dir, "config.json")
        with open(config, "w", encoding="utf-8") as fh:
            json.dump({"budget_inr": 1000, "max_loss_per_trade_inr": 60, "max_daily_loss_inr": 120}, fh)
        return ["--dir", self.dir, "--config", config, "--calendar", fixture("calendar-test.json"), "--instruments",
                self.build(), "--charges", fixture("charges-test.json"), "--now", "2030-03-05 10:00"]

    def test_in_process_refusal_with_the_variable_set(self):
        self.build()
        with mock.patch.dict(os.environ, {self.OLD_VARIABLE: "1"}):
            problem = self.load().verification_problem(DURING)
        self.assertEqual(problem[0], "UNVERIFIED_INSTRUMENT_DATA")
        self.assertIn("never usable", problem[1])

    def test_status_announces_the_refusal(self):
        code, out = self.run_app("-m", "india_market", "status", "--calendar", fixture("calendar-test.json"),
                                 "--instruments", self.build(), "--now", "2030-03-05 10:00")
        self.assertEqual(code, 0)
        self.assertIn("INSTRUMENT DATA NOT VERIFIED [UNVERIFIED_INSTRUMENT_DATA]", out)
        self.assertIn("never usable", out)

    def test_budget_script_refuses_with_the_variable_set(self):
        script = os.path.join(ROOT, "trader-budget-india", "size.py")
        flags = self.flags()
        for args in (["afford", "--symbol", "TCS", "--price", "100"],
                     ["plan", "--symbol", "TCS", "--entry", "100", "--stop", "97", "--target", "108"]):
            code, out = self.run_app(script, *(args + flags))
            self.assertEqual(code, 2, out)
            self.assertIn("UNVERIFIED_INSTRUMENT_DATA", out)
            self.assertNotIn("SIZED", out)

    def test_risk_script_refuses_with_the_variable_set(self):
        order = make_order("TCS", "BUY", "INTRADAY", 2, "100", T("2030-03-05 09:59:50"), stop="97", target="108",
                           price_as_of=T("2030-03-05 09:59:40"), flat_by="15:15")
        write_json(os.path.join(self.dir, "orders.json"), proposal_document(order, ""))
        PaperLedger.create("1000", T("2030-03-05 09:00"), india_support.test_calendar(), india_support.test_master(),
                           india_support.test_charges(), path=os.path.join(self.dir, "ledger.json")).save()
        code, out = self.run_app(os.path.join(ROOT, "trader-risk-india", "risk.py"), "check", "--no-write", *self.flags())
        self.assertEqual(code, 2, out)
        self.assertIn("[UNVERIFIED_INSTRUMENT_DATA]", out)
        self.assertNotIn("RESULT: PASS", out)

    def test_ledger_refuses_an_order_and_changes_nothing(self):
        self.build()
        with mock.patch.dict(os.environ, {self.OLD_VARIABLE: "1"}):
            led = PaperLedger.create("1000", T("2030-03-05 09:00"), india_support.test_calendar(), self.load(),
                                     india_support.test_charges())
            with self.assertRaises(OrderRejected) as ctx:
                led.buy("RELIANCE", 1, "500", DURING)
        self.assertEqual((ctx.exception.code, led.trades()), ("UNVERIFIED_INSTRUMENT_DATA", []))

    def test_nothing_shipped_can_switch_the_allowance_on(self):
        shipped = glob.glob(os.path.join(ROOT, "india_market", "*.py")) + glob.glob(os.path.join(ROOT, "trader-*", "*.py"))
        for path in shipped:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            for word in ("synthetic_allowance", "run_allowing_synthetic", self.OLD_VARIABLE):
                self.assertNotIn(word, text, path)
            if os.path.basename(path) != "instruments.py":
                self.assertNotIn("_synthetic_refusal", text, path)
        with open(os.path.join(ROOT, "india_market", "instruments.py"), encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        [method] = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_synthetic_refusal"]
        statements = [n for n in method.body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))]
        # one unconditional return of a constant tuple: nothing it could read
        self.assertEqual([type(n) for n in statements], [ast.Return])
        self.assertEqual([type(n) for n in statements[0].value.elts], [ast.Constant, ast.Constant])


class RefusalWording(Base):
    """What a user reads must not suggest that the synthetic importer can be used for real work."""
    allow_synthetic = False
    OLD_VARIABLE = RuntimeRefusesSynthetic.OLD_VARIABLE
    environment, run_app, flags = (RuntimeRefusesSynthetic.environment, RuntimeRefusesSynthetic.run_app,
                                   RuntimeRefusesSynthetic.flags)
    NONE_ENABLED = "no permitted real nse instrument source is currently enabled"
    MISLEADING = ("production", "ready", "until you", "supply a", "verified instrument master", "--instruments file",
                  "to enable", "opt-in", "opt in", "for testing", "set the", "allow_synthetic", "synthetic_master")

    def check(self, text):
        low = text.lower()
        self.assertIn(self.NONE_ENABLED, low)
        for phrase in self.MISLEADING:
            self.assertNotIn(phrase, low)

    def test_the_refusal_reason(self):
        self.build()
        code, why = self.load().verification_problem(DURING)
        self.assertEqual(code, "UNVERIFIED_INSTRUMENT_DATA")
        self.check(why)
        self.assertIn("paper orders remain disabled", why)
        self.assertIn("never usable for paper orders", why)

    def test_everything_the_commands_print(self):
        flags = self.flags()
        runs = (("-m", "india_market", "status", "--calendar", fixture("calendar-test.json"), "--instruments",
                 flags[flags.index("--instruments") + 1], "--now", "2030-03-05 10:00"),
                (os.path.join(ROOT, "trader-budget-india", "size.py"), "afford", "--symbol", "TCS", "--price", "100") + tuple(flags),
                (os.path.join(ROOT, "trader-budget-india", "size.py"), "plan", "--symbol", "TCS", "--entry", "100", "--stop", "97",
                 "--target", "108") + tuple(flags))
        for args in runs:
            out = self.run_app(*args)[1]
            # the unverified-charges note is a separate warning with its own wording
            self.check("\n".join(line for line in out.splitlines() if "CHARGE" not in line.upper()))
            self.assertIn("paper orders remain disabled", out.lower())
            banner = [line for line in out.splitlines() if "INSTRUMENT DATA NOT VERIFIED" in line][0]
            self.assertEqual(banner.lower().count(self.NONE_ENABLED), 1)

    def test_the_banner_for_the_sample_master_says_the_same(self):
        buf = io.StringIO()
        cli.main(["status", "--now", "2026-12-17 10:00"], out=buf)
        first = buf.getvalue().splitlines()[0]
        self.assertIn("Paper orders are refused", first)
        self.check(first)

    def test_the_test_only_utilities_are_documented_as_such(self):
        for name in ("synthetic_allowance.py", "run_allowing_synthetic.py"):
            with open(os.path.join(ROOT, "tests", name), encoding="utf-8") as fh:
                head = fh.read().split('"""')[1]
            self.assertIn("TEST ONLY", head, name)
            self.assertIn("NEVER use this in a normal application workflow", head, name)
        with open(os.path.join(ROOT, "india_market", "README.md"), encoding="utf-8") as fh:
            readme = " ".join(fh.read().split())
        for text in ("tests/synthetic_allowance.py", "tests/run_allowing_synthetic.py",
                     "Never use them in a normal application workflow"):
            self.assertIn(text, readme)


class FailedImportKeepsThePreviousMaster(Base):
    def test_bad_input(self):
        self.build()
        before = self.snapshot()
        good, _ = syn.sources()
        for raw in (b"", good[:-20], good.replace(b"SYN_ISIN", b"ISIN")):
            with self.assertRaises(InstrumentError):
                self.build(securities_raw=raw)
            self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.load().codes()), 5)

    def test_write_failure_at_each_step(self):
        self.build()
        before = self.snapshot()
        newer = syn.sources(securities=[syn.row("NEWCO", 20)], data_date="2030-03-05", session="2030-03-06")
        real = os.replace
        for fail_at in (1, 2, 3, 4):
            calls = []

            def failing(src, dst):
                calls.append(dst)
                if len(calls) == fail_at:
                    raise OSError("disk full")
                real(src, dst)
            with mock.patch("os.replace", failing), self.assertRaises(InstrumentError):
                self.build(securities_raw=newer[0], surveillance_raw=newer[1], session="2030-03-06",
                           retrieved_at="2030-03-05 18:00")
            after = self.snapshot()
            self.assertEqual(after[mb.MANIFEST_NAME], before[mb.MANIFEST_NAME], fail_at)
            self.assertTrue(set(before) <= set(after))
            self.assertEqual(self.load().codes(), ["BAJAJ-AUTO", "M&M", "PENNYONE", "RELIANCE", "TCS"])
            self.assertFalse([n for n in after if n.endswith(".tmp")])

    def test_a_good_import_replaces_it(self):
        self.build()
        newer = syn.sources(securities=[syn.row("NEWCO", 20)], data_date="2030-03-05", session="2030-03-06")
        self.build(securities_raw=newer[0], surveillance_raw=newer[1], session="2030-03-06",
                   retrieved_at="2030-03-05 18:00")
        self.assertEqual(self.load().codes(), ["NEWCO"])


class Offline(Base):
    def test_import_inspect_load_and_checks_use_no_network(self):
        def trap(*a, **k):
            raise AssertionError("network access attempted")
        with mock.patch.object(socket.socket, "connect", trap), mock.patch.object(socket, "getaddrinfo", trap), \
                mock.patch.object(socket, "create_connection", trap):
            self.build()
            self.assertIsNone(self.load().verification_problem(DURING))
            self.assertEqual(master_import.main(["inspect", self.out], out=io.StringIO()), 0)
            led = PaperLedger.create("1000", T("2030-03-05 09:00"), india_support.test_calendar(), self.load(),
                                     india_support.test_charges())
            led.buy("RELIANCE", 1, "500", DURING)

    def test_inspect_is_read_only_and_states_what_the_data_is(self):
        self.build()
        before, buf = self.snapshot(), io.StringIO()
        self.assertEqual(master_import.main(["inspect", self.out], out=buf), 0)
        self.assertEqual(self.snapshot(), before)
        for text in ("SYNTHETIC TEST DATA", "2030-03-05", self.manifest()["sources"]["securities"]["sha256"],
                     "TESTBE: series is not EQ", "does not show who made it"):
            self.assertIn(text, buf.getvalue())

    def test_command_line_import_and_banner(self):
        self.build()
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        target = os.path.join(self.dir, "second")
        r = subprocess.run([sys.executable, "-W", "error", "-m", "india_market.master_import", "import",
                            "--securities", os.path.join(self.dir, "securities.csv"),
                            "--surveillance", os.path.join(self.dir, "surveillance.csv"),
                            "--securities-url", "synthetic://s", "--surveillance-url", "synthetic://v",
                            "--retrieved-at", "2030-03-02 18:00", "--session", "2030-03-05",
                            "--calendar", fixture("calendar-test.json"), "--out", target],
                           cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        buf = io.StringIO()
        cli.main(["status", "--calendar", fixture("calendar-test.json"), "--instruments",
                  os.path.join(target, "master.json"), "--now", "2030-03-05 10:00"], out=buf)
        self.assertIn("SYNTHETIC TEST INSTRUMENT DATA", buf.getvalue())

    def test_the_committed_fixture_bundle_loads(self):
        m = InstrumentMaster.from_file(fixture("master-synthetic/master.json"))
        self.assertIsNone(m.verification_problem(DURING))


if __name__ == "__main__":
    unittest.main()
