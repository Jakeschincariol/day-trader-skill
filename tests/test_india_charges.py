"""Charges tests. Every expected number below was worked out by hand from the
fixture rates (0.1% brokerage capped at 20 / min 5, intraday STT 0.025% on sell,
delivery STT 0.1% both sides, exchange 0.00307%, SEBI 0.0001%, stamp 0.003% /
0.015% on buy, GST 18% on brokerage+exchange+SEBI+DP+square-off fee, DP 20 flat,
square-off fee 50), rounding each component half-up to the paisa."""
import copy
import json
import unittest
from decimal import Decimal

import india_support
from india_market.charges import (BUY, DELIVERY, INTRADAY, SELL, ChargesConfig, breakeven_sell_price,
                                  cost_hurdle_pct, leg_charges, round_trip)
from india_market.errors import ChargesError

CFG = india_support.test_charges()
D = Decimal


def parts(leg):
    return dict((k, str(v)) for k, v in leg.to_dict().items())


class IntradayLegs(unittest.TestCase):
    def test_buy_1_at_500(self):
        self.assertEqual(parts(leg_charges(CFG, BUY, 1, "500", INTRADAY)),
                         {"brokerage": "5.00", "stt": "0.00", "exchange_txn": "0.02", "sebi": "0.00",
                          "stamp": "0.02", "dp": "0.00", "squareoff_fee": "0.00", "gst": "0.90", "total": "5.94"})

    def test_sell_1_at_506(self):
        self.assertEqual(parts(leg_charges(CFG, SELL, 1, "506", INTRADAY)),
                         {"brokerage": "5.00", "stt": "0.13", "exchange_txn": "0.02", "sebi": "0.00",
                          "stamp": "0.00", "dp": "0.00", "squareoff_fee": "0.00", "gst": "0.90", "total": "6.05"})

    def test_round_trip(self):
        rt = round_trip(CFG, 1, "500", "506", INTRADAY)
        self.assertEqual((str(rt["total_charges"]), str(rt["gross_pnl"]), str(rt["net_pnl"])), ("11.99", "6.00", "-5.99"))

    def test_a_winning_trade_can_still_lose_money(self):
        rt = round_trip(CFG, 1, "500", "506", INTRADAY)  # +1.2% price move
        self.assertGreater(rt["gross_pnl"], 0)
        self.assertLess(rt["net_pnl"], 0)

    def test_square_off_fee_adds_fee_and_its_gst(self):
        leg = leg_charges(CFG, SELL, 1, "505", INTRADAY, squareoff=True)
        self.assertEqual((str(leg.squareoff_fee), str(leg.gst), str(leg.total)), ("50.00", "9.90", "65.05"))


class DeliveryLegs(unittest.TestCase):
    def test_buy(self):
        self.assertEqual(parts(leg_charges(CFG, BUY, 1, "500", DELIVERY)),
                         {"brokerage": "5.00", "stt": "0.50", "exchange_txn": "0.02", "sebi": "0.00",
                          "stamp": "0.08", "dp": "0.00", "squareoff_fee": "0.00", "gst": "0.90", "total": "6.50"})

    def test_sell_carries_the_depository_charge(self):
        self.assertEqual(parts(leg_charges(CFG, SELL, 1, "506", DELIVERY)),
                         {"brokerage": "5.00", "stt": "0.51", "exchange_txn": "0.02", "sebi": "0.00",
                          "stamp": "0.00", "dp": "20.00", "squareoff_fee": "0.00", "gst": "4.50", "total": "30.03"})

    def test_depository_charge_only_once_per_stock_per_day(self):
        leg = leg_charges(CFG, SELL, 1, "506", DELIVERY, include_dp=False)
        self.assertEqual((str(leg.dp), str(leg.gst), str(leg.total)), ("0.00", "0.90", "6.43"))

    def test_round_trip(self):
        rt = round_trip(CFG, 1, "500", "506", DELIVERY)
        self.assertEqual((str(rt["total_charges"]), str(rt["net_pnl"])), ("36.53", "-30.53"))


