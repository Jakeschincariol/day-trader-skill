"""india_market.risk: every rule on its own, boundaries, missing data, and the ledger's entry gate.

Fixture world: synthetic 2030 data. TCS has tick 0.05. Charges are the frozen test rates. The base order is 8 x TCS
at 100, stop 97, target 108, INTRADAY, flat by 15:15, priced 20 s before 10:00 on Tuesday 5 March 2030, which is
8 shares, buy charges 5.94, sell charges at the stop 6.11, all-in loss 36.05, net reward 51.90, net reward:risk 1.44,
cash needed 805.94 (worked out by hand in test_india_sizing). A test that wants ONE rule to fail changes only what
that rule looks at, and says so."""
import copy
import datetime as dt
import json
import unittest
from decimal import Decimal

import india_support
from india_market.charges import DELIVERY, INTRADAY, SELL, leg_charges
from india_market.clock import FixedClock, parse_ist
from india_market.errors import OrderRejected
from india_market.instruments import InstrumentMaster
from india_market.ledger import PaperLedger
from india_market.nse_calendar import NSECalendar
from india_market.orders import make_order, proposal_document
from india_market.risk import RiskContext, check_document, evaluate, make_gate, open_position_risk, status_report, todays_numbers
from india_market import risk
from india_market.settings import Settings

D = Decimal
T = parse_ist
CAL, MASTER, CHARGES = india_support.test_calendar(), india_support.test_master(), india_support.test_charges()
NOW = T("2030-03-05 10:00")


def settings(**kw):
    base = {"budget_inr": 1000, "max_loss_per_trade_inr": 60, "max_daily_loss_inr": 120, "min_reward_risk": 1.0}
    base.update(kw)
    return Settings(base)


RULES = settings()


def order(now=NOW, qty=8, limit="100", stop="97", target="108", product="INTRADAY", symbol="TCS", price_age=20,
          flat_by="15:15", **kw):
    paof = None if price_age is None else now - dt.timedelta(seconds=price_age)
    return make_order(symbol, "BUY", product, qty, limit, now, stop=stop, target=target, price_as_of=paof,
                      flat_by=flat_by if product == INTRADAY or flat_by else None, **kw)


def _master_asof(day):
    with open(india_support.fixture("instruments-test.json"), encoding="utf-8") as fh:
        raw = json.load(fh)
    raw["as_of"] = day
    return InstrumentMaster.from_dict(raw)


PAST_MASTER = _master_asof("2030-03-01")     # current on Friday 1 March, so trades can be recorded on that day


def ledger(cash="1000", gate=None, master=MASTER, clock=None):
    return PaperLedger.create(cash, T("2030-03-05 09:00"), CAL, master, CHARGES, entry_gate=gate, clock=clock)


def ctx(led="new", rules=RULES, now=NOW, prices=None, master=MASTER, cal=CAL, charges=CHARGES):
    return RiskContext(rules, charges, master, cal, ledger() if led == "new" else led, now, prices=prices)


def verdict(o, **kw):
    return evaluate(o, ctx(**kw))


def codes(v):
    return [b["code"] for b in v["blocks"]]


def plan_of(o, **extra):
    p = {"stop": o["stop"], "target": o["target"], "fingerprint": o["fingerprint"], "flat_by": o["flat_by"]}
    p.update(extra)
    return p


def record(led, symbol, qty, price, at, sell_at=None, sell_price=None, product="INTRADAY", stop=None, target=None, plan=True):
    """Put an entry (and optionally its exit) into an UNGATED ledger through the low-level library."""
    kw = {}
    if plan:
        kw["plan"] = {"stop": stop or str(D(price) * D("0.97")), "target": target or str(D(price) * D("1.2")), "fingerprint": "f" * 64}
    led.buy(symbol, qty, price, at, product=product, **kw)
    if sell_at:
        led.sell(symbol, qty, sell_price, sell_at, product=product)


class Baseline(unittest.TestCase):
    def test_a_clean_proposal_passes_every_rule_with_the_budget_figures(self):
        v = verdict(order())
        self.assertEqual((v["verdict"], v["blocks"]), ("PASS", []))
        self.assertTrue(all(f["ok"] for f in v["checks"]))
        self.assertEqual({r for r in (f["rule"] for f in v["checks"])},
                         {"instrument", "plan", "session", "entry_window", "flat_by", "price", "max_loss", "reward_risk",
                          "cash", "daily_loss", "max_trades", "duplicates"})
        f = v["figures"]
        self.assertEqual({k: str(paise) for k, paise in ((k, f[k].quantize(D("0.01"))) for k in
                          ("buy_charges", "sell_charges_at_stop", "max_loss_all_in", "net_reward", "cash_needed"))},
                         {"buy_charges": "5.94", "sell_charges_at_stop": "6.11", "max_loss_all_in": "36.05",
                          "net_reward": "51.90", "cash_needed": "805.94"})
        self.assertEqual(str(f["net_reward_risk"].quantize(D("0.01"))), "1.44")
        self.assertIn("UNVERIFIED", " ".join(v["warnings"]))

    def test_evaluation_never_modifies_the_proposal(self):
        o = order()
        before = copy.deepcopy(o)
        verdict(o)
        verdict(order(stop="92", target="130"))
        self.assertEqual(o, before)

    def test_the_guard_against_editing_a_proposal_really_fires(self):
        # No rule edits a proposal today. If one ever did (say, to "fix" a stop so a trade passes), evaluation must stop dead.
        def tamper(o, fig, c):
            o.order["stop"] = "96.00"
            return []
        saved, risk.RULES = risk.RULES, (tamper,)
        try:
            with self.assertRaises(RuntimeError) as ctx_:
                evaluate(order(), ctx())
            self.assertIn("must never modify the proposal", str(ctx_.exception))
        finally:
            risk.RULES = saved
        self.assertEqual(verdict(order())["verdict"], "PASS")                    # and the engine is back to normal

    def test_a_block_leaves_the_stop_exactly_as_the_user_set_it_and_says_so(self):
        o = order(stop="92", target="130")
        before = copy.deepcopy(o)
        v = verdict(o)
        self.assertEqual(o, before)
        self.assertEqual(o["stop"], "92.00")
        text = " ".join(b["reason"] for b in v["blocks"])
        self.assertIn("your stop is unchanged and no limit was relaxed", text)

    def test_every_block_is_reported_not_just_the_first(self):
        v = verdict(order(now=T("2030-03-05 14:45"), stop="92", price_age=500), now=T("2030-03-05 14:45"))
        self.assertGreaterEqual(len(codes(v)), 4)
        for c in ("OUTSIDE_ENTRY_WINDOW", "STALE_PRICE", "MAX_LOSS_EXCEEDED", "POOR_RISK_REWARD"):
            self.assertIn(c, codes(v))


