"""Risk rules for a proposed paper entry (cash-funded, long-only NSE equity).

`evaluate(order, ctx)` runs every rule and returns a verdict: PASS only if every rule passes, otherwise
BLOCK with ALL the reasons, not just the first. Each rule is its own function so it can be tested alone.

What these rules do NOT do, by design:
  * They never change your plan. The stop, target, quantity and price are evaluated exactly as given; a
    trade that breaks a limit is blocked, never "adjusted" or shrunk to pass, and no limit is ever relaxed.
  * They never treat missing data as zero risk. No stop, no price time, no ledger, an unknown calendar date,
    an open position with no recorded stop: each is a BLOCK with its own code.
  * They never act. They read a proposal, a ledger and a calendar and say PASS or BLOCK.

Enforcement is two-layered. The risk command (trader-risk) reports a verdict for a proposal. The real
chokepoint is the ledger's entry gate (`make_gate`): a ledger opened through the sanctioned loader re-runs
these rules at the moment an entry is recorded, using the injected authoritative clock (never a time the
caller supplies) and the ledger's state, so a proposal cannot be recorded without passing, however it got there. A PASS is therefore a statement about right now.

Loss figures are ALL-IN: price loss at the stop plus the estimated buy charges and the estimated sell
charges at the stop. Open-position risk is each open position's loss if it were exited at the stop recorded
when it was entered (plus its remaining buy charges and the sell charges); if prices are supplied and a
position is already below its stop, the larger real loss is used. It cannot know a price you did not give it.
"""

import copy
import datetime as _dt
from decimal import Decimal

from .charges import BUY, DELIVERY, INTRADAY, SELL, leg_charges
from .clock import CLOCK_TOLERANCE, clock_now, require_clock, to_ist
from .errors import ClockError, MoneyError, OrderRejected, SymbolError, UnknownInstrument
from .money import D, format_inr, is_on_tick, paise
from .orders import OrderFormatError, make_order, validate_shape
from .sizing import cash_available
from .symbols import parse_symbol

PASS, BLOCK = "PASS", "BLOCK"
_ZERO = Decimal("0.00")
_HUNDRED = Decimal(100)
FUTURE_TOLERANCE = _dt.timedelta(seconds=5)       # clock slack between a quote's time stamp and ours


class RiskContext(object):
    """Everything a verdict depends on. `ledger` may be None, and then every ledger-based rule says so."""

    def __init__(self, settings, charges, master, calendar, ledger, now, prices=None):
        self.settings, self.charges, self.master, self.calendar = settings, charges, master, calendar
        self.ledger, self.now = ledger, to_ist(now)
        self.prices = {}
        for sym, price in (prices or {}).items():
            p = D(price)
            if p <= 0:
                raise MoneyError("price for %s must be positive" % sym)
            self.prices[parse_symbol(sym).code] = p


def _f(rule, ok, code="", detail=""):
    return {"rule": rule, "ok": bool(ok), "code": code, "detail": detail}


class _Parsed(object):
    pass


# ---- parsing: a proposal that cannot be read cannot be judged ---------------------------------------------------

