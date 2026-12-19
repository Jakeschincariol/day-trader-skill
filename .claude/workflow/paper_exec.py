#!/usr/bin/env python3
"""Paper-only order execution with hard limits. Standard library only.

Flow: proposal (trader/orders.json) -> checks here -> user approval recorded
in trader/state/approvals.json -> broker request built -> sent by the injected
broker client (this file never imports or calls a broker itself).

Emergency stop: create trader/state/HALT (or run `halt`). While it exists,
nothing new is sent. Exits are never blocked by limits, only by HALT.

    python3 paper_exec.py check             # validate proposals, send nothing
    python3 paper_exec.py report            # daily P&L from the fill log
    python3 paper_exec.py halt | resume
"""
import argparse, datetime as dt, hashlib, json, math, os, sys

ROOT = os.environ.get("TRADER_ROOT") or os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
P = lambda *a: os.path.join(ROOT, "trader", *a)


def load(path, default):
    if not os.path.exists(path):
        return default
    with open(path) as f:
        return json.load(f)


def save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(obj, f, indent=2)


def client_id(o):
    """Same proposal always yields the same id, so a resend cannot double-fill."""
    raw = "|".join(str(o[k]) for k in ("symbol", "side", "qty", "stop_loss_stop_price", "take_profit_limit_price"))
    raw += "|" + str(o.get("plan", {}).get("bar_time", ""))
    return "pp-" + hashlib.sha256(raw.encode()).hexdigest()[:16]


def halted():
    return os.path.exists(P("state", "HALT"))


def standing_auth(cfg, today):
    """Standing paper authorization, if granted, unexpired and no wider than the saved rules.
    Returns (auth dict or None, reason)."""
    auth = load(P("state", "standing.json"), None)
    if not auth or auth.get("authorized") is not True:
        return None, "no standing authorization"
    if auth.get("paper") is not True or cfg.get("paper") is not True:
        return None, "standing authorization is paper-only"
    if str(auth.get("expires", "")) < today:
        return None, "standing authorization expired %s" % auth.get("expires")
    limits = {"max_total_exposure_usd": "budget", "max_loss_per_trade_usd": "max_loss_per_trade_usd",
              "max_daily_loss_usd": "max_daily_loss_usd"}
    for auth_key, cfg_key in limits.items():
        if float(auth.get(auth_key, 0)) > float(cfg.get(cfg_key, 0)) + 1e-9:
            return None, "standing %s is wider than the saved rules" % auth_key
    return auth, None


def check_order(o, cfg, state, approvals, standing=None):
    """Return a list of reasons it is blocked. Empty list means it may be sent."""
    why = []
    if halted():
        why.append("emergency stop is on (trader/state/HALT)")
    if o.get("side") != "buy":
        why.append("only long entries; shorts are off")
    if cfg.get("allow_margin") or cfg.get("allow_short") or cfg.get("allow_options"):
        why.append("config allows margin, shorts or options; they must stay off")
    try:
        qty = int(o["qty"])
        entry = float(o["plan"]["entry"])
        stop = float(o["stop_loss_stop_price"])
        target = float(o["take_profit_limit_price"])
    except (KeyError, TypeError, ValueError):
        return why + ["missing or non-numeric qty, entry, stop or target"]
    if qty < 1:
        why.append("qty must be at least 1 whole share")
    if not stop < entry < target:
        why.append("bracket must be stop < entry < target (got stop %.2f, entry %.2f, target %.2f)" % (stop, entry, target))
    risk_ps = entry - stop
    max_loss = round(qty * risk_ps, 2)
    if max_loss > float(cfg["max_loss_per_trade_usd"]):
        why.append("loss at stop $%.2f is over the $%s per-trade limit" % (max_loss, cfg["max_loss_per_trade_usd"]))
    exposure = sum(p["exposure"] for p in state["positions"]) + qty * entry
    if exposure > float(cfg["budget"]) + 1e-9:
        why.append("total exposure $%.2f is over the $%s limit" % (exposure, cfg["budget"]))
    risk_open = sum(p["max_loss"] for p in state["positions"])
    if state["realized_pnl_today"] <= -float(cfg["max_daily_loss_usd"]):
        why.append("daily loss limit already reached")
    elif risk_open + max_loss > float(cfg["max_daily_loss_usd"]) + 1e-9:
        why.append("open risk plus this order $%.2f is over the $%s daily loss limit"
                   % (risk_open + max_loss, cfg["max_daily_loss_usd"]))
    cid = client_id(o)
    if cid in state["sent"]:
        why.append("duplicate: already sent as %s" % cid)
    if cid not in approvals and standing is None:
        why.append("no approval recorded and no standing authorization")
    return why