class MaxLossPerTrade(unittest.TestCase):
    def test_over_the_limit_blocks_only_that_rule(self):
        v = verdict(order(stop="92", target="130"))
        self.assertEqual(codes(v), ["MAX_LOSS_EXCEEDED"])

    def test_charges_are_inside_the_loss(self):
        # stop 92.50: the PRICE loss is exactly 60.00, which a price-only check would accept against a 60 limit.
        v = verdict(order(stop="92.50", target="130"))
        f = v["figures"]
        self.assertEqual(f["price_risk"], D("60.00"))
        self.assertEqual((str(f["buy_charges"]), str(f["sell_charges_at_stop"]), str(f["max_loss_all_in"])), ("5.94", "6.11", "72.05"))
        self.assertEqual(codes(v), ["MAX_LOSS_EXCEEDED"])
        self.assertIn("buy charges", v["blocks"][0]["reason"])

    def test_exact_boundary(self):
        self.assertEqual(verdict(order(), rules=settings(max_loss_per_trade_inr="36.05"))["verdict"], "PASS")
        self.assertEqual(codes(verdict(order(), rules=settings(max_loss_per_trade_inr="36.04"))), ["MAX_LOSS_EXCEEDED"])

    def test_sell_side_depository_charge_counts_for_delivery(self):
        i, d = verdict(order(), rules=settings(max_loss_per_trade_inr=100, max_daily_loss_inr=200))["figures"], \
            verdict(order(product="DELIVERY", flat_by=None), rules=settings(max_loss_per_trade_inr=100, max_daily_loss_inr=200))["figures"]
        self.assertEqual(d["sell_charges_at_stop"], leg_charges(CHARGES, SELL, 8, "97", DELIVERY).total)
        self.assertGreater(d["max_loss_all_in"], i["max_loss_all_in"] + 20)

    def test_a_missing_stop_is_a_block_never_zero_risk(self):
        v = verdict(order(stop=None))
        self.assertEqual((v["verdict"], codes(v)), ("BLOCK", ["MISSING_STOP"]))
        self.assertEqual(v["figures"], {})                        # nothing was computed from the missing value
        self.assertEqual(codes(verdict(order(target=None))), ["MISSING_TARGET"])

    def test_the_proposal_cannot_understate_its_own_risk(self):
        o = order(max_loss=D("1.00"))                             # a proposal claiming a tiny loss
        v = verdict(o)
        self.assertEqual(v["verdict"], "PASS")
        self.assertIn("recomputes to ₹36.05", " ".join(v["warnings"]))
        liar = dict(order(stop="92", target="130"), max_loss_inr="1.00")     # a real 76.04 loss (64.00 + 5.94 + 6.10) that claims to be 1.00
        v = verdict(liar)
        self.assertEqual(codes(v), ["MAX_LOSS_EXCEEDED"])                      # judged on the recomputed figure, not the claim
        self.assertIn("proposal states a max loss of ₹1.00 but it recomputes to ₹76.04", " ".join(v["warnings"]))


class NetRewardToRisk(unittest.TestCase):
    def test_poor_ratio_after_charges(self):
        self.assertEqual(codes(verdict(order(target="104"))), ["POOR_RISK_REWARD"])

    def test_target_that_cannot_beat_the_costs(self):
        v = verdict(order(target="100.05"))
        self.assertEqual(codes(v), ["TARGET_BELOW_COSTS"])

    def test_exact_boundary_net_of_charges(self):
        # net 51.90 / all-in 36.05 = 1.43966...
        self.assertEqual(verdict(order(), rules=settings(min_reward_risk="1.4396"))["verdict"], "PASS")
        self.assertEqual(codes(verdict(order(), rules=settings(min_reward_risk="1.4397"))), ["POOR_RISK_REWARD"])

    def test_the_gate_uses_the_exact_ratio_not_the_rounded_one(self):
        # target 106: net 35.91 / 36.05 = 0.9961, which rounds to 1.00 but must fail a minimum of 1.0
        self.assertEqual(codes(verdict(order(target="106"))), ["POOR_RISK_REWARD"])

    def test_gross_ratio_does_not_decide_it(self):
        v = verdict(order(target="104"))       # gross 4:3 = 1.33 would pass a 1.0 minimum; net does not
        self.assertEqual(codes(v), ["POOR_RISK_REWARD"])


