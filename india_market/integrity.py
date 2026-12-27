"""Strict checks on a paper ledger's state. Phase A of ledger integrity (no hash chain or journal yet).

Two passes, both fail closed with LedgerIntegrityError (a LedgerError), never a KeyError or TypeError:

1. check_structure: the exact set of fields at every level, with exact types. Unknown or missing fields,
   wrong types, bool-as-int, non-finite amounts, non-canonical times and bad symbols are refused before any
   arithmetic touches them.
2. check_replay: the whole trade history is replayed from the starting cash, the way the ledger itself
   recorded it (first-in-first-out lots, the same charge apportioning), and EVERYTHING derivable is compared
   with what the file says: ids, sequence numbers, counters, every trade's cash_after and realised P&L,
   every lot, the open quantities and charges, the DP-charge days, the totals, and that times never go
   backwards. For entries recorded through the risk gate the recorded stop and target must reproduce the
   proposal fingerprint, so an edited stop or target is caught.

What this does NOT do: prove who wrote the file. Someone who edits every dependent field coherently, or
who writes a whole new ledger, passes these checks. Authenticity needs the hash chain and journal (Phase B)
and even those only raise the bar on one machine. See the notes in the README.
"""

import datetime as _dt
from decimal import Decimal

from .charges import BUY, COMPONENTS, DELIVERY, INTRADAY, PRODUCTS, SELL
from .clock import to_ist
from .errors import ClockError, JournalMismatchError, LedgerIntegrityError, MoneyError, SymbolError
from .journal import ZERO_HASH, is_hash
from .money import D, apportion, paise
from .orders import fingerprint
from .symbols import parse_symbol

INTEGRITY_VERSION = 1
JOURNAL_BLOCK_VERSION = 1
JOURNAL_KEYS = frozenset(["version", "generation", "events", "head"])

TOP_KEYS = frozenset(["schema", "paper", "currency", "created_at", "starting_cash", "cash", "charges_paid",
                      "realised_pnl", "lots", "trades", "rejections", "dp_charged", "counters"])
TRADE_KEYS = frozenset(["id", "seq", "time", "symbol", "side", "product", "qty", "price", "turnover", "charges",
                        "charges_total", "cash_after", "realised_pnl", "lot_id", "lots_used", "squareoff", "plan",
                        "charges_verified", "note", "warnings"])
LOT_KEYS = frozenset(["id", "symbol", "product", "qty_orig", "qty_open", "buy_price", "buy_time", "buy_charges",
                      "buy_charges_open", "trade_id"])
REJECTION_KEYS = frozenset(["time", "side", "symbol", "code", "reason"])
PLAN_KEYS = frozenset(["stop", "target", "fingerprint", "flat_by"])
USED_KEYS = frozenset(["lot_id", "qty", "buy_price"])
_ZERO = Decimal("0.00")


def _bad(message):
    raise LedgerIntegrityError("ledger integrity: " + message)


def _exact(obj, keys, what):
    if not isinstance(obj, dict):
        _bad("%s must be an object" % what)
    missing, extra = keys - set(obj), set(obj) - keys
    if missing:
        _bad("%s is missing field(s): %s" % (what, ", ".join(sorted(missing))))
    if extra:
        _bad("%s has unknown field(s): %s" % (what, ", ".join(sorted(extra))))


def _int(value, what, minimum=0):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        _bad("%s must be a whole number of at least %d" % (what, minimum))
    return value


def _amount(value, what, positive=False):
    if not isinstance(value, Decimal) or not value.is_finite():
        _bad("%s must be a finite amount" % what)
    if positive and value <= 0:
        _bad("%s must be positive" % what)
    return value


def _text(value, what, limit=2000):
    if not isinstance(value, str) or len(value) > limit:
        _bad("%s must be text (at most %d characters)" % (what, limit))
    return value


def _bool(value, what):
    if not isinstance(value, bool):
        _bad("%s must be true or false" % what)
    return value


def _moment(value, what):
    """A canonical IST ISO time, exactly as the ledger writes it."""
    _text(value, what, 64)
    try:
        when = to_ist(_dt.datetime.fromisoformat(value))
    except (ValueError, ClockError):
        _bad("%s is not a valid time with a UTC offset: %r" % (what, value))
    if when.isoformat() != value:
        _bad("%s is not in the form the ledger writes (%r)" % (what, value))
    return when


