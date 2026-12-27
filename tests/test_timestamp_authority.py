"""Timestamp authority: the time an order is judged and recorded at comes from an injected clock, never from the caller.

Covers the audit's reproduced bypasses (each one an honest refusal that used to become a recorded entry when the caller
chose `at`), the exact 5-second boundary for buy, sell and square-off, invalid clocks, the construction rules shared by
PaperLedger.__init__/create/load, that a refused operation changes nothing, and that a session started with --now is
read-only. Deterministic: only FixedClock is used, never the real date."""
import argparse
import ast
import contextlib
import copy
import datetime as dt
import glob
import io
import json
import os
import tempfile
import unittest
from unittest import mock

import india_support
import synthetic_allowance
from india_support import ROOT, fixture
from india_market import cli
from india_market.clock import CLOCK_TOLERANCE, FixedClock, SystemClock, parse_ist
from india_market.errors import (ClockConfigError, ClockError, IndiaMarketError, LedgerError, OrderRejected,
                                 ReadOnlyLedgerError)
from india_market.ledger import PaperLedger
from india_market.orders import make_order
from india_market.risk import RiskContext, evaluate, make_gate
from india_market.runtime import Env, add_common_args
from india_market.settings import Settings

# TEST ONLY: this module uses the synthetic instrument bundle through the command-line tools
setUpModule, tearDownModule = synthetic_allowance.for_module()

T = parse_ist
CAL, MASTER, CHARGES = india_support.test_calendar(), india_support.test_master(), india_support.test_charges()
TUE_10 = T("2030-03-05 10:00")
BASE_RULES = {"budget_inr": 5000, "max_loss_per_trade_inr": 60, "max_daily_loss_inr": 120, "min_reward_risk": 1.0}
SEC = dt.timedelta(seconds=1)
NOT_AUTH = "TIMESTAMP_NOT_AUTHORITATIVE"
HONEST = object()          # "use the clock's own time" (None must stay available as a bad value to try)


def rules(**kw):
    d = dict(BASE_RULES)
    d.update(kw)
    return Settings(d)


def proposal(now, symbol="TCS", product="INTRADAY", qty=8, price="100", stop="97", target="108"):
    return make_order(symbol, "BUY", product, qty, price, now, stop=stop, target=target,
                      price_as_of=now - 20 * SEC, flat_by="15:15" if product == "INTRADAY" else None)


def plan_of(o):
    return {"stop": o["stop"], "target": o["target"], "fingerprint": o["fingerprint"], "flat_by": o["flat_by"]}


def core(led):
    """Everything in the ledger except the (documented) rejection log."""
    s = copy.deepcopy(led.state)
    s.pop("rejections")
    s.pop("journal")                    # the journal block counts commits; saving a refusal log entry advances it
    return s


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "ledger.json")
        self.clock = FixedClock(TUE_10)
        with open(os.path.join(self.dir, "config.json"), "w", encoding="utf-8") as fh:
            json.dump(BASE_RULES, fh)
        self.led = self.new_ledger()

    def env(self, now=None, clock=None):
        """The command-line Env over this test's folder: `now` is the --now flag, `clock` an injected (test) clock."""
        p = argparse.ArgumentParser()
        add_common_args(p)
        argv = ["--dir", self.dir, "--ledger", self.path, "--calendar", fixture("calendar-test.json"),
                "--instruments", fixture("master-synthetic/master.json"), "--charges", fixture("charges-test.json")]
        if now:
            argv += ["--now", now]
        return Env(p.parse_args(argv), clock=clock)

    def new_ledger(self, cash="5000", settings=None, master=MASTER):
        for leftover in (self.path, PaperLedger.journal_path(self.path), PaperLedger.lock_path(self.path)):
            if os.path.lexists(leftover):                       # fixture only: a ledger is never created over an
                os.remove(leftover)                             # existing one, so this test's own earlier one goes
        gate = make_gate(settings or rules(), CHARGES, master, CAL, self.clock)
        led = PaperLedger.create(cash, T("2030-03-05 09:00"), CAL, master, CHARGES, path=self.path, entry_gate=gate,
                                 clock=self.clock)
        led.save()
        return led

    def file_bytes(self):
        with open(self.path, "rb") as fh:
            return fh.read()

    def enter(self, led=None, at=HONEST, symbol="TCS", product="INTRADAY", proposal_at=None, price_as_of=None, **kw):
        """Try to record an entry. By default everything is honest: proposal, quote and `at` are the clock's time."""
        led = led or self.led
        now = self.clock.now()
        o = proposal(proposal_at or now, symbol=symbol, product=product, **kw)
        return led.buy(symbol, o["qty"], o["limit_price"], now if at is HONEST else at, product=product,
                       price_as_of=price_as_of or now - 20 * SEC, plan=plan_of(o))

    def refused(self, fn, code, led=None):
        """fn must be refused with `code`, and must change nothing but append one rejection, logged at the CLOCK's time."""
        led = led or self.led
        before, file_before, n = core(led), self.file_bytes(), len(led.rejections())
        with self.assertRaises(OrderRejected) as c:
            fn()
        self.assertEqual(c.exception.code, code, c.exception.reason)
        self.assertEqual(core(led), before, "a refused operation must change nothing")
        self.assertEqual(self.file_bytes(), file_before, "a refused operation must not touch the file")
        self.assertEqual(len(led.rejections()), n + 1)
        self.assertEqual(led.rejections(1)[0]["code"], code)
        self.assertEqual(led.rejections(1)[0]["time"], str(self.clock.now()))
        return c.exception

    def hold(self, symbol="TCS", product="INTRADAY"):
        t = self.enter(symbol=symbol, product=product)
        self.led.save()
        return t


