"""Position sizing in rupees: whole shares, every estimated charge included, cash only.

Three entry points, all pure functions (no files, no clock, no network):

  affordable_quantity   the most whole shares your cash buys once buy charges are added
  quote_order           "can I afford N shares at P?": every charge itemised, or a refusal
  size_trade            plan + your rules -> the largest whole-share quantity that fits ALL of:

    max loss    price loss at the stop + buy charges + sell charges at the stop  <= max loss per trade
    position    shares x price                                                    <= cap % of the budget
    max order   shares x price                                                    <= max order
    cash        shares x price + buy charges                                      <= available cash

There is no margin and no leverage anywhere: cash is always one of the limits and nothing can raise
it. Short selling, options, futures and indices are refused. A stop that is too far for even one
share is refused, never moved. After sizing, the trade must still make sense AFTER charges: the
target must clear the costs and net reward:risk (net reward / all-in loss) must meet your minimum.
Costs are computed before anything is called profitable. Every refusal is a SizingRefused with a
stable code.
"""

from decimal import Decimal

from .charges import BUY, INTRADAY, PRODUCTS, SELL, breakeven_sell_price, leg_charges
from .clock import parse_ist
from .errors import ChargesError, ClockError, MoneyError, SizingRefused, SymbolError, UnknownInstrument
from .money import D, format_inr, is_on_tick, paise
from .orders import make_order
from .symbols import parse_symbol

_HUNDRED = Decimal(100)


def max_qty(fits, hi):
    """Largest q in [0, hi] for which fits(q) is true. fits must be true for small q and stay false
    once it turns false (every limit here only gets harder as quantity grows)."""
    lo = 0
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if fits(mid):
            lo = mid
        else:
            hi = mid - 1
    return lo


def cash_available(settings, ledger_cash=None):
    """(rupees you may spend, plain-English source). The buffer is held back from the budget and, if a
    ledger exists, from its real cash too; the smaller of the two wins. Never negative."""
    cap = settings.budget - settings.cash_buffer
    note = "budget %s minus the %s cash buffer" % (format_inr(settings.budget), format_inr(settings.cash_buffer))
    if ledger_cash is not None:
        ledger_cash = D(ledger_cash)
        if ledger_cash - settings.cash_buffer < cap:
            cap = ledger_cash - settings.cash_buffer
            note = "ledger cash %s minus the %s cash buffer" % (format_inr(ledger_cash), format_inr(settings.cash_buffer))
    return max(cap, Decimal(0)), note


def _product(value):
    product = str(value or INTRADAY).strip().upper()
    if product not in PRODUCTS:
        raise SizingRefused("BAD_PRODUCT", "product must be INTRADAY or DELIVERY (cash-funded); margin products do not exist here")
    return product


def _instrument(symbol, settings, master, now):
    """The same gate for every sizing: a real, verified, tradable NSE equity that is not blocked."""
    try:
        sym = parse_symbol(symbol)
    except SymbolError as exc:
        raise SizingRefused("DERIVATIVE_BLOCKED" if exc.code == "DERIVATIVE" else "BAD_SYMBOL", str(exc))
    if sym.kind != "equity":
        raise SizingRefused("INDEX_NOT_TRADABLE", "%s is an index, not a stock" % sym.code)
    if sym.exchange != "NSE":
        raise SizingRefused("EXCHANGE_NOT_SUPPORTED", "only NSE is supported for now")
    problem = master.verification_problem(now)
    if problem:
        raise SizingRefused(problem[0], problem[1])
    try:
        inst = master.get(sym.code)
    except UnknownInstrument:
        raise SizingRefused("UNKNOWN_INSTRUMENT",
                            "%s is not in the instrument master; unknown tickers are never guessed" % sym.code)
    ok, why = inst.paper_tradable()
    if not ok:
        raise SizingRefused("SERIES_NOT_ALLOWED", why)
    if sym.code in settings.blocked:
        raise SizingRefused("BLOCKED", "%s is on your blocked list" % sym.code)
    return sym, inst


def _positive_price(raw, name):
    if raw in (None, ""):
        raise SizingRefused("BAD_PRICE", "a %s price is required" % name)
    try:
        v = D(raw)
    except MoneyError as exc:
        raise SizingRefused("BAD_PRICE", "%s: %s" % (name, exc))
    if v <= 0:
        raise SizingRefused("BAD_PRICE", "%s must be positive (got %s)" % (name, v))
    return v