def _symbol(value, what):
    try:
        sym = parse_symbol(value)
    except SymbolError:
        _bad("%s is not a valid ticker: %r" % (what, value))
    if sym.kind != "equity" or sym.exchange != "NSE" or sym.code != value:
        _bad("%s must be a canonical NSE equity ticker: %r" % (what, value))
    return sym.code


def _plan_values(plan, what):
    if plan is None:
        return None
    _exact_subset(plan, PLAN_KEYS, what)
    for key, value in plan.items():
        _text(value, "%s %s" % (what, key), 200)
        if key in ("stop", "target"):
            try:
                if D(value) <= 0:
                    _bad("%s %s must be positive" % (what, key))
            except (MoneyError, ArithmeticError, ValueError):
                _bad("%s %s is not an amount: %r" % (what, key, value))
    return plan


def _exact_subset(obj, allowed, what):
    if not isinstance(obj, dict):
        _bad("%s must be an object or null" % what)
    extra = set(obj) - allowed
    if extra:
        _bad("%s has unknown field(s): %s" % (what, ", ".join(sorted(extra))))


def check_structure(state, legacy, max_rejections, max_note):
    """Exact fields and types at every level. `legacy` = the file has no integrity block (a v1 file written
    before integrity records existed): everything else is still checked."""
    try:
        _check_structure(state, legacy, max_rejections, max_note)
    except LedgerIntegrityError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError, IndexError, ArithmeticError) as exc:
        raise LedgerIntegrityError("ledger integrity: malformed content (%s: %s)" % (type(exc).__name__, exc))