class CashAndSize(unittest.TestCase):
    def test_cash_boundary_to_the_paisa(self):
        self.assertEqual(verdict(order(), led=ledger("905.94"))["verdict"], "PASS")     # 905.94 - 100 buffer = 805.94 needed
        self.assertEqual(codes(verdict(order(), led=ledger("905.93"))), ["INSUFFICIENT_CASH"])

    def test_not_enough_cash(self):
        v = verdict(order(), led=ledger("700"))
        self.assertEqual(codes(v), ["INSUFFICIENT_CASH"])
        self.assertIn("No margin is ever used", v["blocks"][0]["reason"])

    def test_cash_never_goes_negative_so_there_is_no_borrowing_to_fall_back_on(self):
        led = ledger("1000")
        self.assertGreaterEqual(led.cash, 0)
        huge = verdict(order(qty=100, limit="100", stop="99.5", target="130"), led=led)
        for c in ("POSITION_CAP", "MAX_ORDER", "INSUFFICIENT_CASH"):
            self.assertIn(c, codes(huge))                  # 10,000 of shares on 1,000 of cash: every cash-side limit says no

    def test_position_cap_max_order_and_minimum_order(self):
        self.assertEqual(codes(verdict(order(), rules=settings(max_position_pct=79))), ["POSITION_CAP"])        # cap 790 < 800
        self.assertEqual(codes(verdict(order(), rules=settings(max_order_inr=799))), ["MAX_ORDER"])
        self.assertEqual(codes(verdict(order(), rules=settings(min_order_inr=801, max_order_inr=900))), ["ORDER_TOO_SMALL"])


class DailyLoss(unittest.TestCase):
    NOW2 = T("2030-03-05 11:30")

    def losing_day(self):
        led = ledger()
        record(led, "RELIANCE", 1, "500", T("2030-03-05 10:00"), T("2030-03-05 11:00"), "506")          # realised -5.99
        return led

    def test_realised_loss_counts_with_exact_boundary(self):
        led = self.losing_day()
        self.assertEqual(todays_numbers(ctx(led, now=self.NOW2))[0], D("-5.99"))
        o = order(now=self.NOW2, symbol="TCS")
        # committed = realised 5.99 + open 0 + this trade 36.05 = 42.04
        ok = verdict(o, led=led, rules=settings(max_loss_per_trade_inr="36.05", max_daily_loss_inr="42.04"), now=self.NOW2)
        self.assertEqual(ok["verdict"], "PASS")
        no = verdict(o, led=led, rules=settings(max_loss_per_trade_inr="36.05", max_daily_loss_inr="42.03"), now=self.NOW2)
        self.assertEqual(codes(no), ["DAILY_LOSS_LIMIT"])
        self.assertIn("realised loss ₹5.99", no["blocks"][0]["reason"])

    def test_limit_already_hit_blocks_everything(self):
        led = ledger()
        record(led, "TCS", 8, "100", T("2030-03-05 10:00"), T("2030-03-05 10:30"), "95")                 # realised -52.05
        self.assertEqual(todays_numbers(ctx(led, now=self.NOW2))[0], D("-52.05"))
        v = verdict(order(now=self.NOW2, symbol="RELIANCE"), led=led, now=self.NOW2,
                    rules=settings(max_loss_per_trade_inr=40, max_daily_loss_inr=50))
        self.assertIn("DAILY_LOSS_LIMIT_HIT", codes(v))

    def test_a_gain_offsets_a_loss_and_yesterday_does_not_count(self):
        led = ledger()
        record(led, "RELIANCE", 1, "100", T("2030-03-05 10:00"), T("2030-03-05 10:30"), "120")           # net gain
        self.assertGreater(todays_numbers(ctx(led, now=self.NOW2))[0], 0)
        tight = settings(max_loss_per_trade_inr="36.05", max_daily_loss_inr="36.05")
        self.assertEqual(verdict(order(now=self.NOW2), led=led, rules=tight, now=self.NOW2)["verdict"], "PASS")
        past = ledger(master=PAST_MASTER)
        record(past, "RELIANCE", 8, "100", T("2030-03-01 10:00"), T("2030-03-01 11:00"), "90")           # a big loss on Friday
        self.assertEqual(todays_numbers(ctx(past, now=NOW))[0], 0)
        self.assertEqual(verdict(order(), led=past, rules=tight)["verdict"], "PASS")

    def open_position_world(self):
        led = ledger("5000")
        record(led, "TCS", 8, "100", T("2030-03-05 10:00"), stop="97", target="108")                       # open risk 36.05
        rules = lambda daily: settings(budget_inr=5000, max_loss_per_trade_inr=20, max_daily_loss_inr=daily, max_order_inr=900)
        return led, rules, order(now=T("2030-03-05 10:30"), symbol="RELIANCE", qty=1, stop="98", target="130")

    def test_open_position_risk_is_counted_with_exact_boundary(self):
        led, rules, o = self.open_position_world()
        c = ctx(led, rules=rules(200), now=T("2030-03-05 10:30"))
        total, rows, unknown = open_position_risk(c)
        self.assertEqual((str(total.quantize(D("0.01"))), len(rows), unknown), ("36.05", 1, []))
        first = evaluate(o, c)
        self.assertEqual(first["verdict"], "PASS")
        new_loss = first["figures"]["max_loss_all_in"]
        edge = (D("36.05") + new_loss).quantize(D("0.01"))
        self.assertEqual(verdict(o, led=led, rules=rules(edge), now=T("2030-03-05 10:30"))["verdict"], "PASS")
        blocked = verdict(o, led=led, rules=rules(edge - D("0.01")), now=T("2030-03-05 10:30"))
        self.assertEqual(codes(blocked), ["DAILY_LOSS_LIMIT"])
        self.assertIn("open-position risk ₹36.05", blocked["blocks"][0]["reason"])

    def test_unknown_open_risk_blocks_and_is_never_treated_as_zero(self):
        led = ledger("5000")
        record(led, "TCS", 8, "100", T("2030-03-05 10:00"), plan=False)             # entered with no recorded stop
        o = order(now=T("2030-03-05 10:30"), symbol="RELIANCE", qty=1, stop="98", target="130")
        c = ctx(led, rules=settings(budget_inr=5000, max_loss_per_trade_inr=20, max_daily_loss_inr=1000), now=T("2030-03-05 10:30"))
        self.assertEqual(open_position_risk(c)[2][0]["symbol"], "TCS")
        v = evaluate(o, c)
        self.assertEqual(codes(v), ["UNKNOWN_OPEN_RISK"])
        self.assertIn("unknown is not zero", v["blocks"][0]["reason"])
        self.assertIsNone(status_report(c)["room_for_new_trade"])

    def test_a_price_below_the_stop_is_valued_honestly(self):
        led, rules, o = self.open_position_world()
        now = T("2030-03-05 10:30")
        at_stop = open_position_risk(ctx(led, rules=rules(200), now=now))[0]
        below = open_position_risk(ctx(led, rules=rules(200), now=now, prices={"TCS": "90"}))
        self.assertGreater(below[0], at_stop)
        self.assertIn("below its stop", below[1][0]["basis"])
        above = open_position_risk(ctx(led, rules=rules(200), now=now, prices={"TCS": "99"}))[0]
        self.assertEqual(above, at_stop)                                         # a price above the stop does not lower it
        self.assertIn("no current price given", " ".join(evaluate(o, ctx(led, rules=rules(200), now=now))["warnings"]))

    def test_without_a_ledger_nothing_is_known(self):
        v = evaluate(order(), RiskContext(RULES, CHARGES, MASTER, CAL, None, NOW))
        self.assertIn("LEDGER_MISSING", codes(v))
        self.assertNotIn("daily_loss", [f["rule"] for f in v["checks"]])


