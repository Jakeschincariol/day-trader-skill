import datetime as dt
import unittest
from decimal import Decimal

import india_support  # noqa: F401  (puts the repo root on sys.path)
from india_market.clock import FixedClock, IST, UTC, parse_ist, to_ist
from india_market.errors import ClockError, MoneyError, SymbolError
from india_market.money import D, apportion, format_inr, is_on_tick, paise, round_to_tick
from india_market.symbols import looks_like_derivative, parse_symbol, yahoo_symbol, yahoo_url_symbol


class Clock(unittest.TestCase):
    def test_ist_is_fixed_offset_no_dst(self):
        self.assertEqual(IST.utcoffset(None), dt.timedelta(hours=5, minutes=30))
        for month in (1, 4, 7, 10):  # no seasonal shift
            self.assertEqual(dt.datetime(2030, month, 15, 12, tzinfo=IST).utcoffset(), dt.timedelta(hours=5, minutes=30))

    def test_naive_datetime_refused(self):
        with self.assertRaises(ClockError):
            to_ist(dt.datetime(2030, 3, 5, 10, 0))

    def test_parse_variants(self):
        self.assertEqual(parse_ist("2030-03-05 10:15"), dt.datetime(2030, 3, 5, 10, 15, tzinfo=IST))
        self.assertEqual(parse_ist("2030-03-05T10:15:30"), dt.datetime(2030, 3, 5, 10, 15, 30, tzinfo=IST))
        self.assertEqual(parse_ist("2030-03-05 04:45Z"), dt.datetime(2030, 3, 5, 10, 15, tzinfo=IST))
        self.assertEqual(parse_ist("2030-03-05 10:15+05:30"), dt.datetime(2030, 3, 5, 10, 15, tzinfo=IST))
        self.assertEqual(parse_ist("2030-03-05 10:15"), parse_ist("2030-03-05 04:45 +0000"))

    def test_parse_rejects_garbage_and_impossible_dates(self):
        for bad in ("tomorrow", "2030-13-01 10:00", "2030-02-30 10:00", "10:15", ""):
            with self.assertRaises(ClockError, msg=bad):
                parse_ist(bad)

    def test_fixed_clock_is_injected_not_ambient(self):
        c = FixedClock("2030-03-05 10:00")
        self.assertEqual(c.now(), dt.datetime(2030, 3, 5, 10, 0, tzinfo=IST))
        c.advance(minutes=75)
        self.assertEqual(c.now().strftime("%H:%M"), "11:15")
        c.set(dt.datetime(2030, 1, 1, tzinfo=UTC))
        self.assertEqual(c.now().hour, 5)  # 00:00 UTC is 05:30 IST


class Money(unittest.TestCase):
    def test_decimal_from_float_keeps_the_written_value(self):
        self.assertEqual(D(0.1) + D(0.2), Decimal("0.3"))
        self.assertEqual(D("1,234.50"), Decimal("1234.50"))

    def test_bad_amounts(self):
        for bad in ("abc", float("nan"), float("inf"), True, None):
            with self.assertRaises(MoneyError, msg=repr(bad)):
                D(bad)

    def test_paise_rounds_half_up(self):
        self.assertEqual(paise("0.015"), Decimal("0.02"))
        self.assertEqual(paise("0.014"), Decimal("0.01"))
        self.assertEqual(paise("-0.015"), Decimal("-0.02"))

    def test_ticks(self):
        self.assertTrue(is_on_tick("500.05", "0.05"))
        self.assertFalse(is_on_tick("500.03", "0.05"))
        self.assertTrue(is_on_tick("500.03", "0.01"))
        self.assertEqual(round_to_tick("500.03", "0.05"), Decimal("500.05"))
        self.assertEqual(round_to_tick("500.03", "0.05", "floor"), Decimal("500.00"))
        self.assertEqual(round_to_tick("500.01", "0.05", "ceil"), Decimal("500.05"))
        with self.assertRaises(MoneyError):
            is_on_tick("1", "0.001")

    def test_indian_grouping(self):
        cases = {1234567.5: "₹12,34,567.50", 999: "₹999.00", 1000: "₹1,000.00", 100000: "₹1,00,000.00",
                 10000000: "₹1,00,00,000.00", 0: "₹0.00", -5.5: "-₹5.50"}
        for value, text in cases.items():
            self.assertEqual(format_inr(value), text)
        self.assertEqual(format_inr(1234.5, symbol=False), "1,234.50")

    def test_apportion_always_adds_up(self):
        for total, weights in (("5.92", [1, 2]), ("10.00", [1, 1, 1]), ("0.01", [3, 3])):
            self.assertEqual(sum(apportion(total, weights)), Decimal(total))


class Symbols(unittest.TestCase):
    def test_accepted_forms(self):
        for text, code, exch in (("reliance", "RELIANCE", "NSE"), ("RELIANCE.NS", "RELIANCE", "NSE"),
                                 ("NSE:tcs", "TCS", "NSE"), ("M&M", "M&M", "NSE"),
                                 ("bajaj-auto.ns", "BAJAJ-AUTO", "NSE"), ("RELIANCE.BO", "RELIANCE", "BSE"),
                                 ("BSE:TCS", "TCS", "BSE")):
            s = parse_symbol(text)
            self.assertEqual((s.code, s.exchange, s.kind), (code, exch, "equity"), text)

    def test_yahoo_forms(self):
        self.assertEqual(yahoo_symbol(parse_symbol("reliance")), "RELIANCE.NS")
        self.assertEqual(yahoo_symbol(parse_symbol("TCS.BO")), "TCS.BO")
        self.assertEqual(yahoo_url_symbol(parse_symbol("M&M")), "M%26M.NS")
        self.assertEqual(yahoo_url_symbol(parse_symbol("^NSEI")), "%5ENSEI")

    def test_index(self):
        s = parse_symbol("^NSEBANK")
        self.assertEqual((s.kind, s.code), ("index", "^NSEBANK"))

    def test_rejects_bad_tickers(self):
        for bad in ("", "   ", "RELI ANCE", "REL/IANCE", "-X", "A" * 21, "RELIANCE$", None, 5):
            with self.assertRaises(SymbolError, msg=repr(bad)):
                parse_symbol(bad)

    def test_derivatives_are_refused(self):
        for bad in ("NIFTY24DECFUT", "RELIANCE24DEC2500CE", "NIFTY2412524000CE", "NIFTY-30SEP25-24650-CE",
                    "BANKNIFTY24DEC51000PE", "nse:reliance24decfut"):
            with self.assertRaises(SymbolError, msg=bad) as ctx:
                parse_symbol(bad)
            self.assertEqual(ctx.exception.code, "DERIVATIVE", bad)

    def test_real_looking_equities_are_not_mistaken_for_derivatives(self):
        for ok in ("SPICE", "PRICE", "FUTURE", "ACE", "PEL", "CE", "20MICRONS", "3MINDIA", "M&M"):
            self.assertFalse(looks_like_derivative(ok), ok)


if __name__ == "__main__":
    unittest.main()