def _check_structure(state, legacy, max_rejections, max_note):
    keys = TOP_KEYS if legacy else TOP_KEYS | {"integrity"}
    if not legacy and "journal" in state:
        keys = keys | {"journal"}
    _exact(state, keys, "the ledger")
    _moment(state["created_at"], "created_at")
    _amount(state["starting_cash"], "starting_cash", positive=True)
    for key in ("cash", "charges_paid", "realised_pnl"):
        _amount(state[key], key)
    for key in ("lots", "trades", "rejections", "dp_charged"):
        if not isinstance(state[key], list):
            _bad("%s must be a list" % key)
    _exact(state["counters"], frozenset(["trade", "lot"]), "counters")
    _int(state["counters"]["trade"], "counters.trade")
    _int(state["counters"]["lot"], "counters.lot")
    for i, key in enumerate(state["dp_charged"]):
        _text(key, "dp_charged[%d]" % i, 64)
    if len(state["rejections"]) > max_rejections:
        _bad("the refusal log is longer than its cap of %d" % max_rejections)
    for i, rej in enumerate(state["rejections"]):
        what = "rejections[%d]" % i
        _exact(rej, REJECTION_KEYS, what)
        for key in ("time", "symbol", "code", "reason"):
            _text(rej[key], "%s %s" % (what, key))
        if rej["side"] is not None:
            _text(rej["side"], "%s side" % what, 16)
    for i, lot in enumerate(state["lots"]):
        what = "lot #%d" % (i + 1)
        _exact(lot, LOT_KEYS, what)
        _text(lot["id"], what + " id", 16)
        _text(lot["trade_id"], what + " trade_id", 16)
        _symbol(lot["symbol"], what + " symbol")
        if lot["product"] not in PRODUCTS:
            _bad("%s has an unknown product" % what)
        _int(lot["qty_orig"], what + " qty_orig", 1)
        _int(lot["qty_open"], what + " qty_open", 0)
        _amount(lot["buy_price"], what + " buy_price", positive=True)
        _moment(lot["buy_time"], what + " buy_time")
        _amount(lot["buy_charges"], what + " buy_charges")
        _amount(lot["buy_charges_open"], what + " buy_charges_open")
    for i, t in enumerate(state["trades"]):
        what = "trade #%d" % (i + 1)
        _exact(t, TRADE_KEYS, what)
        _text(t["id"], what + " id", 16)
        _int(t["seq"], what + " seq", 1)
        _moment(t["time"], what + " time")
        _symbol(t["symbol"], what + " symbol")
        if t["side"] not in (BUY, SELL):
            _bad("%s has an unknown side" % what)
        if t["product"] not in PRODUCTS:
            _bad("%s has an unknown product" % what)
        _int(t["qty"], what + " qty", 1)
        for key in ("price", "turnover", "charges_total", "cash_after"):
            _amount(t[key], "%s %s" % (what, key), positive=(key == "price"))
        _exact(t["charges"], frozenset(COMPONENTS), what + " charges")
        for name in COMPONENTS:
            if _amount(t["charges"][name], "%s charges.%s" % (what, name)) < 0:
                _bad("%s charges.%s is negative" % (what, name))
        if t["side"] == BUY:
            if t["realised_pnl"] is not None:
                _bad("%s is a buy but has a realised P&L" % what)
        else:
            _amount(t["realised_pnl"], what + " realised_pnl")
        if t["lot_id"] is not None:
            _text(t["lot_id"], what + " lot_id", 16)
        if not isinstance(t["lots_used"], list):
            _bad("%s lots_used must be a list" % what)
        for j, used in enumerate(t["lots_used"]):
            _exact(used, USED_KEYS, "%s lots_used[%d]" % (what, j))
            _text(used["lot_id"], "%s lots_used[%d] lot_id" % (what, j), 16)
            _int(used["qty"], "%s lots_used[%d] qty" % (what, j), 1)
            _amount(used["buy_price"], "%s lots_used[%d] buy_price" % (what, j), positive=True)
        _bool(t["squareoff"], what + " squareoff")
        _plan_values(t["plan"], what + " plan")
        _bool(t["charges_verified"], what + " charges_verified")
        _text(t["note"], what + " note", max_note)
        if not isinstance(t["warnings"], list):
            _bad("%s warnings must be a list" % what)
        for j, w in enumerate(t["warnings"]):
            _text(w, "%s warnings[%d]" % (what, j))
    if not legacy:
        block = state["integrity"]
        _exact(block, frozenset(["version", "ungated_trades"]), "the integrity block")
        if type(block["version"]) is not int or block["version"] != INTEGRITY_VERSION:
            _bad("unsupported integrity version %r" % (block["version"],))
        if not isinstance(block["ungated_trades"], list):
            _bad("integrity.ungated_trades must be a list")
        ids = [t["id"] for t in state["trades"]]
        seen = set()
        for tid in block["ungated_trades"]:
            _text(tid, "an ungated trade id", 16)
            if tid not in ids or tid in seen:
                _bad("integrity.ungated_trades names %r, which is not a unique recorded trade" % tid)
            seen.add(tid)
        if block["ungated_trades"] != [i for i in ids if i in seen]:
            _bad("integrity.ungated_trades is not in trade order")
        if "journal" in state:
            j = state["journal"]
            _exact(j, JOURNAL_KEYS, "the journal block")
            if type(j["version"]) is not int or j["version"] != JOURNAL_BLOCK_VERSION:
                _bad("unsupported journal block version %r" % (j["version"],))
            for key in ("generation", "events"):
                if type(j[key]) is not int or j[key] < 0:
                    _bad("journal.%s must be a whole number of at least 0" % key)
            if not is_hash(j["head"]):
                _bad("journal.head must be a SHA-256 hash (64 lowercase hex characters)")
            if (j["generation"] == 0) != (j["events"] == 0) or (j["generation"] == 0) != (j["head"] == ZERO_HASH):
                _bad("the journal block is internally inconsistent (generation, events and head)")
            if j["events"] < 3 * j["generation"]:
                _bad("the journal block claims fewer lines than its transactions need")


def check_replay(state, legacy):
    """Replay the history and compare everything derivable with the file."""
    try:
        _check_replay(state, legacy)
    except LedgerIntegrityError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError, IndexError, ArithmeticError) as exc:
        raise LedgerIntegrityError("ledger integrity: the history cannot be replayed (%s: %s)"
                                   % (type(exc).__name__, exc))