class EntriesPerDay(unittest.TestCase):
    def after_entries(self, n, rules=RULES):
        led = ledger()
        for i, sym in enumerate(("RELIANCE", "TCS")[:n]):
            record(led, sym, 1, "100", T("2030-03-05 10:%02d" % (i * 20)), T("2030-03-05 10:%02d" % (i * 20 + 10)), "120")
        return led

    def test_boundaries(self):
        now = T("2030-03-05 11:00")
        o = order(now=now, symbol="M&M")
        self.assertEqual(verdict(o, led=self.after_entries(0), now=now)["verdict"], "PASS")
        self.assertEqual(verdict(o, led=self.after_entries(1), now=now)["verdict"], "PASS")        # 1 of 2 used
        v = verdict(o, led=self.after_entries(2), now=now)                                          # 2 of 2 used
        self.assertEqual(codes(v), ["MAX_TRADES_REACHED"])
        self.assertIn("2 entries already recorded today", v["blocks"][0]["reason"])

    def test_the_limit_is_configurable_and_never_zero(self):
        now = T("2030-03-05 11:00")
        self.assertEqual(codes(verdict(order(now=now, symbol="M&M"), led=self.after_entries(1), now=now, rules=settings(max_trades_per_day=1))),
                         ["MAX_TRADES_REACHED"])

    def test_yesterdays_entries_do_not_count(self):
        led = ledger(master=PAST_MASTER)
        for i, sym in enumerate(("RELIANCE", "TCS")):
            record(led, sym, 1, "100", T("2030-03-01 10:%02d" % (i * 20)), T("2030-03-01 10:%02d" % (i * 20 + 10)), "120")
        self.assertEqual(verdict(order(), led=led)["verdict"], "PASS")