class NaiveClock(object):
    def now(self):
        return dt.datetime(2030, 3, 5, 10, 0)


class NotADatetimeClock(object):
    def now(self):
        return "2030-03-05 10:00"


class BrokenClock(object):
    def now(self):
        raise ClockError("the clock source is gone")


class BypassesFromTheAudit(Base):
    """Each scenario: the honest attempt is refused for its real reason; the same attempt with a chosen `at` is refused
    as not authoritative. Neither is recorded."""

    def both(self, honest_code, fake_at, **kw):
        self.refused(lambda: self.enter(**kw), honest_code)
        self.refused(lambda: self.enter(at=fake_at, **kw), NOT_AUTH)
        self.assertEqual(self.led.trades(), [])

    def test_1_past_the_entry_window_and_flat_by_backdated_to_the_morning(self):
        self.clock.set("2030-03-05 15:20")
        self.both("OUTSIDE_ENTRY_WINDOW", T("2030-03-05 10:00"))

    def test_2_market_closed_backdated(self):
        self.clock.set("2030-03-05 20:00")
        self.both("MARKET_CLOSED", T("2030-03-05 10:00"))

    def test_3_saturday_backdated(self):
        self.clock.set("2030-03-09 10:00")
        self.both("MARKET_CLOSED", T("2030-03-05 10:00"))

    def test_4_old_quote_with_a_matching_old_at(self):
        old = T("2030-03-05 07:00")
        self.refused(lambda: self.enter(price_as_of=old), "STALE_PRICE")
        self.refused(lambda: self.enter(price_as_of=old, at=old + 20 * SEC), NOT_AUTH)

    def test_5_yesterdays_proposal_recorded_today(self):
        self.clock.set("2030-03-06 10:00")
        self.both("PLAN_FINGERPRINT_MISMATCH", T("2030-03-05 10:00"), proposal_at=TUE_10)

    def test_6_stale_instrument_master(self):
        self.clock.set("2030-03-13 10:00")                         # master as_of 2030-03-03, limit 7 days
        self.both("STALE_INSTRUMENT_DATA", T("2030-03-05 10:00"))

    def test_7_trade_cap_reached_then_forward_dated(self):
        led = self.new_ledger(settings=rules(max_trades_per_day=1))
        self.enter(led=led)
        self.clock.set("2030-03-05 10:10")
        led.sell("TCS", 8, "101", self.clock.now())
        self.clock.set("2030-03-05 10:20")
        self.refused(lambda: self.enter(led=led, symbol="RELIANCE"), "MAX_TRADES_REACHED", led=led)
        self.refused(lambda: self.enter(led=led, symbol="RELIANCE", at=T("2030-03-06 10:00")), NOT_AUTH, led=led)

    def test_8_daily_loss_limit_hit_then_forward_dated(self):
        self.enter()
        self.clock.set("2030-03-05 10:10")
        sold = self.led.sell("TCS", 8, "85", self.clock.now())
        self.assertLess(sold["realised_pnl"], -120)
        self.clock.set("2030-03-05 10:20")
        self.refused(lambda: self.enter(symbol="RELIANCE"), "DAILY_LOSS_LIMIT_HIT")
        self.refused(lambda: self.enter(symbol="RELIANCE", at=T("2030-03-06 10:00")), NOT_AUTH)

    def test_9_an_exit_cannot_be_backdated_to_hide_a_loss(self):
        loose = rules(max_loss_per_trade_inr=100)      # test-local limit: DELIVERY charges are heavy
        self.led = self.new_ledger(settings=loose)
        self.enter(product="DELIVERY", target="130")
        self.clock.set("2030-03-06 10:00")
        self.refused(lambda: self.led.sell("TCS", 8, "75", T("2030-03-05 15:00"), product="DELIVERY"), NOT_AUTH)
        t = self.led.sell("TCS", 8, "75", self.clock.now(), product="DELIVERY")                 # the honest exit works
        self.assertEqual(t["time"], self.clock.now().isoformat())
        self.assertLess(t["realised_pnl"], -190)
        from india_market.risk import todays_numbers
        realised, _ = todays_numbers(RiskContext(loose, CHARGES, MASTER, CAL, self.led, self.clock.now()))
        self.assertEqual(realised, t["realised_pnl"])                                           # counted on the real day

    def test_a_forward_dated_entry_cannot_trap_the_exit(self):
        self.refused(lambda: self.enter(at=T("2030-03-06 10:00")), NOT_AUTH)
        self.enter()
        self.clock.set("2030-03-05 10:30")
        self.assertEqual(self.led.sell("TCS", 8, "101", self.clock.now())["side"], "SELL")

    def test_the_proposal_age_and_day_checks_are_now_judged_at_the_clocks_time(self):
        o = proposal(TUE_10)
        self.clock.set("2030-03-05 10:00")
        t = self.led.buy("TCS", 8, "100", TUE_10 + 3 * SEC, price_as_of=TUE_10 - 20 * SEC, plan=plan_of(o))
        self.assertEqual(t["time"], TUE_10.isoformat())               # the clock's time, not the caller's


