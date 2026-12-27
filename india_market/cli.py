"""Command line for the India paper-trading ledger.

    python3 -m india_market status
    python3 -m india_market costs --qty 1 --buy 500 --sell 512 --product INTRADAY
    python3 -m india_market init --cash 1000
    python3 -m india_market portfolio --price RELIANCE=1241.00
    python3 -m india_market history
    python3 -m india_market backup create|list|verify|show

Run from the repository root. Prices are typed in by you (no data is fetched
here). Exit codes: 0 ok, 2 an order was refused, 1 any other problem.
"""

import argparse
import os
import sys
from types import SimpleNamespace

from . import backup
from .charges import DELIVERY, INTRADAY, ChargesConfig, breakeven_sell_price, cost_hurdle_pct, round_trip
from .clock import FixedClock, SystemClock, parse_ist
from .errors import IndiaMarketError, ReadOnlySessionError
from .instruments import InstrumentMaster
from .ledger import DEFAULT_LEDGER_PATH, PaperLedger
from .money import D, format_inr
from .nse_calendar import NSECalendar
from .runtime import Env, banner_lines, footer_line, line_writer
from .risk import BLOCK, RiskContext, evaluate
from .orders import make_order
from .symbols import parse_symbol


def _common():
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--ledger", default=DEFAULT_LEDGER_PATH, help="ledger file (default %(default)s)")
    p.add_argument("--calendar", help="calendar JSON (default: the one shipped with india_market)")
    p.add_argument("--instruments", help="instrument master JSON (default: the SAMPLE shipped for development)")
    p.add_argument("--charges", help="charges JSON (default: the shipped, unverified rates)")
    p.add_argument("--config", help="risk rules JSON (default: config.json beside the ledger, else built-in defaults)")
    p.add_argument("--now", help='pretend it is this IST time, e.g. "2026-12-17 10:15" (replay / testing)')
    return p


def build_parser():
    common = _common()
    ap = argparse.ArgumentParser(prog="india_market", description="NSE paper-trading ledger (paper only, no broker).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo", help="run a deterministic fictional portfolio demo (no real or sample symbols)")
    sub.add_parser("status", parents=[common], help="is the NSE open right now?")
    e = sub.add_parser("entry", parents=[common], help="risk-check and record one intraday paper entry")
    e.add_argument("--symbol", required=True)
    e.add_argument("--qty", type=int, required=True)
    e.add_argument("--price", required=True, help="manually observed entry price")
    e.add_argument("--stop", required=True)
    e.add_argument("--target", required=True)
    e.add_argument("--price-time", required=True, help='actual observation time, e.g. "2027-01-04 10:00:00" IST')
    x = sub.add_parser("exit", parents=[common], help="record an intraday paper exit")
    x.add_argument("--symbol", required=True)
    x.add_argument("--qty", type=int, required=True)
    x.add_argument("--price", required=True, help="manually observed exit price")
    x.add_argument("--price-time", required=True, help='actual observation time, e.g. "2027-01-04 10:05:00" IST')
    c = sub.add_parser("costs", parents=[common], help="what does a round trip cost, and where is break-even?")
    c.add_argument("--qty", type=int, required=True)
    c.add_argument("--buy", required=True)
    c.add_argument("--sell", required=True)
    c.add_argument("--product", default=INTRADAY, choices=[INTRADAY, DELIVERY])
    c.add_argument("--tick", default="0.05")
    i = sub.add_parser("init", parents=[common], help="create a new paper ledger")
    i.add_argument("--cash", required=True)
    i.add_argument("--force", action="store_true", help="NOT available while a ledger or journal exists (refused)")
    p = sub.add_parser("portfolio", parents=[common], help="cash, holdings and P&L")
    p.add_argument("--price", action="append", default=[], metavar="SYMBOL=PRICE")
    h = sub.add_parser("history", parents=[common], help="trades and refused orders")
    h.add_argument("--limit", type=int, default=20)
    sub.add_parser("verify", parents=[common], help="check the snapshot and the journal (read-only)")
    r = sub.add_parser("recover", parents=[common], help="resolve a documented crash state (dry run unless --apply)")
    r.add_argument("--apply", action="store_true", help="actually do it (never allowed with --now)")
    m = sub.add_parser("migrate", parents=[common], help="turn a pre-journal ledger into a chained one (dry run unless --apply)")
    m.add_argument("--apply", action="store_true", help="actually do it (never allowed with --now)")
    backup.add_arguments(sub, common)
    return ap