def replay(state, legacy):
    """The derived fields (lots, DP days, counters, cash, charges, realised P&L) from the trades alone."""
    try:
        return _replay(state, legacy)
    except LedgerIntegrityError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError, IndexError, ArithmeticError) as exc:
        raise LedgerIntegrityError("ledger integrity: the history cannot be replayed (%s: %s)"
                                   % (type(exc).__name__, exc))


def _check_replay(state, legacy):
    d = _replay(state, legacy)
    if state["lots"] != d["lots"]:
        _bad("the open lots do not match the trade history")
    if state["dp_charged"] != d["dp_charged"]:
        _bad("the DP-charge days do not match the trade history")
    if state["counters"] != d["counters"]:
        _bad("the id counters do not match the trade history (the next trade would reuse an id)")
    if d["cash"] != state["cash"] or d["charges_paid"] != state["charges_paid"] \
            or d["realised_pnl"] != state["realised_pnl"]:
        _bad("cash, charges or realised P&L do not match the trade history")


def _replay(state, legacy):
    ungated = set() if legacy else set(state["integrity"]["ungated_trades"])
    created = _moment(state["created_at"], "created_at")
    cash, charges_sum, realised_sum = state["starting_cash"], _ZERO, _ZERO
    lots, dp_days, last_time = [], [], created
    for i, t in enumerate(state["trades"]):
        n = i + 1
        what = "trade %s" % t["id"]
        if t["id"] != "T%04d" % n or t["seq"] != n:
            _bad("trade #%d has id %s and seq %s: ids must run T0001, T0002, ... with no gaps, repeats or reordering"
                 % (n, t["id"], t["seq"]))
        when = _moment(t["time"], what + " time")
        if when < last_time:
            _bad("%s is dated %s, before %s: trade times may never go backwards (and never before the ledger was "
                 "created)" % (what, t["time"], last_time.isoformat()))
        last_time = when
        qty, price, charges_total = t["qty"], t["price"], t["charges_total"]
        if t["turnover"] != price * qty:
            _bad("%s: turnover is not price x quantity" % what)
        if sum((t["charges"][c] for c in COMPONENTS), _ZERO) != charges_total:
            _bad("%s: charges do not add up" % what)
        gated = t["id"] not in ungated
        if t["side"] == BUY:
            cash -= t["turnover"] + charges_total
            lot_id = "L%04d" % (len(lots) + 1)
            if t["lot_id"] != lot_id or t["lots_used"] or t["squareoff"]:
                _bad("%s: a buy must open lot %s and use no lots" % (what, lot_id))
            lots.append({"id": lot_id, "symbol": t["symbol"], "product": t["product"], "qty_orig": qty,
                         "qty_open": qty, "buy_price": price, "buy_time": t["time"], "buy_charges": charges_total,
                         "buy_charges_open": charges_total, "trade_id": t["id"]})
            _check_plan(t, gated, legacy, what)
        else:
            if t["lot_id"] is not None or t["plan"] is not None:
                _bad("%s: a sell has no lot of its own and no plan" % what)
            if t["squareoff"] and t["product"] != INTRADAY:
                _bad("%s: only INTRADAY positions are squared off" % what)
            dp = t["charges"]["dp"]
            if dp > 0:
                key = "%s|%s" % (when.date().isoformat(), t["symbol"])
                if t["product"] != DELIVERY or key in dp_days:
                    _bad("%s: a DP charge on a trade that cannot carry one" % what)
                dp_days.append(key)
            take, remaining = [], qty
            for lot in lots:
                if remaining and lot["symbol"] == t["symbol"] and lot["product"] == t["product"] and lot["qty_open"] > 0:
                    use = min(remaining, lot["qty_open"])
                    take.append((lot, use))
                    remaining -= use
            if remaining:
                _bad("%s sells more than was held (no short selling exists here)" % what)
            expected_used = [{"lot_id": lot["id"], "qty": use, "buy_price": lot["buy_price"]} for lot, use in take]
            if t["lots_used"] != expected_used:
                _bad("%s: the lots it used are not the first-in-first-out lots" % what)
            shares = apportion(charges_total, [use for _, use in take])
            realised = _ZERO
            for (lot, use), sell_share in zip(take, shares):
                buy_part = lot["buy_charges_open"] if use == lot["qty_open"] \
                    else paise(lot["buy_charges_open"] * use / lot["qty_open"])
                realised += (price - lot["buy_price"]) * use - buy_part - sell_share
                lot["qty_open"] -= use
                lot["buy_charges_open"] -= buy_part
            if t["realised_pnl"] != realised:
                _bad("%s: realised P&L %s does not match the history (expected %s)" % (what, t["realised_pnl"], realised))
            cash += t["turnover"] - charges_total
            realised_sum += realised
        charges_sum += charges_total
        if t["cash_after"] != cash:
            _bad("%s: cash after the trade should be %s but the file says %s" % (what, cash, t["cash_after"]))
    return {"lots": lots, "dp_charged": dp_days, "counters": {"trade": len(state["trades"]), "lot": len(lots)},
            "cash": cash, "charges_paid": charges_sum, "realised_pnl": realised_sum}