def _parse(order, ctx):
    """(parsed, findings). parsed is None when the proposal is unusable; the findings say why."""
    try:
        validate_shape(order)
    except OrderFormatError as exc:
        return None, [_f("plan", False, "INVALID_PROPOSAL", str(exc))]
    o = _Parsed()
    o.order, o.fingerprint, o.id = order, order["fingerprint"], order.get("id")
    o.qty, o.product, o.flat_by_raw = order["qty"], order["product"], order.get("flat_by")
    try:
        sym = parse_symbol(order["symbol"])
    except SymbolError as exc:
        code = "DERIVATIVE_BLOCKED" if exc.code == "DERIVATIVE" else "BAD_SYMBOL"
        return None, [_f("instrument", False, code, str(exc))]
    if sym.kind != "equity":
        return None, [_f("instrument", False, "INDEX_NOT_TRADABLE", "%s is an index, not a stock" % sym.code)]
    if sym.exchange != "NSE":
        return None, [_f("instrument", False, "EXCHANGE_NOT_SUPPORTED", "only NSE is supported for now")]
    o.symbol = sym.code
    problem = ctx.master.verification_problem(ctx.now)
    if problem:
        return None, [_f("instrument", False, problem[0], problem[1])]
    try:
        inst = ctx.master.get(sym.code)
    except UnknownInstrument:
        return None, [_f("instrument", False, "UNKNOWN_INSTRUMENT",
                         "%s is not in the instrument master; unknown tickers are never guessed" % sym.code)]
    o.inst = inst
    findings = []
    ok, why = inst.paper_tradable()
    findings.append(_f("instrument", ok, "" if ok else "SERIES_NOT_ALLOWED", why or "series EQ, no surveillance flag"))
    blocked = sym.code in ctx.settings.blocked
    findings.append(_f("instrument", not blocked, "BLOCKED" if blocked else "", "on your blocked list" if blocked else "not blocked"))

    prices = {}
    for name, raw in (("limit_price", order["limit_price"]), ("stop", order.get("stop")), ("target", order.get("target"))):
        if raw in (None, ""):
            code = "MISSING_STOP" if name == "stop" else "MISSING_TARGET" if name == "target" else "BAD_PRICE"
            return None, findings + [_f("plan", False, code, "the proposal has no %s: a stop and a target are required, and a "
                                                           "missing value is never read as zero risk" % name)]
        try:
            v = D(raw)
        except MoneyError as exc:
            return None, findings + [_f("plan", False, "BAD_PRICE", "%s: %s" % (name, exc))]
        if v <= 0:
            return None, findings + [_f("plan", False, "BAD_PRICE", "%s must be positive (got %s)" % (name, v))]
        if not is_on_tick(v, inst.tick_size):
            return None, findings + [_f("plan", False, "OFF_TICK", "%s %s is not on the %s tick grid" % (name, v, inst.tick_size))]
        prices[name] = v
    o.limit, o.stop, o.target = prices["limit_price"], prices["stop"], prices["target"]
    if o.stop >= o.limit:
        return None, findings + [_f("plan", False, "STOP_NOT_BELOW_ENTRY", "the stop %s is not below the entry %s; your stop is "
                                                                             "unchanged" % (o.stop, o.limit))]
    if o.target <= o.limit:
        return None, findings + [_f("plan", False, "TARGET_NOT_ABOVE_ENTRY", "the target %s is not above the entry %s" % (o.target, o.limit))]
    findings.append(_f("plan", True, "", "prices valid: stop %s < entry %s < target %s" % (o.stop, o.limit, o.target)))
    for name, key in (("price_as_of", "price_as_of"), ("created_at", "created_at")):
        raw = order.get(key)
        try:
            setattr(o, name, to_ist(_dt.datetime.fromisoformat(raw)) if raw else None)
        except (ValueError, TypeError):
            return None, findings + [_f("plan", False, "INVALID_PROPOSAL", "%s is not a valid time" % key)]
    return o, findings


def _figures(o, ctx):
    c, q = ctx.charges, o.qty
    buy_ch = leg_charges(c, BUY, q, o.limit, o.product).total
    sell_stop = leg_charges(c, SELL, q, o.stop, o.product).total
    sell_tgt = leg_charges(c, SELL, q, o.target, o.product).total
    price_risk = q * (o.limit - o.stop)
    loss = price_risk + buy_ch + sell_stop
    net_reward = q * (o.target - o.limit) - buy_ch - sell_tgt
    return {"buy_charges": buy_ch, "sell_charges_at_stop": sell_stop, "sell_charges_at_target": sell_tgt,
            "price_risk": price_risk, "max_loss_all_in": loss, "net_reward": net_reward,
            "net_reward_risk": net_reward / loss if net_reward > 0 else Decimal(0),
            "shares_value": q * o.limit, "cash_needed": q * o.limit + buy_ch}