def build_request(o):
    """The exact arguments for an Alpaca bracket order. Built, not sent."""
    # Flat fields, matching the place_stock_order tool's schema.
    return {"symbol": o["symbol"], "side": "buy", "qty": str(int(o["qty"])), "type": "market",
            "time_in_force": "day", "order_class": "bracket",
            "take_profit_limit_price": o["take_profit_limit_price"],
            "stop_loss_stop_price": o["stop_loss_stop_price"],
            "client_order_id": client_id(o)}


def add_position(state, o, fill):
    """Reserve exposure from what actually filled, at the fill price. A rejected or unfilled
    order reserves nothing. A partial fill counts only the filled quantity."""
    status = str((fill or {}).get("status", ""))
    filled = float((fill or {}).get("filled_qty") or 0)
    if status not in ("filled", "partially_filled") or filled <= 0:
        return None
    price = float((fill or {}).get("filled_avg_price") or o["plan"]["entry"])
    pos = {"symbol": o["symbol"], "qty": filled, "exposure": round(filled * price, 2),
           "max_loss": round(filled * o["plan"]["risk_per_share"], 2)}
    state["positions"].append(pos)
    return pos


def broker_positions(raw):
    """Accepts the saved get_all_positions output, with or without its data/result wrapper."""
    if isinstance(raw, dict) and "__unreadable__" in raw:
        raise ValueError(raw["__unreadable__"])
    rows = raw.get("data", {}).get("result", raw) if isinstance(raw, dict) else raw
    if isinstance(rows, dict):
        rows = rows.get("result", [])
    if not isinstance(rows, list):
        raise ValueError("positions output is not a list")
    out = {}
    for r in rows:
        out[r["symbol"]] = out.get(r["symbol"], 0.0) + float(r["qty"])
    return out


def reconcile(raw, today):
    """Compare broker positions with local state. Any mismatch or unreadable input halts trading
    until a person runs `resume`. A passing reconcile is recorded for today only."""
    try:
        broker = broker_positions(raw)
    except (KeyError, TypeError, ValueError) as e:
        os.makedirs(P("state"), exist_ok=True)
        open(P("state", "HALT"), "w").close()
        return {"ok": False, "reason": "broker state unreadable: %s" % e}
    state = load(P("state", "broker.json"), {"positions": [], "sent": {}, "realized_pnl_today": 0.0})
    local = {}
    for p in state["positions"]:
        if "qty" not in p:
            local = None
            break
        local[p["symbol"]] = local.get(p["symbol"], 0.0) + float(p["qty"])
    if local is None or any(abs(broker.get(k, 0) - local.get(k, 0)) > 1e-9 for k in set(broker) | set(local)):
        os.makedirs(P("state"), exist_ok=True)
        open(P("state", "HALT"), "w").close()
        return {"ok": False, "reason": "broker and local positions differ", "broker": broker, "local": local}
    save(P("state", "reconciled.json"), {"date": today, "ok": True, "positions": broker})
    return {"ok": True, "positions": broker}


def reconcile_all(raw_positions, raw_orders, today):
    """Positions AND open orders must reconcile before any send. Either failing halts."""
    open_problems = open_orders_check(raw_orders)
    if open_problems:
        os.makedirs(P("state"), exist_ok=True)
        open(P("state", "HALT"), "w").close()
        if os.path.exists(P("state", "reconciled.json")):
            os.remove(P("state", "reconciled.json"))
        return {"ok": False, "reason": "pending broker orders", "open_orders": open_problems}
    return reconcile(raw_positions, today)