class RulesAreJudgedAtTheClocksTime(Base):
    def test_a_time_inside_the_tolerance_does_not_move_the_judgement_to_the_callers_time(self):
        self.clock.set("2030-03-05 14:30:01")                          # entries stop at 14:30
        self.refused(lambda: self.enter(at=T("2030-03-05 14:29:58")), "OUTSIDE_ENTRY_WINDOW")

    def test_an_accepted_entry_is_stored_at_the_clocks_time(self):
        for off in (-4, 0, 4):
            led = self.new_ledger()
            t = self.enter(led=led, at=TUE_10 + off * SEC)
            self.assertEqual(t["time"], TUE_10.isoformat())
            self.assertEqual(led.open_lots()[0]["buy_time"], TUE_10.isoformat())


class ToleranceBoundary(Base):
    """Exactly 5 seconds either way is accepted; one microsecond more is refused. Buy, sell and square-off."""
    EDGE = CLOCK_TOLERANCE
    OVER = CLOCK_TOLERANCE + dt.timedelta(microseconds=1)

    def test_the_tolerance_is_five_seconds(self):
        self.assertEqual(CLOCK_TOLERANCE, dt.timedelta(seconds=5))

    def test_buy(self):
        for sign in (1, -1):
            led = self.new_ledger()
            self.assertEqual(self.enter(led=led, at=TUE_10 + sign * self.EDGE)["side"], "BUY")
            led = self.new_ledger()
            self.refused(lambda: self.enter(led=led, at=TUE_10 + sign * self.OVER), NOT_AUTH, led=led)

    def test_sell(self):
        for sign in (1, -1):
            self.led = self.new_ledger()
            self.hold()
            self.clock.set("2030-03-05 10:30")
            now = self.clock.now()
            self.refused(lambda: self.led.sell("TCS", 8, "101", now + sign * self.OVER), NOT_AUTH)
            t = self.led.sell("TCS", 8, "101", now + sign * self.EDGE)
            self.assertEqual(t["time"], now.isoformat())
            self.clock.set(TUE_10)

    def test_squareoff(self):
        for sign in (1, -1):
            self.led = self.new_ledger()
            self.hold()
            self.clock.set("2030-03-05 15:00")
            now = self.clock.now()
            self.refused(lambda: self.led.squareoff_intraday({"TCS": "101"}, now + sign * self.OVER), NOT_AUTH)
            done = self.led.squareoff_intraday({"TCS": "101"}, now + sign * self.EDGE)
            self.assertEqual([t["time"] for t in done], [now.isoformat()])
            self.clock.set(TUE_10)


