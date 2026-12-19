#!/usr/bin/env python3
"""Reproducible backtest of the paper_loop.py breakout rules (standard library only).

  build: python3 backtest.py build RAW_DIR FILE [FILE ...]
         Merges saved Alpaca get_stock_bars results (5Min, iex) into bars_5min.csv.gz.
  run:   python3 backtest.py run
         Prints the baseline and predefined variants for in-sample and out-of-sample
         windows, and writes results.json next to this file.

Costs: 5 bps adverse slippage on every fill; SEC fee 0.0000278 x sale value;
FINRA TAF 0.000166 x shares sold, capped at $8.30. Fills at the next bar's open.
Risk limits: $100 capital, $1 loss per trade at the stop, $2 planned loss per day,
3 trades per day, one position at a time, no leverage, no shorts.
"""
import csv
import gzip
import json
import math
import os
import sys
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
CSV_PATH = os.path.join(HERE, "bars_5min.csv.gz")
RESULTS_PATH = os.path.join(HERE, "results.json")
NY = ZoneInfo("America/New_York")
UNIVERSE = ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AMD", "AVGO", "NFLX",
            "JPM", "BAC", "WMT", "KO", "PEP", "XOM", "CVX", "DIS", "INTC", "ORCL"]

CAPITAL, MAX_LOSS, MAX_DAILY_LOSS, MAX_ORDER, MAX_TRADES_DAY = 100.0, 1.0, 2.0, 100.0, 3
SLIP, SEC_FEE, FINRA_TAF, FINRA_CAP = 0.0005, 0.0000278, 0.000166, 8.30
FLAT_AT = (15, 55)

# Baseline = the rules in paper_loop.py on main. Variants override keys.
BASELINE = {
    "lookback": 12, "vol_mult": 1.5, "stop_bars": 3, "target_r": 2.0,
    "entry_from": (9, 45), "entry_to": (15, 30),
    "min_stop_pct": 0.0,   # skip setups whose stop is closer than this fraction of entry
    "trend_sma": 0,        # >0: require signal close above the SMA of this many bars
    "time_stop_bars": 0,   # >0: exit at close after this many bars without a stop/target
}

# Predefined variants. Each changes one thing. Chosen from in-sample cause analysis only.
VARIANTS = {
    "baseline": {},
    "min_stop_0.3pct": {"min_stop_pct": 0.003},
    "trend_sma_20": {"trend_sma": 20},
    "time_stop_12": {"time_stop_bars": 12},
}
# Windows. In-sample is the 60 sessions the rules were first tested on; out-of-sample
# is the earlier, separate period, used once, after the variants were fixed.
IN_SAMPLE_DAYS, OUT_SAMPLE_DAYS = 60, None  # OUT_SAMPLE = all days before in-sample


def build(raw_dir, files):
    bars = defaultdict(dict)
    for name in files:
        with open(os.path.join(raw_dir, name)) as fh:
            text = fh.read()
        data = json.loads(text[text.find("{"):])["data"]["bars"]
        for sym, rows in data.items():
            if sym not in UNIVERSE:
                continue
            for b in rows:
                bars[sym][b["t"]] = b  # dedupe by bar start time
    with gzip.open(CSV_PATH, "wt", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["sym", "t", "o", "h", "l", "c", "v"])
        for sym in sorted(bars):
            for t in sorted(bars[sym]):
                b = bars[sym][t]
                w.writerow([sym, t, b["o"], b["h"], b["l"], b["c"], b["v"]])
    print(f"wrote {CSV_PATH} ({sum(len(v) for v in bars.values())} bars)")


def load():
    data = defaultdict(list)
    with gzip.open(CSV_PATH, "rt", newline="") as fh:
        for r in csv.DictReader(fh):
            ny = datetime.fromisoformat(r["t"].replace("Z", "+00:00")).astimezone(NY)
            data[r["sym"]].append({"t": ny, "o": float(r["o"]), "h": float(r["h"]),
                                   "l": float(r["l"]), "c": float(r["c"]), "v": float(r["v"])})
    for sym in data:
        data[sym].sort(key=lambda b: b["t"])
    return data


def sell_fees(qty, price):
    return SEC_FEE * qty * price + min(FINRA_TAF * qty, FINRA_CAP)


