#!/usr/bin/env python3
"""trader-budget: how many whole shares can you afford, and does the trade still make sense after charges?

    python3 trader-budget-india/size.py plan --symbol TCS --entry 100 --stop 97 --target 108 \
        --price-time "2026-12-17 10:14" --write
    python3 trader-budget-india/size.py afford --symbol TCS --price 100 --qty 5
    python3 trader-budget-india/size.py afford --symbol TCS --price 100          # the most you can buy

Rupees, whole shares, long only, cash only. Every estimated charge (brokerage, STT, exchange, SEBI,
stamp, GST, depository) is inside every figure. There is no margin, no leverage, no short selling, no
options or futures, no broker connection and no network call: this only does arithmetic on numbers you
give it and writes a proposal file for the next stage to check. Exit codes: 0 sized, 2 refused, 1 error.
"""

import argparse
import os
import sys

_PARENT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
if os.path.isdir(os.path.join(_PARENT, "india_market")) and _PARENT not in sys.path:
    sys.path.insert(0, _PARENT)
try:
    from india_market.errors import IndiaMarketError, SizingRefused
    from india_market.money import D, format_inr
    from india_market.orders import proposal_document
    from india_market.runtime import Env, add_common_args, footer_line, line_writer
    from india_market.sizing import max_affordable, quote_order, size_trade, to_order
    from india_market.store import jsonable, read_json
except ImportError as exc:  # pragma: no cover
    sys.exit("size.py: the india_market folder must sit next to the trader-* folders (%s)" % exc)


def build_parser():
    ap = argparse.ArgumentParser(prog="size.py", description="Size a long, cash-only, whole-share paper trade in rupees.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan", help="size a trade from entry, stop and target")
    add_common_args(p)
    p.add_argument("--plan", help="a plan JSON file instead of the flags below")
    p.add_argument("--symbol")
    p.add_argument("--entry")
    p.add_argument("--stop")
    p.add_argument("--target")
    p.add_argument("--product", default="INTRADAY", choices=["INTRADAY", "DELIVERY"])
    p.add_argument("--setup", default="")
    p.add_argument("--fresh-price", help="the latest price; if above your entry, the trade is sized there")
    p.add_argument("--price-time", help="IST time the entry (or fresh) price was quoted, e.g. \"2026-12-17 10:14\"")
    p.add_argument("--write", nargs="?", const="", metavar="FILE", help="write the proposal (default: orders.json in --dir)")
    p.add_argument("--json", action="store_true", help="print the sizing as JSON")
    a = sub.add_parser("afford", help="what can you afford at a price?")
    add_common_args(a)
    a.add_argument("--symbol", required=True)
    a.add_argument("--price", required=True)
    a.add_argument("--qty", type=int, help="price exactly this many shares (omit to find the most you can buy)")
    a.add_argument("--product", default="INTRADAY", choices=["INTRADAY", "DELIVERY"])
    a.add_argument("--cash", help="cash to use instead of the ledger's")
    return ap


def _ledger_cash(env, args):
    """The paper ledger's cash, if a ledger exists. A damaged ledger is an error, never ignored."""
    ledger = env.open_ledger(missing_ok=True)
    return None if ledger is None else ledger.cash


def _plan(args, env):
    if args.symbol:
        plan = {"symbol": args.symbol, "entry": args.entry, "stop": args.stop, "target": args.target,
                "product": args.product, "setup": args.setup}
    else:
        path = args.plan or os.path.join(env.dir, "plan.json")
        plan = read_json(path, "plan")
    if args.price_time:
        plan["price_as_of"] = args.price_time
    return plan


def _say_sizing(say, r, env):
    say("SIZED: BUY %d %s (%s), limit %s [%s]" % (r["qty"], r["symbol"], r["product"], format_inr(r["entry"]),
                                                  "sized at the latest price" if r["entry_from"] == "latest price" else "plan entry"))
    say("  entry %s | stop %s | target %s | tick %s" % (format_inr(r["entry"]), format_inr(r["stop"]), format_inr(r["target"]), r["tick"]))
    say("  cash needed (est.): %d x %s = %s + buy charges %s = %s" % (
        r["qty"], format_inr(r["entry"]), format_inr(r["shares_value"]), format_inr(r["buy_charges"]), format_inr(r["est_cash_needed"])))
    say("  max loss at the stop, all-in (est.): price %s + charges %s = %s (your limit %s)" % (
        format_inr(r["price_risk"]), format_inr(r["buy_charges"] + r["sell_charges_at_stop"]), format_inr(r["max_loss_all_in"]),
        format_inr(env.settings.max_loss)))
    say("  reward at the target, after charges (est.): %s - %s = %s" % (
        format_inr(r["gross_reward"]), format_inr(r["buy_charges"] + r["sell_charges_at_target"]), format_inr(r["net_reward"])))
    say("  reward:risk before charges %s, AFTER charges %s (your minimum %s)" % (
        r["gross_reward_risk"], r["net_reward_risk"], env.settings.min_reward_risk))
    if r["breakeven_price"] is not None:
        say("  break-even sell price %s (+%s%% just to cover charges)" % (format_inr(r["breakeven_price"]), r["cost_hurdle_pct"]))
    say("  limits (whole shares, charges included):")
    for l in r["limits"]:
        say("    %-20s %4d%s  %s" % (l["name"], l["max_qty"], "  <- binds" if l["binds"] else "         ", l["rule"]))