class FailedOperationsChangeNothing(Base):
    def test_failed_buy_sell_and_squareoff_leave_state_and_file_unchanged_except_the_rejection_log(self):
        self.hold()
        before_core, file_before = core(self.led), self.file_bytes()
        n0 = len(self.led.rejections())
        self.clock.set("2030-03-05 15:00")
        fake = T("2030-03-05 10:05")
        failures = [
            (lambda: self.enter(symbol="RELIANCE", at=fake), NOT_AUTH),
            (lambda: self.led.sell("TCS", 8, "101", fake), NOT_AUTH),
            (lambda: self.led.sell("TCS", 99, "101", self.clock.now()), "INSUFFICIENT_HOLDINGS"),
            (lambda: self.led.squareoff_intraday({"TCS": "101"}, fake), NOT_AUTH),
        ]
        for fn, code in failures:
            self.refused(fn, code)
        self.assertEqual(core(self.led), before_core)
        self.assertEqual(self.file_bytes(), file_before)
        self.assertEqual(len(self.led.rejections()), n0 + len(failures))
        # persisting afterwards adds ONLY the rejection log
        self.led.save()
        again = PaperLedger.load(self.path, CAL, MASTER, CHARGES)
        self.assertEqual(core(again), before_core)
        self.assertEqual(len(again.rejections()), n0 + len(failures))
        self.assertEqual(str(again.cash), str(self.led.cash))
        self.assertEqual(again.holdings(), self.led.holdings())

    def test_a_refused_squareoff_closes_nothing(self):
        self.hold()
        self.clock.set("2030-03-05 15:00")
        self.refused(lambda: self.led.squareoff_intraday({"TCS": "101"}, T("2030-03-05 14:00")), NOT_AUTH)
        self.assertEqual(self.led.holdings()[0]["qty"], 8)


class InvalidClocks(Base):
    def test_a_gate_cannot_be_built_without_a_usable_clock(self):
        for bad in (None, object(), "now", 12345, mock.Mock(now=None)):
            with self.assertRaises(ClockConfigError) as c:
                make_gate(rules(), CHARGES, MASTER, CAL, bad)
            self.assertIsInstance(c.exception, ValueError)
        with self.assertRaises(TypeError):
            make_gate(rules(), CHARGES, MASTER, CAL)                  # the clock is a required argument

    def test_a_naive_clock_value_is_refused_not_guessed(self):
        for clock in (NaiveClock(), NotADatetimeClock(), BrokenClock()):
            gate = make_gate(rules(), CHARGES, MASTER, CAL, clock)
            led = PaperLedger.create("5000", TUE_10, CAL, MASTER, CHARGES, path=self.path, entry_gate=gate, clock=clock)
            o = proposal(TUE_10)
            before = core(led)
            with self.assertRaises(OrderRejected) as c:
                led.buy("TCS", 8, "100", TUE_10, price_as_of=TUE_10 - 20 * SEC, plan=plan_of(o))
            self.assertEqual(c.exception.code, "BAD_TIME", type(clock).__name__)
            self.assertEqual(core(led), before)
            self.assertEqual(led.rejections(1)[0]["code"], "BAD_TIME")
            with self.assertRaises(OrderRejected) as c:                # sell and square-off fail closed too
                led.sell("TCS", 1, "100", TUE_10)
            self.assertEqual(c.exception.code, "BAD_TIME")
            with self.assertRaises(OrderRejected):
                led.squareoff_intraday({}, TUE_10)

    def test_the_gate_itself_refuses_a_bad_clock_value(self):
        for clock in (NaiveClock(), NotADatetimeClock(), BrokenClock()):
            gate = make_gate(rules(), CHARGES, MASTER, CAL, clock)
            led = mock.Mock(clock=clock)
            with self.assertRaises(OrderRejected) as c:
                gate(led, {"at": TUE_10})
            self.assertEqual(c.exception.code, "BAD_TIME")

    def test_a_naive_or_garbage_caller_time_is_refused(self):
        for at in (dt.datetime(2030, 3, 5, 10, 0), "2030-03-05 10:00", None, 1.5):
            self.refused(lambda at=at: self.enter(at=at), "BAD_TIME")

    def test_the_gate_refuses_a_ledger_on_a_different_clock(self):
        other = FixedClock(TUE_10)
        gate = make_gate(rules(), CHARGES, MASTER, CAL, self.clock)
        with self.assertRaises(OrderRejected) as c:
            gate(mock.Mock(clock=other), {"at": TUE_10})
        self.assertEqual(c.exception.code, "CLOCK_MISMATCH")


