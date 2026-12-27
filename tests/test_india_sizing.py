"""trader-budget core: india_market.sizing, settings and orders.

Fixture world: synthetic 2030 data (tests/fixtures/india). Instrument TCS has tick 0.05. Charge rates are the
frozen test rates (brokerage 0.1% capped at 20 / min 5, intraday STT 0.025% on sell, delivery STT 0.1% both sides,
exchange 0.00307%, SEBI 0.0001%, stamp 0.003% / 0.015% on buy, GST 18%, depository 20 flat). Every expected rupee
figure below was worked out by hand from those rates, rounding each component half-up to the paisa."""
import inspect
import unittest
from decimal import Decimal

import india_support
from india_market import orders, sizing
from india_market.charges import BUY, DELIVERY, INTRADAY, SELL, ChargesConfig, leg_charges
from india_market.clock import parse_ist
from india_market.errors import IndiaMarketError, SettingsError, SizingRefused
from india_market.instruments import InstrumentMaster
from india_market.settings import DEFAULTS, Settings
from india_market.sizing import affordable_quantity, max_affordable, quote_order, size_trade, to_order

D = Decimal
NOW = parse_ist("2030-03-05 10:00")
MASTER, CHARGES = india_support.test_master(), india_support.test_charges()
# A deliberately relaxed rule-set so normal trades can pass; the defaults are exercised separately.
RULES = Settings({"budget_inr": 1000, "max_loss_per_trade_inr": 60, "max_daily_loss_inr": 120, "min_reward_risk": 1.0})
PLAN = {"symbol": "TCS", "entry": "100", "stop": "97", "target": "108", "price_as_of": "2030-03-05 09:59:40"}


def size(plan=None, rules=RULES, **kw):
    return size_trade(dict(PLAN, **(plan or {})), rules, CHARGES, MASTER, NOW, **kw)


def code_of(fn, *a, **k):
    try:
        fn(*a, **k)
    except SizingRefused as exc:
        return exc.code
    raise AssertionError("was not refused")


