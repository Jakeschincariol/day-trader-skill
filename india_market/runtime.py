"""Shared set-up for the command-line tools: warning banners and environment loading."""

import os

from .charges import ChargesConfig
from .clock import FixedClock, SystemClock
from .errors import IndiaMarketError, ReadOnlySessionError, UngatedHistoryError
from .instruments import InstrumentMaster
from .ledger import PaperLedger
from .nse_calendar import NSECalendar
from .risk import make_gate
from .settings import Settings
from .store import write_json


def banner_lines(master, charges, now):
    """Warnings that must appear at the top of every command's output while data is unverified."""
    lines = []
    problem = master.verification_problem(now)
    if problem:
        code, why = problem
        # say it once: some reasons already state that no real source is enabled
        none_enabled = ("" if "no permitted real NSE instrument source" in why
                        else " No permitted real NSE instrument source is currently enabled.")
        lines.append("*** INSTRUMENT DATA NOT VERIFIED [%s]: %s. Paper orders are refused.%s ***"
                     % (code, why, none_enabled))
    note = charges.disclosure()
    if note:
        lines.append("*** " + note + " ***")
    if master.disclosure():
        lines.append("*** " + master.disclosure() + " ***")
    return lines


def system_now():
    """The real time, for code outside the command lines that needs to stamp a record."""
    return SystemClock().now()


def line_writer(out):
    """The `say` of every India command. A character that `out` cannot encode (the rupee sign on an ASCII terminal)
    is written as a backslash escape instead of raising: a command that has already saved something must not fail
    while reporting it, and a refusal must keep its own exit code. Only the encoding error is handled; any other
    failure to write is raised as before."""
    def say(text=""):
        line = text + "\n"
        try:
            out.write(line)
        except UnicodeEncodeError:
            out.write(line.encode("ascii", "backslashreplace").decode("ascii"))
    return say


def footer_line(charges):
    """Repeated after any figures computed from the rates, so it is the last thing read as well."""
    if charges.disclosure():
        return "NOTE: every charge, break-even and P&L figure above is an ESTIMATE from UNVERIFIED rates."
    return ""


# ---- environment loading for the skill tools ---------------------------------------------------

DEFAULT_DIR = os.path.join("trader", "india")


def add_common_args(p):
    p.add_argument("--dir", default=DEFAULT_DIR, help="working folder (default %(default)s)")
    p.add_argument("--ledger", help="paper ledger file (default: ledger.json in --dir)")
    p.add_argument("--config", help="your rules (default: config.json in --dir, else built-in defaults)")
    p.add_argument("--calendar", help="NSE calendar JSON (default: the one shipped with india_market)")
    p.add_argument("--instruments", help="instrument master JSON (default: the SAMPLE, which is refused for orders)")
    p.add_argument("--charges", help="charges JSON (default: the shipped, unverified rates)")
    p.add_argument("--now", help='pretend it is this IST time, e.g. "2026-12-17 10:15" (replay / testing)')


class Env(object):
    """Everything a tool needs, loaded once. The calendar is loaded only on request."""

    def __init__(self, args, clock=None):
        # --now pins a replay time, and a pinned time can never record anything: such a session is READ-ONLY.
        # Without it the clock is the real one (SystemClock); a clock is only ever injected by tests.
        self.read_only = bool(args.now)
        self.clock = FixedClock(args.now) if args.now else (clock or SystemClock())
        self.now = self.clock.now()
        self.dir = args.dir
        self.master = InstrumentMaster.from_file(args.instruments)
        self.charges = ChargesConfig.from_file(args.charges)
        self.config_path = args.config or os.path.join(args.dir, "config.json")
        self.settings, self.settings_defaulted = Settings.from_file(self.config_path)
        self.ledger_path = args.ledger or os.path.join(args.dir, "ledger.json")
        self.calendar_path = args.calendar

    def require_writable(self, what):
        """Every file the India tools write goes through here. A session started with --now is read-only."""
        if self.read_only:
            raise ReadOnlySessionError("this session was started with --now, so it is read-only: %s is not allowed. "
                                       "Nothing was written. Run without --now to write files (or add --no-write / "
                                       "leave out --write to only look)." % what)

    def write_json(self, path, obj, what="writing a file"):
        """The only way a tool saves a state file (proposals, risk log). Refused in a read-only session."""
        self.require_writable("%s (%s)" % (what, path))
        write_json(path, obj)

    def calendar(self):
        if getattr(self, "_calendar", None) is None:
            self._calendar = NSECalendar.from_file(self.calendar_path)
        return self._calendar

    def open_ledger(self, missing_ok=False):
        """THE way tools open the paper ledger. The ledger comes back carrying the risk gate, so any entry
        recorded through it is re-checked by the risk rules at the moment it is recorded."""
        if not os.path.exists(self.ledger_path):
            if missing_ok:
                return None
            raise IndiaMarketError("no paper ledger at %s: create one with  python3 -m india_market init --cash 1000"
                                   % self.ledger_path)
        # One clock for the gate and the ledger. Any problem building either raises: this never returns a ledger
        # that is ungated, unclocked or on a different clock. Under --now the ledger is read-only.
        gate = make_gate(self.settings, self.charges, self.master, self.calendar(), self.clock)
        ledger = PaperLedger.load(self.ledger_path, self.calendar(), self.master, self.charges, entry_gate=gate,
                                  clock=self.clock, read_only=self.read_only)
        ungated = ledger.ungated_trades()
        if ungated:
            raise UngatedHistoryError(
                "%s holds %d trade(s) recorded without the risk gate and the authoritative clock (%s). The "
                "trading tools will not use it, because its risk history cannot be trusted. Inspect it with "
                "`python3 -m india_market portfolio` or start a new ledger with init."
                % (self.ledger_path, len(ungated), ", ".join(ungated[:5]) + (", ..." if len(ungated) > 5 else "")))
        return ledger

    def banners(self):
        lines = banner_lines(self.master, self.charges, self.now)
        if self.settings_defaulted:
            lines.append("note: no config file at %s, so the built-in default rules are in use" % self.config_path)
        return lines