class ConstructionRules(Base):
    """A gated ledger never silently falls back to ungated or unclocked. create(), load() and __init__ agree."""

    def gate(self, clock=None):
        return make_gate(rules(), CHARGES, MASTER, CAL, clock or self.clock)

    def builders(self):
        state = copy.deepcopy(self.led.state)
        create = lambda **kw: PaperLedger.create("1000", TUE_10, CAL, MASTER, CHARGES, **kw)
        load = lambda **kw: PaperLedger.load(self.path, CAL, MASTER, CHARGES, **kw)
        init = lambda **kw: PaperLedger(copy.deepcopy(state), CAL, MASTER, CHARGES, **kw)
        return (("create", create), ("load", load), ("init", init))

    def test_a_gate_without_a_clock_is_refused_everywhere(self):
        for name, build in self.builders():
            with self.assertRaises(LedgerError, msg=name):
                build(entry_gate=self.gate())

    def test_a_gate_and_ledger_on_different_clocks_is_refused_everywhere(self):
        for name, build in self.builders():
            with self.assertRaises(LedgerError, msg=name):
                build(entry_gate=self.gate(), clock=FixedClock(TUE_10))

    def test_a_gate_that_was_not_built_by_make_gate_is_refused_everywhere(self):
        for name, build in self.builders():
            for bad in (lambda ledger, entry: None, "gate", 1):
                with self.assertRaises(LedgerError, msg=name):
                    build(entry_gate=bad, clock=self.clock)

    def test_an_unusable_clock_is_refused_everywhere(self):
        for name, build in self.builders():
            for bad in (object(), "now", 5):
                with self.assertRaises(ClockConfigError, msg=name):
                    build(clock=bad)
                with self.assertRaises(ClockError, msg=name):
                    build(entry_gate=self.gate(), clock=bad)

    def test_the_correct_wiring_builds_in_all_three(self):
        for name, build in self.builders():
            led = build(entry_gate=self.gate(), clock=self.clock)
            self.assertIs(led.clock, self.clock, name)
            self.assertIs(led.entry_gate.clock, self.clock, name)
            self.assertFalse(led.read_only, name)

    def test_a_clock_with_no_gate_is_allowed_and_still_checks_timestamps(self):
        led = PaperLedger.create("1000", TUE_10, CAL, MASTER, CHARGES, clock=self.clock)
        self.assertIsNone(led.entry_gate)
        with self.assertRaises(OrderRejected) as c:
            led.buy("TCS", 1, "100", T("2030-03-05 11:00"))
        self.assertEqual(c.exception.code, NOT_AUTH)
        self.assertEqual(led.buy("TCS", 1, "100", TUE_10)["time"], TUE_10.isoformat())

    def test_clock_gate_and_read_only_flag_cannot_be_replaced_afterwards(self):
        for attr in ("clock", "entry_gate", "read_only"):
            with self.assertRaises(AttributeError):
                setattr(self.led, attr, None)

    def test_the_bare_ledger_is_unchanged(self):
        bare = PaperLedger.create("1000", TUE_10, CAL, MASTER, CHARGES)
        self.assertIsNone(bare.clock)
        self.assertEqual(bare.buy("TCS", 1, "100", T("2030-03-05 10:00"))["time"], "2030-03-05T10:00:00+05:30")

    def test_the_sanctioned_loader_wires_one_clock_and_never_downgrades(self):
        env = self.env(clock=self.clock)
        led = env.open_ledger()
        self.assertIs(led.clock, env.clock)
        self.assertIs(led.entry_gate.clock, env.clock)
        for broken in ("make_gate", "PaperLedger.load"):
            with mock.patch("india_market.runtime." + broken, side_effect=IndiaMarketError("boom")):
                with self.assertRaises(IndiaMarketError):
                    env.open_ledger()