class NormalOrders(unittest.TestCase):
    def test_a_normal_trade_is_sized_and_every_figure_includes_charges(self):
        r = size()
        self.assertEqual((r["qty"], r["bound_by"]), (8, "cash"))
        self.assertEqual({k: str(r[k]) for k in ("buy_charges", "sell_charges_at_stop", "sell_charges_at_target",
                                                  "est_cash_needed", "shares_value", "price_risk", "max_loss_all_in",
                                                  "gross_reward", "net_reward", "net_reward_risk", "breakeven_price",
                                                  "cost_hurdle_pct")},
                         {"buy_charges": "5.94", "sell_charges_at_stop": "6.11", "sell_charges_at_target": "6.16",
                          "est_cash_needed": "805.94", "shares_value": "800.00", "price_risk": "24.00",
                          "max_loss_all_in": "36.05", "gross_reward": "64.00", "net_reward": "51.90",
                          "net_reward_risk": "1.44", "breakeven_price": "101.55", "cost_hurdle_pct": "1.55"})
        self.assertEqual({l["name"]: l["max_qty"] for l in r["limits"]},
                         {"max loss per trade": 11, "position cap": 9, "max order": 9, "cash": 8})
        self.assertEqual([l["name"] for l in r["limits"] if l["binds"]], ["cash"])

    def test_the_binding_limit_can_be_the_max_loss(self):
        r = size({"stop": "92", "target": "120"}, Settings({"budget_inr": 1000, "max_loss_per_trade_inr": 30,
                                                            "max_daily_loss_inr": 60, "min_reward_risk": 1.0}))
        self.assertEqual(r["bound_by"], "max loss per trade")
        self.assertLessEqual(r["max_loss_all_in"], D("30"))
        # one more share would break the limit: the quantity really is the largest that fits
        over = r["qty"] + 1
        loss = over * D("8") + leg_charges(CHARGES, BUY, over, "100", INTRADAY).total + leg_charges(CHARGES, SELL, over, "92", INTRADAY).total
        self.assertGreater(loss, D("30"))

    def test_the_latest_price_is_used_when_it_is_above_the_entry(self):
        wide = {"target": "112"}                              # room to spare, so only the price changes the outcome
        r = size(wide, fresh_price="101.00")
        self.assertEqual((str(r["entry"]), r["entry_from"], r["qty"]), ("101.00", "latest price", 8))
        r = size(wide, fresh_price="99.50")                  # below the entry: the plan entry still stands
        self.assertEqual((str(r["entry"]), r["entry_from"]), ("100", "plan"))
        self.assertEqual(code_of(size, wide, fresh_price="101.03"), "BAD_PRICE")
        # and a higher price really does cost the trade its edge: the same plan that passes at 100 fails at 101
        self.assertEqual(code_of(size, fresh_price="101.00"), "POOR_RISK_REWARD")

    def test_ledger_cash_is_a_second_cap(self):
        wide = {"target": "130"}                              # one share must clear its own ~12 of charges to pass
        r = size(wide, cash=D("300"))                         # 300 - 100 buffer = 200 available
        self.assertEqual((r["qty"], r["bound_by"], str(r["cash_available"])), (1, "cash", "200.00"))
        self.assertIn("ledger cash", [l for l in r["limits"] if l["name"] == "cash"][0]["rule"])
        self.assertEqual(size(wide, cash=D("5000"))["qty"], 8)  # plenty of ledger cash: the budget still caps it

    def test_delivery_uses_delivery_charges_including_the_depository_fee(self):
        loose = Settings({"budget_inr": 1000, "max_loss_per_trade_inr": 100, "max_daily_loss_inr": 200, "min_reward_risk": 1.0})
        r = size({"product": "DELIVERY", "target": "130"}, loose)
        self.assertEqual(r["qty"], 8)
        leg = leg_charges(CHARGES, SELL, 8, "97", DELIVERY)
        self.assertEqual(r["sell_charges_at_stop"], leg.total)
        self.assertEqual((str(leg.dp), str(leg.total)), ("20.00", "30.30"))   # 5.00 + 0.78 + 0.02 + 20.00 + 4.50
        self.assertEqual(str(r["buy_charges"]), "6.84")                       # 5.00 + 0.80 + 0.02 + 0.12 + 0.90
        self.assertGreater(r["sell_charges_at_stop"], size({"target": "130"}, loose)["sell_charges_at_stop"] + 20)

    def test_the_sized_trade_becomes_a_proposal_order(self):
        o = to_order(size(), NOW)
        self.assertEqual((o["side"], o["qty"], o["limit_price"], o["stop"], o["target"], o["est_cost_inr"]),
                         ("BUY", 8, "100.00", "97.00", "108.00", "805.94"))
        self.assertEqual((o["max_loss_inr"], o["net_reward_inr"], o["net_reward_risk"]), ("36.05", "51.90", "1.44"))
        self.assertIs(o["charges_verified"], False)
        self.assertTrue(o["price_as_of"].startswith("2030-03-05T09:59:40"))
        orders.validate_shape(o)