class EntryWindowAndFlatBy(unittest.TestCase):
    def at(self, hhmmss, **kw):
        now = T("2030-03-05 " + hhmmss)
        return verdict(order(now=now, **kw), now=now)

    def test_window_boundaries(self):
        self.assertEqual(codes(self.at("09:29:59")), ["OUTSIDE_ENTRY_WINDOW"])
        self.assertEqual(self.at("09:30:00")["verdict"], "PASS")
        self.assertEqual(self.at("14:29:59")["verdict"], "PASS")
        self.assertEqual(codes(self.at("14:30:00")), ["OUTSIDE_ENTRY_WINDOW"])

    def test_window_comes_from_the_config(self):
        now = T("2030-03-05 10:00")
        self.assertEqual(codes(verdict(order(), rules=settings(no_entries_before="10:30"))), ["OUTSIDE_ENTRY_WINDOW"])
        self.assertEqual(codes(verdict(order(), rules=settings(no_entries_after="09:59", no_entries_before="09:30"))), ["OUTSIDE_ENTRY_WINDOW"])

    def test_a_proposal_cannot_relax_the_flat_by_time(self):
        self.assertEqual(codes(verdict(order(flat_by="15:30"))), ["FLAT_BY_RELAXED"])
        self.assertEqual(codes(verdict(order(flat_by="15:16"))), ["FLAT_BY_RELAXED"])
        self.assertEqual(verdict(order(flat_by="15:15"))["verdict"], "PASS")
        self.assertEqual(verdict(order(flat_by="14:00"))["verdict"], "PASS")                       # earlier is allowed
        self.assertEqual(verdict(order(), rules=settings(flat_by="15:00"))["verdict"], "BLOCK")    # your tighter limit applies

    def test_an_intraday_proposal_must_carry_a_flat_by(self):
        o = make_order("TCS", "BUY", "INTRADAY", 8, "100", NOW, stop="97", target="108", price_as_of=NOW - dt.timedelta(seconds=20))
        self.assertEqual(codes(verdict(o)), ["FLAT_BY_MISSING"])
        self.assertIn("must carry its flat-by time", verdict(o)["blocks"][0]["reason"])          # the specific message, not a parse error
        for bad in ("soon", "25:99", "1515"):
            self.assertEqual(codes(verdict(order(flat_by=bad))), ["FLAT_BY_MISSING"], bad)
            self.assertIn("is not a time like 15:15", verdict(order(flat_by=bad))["blocks"][0]["reason"])

    def test_delivery_has_no_flat_by(self):
        o = order(product="DELIVERY", flat_by=None)
        v = verdict(o, rules=settings(max_loss_per_trade_inr=100, max_daily_loss_inr=200, min_reward_risk=0.5 if False else 1))
        self.assertNotIn("FLAT_BY_MISSING", codes(v))

    def test_past_the_flat_by_time_blocks_new_intraday_entries(self):
        now = T("2030-03-05 15:20")
        v = verdict(order(now=now), now=now)
        self.assertIn("FLAT_BY_PASSED", codes(v))
        self.assertIn("OUTSIDE_ENTRY_WINDOW", codes(v))

    def test_an_overdue_intraday_position_blocks_adding_risk(self):
        led = ledger("5000", master=PAST_MASTER)
        record(led, "RELIANCE", 1, "100", T("2030-03-01 10:00"))                    # bought Friday, never squared off
        c = ctx(led, rules=settings(budget_inr=5000))
        v = evaluate(order(), c)
        self.assertIn("OVERDUE_INTRADAY_POSITION", codes(v))
        same_day = ledger("5000")
        record(same_day, "RELIANCE", 1, "100", T("2030-03-05 10:00"))
        late = T("2030-03-05 15:20")
        self.assertIn("OVERDUE_INTRADAY_POSITION", codes(evaluate(order(now=late), ctx(same_day, rules=settings(budget_inr=5000), now=late))))
        delivery = ledger("5000", master=PAST_MASTER)
        record(delivery, "RELIANCE", 1, "100", T("2030-03-01 10:00"), product="DELIVERY")
        self.assertNotIn("OVERDUE_INTRADAY_POSITION", codes(evaluate(order(), ctx(delivery, rules=settings(budget_inr=5000)))))


class MarketSessionAndCalendar(unittest.TestCase):
    def v(self, when, **kw):
        now = T(when)
        return verdict(order(now=now), now=now, **kw)

    def test_holiday_weekend_and_outside_hours(self):
        for when in ("2030-03-04 10:00", "2030-03-09 10:00", "2030-03-10 10:00", "2030-03-05 09:10", "2030-03-05 15:31", "2030-03-05 20:00"):
            v = self.v(when)
            self.assertIn("MARKET_CLOSED", codes(v), when)
        self.assertIn("holiday", [b for b in self.v("2030-03-04 10:00")["blocks"] if b["code"] == "MARKET_CLOSED"][0]["reason"])
        self.assertIn("weekend", [b for b in self.v("2030-03-09 10:00")["blocks"] if b["code"] == "MARKET_CLOSED"][0]["reason"])

    def test_special_sessions_are_not_supported_for_new_entries(self):
        v = self.v("2030-03-02 10:30")                 # the Saturday special session, master still fresh
        self.assertIn("SPECIAL_SESSION_NOT_SUPPORTED", codes(v))

    def master_for(self, day):
        with open(india_support.fixture("instruments-test.json"), encoding="utf-8") as fh:
            raw = json.load(fh)
        raw["as_of"] = day
        return InstrumentMaster.from_dict(raw)

    def test_unknown_calendar_dates_are_refused_never_assumed_open(self):
        for when, asof in (("2031-01-02 10:00", "2031-01-01"), ("2029-12-31 10:00", "2029-12-30")):    # just outside coverage, a weekday
            v = self.v(when, master=self.master_for(asof))
            self.assertIn("CALENDAR_UNKNOWN", codes(v), when)
            self.assertNotIn("MARKET_CLOSED", codes(v))
            self.assertIn("never assumed to be open", [b for b in v["blocks"] if b["code"] == "CALENDAR_UNKNOWN"][0]["reason"])

    def test_the_shipped_calendar_is_partial_on_purpose(self):
        shipped = NSECalendar.from_file()
        for when, asof, expect in (("2026-12-17 10:00", "2026-12-17", None), ("2026-12-25 10:00", "2026-12-25", "MARKET_CLOSED"),
                                   ("2028-01-03 10:00", "2028-01-03", "CALENDAR_UNKNOWN")):
            now = T(when)
            c = ctx(ledger(), now=now, master=self.master_for(asof), cal=shipped)
            got = codes(evaluate(order(now=now), c))
            if expect is None:
                self.assertNotIn("MARKET_CLOSED", got)
                self.assertNotIn("CALENDAR_UNKNOWN", got)
            else:
                self.assertIn(expect, got, when)