# ---- the rules ---------------------------------------------------------------------------------------------------

def rule_session(o, fig, ctx):
    """The NSE must be in its continuous session on a date the calendar has CONFIRMED."""
    st = ctx.calendar.market_state(ctx.now)
    if not st["calendar_known"]:
        return [_f("session", False, "CALENDAR_UNKNOWN", st["reason"] + "; an unknown date is never assumed to be open")]
    if st["session"] and st["session"]["kind"] == "special":
        return [_f("session", False, "SPECIAL_SESSION_NOT_SUPPORTED",
                   "%s is a special session (%s): new entries are not supported in it" % (st["date"], st["session"]["name"]))]
    if st["state"] != "open":
        return [_f("session", False, "MARKET_CLOSED", "the market is %s at %s IST (%s)" % (
            st["state"].replace("_", " "), st["time"], st["reason"] or "outside the session"))]
    return [_f("session", True, "", "NSE open at %s IST (confirmed calendar date)" % st["time"])]


def rule_entry_window(o, fig, ctx):
    s, t = ctx.settings, ctx.now.time()
    lo, hi = s.no_entries_before.strftime("%H:%M"), s.no_entries_after.strftime("%H:%M")
    if not (s.no_entries_before <= t < s.no_entries_after):
        return [_f("entry_window", False, "OUTSIDE_ENTRY_WINDOW",
                   "%s IST is outside your entry window %s to %s (entries from %s, not from %s on)" % (
                       ctx.now.strftime("%H:%M:%S"), lo, hi, lo, hi))]
    return [_f("entry_window", True, "", "%s IST is inside %s to %s" % (ctx.now.strftime("%H:%M:%S"), lo, hi))]


def rule_flat_by(o, fig, ctx):
    """Intraday entries need a flat-by time that is no later than yours, and an overdue intraday position blocks
    new entries. This rule cannot force an exit: it can only refuse to add risk while one is overdue."""
    out, s = [], ctx.settings
    if o.product == INTRADAY:
        if not o.flat_by_raw:
            out.append(_f("flat_by", False, "FLAT_BY_MISSING", "an INTRADAY proposal must carry its flat-by time (yours is %s)"
                          % s.flat_by.strftime("%H:%M")))
        else:
            try:
                h, m = str(o.flat_by_raw).split(":")
                proposed = _dt.time(int(h), int(m))
            except (ValueError, TypeError):
                proposed = None
            if proposed is None:
                out.append(_f("flat_by", False, "FLAT_BY_MISSING", "flat_by %r is not a time like 15:15" % (o.flat_by_raw,)))
            elif proposed > s.flat_by:
                out.append(_f("flat_by", False, "FLAT_BY_RELAXED", "the proposal's flat-by %s is later than your %s; a proposal "
                              "cannot relax your limit" % (o.flat_by_raw, s.flat_by.strftime("%H:%M"))))
            else:
                out.append(_f("flat_by", True, "", "flat by %s (your limit %s)" % (o.flat_by_raw, s.flat_by.strftime("%H:%M"))))
        if ctx.now.time() >= s.flat_by:
            out.append(_f("flat_by", False, "FLAT_BY_PASSED", "it is past your flat-by time %s: no new intraday entry"
                          % s.flat_by.strftime("%H:%M")))
    if ctx.ledger is not None:
        for lot in ctx.ledger.open_lots():
            if lot["product"] != INTRADAY:
                continue
            bought = _dt.datetime.fromisoformat(lot["buy_time"]).date()
            if bought < ctx.now.date() or ctx.now.time() >= s.flat_by:
                out.append(_f("flat_by", False, "OVERDUE_INTRADAY_POSITION",
                              "an INTRADAY position in %s (bought %s) should already be closed: close it before adding risk"
                              % (lot["symbol"], bought)))
    return out or [_f("flat_by", True, "", "delivery entry: no flat-by time applies")]