class AffordAndQuote(unittest.TestCase):
    def test_largest_affordable_quantity_is_exact(self):
        self.assertEqual(affordable_quantity("100", "900", CHARGES), 8)     # 8: 805.94 fits; 9: 905.97 does not
        m = max_affordable("TCS", "100", RULES, CHARGES, MASTER, NOW)
        self.assertEqual((m["qty"], m["by_cash"], m["by_order_limits"]), (8, 8, 9))

    def test_affordable_quantity_never_exceeds_cash_and_is_maximal(self):
        for price in ("20.05", "99.95", "250.00", "499.90", "812.35", "1000.00"):
            for avail in ("0", "10", "150", "900", "3333.33"):
                q = affordable_quantity(price, avail, CHARGES)
                cost = lambda n: D(price) * n + leg_charges(CHARGES, BUY, n, price, INTRADAY).total if n else D(0)
                self.assertLessEqual(cost(q), D(avail), (price, avail, q))
                self.assertGreater(cost(q + 1), D(avail), (price, avail, q))

    def test_quote_itemises_every_charge(self):
        q = quote_order("TCS", 5, "100", RULES, CHARGES, MASTER, NOW)
        self.assertEqual({k: str(getattr(q["charges"], k)) for k in ("brokerage", "stt", "exchange_txn", "sebi", "stamp", "dp", "gst")},
                         {"brokerage": "5.00", "stt": "0.00", "exchange_txn": "0.02", "sebi": "0.00", "stamp": "0.02",
                          "dp": "0.00", "gst": "0.90"})
        self.assertEqual((str(q["buy_charges"]), str(q["est_cash_needed"]), str(q["cash_left"]), q["max_affordable_qty"]),
                         ("5.94", "505.94", "394.06", 8))

    def test_delivery_quote_has_delivery_stt_and_stamp(self):
        q = quote_order("TCS", 1, "500", RULES, CHARGES, MASTER, NOW, product="DELIVERY")
        self.assertEqual({k: str(getattr(q["charges"], k)) for k in ("brokerage", "stt", "exchange_txn", "stamp", "gst")},
                         {"brokerage": "5.00", "stt": "0.50", "exchange_txn": "0.02", "stamp": "0.08", "gst": "0.90"})
        self.assertEqual(str(q["est_cash_needed"]), "506.50")


class InsufficientFunds(unittest.TestCase):
    def test_quantity_over_cash_is_refused_and_says_what_is_affordable(self):
        with self.assertRaises(SizingRefused) as ctx:
            quote_order("TCS", 9, "100", RULES, CHARGES, MASTER, NOW)      # 900 + 5.97 > 900 available
        self.assertEqual(ctx.exception.code, "INSUFFICIENT_CASH")
        self.assertIn("at most 8", ctx.exception.reason)
        self.assertIn("No margin", ctx.exception.reason)

    def test_the_price_of_one_share_can_be_too_much(self):
        tight = Settings({"budget_inr": 1000, "cash_buffer_pct": 50, "max_loss_per_trade_inr": 60, "max_daily_loss_inr": 120,
                          "min_reward_risk": 1.0})                              # 500 available
        self.assertEqual(code_of(size, {"entry": "600", "stop": "590", "target": "640"}, tight), "INSUFFICIENT_CASH")
        self.assertEqual(code_of(quote_order, "TCS", 1, "600", tight, CHARGES, MASTER, NOW), "INSUFFICIENT_CASH")
        self.assertEqual(max_affordable("TCS", "600", tight, CHARGES, MASTER, NOW)["qty"], 0)

    def test_ledger_cash_below_the_buffer_means_nothing_is_available(self):
        self.assertEqual(code_of(size, cash=D("50")), "INSUFFICIENT_CASH")
        self.assertEqual(code_of(quote_order, "TCS", 1, "100", RULES, CHARGES, MASTER, NOW, cash=D("100")), "INSUFFICIENT_CASH")

    def test_charges_alone_can_tip_a_purchase_over_the_cash(self):
        self.assertEqual(affordable_quantity("100", "804", CHARGES), 7)   # 8 shares cost 800, but 805.94 with charges
        all_in = Settings({"budget_inr": 1000, "cash_buffer_pct": 0, "max_position_pct": 100, "max_order_inr": 1000,
                           "max_loss_per_trade_inr": 60, "max_daily_loss_inr": 120})            # 1,000 available
        self.assertEqual(code_of(quote_order, "TCS", 10, "100", all_in, CHARGES, MASTER, NOW), "INSUFFICIENT_CASH")
        ok = quote_order("TCS", 9, "100", all_in, CHARGES, MASTER, NOW)          # 900 + 5.97 fits
        self.assertEqual(str(ok["est_cash_needed"]), "905.97")
        self.assertEqual(max_affordable("TCS", "100", all_in, CHARGES, MASTER, NOW)["by_cash"], 9)

    def test_a_stop_too_far_for_one_share_is_refused_not_shrunk(self):
        strict = Settings({"budget_inr": 1000, "max_loss_per_trade_inr": 20, "max_daily_loss_inr": 40})
        with self.assertRaises(SizingRefused) as ctx:
            size({"stop": "50", "target": "200"}, strict)
        self.assertEqual(ctx.exception.code, "STOP_TOO_WIDE")
        self.assertIn("the stop is never moved", ctx.exception.reason)

    def test_position_cap_and_max_order_are_refusals_too(self):
        self.assertEqual(code_of(size, {"entry": "950", "stop": "940", "target": "990"}), "POSITION_CAP")
        small = Settings({"budget_inr": 1000, "max_position_pct": 100, "max_order_inr": 400, "max_loss_per_trade_inr": 60,
                          "max_daily_loss_inr": 120, "min_reward_risk": 1.0})
        self.assertEqual(code_of(size, {"entry": "450", "stop": "440", "target": "480"}, small), "MAX_ORDER")


