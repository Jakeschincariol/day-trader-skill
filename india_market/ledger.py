"""Local paper-trading ledger: simulated cash, holdings, trades and P&L.

This is a bookkeeper, not a trading connection. Safety is enforced here in code:

* Paper mode is the only mode. The state always carries paper=True, a file that
  says otherwise will not load, and no function takes a setting for it.
* Cash only: a buy must be fully paid from cash (charges included). There is no
  margin, no leverage and no short selling: a sell needs shares you hold.
* Cash equities on NSE, series EQ, with no surveillance flag, known to the
  instrument master. Futures, options, indices, BSE and unknown tickers are refused.
* Orders only fill inside a confirmed trading session, on the tick grid, at a
  fresh price, and never earlier than the previous trade.
* No network, no credentials: nothing here imports a network module, and a
  ledger file containing credential-looking keys will not load.
* Every refusal raises OrderRejected and leaves the ledger untouched (the
  refusal is only logged).
* Entry gate: a ledger opened through the sanctioned loader (runtime.Env.open_ledger) carries a risk
  gate. Every BUY on such a ledger must declare its stop, target and proposal fingerprint (`plan`), is
  re-checked by the risk engine at the moment it is recorded, and stores that plan with the trade, so the
  real stop of every open position is known. The gate is fixed at construction; it has no setter.
* Time authority: a gated ledger must also carry the same injected clock as its gate, or it will not be
  built (there is no silent fallback to an ungated or unclocked ledger). On a clocked ledger the time an
  order is judged and recorded at is the CLOCK's, never the caller's: an `at` more than CLOCK_TOLERANCE
  (5 s) from the clock is refused, for buys, sells and square-offs alike.
* Integrity (Phase A): load() and save() run strict checks (exact fields and types, then a full replay of the
  trade history, see integrity.py), so a malformed or edited file is refused and an inconsistent state is never
  written. Every recorded trade is also noted as GATED (a buy through the risk gate, a sell on a clocked
  ledger) or UNGATED in the file's `integrity` block; Env.open_ledger refuses a ledger with ungated trades.
  A file without that block is a LEGACY v1 file: it loads, but every write is refused until it is migrated.
  `state` returns a copy: nothing outside this class can change cash, holdings or trades.
* Journal (Phase B): every save is one hash-chained, fsynced TRANSACTION appended to `ledger.journal` (see
  journal.py) before the snapshot `ledger.json` is replaced. Every load checks that the snapshot is exactly
  what the committed journal says; a save under the exclusive commit lock refuses (StaleLedgerError) if another
  session committed since this one loaded; a crash leaves one of the documented states, which only the explicit
  `recover` command resolves. A file with integrity records but no journal is read-only until migrated.
* Read-only ledgers (read_only=True, used for sessions started with --now) refuse buy, sell, square-off
  and save with ReadOnlyLedgerError, before anything is checked or logged, so nothing at all changes.

Nothing is ever sent anywhere. Money is Decimal; times are IST.
"""

import copy
import datetime as _dt
import errno
import hashlib
import json
import os
import re
import stat
import tempfile
from decimal import Decimal

from .charges import BUY, DELIVERY, INTRADAY, PRODUCTS, SELL, COMPONENTS, UNVERIFIED_SHORT, leg_charges
from .clock import CLOCK_TOLERANCE, clock_now, require_clock, to_ist
from .errors import (ChainlessLedgerError, ChargesError, ClockError, InstrumentError, JournalCorruptError,
                     JournalMismatchError, LedgerCommitError, LedgerError, LegacyLedgerError, MoneyError,
                     OrderRejected, ReadOnlyLedgerError, RecoveryRequiredError, StaleLedgerError, SymbolError,
                     UnknownInstrument)
from .filelock import FileLock, consistent_read
from .integrity import (INTEGRITY_VERSION, JOURNAL_BLOCK_VERSION, check_replay, check_structure, history_of,
                        rebuild_state, reconcile)
from .journal import (ZERO_HASH, append as journal_append, build_transaction, parse as parse_journal, read_journal,
                      sync, sync_dir, to_bytes)
from .money import D, apportion, format_inr, is_on_tick, paise
from .symbols import parse_symbol

SCHEMA = 1
JOURNAL_SUFFIX, LOCK_SUFFIX = ".journal", ".lock"
DEFAULT_LEDGER_PATH = os.path.join("trader", "india", "ledger.json")
MAX_REJECTIONS = 200
MAX_NOTE = 200

_CREDENTIAL_KEY = re.compile(
    r"(api[_-]?key|secret|token|passw|totp|credential|authori[sz]ation|bearer|session[_-]?id|client[_-]?id)", re.I)
_DEC_KEYS = frozenset(["starting_cash", "cash", "charges_paid", "realised_pnl", "buy_price", "buy_charges",
                       "buy_charges_open", "price", "turnover", "charges_total", "cash_after"])
_ZERO = Decimal("0.00")


# ---- (de)serialisation -------------------------------------------------------------

def _encode(obj):
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, dict):
        return dict((k, _encode(v)) for k, v in obj.items())
    if isinstance(obj, (list, tuple)):
        return [_encode(v) for v in obj]
    return obj


def _decode(obj, key=None):
    if isinstance(obj, dict):
        if key == "charges":
            return dict((k, D(v)) for k, v in obj.items())
        return dict((k, _decode(v, k)) for k, v in obj.items())
    if isinstance(obj, list):
        return [_decode(v, key) for v in obj]
    if key in _DEC_KEYS and isinstance(obj, str):
        return D(obj)
    return obj