class Brokerage(unittest.TestCase):
    def brokerage(self, qty, price):
        return str(leg_charges(CFG, BUY, qty, price, INTRADAY).brokerage)

    def test_minimum_applies_to_small_orders(self):
        self.assertEqual(self.brokerage(1, "100"), "5.00")      # 0.1% = 0.10 -> floor of 5
        self.assertEqual(self.brokerage(1, "1000"), "5.00")     # 0.1% = 1.00 -> floor of 5

    def test_percentage_in_the_middle(self):
        self.assertEqual(self.brokerage(16, "500"), "8.00")     # 0.1% of 8,000

    def test_cap_applies_to_large_orders(self):
        self.assertEqual(self.brokerage(100, "1000"), "20.00")  # 0.1% of 1,00,000 = 100 -> capped

    def test_large_order_full_breakdown(self):
        self.assertEqual(parts(leg_charges(CFG, BUY, 100, "1000", INTRADAY)),
                         {"brokerage": "20.00", "stt": "0.00", "exchange_txn": "3.07", "sebi": "0.10",
                          "stamp": "3.00", "dp": "0.00", "squareoff_fee": "0.00", "gst": "4.17", "total": "30.34"})


class SmallAccountReality(unittest.TestCase):
    def test_one_thousand_rupee_round_trip_costs_about_1_2_percent(self):
        rt = round_trip(CFG, 1, "1000", "1000", INTRADAY)
        self.assertEqual(str(rt["total_charges"]), "12.16")
        self.assertEqual(str(rt["net_pnl"]), "-12.16")  # a flat trade loses 1.216% of the capital

    def test_delivery_hurdle_is_far_higher_than_intraday(self):
        intraday = cost_hurdle_pct(CFG, 1, "500", INTRADAY, "0.05")
        delivery = cost_hurdle_pct(CFG, 1, "500", DELIVERY, "0.05")
        self.assertEqual((str(intraday), str(delivery)), ("2.40", "7.32"))


class Breakeven(unittest.TestCase):
    def test_known_breakeven(self):
        self.assertEqual(str(breakeven_sell_price(CFG, 1, "500", INTRADAY, "0.05")), "512.00")
        self.assertEqual(str(breakeven_sell_price(CFG, 1, "500", DELIVERY, "0.05")), "536.60")

    def test_one_tick_lower_loses_and_the_breakeven_itself_does_not(self):
        for product in (INTRADAY, DELIVERY):
            for buy in ("45.50", "123.45", "500.00", "999.95"):
                for qty in (1, 3):
                    be = breakeven_sell_price(CFG, qty, buy, product, "0.05")
                    self.assertGreaterEqual(round_trip(CFG, qty, buy, be, product)["net_pnl"], 0, (product, buy, qty))
                    self.assertLess(round_trip(CFG, qty, buy, be - D("0.05"), product)["net_pnl"], 0, (product, buy, qty))

    def test_off_tick_buy_price_refused(self):
        with self.assertRaises(ChargesError):
            breakeven_sell_price(CFG, 1, "500.03", INTRADAY, "0.05")


class Validation(unittest.TestCase):
    def test_bad_orders(self):
        for args in ((BUY, 0, "500", INTRADAY), (BUY, 1.5, "500", INTRADAY), (BUY, True, "500", INTRADAY),
                     (BUY, 1, "0", INTRADAY), (BUY, 1, "-5", INTRADAY), ("HOLD", 1, "500", INTRADAY),
                     (BUY, 1, "500", "MIS"), (BUY, 1, "500", "NRML")):
            with self.assertRaises(ChargesError, msg=repr(args)):
                leg_charges(CFG, *args)

    def test_shipped_rates_load_and_are_marked_unverified(self):
        shipped = ChargesConfig.from_file()
        self.assertFalse(shipped.verified)
        self.assertEqual(shipped.as_of, "2026-12-17")
        self.assertEqual(str(leg_charges(shipped, BUY, 1, "500", INTRADAY).total), "5.94")

    def test_bad_config_files(self):
        with open(india_support.fixture("charges-test.json"), encoding="utf-8") as fh:
            good = json.load(fh)

        def broken(mutate):
            d = copy.deepcopy(good)
            mutate(d)
            return d
        for d in (broken(lambda x: x.update(schema=9)), broken(lambda x: x.pop("stt")),
                  broken(lambda x: x["brokerage"].update(min="50")),          # min above cap
                  broken(lambda x: x.update(gst_pct="-18")),
                  broken(lambda x: x["brokerage"].update(pct="abc"))):
            with self.assertRaises(ChargesError):
                ChargesConfig(d)

    def test_missing_file(self):
        with self.assertRaises(ChargesError):
            ChargesConfig.from_file("/nonexistent/charges.json")


if __name__ == "__main__":
    unittest.main()
