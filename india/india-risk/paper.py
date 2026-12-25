#!/usr/bin/env python3
"""Paper-trade log for the india-* skills. Standard library only, no network, no broker.

    python paper.py buy --index 1 [--price 1228.80]     # an order that check.py passed in the last 15 minutes
    python paper.py sell --symbol RELIANCE --price 1240.50 [--qty 10]
    python paper.py log                                  # every trade, with charges and net result

Nothing real is bought or sold. It keeps india-trader/state/paper.json, which check.py
reads for the daily limits, and the paper cash and shares in india-trader/portfolio.json.
"""

import argparse
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check as risk  # noqa: E402

MAX_AGE_MIN = 15


class PaperError(Exception):
    pass


def read(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write(path, doc):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")
    os.replace(path + ".tmp", path)


def config(root):
    c = dict(risk.DEFAULTS)
    c.update(read(root + "/config.json", {}) or {})
    return c


def portfolio(root, cfg):
    p = read(root + "/portfolio.json")
    if p is None:
        if not cfg.get("budget"):
            raise PaperError('set "budget" in %s/config.json first' % root)
        p = {"paper": True, "cash": float(cfg["budget"]), "positions": []}
    return p


def buy(root, index, price, now):
    cfg = config(root)
    doc, verdicts = read(root + "/orders.json"), read(root + "/state/risk.json")
    if not doc or not verdicts:
        raise PaperError("size the trade and run check.py first")
    orders = doc.get("orders", [])
    if not 1 <= index <= len(orders):
        raise PaperError("no order number %d" % index)
    o = orders[index - 1]
    v = next((r for r in verdicts["results"] if r["fingerprint"] == risk.fingerprint(o)), None)
    if v is None or v["verdict"] != "PASS":
        raise PaperError("check.py has not passed this exact order")
    local = risk.to_ist(now)
    checked = datetime.datetime.strptime(verdicts["now_ist_text"], "%Y-%m-%d %H:%M")
    if not datetime.timedelta(0) <= local - checked < datetime.timedelta(minutes=MAX_AGE_MIN + 1):
        raise PaperError("that check is from %s IST: run check.py again" % verdicts["now_ist_text"])
    state = read(root + "/state/paper.json", {"orders": []})
    if v["kind"] != "entry" or v["side"] != "buy":
        raise PaperError("only buys are opened here; use sell to close")
    if any(r["fingerprint"] == v["fingerprint"] and r["date"] == local.date().isoformat() for r in state["orders"]
           if r["side"] == "buy"):
        raise PaperError("that order is already logged today")
    qty = int(o["qty"])
    price = float(price if price is not None else v["entry_ref"])
    if v["stop"] >= price:
        raise PaperError("the fill %.2f is at or under the stop %.2f" % (price, v["stop"]))
    pf = portfolio(root, cfg)
    cost = round(qty * price, 2)
    if cost > pf["cash"]:
        raise PaperError("Rs %.2f needed, Rs %.2f paper cash left" % (cost, pf["cash"]))
    if any(p["ticker"] == v["symbol"] for p in pf["positions"]):
        raise PaperError("%s is already open: close it first" % v["symbol"])
    max_loss = round(qty * (price - v["stop"]) + risk.charges(cost, qty * v["stop"], cfg.get("charges")), 2)
    state["orders"].append({"status": "placed", "kind": "entry", "symbol": v["symbol"], "side": "buy", "qty": qty,
                            "price": price, "stop": v["stop"], "target": v["target"], "max_loss": max_loss,
                            "fingerprint": v["fingerprint"], "date": local.date().isoformat(),
                            "time": local.strftime("%H:%M")})
    pf["cash"] = round(pf["cash"] - cost, 2)
    pf["positions"].append({"ticker": v["symbol"], "shares": qty, "lots": [{"shares": qty, "cost": cost}]})
    write(root + "/state/paper.json", state)
    write(root + "/portfolio.json", pf)
    return "PAPER buy %d %s at %.2f = Rs %.2f. Stop %.2f, target %s, most you planned to lose Rs %.2f." % (
        qty, v["symbol"], price, cost, v["stop"], v["target"], max_loss)


def sell(root, symbol, price, qty, now):
    cfg = config(root)
    sym = risk.clean_symbol(symbol)
    pf = portfolio(root, cfg)
    pos = next((p for p in pf["positions"] if p["ticker"] == sym), None)
    if pos is None:
        raise PaperError("no open paper position in %s" % sym)
    held, cost = pos["shares"], pos["lots"][0]["cost"]
    qty = held if qty is None else qty
    if not 0 < qty <= held or price <= 0:
        raise PaperError("sell 1 to %d shares at a price above 0" % held)
    state = read(root + "/state/paper.json", {"orders": []})
    part = round(cost * qty / held, 2)
    value = round(qty * price, 2)
    fee = risk.charges(part, value, cfg.get("charges"))
    net = round(value - part - fee, 2)
    local = risk.to_ist(now)
    state["orders"].append({"status": "filled", "kind": "exit", "symbol": sym, "side": "sell", "qty": qty,
                            "price": price, "buy_value": part, "charges": fee, "net": net, "fingerprint": None,
                            "date": local.date().isoformat(), "time": local.strftime("%H:%M")})
    pf["cash"] = round(pf["cash"] + value - fee, 2)
    if qty == held:
        pf["positions"].remove(pos)
    else:
        pos["shares"] = held - qty
        pos["lots"] = [{"shares": held - qty, "cost": round(cost - part, 2)}]
    write(root + "/state/paper.json", state)
    write(root + "/portfolio.json", pf)
    return "PAPER sell %d %s at %.2f. Charges Rs %.2f. Net Rs %+.2f. Paper cash Rs %.2f." % (
        qty, sym, price, fee, net, pf["cash"])


def log(root):
    rows = (read(root + "/state/paper.json", {}) or {}).get("orders", [])
    if not rows:
        return "No paper trades yet."
    out = []
    for r in rows:
        tail = "net Rs %+.2f after Rs %.2f charges" % (r["net"], r["charges"]) if r["side"] == "sell" else \
            "stop %.2f, planned max loss Rs %.2f" % (r["stop"], r["max_loss"])
        out.append("%s %s  %-4s %5d %-12s at %10.2f  %s" % (r["date"], r["time"], r["side"], r["qty"], r["symbol"],
                                                           r["price"], tail))
    done = [r["net"] for r in rows if r["side"] == "sell"]
    out.append("%d closed, %d made money, net Rs %+.2f after charges." % (len(done), sum(n > 0 for n in done), sum(done)))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Paper-trade log (no broker, nothing real).")
    ap.add_argument("--root", default="india-trader", help="the data folder")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("buy")
    p.add_argument("--index", type=int, default=1)
    p.add_argument("--price", type=float, help="the paper fill (default: the checked entry price)")
    p.add_argument("--now")
    p = sub.add_parser("sell")
    p.add_argument("--symbol", required=True)
    p.add_argument("--price", type=float, required=True)
    p.add_argument("--qty", type=int)
    p.add_argument("--now")
    sub.add_parser("log")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "log":
            print(log(a.root))
        elif a.cmd == "buy":
            print(buy(a.root, a.index, a.price, risk.parse_now(a.now)))
        else:
            print(sell(a.root, a.symbol, a.price, a.qty, risk.parse_now(a.now)))
        return 0
    except (PaperError, risk.RiskError, ValueError) as e:
        print("paper.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