class PriceFreshness(unittest.TestCase):
    def test_boundaries(self):
        self.assertEqual(verdict(order(price_age=120))["verdict"], "PASS")
        self.assertEqual(codes(verdict(order(price_age=121))), ["STALE_PRICE"])
        self.assertEqual(verdict(order(price_age=-5))["verdict"], "PASS")               # 5 s of clock slack
        self.assertEqual(codes(verdict(order(price_age=-6))), ["BAD_PRICE_TIME"])

    def test_missing_price_time_is_a_block_not_a_pass(self):
        v = verdict(order(price_age=None))
        self.assertEqual(codes(v), ["PRICE_TIME_MISSING"])
        self.assertIn("undated price is not a fresh price", v["blocks"][0]["reason"])

    def test_limit_is_configurable_but_capped(self):
        self.assertEqual(codes(verdict(order(price_age=31), rules=settings(max_price_age_seconds=30))), ["STALE_PRICE"])
        self.assertEqual(verdict(order(price_age=30), rules=settings(max_price_age_seconds=30))["verdict"], "PASS")
        from india_market.errors import SettingsError
        with self.assertRaises(SettingsError):
            settings(max_price_age_seconds=3600)

    def test_a_proposal_from_another_day_is_stale(self):
        y = make_order("TCS", "BUY", "INTRADAY", 8, "100", T("2030-03-01 10:00"), stop="97", target="108",
                       price_as_of=NOW - dt.timedelta(seconds=20), flat_by="15:15")
        v = verdict(y)
        self.assertEqual(codes(v), ["STALE_PROPOSAL"])


class InvalidPlans(unittest.TestCase):
    def test_malformed_or_tampered_proposals(self):
        good = order()
        for label, bad in (("not an object", "buy tcs"), ("empty", {}), ("tampered qty", dict(good, qty=9)),
                           ("tampered limit", dict(good, limit_price="90.00")), ("extra field", dict(good, broker="x")),
                           ("sell side", dict(good, side="SELL")), ("margin product", dict(good, product="MIS")),
                           ("zero qty", dict(good, qty=0)), ("negative qty", dict(good, qty=-3)), ("fractional qty", dict(good, qty=1.5)),
                           ("bool qty", dict(good, qty=True)), ("no fingerprint", {k: v for k, v in good.items() if k != "fingerprint"})):
            v = verdict(bad)
            self.assertEqual((v["verdict"], codes(v)), ("BLOCK", ["INVALID_PROPOSAL"]), label)

    def test_price_geometry_and_ticks(self):
        self.assertEqual(codes(verdict(order(stop="100"))), ["STOP_NOT_BELOW_ENTRY"])
        self.assertEqual(codes(verdict(order(stop="105"))), ["STOP_NOT_BELOW_ENTRY"])
        self.assertEqual(codes(verdict(order(target="100"))), ["TARGET_NOT_ABOVE_ENTRY"])
        self.assertEqual(codes(verdict(order(stop="97.03"))), ["OFF_TICK"])
        self.assertEqual(codes(verdict(order(limit="100.03"))), ["OFF_TICK"])
        self.assertEqual(codes(verdict(order(stop="-5"))), ["BAD_PRICE"])
        self.assertEqual(codes(verdict(order(stop="0"))), ["BAD_PRICE"])


class InstrumentRules(unittest.TestCase):
    def test_each_instrument_gate(self):
        for symbol, code in (("NIFTY24DECFUT", "DERIVATIVE_BLOCKED"), ("RELIANCE24DEC2500CE", "DERIVATIVE_BLOCKED"),
                             ("^NSEI", "INDEX_NOT_TRADABLE"), ("TCS.BO", "EXCHANGE_NOT_SUPPORTED"), ("NOSUCH", "UNKNOWN_INSTRUMENT"),
                             ("TESTBE", "SERIES_NOT_ALLOWED"), ("TESTASM", "SERIES_NOT_ALLOWED"), ("T C S", "BAD_SYMBOL")):
            self.assertIn(code, codes(verdict(order(symbol=symbol))), symbol)

    def test_blocked_list(self):
        self.assertIn("BLOCKED", codes(verdict(order(), rules=settings(blocked=["tcs.ns"]))))

    def test_sample_and_stale_masters(self):
        self.assertEqual(codes(verdict(order(), master=InstrumentMaster.from_file())), ["UNVERIFIED_INSTRUMENT_DATA"])
        later = T("2030-03-13 10:00")
        self.assertEqual(codes(verdict(order(now=later), now=later)), ["STALE_INSTRUMENT_DATA"])