def _on_tick(price, tick, name, code):
    if not is_on_tick(price, tick):
        raise SizingRefused(code, "%s %s is not on the %s tick grid" % (name, price, tick))


def affordable_quantity(price, available, charges, product=INTRADAY):
    """Most whole shares with shares + buy charges <= available. 0 if not even one share fits."""
    price, available = _positive_price(price, "price"), D(available)
    if available <= 0:
        return 0
    hi = int(available / price) + 2
    return max_qty(lambda q: q * price + leg_charges(charges, BUY, q, price, product).total <= available, hi)


def max_affordable(symbol, price, settings, charges, master, now, cash=None, product=INTRADAY):
    """The most whole shares of `symbol` your cash buys at `price`, charges included. Same instrument gate as
    every other entry point; capped by the position and order limits too."""
    product = _product(product)
    sym, inst = _instrument(symbol, settings, master, now)
    p = _positive_price(price, "price")
    _on_tick(p, inst.tick_size, "price", "OFF_TICK")
    available, source = cash_available(settings, cash)
    by_cash = affordable_quantity(p, available, charges, product)
    cap = min(settings.budget * settings.max_position_pct / _HUNDRED, settings.max_order)
    by_limits = int(cap / p)
    qty = min(by_cash, by_limits)
    return {"symbol": sym.code, "product": product, "price": p, "qty": qty, "by_cash": by_cash, "by_order_limits": by_limits,
            "cash_available": paise(available), "source": source, "charges_verified": charges.verified,
            "disclosure": charges.disclosure()}


def quote_order(symbol, qty, price, settings, charges, master, now, cash=None, product=INTRADAY):
    """Price an order for an explicit quantity, or refuse it. Nothing is ever funded beyond cash."""
    product = _product(product)
    sym, inst = _instrument(symbol, settings, master, now)
    if isinstance(qty, bool) or not isinstance(qty, int):
        raise SizingRefused("BAD_QUANTITY", "quantity must be a whole number of shares (no fractions, no text), got %r" % (qty,))
    if qty < 1:
        raise SizingRefused("BAD_QUANTITY", "quantity must be 1 or more (got %d); a negative quantity would be a sale, "
                            "and short selling does not exist here" % qty)
    p = _positive_price(price, "price")
    _on_tick(p, inst.tick_size, "price", "OFF_TICK")
    available, source = cash_available(settings, cash)
    leg = leg_charges(charges, BUY, qty, p, product)
    value = p * qty
    cost = value + leg.total
    can = affordable_quantity(p, available, charges, product)
    if cost > available:
        raise SizingRefused("INSUFFICIENT_CASH", "%d share(s) of %s need %s (shares %s + estimated charges %s) but only %s is "
                            "available (%s). You can afford at most %d. No margin is ever used." % (
                                qty, sym.code, format_inr(cost), format_inr(value), format_inr(leg.total),
                                format_inr(available), source, can))
    position_cap = settings.budget * settings.max_position_pct / _HUNDRED
    if value > position_cap:
        raise SizingRefused("POSITION_CAP", "%s is over the position cap of %s" % (format_inr(value), format_inr(position_cap)))
    if value > settings.max_order:
        raise SizingRefused("MAX_ORDER", "%s is over your max order of %s" % (format_inr(value), format_inr(settings.max_order)))
    if value < settings.min_order:
        raise SizingRefused("ORDER_TOO_SMALL", "%s is under your %s minimum order" % (format_inr(value), format_inr(settings.min_order)))
    return {"symbol": sym.code, "product": product, "qty": qty, "price": p, "shares_value": paise(value),
            "charges": leg, "buy_charges": leg.total, "est_cash_needed": paise(cost),
            "cash_available": paise(available), "cash_left": paise(available - cost), "max_affordable_qty": can,
            "charges_verified": charges.verified, "disclosure": charges.disclosure()}