def rule_price_freshness(o, fig, ctx):
    out, now, limit = [], ctx.now, ctx.settings.max_price_age
    if o.created_at is None or o.created_at.date() != now.date():
        out.append(_f("price", False, "STALE_PROPOSAL", "the proposal was made on %s, not today (%s): size it again" % (
            o.created_at.date() if o.created_at else "an unknown day", now.date())))
    if o.price_as_of is None:
        out.append(_f("price", False, "PRICE_TIME_MISSING", "the proposal does not say when its price was quoted; an undated "
                                                           "price is not a fresh price"))
        return out
    age = now - o.price_as_of
    if age < -FUTURE_TOLERANCE:
        out.append(_f("price", False, "BAD_PRICE_TIME", "the price is time-stamped %d s in the future" % -age.total_seconds()))
    elif age.total_seconds() > limit:
        out.append(_f("price", False, "STALE_PRICE", "the price is %d s old; your limit is %d s" % (age.total_seconds(), limit)))
    else:
        out.append(_f("price", True, "", "price is %d s old (limit %d s)" % (max(age.total_seconds(), 0), limit)))
    return out


def rule_max_loss(o, fig, ctx):
    lim = ctx.settings.max_loss
    detail = "all-in loss at the stop %s = price %s + buy charges %s + sell charges at the stop %s; your limit %s" % (
        format_inr(fig["max_loss_all_in"]), format_inr(fig["price_risk"]), format_inr(fig["buy_charges"]),
        format_inr(fig["sell_charges_at_stop"]), format_inr(lim))
    if fig["max_loss_all_in"] > lim:
        return [_f("max_loss", False, "MAX_LOSS_EXCEEDED", detail + ". Blocked; your stop is unchanged and no limit was relaxed.")]
    return [_f("max_loss", True, "", detail)]


def rule_reward_risk(o, fig, ctx):
    out, s = [], ctx.settings
    if fig["net_reward"] <= 0:
        return [_f("reward_risk", False, "TARGET_BELOW_COSTS", "after charges the target pays %s: the trade loses money even if "
                   "the target is hit" % format_inr(fig["net_reward"]))]
    rr = fig["net_reward_risk"]                     # exact, never rounded before comparing
    detail = "net reward %s / all-in risk %s = %s after charges; your minimum %s" % (
        format_inr(fig["net_reward"]), format_inr(fig["max_loss_all_in"]), rr.quantize(Decimal("0.001")), s.min_reward_risk)
    out.append(_f("reward_risk", rr >= s.min_reward_risk, "" if rr >= s.min_reward_risk else "POOR_RISK_REWARD", detail))
    return out


def rule_cash_and_size(o, fig, ctx):
    s, out = ctx.settings, []
    value, cap = fig["shares_value"], s.budget * s.max_position_pct / _HUNDRED
    if value > cap:
        out.append(_f("size", False, "POSITION_CAP", "%s is over the position cap %s" % (format_inr(value), format_inr(cap))))
    if value > s.max_order:
        out.append(_f("size", False, "MAX_ORDER", "%s is over your max order %s" % (format_inr(value), format_inr(s.max_order))))
    if value < s.min_order:
        out.append(_f("size", False, "ORDER_TOO_SMALL", "%s is under your minimum order %s" % (format_inr(value), format_inr(s.min_order))))
    if ctx.ledger is None:
        return out
    avail, source = cash_available(s, ctx.ledger.cash)
    if fig["cash_needed"] > avail:
        out.append(_f("cash", False, "INSUFFICIENT_CASH", "needs %s (shares %s + buy charges %s) but only %s is available (%s). "
                      "No margin is ever used." % (format_inr(fig["cash_needed"]), format_inr(value), format_inr(fig["buy_charges"]),
                                                   format_inr(avail), source)))
    else:
        out.append(_f("cash", True, "", "needs %s of %s available (%s)" % (format_inr(fig["cash_needed"]), format_inr(avail), source)))
    return out or [_f("size", True, "", "within the position cap, max order and minimum order")]


def _today(ts, ctx):
    return to_ist(_dt.datetime.fromisoformat(ts)).date() == ctx.now.date()


