"""Rupee arithmetic. Decimal everywhere, paise (0.01) as the smallest unit.

Floats never touch money: D() converts through repr so 0.1 stays 0.1.
"""

from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP

from .errors import MoneyError

PAISE = Decimal("0.01")
MIN_TICK = Decimal("0.01")


def D(x):
    if isinstance(x, Decimal):
        if not x.is_finite():
            raise MoneyError("not a finite number: %s" % x)
        return x
    if isinstance(x, bool):
        raise MoneyError("a bool is not an amount")
    try:
        if isinstance(x, float):
            d = Decimal(repr(x))
        else:
            d = Decimal(str(x).strip().replace(",", ""))
    except (InvalidOperation, ValueError):
        raise MoneyError("not a number: %r" % (x,))
    if not d.is_finite():
        raise MoneyError("not a finite number: %r" % (x,))
    return d


def paise(x):
    """Round half up to the paisa."""
    return D(x).quantize(PAISE, rounding=ROUND_HALF_UP)


def is_on_tick(price, tick):
    t = D(tick)
    if t < MIN_TICK:
        raise MoneyError("tick size %s is smaller than 0.01" % t)
    return D(price) % t == 0


def round_to_tick(price, tick, mode="nearest"):
    """Snap a price to the tick grid: 'floor', 'ceil' or 'nearest' (half up)."""
    t = D(tick)
    if t < MIN_TICK:
        raise MoneyError("tick size %s is smaller than 0.01" % t)
    steps = D(price) / t
    rounding = {"floor": ROUND_FLOOR, "ceil": ROUND_CEILING, "nearest": ROUND_HALF_UP}.get(mode)
    if rounding is None:
        raise MoneyError("mode must be floor, ceil or nearest")
    return (steps.to_integral_value(rounding=rounding) * t).quantize(PAISE)


def format_inr(value, symbol=True, decimals=2):
    """Indian digit grouping: 1234567.5 -> ₹12,34,567.50 (lakh and crore commas)."""
    q = Decimal(1).scaleb(-decimals)
    d = D(value).quantize(q, rounding=ROUND_HALF_UP)
    negative = d < 0
    whole, _, frac = format(abs(d), "f").partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    text = whole + ("." + frac if decimals else "")
    return ("-" if negative else "") + ("₹" if symbol else "") + text


def apportion(total, weights):
    """Split `total` (paise) over integer weights so the parts add up exactly."""
    total = paise(total)
    weights = [int(w) for w in weights]
    whole = sum(weights)
    if whole <= 0:
        raise MoneyError("weights must add up to something positive")
    parts, running = [], Decimal("0")
    for i, w in enumerate(weights):
        if i == len(weights) - 1:
            part = total - running
        else:
            part = paise(total * w / whole)
        parts.append(part)
        running += part
    return parts
