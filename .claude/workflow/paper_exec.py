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


def check_order(o, cfg, state, approvals):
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
    if cid not in approvals:
        why.append("no approval recorded for this order (trader/state/approvals.json)")
    return why


def build_request(o):
    """The exact arguments for an Alpaca bracket order. Built, not sent."""
    return {"symbol": o["symbol"], "side": "buy", "qty": str(int(o["qty"])), "type": "market",
            "time_in_force": "day", "order_class": "bracket",
            "take_profit": {"limit_price": o["take_profit_limit_price"]},
            "stop_loss": {"stop_price": o["stop_loss_stop_price"]},
            "client_order_id": client_id(o)}


def run_check(send=None):
    cfg = load(P("config.json"), None)
    orders = load(P("orders.json"), {"orders": []})["orders"]
    state = load(P("state", "broker.json"), {"positions": [], "sent": {}, "realized_pnl_today": 0.0})
    approvals = load(P("state", "approvals.json"), {})
    results = []
    for o in orders:
        why = check_order(o, cfg, state, approvals)
        cid = client_id(o)
        if not why and send is not None:
            fill = send(build_request(o))
            state["sent"][cid] = fill
            state["positions"].append({"symbol": o["symbol"], "exposure": int(o["qty"]) * o["plan"]["entry"],
                                       "max_loss": round(int(o["qty"]) * o["plan"]["risk_per_share"], 2)})
            why = []
        results.append({"symbol": o["symbol"], "client_order_id": cid, "blocked": why,
                        "request": build_request(o) if not why else None})
    if send is not None:
        save(P("state", "broker.json"), state)
    return results


def daily_report(fills, day):
    """fills: list of {date, symbol, pnl}. Returns the day's P&L summary."""
    today = [f for f in fills if f["date"] == day]
    pnl = round(sum(f["pnl"] for f in today), 2)
    wins = sum(1 for f in today if f["pnl"] > 0)
    return {"date": day, "trades": len(today), "wins": wins, "losses": len(today) - wins, "pnl": pnl}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["check", "requests", "report", "halt", "resume"])
    a = ap.parse_args()
    if a.cmd == "halt":
        os.makedirs(P("state"), exist_ok=True)
        open(P("state", "HALT"), "w").close()
        print("halted: nothing new will be sent")
    elif a.cmd == "resume":
        if os.path.exists(P("state", "HALT")):
            os.remove(P("state", "HALT"))
        print("resumed")
    elif a.cmd == "requests":
        # lists only orders that passed every check; sends nothing
        print(json.dumps([r["request"] for r in run_check(send=None) if not r["blocked"]], indent=1))
    elif a.cmd == "check":
        print(json.dumps(run_check(send=None), indent=1))  # no broker is passed: checks only
    else:
        fills = load(P("state", "fills.json"), [])
        day = dt.datetime.now().strftime("%Y-%m-%d")
        print(json.dumps(daily_report(fills, day), indent=1))


if __name__ == "__main__":
    main()