class ZeroAndNegativeQuantities(unittest.TestCase):
    def test_every_bad_quantity_is_refused(self):
        for qty in (0, -1, -100, 1.5, 2.0, True, False, "3", None, D("2")):
            self.assertEqual(code_of(quote_order, "TCS", qty, "100", RULES, CHARGES, MASTER, NOW), "BAD_QUANTITY", repr(qty))

    def test_a_negative_quantity_is_explained_as_a_sale_that_does_not_exist(self):
        with self.assertRaises(SizingRefused) as ctx:
            quote_order("TCS", -5, "100", RULES, CHARGES, MASTER, NOW)
        self.assertIn("short selling does not exist", ctx.exception.reason)

    def test_nothing_sizes_to_zero_silently(self):
        # every route to "0 shares" is a refusal with a code, never a quiet zero-quantity order
        for plan, rules, cash in (({"entry": "950", "stop": "940", "target": "990"}, RULES, None), ({}, RULES, D("50"))):
            with self.assertRaises(SizingRefused):
                size(plan, rules, cash=cash)
        self.assertEqual(max_affordable("TCS", "950", RULES, CHARGES, MASTER, NOW)["qty"], 0)

    def test_charge_functions_themselves_reject_bad_quantities(self):
        from india_market.errors import ChargesError
        for qty in (0, -1, 2.5, True):
            with self.assertRaises(ChargesError):
                leg_charges(CHARGES, BUY, qty, "100", INTRADAY)


class InvalidPrices(unittest.TestCase):
    def test_quote_prices(self):
        for bad in ("0", "-5", -5, "abc", float("nan"), float("inf"), None, ""):
            self.assertEqual(code_of(quote_order, "TCS", 1, bad, RULES, CHARGES, MASTER, NOW), "BAD_PRICE", repr(bad))
        self.assertEqual(code_of(quote_order, "TCS", 1, "100.03", RULES, CHARGES, MASTER, NOW), "OFF_TICK")
        self.assertEqual(code_of(affordable_quantity, "0", "900", CHARGES), "BAD_PRICE")

    def test_plan_prices(self):
        for key in ("entry", "stop", "target"):
            for bad in ("0", "-1", "x", None, ""):
                self.assertEqual(code_of(size, {key: bad}), "BAD_PRICE", (key, bad))
            self.assertEqual(code_of(size, {key: "%s" % (D(PLAN[key]) + D("0.03"))}), "OFF_TICK", key)

    def test_plan_geometry(self):
        self.assertEqual(code_of(size, {"stop": "100"}), "STOP_NOT_BELOW_ENTRY")
        self.assertEqual(code_of(size, {"stop": "105"}), "STOP_NOT_BELOW_ENTRY")
        self.assertEqual(code_of(size, {"target": "100"}), "TARGET_NOT_ABOVE_ENTRY")
        self.assertEqual(code_of(size, {"target": "95"}), "TARGET_NOT_ABOVE_ENTRY")

    def test_bad_plan_and_times(self):
        self.assertEqual(code_of(sizing.size_trade, "not a plan", RULES, CHARGES, MASTER, NOW), "BAD_PLAN")
        self.assertEqual(code_of(size, {"price_as_of": "yesterday-ish"}), "BAD_PRICE_TIME")
        self.assertEqual(code_of(size, {"date": "2030-03-04"}), "STALE_PLAN")
        self.assertEqual(size({"date": "2030-03-05"})["qty"], 8)