def _prices(items):
    out = {}
    for item in items:
        if "=" not in item:
            raise IndiaMarketError("price %r should look like RELIANCE=1241.00" % item)
        sym, price = item.split("=", 1)
        out[parse_symbol(sym).code] = D(price)
    return out


def _inr(x):
    return format_inr(x)


def main(argv=None, clock=None, out=None):
    out = out or sys.stdout
    say = line_writer(out)
    args = build_parser().parse_args(argv)
    if args.cmd == "demo":
        from .demo import run_demo
        return run_demo(say)
    clock = FixedClock(args.now) if args.now else (clock or SystemClock())
    try:
        cal = NSECalendar.from_file(args.calendar)
        master = InstrumentMaster.from_file(args.instruments)
        cfg = ChargesConfig.from_file(args.charges)
        for line in banner_lines(master, cfg, clock.now()):
            say(line)
        code = _run(args, clock, cal, master, cfg, say)
        if args.cmd in _CALCULATING and footer_line(cfg):
            say(footer_line(cfg))
        return code
    except IndiaMarketError as exc:
        say("error: %s" % exc)
        return 1


def _record_trade(args, clock, cal, master, cfg, say):
    """Small, manual-price, intraday-only paper workflow. No network or broker calls."""
    if args.now:
        raise ReadOnlySessionError("entry/exit cannot run with --now: pinned-time sessions are read-only")
    folder = os.path.dirname(os.path.abspath(args.ledger))
    env_args = SimpleNamespace(dir=folder, ledger=args.ledger, config=args.config, calendar=None,
                               instruments=args.instruments, charges=args.charges, now=None)
    env = Env(env_args, clock=clock)
    env._calendar = cal
    env.require_writable("recording an intraday paper trade")
    led = env.open_ledger()
    observed = parse_ist(args.price_time)
    if args.cmd == "entry":
        flat_by = env.settings.flat_by.strftime("%H:%M")
        order = make_order(args.symbol, "BUY", INTRADAY, args.qty, args.price, clock.now(),
                           stop=args.stop, target=args.target, price_as_of=observed,
                           flat_by=flat_by, charges_verified=cfg.verified)
        verdict = evaluate(order, RiskContext(env.settings, cfg, master, cal, led, clock.now()))
        say("RISK %s: %s x%d @ %s" % (verdict["verdict"], order["symbol"], order["qty"], _inr(order["limit_price"])))
        for check in verdict["checks"]:
            say("  %s: %s%s" % (check["rule"], "PASS" if check["ok"] else "BLOCK",
                                  (" - " + check["detail"]) if check["detail"] else ""))
        for warning in verdict["warnings"]:
            say("  WARNING: " + warning)
        if verdict["verdict"] == BLOCK:
            try:
                # The sanctioned ledger gate records the refusal and independently rechecks it.
                led.buy(args.symbol, args.qty, args.price, clock.now(), INTRADAY, observed,
                        note="Version 1 manual paper entry", plan={"stop": args.stop, "target": args.target,
                        "fingerprint": order["fingerprint"], "flat_by": flat_by})
            except IndiaMarketError as exc:
                say("  refusal recorded: %s" % exc)
                led.save()
            say("ENTRY BLOCKED; no position opened")
            return 2
        trade = led.buy(args.symbol, args.qty, args.price, clock.now(), INTRADAY, observed,
                        note="Version 1 manual paper entry", plan={"stop": args.stop, "target": args.target,
                        "fingerprint": order["fingerprint"], "flat_by": flat_by})
        led.save()
        say("ENTRY RECORDED %s; cash %s; entry charges %s" % (trade["id"], _inr(led.cash), _inr(trade["charges_total"])))
        return 0
    trade = led.sell(args.symbol, args.qty, args.price, clock.now(), INTRADAY, observed,
                     note="Version 1 manual paper exit")
    led.save()
    s = led.summary()
    say("EXIT RECORDED %s; exit charges %s; this trade net P&L %s; cumulative realised P&L %s; cash %s" % (
        trade["id"], _inr(trade["charges_total"]), _inr(trade["realised_pnl"]),
        _inr(s["realised_pnl"]), _inr(led.cash)))
    return 0


