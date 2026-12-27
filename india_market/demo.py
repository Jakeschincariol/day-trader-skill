"""A deterministic portfolio presentation using fictional instruments only.

This module is deliberately separate from the real-stock CLI workflow. It has
no user-supplied symbol input, uses a disposable ledger, and never loads the
sample or any external instrument master.
"""

import datetime as _dt
import tempfile

from .charges import INTRADAY, ChargesConfig
from .clock import FixedClock
from .errors import IndiaMarketError, OrderRejected
from .instruments import Instrument, InstrumentMaster
from .ledger import PaperLedger
from .orders import make_order
from .risk import PASS, RiskContext, evaluate, make_gate
from .settings import Settings

_DEMO_DAY = _dt.date(2030, 3, 5)
_DEMO_SYMBOLS = {
    "MOONMINT": ("Moonmint Labs (FICTIONAL)", "0.05"),
    "PAPERFOX": ("Paperfox Systems (FICTIONAL)", "0.05"),
    "CLOUDKITE": ("Cloudkite Works (FICTIONAL)", "0.05"),
}


class _DemoClock(FixedClock):
    """Fixed, scripted time; it never reads the machine clock."""


class _DemoCalendar(object):
    """One fictional continuous session, not a claim about an NSE session."""
    def market_state(self, moment):
        moment = moment.astimezone(_dt.timezone(_dt.timedelta(hours=5, minutes=30)))
        opened = moment.date() == _DEMO_DAY and _dt.time(9, 15) <= moment.time() < _dt.time(15, 30)
        return {
            "date": moment.date().isoformat(), "time": moment.strftime("%H:%M:%S"),
            "state": "open" if opened else "closed", "calendar_known": True,
            "reason": "fictional demo session (not an NSE calendar assertion)",
            "session": {"open": "09:15", "close": "15:30", "kind": "regular"} if opened else None,
        }


class _FictionalDemoMaster(InstrumentMaster):
    """Private allowlist used only by run_demo; no file or caller can extend it."""
    def __init__(self):
        rows = [Instrument(code, name, "EQ", tick) for code, (name, tick) in _DEMO_SYMBOLS.items()]
        super(_FictionalDemoMaster, self).__init__(rows, source="fictional portfolio demo")

    def verification_problem(self, now):
        if getattr(now, "date", lambda: None)() != _DEMO_DAY:
            return ("DEMO_SESSION_ONLY", "fictional demo instruments exist only in the scripted demo session")
        return None

    def disclosure(self):
        return "FICTIONAL DEMO INSTRUMENTS ONLY: these names and prices are invented, not listed securities or NSE data."


def _say_check(say, check):
    say("  %s: %s%s" % (check["rule"], "PASS" if check["ok"] else "BLOCK",
                       (" - " + check["detail"]) if check["detail"] else ""))


def _trade_plan(symbol, qty, price, stop, target, clock, charges, settings):
    order = make_order(symbol, "BUY", INTRADAY, qty, price, clock.now(), stop=stop, target=target,
                       price_as_of=clock.now(), flat_by=settings.flat_by.strftime("%H:%M"),
                       charges_verified=charges.verified)
    return order, {"stop": stop, "target": target, "fingerprint": order["fingerprint"],
                   "flat_by": settings.flat_by.strftime("%H:%M")}


