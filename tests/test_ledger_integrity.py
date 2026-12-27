"""Ledger integrity and gate enforcement, Phase A: strict loading, full-history replay, verify-before-save,
provenance (gated vs ungated trades), legacy v1 files, state encapsulation, and that Env refuses a ledger whose
history was recorded without the risk gate and the authoritative clock.

What these tests do NOT claim: that a determined editor cannot forge a ledger. Someone who rewrites every dependent
field coherently passes Phase A; authenticity is the job of the hash chain and journal (Phase B). The refused edits
below are the ones that leave the file inconsistent, which is what accidents, bugs and casual edits do."""
import argparse
import ast
import contextlib
import copy
import datetime as dt
import glob
import io
import json
import os
import shutil
import random
import tempfile
import unittest
from unittest import mock

import india_support
from india_support import ROOT, fixture
from india_market.clock import FixedClock, parse_ist
from india_market.errors import (LedgerError, LedgerIntegrityError, LegacyLedgerError, OrderRejected,
                                 UngatedHistoryError)
from india_market.ledger import PaperLedger, _encode
from india_market.orders import make_order
from india_market.risk import make_gate
from india_market.runtime import Env, add_common_args
from india_market.settings import Settings
from _load import load

risk_cli = load("trader-risk-india", "risk")
T = parse_ist
CAL, MASTER, CHARGES = india_support.test_calendar(), india_support.test_master(), india_support.test_charges()
TUE_10 = T("2030-03-05 10:00")
SEC = dt.timedelta(seconds=1)
RULES = Settings({"budget_inr": 5000, "max_loss_per_trade_inr": 60, "max_daily_loss_inr": 120, "min_reward_risk": 1.0})
CONFIG = {"budget_inr": 5000, "max_loss_per_trade_inr": 60, "max_daily_loss_inr": 120, "min_reward_risk": 1.0}


def proposal(now, symbol="TCS", qty=8, price="100", stop="97", target="108"):
    return make_order(symbol, "BUY", "INTRADAY", qty, price, now, stop=stop, target=target,
                      price_as_of=now - 20 * SEC, flat_by="15:15")


def plan_of(o):
    return {"stop": o["stop"], "target": o["target"], "fingerprint": o["fingerprint"], "flat_by": o["flat_by"]}


def open_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "ledger.json")
        with open(os.path.join(self.dir, "config.json"), "w", encoding="utf-8") as fh:
            json.dump(CONFIG, fh)

    # ---- ledgers
    def clear_ledger_files(self, path=None):
        """Fixture only: a ledger is never created over an existing one, so the builders below start clean."""
        path = path or self.path
        for leftover in (path, PaperLedger.journal_path(path), PaperLedger.lock_path(path)):
            if os.path.lexists(leftover):
                os.remove(leftover)
        shutil.rmtree(PaperLedger.lock_path(path) + ".queue", ignore_errors=True)

    def assertOnlyTheLedgerFiles(self, msg=None):
        """The folder holds the config, the ledger's three files and the writer queue (holding only its mutex), and no
        temp file or ticket of any kind is left behind."""
        names = sorted(os.listdir(self.dir))
        self.assertEqual(names, ["config.json", "ledger.journal", "ledger.json", "ledger.lock", "ledger.lock.queue"], msg)
        self.assertEqual(os.listdir(os.path.join(self.dir, "ledger.lock.queue")), ["mutex"], msg)
        self.assertEqual([n for n in names if n.endswith(".tmp")], [], msg)

    def bare(self, path=None):
        """No gate, no clock: records anything (what the older unit tests use). Every trade is UNGATED."""
        self.clear_ledger_files(path)
        led = PaperLedger.create("5000", T("2030-03-05 09:00"), CAL, MASTER, CHARGES, path=path or self.path)
        led.buy("TCS", 8, "100", T("2030-03-05 10:00"), plan={"stop": "97", "target": "108", "fingerprint": "x"})
        led.sell("TCS", 3, "101", T("2030-03-05 10:30"))
        led.buy("RELIANCE", 4, "100", T("2030-03-05 10:40"), product="DELIVERY")
        led.save()
        return led

    def gated(self, path=None, clock=None):
        """Gate + clock: every trade is GATED. Two entries, a part-sell; RELIANCE stays open."""
        self.clear_ledger_files(path)
        clock = clock or FixedClock(TUE_10)
        gate = make_gate(RULES, CHARGES, MASTER, CAL, clock)
        led = PaperLedger.create("5000", T("2030-03-05 09:00"), CAL, MASTER, CHARGES, path=path or self.path,
                                 entry_gate=gate, clock=clock)
        o = proposal(clock.now())
        led.buy("TCS", 8, "100", clock.now(), price_as_of=clock.now() - 20 * SEC, plan=plan_of(o))
        clock.set("2030-03-05 10:30")
        led.sell("TCS", 3, "101", clock.now())
        clock.set("2030-03-05 10:45")
        o = proposal(clock.now(), symbol="RELIANCE")
        led.buy("RELIANCE", 8, "100", clock.now(), price_as_of=clock.now() - 20 * SEC, plan=plan_of(o))
        led.save()
        return led

    def raw(self):
        with open(self.path, encoding="utf-8") as fh:
            return json.load(fh)

    def write_raw(self, obj):
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, indent=2)

    def edit(self, fn):
        raw = self.raw()
        fn(raw)
        self.write_raw(raw)

    def load(self, **kw):
        return PaperLedger.load(self.path, CAL, MASTER, CHARGES, **kw)

    def file_bytes(self):
        with open(self.path, "rb") as fh:
            return fh.read()

    def env(self, now=None, clock=None):
        p = argparse.ArgumentParser()
        add_common_args(p)
        argv = ["--dir", self.dir, "--ledger", self.path, "--calendar", fixture("calendar-test.json"),
                "--instruments", fixture("master-synthetic/master.json"), "--charges", fixture("charges-test.json")]
        if now:
            argv += ["--now", now]
        return Env(p.parse_args(argv), clock=clock)