class ChargesDecideWhetherATradeIsWorthIt(unittest.TestCase):
    def test_target_that_does_not_cover_the_costs(self):
        with self.assertRaises(SizingRefused) as ctx:
            size({"target": "100.05"})
        self.assertEqual(ctx.exception.code, "TARGET_BELOW_COSTS")
        self.assertIn("loses money", ctx.exception.reason)
        self.assertLess(ctx.exception.detail["net_reward"], 0)

    def test_poor_reward_risk_after_charges(self):
        with self.assertRaises(SizingRefused) as ctx:
            size({"target": "104"})
        self.assertEqual(ctx.exception.code, "POOR_RISK_REWARD")
        self.assertEqual((str(ctx.exception.detail["net_reward"]), str(ctx.exception.detail["net_reward_risk"])), ("19.91", "0.55"))

    def test_the_gate_uses_the_exact_ratio_not_the_rounded_one(self):
        # target 106: net 35.91 / all-in loss 36.05 = 0.9961, which ROUNDS to 1.00. Against a minimum of 1.0 it must still fail.
        with self.assertRaises(SizingRefused) as ctx:
            size({"target": "106"})
        self.assertEqual(ctx.exception.code, "POOR_RISK_REWARD")
        self.assertEqual(str(ctx.exception.detail["net_reward_risk"]), "1.00")
        self.assertIn("0.996", ctx.exception.reason)

    def test_default_rules_make_a_small_account_trade_hard_to_pass(self):
        # With the shipped defaults (max loss 20 all-in, net reward:risk 1.5) fixed minimum brokerage dominates.
        defaults = Settings()
        self.assertEqual(code_of(size, {"entry": "100", "stop": "98", "target": "110"}, defaults), "POOR_RISK_REWARD")

    def test_unverified_rates_are_flagged_in_the_result(self):
        r = size()
        self.assertIs(r["charges_verified"], False)
        self.assertIn("UNVERIFIED CHARGE RATES", r["disclosure"])
        self.assertIn("UNVERIFIED CHARGE RATES", quote_order("TCS", 1, "100", RULES, CHARGES, MASTER, NOW)["disclosure"])

    def test_attested_rates_are_flagged_verified(self):
        import json
        with open(india_support.fixture("charges-test.json"), encoding="utf-8") as fh:
            data = json.load(fh)
        data.update(verified=True, source="s", verified_by="v", verified_on="2030-03-01")
        verified = ChargesConfig(data)
        r = size_trade(dict(PLAN), RULES, verified, MASTER, NOW)
        self.assertEqual((r["charges_verified"], r["disclosure"]), (True, ""))
        self.assertIs(to_order(r, NOW)["charges_verified"], True)