class DuplicatesAndExposure(unittest.TestCase):
    def test_already_holding(self):
        led = ledger()
        record(led, "TCS", 1, "100", T("2030-03-05 09:40"))
        self.assertEqual(codes(verdict(order(), led=led))[:1], ["ALREADY_HOLDING"])
        delivery = ledger(master=PAST_MASTER)
        record(delivery, "TCS", 1, "100", T("2030-03-01 10:00"), product="DELIVERY")
        self.assertIn("ALREADY_HOLDING", codes(verdict(order(), led=delivery)))      # any product counts

    def test_the_same_order_twice_is_a_duplicate_even_after_it_was_closed(self):
        o = order()
        led = ledger()
        led.buy("TCS", 8, "100", T("2030-03-05 09:40"), plan=plan_of(o))
        led.sell("TCS", 8, "100", T("2030-03-05 09:50"))
        v = verdict(o, led=led)
        self.assertIn("DUPLICATE_ORDER", codes(v))
        self.assertNotIn("ALREADY_HOLDING", codes(v))

    def test_a_trade_with_no_recorded_plan_is_matched_by_its_content(self):
        led = ledger()
        record(led, "TCS", 8, "100", T("2030-03-05 09:40"), T("2030-03-05 09:50"), "100", plan=False)
        self.assertIn("DUPLICATE_ORDER", codes(verdict(order(), led=led)))

    def test_the_same_trade_on_another_day_is_not_a_duplicate(self):
        led = ledger(master=PAST_MASTER)
        o_old = order(now=T("2030-03-01 10:00"))
        led.buy("TCS", 8, "100", T("2030-03-01 10:00"), plan=plan_of(o_old))
        led.sell("TCS", 8, "100", T("2030-03-01 10:30"))
        self.assertNotIn("DUPLICATE_ORDER", codes(verdict(order(), led=led)))

    def test_the_same_proposal_twice_in_one_file(self):
        o = order()
        doc = {"schema": 1, "paper_only": True, "orders": [o, copy.deepcopy(o)]}
        vs = check_document(doc, ctx())
        self.assertEqual([v["verdict"] for v in vs], ["PASS", "BLOCK"])
        self.assertIn("DUPLICATE_IN_FILE", codes(vs[1]))

    def test_documents_that_were_not_written_by_the_budget_are_refused(self):
        from india_market.orders import OrderFormatError
        for bad in ({}, {"orders": "x"}, {"orders": [order()]}, {"paper_only": False, "orders": [order()]}, [order()]):
            with self.assertRaises(OrderFormatError):
                check_document(bad, ctx())


class StatusReport(unittest.TestCase):
    def test_numbers(self):
        led = ledger("5000")
        record(led, "RELIANCE", 1, "100", T("2030-03-05 09:40"), T("2030-03-05 09:50"), "90")        # a loss
        record(led, "TCS", 8, "100", T("2030-03-05 10:00"), stop="97", target="108")
        rep = status_report(ctx(led, rules=settings(budget_inr=5000, max_order_inr=900), now=T("2030-03-05 10:30")))
        self.assertEqual((rep["entries_today"], rep["max_trades"], rep["ledger"], rep["in_window"]), (2, 2, True, True))
        self.assertLess(rep["realised_net_today"], 0)
        self.assertEqual(rep["open_risk"], D("36.05"))
        self.assertEqual(rep["room_for_new_trade"], (D(120) - (-rep["realised_net_today"]) - D("36.05")).quantize(D("0.01")))
        self.assertEqual(rep["market"]["state"], "open")

    def test_no_ledger(self):
        rep = status_report(RiskContext(RULES, CHARGES, MASTER, CAL, None, NOW))
        self.assertIs(rep["ledger"], False)
        self.assertNotIn("room_for_new_trade", rep)