def _check_plan(t, gated, legacy, what):
    plan = t["plan"]
    if legacy or not gated:
        return                                    # ungated entries carry whatever the caller declared
    needed = ("stop", "target", "fingerprint")
    if plan is None or any(not plan.get(k) for k in needed):
        _bad("%s was recorded through the risk gate but has no stop, target and fingerprint" % what)
    order = {"created_at": t["time"], "symbol": t["symbol"], "side": BUY, "product": t["product"], "qty": t["qty"],
             "limit_price": t["price"], "stop": plan["stop"], "target": plan["target"]}
    if fingerprint(order) != plan["fingerprint"]:
        _bad("%s: the recorded stop, target or order details do not match the proposal fingerprint (edited?)" % what)


# ---- snapshot <-> journal -------------------------------------------------------------------

def history_of(events, max_rejections):
    """What the committed journal lines say, as plain data (trades still as journaled text)."""
    genesis, trades, ungated, rejections = None, [], [], []
    for ev in events:
        kind, data = ev["kind"], ev["data"]
        if kind in ("genesis", "migration"):
            genesis = data
        elif kind == "trade":
            trades.append(data["trade"])
            if not data["gated"]:
                ungated.append(data["trade"].get("id"))
        elif kind == "rejection":
            rejections.append(data["rejection"])
    if genesis is None:
        raise JournalMismatchError("the journal has no genesis event")
    return {"genesis": genesis, "trades": trades, "ungated": ungated, "rejections": rejections[-max_rejections:]}


def reconcile(state, history):
    """The snapshot must be exactly what the journal's committed history produces (the derived fields are then
    pinned by the Phase A replay). `history` has trades and the genesis amounts already decoded to Decimals."""
    g = history["genesis"]
    problems = []
    if state["created_at"] != g["created_at"] or state["starting_cash"] != g["starting_cash"]:
        problems.append("the ledger's start (date or starting cash) differs from the journal's genesis")
    if state["trades"] != history["trades"]:
        problems.append("the trades differ from the journal's trades")
    if state["integrity"]["ungated_trades"] != history["ungated"]:
        problems.append("the gated/ungated provenance differs from the journal")
    if state["rejections"] != history["rejections"]:
        problems.append("the refusal log differs from the journal's")
    if problems:
        raise JournalMismatchError("the snapshot does not match the journal (%s): the files were edited or "
                                   "restored from different times. Nothing was changed." % "; ".join(problems))


def rebuild_state(history, journal_block, schema, version=INTEGRITY_VERSION):
    """The full snapshot state the journal's committed history implies (used by roll-forward and migration)."""
    g = history["genesis"]
    state = {"schema": schema, "paper": True, "currency": "INR", "created_at": g["created_at"],
             "starting_cash": g["starting_cash"], "cash": g["starting_cash"], "charges_paid": _ZERO,
             "realised_pnl": _ZERO, "lots": [], "trades": history["trades"], "rejections": history["rejections"],
             "dp_charged": [], "counters": {"trade": 0, "lot": 0},
             "integrity": {"version": version, "ungated_trades": list(history["ungated"])},
             "journal": dict(journal_block)}
    state.update(replay(state, False))
    return state
