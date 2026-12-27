"""Indian brokerage and statutory charges for cash equities (NSE).

Every rate comes from data/charges.json so it can be corrected without touching
code. Two products only: INTRADAY (bought and sold the same session) and
DELIVERY (held beyond it). Both are cash-funded; nothing here models leverage.
"""

import json
import os
from decimal import Decimal

from .errors import ChargesError
from .money import D, is_on_tick, paise

DEFAULT_CHARGES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "charges.json")

INTRADAY = "INTRADAY"
DELIVERY = "DELIVERY"
PRODUCTS = (INTRADAY, DELIVERY)
BUY, SELL = "BUY", "SELL"

UNVERIFIED_BANNER = ("UNVERIFIED CHARGE RATES: every charge, break-even and profit figure here is an ESTIMATE. "
                     "Check data/charges.json against Groww's pricing page and a real contract note, then "
                     "mark it verified (with source, verified_by and verified_on).")
UNVERIFIED_SHORT = "charges use UNVERIFIED rates (estimates)"

_HUNDRED = Decimal(100)
COMPONENTS = ("brokerage", "stt", "exchange_txn", "sebi", "stamp", "dp", "squareoff_fee", "gst")


class ChargesConfig(object):
    def __init__(self, data):
        try:
            if data.get("schema") != 1:
                raise ChargesError("charges file must have schema 1")
            b, s, st = data["brokerage"], data["stt"], data["stamp"]
            self.brokerage_pct, self.brokerage_cap, self.brokerage_min = D(b["pct"]), D(b["cap"]), D(b["min"])
            self.stt_intraday_sell, self.stt_delivery_buy, self.stt_delivery_sell = (
                D(s["intraday_sell_pct"]), D(s["delivery_buy_pct"]), D(s["delivery_sell_pct"]))
            self.exchange_pct, self.sebi_pct = D(data["exchange_txn_pct"]), D(data["sebi_pct"])
            self.stamp_intraday_buy, self.stamp_delivery_buy = D(st["intraday_buy_pct"]), D(st["delivery_buy_pct"])
            self.gst_pct, self.dp_sell_flat, self.squareoff_fee = D(data["gst_pct"]), D(data["dp_sell_flat"]), D(data["auto_square_off_fee"])
        except ChargesError:
            raise
        except Exception as exc:
            raise ChargesError("charges file is incomplete or malformed: %s" % exc)
        for name, value in vars(self).items():
            if value < 0:
                raise ChargesError("%s must not be negative" % name)
        if self.brokerage_min > self.brokerage_cap:
            raise ChargesError("brokerage min is above its cap")
        flag = data.get("verified", False)
        if flag is not True and flag is not False:
            raise ChargesError('"verified" must be true or false')
        self.verified, self.as_of = flag, str(data.get("as_of", ""))
        self.source, self.verified_by, self.verified_on = (str(data.get("source", "")).strip(),
                                                           str(data.get("verified_by", "")).strip(),
                                                           str(data.get("verified_on", "")).strip())
        if self.verified:  # a human attestation, not a default: it needs a name, a date and a source
            for key in ("source", "verified_by", "verified_on"):
                if not getattr(self, key):
                    raise ChargesError('rates marked verified need a non-empty "%s"' % key)

    def disclosure(self):
        """The warning to print next to every figure computed from these rates ('' once verified)."""
        return "" if self.verified else UNVERIFIED_BANNER

    @classmethod
    def from_file(cls, path=None):
        path = path or DEFAULT_CHARGES_PATH
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return cls(json.load(fh))
        except (OSError, ValueError) as exc:
            raise ChargesError("cannot read charges file %s: %s" % (path, exc))


class LegCharges(object):
    """The charges on one executed order, itemised."""

    def __init__(self, **parts):
        for name in COMPONENTS:
            setattr(self, name, parts.get(name, Decimal("0.00")))
        self.rates_verified = bool(parts.get("rates_verified", False))

    @property
    def total(self):
        return sum((getattr(self, n) for n in COMPONENTS), Decimal("0.00"))

    def to_dict(self):
        d = dict((n, getattr(self, n)) for n in COMPONENTS)
        d["total"] = self.total
        return d