class ReadOnlyNowSessions(Base):
    def read_only_env(self):
        return self.env(now="2030-03-05 10:00")

    def test_now_makes_the_session_read_only_and_normal_sessions_use_the_system_clock(self):
        self.assertTrue(self.read_only_env().read_only)
        self.assertIsInstance(self.read_only_env().clock, FixedClock)
        p = argparse.ArgumentParser()
        add_common_args(p)
        normal = Env(p.parse_args(["--dir", self.dir]))
        self.assertFalse(normal.read_only)
        self.assertIsInstance(normal.clock, SystemClock)

    def test_every_mutation_fails_explicitly_and_changes_nothing(self):
        self.hold()
        led = self.read_only_env().open_ledger()
        self.assertTrue(led.read_only)
        file_before, state_before = self.file_bytes(), copy.deepcopy(led.state)
        o = proposal(TUE_10, symbol="RELIANCE")
        for fn in (lambda: led.buy("RELIANCE", 8, "100", TUE_10, price_as_of=TUE_10 - 20 * SEC, plan=plan_of(o)),
                   lambda: led.buy("RELIANCE", 8, "100", TUE_10),
                   lambda: led.sell("TCS", 8, "101", TUE_10),
                   lambda: led.squareoff_intraday({"TCS": "101"}, TUE_10),
                   lambda: led.save()):
            with self.assertRaises(ReadOnlyLedgerError):
                fn()
        self.assertEqual(led.state, state_before)                     # not even a rejection was logged
        self.assertEqual(self.file_bytes(), file_before)
        self.assertEqual([t["side"] for t in led.trades()], ["BUY"])

    def test_it_can_still_inspect_and_run_read_only_risk_checks(self):
        self.hold()
        env = self.read_only_env()
        led = env.open_ledger()
        self.assertEqual(led.summary()["trades"], 1)
        self.assertEqual(led.holdings()[0]["symbol"], "TCS")
        self.assertEqual(led.mark_to_market({"TCS": "101"})["lines"][0]["symbol"], "TCS")
        v = evaluate(proposal(TUE_10, symbol="RELIANCE"), RiskContext(env.settings, env.charges, env.master, env.calendar(), led, env.now))
        self.assertIn(v["verdict"], ("PASS", "BLOCK"))
        past = evaluate(proposal(T("2030-03-04 10:00")), RiskContext(env.settings, env.charges, env.master, env.calendar(), led,
                                                                     T("2030-03-06 10:00")))              # a historical calculation
        self.assertIn("checked_at", past)
        self.assertEqual(len(led.rejections()), 0)

    def test_the_command_line_with_now_reads_but_cannot_create_a_ledger(self):
        base = ["--ledger", self.path, "--calendar", fixture("calendar-test.json"),
                "--instruments", fixture("master-synthetic/master.json"), "--charges", fixture("charges-test.json"),
                "--now", "2030-03-05 10:00"]
        self.hold()
        before = self.file_bytes()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(cli.main(["portfolio", "--price", "TCS=100"] + base), 0)
            self.assertEqual(cli.main(["history"] + base), 0)
        self.assertEqual(self.file_bytes(), before)
        fresh = os.path.join(self.dir, "new-ledger.json")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["init", "--cash", "1000"] + base[:0] + ["--ledger", fresh] + base[2:])
        self.assertEqual(code, 1)
        self.assertIn("init is not allowed with --now", buf.getvalue())
        self.assertFalse(os.path.exists(fresh))
        with contextlib.redirect_stdout(io.StringIO()):                 # --force on an existing ledger is refused as well
            self.assertEqual(cli.main(["init", "--cash", "1000", "--force"] + base), 1)
        self.assertEqual(self.file_bytes(), before)

    def test_a_ledger_created_read_only_cannot_save(self):
        led = PaperLedger.create("1000", TUE_10, CAL, MASTER, CHARGES, path=os.path.join(self.dir, "x.json"), read_only=True)
        with self.assertRaises(ReadOnlyLedgerError):
            led.save()
        self.assertFalse(os.path.exists(os.path.join(self.dir, "x.json")))

    def test_the_read_only_flag_is_also_honoured_by_load(self):
        self.hold()
        led = PaperLedger.load(self.path, CAL, MASTER, CHARGES, read_only=True)
        with self.assertRaises(ReadOnlyLedgerError):
            led.sell("TCS", 8, "101", TUE_10)


