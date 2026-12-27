#!/usr/bin/env python3
"""trader-risk: check a proposed paper entry against your limits, in rupees.

    python3 trader-risk-india/risk.py check                         # checks trader/india/orders.json
    python3 trader-risk-india/risk.py check --price TCS=98.50       # also value open positions at that price
    python3 trader-risk-india/risk.py status

Long-only, cash-funded NSE equities. It reads a proposal (from trader-budget), your rules, the paper ledger
and the NSE calendar, and answers PASS or BLOCK with every reason. It never edits a proposal, never moves a
stop, never relaxes a limit, and never records, places or confirms anything. No network, no broker, no
credentials. PASS is a statement about this moment: the ledger's entry gate re-runs these same rules when an
entry is recorded. Exit codes: 0 all PASS, 2 something BLOCKED, 1 error.
"""

import argparse
import os
import sys

_PARENT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
if os.path.isdir(os.path.join(_PARENT, "india_market")) and _PARENT not in sys.path:
    sys.path.insert(0, _PARENT)
try:
    from india_market.errors import IndiaMarketError
    from india_market.money import D, format_inr
    from india_market.orders import OrderFormatError
    from india_market.risk import RiskContext, check_document, status_report
    from india_market.runtime import Env, add_common_args, footer_line, line_writer
    from india_market.store import jsonable, read_json
except ImportError as exc:  # pragma: no cover
    sys.exit("risk.py: the india_market folder must sit next to the trader-* folders (%s)" % exc)

KEEP_VERDICTS = 500


def build_parser():
    ap = argparse.ArgumentParser(prog="risk.py", description="Check a proposed paper entry against your risk limits.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="check the proposals in an orders file")
    add_common_args(c)
    c.add_argument("--orders", help="proposals written by trader-budget (default: orders.json in --dir)")
    c.add_argument("--price", action="append", default=[], metavar="SYMBOL=PRICE",
                   help="a current price for an open position, so a position below its stop is valued honestly")
    c.add_argument("--json", action="store_true", help="print the verdicts as JSON")
    c.add_argument("--no-write", action="store_true", help="do not append the verdicts to risk.json")
    s = sub.add_parser("status", help="where today's limits stand")
    add_common_args(s)
    s.add_argument("--price", action="append", default=[], metavar="SYMBOL=PRICE")
    return ap


def _prices(items):
    out = {}
    for item in items:
        if "=" not in item:
            raise IndiaMarketError("price %r should look like TCS=98.50" % item)
        sym, price = item.split("=", 1)
        out[sym.strip()] = D(price)
    return out


def _context(env, args):
    return RiskContext(env.settings, env.charges, env.master, env.calendar(), env.open_ledger(missing_ok=True), env.now,
                       prices=_prices(args.price))


def main(argv=None, clock=None, out=None):
    out = out or sys.stdout
    say = line_writer(out)
    args = build_parser().parse_args(argv)
    try:
        env = Env(args, clock)
        say("PAPER TRADING ONLY. Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.")
        for line in env.banners():
            say(line)
        code = _check(args, env, say) if args.cmd == "check" else _status(args, env, say)
        foot = footer_line(env.charges)
        if foot:
            say(foot)
        return code
    except (IndiaMarketError, OrderFormatError) as exc:
        say("error: %s" % exc)
        return 1


def _check(args, env, say):
    if not args.no_write:
        env.require_writable("recording verdicts in risk.json (add --no-write to only check)")
    ctx = _context(env, args)
    path = args.orders or os.path.join(env.dir, "orders.json")
    verdicts = check_document(read_json(path, "orders file"), ctx)
    if not verdicts:
        say("error: %s holds no proposals" % path)
        return 1
    if args.json:
        import json
        say(json.dumps(jsonable(verdicts), indent=2))
    else:
        for v in verdicts:
            _say_verdict(say, v)
    if not args.no_write:
        log_path = os.path.join(env.dir, "risk.json")
        old = read_json(log_path, "risk log", missing_ok=True) or {"schema": 1, "paper_only": True, "verdicts": []}
        rows = old.get("verdicts", []) + [_record(v) for v in verdicts]
        env.write_json(log_path, {"schema": 1, "paper_only": True, "verdicts": rows[-KEEP_VERDICTS:]}, "recording verdicts")
        say("recorded %d verdict(s) in %s (a record of what was checked, not an approval)" % (len(verdicts), log_path))
    blocked = [v for v in verdicts if v["verdict"] != "PASS"]
    if blocked:
        say("RESULT: BLOCKED. Nothing was changed: your stop, size and limits are exactly as you set them.")
        return 2
    say("RESULT: PASS. This holds as of %s IST. The entry is checked again by the ledger's risk gate when it is recorded; "
        "nothing has been bought, even on paper." % env.now.strftime("%H:%M:%S"))
    return 0


def _record(v):
    return jsonable({"id": v["id"], "fingerprint": v["fingerprint"], "symbol": v["symbol"], "checked_at": v["checked_at"],
                     "verdict": v["verdict"], "blocks": [b["code"] for b in v["blocks"]], "warnings": v["warnings"],
                     "max_loss_all_in": v["figures"].get("max_loss_all_in"), "net_reward_risk": v["figures"].get("net_reward_risk"),
                     "charges_verified": v["charges_verified"]})


def _say_verdict(say, v):
    o = v["figures"]
    say("%s  %s  %s" % (v["verdict"], v["id"], v["symbol"]))
    for f in v["checks"]:
        say("  %s %-13s %s%s" % ("ok  " if f["ok"] else "FAIL", f["rule"], ("[%s] " % f["code"]) if f["code"] else "", f["detail"]))
    for w in v["warnings"]:
        say("  warning: " + w)


def _status(args, env, say):
    r = status_report(_context(env, args))
    m = r["market"]
    say("RISK STATUS at %s IST" % r["time"][:19].replace("T", " "))
    say("  market: %s%s | calendar %s" % (m["state"].upper().replace("_", " "), (" (%s)" % m["reason"]) if m["reason"] else "",
                                          "confirmed" if m["calendar_known"] else "NOT confirmed for this date"))
    say("  entry window %s to %s: %s | flat by %s" % (r["window"][0], r["window"][1], "inside" if r["in_window"] else "OUTSIDE", r["flat_by"]))
    if not r["ledger"]:
        say("  no paper ledger: cash, today's trades and open positions are UNKNOWN. Create one: python3 -m india_market init --cash 1000")
        return 0
    say("  entries today: %d of %d | cash %s" % (r["entries_today"], r["max_trades"], format_inr(r["cash"])))
    say("  realised P&L today (net of charges): %s | daily loss limit %s" % (format_inr(r["realised_net_today"]), format_inr(r["max_daily_loss"])))
    for p in r["open_positions"]:
        say("  open: %s %s x%d, risk %s %s" % (p["symbol"], p["product"], p["qty"], format_inr(p["risk"]), p["basis"]))
    for u in r["unknown_open_risk"]:
        say("  open: %s %s x%d, risk UNKNOWN (%s)" % (u["symbol"], u["product"], u["qty"], u["why"]))
    if r["room_for_new_trade"] is None:
        say("  room for a new trade today: UNKNOWN until every open position has a recorded stop")
    else:
        say("  room left for a new trade's worst-case loss today: %s (open-position risk %s counted)" % (
            format_inr(r["room_for_new_trade"]), format_inr(r["open_risk"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