class NoMarginNoShortNoDerivatives(unittest.TestCase):
    def test_only_long_trades(self):
        for side in ("sell", "SELL", "short", "Short"):
            self.assertEqual(code_of(size, {"side": side}), "LONG_ONLY", side)
        self.assertEqual(size({"side": "BUY"})["qty"], 8)

    def test_only_the_two_cash_products(self):
        for product in ("MIS", "MARGIN", "NRML", "CNC", "BO", "leverage"):
            self.assertEqual(code_of(size, {"product": product}), "BAD_PRODUCT", product)
            self.assertEqual(code_of(quote_order, "TCS", 1, "100", RULES, CHARGES, MASTER, NOW, product=product), "BAD_PRODUCT")

    def test_no_function_has_a_margin_leverage_or_short_parameter(self):
        for fn in (size_trade, quote_order, affordable_quantity, max_affordable, sizing.cash_available):
            names = " ".join(inspect.signature(fn).parameters)
            self.assertNotRegex(names, r"(?i)margin|leverage|short|borrow|multiplier|paper|live|broker", fn.__name__)

    def test_spending_can_never_exceed_cash(self):
        # whatever the stop, target or price, the cash needed never exceeds what is available
        for entry, stop, target in (("100", "99", "130"), ("55.50", "54.00", "70"), ("250", "245", "300"), ("20.10", "19.50", "30")):
            for cash in (None, D("500"), D("1000")):
                try:
                    r = size({"entry": entry, "stop": stop, "target": target}, cash=cash)
                except SizingRefused:
                    continue
                self.assertLessEqual(r["est_cash_needed"], r["cash_available"], (entry, cash))
                self.assertLessEqual(r["est_cash_needed"], RULES.budget - RULES.cash_buffer)

    def test_derivatives_indices_and_other_exchanges(self):
        for sym, code in (("NIFTY24DECFUT", "DERIVATIVE_BLOCKED"), ("RELIANCE24DEC2500CE", "DERIVATIVE_BLOCKED"),
                          ("NIFTY-30SEP25-24650-CE", "DERIVATIVE_BLOCKED"), ("^NSEI", "INDEX_NOT_TRADABLE"),
                          ("TCS.BO", "EXCHANGE_NOT_SUPPORTED"), ("", "BAD_SYMBOL"), ("T C S", "BAD_SYMBOL")):
            self.assertEqual(code_of(size, {"symbol": sym}), code, sym)
            self.assertEqual(code_of(quote_order, sym, 1, "100", RULES, CHARGES, MASTER, NOW), code, sym)

    def test_settings_cannot_switch_any_of_it_on(self):
        for key in ("paper", "paper_only", "live", "live_trading", "allow_margin", "allow_short", "allow_options",
                    "allow_futures", "leverage", "margin_multiplier", "fractional", "broker", "api_key", "access_token",
                    "totp_secret", "pdt_guard"):
            with self.assertRaises(SettingsError, msg=key) as ctx:
                Settings({key: True})
            self.assertIn("cannot be added", str(ctx.exception), key)


class InstrumentGates(unittest.TestCase):
    def test_unknown_unlisted_and_flagged_names(self):
        self.assertEqual(code_of(size, {"symbol": "NOSUCHCO"}), "UNKNOWN_INSTRUMENT")
        self.assertEqual(code_of(size, {"symbol": "TESTBE"}), "SERIES_NOT_ALLOWED")
        self.assertEqual(code_of(size, {"symbol": "TESTASM"}), "SERIES_NOT_ALLOWED")
        self.assertEqual(code_of(size, rules=Settings({"budget_inr": 1000, "max_loss_per_trade_inr": 60, "max_daily_loss_inr": 120,
                                                       "blocked": ["tcs.ns"]})), "BLOCKED")

    def test_sample_and_stale_masters_are_refused(self):
        sample = InstrumentMaster.from_file()
        self.assertEqual(code_of(size_trade, dict(PLAN), RULES, CHARGES, sample, NOW), "UNVERIFIED_INSTRUMENT_DATA")
        self.assertEqual(code_of(quote_order, "TCS", 1, "100", RULES, CHARGES, sample, NOW), "UNVERIFIED_INSTRUMENT_DATA")
        later = parse_ist("2030-03-13 10:00")
        self.assertEqual(code_of(size_trade, dict(PLAN), RULES, CHARGES, MASTER, later), "STALE_INSTRUMENT_DATA")

    def test_a_tick_of_one_paisa_is_respected(self):
        r = size_trade({"symbol": "PENNYONE", "entry": "10.03", "stop": "9.50", "target": "13.00"}, RULES, CHARGES, MASTER, NOW)
        self.assertEqual(str(r["tick"]), "0.01")