def _scan_for_credentials(obj, trail=""):
    """A ledger holds money and trades, never secrets. Refuse any file that does."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if _CREDENTIAL_KEY.search(str(k)):
                raise LedgerError("ledger file has a credential-like field %r%s; this ledger never stores "
                                  "secrets, so it will not load" % (k, trail))
            _scan_for_credentials(v, trail + "/" + str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _scan_for_credentials(v, "%s[%d]" % (trail, i))


def _no_duplicate_fields(pairs):
    """A repeated field in the file is refused: json would silently keep the last value."""
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("the ledger file repeats the field %r" % key)
        out[key] = value
    return out


def _no_json_constants(name):
    raise ValueError("the ledger file contains the non-standard JSON value %s" % name)


def _clean_note(note):
    """Free text is stored as inert text only: printable, one line, length-capped."""
    text = "".join(ch if ch.isprintable() else " " for ch in str(note or ""))
    return " ".join(text.split())[:MAX_NOTE]


def _read_bytes(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError as exc:
        raise LedgerError("cannot read ledger %s: %s" % (path, exc))


def _read_state(path, data=None):
    data = _read_bytes(path) if data is None else data
    try:
        raw = json.loads(data.decode("utf-8"), object_pairs_hook=_no_duplicate_fields,
                         parse_constant=_no_json_constants)
    except ValueError as exc:                              # includes UnicodeDecodeError
        raise LedgerError("cannot read ledger %s: %s" % (path, exc))
    _scan_for_credentials(raw)
    try:
        return _decode(raw)
    except (MoneyError, ValueError, TypeError, AttributeError) as exc:
        raise LedgerError("ledger file has a bad amount: %s" % exc)


def _decode_history(history):
    """The journal's plain text back into the ledger's Decimals (so it can be compared with the snapshot)."""
    try:
        g = dict(history["genesis"])
        g["starting_cash"] = D(g["starting_cash"])
        return {"genesis": g, "trades": [_decode(t) for t in history["trades"]], "ungated": history["ungated"],
                "rejections": history["rejections"]}
    except (MoneyError, ValueError, TypeError, AttributeError, KeyError) as exc:
        raise JournalCorruptError("journal: an event holds a bad amount or field (%s)" % exc)


# ---- verified copies of evidence ---------------------------------------------------

# what link(2) reports where hard links are not available
_NO_HARD_LINKS = frozenset([errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.EXDEV, errno.EMLINK])

def _checkpoint(name):
    """Does nothing. The tests replace it to end a process at an exact step of recover or migrate."""


def _write_all(fd, data):
    """os.write may write less than it was given (a nearly full disk, a size limit): keep going until it is all
    written, or raise."""
    view, done = memoryview(data), 0
    while done < len(data):
        n = os.write(fd, view[done:])
        if n <= 0:
            raise OSError("short write: %d of %d bytes written" % (done, len(data)))
        done += n


def _holds_exactly(path, data, durable):
    """True if `path`, opened afresh without following a link, is a regular file holding exactly `data`.
    With durable=True the file is also flushed to stable storage."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size != len(data):
            return False
        chunks = []
        while True:
            block = os.read(fd, 1 << 20)
            if not block:
                break
            chunks.append(block)
        if b"".join(chunks) != data:
            return False
        if durable:
            sync(fd)
        return True
    finally:
        os.close(fd)


def _save_copy(target, data):
    """Create `target` holding exactly `data`, durably and without ever replacing anything, or raise
    LedgerCommitError. The bytes are written to a temporary file, flushed and read back, and only then published
    with os.link, which the operating system refuses if the name is taken, whoever took it: an existing file is
    never modified, lock or no lock. There is no other way of publishing: where hard links do not work, this fails.
    A temporary file that never became a verified copy is removed. A verified one is removed only after it has been
    published durably; if publication fails it is kept, and the error names it."""
    folder = os.path.dirname(os.path.abspath(target))
    tmp, verified = None, False
    try:
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".copy-", suffix=".tmp")     # owner-only permissions
        try:
            _checkpoint("copy_created")
            _write_all(fd, data)
            _checkpoint("copy_written")
            sync(fd)
        finally:
            os.close(fd)
        if not _holds_exactly(tmp, data, durable=False):
            raise OSError("the copy read back differently from what was written")
        verified = True
        _checkpoint("copy_verified")
        os.link(tmp, target)                                  # atomic; never replaces
        _checkpoint("copy_published")
        sync_dir(folder)
        if not _holds_exactly(target, data, durable=True):
            raise OSError("the published copy does not hold the expected bytes")
        _checkpoint("copy_durable")
        try:
            os.remove(tmp)                                    # the second name of a published copy
        except OSError:
            pass                                              # harmless; the evidence is already safe
        sync_dir(folder)
    except OSError as exc:
        why = str(exc)
        if exc.errno == errno.EEXIST:
            why = "that name is already taken; the file there was not modified"
        elif exc.errno in _NO_HARD_LINKS:
            why = ("%s: this filesystem may not support hard links, which are required so that no file can be "
                   "overwritten. There is no fallback; keep the ledger on a filesystem that supports them" % exc)
        kept = ""
        if verified and os.path.lexists(tmp):
            kept = " A complete, verified copy is kept as %s." % tmp
        raise LedgerCommitError("could not save a complete, verified copy as %s (%s). The file being copied was "
                                "not changed.%s" % (target, why, kept))
    finally:
        if tmp is not None and not verified:
            try:
                os.remove(tmp)                                # partial or unverified: not evidence
            except OSError:
                pass


# ---- the ledger ----------------------------------------------------------------------