class LegitimateSessions(Base):
    def test_a_normal_session_with_an_injected_clock_records_entries_and_exits(self):
        env = self.env(clock=self.clock)
        self.assertFalse(env.read_only)
        led = env.open_ledger()
        o = proposal(TUE_10)
        t = led.buy("TCS", 8, "100", TUE_10, price_as_of=TUE_10 - 20 * SEC, plan=plan_of(o))
        self.clock.set("2030-03-05 11:00")
        s = led.sell("TCS", 8, "101", self.clock.now())
        o2 = proposal(self.clock.now(), symbol="RELIANCE")
        led.buy("RELIANCE", 8, "100", self.clock.now(), price_as_of=self.clock.now() - 20 * SEC, plan=plan_of(o2))
        self.clock.set("2030-03-05 15:00")
        done = led.squareoff_intraday({"RELIANCE": "99"}, self.clock.now())
        led.save()
        again = PaperLedger.load(self.path, CAL, MASTER, CHARGES)
        self.assertEqual([x["side"] for x in again.trades()], ["BUY", "SELL", "BUY", "SELL"])
        self.assertEqual(again.open_lots(), [])
        self.assertEqual((t["time"], s["time"], done[0]["time"]),
                         ("2030-03-05T10:00:00+05:30", "2030-03-05T11:00:00+05:30", "2030-03-05T15:00:00+05:30"))
        self.assertTrue(done[0]["squareoff"])

    def test_an_honest_exit_is_never_blocked_by_the_risk_rules(self):
        self.enter()
        self.clock.set("2030-03-05 15:25")                             # after every entry rule
        self.assertEqual(self.led.sell("TCS", 8, "95", self.clock.now())["side"], "SELL")


class SourceGuards(unittest.TestCase):
    def sources(self):
        skip = os.sep + "tests" + os.sep
        out = []
        for pattern in ("india_market/*.py", "trader-*/*.py"):
            out += [p for p in glob.glob(os.path.join(ROOT, pattern)) if skip not in p]
        return sorted(out)

    def calls(self):
        for path in self.sources():
            with open(path, encoding="utf-8") as fh:
                for node in ast.walk(ast.parse(fh.read())):
                    if isinstance(node, ast.Call):
                        yield path, node

    def name(self, node):
        f = node.func
        return f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else None)

    def test_system_clock_is_only_constructed_by_the_command_lines_and_the_runtime(self):
        allowed = {os.path.join("india_market", "cli.py"), os.path.join("india_market", "runtime.py")}
        found = {os.path.relpath(p, ROOT) for p, n in self.calls() if self.name(n) == "SystemClock"}
        self.assertTrue(found <= allowed, found)
        self.assertEqual(found, allowed)

    def test_shipped_code_builds_the_gate_only_in_runtime_or_the_isolated_fictional_demo(self):
        gates = [(p, n) for p, n in self.calls() if self.name(n) == "make_gate"]
        self.assertEqual([os.path.relpath(p, ROOT) for p, _ in gates],
                         [os.path.join("india_market", "demo.py"), os.path.join("india_market", "runtime.py")])
        for path, node in gates:
            self.assertEqual(len(node.args) + len(node.keywords), 5)
            if path.endswith(os.path.join("india_market", "demo.py")):
                self.assertTrue(any(isinstance(a, ast.Name) and a.id == "clock" for a in node.args))
            else:
                self.assertTrue(any(isinstance(a, ast.Attribute) and a.attr == "clock" for a in node.args))

    def test_the_sanctioned_loader_passes_the_same_clock_to_the_ledger_and_the_read_only_flag(self):
        loads = [n for p, n in self.calls() if p.endswith("runtime.py") and self.name(n) == "load"]
        self.assertEqual(len(loads), 1)
        self.assertEqual({k.arg for k in loads[0].keywords}, {"entry_gate", "clock", "read_only"})


if __name__ == "__main__":
    unittest.main()
