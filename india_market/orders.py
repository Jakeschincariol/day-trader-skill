"""The proposed paper order that trader-budget writes: its shape and its fingerprint.

An order is a plain dict of strings and whole numbers so it can sit in a JSON file. The
fingerprint covers what makes it THE order (symbol, side, product, quantity, limit, stop, target
and the IST day) and nothing that changes between runs, so re-sizing the same trade yields the
same fingerprint and a duplicate is recognisable by later stages.
"""

import datetime as _dt
import hashlib
import json

from .charges import PRODUCTS
from .clock import to_ist
from .errors import IndiaMarketError
from .money import D

SCHEMA = 1
ORDER_KEYS = ("schema", "id", "fingerprint", "symbol", "side", "product", "qty", "limit_price", "stop", "target",
              "price_as_of", "created_at", "setup", "flat_by", "est_cost_inr", "max_loss_inr", "net_reward_inr",
              "net_reward_risk", "charges_verified", "note")


class OrderFormatError(IndiaMarketError):
    pass


def _price(x):
    return None if x is None else str(D(x).quantize(D("0.01")))


def fingerprint(order):
    day = to_ist(_dt.datetime.fromisoformat(order["created_at"])).date().isoformat()
    body = json.dumps([order["symbol"], order["side"], order["product"], int(order["qty"]),
                       _price(order["limit_price"]), _price(order.get("stop")), _price(order.get("target")), day],
                      separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def make_order(symbol, side, product, qty, limit_price, now, stop=None, target=None, price_as_of=None, setup="",
               flat_by=None, est_cost=None, max_loss=None, net_reward=None, net_rr=None, charges_verified=False,
               note=""):
    if side != "BUY":
        raise OrderFormatError("trader-budget only proposes BUY orders (long, cash-funded)")
    if product not in PRODUCTS:
        raise OrderFormatError("product must be INTRADAY or DELIVERY")
    if isinstance(qty, bool) or not isinstance(qty, int) or qty < 1:
        raise OrderFormatError("qty must be a whole number of shares, 1 or more")
    order = {"schema": SCHEMA, "symbol": symbol, "side": side, "product": product, "qty": qty,
             "limit_price": _price(limit_price), "stop": _price(stop), "target": _price(target),
             "price_as_of": to_ist(price_as_of).isoformat() if price_as_of is not None else None,
             "created_at": to_ist(now).isoformat(), "setup": str(setup or "")[:60], "flat_by": flat_by,
             "est_cost_inr": _price(est_cost), "max_loss_inr": _price(max_loss), "net_reward_inr": _price(net_reward),
             "net_reward_risk": None if net_rr is None else str(D(net_rr).quantize(D("0.01"))),
             "charges_verified": bool(charges_verified), "note": str(note or "")[:200]}
    order["fingerprint"] = fingerprint(order)
    order["id"] = "O" + order["fingerprint"][:8].upper()
    return order


def validate_shape(order):
    """Refuse a hand-edited or malformed order before anything reads its fields."""
    if not isinstance(order, dict):
        raise OrderFormatError("an order must be an object")
    for key in ("symbol", "side", "product", "qty", "limit_price", "created_at", "fingerprint"):
        if key not in order:
            raise OrderFormatError("order is missing %s" % key)
    unknown = set(order) - set(ORDER_KEYS)
    if unknown:
        raise OrderFormatError("order has unknown field(s): %s" % ", ".join(sorted(unknown)))
    if order["side"] != "BUY" or order["product"] not in PRODUCTS:
        raise OrderFormatError("order has a bad side or product")
    if isinstance(order["qty"], bool) or not isinstance(order["qty"], int) or order["qty"] < 1:
        raise OrderFormatError("order qty must be a whole number of shares")
    if fingerprint(order) != order["fingerprint"]:
        raise OrderFormatError("order fingerprint does not match its contents (edited after sizing?)")
    return order


def proposal_document(order, disclosure=""):
    """The file trader-budget writes: one proposal, marked paper-only, carrying the unverified-rates warning."""
    return {"schema": SCHEMA, "paper_only": True, "disclosure": disclosure, "orders": [order]}