def run_demo(say):
    """Run one blocked entry, one winning round trip and one losing round trip."""
    say("PORTFOLIO DEMO - FICTIONAL SYMBOLS ONLY - PAPER ONLY")
    say("No NSE instruments, live quotes, broker or real orders are used.")
    say("Symbols: " + ", ".join(_DEMO_SYMBOLS) + " (invented for this demo)")

    clock = _DemoClock("2030-03-05 10:00:00")
    calendar, master = _DemoCalendar(), _FictionalDemoMaster()
    charges = ChargesConfig.from_file()
    settings = Settings()
    gate = make_gate(settings, charges, master, calendar, clock)

    # The only ledger this command can write is a temporary disposable file.
    with tempfile.TemporaryDirectory(prefix="india-market-fictional-demo-") as folder:
        path = folder + "/demo-ledger.json"
        ledger = PaperLedger.create("1000", clock.now(), calendar, master, charges, path=path,
                                    entry_gate=gate, clock=clock)
        ledger.save()

        # 1) A deliberately uneconomic target: the existing cost-aware risk rules block it.
        symbol, qty, price, stop, target = "MOONMINT", 1, "100", "99", "101"
        order, plan = _trade_plan(symbol, qty, price, stop, target, clock, charges, settings)
        verdict = evaluate(order, RiskContext(settings, charges, master, calendar, ledger, clock.now()))
        say("\n1) BLOCKED trade - %s x%d @ ₹%s, stop ₹%s, target ₹%s" % (symbol, qty, price, stop, target))
        say("  RISK %s" % verdict["verdict"])
        for check in verdict["checks"]:
            if check["rule"] != "session":
                _say_check(say, check)
        say("  session: PASS - fictional demo clock only (not an NSE session check)")
        try:
            ledger.buy(symbol, qty, price, clock.now(), INTRADAY, clock.now(),
                       note="fictional demo: blocked example", plan=plan)
        except OrderRejected as exc:
            say("  RECORDING REFUSED: %s" % exc)
        else:
            raise IndiaMarketError("the deliberately blocked fictional demo entry unexpectedly passed")
        ledger.save()
        say("  Open positions after refusal: %d" % len(ledger.holdings()))

        # 2) A passing entry and profitable exit.
        clock.advance(minutes=5)
        symbol, qty, price, stop, target = "PAPERFOX", 5, "100", "99", "130"
        order, plan = _trade_plan(symbol, qty, price, stop, target, clock, charges, settings)
        verdict = evaluate(order, RiskContext(settings, charges, master, calendar, ledger, clock.now()))
        say("\n2) WINNING trade - %s x%d @ ₹%s, planned stop ₹%s / target ₹%s" % (symbol, qty, price, stop, target))
        say("  RISK %s" % verdict["verdict"])
        for check in verdict["checks"]:
            if check["rule"] != "session":
                _say_check(say, check)
        say("  session: PASS - fictional demo clock only (not an NSE session check)")
        if verdict["verdict"] != PASS:
            raise IndiaMarketError("the fixed winning demo example did not pass its configured risk rules")
        ledger.buy(symbol, qty, price, clock.now(), INTRADAY, clock.now(),
                   note="fictional demo: winning example", plan=plan)
        ledger.save()
        clock.advance(minutes=5)
        win = ledger.sell(symbol, qty, "105", clock.now(), INTRADAY, clock.now(),
                          note="fictional demo: winning exit")
        ledger.save()
        say("  EXIT ₹105; this trade net P&L %s" % _inr(win["realised_pnl"]))

        # 3) A second passing entry, then an exit at its stop price (net loss includes costs).
        clock.advance(minutes=1)
        symbol, qty, price, stop, target = "CLOUDKITE", 5, "100", "99", "130"
        order, plan = _trade_plan(symbol, qty, price, stop, target, clock, charges, settings)
        verdict = evaluate(order, RiskContext(settings, charges, master, calendar, ledger, clock.now()))
        say("\n3) LOSING trade - %s x%d @ ₹%s, planned stop ₹%s / target ₹%s" % (symbol, qty, price, stop, target))
        say("  RISK %s" % verdict["verdict"])
        for check in verdict["checks"]:
            if check["rule"] != "session":
                _say_check(say, check)
        say("  session: PASS - fictional demo clock only (not an NSE session check)")
        if verdict["verdict"] != PASS:
            raise IndiaMarketError("the fixed losing demo example did not pass its configured entry risk rules")
        ledger.buy(symbol, qty, price, clock.now(), INTRADAY, clock.now(),
                   note="fictional demo: losing example", plan=plan)
        ledger.save()
        clock.advance(minutes=5)
        loss = ledger.sell(symbol, qty, "99", clock.now(), INTRADAY, clock.now(),
                           note="fictional demo: losing exit")
        ledger.save()
        say("  EXIT ₹99; this trade net P&L %s" % _inr(loss["realised_pnl"]))

        summary = ledger.summary()
        say("\nDEMO TOTALS - cash %s; cumulative realised P&L %s; estimated charges %s" % (
            _inr(ledger.cash), _inr(summary["realised_pnl"]), _inr(summary["charges_paid"])))
        say("All rates are unverified estimates. The temporary ledger is deleted when this command exits.")
    return 0


def _inr(value):
    from .money import format_inr
    return format_inr(value)