def todays_numbers(ctx):
    """(realised net P&L today, entries today). Only what the ledger recorded; nothing is estimated."""
    realised, entries = _ZERO, 0
    for t in ctx.ledger.trades():
        if not _today(t["time"], ctx):
            continue
        if t["side"] == SELL:
            realised += t["realised_pnl"]
        else:
            entries += 1
    return realised, entries


def open_position_risk(ctx):
    """(total risk, per-position rows, unknown rows). A position with no recorded stop is UNKNOWN, never zero."""
    total, rows, unknown = _ZERO, [], []
    for lot in ctx.ledger.open_lots():
        plan, q = lot.get("plan") or {}, lot["qty_open"]
        try:
            stop = D(plan["stop"])
            if stop <= 0:
                raise ValueError
        except (KeyError, ValueError, MoneyError):
            unknown.append({"symbol": lot["symbol"], "product": lot["product"], "qty": q,
                            "why": "no stop was recorded when it was entered"})
            continue
        risk = (max(Decimal(0), (lot["buy_price"] - stop) * q) + lot["buy_charges_open"]
                + leg_charges(ctx.charges, SELL, q, stop, lot["product"]).total)
        basis = "at its stop %s" % format_inr(stop)
        px = ctx.prices.get(lot["symbol"])
        if px is not None:
            at_price = (lot["buy_price"] - px) * q + lot["buy_charges_open"] + leg_charges(ctx.charges, SELL, q, px, lot["product"]).total
            if at_price > risk:
                risk, basis = at_price, "at the price you gave (%s), which is below its stop" % format_inr(px)
        else:
            basis += "; no current price given, so a gap through the stop is not captured"
        total += risk
        rows.append({"symbol": lot["symbol"], "product": lot["product"], "qty": q, "risk": paise(risk), "basis": basis})
    return total, rows, unknown


def rule_daily_loss(o, fig, ctx):
    if ctx.ledger is None:
        return []
    lim = ctx.settings.max_daily_loss
    net, _ = todays_numbers(ctx)
    realised_loss = max(Decimal(0), -net)
    open_risk, rows, unknown = open_position_risk(ctx)
    out = []
    if realised_loss >= lim:
        out.append(_f("daily_loss", False, "DAILY_LOSS_LIMIT_HIT", "today's realised loss %s has already reached your daily limit %s: "
                      "no more entries today" % (format_inr(realised_loss), format_inr(lim))))
    if unknown:
        names = ", ".join("%s (%d)" % (u["symbol"], u["qty"]) for u in unknown)
        out.append(_f("daily_loss", False, "UNKNOWN_OPEN_RISK", "open position(s) with no recorded stop: %s. Their risk is unknown, "
                      "and unknown is not zero: close them before adding risk" % names))
        return out
    committed = realised_loss + open_risk + fig["max_loss_all_in"]
    detail = "worst case today = realised loss %s + open-position risk %s + this trade %s = %s; your daily limit %s" % (
        format_inr(realised_loss), format_inr(open_risk), format_inr(fig["max_loss_all_in"]), format_inr(committed), format_inr(lim))
    if committed > lim:
        out.append(_f("daily_loss", False, "DAILY_LOSS_LIMIT", detail))
    elif not out:
        out.append(_f("daily_loss", True, "", detail))
    return out


def rule_max_trades(o, fig, ctx):
    if ctx.ledger is None:
        return []
    _, entries = todays_numbers(ctx)
    lim = ctx.settings.max_trades
    if entries >= lim:
        return [_f("max_trades", False, "MAX_TRADES_REACHED", "%d entr%s already recorded today; your limit is %d per day" % (
            entries, "y" if entries == 1 else "ies", lim))]
    return [_f("max_trades", True, "", "%d of %d entries used today" % (entries, lim))]