class SettingsAreStrict(unittest.TestCase):
    def test_defaults_are_the_documented_ones(self):
        s = Settings()
        self.assertEqual((s.budget, s.cash_buffer, s.max_loss, s.max_trades, s.min_reward_risk),
                         (D(1000), D("100.00"), D(20), 2, D("1.5")))

    def test_unknown_keys_and_limits_that_cannot_be_disabled(self):
        for data in ({"max_loss_per_trade": 20}, {"require_stop": False}, {"min_reward_risk": 0.5},
                     {"max_loss_per_trade_inr": 0}, {"max_loss_per_trade_inr": -5}, {"budget_inr": 0},
                     {"max_daily_loss_inr": 10}, {"max_trades_per_day": 0}, {"max_trades_per_day": 2.5},
                     {"max_trades_per_day": True}, {"max_price_age_seconds": 9999}, {"cash_buffer_pct": 100},
                     {"no_entries_before": "9.30"}, {"no_entries_after": "16:00"}, {"flat_by": "09:20"},
                     {"max_order_inr": 5000}, {"min_order_inr": 999}, {"blocked": "TCS"}, {"blocked": ["NIFTY24DECFUT"]}):
            with self.assertRaises(SettingsError, msg=repr(data)):
                Settings(data)

    def test_values_may_be_numbers_or_strings(self):
        self.assertEqual(Settings({"budget_inr": "2,500"}).budget, D(2500))
        self.assertEqual(Settings({"budget_inr": 2500.5}).budget, D("2500.5"))


class ProposalOrders(unittest.TestCase):
    def order(self, **kw):
        base = dict(symbol="TCS", side="BUY", product="INTRADAY", qty=8, limit_price="100", now=NOW, stop="97", target="108")
        base.update(kw)
        return orders.make_order(**base)

    def test_fingerprint_is_stable_and_specific(self):
        a, b = self.order(), self.order(now=parse_ist("2030-03-05 10:07"))   # same trade re-sized later the same day
        self.assertEqual(a["fingerprint"], b["fingerprint"])
        self.assertEqual(a["id"], "O" + a["fingerprint"][:8].upper())
        for change in ({"qty": 7}, {"limit_price": "100.05"}, {"stop": "96"}, {"target": "109"}, {"symbol": "INFY"},
                       {"product": "DELIVERY"}, {"now": parse_ist("2030-03-06 10:00")}):
            self.assertNotEqual(a["fingerprint"], self.order(**change)["fingerprint"], change)

    def test_only_buy_orders_with_whole_share_quantities(self):
        for bad in ({"side": "SELL"}, {"qty": 0}, {"qty": -1}, {"qty": 1.5}, {"qty": True}, {"product": "MIS"}):
            with self.assertRaises(orders.OrderFormatError, msg=repr(bad)):
                self.order(**bad)

    def test_tampering_is_detected(self):
        o = self.order()
        orders.validate_shape(o)
        for field, value in (("qty", 9), ("limit_price", "90.00"), ("side", "SELL"), ("extra", 1)):
            t = dict(o)
            t[field] = value
            with self.assertRaises(orders.OrderFormatError, msg=field):
                orders.validate_shape(t)

    def test_proposal_document_is_marked_paper_only_and_carries_the_warning(self):
        doc = orders.proposal_document(self.order(), CHARGES.disclosure())
        self.assertIs(doc["paper_only"], True)
        self.assertEqual(len(doc["orders"]), 1)
        self.assertIn("UNVERIFIED CHARGE RATES", doc["disclosure"])


if __name__ == "__main__":
    unittest.main()