# ---------------------------------------------------------------------------------------------------------------
class EditedFilesAreRefused(Base):
    """Each edit leaves the file inconsistent with its own history. Each is refused with a clear LedgerError."""

    TAMPERS = [
        ("starting cash and cash both raised (cash_after disagrees)",
         lambda r: (r.update(starting_cash="100000.00"), r.update(cash=str(__import__("decimal").Decimal(r["cash"]) + 95000)))),
        ("a trade's cash_after edited", lambda r: r["trades"][0].update(cash_after="1.00")),
        ("a sell's realised P&L edited", lambda r: r["trades"][1].update(realised_pnl="500.00")),
        ("a trade's turnover edited", lambda r: r["trades"][0].update(turnover="1.00")),
        ("a trade's quantity edited", lambda r: r["trades"][0].update(qty=9)),
        ("a trade's price edited", lambda r: r["trades"][0].update(price="50.00")),
        ("trade ids repeat", lambda r: r["trades"][1].update(id="T0001")),
        ("trade seq edited", lambda r: r["trades"][1].update(seq=7)),
        ("trades reordered", lambda r: r["trades"].reverse()),
        ("a trade moved before the one preceding it", lambda r: r["trades"][2].update(time="2030-03-05T09:30:00+05:30")),
        ("every trade and lot a day earlier (before the ledger existed)",
         lambda r: ([t.update(time=t["time"].replace("03-05", "03-04")) for t in r["trades"]],
                    [l.update(buy_time=l["buy_time"].replace("03-05", "03-04")) for l in r["lots"]])),
        ("trade id counter rewound", lambda r: r["counters"].update(trade=0)),
        ("lot id counter rewound", lambda r: r["counters"].update(lot=0)),
        ("a lot's symbol changed", lambda r: r["lots"][0].update(symbol="INFY")),
        ("a lot's buy price changed", lambda r: r["lots"][0].update(buy_price="1.00")),
        ("a lot's original quantity changed", lambda r: r["lots"][0].update(qty_orig=99)),
        ("a lot's open quantity changed", lambda r: r["lots"][0].update(qty_open=0)),
        ("a lot id renumbered", lambda r: r["lots"][1].update(id="L0009")),
        ("a lot removed", lambda r: r["lots"].pop()),
        ("a trade removed", lambda r: r["trades"].pop(1)),
        ("a sell's lots_used edited", lambda r: r["trades"][1]["lots_used"][0].update(qty=1)),
        ("a sell's lots_used emptied", lambda r: r["trades"][1].update(lots_used=[])),
        ("a charge component moved", lambda r: r["trades"][0]["charges"].update(brokerage="9.99")),
        ("charges_paid edited", lambda r: r.update(charges_paid="0.00")),
        ("dp_charged invented", lambda r: r["dp_charged"].append("2030-03-05|TCS")),
        ("a buy given a realised P&L", lambda r: r["trades"][0].update(realised_pnl="1.00")),
        ("a sell given a lot of its own", lambda r: r["trades"][1].update(lot_id="L0001")),
        ("a sell given a plan", lambda r: r["trades"][1].update(plan={"stop": "1"})),
        ("an unknown side", lambda r: r["trades"][0].update(side="SHORT")),
        ("symbol not canonical", lambda r: r["trades"][0].update(symbol="tcs")),
        ("created_at not a time", lambda r: r.update(created_at="yesterday")),
        ("created_at without an offset", lambda r: r.update(created_at="2030-03-05T09:00:00")),
        ("a time in the wrong form", lambda r: r["trades"][0].update(time="2030-03-05 10:00")),
        ("integrity version changed", lambda r: r["integrity"].update(version=2)),
        ("integrity block missing a field", lambda r: r["integrity"].pop("ungated_trades")),
        ("integrity names a trade that does not exist", lambda r: r["integrity"].update(ungated_trades=["T0099"])),
        ("integrity names a trade twice", lambda r: r["integrity"].update(ungated_trades=["T0001", "T0001"])),
    ]

    def test_every_edit_is_refused_on_a_gated_ledger(self):
        for name, fn in self.TAMPERS:
            self.gated()
            self.edit(fn)
            before = self.file_bytes()
            with self.assertRaises(LedgerError, msg=name):
                self.load()
            self.assertEqual(self.file_bytes(), before, "loading must never write: " + name)

    def test_the_same_edits_are_refused_on_an_ungated_ledger(self):
        skip = {"integrity names a trade that does not exist", "integrity names a trade twice",
                "integrity version changed", "integrity block missing a field"}      # exercised on the gated file above
        for name, fn in self.TAMPERS:
            if name in skip:
                continue
            self.bare()
            try:
                self.edit(fn)
            except (IndexError, KeyError):
                continue                                                             # this ledger has no such record
            with self.assertRaises(LedgerError, msg=name):
                self.load()

    def test_an_edited_stop_target_or_proposal_fingerprint_on_a_gated_entry_is_caught(self):
        for name, fn in (("stop", lambda r: r["trades"][0]["plan"].update(stop="50.00")),
                         ("target", lambda r: r["trades"][0]["plan"].update(target="500.00")),
                         ("fingerprint", lambda r: r["trades"][0]["plan"].update(fingerprint="0" * 64)),
                         ("plan removed", lambda r: r["trades"][0].update(plan=None)),
                         ("stop removed", lambda r: r["trades"][0]["plan"].pop("stop"))):
            self.gated()
            self.edit(fn)
            with self.assertRaises(LedgerIntegrityError, msg=name) as c:
                self.load()
            self.assertIn("integrity", str(c.exception))

    def test_marking_an_ungated_trade_as_gated_is_caught_by_its_missing_proof(self):
        self.bare()
        self.edit(lambda r: r["integrity"].update(ungated_trades=[]))
        with self.assertRaises(LedgerIntegrityError):
            self.load()

    def test_an_untouched_file_loads_and_replays(self):
        for build in (self.bare, self.gated):
            build()
            led = self.load()
            self.assertTrue(led.verify())
            self.assertFalse(led.legacy)