def simulate(data, days, cfg):
    idx = {s: {r["t"]: i for i, r in enumerate(data[s])} for s in data}
    events = sorted({r["t"] for s in data for r in data[s] if r["t"].date() in days})
    trades, equity, peak, max_dd = [], CAPITAL, CAPITAL, 0.0
    pos, pending = None, None
    day_state = defaultdict(lambda: {"n": 0, "risk": 0.0, "realized": 0.0})
    for T in events:
        day = T.date()
        ds = day_state[day]
        hm = (T.hour, T.minute)
        # 1) Fill a pending entry on the next bar of its symbol.
        if pending and pos is None:
            sym = pending["sym"]
            if T in idx[sym] and idx[sym][T] == pending["i"] + 1:
                row = data[sym][idx[sym][T]]
                raw = row["o"]
                fill = raw * (1 + SLIP)
                risk = fill - pending["stop"]
                if risk > 0 and fill <= MAX_ORDER:
                    qty = min(math.floor(MAX_LOSS / risk), math.floor(MAX_ORDER / fill))
                    max_loss = qty * risk
                    if qty >= 1 and ds["n"] < cfg_max_trades() and ds["risk"] + max_loss <= MAX_DAILY_LOSS + 1e-9:
                        pos = {"sym": sym, "raw": raw, "entry": fill, "stop": pending["stop"],
                               "target": fill + cfg["target_r"] * risk, "qty": qty, "day": day,
                               "bars": 0, "entry_t": T, "risk": risk}
                        ds["n"] += 1
                        ds["risk"] += max_loss
                pending = None
            elif T in idx[sym] and idx[sym][T] > pending["i"] + 1:
                pending = None  # bar gap: skip
        # 2) Manage the open position on its symbol's bars.
        if pos and T in idx[pos["sym"]]:
            r = data[pos["sym"]][idx[pos["sym"]][T]]
            pos["bars"] += 1
            exit_raw, why = None, None
            if hm >= FLAT_AT:
                exit_raw, why = r["c"], "flat"
            elif r["l"] <= pos["stop"]:
                exit_raw, why = min(pos["stop"], r["o"]), "stop"  # stop first if both hit
            elif r["h"] >= pos["target"]:
                exit_raw, why = pos["target"], "target"
            elif cfg["time_stop_bars"] and pos["bars"] >= cfg["time_stop_bars"]:
                exit_raw, why = r["c"], "time"
            if exit_raw is not None:
                exit_fill = exit_raw * (1 - SLIP) if why in ("flat", "stop", "time") else exit_raw
                gross = (exit_raw - pos["raw"]) * pos["qty"]
                slip_cost = (pos["entry"] - pos["raw"] + exit_raw - exit_fill) * pos["qty"]
                fees = sell_fees(pos["qty"], exit_fill)
                pnl = (exit_fill - pos["entry"]) * pos["qty"] - fees
                trades.append({"day": str(pos["day"]), "sym": pos["sym"], "why": why,
                               "entry_hour": pos["entry_t"].hour, "risk_pct": pos["risk"] / pos["entry"] * 100,
                               "gross": gross, "slip": slip_cost, "fees": fees, "pnl": pnl,
                               "qty": pos["qty"], "bars": pos["bars"]})
                ds["realized"] += pnl
                equity += pnl
                peak = max(peak, equity)
                max_dd = max(max_dd, peak - equity)
                pos = None
        # 3) New setup when flat, inside the entry window and inside daily limits.
        if pos is None and pending is None and cfg["entry_from"] <= hm < cfg["entry_to"]:
            if ds["n"] < cfg_max_trades() and ds["realized"] > -MAX_DAILY_LOSS:
                best = None
                for sym in data:
                    i = idx[sym].get(T)
                    if i is None or i < cfg["lookback"]:
                        continue
                    rows = data[sym]
                    lb = cfg["lookback"]
                    win = rows[i - lb:i + 1]
                    if any(b["t"].date() != day for b in win):
                        continue
                    last, prior = win[-1], win[:-1]
                    hi = max(b["h"] for b in prior)
                    avg_v = sum(b["v"] for b in prior) / len(prior)
                    if not last["c"] > hi or avg_v <= 0 or last["v"] < cfg["vol_mult"] * avg_v:
                        continue
                    stop = min(b["l"] for b in rows[i - cfg["stop_bars"] + 1:i + 1])
                    risk = last["c"] - stop
                    if risk <= 0 or risk / last["c"] < cfg["min_stop_pct"]:
                        continue
                    if cfg["trend_sma"]:
                        n = cfg["trend_sma"]
                        if i + 1 < n or any(b["t"].date() != day for b in rows[i - n + 1:i + 1]):
                            continue
                        sma = sum(b["c"] for b in rows[i - n + 1:i + 1]) / n
                        if last["c"] <= sma:
                            continue
                    score = last["v"] / avg_v
                    if best is None or score > best[0]:
                        best = (score, sym, i, stop)
                if best:
                    _, sym, i, stop = best
                    pending = {"sym": sym, "i": i, "stop": stop}
    n = len(trades)
    wins = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] <= 0]
    net = sum(t["pnl"] for t in trades)
    gw = sum(t["pnl"] for t in wins)
    gl = -sum(t["pnl"] for t in losses)
    return {
        "trades": n,
        "net": round(net, 2),
        "net_pct": round(net / CAPITAL * 100, 2),
        "win_rate": round(len(wins) / n * 100, 1) if n else 0.0,
        "avg_win": round(gw / len(wins), 3) if wins else 0.0,
        "avg_loss": round(-gl / len(losses), 3) if losses else 0.0,
        "profit_factor": round(gw / gl, 2) if gl else None,
        "max_drawdown": round(max_dd, 2),
        "max_drawdown_pct": round(max_dd / CAPITAL * 100, 2),
        "gross_before_costs": round(sum(t["gross"] for t in trades), 2),
        "slippage": round(sum(t["slip"] for t in trades), 2),
        "fees": round(sum(t["fees"] for t in trades), 2),
        "exits": {k: sum(1 for t in trades if t["why"] == k) for k in ("stop", "target", "flat", "time")},
        "_trades": trades,
    }