def _pct(amount, pct):
    return paise(amount * pct / _HUNDRED)


def leg_charges(cfg, side, qty, price, product, squareoff=False, include_dp=True):
    """Charges on one buy or one sell. `squareoff` adds the broker's forced
    square-off fee; `include_dp` is False when the depository charge for this
    stock has already been paid today."""
    if side not in (BUY, SELL):
        raise ChargesError("side must be BUY or SELL")
    if product not in PRODUCTS:
        raise ChargesError("product must be INTRADAY or DELIVERY")
    if isinstance(qty, bool) or not isinstance(qty, int) or qty < 1:
        raise ChargesError("quantity must be a whole number of shares, 1 or more")
    price = D(price)
    if price <= 0:
        raise ChargesError("price must be positive")
    turnover = price * qty

    brokerage = paise(min(cfg.brokerage_cap, max(cfg.brokerage_min, turnover * cfg.brokerage_pct / _HUNDRED)))
    if product == INTRADAY:
        stt = _pct(turnover, cfg.stt_intraday_sell) if side == SELL else Decimal("0.00")
        stamp = _pct(turnover, cfg.stamp_intraday_buy) if side == BUY else Decimal("0.00")
    else:
        stt = _pct(turnover, cfg.stt_delivery_buy if side == BUY else cfg.stt_delivery_sell)
        stamp = _pct(turnover, cfg.stamp_delivery_buy) if side == BUY else Decimal("0.00")
    exchange = _pct(turnover, cfg.exchange_pct)
    sebi = _pct(turnover, cfg.sebi_pct)
    dp = paise(cfg.dp_sell_flat) if (product == DELIVERY and side == SELL and include_dp) else Decimal("0.00")
    sq = paise(cfg.squareoff_fee) if squareoff else Decimal("0.00")
    gst = _pct(brokerage + exchange + sebi + dp + sq, cfg.gst_pct)
    return LegCharges(brokerage=brokerage, stt=stt, exchange_txn=exchange, sebi=sebi, stamp=stamp,
                      dp=dp, squareoff_fee=sq, gst=gst, rates_verified=cfg.verified)


def round_trip(cfg, qty, buy_price, sell_price, product):
    """Buy then sell the same quantity. Returns the legs, totals and net P&L."""
    buy = leg_charges(cfg, BUY, qty, buy_price, product)
    sell = leg_charges(cfg, SELL, qty, sell_price, product)
    gross = (D(sell_price) - D(buy_price)) * qty
    total = buy.total + sell.total
    turnover = (D(buy_price) + D(sell_price)) * qty
    return {"buy": buy, "sell": sell, "total_charges": total, "gross_pnl": paise(gross),
            "rates_verified": cfg.verified, "disclosure": cfg.disclosure(),
            "net_pnl": paise(gross - total), "charges_pct_of_turnover": paise(total / turnover * _HUNDRED)}


def breakeven_sell_price(cfg, qty, buy_price, product, tick):
    """The lowest sell price on the tick grid at which net P&L is not negative.
    Net P&L rises with price (charges grow far slower than gross), so a binary
    search over whole ticks is exact."""
    tick, buy_price = D(tick), D(buy_price)
    if not is_on_tick(buy_price, tick):
        raise ChargesError("buy price %s is not on the %s tick grid" % (buy_price, tick))
    lo, hi = 0, int(buy_price / tick)  # search up to double the buy price
    if round_trip(cfg, qty, buy_price, buy_price + hi * tick, product)["net_pnl"] < 0:
        raise ChargesError("no break-even price up to double the buy price")
    while lo < hi:
        mid = (lo + hi) // 2
        if round_trip(cfg, qty, buy_price, buy_price + mid * tick, product)["net_pnl"] >= 0:
            hi = mid
        else:
            lo = mid + 1
    return buy_price + lo * tick


def cost_hurdle_pct(cfg, qty, buy_price, product, tick):
    """How far (in %) the price must rise just to cover charges."""
    be = breakeven_sell_price(cfg, qty, buy_price, product, tick)
    return paise((be - D(buy_price)) / D(buy_price) * _HUNDRED)