class MalformedFieldsNeverCrash(Base):
    """Every field, deleted or given a wrong type: LedgerError (or a clean load), never KeyError/TypeError."""
    WRONG = (None, "x", 1.5, -1, True, [], {}, "")

    def paths(self, node, trail=()):
        if isinstance(node, dict):
            for key, value in node.items():
                yield trail + (key,)
                for p in self.paths(value, trail + (key,)):
                    yield p
        elif isinstance(node, list):
            for i, value in enumerate(node[:2]):
                yield trail + (i,)
                for p in self.paths(value, trail + (i,)):
                    yield p

    def at(self, raw, path):
        for step in path[:-1]:
            raw = raw[step]
        return raw

    def test_deleting_any_field_is_refused_cleanly(self):
        for build in (self.bare, self.gated):
            build()
            raw = self.raw()
            paths = list(self.paths(raw))
            self.assertGreater(len(paths), 100)
            for path in paths:
                if isinstance(path[-1], int):
                    continue                                       # removing a list item is the "record removed" case
                mutated = copy.deepcopy(raw)
                del self.at(mutated, path)[path[-1]]
                self.write_raw(mutated)
                try:
                    self.load()
                except LedgerError:
                    continue
                except Exception as exc:                            # pragma: no cover - this is the failure
                    self.fail("deleting %s raised %s: %s" % (path, type(exc).__name__, exc))
                if path[0] in ("rejections",):
                    continue
                if path == ("integrity",):
                    continue                                       # becomes a legacy file: loads, but is read-only (own test)
                if path[-1] in ("note", "warnings", "flat_by", "stop", "target", "fingerprint"):
                    continue
                self.fail("deleting %s was accepted" % (path,))

    def test_deleting_the_integrity_block_never_makes_a_writable_ledger(self):
        """Phase A: deleting the block gave a read-only legacy file. With the journal beside it, the leftover
        journal block and journal file make the deletion itself an error: refused outright."""
        self.gated()
        raw = self.raw()
        del raw["integrity"]
        self.write_raw(raw)
        with self.assertRaises(LedgerError):
            self.load()
        self.write_raw(raw)
        with self.assertRaises(LedgerError):
            self.load(read_only=True)
        del raw["journal"]                                       # and with BOTH blocks gone the journal file is
        self.write_raw(raw)                                      # still beside it: the files do not belong together
        with self.assertRaises(LedgerError):
            self.load()

    def test_version_and_schema_must_be_exactly_the_integer_one(self):
        """1.0 and True compare equal to 1 in Python; neither may pass as a version or a schema number."""
        for build in (self.gated, self.bare):
            build()
            for label, edit in (("integrity.version", lambda r, v: r["integrity"].__setitem__("version", v)),
                                ("schema", lambda r, v: r.__setitem__("schema", v))):
                for bad in (1.0, True):
                    with self.subTest(label=label, bad=repr(bad), ledger=build.__name__):
                        self.edit(lambda r: edit(r, bad))
                        with self.assertRaises(LedgerError):
                            self.load()
                        build()                                     # restore a clean file for the next case

    def test_wrong_types_anywhere_are_refused_cleanly(self):
        for build in (self.bare, self.gated):
            build()
            raw = self.raw()
            for path in self.paths(raw):
                for wrong in self.WRONG:
                    mutated = copy.deepcopy(raw)
                    self.at(mutated, path)[path[-1]] = wrong
                    self.write_raw(mutated)
                    try:
                        self.load()
                    except LedgerError:
                        pass
                    except Exception as exc:                        # pragma: no cover - this is the failure
                        self.fail("%s = %r raised %s: %s" % (path, wrong, type(exc).__name__, exc))

    def test_unknown_fields_are_refused_at_every_level(self):
        self.gated()
        raw = self.raw()
        spots = [(), ("trades", 0), ("lots", 0), ("counters",), ("integrity",), ("trades", 0, "plan"), ("trades", 0, "charges")]
        self.edit(lambda r: r["rejections"].append({"time": "t", "side": None, "symbol": "TCS", "code": "C", "reason": "r"}))
        spots.append(("rejections", 0))
        for spot in spots:
            mutated = copy.deepcopy(self.raw())
            node = mutated
            for step in spot:
                node = node[step]
            node["surprise"] = "1"
            self.write_raw(mutated)
            with self.assertRaises(LedgerError, msg=str(spot)):
                self.load()

    def test_booleans_are_not_whole_numbers(self):
        self.gated()
        self.edit(lambda r: r["trades"][0].update(qty=True))
        with self.assertRaises(LedgerIntegrityError):
            self.load()

    def test_repeated_json_fields_and_non_standard_numbers_are_refused(self):
        self.gated()
        with open(self.path, encoding="utf-8") as fh:
            text = fh.read()
        for name, bad in (("repeated top-level field", text.replace('"cash":', '"cash": "1.00", "cash":', 1)),
                          ("repeated field inside a trade", text.replace('"qty":', '"qty": 1, "qty":', 1)),
                          ("NaN literal", text.replace('"qty": 8', '"qty": NaN', 1)),
                          ("Infinity literal", text.replace('"qty": 8', '"qty": Infinity', 1))):
            self.assertNotEqual(bad, text, name)
            with open(self.path, "w", encoding="utf-8") as fh:
                fh.write(bad)
            with self.assertRaises(LedgerError, msg=name):
                self.load()