def rule_duplicates_and_exposure(o, fig, ctx):
    if ctx.ledger is None:
        return []
    out = []
    for t in ctx.ledger.trades():             # a repeat of an executed order is named as a duplicate first, whatever else is true
        if t["side"] != BUY or not _today(t["time"], ctx):
            continue
        plan = t.get("plan") or {}
        same = plan.get("fingerprint") == o.fingerprint if plan.get("fingerprint") else (
            t["symbol"] == o.symbol and t["qty"] == o.qty and t["product"] == o.product and t["price"] == o.limit)
        if same:
            out.append(_f("duplicates", False, "DUPLICATE_ORDER", "this exact order was already recorded today (%s)" % t["id"]))
            break
    for lot in ctx.ledger.open_lots():
        if lot["symbol"] == o.symbol:
            out.append(_f("duplicates", False, "ALREADY_HOLDING", "you already hold %s: one position per stock, no adding to it or "
                          "averaging down" % o.symbol))
            break
    return out or [_f("duplicates", True, "", "no duplicate and no existing position in %s" % o.symbol)]


def rule_ledger_present(ctx):
    if ctx.ledger is None:
        return [_f("ledger", False, "LEDGER_MISSING", "there is no paper ledger, so cash, today's trades and open positions are "
                   "unknown. Create one: python3 -m india_market init --cash 1000")]
    return []


# Order matters only for reporting: the gate raises the FIRST block's code, so identity problems (a duplicate, an
# existing position) come first and are named as such. Every rule always runs.
RULES = (rule_duplicates_and_exposure, rule_session, rule_entry_window, rule_flat_by, rule_price_freshness,
         rule_max_loss, rule_reward_risk, rule_cash_and_size, rule_daily_loss, rule_max_trades)


def evaluate(order, ctx):
    """Judge one proposal. The proposal is never modified. Returns the verdict as a dict."""
    snapshot = copy.deepcopy(order)
    findings = rule_ledger_present(ctx)
    o, early = _parse(order, ctx)
    findings = early + findings
    fig = {}
    if o is not None:
        fig = _figures(o, ctx)
        for rule in RULES:
            findings += rule(o, fig, ctx)
        stated = order.get("max_loss_inr")
        warnings = []
        if stated is not None and abs(D(stated) - paise(fig["max_loss_all_in"])) > D("0.01"):
            warnings.append("the proposal states a max loss of %s but it recomputes to %s; the recomputed figure is the one judged" % (
                format_inr(stated), format_inr(fig["max_loss_all_in"])))
        if ctx.ledger is not None:
            for r in open_position_risk(ctx)[1]:
                if "no current price" in r["basis"]:
                    warnings.append("open position %s: %s" % (r["symbol"], r["basis"].split("; ", 1)[1]))
    else:
        warnings = []
    if not ctx.charges.verified:
        warnings.append("charge rates are UNVERIFIED: every figure is an estimate")
    blocks = [{"code": f["code"], "reason": f["detail"]} for f in findings if not f["ok"]]
    if order != snapshot:      # a real check, not an assert: it must survive python -O
        raise RuntimeError("a risk check must never modify the proposal")
    return {"verdict": BLOCK if blocks else PASS, "id": order.get("id") if isinstance(order, dict) else None,
            "fingerprint": order.get("fingerprint") if isinstance(order, dict) else None,
            "symbol": order.get("symbol") if isinstance(order, dict) else None, "checked_at": ctx.now.isoformat(),
            "blocks": blocks, "warnings": warnings, "checks": findings, "figures": fig,
            "charges_verified": ctx.charges.verified, "disclosure": ctx.charges.disclosure()}