_CALCULATING = ("costs", "portfolio", "history", "entry", "exit")


def _run(args, clock, cal, master, cfg, say):
    cmd = args.cmd
    if cmd == "backup":
        return backup.run(args, (cal, master, cfg), say)
    if cmd in ("entry", "exit"):
        return _record_trade(args, clock, cal, master, cfg, say)
    if cmd == "status":
        st = cal.market_state(clock.now())
        say("%s IST: %s%s" % (st["time"], st["state"].upper(), (" - " + st["reason"]) if st["reason"] else ""))
        if st["session"]:
            say("session: %(open)s-%(close)s (%(kind)s)" % st["session"])
        return 0
    if cmd == "costs":
        rt = round_trip(cfg, args.qty, args.buy, args.sell, args.product)
        be = breakeven_sell_price(cfg, args.qty, args.buy, args.product, args.tick)
        say("%s round trip, %d share(s): buy %s, sell %s" % (args.product, args.qty, _inr(args.buy), _inr(args.sell)))
        for label, leg in (("buy ", rt["buy"]), ("sell", rt["sell"])):
            say("  %s charges (est.) %s  (brokerage %s, STT %s, exchange %s, stamp %s, DP %s, GST %s)" % (
                label, _inr(leg.total), _inr(leg.brokerage), _inr(leg.stt), _inr(leg.exchange_txn), _inr(leg.stamp),
                _inr(leg.dp), _inr(leg.gst)))
        say("  total charges (est.) %s | gross %s | NET (est.) %s" % (_inr(rt["total_charges"]), _inr(rt["gross_pnl"]), _inr(rt["net_pnl"])))
        say("  break-even sell price %s (needs +%s%% just to cover costs)" % (
            _inr(be), cost_hurdle_pct(cfg, args.qty, args.buy, args.product, args.tick)))
        return 0
    if cmd == "init":
        import os
        if args.now:
            raise IndiaMarketError("init is not allowed with --now: a session with a pinned time is read-only and "
                                   "cannot create a ledger. Run it without --now.")
        if os.path.lexists(args.ledger) or os.path.lexists(PaperLedger.journal_path(args.ledger)):
            raise IndiaMarketError("%s (or its journal) already exists, so init will not run%s. A ledger is never "
                                   "replaced, renamed or overwritten here; archiving comes in a later version. Move "
                                   "the files yourself if you really want a new ledger."
                                   % (args.ledger, " even with --force" if args.force else ""))
        led = PaperLedger.create(args.cash, clock.now(), cal, master, cfg, path=args.ledger)
        led.save()
        say("created paper ledger %s with %s (paper only: no broker, no real money)" % (args.ledger, _inr(led.cash)))
        return 0
    if cmd in ("verify", "recover", "migrate"):
        if args.now and cmd != "verify" and getattr(args, "apply", False):
            raise ReadOnlySessionError("%s --apply is not allowed with --now: a session with a pinned time is "
                                       "read-only. Run it without --now." % cmd)
        if cmd == "verify":
            rep = PaperLedger.inspect(args.ledger, cal, master, cfg)
            say("ledger OK: %(kind)s, %(trades)d trade(s), %(rejections)d refusal(s)" % rep)
            if "head" in rep:
                say("generation %(generation)d, %(events)d journal line(s), head %(head)s" % rep)
            if rep["ungated_trades"]:
                say("WARNING: %d trade(s) were recorded without the risk gate; the trading tools will not use this "
                    "ledger" % len(rep["ungated_trades"]))
            if rep["recovery"]:
                say("WARNING: %s. `recover` shows what it would do." % rep["recovery"]["summary"])
            for name in rep["stray_temp_files"]:
                say("note: leftover temp file %s (an interrupted snapshot write; it is ignored and not deleted)" % name)
            return 0
        if cmd == "recover":
            rep = PaperLedger.recover(args.ledger, cal, master, cfg, apply=args.apply)
            say(rep["summary"])
            if rep["needed"]:
                say("roll forward trades: %s" % (", ".join(rep["roll_forward_trades"]) or "none"))
                say("uncommitted journal lines to quarantine: %d; torn bytes: %d" % (rep["uncommitted_lines"], rep["fragment_bytes"]))
                say("DONE" if rep["applied"] else "dry run only: nothing was changed. Add --apply to do it.")
                if rep["quarantine_file"]:
                    say("quarantined in %s" % rep["quarantine_file"])
            return 0
        rep = PaperLedger.migrate(args.ledger, cal, master, cfg, apply=args.apply)
        say("%s ledger with %d trade(s); %s%s" % (rep["kind"], rep["trades"],
            "MIGRATED. Original kept at %s" % rep["backup_file"] if rep["applied"] else
            "dry run only: nothing was changed. Add --apply (the original is copied to %s first)" % rep["backup_file"],
            " (resumed an interrupted migration)" if rep["resume"] else ""))
        return 0
    led = PaperLedger.load(args.ledger, cal, master, cfg, read_only=True)      # read-only here: this command line records no trades
    if led.recovery:
        say("WARNING: %s. Showing what the committed journal says; `recover` resolves it." % led.recovery["summary"])
    if cmd == "portfolio":
        s = led.summary()
        say("PAPER ledger | starting %s | cash %s" % (_inr(s["starting_cash"]), _inr(s["cash"])))
        if args.price or not led.holdings():
            mtm = led.mark_to_market(_prices(args.price))
            for l in mtm["lines"]:
                say("  %s %s x%d avg %s now %s | unrealised gross %s, net of charges %s" % (
                    l["symbol"], l["product"], l["qty"], _inr(l["avg_price"]), _inr(l["price"]),
                    _inr(l["unrealised_gross"]), _inr(l["unrealised_net"])))
            say("equity %s | after estimated exit costs %s (%s%% vs start)" % (
                _inr(mtm["equity"]), _inr(mtm["equity_after_exit_costs"]), mtm["return_pct"]))
        else:
            for h in led.holdings():
                say("  %s %s x%d avg %s (give --price SYMBOL=PRICE to value it)" % (h["symbol"], h["product"], h["qty"], _inr(h["avg_price"])))
        say("realised P&L %s | charges paid %s | trades %d | refused orders %d" % (
            _inr(s["realised_pnl"]), _inr(s["charges_paid"]), s["trades"], s["rejections"]))
        return 0
    if cmd == "history":
        for t in led.trades(args.limit):
            say("%s %s %s %d x %s @ %s charges %s%s" % (
                t["time"][:16], t["id"], t["side"], t["qty"], t["symbol"], _inr(t["price"]), _inr(t["charges_total"]),
                ("  realised " + _inr(t["realised_pnl"])) if t["realised_pnl"] is not None else ""))
        for r in led.rejections(args.limit):
            say("%s REFUSED %s %s [%s] %s" % (r["time"][:16], r["side"], r["symbol"], r["code"], r["reason"]))
        return 0
    return 1