def cfg_max_trades():
    return MAX_TRADES_DAY


def windows(data):
    days = sorted({r["t"].date() for s in data for r in data[s]})
    ins = set(days[-IN_SAMPLE_DAYS:])
    out = set(days[:-IN_SAMPLE_DAYS])
    return ins, out


def breakdown(trades):
    """Cause analysis: where the net came from, by exit type, entry hour and stop size."""
    def group(key):
        g = defaultdict(lambda: {"n": 0, "net": 0.0, "wins": 0})
        for t in trades:
            k = key(t)
            g[k]["n"] += 1
            g[k]["net"] += t["pnl"]
            g[k]["wins"] += t["pnl"] > 0
        return {str(k): {"n": v["n"], "net": round(v["net"], 2),
                         "win_pct": round(v["wins"] / v["n"] * 100, 1)} for k, v in sorted(g.items())}
    stop_bucket = lambda t: "<0.3%" if t["risk_pct"] < 0.3 else "0.3-0.6%" if t["risk_pct"] < 0.6 else ">=0.6%"
    return {
        "by_exit": group(lambda t: t["why"]),
        "by_entry_hour": group(lambda t: t["entry_hour"]),
        "by_stop_distance": group(stop_bucket),
        "by_symbol": group(lambda t: t["sym"]),
        "gross_wins_vs_losses": {
            "avg_gross_win": round(sum(t["gross"] for t in trades if t["pnl"] > 0) / max(1, sum(t["pnl"] > 0 for t in trades)), 3),
            "avg_gross_loss": round(sum(t["gross"] for t in trades if t["pnl"] <= 0) / max(1, sum(t["pnl"] <= 0 for t in trades)), 3),
        },
    }


def run():
    data = load()
    ins, out = windows(data)
    results = {"windows": {"in_sample": [str(min(ins)), str(max(ins)), len(ins)],
                           "out_of_sample": [str(min(out)), str(max(out)), len(out)] if out else None}}
    for name, over in VARIANTS.items():
        cfg = dict(BASELINE, **over)
        res = {}
        for label, days in (("in_sample", ins), ("out_of_sample", out)):
            if not days:
                continue
            r = simulate(data, days, cfg)
            trades = r.pop("_trades")
            if label == "in_sample" and name == "baseline":
                r["analysis"] = breakdown(trades)
            res[label] = r
        results[name] = res
    with open(RESULTS_PATH, "w") as fh:
        json.dump(results, fh, indent=2, default=str)
    for name in VARIANTS:
        for label in ("in_sample", "out_of_sample"):
            r = results[name].get(label)
            if r:
                print(f"{name:18s} {label:14s} trades {r['trades']:3d} net ${r['net']:7.2f} "
                      f"win {r['win_rate']:5.1f}% PF {r['profit_factor']} "
                      f"DD ${r['max_drawdown']:.2f} slip ${r['slippage']:.2f} fees ${r['fees']:.2f} "
                      f"exits {r['exits']}")
    print(f"windows: {results['windows']}")
    print(f"wrote {RESULTS_PATH}")


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "build":
        build(sys.argv[2], sys.argv[3:])
    elif len(sys.argv) >= 2 and sys.argv[1] == "run":
        run()
    else:
        print(__doc__)