class EntryGate(unittest.TestCase):
    """The chokepoint: a ledger carrying the gate cannot record an entry that has not passed the rules."""

    def gated(self, cash="1000", rules=RULES):
        self.clock = FixedClock(NOW)        # the one authoritative clock; tests move it before recording at a later time
        return ledger(cash, gate=make_gate(rules, CHARGES, MASTER, CAL, self.clock), clock=self.clock)

    def state(self, led):
        s = copy.deepcopy(led.state)
        s.pop("rejections")
        return s

    def attempt(self, led, o, plan="from-order", at=NOW, **kw):
        plan = plan_of(o) if plan == "from-order" else plan
        paof = kw.pop("price_as_of", NOW - dt.timedelta(seconds=20))
        return led.buy(o["symbol"], o["qty"], o["limit_price"], at, product=o["product"], price_as_of=paof, plan=plan, **kw)

    def refused(self, led, fn):
        before = self.state(led)
        with self.assertRaises(OrderRejected) as ctx_:
            fn()
        self.assertEqual(self.state(led), before, "a refused entry must change nothing")
        self.assertEqual(led.rejections(1)[0]["code"], ctx_.exception.code)
        return ctx_.exception

    def test_a_proposal_that_passes_is_recorded_with_its_plan(self):
        led, o = self.gated(), order()
        t = self.attempt(led, o)
        self.assertEqual((t["symbol"], t["qty"], t["plan"]["stop"], t["plan"]["target"], t["plan"]["fingerprint"]),
                         ("TCS", 8, "97.00", "108.00", o["fingerprint"]))
        self.assertEqual(led.open_lots()[0]["plan"]["stop"], "97.00")
        self.assertEqual(str(led.cash), "194.06")

    def test_an_entry_without_a_plan_is_refused(self):
        led = self.gated()
        for plan in (None, {}, {"stop": "97", "target": "108"}, {"stop": "97", "fingerprint": "x"}, {"target": "108", "fingerprint": "x"}):
            exc = self.refused(led, lambda plan=plan: led.buy("TCS", 8, "100", NOW, plan=plan, price_as_of=NOW))
            self.assertEqual(exc.code, "RISK_PLAN_REQUIRED")

    def test_malformed_plans(self):
        led, o = self.gated(), order()
        for plan in ("stop 97", {"stop": "97", "target": "108", "fingerprint": "x", "broker": "y"}, {"stop": "abc", "target": "108", "fingerprint": "x"},
                     {"stop": "-1", "target": "108", "fingerprint": "x"}):
            self.assertEqual(self.refused(led, lambda plan=plan: led.buy("TCS", 8, "100", NOW, plan=plan)).code, "BAD_PLAN")

    def test_an_order_that_is_not_the_proposal_it_names_is_refused(self):
        led, o = self.gated(), order()
        paof = NOW - dt.timedelta(seconds=20)
        # what is being recorded differs from the proposal: symbol, quantity or price
        for args in (("TCS", 7, "100"), ("TCS", 8, "100.05"), ("RELIANCE", 8, "100")):
            exc = self.refused(led, lambda args=args: led.buy(args[0], args[1], args[2], NOW, price_as_of=paof, plan=plan_of(o)))
            self.assertEqual(exc.code, "PLAN_FINGERPRINT_MISMATCH", args)
        # the declared stop or target differs from the proposal that was sized
        for edit in ({"stop": "96"}, {"stop": "98"}, {"target": "109"}, {"target": "107"}):
            exc = self.refused(led, lambda edit=edit: led.buy("TCS", 8, "100", NOW, price_as_of=paof, plan=plan_of(o, **edit)))
            self.assertEqual(exc.code, "PLAN_FINGERPRINT_MISMATCH", edit)
        # product and day are part of the proposal too
        exc = self.refused(led, lambda: led.buy("TCS", 8, "100", NOW, price_as_of=paof, product="DELIVERY", plan=plan_of(o)))
        self.assertEqual(exc.code, "PLAN_FINGERPRINT_MISMATCH")
        self.assertEqual(led.trades(), [])

    def test_risk_rules_are_enforced_at_the_moment_of_recording(self):
        led = self.gated()
        for label, kw, code in (("wide stop", {"stop": "92", "target": "130"}, "MAX_LOSS_EXCEEDED"),
                                ("poor reward", {"target": "104"}, "POOR_RISK_REWARD")):
            o = order(**kw)
            self.assertEqual(self.refused(led, lambda o=o: self.attempt(led, o)).code, code, label)
        late = T("2030-03-05 14:45")
        self.clock.set(late)
        o = order(now=late)
        exc = self.refused(led, lambda: self.attempt(led, o, at=late, price_as_of=late - dt.timedelta(seconds=20)))
        self.assertEqual(exc.code, "OUTSIDE_ENTRY_WINDOW")
        self.clock.set(NOW)
        o = order()
        self.assertEqual(self.refused(led, lambda: self.attempt(led, o, price_as_of=None)).code, "PRICE_TIME_MISSING")
        self.assertEqual(self.refused(led, lambda: self.attempt(led, o, price_as_of=NOW - dt.timedelta(seconds=300))).code, "STALE_PRICE")
        self.assertEqual(led.trades(), [])

    def test_every_reason_is_in_the_refusal_not_only_the_first(self):
        led = self.gated()
        o = order(stop="92", target="104")
        exc = self.refused(led, lambda: self.attempt(led, o))
        self.assertIn("MAX_LOSS_EXCEEDED", exc.reason)
        self.assertIn("POOR_RISK_REWARD", exc.reason)

    def test_duplicates_and_second_positions_are_refused(self):
        led, o = self.gated("5000", settings(budget_inr=5000)), order()
        self.attempt(led, o)
        exc = self.refused(led, lambda: self.attempt(led, o))
        self.assertEqual(exc.code, "DUPLICATE_ORDER")                       # named as a duplicate, not as a cash problem
        self.assertIn("ALREADY_HOLDING", exc.reason)
        self.clock.set(T("2030-03-05 10:10"))
        led.sell("TCS", 8, "100", T("2030-03-05 10:10"))
        self.clock.set(T("2030-03-05 10:11"))
        again = self.refused(led, lambda: self.attempt(led, o, at=T("2030-03-05 10:11"), price_as_of=T("2030-03-05 10:10:50")))
        self.assertEqual(again.code, "DUPLICATE_ORDER")                     # still a duplicate after it was closed

    def test_the_daily_limits_hold_through_the_gate(self):
        led = self.gated("5000", settings(budget_inr=5000, max_trades_per_day=1))
        self.attempt(led, order())
        self.clock.set(T("2030-03-05 10:10"))
        led.sell("TCS", 8, "101", T("2030-03-05 10:10"))
        self.clock.set(T("2030-03-05 10:20"))
        o2 = order(now=T("2030-03-05 10:20"), symbol="RELIANCE")
        exc = self.refused(led, lambda: self.attempt(led, o2, at=T("2030-03-05 10:20"), price_as_of=T("2030-03-05 10:19:40")))
        self.assertEqual(exc.code, "MAX_TRADES_REACHED")

    def test_exits_are_never_blocked_by_risk(self):
        led = self.gated()
        self.attempt(led, order())
        late = T("2030-03-05 15:25")                                       # outside every entry rule
        self.clock.set(late)
        t = led.sell("TCS", 8, "95", late)                                 # a losing exit, after the window, no plan needed
        self.assertEqual(t["side"], "SELL")
        self.assertEqual(led.open_lots(), [])

    def test_the_gate_cannot_be_removed_from_a_ledger(self):
        led = self.gated()
        self.assertIsNotNone(led.entry_gate)
        with self.assertRaises(AttributeError):
            led.entry_gate = None

    def test_the_gate_is_part_of_the_sanctioned_loader_and_the_bare_ledger_is_only_the_library_layer(self):
        bare = ledger()
        self.assertIsNone(bare.entry_gate)
        t = bare.buy("TCS", 1, "100", NOW)                                  # the low-level library, used by tests
        self.assertIsNone(t["plan"])
        self.assertEqual(open_position_risk(ctx(bare))[2][0]["symbol"], "TCS")   # ...and whatever it records has UNKNOWN risk, so risk blocks
        v = evaluate(order(symbol="RELIANCE", qty=1), ctx(bare))
        self.assertIn("UNKNOWN_OPEN_RISK", codes(v))


if __name__ == "__main__":
    unittest.main()