def open_orders_check(raw):
    """Open broker orders must be none before new ones are sent. Unreadable output halts."""
    if isinstance(raw, dict) and "__unreadable__" in raw:
        return ["open orders unreadable: %s" % raw["__unreadable__"]]
    rows = raw.get("data", {}).get("result", raw) if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        return ["open orders output is not a list"]
    return ["open order %s %s" % (r.get("symbol"), r.get("id", "?")) for r in rows] if rows else []


def is_reconciled(today):
    rec = load(P("state", "reconciled.json"), None)
    return bool(rec and rec.get("ok") is True and rec.get("date") == today)


def run_check(send=None, today=None):
    """Check every proposal. With send=None nothing is sent. With a broker function,
    each order that passes is sent once, and each send is logged."""
    cfg = load(P("config.json"), None)
    orders = load(P("orders.json"), {"orders": []})["orders"]
    state = load(P("state", "broker.json"), {"positions": [], "sent": {}, "realized_pnl_today": 0.0})
    approvals = load(P("state", "approvals.json"), {})
    today = today or dt.datetime.now().strftime("%Y-%m-%d")
    standing, standing_reason = standing_auth(cfg, today)
    results = []
    for o in orders:
        why = check_order(o, cfg, state, approvals, standing)
        cid = client_id(o)
        if not why and send is not None:
            fill = send(build_request(o))
            state["sent"][cid] = fill
            add_position(state, o, fill)
            log_path = P("state", "exec_log.jsonl")
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            with open(log_path, "a") as f:
                f.write(json.dumps({"at": dt.datetime.now().isoformat(), "client_order_id": cid,
                                    "symbol": o["symbol"], "qty": int(o["qty"]), "fill": fill,
                                    "auth": "standing" if cid not in approvals else "approval"}) + "\n")
            why = []
        results.append({"symbol": o["symbol"], "client_order_id": cid, "blocked": why,
                        "authorization": "standing" if standing else standing_reason,
                        "request": build_request(o) if not why else None})
    if send is not None:
        save(P("state", "broker.json"), state)
    return results


def record_fill(cid, fill):
    """Record a broker result for an order that was already placed. Refuses a second record."""
    state = load(P("state", "broker.json"), {"positions": [], "sent": {}, "realized_pnl_today": 0.0})
    if cid in state["sent"]:
        return {"recorded": False, "reason": "already recorded: %s" % cid}
    orders = load(P("orders.json"), {"orders": []})["orders"]
    o = next((x for x in orders if client_id(x) == cid), None)
    if o is None:
        return {"recorded": False, "reason": "no proposal matches %s" % cid}
    state["sent"][cid] = fill
    add_position(state, o, fill)
    save(P("state", "broker.json"), state)
    log_path = P("state", "exec_log.jsonl")
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    with open(log_path, "a") as f:
        f.write(json.dumps({"at": dt.datetime.now().isoformat(), "client_order_id": cid,
                            "symbol": o["symbol"], "qty": int(o["qty"]), "fill": fill,
                            "auth": "standing"}) + "\n")
    return {"recorded": True, "client_order_id": cid}


def day_summary(day):
    """Orders sent and P&L for one day, from the exec log and fill log."""
    log_path = P("state", "exec_log.jsonl")
    sent = []
    if os.path.exists(log_path):
        with open(log_path) as f:
            sent = [json.loads(l) for l in f if l.strip()]
    today_sent = [r for r in sent if r["at"][:10] == day]
    fills = load(P("state", "fills.json"), [])
    rep = daily_report(fills, day)
    rep["orders_sent"] = len(today_sent)
    rep["symbols"] = sorted({r["symbol"] for r in today_sent})
    rep["halted"] = halted()
    return rep