class PaperLedger(object):
    def __init__(self, state, calendar, master, charges, path=None, max_price_age_seconds=120, entry_gate=None,
                 clock=None, read_only=False):
        self._validate_wiring(entry_gate, clock)
        self._state = copy.deepcopy(state)          # a private copy: the caller's dict is not an alias into the ledger
        self._entry_gate = entry_gate
        self._clock = clock
        self._read_only = bool(read_only)
        self.calendar, self.master, self.charges, self.path = calendar, master, charges, path
        self.max_price_age = _dt.timedelta(seconds=int(max_price_age_seconds))
        self._check_shape()
        self._legacy = "integrity" not in self._state
        self._chained = (not self._legacy) and "journal" in self._state
        self._committed_state = copy.deepcopy(self._state)    # the last state known to be committed (rollback point)
        self._staged_rejections = []
        self._pending_snapshot = False                         # journal committed, snapshot write failed: retry only
        self.recovery = None                                   # a dict when the files are in a documented crash state

    # ---- construction / persistence ----
    @staticmethod
    def _validate_wiring(entry_gate, clock):
        """The same rules for __init__, create and load. A gate with no usable clock, a gate that is not one
        built by make_gate, or a gate and ledger on different clocks is an error here, never a quiet downgrade."""
        if clock is not None:
            require_clock(clock)
        if entry_gate is None:
            return
        if not callable(entry_gate):
            raise LedgerError("entry_gate must be the gate built by make_gate; got %r" % (entry_gate,))
        if clock is None:
            raise LedgerError("a ledger with a risk gate needs the authoritative clock too (clock=...); it will not "
                              "run gated without one, and it will not fall back to ungated")
        if getattr(entry_gate, "clock", None) is not clock:
            raise LedgerError("the risk gate and the ledger must share one clock object (build the gate with the "
                              "clock you give the ledger)")

    @classmethod
    def create(cls, starting_cash, created_at, calendar, master, charges, path=None, max_price_age_seconds=120,
               entry_gate=None, clock=None, read_only=False):
        cls._validate_wiring(entry_gate, clock)
        try:
            cash = paise(starting_cash)
        except MoneyError as exc:
            raise LedgerError("starting cash: %s" % exc)
        if cash <= 0:
            raise LedgerError("starting cash must be positive")
        state = {"schema": SCHEMA, "paper": True, "currency": "INR", "created_at": to_ist(created_at).isoformat(),
                 "starting_cash": cash, "cash": cash, "charges_paid": _ZERO, "realised_pnl": _ZERO,
                 "lots": [], "trades": [], "rejections": [], "dp_charged": [], "counters": {"trade": 0, "lot": 0},
                 "integrity": {"version": INTEGRITY_VERSION, "ungated_trades": []},
                 "journal": {"version": JOURNAL_BLOCK_VERSION, "generation": 0, "events": 0, "head": ZERO_HASH}}
        return cls(state, calendar, master, charges, path, max_price_age_seconds, entry_gate, clock, read_only)

    @staticmethod
    def journal_path(path):
        return os.path.splitext(path)[0] + JOURNAL_SUFFIX

    @staticmethod
    def lock_path(path):
        return os.path.splitext(path)[0] + LOCK_SUFFIX

    @classmethod
    def load(cls, path, calendar, master, charges, max_price_age_seconds=120, entry_gate=None, clock=None,
             read_only=False):
        cls._validate_wiring(entry_gate, clock)
        state, jview = consistent_read(cls.lock_path(path), lambda: (_read_state(path),         # a consistent pair;
                                                                      read_journal(cls.journal_path(path))))   # creates nothing
        ledger = cls(state, calendar, master, charges, path, max_price_age_seconds, entry_gate, clock, read_only)
        ledger.verify()
        ledger._attach_journal(jview)
        if ledger.recovery and not read_only:
            raise RecoveryRequiredError(
                "%s: %s. A session that can write will not open it. Look at what happened with "
                "`python3 -m india_market recover` (a dry run); `recover --apply` resolves it. Nothing was changed."
                % (path, ledger.recovery["summary"]))
        return ledger

    def _attach_journal(self, jview):
        """Check the verified snapshot against the verified journal. Raises on any inconsistency; records a
        documented benign crash state in self.recovery (never repaired here)."""
        if not self._chained:
            if jview is not None:
                raise JournalMismatchError("a journal file exists beside a snapshot that has no journal block "
                                           "(a legacy or pre-journal file): the files do not belong together")
            return
        if jview is None:
            raise JournalMismatchError("the snapshot says it has a journal but there is none (deleted or moved?)")
        j = self._state["journal"]
        rec = jview.commits.get(j["head"])
        if rec is None or rec["generation"] != j["generation"] or rec["events"] != j["events"]:
            if j["generation"] > jview.generation:
                raise JournalMismatchError("the snapshot is AHEAD of the journal (snapshot generation %d, journal "
                                           "%d): the journal was truncated, replaced or rolled back"
                                           % (j["generation"], jview.generation))
            raise JournalMismatchError("the snapshot's journal head is not a commit in the journal: the files do "
                                       "not belong together")
        reconcile(self._state, _decode_history(history_of(jview.committed[:rec["events"]], MAX_REJECTIONS)))
        ahead = jview.generation - j["generation"]
        if not ahead and not jview.has_tail:
            return
        parts = []
        if ahead:
            parts.append("the snapshot is %d committed transaction(s) behind the journal" % ahead)
            full = _decode_history(history_of(jview.committed, MAX_REJECTIONS))
            block = {"version": JOURNAL_BLOCK_VERSION, "generation": jview.generation,
                     "events": len(jview.committed), "head": jview.head}
            new = rebuild_state(full, block, SCHEMA)
            check = PaperLedger(new, self.calendar, self.master, self.charges, self.path, read_only=True)
            check.verify()
            self._state = new                          # what the committed journal says (read-only sessions show it)
            self._committed_state = copy.deepcopy(new)
        if jview.tail_events:
            parts.append("the journal ends with an incomplete transaction of %d line(s) that was never committed"
                         % len(jview.tail_events))
        if jview.fragment:
            parts.append("the journal ends with a torn fragment of %d byte(s)" % len(jview.fragment))
        self.recovery = {"ahead": ahead, "uncommitted_lines": len(jview.tail_events),
                         "fragment_bytes": len(jview.fragment), "summary": "; ".join(parts)}

    def _refuse_if_read_only(self, what):
        if not self._legacy and not self._chained:
            raise ChainlessLedgerError("this ledger file has integrity records but no hash chain or journal (it was "
                                       "written before Phase B), so it is read-only: %s is not allowed. Nothing was "
                                       "changed. Migrate it explicitly with `python3 -m india_market migrate`." % what)
        if self._legacy:
            raise LegacyLedgerError("this ledger file predates integrity records (a legacy v1 file), so it is "
                                    "read-only: %s is not allowed. Nothing was changed. It can be read, but it cannot "
                                    "be written until it is migrated (see `python3 -m india_market migrate`; a "
                                    "legacy file with trades cannot be migrated); otherwise create a new one with init." % what)
        if self._pending_snapshot and what != "saving":
            raise LedgerCommitError("the last save is committed in the journal but its snapshot was not written: "
                                    "%s is not allowed until save() succeeds (or `recover` is run)" % what)
        if self._read_only:
            raise ReadOnlyLedgerError("this ledger is read-only (a session started with --now): %s is not allowed. "
                                      "Nothing was changed. Run without --now to record paper trades." % what)
        if self.recovery:
            raise RecoveryRequiredError("the ledger files are in a crash state (%s): %s is not allowed until the "
                                        "explicit `recover` command resolves it" % (self.recovery["summary"], what))

    @property
    def generation(self):
        return self._committed_state["journal"]["generation"] if self._chained else 0

    @property
    def head(self):
        return self._committed_state["journal"]["head"] if self._chained else None

    def _staged_events(self):
        s, base = self._state, self._committed_state
        fresh = base["journal"]["generation"] == 0
        ungated = set(s["integrity"]["ungated_trades"])
        events = []
        if fresh:
            events.append(("genesis", {"schema": s["schema"], "paper": True, "currency": "INR",
                                                        "created_at": s["created_at"],
                                                        "starting_cash": s["starting_cash"]}))
        for rec in self._staged_rejections:
            events.append(("rejection", {"rejection": rec}))
        for t in s["trades"][len(base["trades"]):]:
            events.append(("trade", {"trade": t, "gated": t["id"] not in ungated}))
        return events, fresh

    def save(self):
        """Commit what changed as ONE journal transaction, then replace the snapshot. Under the exclusive lock the
        files are re-verified and the ledger must still be at the generation this session loaded; otherwise
        StaleLedgerError and nothing is written. A failure leaves memory at the last committed state."""
        self._refuse_if_read_only("saving")
        if not self.path:
            raise LedgerError("this ledger has no file path")
        self.verify()                                  # never write a state that would not load again
        events, fresh = self._staged_events()
        if not events and not self._pending_snapshot:
            return                                     # nothing changed since the last commit
        folder = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(folder, exist_ok=True)
        phase = "prepare"
        try:
            with FileLock(self.lock_path(self.path), exclusive=True, create=True):
                jpath = self.journal_path(self.path)
                if self._pending_snapshot:
                    self._check_pending(jpath)
                    phase = "snapshot"
                else:
                    view = self._check_disk(jpath, fresh)
                    prev, seq, tx, size = (view.head, len(view.committed), view.generation, view.size) if view \
                        else (ZERO_HASH, 0, 0, 0)
                    lines = build_transaction(prev, seq, tx, "genesis" if fresh else "save", events,
                                              view.last_time if view else None)
                    phase = "journal"
                    journal_append(jpath, to_bytes(lines), size, create_new=view is None)
                    self._state["journal"] = {"version": JOURNAL_BLOCK_VERSION, "generation": tx + 1,
                                              "events": seq + len(lines), "head": lines[-1]["hash"]}
                    phase = "snapshot"
                self._write_snapshot(folder)
        except BaseException as exc:
            if phase == "snapshot":
                self._committed_state = copy.deepcopy(self._state)     # the journal holds it: this IS the committed state
                self._staged_rejections, self._pending_snapshot = [], True
                if isinstance(exc, Exception) and not isinstance(exc, LedgerCommitError):
                    raise LedgerCommitError("the transaction is COMMITTED in the journal but the snapshot file could "
                                            "not be written (%s). Call save() again, or run `recover`; the ledger "
                                            "will not accept new orders until the snapshot is written." % (exc,))
            else:
                self._state = copy.deepcopy(self._committed_state)    # nothing committed: forget the unsaved changes
                self._staged_rejections = []
            raise
        self._committed_state = copy.deepcopy(self._state)
        self._staged_rejections, self._pending_snapshot = [], False

    def _check_disk(self, jpath, fresh):
        """Under the lock: verify what is on disk and that it is exactly what this session started from."""
        if fresh:
            if os.path.lexists(self.path) or os.path.lexists(jpath):
                raise LedgerError("%s or its journal already exists; a new ledger will not be written over it "
                                  "(nothing was changed)" % self.path)
            return None
        disk = _read_state(self.path)
        view = read_journal(jpath)
        twin = PaperLedger(disk, self.calendar, self.master, self.charges, self.path, read_only=True)
        twin.verify()
        twin._attach_journal(view)
        if twin.recovery:
            raise RecoveryRequiredError("the ledger files are in a crash state (%s); run `recover`. Nothing was "
                                        "written." % twin.recovery["summary"])
        base = self._committed_state["journal"]
        if not twin._chained or twin._state["journal"] != base:
            raise StaleLedgerError("the ledger changed on disk since this session loaded it (it was at generation "
                                   "%d, it is now at %d). Nothing was written and nothing was merged: reload and "
                                   "decide again." % (base["generation"], view.generation))
        return view

    def _check_pending(self, jpath):
        """Retrying a snapshot write whose transaction is already committed: the journal must hold exactly that."""
        view = read_journal(jpath)
        mine = self._state["journal"]
        if view is None or view.has_tail or view.head != mine["head"] or view.generation != mine["generation"]:
            raise StaleLedgerError("the journal is no longer at the transaction this session committed; the "
                                   "snapshot is not written. Run `recover` (dry run) to see the state.")
        reconcile(self._state, _decode_history(history_of(view.committed, MAX_REJECTIONS)))

    def _write_snapshot(self, folder):
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".ledger-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(_encode(self._state), fh, indent=2, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
            sync_dir(folder)
        except Exception:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise

    # ---- explicit maintenance: inspect / recover / migrate (never run by a trading session) ----
    @classmethod
    def inspect(cls, path, calendar, master, charges):
        """Read-only report on the files (verify command). Raises on any inconsistency; creates nothing."""
        led = cls.load(path, calendar, master, charges, read_only=True)
        kind = "legacy (v1, read-only)" if led._legacy else "chainless (Phase A, read-only)" if not led._chained \
            else "chained"
        rep = {"kind": kind, "trades": len(led._state["trades"]), "rejections": len(led._state["rejections"]),
               "recovery": led.recovery, "ungated_trades": led.ungated_trades()}
        if led._chained:
            j = led._state["journal"]
            rep.update(generation=j["generation"], events=j["events"], head=j["head"])
        folder = os.path.dirname(os.path.abspath(path))
        rep["stray_temp_files"] = sorted(f for f in os.listdir(folder) if f.startswith(".ledger-") and f.endswith(".tmp"))
        return rep

    @classmethod
    def check_pair(cls, state, jview, path, calendar, master, charges):
        """The load checks on a snapshot state and journal already in memory (used by backups). Reads and writes no
        file. Raises on any inconsistency; returns None for a chained pair at the journal's head with no tail, else
        the reason it is not one. `jview` is None if there is no readable journal."""
        led = cls(state, calendar, master, charges, path, read_only=True)
        led.verify()
        if not led._chained:
            return "a legacy or chainless ledger: it has no hash chain"
        if jview is not None:
            led._attach_journal(jview)
            if led.recovery:
                return "%s; run `recover` first for a valid backup" % led.recovery["summary"]
        return None

    @classmethod
    def recover(cls, path, calendar, master, charges, apply=False):
        """Resolve the two documented benign crash states, and only those:
          (1) complete COMMITTED journal transactions the snapshot never got: roll the snapshot forward;
          (2) an incomplete transaction / torn fragment after the last commit: move those bytes, untouched, into a
              quarantine file next to the journal, then cut the journal back to its last commit.
        A dry run (the default) changes nothing and creates nothing. Anything else is refused."""
        lock, jpath = cls.lock_path(path), cls.journal_path(path)

        def run():
            state = _read_state(path)
            jview = read_journal(jpath)
            led = cls(state, calendar, master, charges, path, read_only=True)
            led.verify()
            if not led._chained:
                raise LedgerError("only a chained ledger can be recovered (this one is %s)"
                                  % ("legacy" if led._legacy else "chainless; use migrate"))
            led._attach_journal(jview)
            if not led.recovery:
                return {"needed": False, "applied": False, "summary": "nothing to recover: the snapshot and the "
                        "journal agree and there is no uncommitted tail"}
            rec = dict(led.recovery)
            new_trades = [t["id"] for t in led._state["trades"][len(state["trades"]):]]
            report = {"needed": True, "applied": False, "summary": rec["summary"], "roll_forward_trades": new_trades,
                      "uncommitted_lines": rec["uncommitted_lines"], "fragment_bytes": rec["fragment_bytes"],
                      "quarantine_file": None}
            if not apply:
                return report
            if jview.has_tail:
                tail = jview.tail_bytes()
                digest = hashlib.sha256(tail).hexdigest()[:12]
                base, n = "%s.quarantine-tx%d-%s" % (jpath, jview.generation, digest), 1
                target = base
                while os.path.lexists(target):
                    n += 1
                    target = "%s-%d" % (base, n)
                _save_copy(target, tail)                  # complete and verified BEFORE anything is cut off
                _checkpoint("before_truncate")
                try:
                    fd = os.open(jpath, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0))
                    try:
                        if os.fstat(fd).st_size != jview.size:
                            raise OSError("the journal changed size while it was locked")
                        os.ftruncate(fd, jview.committed_end)
                        _checkpoint("truncated")
                        sync(fd)
                    finally:
                        os.close(fd)
                except OSError as exc:
                    raise LedgerCommitError("the uncommitted bytes are saved completely in %s, but cutting back the "
                                            "journal did not finish (%s). Run recover again." % (target, exc))
                report["quarantine_file"] = target
            if rec["ahead"]:
                led._write_snapshot(os.path.dirname(os.path.abspath(path)))
            report["applied"] = True
            return report
        return cls._maintain(lock, apply, run)

    @staticmethod
    def _maintain(lock, apply, run):
        """--apply runs as a writer. A dry run reads like any other reader and creates nothing."""
        if not apply:
            return consistent_read(lock, run)
        with FileLock(lock, exclusive=True, create=True):
            return run()

    @classmethod
    def migrate(cls, path, calendar, master, charges, apply=False):
        """Turn a legacy-with-no-trades or a Phase A (chainless) ledger into a chained one, explicitly. The first
        transaction records the SHA-256 of the file it came from; history before it is vouched for only by the
        Phase A checks. A legacy v1 file WITH trades cannot be migrated (its entries cannot be attributed). The
        original is copied to <path>.pre-migration first, complete and verified, and never deleted. An existing
        file of that name is used only if it holds exactly the original's bytes; otherwise migration refuses and
        leaves it alone. Dry run unless apply=True."""
        lock, jpath = cls.lock_path(path), cls.journal_path(path)
        folder = os.path.dirname(os.path.abspath(path))

        def run():
            data = _read_bytes(path)
            sha = hashlib.sha256(data).hexdigest()
            state = _read_state(path, data)
            led = cls(state, calendar, master, charges, path, read_only=True)
            led.verify()
            if led._chained:
                raise LedgerError("this ledger is already chained; there is nothing to migrate")
            if led._legacy and (state["trades"] or state["rejections"]):
                raise LedgerError("this is a legacy v1 file with recorded history: its entries cannot be attributed "
                                  "to the risk gate, so it cannot become a writable ledger. It stays readable. Start "
                                  "a new ledger with init.")
            jview = read_journal(jpath)
            resume = False
            if jview is not None:
                first = jview.committed[1] if jview.committed else None
                if first is None or first["kind"] != "migration" or first["data"]["source_sha256"] != sha \
                        or jview.generation != 1 or jview.has_tail:
                    raise JournalMismatchError("a journal already exists beside this unmigrated snapshot and is not "
                                               "this snapshot's own migration: refusing to touch either")
                resume = True
            new = copy.deepcopy(state)
            if led._legacy:
                new["integrity"] = {"version": INTEGRITY_VERSION, "ungated_trades": []}
            ungated = set(new["integrity"]["ungated_trades"])
            events = [("migration", {"schema": new["schema"], "paper": True, "currency": "INR",
                                                        "created_at": new["created_at"],
                                                        "starting_cash": new["starting_cash"],
                                                        "source_sha256": sha, "source_trades": len(new["trades"])})]
            events += [("rejection", {"rejection": r}) for r in new["rejections"]]
            events += [("trade", {"trade": t, "gated": t["id"] not in ungated}) for t in new["trades"]]
            lines = build_transaction(ZERO_HASH, 0, 0, "migration", events)
            new["journal"] = {"version": JOURNAL_BLOCK_VERSION, "generation": 1, "events": len(lines),
                              "head": lines[-1]["hash"]}
            check = cls(new, calendar, master, charges, path, read_only=True)
            check.verify()
            check._attach_journal(parse_journal(to_bytes(lines)))
            if resume and jview.head != lines[-1]["hash"]:
                raise JournalMismatchError("the existing journal is not the migration of this snapshot")
            report = {"applied": False, "resume": resume, "trades": len(new["trades"]), "source_sha256": sha,
                      "backup_file": path + ".pre-migration", "kind": "legacy" if led._legacy else "chainless"}
            backup = path + ".pre-migration"
            have_backup = os.path.lexists(backup)
            if have_backup:
                try:
                    complete = _holds_exactly(backup, data, durable=apply)
                    if complete and apply:
                        sync_dir(folder)
                except OSError as exc:
                    raise LedgerError("%s exists but cannot be checked (%s). Nothing was changed. Keep it, move it "
                                      "aside and run migrate again." % (backup, exc))
                if not complete:
                    raise LedgerError("%s already exists and is not an exact copy of this ledger file (partial, "
                                      "edited or from another ledger). It is not trusted and not overwritten. "
                                      "Nothing was changed. Keep it, move it aside and run migrate again." % backup)
            if not apply:
                return report
            if not have_backup:
                _save_copy(backup, data)
            _checkpoint("backup_ready")
            if not resume:
                fd, tmp = tempfile.mkstemp(dir=folder, prefix=".migrate-", suffix=".tmp")
                try:
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(to_bytes(lines))
                        fh.flush()
                        os.fsync(fh.fileno())
                    os.chmod(tmp, 0o600)
                    os.link(tmp, jpath)                         # create-if-absent: never replaces a journal
                finally:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                sync_dir(folder)
            _checkpoint("journal_ready")
            check._write_snapshot(folder)
            report["applied"] = True
            return report
        return cls._maintain(lock, apply, run)

    # ---- integrity ----
    def _check_shape(self):
        s = self._state
        if not isinstance(s, dict):
            raise LedgerError("ledger state must be an object")
        if s.get("paper") is not True:
            raise LedgerError("this ledger is not marked paper=true; it is refused (paper trading only)")
        if type(s.get("schema")) is not int or s["schema"] != SCHEMA or s.get("currency") != "INR":
            raise LedgerError("unsupported ledger schema or currency")
        for key in ("starting_cash", "cash", "charges_paid", "realised_pnl"):
            if not isinstance(s.get(key), Decimal):
                raise LedgerError("ledger field %s is missing or not an amount" % key)
        for key in ("lots", "trades", "rejections", "dp_charged"):
            if not isinstance(s.get(key), list):
                raise LedgerError("ledger field %s is missing" % key)
        if not isinstance(s.get("counters"), dict):
            raise LedgerError("ledger counters are missing")
        if s["cash"] < 0:
            raise LedgerError("cash is negative; margin does not exist here")

    @property
    def state(self):
        """A COPY of the ledger's state, for reading and comparing. Changing it changes nothing in the ledger."""
        return copy.deepcopy(self._state)

    @property
    def legacy(self):
        """True for a v1 file with no integrity block: readable, never writable until migrated."""
        return self._legacy

    def ungated_trades(self):
        """Ids of trades recorded without the risk gate / authoritative clock (empty for a legacy file, whose
        history cannot be attributed)."""
        return [] if self._legacy else list(self._state["integrity"]["ungated_trades"])

    def _note_provenance(self, trade_id, gated):
        if not gated:
            self._state["integrity"]["ungated_trades"].append(trade_id)

    def verify(self):
        """Strict structure, then recompute cash, charges and realised P&L from the trade history and compare,
        then a full replay of the history. Catches hand-edited, malformed or corrupted files."""
        check_structure(self._state, self._legacy, MAX_REJECTIONS, MAX_NOTE)
        s = self._state
        cash, charges, realised = s["starting_cash"], _ZERO, _ZERO
        bought = sold = 0
        for t in s["trades"]:
            if t["side"] == BUY:
                cash -= t["turnover"] + t["charges_total"]
                bought += t["qty"]
            elif t["side"] == SELL:
                cash += t["turnover"] - t["charges_total"]
                sold += t["qty"]
                realised += t["realised_pnl"]
            else:
                raise LedgerError("trade %s has an unknown side" % t.get("id"))
            if sum(t["charges"].get(n, _ZERO) for n in COMPONENTS) != t["charges_total"]:
                raise LedgerError("trade %s: charges do not add up" % t.get("id"))
            charges += t["charges_total"]
        if cash != s["cash"]:
            raise LedgerError("cash does not match the trade history (file edited?): expected %s, found %s"
                              % (cash, s["cash"]))
        if charges != s["charges_paid"] or realised != s["realised_pnl"]:
            raise LedgerError("charges or realised P&L do not match the trade history")
        open_qty = 0
        for lot in s["lots"]:
            if not (0 <= lot["qty_open"] <= lot["qty_orig"]):
                raise LedgerError("lot %s has an impossible open quantity" % lot.get("id"))
            open_qty += lot["qty_open"]
        if sum(l["qty_orig"] for l in s["lots"]) != bought or open_qty != bought - sold:
            raise LedgerError("holdings do not match the trade history")
        check_replay(s, self._legacy)
        return True

    # ---- reading ----
    @property
    def cash(self):
        return self._state["cash"]

    def trades(self, limit=None):
        rows = copy.deepcopy(self._state["trades"])
        return rows[-limit:] if limit else rows

    def rejections(self, limit=None):
        rows = copy.deepcopy(self._state["rejections"])
        return rows[-limit:] if limit else rows

    @property
    def clock(self):
        """The authoritative clock this ledger was built with (None for a bare, low-level ledger). Read-only."""
        return self._clock

    @property
    def read_only(self):
        return self._read_only

    @property
    def entry_gate(self):
        """The risk gate this ledger was opened with (None for a bare, low-level ledger). Read-only."""
        return self._entry_gate

    def open_lots(self):
        """Open lots (copies), each with the plan (stop, target, fingerprint) its entry was recorded with."""
        plans = dict((t["id"], t.get("plan")) for t in self._state["trades"])
        rows = []
        for lot in self._state["lots"]:
            if lot["qty_open"] > 0:
                row = copy.deepcopy(lot)
                row["plan"] = copy.deepcopy(plans.get(lot["trade_id"]))
                rows.append(row)
        return rows

    def holdings(self):
        agg = {}
        for lot in self._state["lots"]:
            if lot["qty_open"] > 0:
                row = agg.setdefault((lot["symbol"], lot["product"]),
                                     {"symbol": lot["symbol"], "product": lot["product"], "qty": 0,
                                      "cost": _ZERO, "buy_charges_open": _ZERO})
                row["qty"] += lot["qty_open"]
                row["cost"] += lot["buy_price"] * lot["qty_open"]
                row["buy_charges_open"] += lot["buy_charges_open"]
        out = []
        for key in sorted(agg):
            row = agg[key]
            row["avg_price"] = (row["cost"] / row["qty"]).quantize(Decimal("0.0001"))
            out.append(row)
        return out

    def summary(self):
        s = self._state
        return {"paper": True, "currency": "INR", "starting_cash": s["starting_cash"], "cash": s["cash"],
                "realised_pnl": s["realised_pnl"], "charges_paid": s["charges_paid"],
                "open_positions": len(self.holdings()), "trades": len(s["trades"]),
                "rejections": len(s["rejections"])}

    def mark_to_market(self, prices):
        """Value the open positions at the prices given (symbol -> price).
        Unrealised P&L is shown gross and net of buy charges still attached
        and the estimated cost of selling now. A held stock with no price is an error."""
        held, lines = self.holdings(), []
        market_value = gross = net = exit_total = _ZERO
        for h in held:
            if h["symbol"] not in prices:
                raise LedgerError("no price given for %s, which you hold" % h["symbol"])
            try:
                p = D(prices[h["symbol"]])
            except MoneyError as exc:
                raise LedgerError("price for %s: %s" % (h["symbol"], exc))
            if p <= 0:
                raise LedgerError("price for %s must be positive" % h["symbol"])
            value = p * h["qty"]
            exit_ch = leg_charges(self.charges, SELL, h["qty"], p, h["product"]).total
            line_gross = value - h["cost"]
            line_net = line_gross - h["buy_charges_open"] - exit_ch
            lines.append({"symbol": h["symbol"], "product": h["product"], "qty": h["qty"], "avg_price": h["avg_price"],
                          "price": p, "value": value, "unrealised_gross": line_gross,
                          "estimated_exit_charges": exit_ch, "unrealised_net": line_net})
            market_value += value
            gross += line_gross
            net += line_net
            exit_total += exit_ch
        s = self._state
        equity = s["cash"] + market_value
        after_exit = equity - exit_total
        return {"charges_verified": self.charges.verified, "disclosure": self.charges.disclosure(),
                "lines": lines, "cash": s["cash"], "market_value": market_value, "equity": equity,
                "equity_after_exit_costs": after_exit, "unrealised_gross": gross, "unrealised_net": net,
                "realised_pnl": s["realised_pnl"], "charges_paid": s["charges_paid"],
                "return_pct": paise((after_exit - s["starting_cash"]) / s["starting_cash"] * 100)}

    # ---- refusals ----
    def _reject(self, code, reason, side=None, symbol=None, at=None):
        log = self._state["rejections"]
        rec = {"time": str(at), "side": side, "symbol": str(symbol), "code": code, "reason": reason}
        log.append(rec)
        self._staged_rejections.append(copy.deepcopy(rec))
        del log[:-MAX_REJECTIONS]
        raise OrderRejected(code, reason)

    def _clocked_moment(self, at, side, symbol):
        """On a clocked ledger: the clock's time, after checking the caller's `at` is within CLOCK_TOLERANCE of
        it. Refusals are logged with the clock's time, never the caller's. Raises OrderRejected."""
        try:
            now = clock_now(self._clock)
        except ClockError as exc:
            self._reject("BAD_TIME", "the authoritative clock is unusable: %s" % exc, side, symbol, None)
        try:
            claimed = to_ist(at)
        except ClockError as exc:
            self._reject("BAD_TIME", str(exc), side, symbol, now)
        if abs(claimed - now) > CLOCK_TOLERANCE:
            self._reject("TIMESTAMP_NOT_AUTHORITATIVE", "the order is dated %s but the clock says %s (more than %d "
                         "seconds apart): the time is taken from the clock, never from the caller"
                         % (claimed.isoformat(), now.isoformat(), CLOCK_TOLERANCE.total_seconds()), side, symbol, now)
        return now

    def _check(self, side, symbol, qty, price, at, product, price_as_of):
        """Every rule an order must pass. Raises OrderRejected; changes nothing else.
        On a clocked ledger `at` only has to agree with the clock; the clock's time is what is used and stored."""
        authoritative = None
        if self._clock is not None:
            authoritative = self._clocked_moment(at, side, symbol)
        elif self._entry_gate is not None:      # unreachable (construction forbids it); kept as a hard stop
            raise LedgerError("internal error: a gated ledger has no clock")
        log_at = authoritative if authoritative is not None else at
        r = lambda code, why: self._reject(code, why, side, symbol, log_at)
        warnings = []
        if not self.charges.verified:
            warnings.append(UNVERIFIED_SHORT)
        if self._state.get("paper") is not True:
            r("NOT_PAPER", "ledger is not in paper mode")
        product = product.upper() if isinstance(product, str) else product
        if product not in PRODUCTS:
            r("BAD_PRODUCT", "product must be INTRADAY or DELIVERY (cash-funded); margin products do not exist here")
        try:
            sym = parse_symbol(symbol)
        except SymbolError as exc:
            r("DERIVATIVE_BLOCKED" if exc.code == "DERIVATIVE" else "BAD_SYMBOL", str(exc))
        if sym.kind != "equity":
            r("INDEX_NOT_TRADABLE", "%s is an index, not a stock" % sym.code)
        if sym.exchange != "NSE":
            r("EXCHANGE_NOT_SUPPORTED", "only NSE is supported for now (got %s)" % sym.exchange)
        try:
            inst = self.master.get(sym.code)
        except UnknownInstrument:
            r("UNKNOWN_INSTRUMENT", "%s is not in the instrument master; unknown tickers are never guessed" % sym.code)
        ok, why = inst.paper_tradable()
        if not ok:
            r("SERIES_NOT_ALLOWED", why)
        if isinstance(qty, bool) or not isinstance(qty, int) or qty < 1:
            r("BAD_QUANTITY", "quantity must be a whole number of shares, 1 or more (no fractional shares)")
        try:
            p = D(price)
        except MoneyError as exc:
            r("BAD_PRICE", str(exc))
        if p <= 0:
            r("BAD_PRICE", "price must be positive")
        if not is_on_tick(p, inst.tick_size):
            r("OFF_TICK", "%s is not on the %s tick grid for %s" % (p, inst.tick_size, sym.code))
        if authoritative is not None:
            when = authoritative
        else:
            try:
                when = to_ist(at)
            except ClockError as exc:
                r("BAD_TIME", str(exc))
        problem = self.master.verification_problem(when)
        if problem:
            r(problem[0], problem[1])
        trades = self._state["trades"]
        if trades and when < to_ist(_dt.datetime.fromisoformat(trades[-1]["time"])):
            r("TIME_GOES_BACKWARDS", "this order is dated before the previous trade (%s)" % trades[-1]["time"])
        market = self.calendar.market_state(when)
        if not market["calendar_known"]:
            r("CALENDAR_UNKNOWN", market["reason"])
        if market["state"] != "open":
            r("MARKET_CLOSED", "market is %s at %s IST: %s" % (market["state"], market["time"], market["reason"]))
        for lot in self._state["lots"]:
            if lot["product"] == INTRADAY and lot["qty_open"] > 0 \
                    and _dt.datetime.fromisoformat(lot["buy_time"]).date() < when.date():
                r("OPEN_INTRADAY_LOTS", "an INTRADAY position in %s from %s was never squared off; close it with "
                  "squareoff_intraday at a time on that day before trading again"
                  % (lot["symbol"], lot["buy_time"][:10]))
        if price_as_of is None:
            warnings.append("price age was not verified")
        else:
            try:
                age = when - to_ist(price_as_of)
            except ClockError as exc:
                r("BAD_PRICE_TIME", str(exc))
            if age < -_dt.timedelta(seconds=5):
                r("BAD_PRICE_TIME", "the price is time-stamped after the order")
            if age > self.max_price_age:
                r("STALE_PRICE", "the price is %d seconds old (limit %d)" % (age.total_seconds(),
                                                                          self.max_price_age.total_seconds()))
        if side == SELL:
            have = sum(l["qty_open"] for l in self._state["lots"]
                       if l["symbol"] == sym.code and l["product"] == product)
            if qty > have:
                r("INSUFFICIENT_HOLDINGS", "you hold %d %s share(s) in %s; selling %d would be short selling, which "
                  "is not allowed" % (have, sym.code, product, qty))
        return {"code": sym.code, "qty": qty, "price": p, "at": when, "product": product, "warnings": warnings,
                "log_at": log_at}

    # ---- orders ----
    def _plan_record(self, plan, symbol, at):
        """Validate the plan an entry declares (stop, target, fingerprint, flat_by) into strings, or None."""
        if plan is None:
            return None
        if not isinstance(plan, dict) or set(plan) - {"stop", "target", "fingerprint", "flat_by"}:
            self._reject("BAD_PLAN", "plan must be an object with only stop, target, fingerprint and flat_by", BUY, symbol, at)
        rec = {}
        for key in ("stop", "target"):
            if plan.get(key) not in (None, ""):
                try:
                    v = D(plan[key])
                except MoneyError as exc:
                    self._reject("BAD_PLAN", "plan %s: %s" % (key, exc), BUY, symbol, at)
                if v <= 0:
                    self._reject("BAD_PLAN", "plan %s must be positive" % key, BUY, symbol, at)
                rec[key] = str(v)
        for key in ("fingerprint", "flat_by"):
            if plan.get(key) not in (None, ""):
                rec[key] = str(plan[key])
        return rec

    def buy(self, symbol, qty, price, at, product=INTRADAY, price_as_of=None, note="", plan=None):
        self._refuse_if_read_only("recording a buy")
        ctx = self._check(BUY, symbol, qty, price, at, product, price_as_of)
        at = ctx["log_at"]          # what refusals below are logged with: the clock's time on a clocked ledger
        plan_rec = self._plan_record(plan, symbol, at)
        if self._entry_gate is not None:
            missing = [k for k in ("stop", "target", "fingerprint") if not (plan_rec or {}).get(k)]
            if missing:
                self._reject("RISK_PLAN_REQUIRED", "this ledger records entries only through the risk gate: the order "
                             "must declare its %s (from a trader-budget proposal)" % ", ".join(missing), BUY, symbol, at)
            try:
                self._entry_gate(self, {"symbol": ctx["code"], "qty": ctx["qty"], "price": ctx["price"],
                                        "product": ctx["product"], "at": ctx["at"], "price_as_of": price_as_of,
                                        "plan": dict(plan_rec)})
            except OrderRejected as exc:
                self._reject(exc.code, exc.reason, BUY, symbol, at)
        ch = leg_charges(self.charges, BUY, ctx["qty"], ctx["price"], ctx["product"])
        turnover = ctx["price"] * ctx["qty"]
        s = self._state
        if turnover + ch.total > s["cash"]:
            self._reject("INSUFFICIENT_CASH", "needs %s (%s shares + %s charges) but cash is %s; no margin is ever used"
                         % (format_inr(turnover + ch.total), format_inr(turnover), format_inr(ch.total),
                            format_inr(s["cash"])), BUY, symbol, at)
        s["counters"]["lot"] += 1
        s["counters"]["trade"] += 1
        lot_id, trade_id = "L%04d" % s["counters"]["lot"], "T%04d" % s["counters"]["trade"]
        s["cash"] -= turnover + ch.total
        s["charges_paid"] += ch.total
        s["lots"].append({"id": lot_id, "symbol": ctx["code"], "product": ctx["product"], "qty_orig": ctx["qty"],
                          "qty_open": ctx["qty"], "buy_price": ctx["price"], "buy_time": ctx["at"].isoformat(),
                          "buy_charges": ch.total, "buy_charges_open": ch.total, "trade_id": trade_id})
        trade = {"id": trade_id, "seq": s["counters"]["trade"], "time": ctx["at"].isoformat(), "symbol": ctx["code"],
                 "side": BUY, "product": ctx["product"], "qty": ctx["qty"], "price": ctx["price"],
                 "turnover": turnover, "charges": ch.to_dict(), "charges_total": ch.total, "cash_after": s["cash"],
                 "realised_pnl": None, "lot_id": lot_id, "lots_used": [], "squareoff": False, "plan": plan_rec,
                 "charges_verified": self.charges.verified, "note": _clean_note(note), "warnings": ctx["warnings"]}
        trade["charges"].pop("total")
        s["trades"].append(trade)
        self._note_provenance(trade_id, gated=self._entry_gate is not None)
        return copy.deepcopy(trade)

    def sell(self, symbol, qty, price, at, product=INTRADAY, price_as_of=None, note=""):
        self._refuse_if_read_only("recording a sell")
        ctx = self._check(SELL, symbol, qty, price, at, product, price_as_of)
        return self._execute_sell(ctx, note, squareoff=False)

    def _execute_sell(self, ctx, note, squareoff):
        s, cfg = self._state, self.charges
        code, qty, price, product, when = ctx["code"], ctx["qty"], ctx["price"], ctx["product"], ctx["at"]
        dp_key = "%s|%s" % (when.date().isoformat(), code)
        ch = leg_charges(cfg, SELL, qty, price, product, squareoff=squareoff,
                         include_dp=dp_key not in s["dp_charged"])
        take, remaining = [], qty
        for lot in s["lots"]:
            if remaining and lot["symbol"] == code and lot["product"] == product and lot["qty_open"] > 0:
                n = min(remaining, lot["qty_open"])
                take.append((lot, n))
                remaining -= n
        if remaining:  # unreachable after _check; kept as a hard stop
            raise LedgerError("internal error: holdings changed during the order")
        shares = apportion(ch.total, [n for _, n in take])
        realised, used = _ZERO, []
        for (lot, n), sell_share in zip(take, shares):
            buy_part = lot["buy_charges_open"] if n == lot["qty_open"] else paise(lot["buy_charges_open"] * n / lot["qty_open"])
            realised += (price - lot["buy_price"]) * n - buy_part - sell_share
            lot["qty_open"] -= n
            lot["buy_charges_open"] -= buy_part
            used.append({"lot_id": lot["id"], "qty": n, "buy_price": lot["buy_price"]})
        turnover = price * qty
        s["counters"]["trade"] += 1
        s["cash"] += turnover - ch.total
        s["charges_paid"] += ch.total
        s["realised_pnl"] += realised
        if product == DELIVERY and ch.dp > 0:
            s["dp_charged"].append(dp_key)
        trade = {"id": "T%04d" % s["counters"]["trade"], "seq": s["counters"]["trade"], "time": when.isoformat(),
                 "symbol": code, "side": SELL, "product": product, "qty": qty, "price": price, "turnover": turnover,
                 "charges": ch.to_dict(), "charges_total": ch.total, "cash_after": s["cash"], "realised_pnl": realised,
                 "lot_id": None, "lots_used": used, "squareoff": bool(squareoff), "plan": None,
                 "charges_verified": self.charges.verified, "note": _clean_note(note), "warnings": ctx["warnings"]}
        trade["charges"].pop("total")
        s["trades"].append(trade)
        self._note_provenance(trade["id"], gated=self._clock is not None)
        return copy.deepcopy(trade)

    def squareoff_intraday(self, prices, at, note="end-of-day square-off"):
        """Close every INTRADAY position bought on the same IST day as `at`,
        at the prices given (symbol -> price), charging the forced square-off
        fee. All prices are validated before any position is closed."""
        self._refuse_if_read_only("a square-off")
        if self._clock is not None:
            when = self._clocked_moment(at, SELL, "*")
        else:
            try:
                when = to_ist(at)
            except ClockError as exc:
                self._reject("BAD_TIME", str(exc), SELL, "*", at)
        want = {}
        for lot in self._state["lots"]:
            if lot["product"] == INTRADAY and lot["qty_open"] > 0 \
                    and _dt.datetime.fromisoformat(lot["buy_time"]).date() == when.date():
                want[lot["symbol"]] = want.get(lot["symbol"], 0) + lot["qty_open"]
        if not want:
            return []
        missing = sorted(c for c in want if c not in prices)
        if missing:
            raise LedgerError("square-off needs a price for: %s" % ", ".join(missing))
        plan = [self._check(SELL, code, want[code], prices[code], when, INTRADAY, None) for code in sorted(want)]
        return [self._execute_sell(ctx, note, squareoff=True) for ctx in plan]
