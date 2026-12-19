#!/usr/bin/env python3
"""Paper-only setup scanner for the 30-minute workflow. Standard library only.

Input: Alpaca get_stock_bars output saved to a JSON file (5Min bars, 20 symbols).
Does: finds breakout setups on the latest completed bar, sizes them to the
saved rules (trader/config.json), drops duplicates, writes PROPOSED orders to
trader/orders.json and appends every decision to trader/state/log.jsonl.
Never talks to a broker and never places an order.

    python3 paper_loop.py --bars <saved_bars.json>
    python3 paper_loop.py --bars <saved_bars.json> --now "2026-12-14 10:15"
"""
import argparse, datetime as dt, json, math, os, sys
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
ROOT = os.environ.get("TRADER_ROOT") or os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
LOOKBACK = 12        # 12 x 5 min = 1 hour of prior bars
VOL_MULT = 1.5       # signal bar volume must beat 1.5x the lookback average
STOP_BARS = 3        # stop = lowest low of the last 3 bars
TARGET_R = 2.0       # target = 2R
KEEP_BARS = 40       # newest bars kept per symbol (setup needs about 13)
FIELDS = ("t", "o", "h", "l", "c", "v")
UNIVERSE = ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AMD", "AVGO", "NFLX",
            "JPM", "BAC", "WMT", "KO", "PEP", "XOM", "CVX", "DIS", "INTC", "ORCL"]


def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path) as f:
        return json.load(f)


def parse_bars(path):
    """Accepts the saved Alpaca tool output ({"data": {"bars": {SYM: [...]}}}) or a bare {SYM: [...]}."""
    raw = load_json(path, None)
    if raw is None:
        sys.exit("bars file not found: %s" % path)
    bars = raw.get("data", {}).get("bars", raw)
    out = {}
    for sym, rows in bars.items():
        if not isinstance(rows, list):
            rows = []
        good = [b for b in rows if isinstance(b, dict) and all(k in b for k in FIELDS)
                and all(b[k] is not None for k in FIELDS)]
        # keep only the newest bars the setup needs; the rest is never read
        out[sym] = sorted(good, key=lambda b: b["t"])[-KEEP_BARS:]
    return out


def setup_for(sym, rows):
    """Long breakout on the latest bar. Returns dict or None with a reason."""
    if len(rows) < LOOKBACK + 1:
        return None, "not enough bars"
    last = rows[-1]
    prior = rows[-(LOOKBACK + 1):-1]
    hi = max(b["h"] for b in prior)
    avg_v = sum(b["v"] for b in prior) / len(prior)
    if not last["c"] > hi:
        return None, "no close above 1h high %.2f" % hi
    if avg_v <= 0 or last["v"] < VOL_MULT * avg_v:
        return None, "volume under %.1fx average" % VOL_MULT
    entry = last["c"]
    stop = min(b["l"] for b in rows[-STOP_BARS:])
    risk = round(entry - stop, 2)
    if risk <= 0:
        return None, "no room for a stop"
    return {"symbol": sym, "bar_time": last["t"], "entry": round(entry, 2),
            "stop": round(stop, 2), "target": round(entry + TARGET_R * risk, 2),
            "risk_per_share": risk, "setup": "bo1h"}, None