def grant_standing(days):
    """Record standing paper authorization, bounded by the saved rules and an expiry date."""
    cfg = load(P("config.json"), None)
    if cfg is None or cfg.get("paper") is not True or cfg.get("broker") != "alpaca":
        sys.exit("refusing: config must be paper=true, broker=alpaca")
    expires = (dt.date.today() + dt.timedelta(days=days)).isoformat()
    save(P("state", "standing.json"), {
        "authorized": True, "paper": True, "scope": "unattended paper orders only, bracket, long",
        "expires": expires, "max_total_exposure_usd": cfg["budget"],
        "max_loss_per_trade_usd": cfg["max_loss_per_trade_usd"],
        "max_daily_loss_usd": cfg["max_daily_loss_usd"],
        "granted_at": dt.datetime.now().isoformat()})
    return expires


def daily_report(fills, day):
    """fills: list of {date, symbol, pnl}. Returns the day's P&L summary."""
    today = [f for f in fills if f["date"] == day]
    pnl = round(sum(f["pnl"] for f in today), 2)
    wins = sum(1 for f in today if f["pnl"] > 0)
    return {"date": day, "trades": len(today), "wins": wins, "losses": len(today) - wins, "pnl": pnl}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["check", "report", "halt", "resume", "grant-standing", "revoke-standing",
                                    "requests", "record", "summary", "reconcile"])
    ap.add_argument("--positions", default=None, help="saved get_all_positions output for reconcile")
    ap.add_argument("--orders", default=None, help="saved get_orders (open) output for reconcile")
    ap.add_argument("--days", type=int, default=7, help="standing authorization length, max 30")
    ap.add_argument("--cid", default=None, help="client_order_id to record")
    ap.add_argument("--fill", default=None, help="JSON result returned by the broker for --cid")
    a = ap.parse_args()
    if a.cmd == "halt":
        os.makedirs(P("state"), exist_ok=True)
        open(P("state", "HALT"), "w").close()
        print("halted: nothing new will be sent")
    elif a.cmd == "resume":
        if os.path.exists(P("state", "HALT")):
            os.remove(P("state", "HALT"))
        print("resumed")
    elif a.cmd == "grant-standing":
        if not 1 <= a.days <= 30:
            sys.exit("days must be 1 to 30")
        print("standing paper authorization granted until %s" % grant_standing(a.days))
    elif a.cmd == "revoke-standing":
        if os.path.exists(P("state", "standing.json")):
            os.remove(P("state", "standing.json"))
        print("standing authorization revoked")
    elif a.cmd == "requests":
        # Only orders that pass every check, including standing authorization, come out here.
        today = dt.datetime.now().strftime("%Y-%m-%d")
        if not is_reconciled(today) or halted():
            sys.exit("refusing: broker state not reconciled today (run reconcile first) or halted")
        ready = [r["request"] for r in run_check(send=None) if not r["blocked"]]
        print(json.dumps(ready, indent=1))
    elif a.cmd == "reconcile":
        if not a.positions:
            sys.exit("reconcile needs --positions <saved get_all_positions output>")
        try:
            raw = load(a.positions, None)
        except (OSError, ValueError) as e:
            raw = {"__unreadable__": str(e)}
        try:
            orders = load(a.orders, None) if a.orders else {"__unreadable__": "no --orders file given"}
        except (OSError, ValueError) as e:
            orders = {"__unreadable__": str(e)}
        print(json.dumps(reconcile_all(raw if raw is not None else {"__unreadable__": "missing"}, orders,
                                       dt.datetime.now().strftime("%Y-%m-%d")), indent=1))
    elif a.cmd == "record":
        if not a.cid or not a.fill:
            sys.exit("record needs --cid and --fill")
        print(json.dumps(record_fill(a.cid, json.loads(a.fill)), indent=1))
    elif a.cmd == "summary":
        print(json.dumps(day_summary(dt.datetime.now().strftime("%Y-%m-%d")), indent=1))
    elif a.cmd == "check":
        print(json.dumps(run_check(send=None), indent=1))  # no broker is passed: checks only
    else:
        fills = load(P("state", "fills.json"), [])
        day = dt.datetime.now().strftime("%Y-%m-%d")
        print(json.dumps(daily_report(fills, day), indent=1))


if __name__ == "__main__":
    main()