class CorruptedAndPartialFiles(Base):
    def test_a_file_cut_off_anywhere_is_refused(self):
        self.gated()
        with open(self.path, encoding="utf-8") as fh:
            data = fh.read()
        for cut in range(0, len(data) - 1, max(1, len(data) // 40)):
            with open(self.path, "w", encoding="utf-8") as fh:
                fh.write(data[:cut])
            with self.assertRaises(LedgerError, msg="cut at %d" % cut):
                self.load()

    def test_empty_null_list_and_garbage_files_are_refused(self):
        for text in ("", "null", "[]", "42", '"ledger"', "{not json", "\x00\x00\x00", "{}"):
            with open(self.path, "w", encoding="utf-8") as fh:
                fh.write(text)
            with self.assertRaises(LedgerError, msg=repr(text)):
                self.load()

    def test_a_crash_while_saving_leaves_the_old_file_byte_identical_and_no_temp_file(self):
        led = self.gated()
        before = self.file_bytes()
        with self.assertRaises(OrderRejected):                 # something to save (a logged refusal): with nothing
            led.sell("TCS", 99, "100", led.clock.now())        # changed, save() has nothing to write at all
        for target in ("os.replace", "os.fsync", "json.dump"):
            with mock.patch("india_market.ledger." + target, side_effect=OSError("disk full / power cut")):
                with self.assertRaises(OSError):
                    led.save()
            self.assertEqual(self.file_bytes(), before, target)
            self.assertOnlyTheLedgerFiles(target)
        led.save()                                             # and it still saves afterwards
        self.assertTrue(self.load().verify())

    def test_a_stray_temp_file_from_an_earlier_crash_does_not_affect_loading(self):
        self.gated()
        with open(os.path.join(self.dir, ".ledger-abc.tmp"), "w") as fh:
            fh.write("{partial")
        self.assertTrue(self.load().verify())


class SavingNeverWritesAnInconsistentState(Base):
    def test_save_verifies_first_and_leaves_the_file_alone_when_the_state_is_inconsistent(self):
        led = self.gated()
        before = self.file_bytes()
        for name, damage in (("cash", lambda s: s.update(cash=s["cash"] + 500)),
                             ("a trade", lambda s: s["trades"][0].update(qty=99)),
                             ("a lot", lambda s: s["lots"][0].update(qty_open=0)),
                             ("a counter", lambda s: s["counters"].update(trade=0)),
                             ("an unknown field", lambda s: s.update(extra=1))):
            broken = copy.deepcopy(led._state)                 # white box: what a buggy change inside the class could do
            damage(broken)
            twin = PaperLedger.__new__(PaperLedger)
            twin.__dict__.update(led.__dict__)
            twin._state = broken
            with self.assertRaises(LedgerError, msg=name):
                twin.save()
            self.assertEqual(self.file_bytes(), before, name)
            self.assertOnlyTheLedgerFiles()

    def test_state_is_a_copy_and_cannot_be_used_to_change_the_ledger(self):
        led = self.gated()
        cash, trades = led.cash, len(led.trades())
        view = led.state
        view["cash"] += 1000
        view["trades"].clear()
        view["lots"][0]["qty_open"] = 999
        self.assertEqual(led.cash, cash)
        self.assertEqual(len(led.trades()), trades)
        self.assertNotEqual(led.state["lots"][0]["qty_open"], 999)
        led.save()                                             # still consistent
        self.assertTrue(self.load().verify())
        with self.assertRaises(AttributeError):
            led.state = {}

    def test_the_dict_given_to_the_constructor_is_not_an_alias(self):
        source = self.gated().state
        led = PaperLedger(source, CAL, MASTER, CHARGES, self.path)
        source["cash"] += 1
        source["trades"].clear()
        self.assertTrue(led.verify())
        self.assertEqual(len(led.trades()), 3)

    def test_a_ledger_that_cannot_verify_cannot_be_trusted_after_a_refused_trade_either(self):
        led = self.gated()
        before_state, before_file = led.state, self.file_bytes()
        clock = led.clock
        clock.set("2030-03-05 10:50")
        with self.assertRaises(OrderRejected):
            led.sell("TCS", 99, "100", clock.now())            # more than held
        with self.assertRaises(OrderRejected):
            led.buy("TCS", 1, "100", clock.now())              # no plan
        after = led.state
        after.pop("rejections"), before_state.pop("rejections")
        self.assertEqual(after, before_state)
        self.assertEqual(self.file_bytes(), before_file)
        self.assertEqual(led.ungated_trades(), [])
        led.save()
        self.assertTrue(self.load().verify())


class Provenance(Base):
    def test_trades_are_marked_gated_or_ungated_as_they_are_recorded(self):
        self.assertEqual(self.gated().ungated_trades(), [])
        led = self.bare()
        self.assertEqual(led.ungated_trades(), ["T0001", "T0002", "T0003"])
        self.assertEqual(self.load().ungated_trades(), ["T0001", "T0002", "T0003"])

    def test_a_clocked_ledger_without_a_gate_marks_buys_ungated_and_sells_gated(self):
        clock = FixedClock(TUE_10)
        led = PaperLedger.create("5000", T("2030-03-05 09:00"), CAL, MASTER, CHARGES, clock=clock)
        led.buy("TCS", 8, "100", TUE_10)
        clock.set("2030-03-05 10:30")
        led.sell("TCS", 8, "101", clock.now())
        self.assertEqual(led.ungated_trades(), ["T0001"])

    def test_a_bare_session_on_a_gated_file_taints_it_and_the_trading_tools_then_refuse_it(self):
        self.gated()
        env = self.env(clock=FixedClock(T("2030-03-05 11:00")))
        self.assertEqual(env.open_ledger().ungated_trades(), [])
        bare = self.load()                                      # no gate, no clock: a downgrade
        bare.buy("TCS", 1, "100", T("2030-03-05 11:00"))
        bare.save()
        self.assertEqual(self.load().ungated_trades(), ["T0004"])
        with self.assertRaises(UngatedHistoryError) as c:
            env.open_ledger()
        self.assertIn("T0004", str(c.exception))

    def test_a_refused_trade_does_not_change_provenance(self):
        led = self.gated()
        with self.assertRaises(OrderRejected):
            led.buy("TCS", 1, "100", led.clock.now())
        self.assertEqual(led.ungated_trades(), [])


class EnvRefusesUngatedHistory(Base):
    def test_env_refuses_in_a_normal_session_and_in_a_now_session(self):
        self.bare()
        for env in (self.env(clock=FixedClock(TUE_10)), self.env(now="2030-03-05 10:00")):
            with self.assertRaises(UngatedHistoryError) as c:
                env.open_ledger()
            self.assertIn("without the risk gate", str(c.exception))
            self.assertIn("T0001", str(c.exception))

    def test_env_accepts_a_gated_history_and_returns_a_gated_clocked_ledger(self):
        self.gated()
        env = self.env(clock=FixedClock(T("2030-03-05 11:00")))
        led = env.open_ledger()
        self.assertIsNotNone(led.entry_gate)
        self.assertIs(led.clock, env.clock)
        self.assertEqual(len(led.trades()), 3)

    def test_a_ledger_with_no_trades_is_fine_even_if_created_bare(self):
        PaperLedger.create("1000", TUE_10, CAL, MASTER, CHARGES, path=self.path).save()
        self.assertEqual(self.env(clock=FixedClock(TUE_10)).open_ledger().cash, PaperLedger.load(self.path, CAL, MASTER, CHARGES).cash)

    def test_the_tools_report_it_as_a_plain_error(self):
        self.bare()
        buf = io.StringIO()
        flags = ["--dir", self.dir, "--ledger", self.path, "--calendar", fixture("calendar-test.json"),
                 "--instruments", fixture("master-synthetic/master.json"), "--charges", fixture("charges-test.json"),
                 "--now", "2030-03-05 10:00"]
        code = risk_cli.main(["status"] + flags, out=buf)
        self.assertEqual(code, 1)
        self.assertIn("error:", buf.getvalue())
        self.assertIn("without the risk gate", buf.getvalue())

    def test_the_cli_that_only_reads_still_shows_such_a_ledger(self):
        from india_market import cli
        self.bare()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["portfolio", "--price", "RELIANCE=100", "--price", "TCS=100", "--ledger", self.path, "--calendar",
                             fixture("calendar-test.json"), "--instruments", fixture("master-synthetic/master.json"),
                             "--charges", fixture("charges-test.json"), "--now", "2030-03-05 10:00"])
        self.assertEqual(code, 0)
        self.assertIn("PAPER ledger", buf.getvalue())


class LegacyV1Files(Base):
    def legacy(self, build=None):
        """A file as written before integrity records and the journal existed: neither block, no journal beside it."""
        (build or self.bare)()
        self.edit(lambda r: (r.pop("integrity"), r.pop("journal")))
        for leftover in (PaperLedger.journal_path(self.path), PaperLedger.lock_path(self.path)):
            os.remove(leftover)                                  # fixture only

    def test_a_legacy_file_loads_and_reads_but_every_write_is_refused(self):
        self.legacy()
        led = self.load()
        self.assertTrue(led.legacy)
        self.assertEqual(led.ungated_trades(), [])
        self.assertEqual(led.summary()["trades"], 3)
        self.assertTrue(led.holdings())
        self.assertTrue(led.mark_to_market({"TCS": "100", "RELIANCE": "100"})["lines"])
        before = self.file_bytes()
        for fn in (lambda: led.buy("TCS", 1, "100", T("2030-03-05 11:00")),
                   lambda: led.sell("TCS", 1, "100", T("2030-03-05 11:00")),
                   lambda: led.squareoff_intraday({"TCS": "100"}, T("2030-03-05 15:00")),
                   lambda: led.save()):
            with self.assertRaises(LegacyLedgerError):
                fn()
        self.assertEqual(self.file_bytes(), before)
        self.assertEqual(len(led.trades()), 3)

    def test_legacy_is_read_only_even_when_the_session_is_not(self):
        self.legacy()
        env = self.env(clock=FixedClock(T("2030-03-05 11:00")))
        led = env.open_ledger()
        self.assertTrue(led.legacy)
        self.assertFalse(led.read_only)
        with self.assertRaises(LegacyLedgerError) as c:
            led.buy("TCS", 1, "100", env.clock.now())
        self.assertIn("legacy", str(c.exception))
        self.assertIn("read-only", str(c.exception))

    def test_a_legacy_file_is_still_checked_strictly(self):
        for name, fn in (("cash edited", lambda r: r.update(cash="1.00")),
                         ("cash_after edited", lambda r: r["trades"][0].update(cash_after="1.00")),
                         ("unknown field", lambda r: r.update(extra=1)),
                         ("counter rewound", lambda r: r["counters"].update(trade=0)),
                         ("a field deleted", lambda r: r["trades"][0].pop("time"))):
            self.legacy()
            self.edit(fn)
            with self.assertRaises(LedgerError, msg=name):
                self.load()

    def test_new_ledgers_are_never_legacy_and_unknown_integrity_versions_are_refused(self):
        led = PaperLedger.create("1000", TUE_10, CAL, MASTER, CHARGES, path=self.path)
        self.assertFalse(led.legacy)
        led.save()
        self.assertFalse(self.load().legacy)
        for bad in (0, 2, "1", True, None):
            self.edit(lambda r, bad=bad: r["integrity"].update(version=bad))
            with self.assertRaises(LedgerError, msg=repr(bad)):
                self.load()
            self.edit(lambda r: r["integrity"].update(version=1))
        self.edit(lambda r: r.update(schema=2))                 # the existing schema rule is unchanged
        with self.assertRaises(LedgerError):
            self.load()


class ReplayedAndDuplicatedTrades(Base):
    def test_a_copied_trade_is_refused_however_it_is_renumbered(self):
        for renumber in (False, True):
            self.gated()

            def dup(r):
                t = copy.deepcopy(r["trades"][2])
                if renumber:
                    t["id"], t["seq"] = "T0004", 4
                r["trades"].append(t)
            self.edit(dup)
            with self.assertRaises(LedgerError, msg=str(renumber)):
                self.load()

    def test_a_buy_replayed_with_its_lot_and_cash_still_has_to_agree_with_its_charges_and_gate_proof(self):
        self.gated()

        def replay(r):
            t = copy.deepcopy(r["trades"][2])                    # RELIANCE entry, copied with a fresh id
            t["id"], t["seq"], t["lot_id"] = "T0004", 4, "L0003"
            r["trades"].append(t)
            lot = copy.deepcopy(r["lots"][1])
            lot["id"], lot["trade_id"] = "L0003", "T0004"
            r["lots"].append(lot)
            r["counters"].update(trade=4, lot=3)
        self.edit(replay)
        with self.assertRaises(LedgerError):                     # cash (and cash_after) were not reduced for it
            self.load()

    def test_an_older_self_consistent_file_still_loads_in_phase_a(self):
        """Known limit, stated plainly: replacing the file with an older consistent copy is not detectable here.
        Generation counters and the hash chain (Phase B) are what address it."""
        led = self.gated()
        old = self.file_bytes()
        old_journal = open_bytes(PaperLedger.journal_path(self.path))
        led.clock.set("2030-03-05 11:00")
        led.sell("RELIANCE", 8, "99", led.clock.now())
        led.save()
        with open(self.path, "wb") as fh:
            fh.write(old)
        # Phase B: the journal remembers the newer commit, so restoring only the snapshot is now DETECTED
        with self.assertRaises(LedgerError):
            self.load()                                           # a session that can write refuses
        self.assertEqual(len(self.load(read_only=True).trades()), 4)    # a reader sees the committed journal's state
        # still true, stated plainly: restoring BOTH files from the same earlier moment is not detectable
        with open(PaperLedger.journal_path(self.path), "wb") as fh:
            fh.write(old_journal)
        self.assertEqual(len(self.load().trades()), 3)


class ValidatorHasNoFalsePositives(Base):
    """The main hazard of strict checks is refusing a good ledger. Random but seeded histories, many products,
    lots, partial sells, DP-charge days and square-offs: every state the ledger itself produces must verify,
    save and reload to an identical state."""

    def run_sequence(self, seed):
        self.clear_ledger_files()
        rng = random.Random(seed)
        led = PaperLedger.create("100000", T("2030-03-05 09:00"), CAL, MASTER, CHARGES, path=self.path)
        day1, day2 = T("2030-03-05 09:30"), T("2030-03-06 09:30")
        done = 0
        for day in (day1, day2):
            now = day
            for _ in range(rng.randint(8, 30)):
                now += dt.timedelta(minutes=rng.randint(1, 9))
                if now.hour >= 15:
                    break
                symbol = rng.choice(["TCS", "RELIANCE"])
                product = rng.choice(["INTRADAY", "DELIVERY"])
                qty = rng.randint(1, 9)
                price = "%d.%02d" % (rng.randint(95, 110), rng.choice([0, 5, 10, 25, 50, 95]))
                try:
                    if rng.random() < 0.55:
                        led.buy(symbol, qty, price, now, product=product)
                    else:
                        led.sell(symbol, qty, price, now, product=product)
                    done += 1
                except OrderRejected:
                    pass
                self.assertTrue(led.verify())
            held = dict((h["symbol"], "100.00") for h in led.holdings() if h["product"] == "INTRADAY")
            end = day.replace(hour=15, minute=10)
            if held:
                try:
                    led.squareoff_intraday(held, end)
                except OrderRejected:
                    pass
            self.assertTrue(led.verify())
        led.save()
        again = self.load()
        self.assertEqual(again.state, led.state)
        return done

    def test_seeded_random_histories_always_verify_and_round_trip(self):
        total = sum(self.run_sequence(seed) for seed in range(60))
        self.assertGreater(total, 500)                           # the sequences really recorded plenty of trades


class SourceGuards(unittest.TestCase):
    """Enforcement by design, not convention: only the sanctioned modules build or load ledgers, and nothing
    outside the ledger class reaches its private state."""

    def shipped(self):
        files = glob.glob(os.path.join(ROOT, "india_market", "*.py"))
        files += glob.glob(os.path.join(ROOT, "trader-budget-india", "*.py")) + glob.glob(os.path.join(ROOT, "trader-risk-india", "risk.py"))
        return sorted(files)

    def trees(self):
        for path in self.shipped():
            with open(path, encoding="utf-8") as fh:
                yield os.path.relpath(path, ROOT), ast.parse(fh.read())

    def test_only_runtime_cli_and_the_isolated_demo_construct_or_load_a_paper_ledger(self):
        allowed = {os.path.join("india_market", "runtime.py"), os.path.join("india_market", "cli.py"),
                   os.path.join("india_market", "ledger.py")}
        demo_creates = []

        def walk(rel, node, function=None):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                function = node.name
            if isinstance(node, ast.Call):
                f = node.func
                named = (isinstance(f, ast.Name) and f.id == "PaperLedger") or \
                        (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in ("PaperLedger", "cls")
                         and f.attr in ("create", "load"))
                if named and isinstance(f, ast.Attribute) and f.value.id == "cls":
                    pass
                elif named and rel == os.path.join("india_market", "demo.py"):
                    self.assertTrue(isinstance(f, ast.Attribute) and f.value.id == "PaperLedger" and f.attr == "create")
                    self.assertEqual(function, "run_demo")
                    self.assertTrue(any(k.arg == "entry_gate" and isinstance(k.value, ast.Name) and k.value.id == "gate"
                                        for k in node.keywords))
                    self.assertTrue(any(isinstance(n, ast.Name) and n.id == "path" for n in ast.walk(node)))
                    demo_creates.append(node)
                elif named:
                    self.assertIn(rel, allowed, "%s builds or loads a ledger" % rel)
            for child in ast.iter_child_nodes(node):
                walk(rel, child, function)

        for rel, tree in self.trees():
            walk(rel, tree)
        self.assertEqual(len(demo_creates), 1)

    def test_nothing_outside_the_ledger_touches_private_state_or_assigns_to_state(self):
        for rel, tree in self.trees():
            if rel.endswith(os.path.join("india_market", "ledger.py")):
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr in ("_state", "_entry_gate", "_clock", "_legacy", "_read_only"):
                    self.fail("%s reaches into a ledger's private attribute %s" % (rel, node.attr))
                if isinstance(node, (ast.Assign, ast.AugAssign)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    for tg in targets:
                        base = tg
                        while isinstance(base, ast.Subscript):
                            base = base.value
                        if isinstance(base, ast.Attribute) and base.attr == "state":
                            self.fail("%s assigns into .state" % rel)

    def test_open_ledger_refuses_ungated_history_in_source(self):
        with open(os.path.join(ROOT, "india_market", "runtime.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("ungated_trades()", src)
        self.assertIn("UngatedHistoryError", src)

    def test_save_verifies_before_it_writes(self):
        with open(os.path.join(ROOT, "india_market", "ledger.py"), encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        save = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "save"][0]
        calls = [(c.lineno, c.func.attr if isinstance(c.func, ast.Attribute) else getattr(c.func, "id", ""))
                 for c in ast.walk(save) if isinstance(c, ast.Call)]
        verify_line = min(l for l, name in calls if name == "verify")
        write_line = min(l for l, name in calls if name in ("mkstemp", "fdopen", "replace", "_write_snapshot",
                                                            "journal_append", "FileLock"))
        self.assertLess(verify_line, write_line)


if __name__ == "__main__":
    unittest.main()