def size(setup, cfg, cash_used):
    max_loss = float(cfg["max_loss_per_trade_usd"])
    cash_left = float(cfg["budget"]) - cash_used
    cap = min(float(cfg["max_order_usd"]), cash_left)
    qty = math.floor(max_loss / setup["risk_per_share"])
    if qty < 1:
        return 0, "risk per share %.2f is over the $%.2f max loss" % (setup["risk_per_share"], max_loss)
    if qty * setup["entry"] > cap:
        qty = math.floor(cap / setup["entry"])
    if qty < 1:
        return 0, "one share costs %.2f, over the cash cap %.2f" % (setup["entry"], cap)
    return qty, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bars", required=True, action="append",
                    help="saved bars file; repeat for each batch (all batches are merged)")
    ap.add_argument("--now", default=None, help="pretend New York time, e.g. 2026-12-14 10:15")
    args = ap.parse_args()
    args.bars = [os.path.abspath(b) for b in args.bars]
    os.chdir(ROOT)  # trader/ paths are relative to the project root

    now = dt.datetime.strptime(args.now, "%Y-%m-%d %H:%M").replace(tzinfo=NY) if args.now \
        else dt.datetime.now(NY)
    cfg = load_json("trader/config.json", None)
    if cfg is None:
        sys.exit("missing trader/config.json (saved rules)")
    if cfg.get("paper") is not True or cfg.get("broker") != "alpaca":
        sys.exit("refusing: config must be paper=true, broker=alpaca")
    if cfg.get("allow_margin") or cfg.get("allow_short") or cfg.get("allow_options"):
        sys.exit("refusing: margin, shorts and options must stay off")

    hhmm = now.strftime("%H:%M")
    if now.weekday() >= 5 or not ("09:30" <= hhmm < cfg["no_entries_after"]):
        print(json.dumps({"status": "outside_entry_window", "now": now.isoformat()}))
        return

    today = now.strftime("%Y-%m-%d")
    log_path = "trader/state/log.jsonl"
    seen_path = "trader/state/seen.json"
    seen = load_json(seen_path, {})
    log_rows = [json.loads(l) for l in open(log_path)] if os.path.exists(log_path) else []
    today_rows = [r for r in log_rows if r.get("date") == today and r.get("decision") == "proposed"]
    trades_today = len(today_rows)
    risk_today = sum(r["max_loss"] for r in today_rows)
    cash_used = sum(r["qty"] * r["entry"] for r in today_rows)

    bars = {}
    for path in args.bars:
        bars.update(parse_bars(path))  # each batch file adds its symbols
    orders, decisions = [], []
    for sym in UNIVERSE:
        rows = bars.get(sym, [])
        if not rows:
            decisions.append({"symbol": sym, "decision": "skip", "reason": "no bars"})
            continue
        setup, reason = setup_for(sym, rows)
        if setup is None:
            decisions.append({"symbol": sym, "decision": "skip", "reason": reason})
            continue
        key = "%s|%s|%s" % (sym, today, setup["bar_time"])
        if key in seen:
            decisions.append({"symbol": sym, "decision": "duplicate", "reason": "already handled " + key})
            continue
        qty, why = size(setup, cfg, cash_used)
        max_loss = round(qty * setup["risk_per_share"], 2)
        if qty == 0:
            decisions.append({"symbol": sym, "decision": "skip", "reason": why})
        elif trades_today + len(orders) >= cfg["max_trades_per_day"]:
            decisions.append({"symbol": sym, "decision": "blocked", "reason": "max trades per day"})
        elif risk_today + sum(o["plan"]["max_loss"] for o in orders) + max_loss > float(cfg["max_daily_loss_usd"]):
            decisions.append({"symbol": sym, "decision": "blocked", "reason": "daily loss limit"})
        else:
            cash_used += qty * setup["entry"]
            o = {"symbol": sym, "side": "buy", "qty": str(qty), "type": "market", "time_in_force": "day",
                 "order_class": "bracket",
                 "take_profit_limit_price": "%.2f" % setup["target"],
                 "stop_loss_stop_price": "%.2f" % setup["stop"],
                 "why": "%s: %d sh, max loss $%.2f" % (setup["setup"], qty, max_loss),
                 "plan": {"entry": setup["entry"], "stop": setup["stop"], "target": setup["target"],
                          "risk_per_share": setup["risk_per_share"], "max_loss": max_loss,
                          "setup": setup["setup"], "bar_time": setup["bar_time"], "flat_by": cfg["flat_by"]}}
            orders.append(o)
            decisions.append({"symbol": sym, "decision": "proposed", "qty": qty, "entry": setup["entry"],
                              "max_loss": max_loss, "reason": ""})
        seen[key] = decisions[-1]["decision"]

    os.makedirs("trader/state", exist_ok=True)
    with open(seen_path, "w") as f:
        json.dump(seen, f, indent=1)
    with open(log_path, "a") as f:
        for d in decisions:
            if d["decision"] != "skip":
                f.write(json.dumps(dict(d, date=today, at=now.isoformat())) + "\n")
    if orders:
        with open("trader/orders.json", "w") as f:
            json.dump({"created_by": "paper_loop", "created_at": now.isoformat(), "status": "proposed",
                       "paper": True, "note": "Proposals only. Run trader-risk, then approve each order.",
                       "orders": orders}, f, indent=2)
    print(json.dumps({"status": "ok", "result": "proposals" if orders else "no_qualifying_setups",
                      "now": now.isoformat(), "proposed": len(orders),
                      "decisions": decisions}, indent=1))


if __name__ == "__main__":
    main()