def main(argv=None, clock=None, out=None):
    out = out or sys.stdout
    say = line_writer(out)
    args = build_parser().parse_args(argv)
    try:
        env = Env(args, clock)
        say("PAPER TRADING ONLY. Education and tooling, not financial advice.")
        for line in env.banners():
            say(line)
        code = _plan_cmd(args, env, say) if args.cmd == "plan" else _afford_cmd(args, env, say)
        foot = footer_line(env.charges)
        if foot:
            say(foot)
        return code
    except IndiaMarketError as exc:
        say("error: %s" % exc)
        return 1


def _plan_cmd(args, env, say):
    if args.write is not None:
        env.require_writable("writing the proposal file with --write")
    plan = _plan(args, env)
    cash = _ledger_cash(env, args)
    try:
        r = size_trade(plan, env.settings, env.charges, env.master, env.now, cash=cash, fresh_price=args.fresh_price)
    except SizingRefused as exc:
        say("NO ORDER [%s] %s" % (exc.code, exc.reason))
        if exc.detail:
            say("  (worked figures, all estimates: cash needed %s, max loss all-in %s, net reward %s, net reward:risk %s)" % (
                format_inr(exc.detail["est_cash_needed"]), format_inr(exc.detail["max_loss_all_in"]),
                format_inr(exc.detail["net_reward"]), exc.detail["net_reward_risk"]))
        if args.write is not None:
            say("  nothing was written; any earlier proposal file is unchanged")
        return 2
    if args.json:
        import json
        say(json.dumps(jsonable(dict((k, v) for k, v in r.items() if k != "price_as_of")), indent=2))
    else:
        _say_sizing(say, r, env)
    if args.write is not None:
        path = args.write or os.path.join(env.dir, "orders.json")
        order = to_order(r, env.now)
        env.write_json(path, proposal_document(order, env.charges.disclosure()), "writing the proposal file")
        say("  wrote %s: one proposal (%s), NOT yet checked. Run trader-risk next; nothing is recorded or executed." % (path, order["id"]))
    return 0


def _afford_cmd(args, env, say):
    cash = D(args.cash) if args.cash is not None else _ledger_cash(env, args)
    try:
        if args.qty is None:
            m = max_affordable(args.symbol, args.price, env.settings, env.charges, env.master, env.now, cash=cash,
                               product=args.product)
            say("You can afford at most %d share(s) of %s at %s: %s available (%s), charges included; %d by cash, %d by "
                "your position and order limits." % (m["qty"], m["symbol"], format_inr(m["price"]), format_inr(m["cash_available"]),
                                                     m["source"], m["by_cash"], m["by_order_limits"]))
            return 0 if m["qty"] else 2
        q = quote_order(args.symbol, args.qty, args.price, env.settings, env.charges, env.master, env.now, cash=cash,
                        product=args.product)
    except SizingRefused as exc:
        say("NO ORDER [%s] %s" % (exc.code, exc.reason))
        return 2
    leg = q["charges"]
    say("OK: %d x %s @ %s [%s]" % (q["qty"], q["symbol"], format_inr(q["price"]), q["product"]))
    say("  shares %s + estimated charges %s = %s (brokerage %s, STT %s, exchange %s, SEBI %s, stamp %s, GST %s)" % (
        format_inr(q["shares_value"]), format_inr(q["buy_charges"]), format_inr(q["est_cash_needed"]), format_inr(leg.brokerage),
        format_inr(leg.stt), format_inr(leg.exchange_txn), format_inr(leg.sebi), format_inr(leg.stamp), format_inr(leg.gst)))
    say("  cash available %s, left after the buy %s" % (format_inr(q["cash_available"]), format_inr(q["cash_left"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