def size_trade(plan, settings, charges, master, now, cash=None, fresh_price=None):
    """One plan + your rules -> the sizing (a dict of Decimals), or SizingRefused. `cash` is the paper
    ledger's cash if there is one. `fresh_price` is the latest price: if it is above the plan's entry the
    trade is sized there, because that is what it would really cost."""
    if not isinstance(plan, dict):
        raise SizingRefused("BAD_PLAN", "the plan is not an object")
    side = str(plan.get("side") or "buy").strip().lower()
    if side != "buy":
        raise SizingRefused("LONG_ONLY", "only long (buy) trades are sized; short selling does not exist here")
    product = _product(plan.get("product"))
    sym, inst = _instrument(plan.get("symbol"), settings, master, now)
    plan_day = plan.get("date")
    if plan_day and str(plan_day) != now.date().isoformat():
        raise SizingRefused("STALE_PLAN", "the plan is for %s and today is %s: make a new plan" % (plan_day, now.date()))
    quoted_at = plan.get("price_as_of")
    if isinstance(quoted_at, str) and quoted_at.strip():
        try:
            quoted_at = parse_ist(quoted_at)
        except ClockError as exc:
            raise SizingRefused("BAD_PRICE_TIME", "price_as_of: %s" % exc)
    elif quoted_at is not None and not hasattr(quoted_at, "utcoffset"):
        quoted_at = None
    tick = inst.tick_size
    entry, stop, target = (_positive_price(plan.get(k), k) for k in ("entry", "stop", "target"))
    ref, ref_from = entry, "plan"
    if fresh_price is not None:
        fresh = _positive_price(fresh_price, "latest price")
        _on_tick(fresh, tick, "latest price", "BAD_PRICE")
        if fresh > entry:
            ref, ref_from = fresh, "latest price"
    for name, p in (("entry", entry), ("stop", stop), ("target", target)):
        _on_tick(p, tick, name, "OFF_TICK")
    if stop >= ref:
        raise SizingRefused("STOP_NOT_BELOW_ENTRY", "the stop %s is not below the entry %s: a long trade needs its stop "
                            "underneath" % (stop, ref))
    if target <= ref:
        raise SizingRefused("TARGET_NOT_ABOVE_ENTRY", "the target %s is not above the entry %s: the move has already "
                            "happened" % (target, ref))

    available, cash_note = cash_available(settings, cash)
    position_cap = settings.budget * settings.max_position_pct / _HUNDRED
    buy_ch = lambda q: leg_charges(charges, BUY, q, ref, product).total
    sell_ch = lambda q, price: leg_charges(charges, SELL, q, price, product).total
    all_in_loss = lambda q: q * (ref - stop) + buy_ch(q) + sell_ch(q, stop)
    hi = int(max(available, position_cap, settings.max_order) / ref) + 2
    limits = [
        {"name": "max loss per trade", "max_qty": max_qty(lambda q: all_in_loss(q) <= settings.max_loss, hi),
         "rule": "price loss + buy and sell charges at the stop <= %s" % format_inr(settings.max_loss)},
        {"name": "position cap", "max_qty": max_qty(lambda q: q * ref <= position_cap, hi),
         "rule": "%s%% of the budget = %s" % (format(settings.max_position_pct.normalize(), "f"), format_inr(position_cap))},
        {"name": "max order", "max_qty": max_qty(lambda q: q * ref <= settings.max_order, hi),
         "rule": "order value <= %s" % format_inr(settings.max_order)},
        {"name": "cash", "max_qty": max_qty(lambda q: q * ref + buy_ch(q) <= available, hi),
         "rule": "shares + buy charges <= %s (%s)" % (format_inr(available), cash_note)},
    ]
    qty = min(l["max_qty"] for l in limits)
    bound = next(l["name"] for l in limits if l["max_qty"] == qty)
    for l in limits:
        l["binds"] = l["name"] == bound
    if qty == 0:
        why = {"max loss per trade": "one share would lose %s all-in at the stop (price %s plus charges %s), over your %s "
                                     "limit. No order. Pick a closer stop or a cheaper stock; the stop is never moved for you."
                                     % (format_inr(all_in_loss(1)), format_inr(ref - stop), format_inr(buy_ch(1) + sell_ch(1, stop)),
                                        format_inr(settings.max_loss)),
               "position cap": "one share (%s) is over the position cap of %s" % (format_inr(ref), format_inr(position_cap)),
               "max order": "one share (%s) is over your max order of %s" % (format_inr(ref), format_inr(settings.max_order)),
               "cash": "one share needs %s (price %s + buy charges %s) but only %s is available (%s). No margin is ever used."
                       % (format_inr(ref + buy_ch(1)), format_inr(ref), format_inr(buy_ch(1)), format_inr(available), cash_note)}[bound]
        code = {"max loss per trade": "STOP_TOO_WIDE", "position cap": "POSITION_CAP", "max order": "MAX_ORDER",
                "cash": "INSUFFICIENT_CASH"}[bound]
        raise SizingRefused(code, why)
    value = ref * qty
    if value < settings.min_order:
        raise SizingRefused("ORDER_TOO_SMALL", "%d share(s) is %s, under your %s minimum order"
                            % (qty, format_inr(value), format_inr(settings.min_order)))

    # ---- costs before profit -------------------------------------------------------------------
    b_ch, s_stop, s_tgt = buy_ch(qty), sell_ch(qty, stop), sell_ch(qty, target)
    max_loss_all_in = qty * (ref - stop) + b_ch + s_stop
    gross_reward = qty * (target - ref)
    net_reward = gross_reward - b_ch - s_tgt
    net_rr = net_reward / max_loss_all_in if net_reward > 0 else Decimal(0)   # exact: the gate never sees a rounded value
    try:
        be = breakeven_sell_price(charges, qty, ref, product, tick)
        hurdle = paise((be - ref) / ref * _HUNDRED)
    except ChargesError:
        be = hurdle = None
    result = {
        "symbol": sym.code, "product": product, "qty": qty, "entry": ref, "entry_from": ref_from, "entry_plan": entry,
        "stop": stop, "target": target, "tick": tick, "shares_value": paise(value), "buy_charges": b_ch,
        "est_cash_needed": paise(value + b_ch), "price_risk": paise(qty * (ref - stop)), "sell_charges_at_stop": s_stop,
        "max_loss_all_in": paise(max_loss_all_in), "gross_reward": paise(gross_reward), "sell_charges_at_target": s_tgt,
        "net_reward": paise(net_reward), "gross_reward_risk": paise((target - ref) / (ref - stop)),
        "net_reward_risk": paise(net_rr), "breakeven_price": be, "cost_hurdle_pct": hurdle, "limits": limits,
        "bound_by": bound, "cash_available": paise(available), "budget": settings.budget,
        "cash_buffer": settings.cash_buffer, "charges_verified": charges.verified, "disclosure": charges.disclosure(),
        "setup": str(plan.get("setup", "") or ""), "price_as_of": quoted_at,
        "flat_by": plan.get("flat_by") or settings.flat_by.strftime("%H:%M"),
    }
    if net_reward <= 0:
        raise SizingRefused("TARGET_BELOW_COSTS", (
            "the target %s gains %s before charges, but charges (%s buying + %s selling) come to %s: the trade loses money "
            "even if the target is hit. No order. Break-even sell price is %s." % (
                format_inr(target), format_inr(gross_reward), format_inr(b_ch), format_inr(s_tgt), format_inr(b_ch + s_tgt),
                format_inr(be) if be else "out of reach")), result)
    if net_rr < settings.min_reward_risk:
        raise SizingRefused("POOR_RISK_REWARD", (
            "after charges the reward is %s against an all-in risk of %s: reward:risk %s, under your minimum %s (before "
            "charges it looks like %s). No order." % (
                format_inr(net_reward), format_inr(max_loss_all_in), net_rr.quantize(Decimal("0.001")), settings.min_reward_risk,
                paise((target - ref) / (ref - stop)))), result)
    return result


def to_order(result, now):
    """The sized trade as a proposed paper order (a dict of strings), ready for a later stage to check."""
    return make_order(result["symbol"], "BUY", result["product"], result["qty"], result["entry"], now,
                      stop=result["stop"], target=result["target"], price_as_of=result["price_as_of"],
                      setup=result["setup"], flat_by=result["flat_by"], est_cost=result["est_cash_needed"],
                      max_loss=result["max_loss_all_in"], net_reward=result["net_reward"],
                      net_rr=result["net_reward_risk"], charges_verified=result["charges_verified"])