def make_gate(settings, charges, master, calendar, clock):
    """The entry gate a ledger carries. The clock is MANDATORY and is the only source of time: every time-based
    rule is judged at clock.now(), and the order being recorded is rebuilt from the clock's time, never from the
    caller's. A caller's timestamp more than CLOCK_TOLERANCE (5 s) from the clock is refused. The gate is only
    usable on a ledger built with the same clock object."""
    require_clock(clock)

    def gate(ledger, entry):
        if getattr(ledger, "clock", None) is not clock:
            raise OrderRejected("CLOCK_MISMATCH", "this gate and the ledger are not on the same clock")
        try:
            now = clock_now(clock)
        except ClockError as exc:
            raise OrderRejected("BAD_TIME", "the authoritative clock is unusable: %s" % exc)
        try:
            claimed = to_ist(entry["at"])
        except ClockError as exc:
            raise OrderRejected("BAD_TIME", str(exc))
        if abs(claimed - now) > CLOCK_TOLERANCE:
            raise OrderRejected("TIMESTAMP_NOT_AUTHORITATIVE", "the order is dated %s but the clock says %s (more than "
                                "%d seconds apart): the time is taken from the clock, never from the caller"
                                % (claimed.isoformat(), now.isoformat(), CLOCK_TOLERANCE.total_seconds()))
        plan = entry["plan"]
        try:
            order = make_order(entry["symbol"], "BUY", entry["product"], entry["qty"], entry["price"], now,
                               stop=plan["stop"], target=plan["target"], price_as_of=entry["price_as_of"],
                               flat_by=plan.get("flat_by"))
        except (OrderFormatError, MoneyError) as exc:
            raise OrderRejected("INVALID_PROPOSAL", str(exc))
        if order["fingerprint"] != plan["fingerprint"]:
            raise OrderRejected("PLAN_FINGERPRINT_MISMATCH", "the order being recorded is not the proposal it names: the symbol, "
                                "quantity, price, stop, target, product or day differ")
        verdict = evaluate(order, RiskContext(settings, charges, master, calendar, ledger, now))
        if verdict["verdict"] != PASS:
            first = verdict["blocks"][0]
            raise OrderRejected(first["code"], "risk check failed: " + "; ".join(
                "[%s] %s" % (b["code"], b["reason"]) for b in verdict["blocks"]))
    gate.clock = clock
    return gate


# ---- helpers for the trader-risk command ------------------------------------------------------------------------

def check_document(doc, ctx):
    """Verdicts for every proposal in an orders document. The same proposal twice in one file is a duplicate."""
    if not isinstance(doc, dict) or not isinstance(doc.get("orders"), list):
        raise OrderFormatError("the orders file must be an object with an 'orders' list")
    if doc.get("paper_only") is not True:
        raise OrderFormatError("the orders file is not marked paper_only: it was not written by trader-budget")
    verdicts, seen = [], set()
    for order in doc["orders"]:
        v = evaluate(order, ctx)
        fp = v["fingerprint"]
        if fp in seen:
            v["blocks"].append({"code": "DUPLICATE_IN_FILE", "reason": "the same proposal appears more than once in this file"})
            v["checks"].append(_f("duplicates", False, "DUPLICATE_IN_FILE", "the same proposal appears more than once in this file"))
            v["verdict"] = BLOCK
        seen.add(fp)
        verdicts.append(v)
    return verdicts


def status_report(ctx):
    """Where today's limits stand. Needs the ledger; says so plainly when it is missing."""
    s, st = ctx.settings, ctx.calendar.market_state(ctx.now)
    rep = {"time": ctx.now.isoformat(), "market": st, "window": [s.no_entries_before.strftime("%H:%M"), s.no_entries_after.strftime("%H:%M")],
           "in_window": s.no_entries_before <= ctx.now.time() < s.no_entries_after, "flat_by": s.flat_by.strftime("%H:%M"),
           "max_trades": s.max_trades, "max_daily_loss": s.max_daily_loss, "ledger": ctx.ledger is not None}
    if ctx.ledger is None:
        return rep
    net, entries = todays_numbers(ctx)
    open_risk, rows, unknown = open_position_risk(ctx)
    realised_loss = max(Decimal(0), -net)
    rep.update({"realised_net_today": net, "entries_today": entries, "open_positions": rows, "unknown_open_risk": unknown,
                "open_risk": paise(open_risk), "cash": ctx.ledger.cash,
                "room_for_new_trade": None if unknown else paise(max(Decimal(0), s.max_daily_loss - realised_loss - open_risk))})
    return rep
