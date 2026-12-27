"""The ledger journal (Phase B): an append-only, hash-chained, transactional record of everything committed.

File format: one canonical JSON object per line (UTF-8, ending in "\\n"):

    {"v":1, "seq":N, "prev":"<64 hex>", "kind":..., "time":..., "data":{...}, "hash":"<64 hex>"}

    hash = SHA-256( b"india-paper-ledger-event-v1\\0" + canonical(the same object without "hash") )
    canonical = JSON with sorted keys, no spaces, ASCII only, no NaN, no floats (Decimals are strings).

Every save is ONE TRANSACTION written with a single append:

    begin   {"tx": n, "events": k, "what": "genesis" | "save" | "migration"}
    ...k event lines (genesis / migration, trade, rejection)...
    commit  {"tx": n, "events": k, "digest": SHA-256 of the "\\n"-joined hashes of begin and the k events}

Lines are chained with `prev` and numbered with a contiguous `seq`. Only a COMMIT line that is complete (ends in
a newline) and verifies makes a transaction real. Whatever follows the last commit (a begin and some events with
no commit, and/or a torn fragment with no newline) is UNCOMMITTED: it is never replayed, and it is preserved
(quarantined) by the explicit recover command, never trimmed silently.

What the chain is: tamper-EVIDENCE against partial edits, truncation and reordering. What it is not: a defence
against someone with write access to the folder who rewrites the whole journal and snapshot and recomputes every
hash. There is no secret key here, by design (no HMAC), so it cannot prove who wrote the files.
"""

import datetime as _dt
import fcntl
import hashlib
import json
import os
import stat
from decimal import Decimal

from .clock import to_ist
from .errors import ClockError, JournalCorruptError, LedgerCommitError

VERSION = 1
TAG = b"india-paper-ledger-event-v1\0"
ZERO_HASH = "0" * 64
MAX_LINE = 64 * 1024
MAX_JOURNAL_BYTES = 64 * 1024 * 1024
MAX_TX_EVENTS = 10000
LINE_KEYS = frozenset(["v", "seq", "prev", "kind", "time", "data", "hash"])
KINDS = frozenset(["begin", "commit", "genesis", "migration", "trade", "rejection"])
EVENT_KINDS = frozenset(["genesis", "migration", "trade", "rejection"])
GENESIS_KEYS = frozenset(["schema", "paper", "currency", "created_at", "starting_cash"])
MIGRATION_KEYS = GENESIS_KEYS | frozenset(["source_sha256", "source_trades"])
_HEXDIGITS = frozenset("0123456789abcdef")


def _bad(message):
    raise JournalCorruptError("journal: " + message)


def is_hash(text):
    return isinstance(text, str) and len(text) == 64 and set(text) <= _HEXDIGITS


# ---- canonical form and hashing --------------------------------------------------------

def plain(obj):
    """The JSON-able form: Decimals become strings; floats and anything odd are refused."""
    if isinstance(obj, Decimal):
        if not obj.is_finite():
            raise ValueError("a non-finite amount cannot be journaled")
        return str(obj)
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        raise ValueError("floats are not allowed in the journal")
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            if not isinstance(key, str):
                raise ValueError("journal object keys must be text")
            out[key] = plain(value)
        return out
    if isinstance(obj, (list, tuple)):
        return [plain(v) for v in obj]
    raise ValueError("cannot journal a %s" % type(obj).__name__)


def canonical(obj):
    return json.dumps(plain(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def event_hash(body):
    return hashlib.sha256(TAG + canonical(body)).hexdigest()


def tx_digest(hashes):
    return hashlib.sha256("\n".join(hashes).encode("ascii")).hexdigest()


# ---- time: one non-decreasing ledger clock -----------------------------------------------
#
# Every line's `time` is an IST ISO timestamp in the canonical form the ledger writes, and the times never go
# backwards through the whole journal. A line's time is max(previous event/commit line's time, the event's own
# time): a trade's or genesis' own time is the one it carries; a refusal's own time may be unparseable or earlier
# than an already-journaled event (it is kept inside its data untouched), so the line time is then the previous
# line's. `begin` carries the time of the transaction's first event line, `commit` that of its last.

def _strict_time(text):
    if not isinstance(text, str):
        raise ValueError("a time must be text")
    when = to_ist(_dt.datetime.fromisoformat(text))
    if when.isoformat() != text:
        raise ValueError("not in the canonical form %s" % when.isoformat())
    return when


def own_time(kind, data):
    """The time an event itself carries (a datetime), or None for a refusal whose own time cannot be read."""
    try:
        if kind in ("genesis", "migration"):
            return _strict_time(data["created_at"])
        if kind == "trade":
            return _strict_time(data["trade"]["time"])
        if kind == "rejection":
            try:
                return to_ist(_dt.datetime.fromisoformat(data["rejection"]["time"]))
            except (ValueError, TypeError, KeyError, ClockError):
                return None
    except (ValueError, TypeError, KeyError, ClockError) as exc:
        raise ValueError("a %s event has no valid time of its own (%s)" % (kind, exc))
    raise ValueError("%s events have no time of their own" % kind)


def line_time(cursor, own):
    """The line time that follows from the previous cursor and the event's own time (None only if both are)."""
    if cursor is None:
        return own
    return cursor if own is None else max(cursor, own)


def build_event(seq, prev, kind, time, data):
    body = {"v": VERSION, "seq": seq, "prev": prev, "kind": kind, "time": time, "data": plain(data)}
    body["hash"] = event_hash(body)
    return body


def build_transaction(prev, seq, tx, what, events, prev_time=None):
    """The lines of one transaction. `events` = [(kind, data), ...]; `prev_time` = the last committed line's time
    (a datetime, None for the first transaction). No wall clock is involved: times come from the events."""
    if not events or len(events) > MAX_TX_EVENTS:
        raise ValueError("a transaction holds between 1 and %d events" % MAX_TX_EVENTS)
    cursor, stamps = prev_time, []
    for kind, data in events:
        cursor = line_time(cursor, own_time(kind, data))
        if cursor is None:
            raise ValueError("the first event of a journal must carry a time")
        stamps.append(cursor.isoformat())
    lines = [build_event(seq, prev, "begin", stamps[0], {"tx": tx, "events": len(events), "what": what})]
    for (kind, data), stamp in zip(events, stamps):
        lines.append(build_event(seq + len(lines), lines[-1]["hash"], kind, stamp, data))
    digest = tx_digest([l["hash"] for l in lines])
    lines.append(build_event(seq + len(lines), lines[-1]["hash"], "commit", stamps[-1],
                             {"tx": tx, "events": len(events), "digest": digest}))
    return lines


def to_bytes(lines):
    return b"".join(canonical(line) + b"\n" for line in lines)


# ---- strict parsing ---------------------------------------------------------------------

def _pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("repeated field %r" % key)
        out[key] = value
    return out


def _constant(name):
    raise ValueError("non-standard JSON value %s" % name)


def _float(text):
    raise ValueError("floats are not allowed (%s)" % text)


def _parse_line(raw, seq, prev):
    if len(raw) > MAX_LINE:
        _bad("line %d is longer than %d bytes" % (seq, MAX_LINE))
    try:
        ev = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant, parse_float=_float)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        _bad("line %d is not valid strict JSON (%s)" % (seq, exc))
    if not isinstance(ev, dict) or set(ev) != LINE_KEYS:
        _bad("line %d does not have exactly the fields %s" % (seq, ", ".join(sorted(LINE_KEYS))))
    if type(ev["v"]) is not int or ev["v"] != VERSION:
        _bad("line %d has an unsupported version %r" % (seq, ev["v"]))
    if type(ev["seq"]) is not int or ev["seq"] != seq:
        _bad("line %d is numbered %r: the sequence must be contiguous (a line was removed, added or reordered)"
             % (seq, ev["seq"]))
    if not is_hash(ev["prev"]) or ev["prev"] != prev:
        _bad("line %d does not follow the previous line: the hash chain is broken" % seq)
    if ev["kind"] not in KINDS or not isinstance(ev["time"], str) or not isinstance(ev["data"], dict):
        _bad("line %d has an unknown kind, a bad time or bad data" % seq)
    try:
        _strict_time(ev["time"])
    except (ValueError, ClockError) as exc:
        _bad("line %d: its time %r is not a canonical IST timestamp (%s)" % (seq, ev["time"], exc))
    if not is_hash(ev["hash"]):
        _bad("line %d has a malformed hash" % seq)
    body = dict((k, v) for k, v in ev.items() if k != "hash")
    if event_hash(body) != ev["hash"]:
        _bad("line %d does not match its hash: it was edited" % seq)
    return ev


def _exact_int(value):
    return type(value) is int


def _check_begin(ev, tx):
    d = ev["data"]
    if set(d) != {"tx", "events", "what"} or not _exact_int(d["tx"]) or not _exact_int(d["events"]):
        _bad("line %d: malformed begin marker" % ev["seq"])
    if d["tx"] != tx or not 1 <= d["events"] <= MAX_TX_EVENTS:
        _bad("line %d: begin marker for transaction %r (expected %d, 1..%d events)" % (ev["seq"], d["tx"], tx, MAX_TX_EVENTS))
    if d["what"] != ("genesis", "save")[tx > 0] and not (tx == 0 and d["what"] == "migration"):
        _bad("line %d: a transaction of kind %r cannot be number %d" % (ev["seq"], d["what"], tx))


def _check_event(ev, begin, index):
    kind, d = ev["kind"], ev["data"]
    first = index == 0
    if kind in ("genesis", "migration"):
        if not first or begin["data"]["what"] != kind:
            _bad("line %d: a %s event is only allowed first in the first transaction" % (ev["seq"], kind))
        if set(d) != (GENESIS_KEYS if kind == "genesis" else MIGRATION_KEYS):
            _bad("line %d: malformed %s event" % (ev["seq"], kind))
        return
    if first and begin["data"]["what"] != "save":
        _bad("line %d: the first transaction must open with its genesis or migration event" % ev["seq"])
    if kind == "trade":
        if set(d) != {"trade", "gated"} or not isinstance(d["trade"], dict) or type(d["gated"]) is not bool:
            _bad("line %d: malformed trade event" % ev["seq"])
    elif kind == "rejection":
        if set(d) != {"rejection"} or not isinstance(d["rejection"], dict):
            _bad("line %d: malformed rejection event" % ev["seq"])
    else:
        _bad("line %d: unexpected %s line inside a transaction" % (ev["seq"], kind))


def _check_commit(ev, tx, begin, events):
    d = ev["data"]
    if set(d) != {"tx", "events", "digest"} or not _exact_int(d["tx"]) or not _exact_int(d["events"]) \
            or not is_hash(d["digest"]):
        _bad("line %d: malformed commit marker" % ev["seq"])
    if d["tx"] != tx or d["events"] != len(events):
        _bad("line %d: the commit marker says transaction %r with %r events, but %d were written"
             % (ev["seq"], d["tx"], d["events"], len(events)))
    if d["digest"] != tx_digest([begin["hash"]] + [e["hash"] for e in events]):
        _bad("line %d: the commit digest does not match the transaction's lines" % ev["seq"])


class JournalView(object):
    """A fully verified reading of a journal file.

    committed   every line up to and including the last commit marker (verified)
    commits     {commit hash: {"generation": n, "events": lines so far, "end": byte offset after it}}
    generation  number of committed transactions; head = hash of the last commit (ZERO_HASH if none)
    tail_events complete, verified lines after the last commit that never got their commit (uncommitted)
    fragment    bytes after the last newline (a torn write), unparsed
    """

    def __init__(self):
        self.committed, self.commits, self.generation = [], {}, 0
        self.head, self.committed_end, self.size = ZERO_HASH, 0, 0
        self.last_time = None                       # datetime of the last committed line (None: nothing committed)
        self.tail_events, self.fragment, self.data = [], b"", b""

    @property
    def has_tail(self):
        return bool(self.tail_events or self.fragment)

    def tail_bytes(self):
        return self.data[self.committed_end:]


def parse(data):
    """Verify journal bytes. Raises JournalCorruptError for ANY problem in a complete line or in the structure.
    The only things tolerated are an uncommitted tail and a final fragment, which are reported, never replayed."""
    if len(data) > MAX_JOURNAL_BYTES:
        _bad("the journal is larger than %d bytes" % MAX_JOURNAL_BYTES)
    view = JournalView()
    view.data, view.size = data, len(data)
    pos, seq, prev, tx = 0, 0, ZERO_HASH, 0
    begin, events = None, []
    cursor = None                                   # the ledger clock: time of the last event/commit line so far
    while pos < len(data):
        nl = data.find(b"\n", pos)
        if nl == -1:
            view.fragment = data[pos:]
            break
        ev = _parse_line(data[pos:nl], seq, prev)
        pos, seq, prev = nl + 1, seq + 1, ev["hash"]
        if begin is None:
            if ev["kind"] != "begin":
                _bad("line %d: expected the start of a transaction, found a %s line" % (ev["seq"], ev["kind"]))
            _check_begin(ev, tx)
            if cursor is not None and _strict_time(ev["time"]) < cursor:
                _bad("line %d: time goes backwards (%s is before %s)" % (ev["seq"], ev["time"], cursor.isoformat()))
            begin, events = ev, []
        elif len(events) < begin["data"]["events"]:
            if ev["kind"] not in EVENT_KINDS:
                _bad("line %d: a %s line where event %d of %d was expected" % (ev["seq"], ev["kind"], len(events) + 1,
                                                                              begin["data"]["events"]))
            _check_event(ev, begin, len(events))
            try:
                expected = line_time(cursor, own_time(ev["kind"], ev["data"]))
            except ValueError as exc:
                _bad("line %d: %s" % (ev["seq"], exc))
            if expected is None or ev["time"] != expected.isoformat():
                _bad("line %d: its time %s is not the ledger's non-decreasing clock (expected %s): an event was "
                     "back-dated, reordered or its time was edited"
                     % (ev["seq"], ev["time"], expected.isoformat() if expected else "?"))
            if not events and begin["time"] != ev["time"]:
                _bad("line %d: the begin marker does not carry the time of the transaction's first event" % ev["seq"])
            cursor = expected
            events.append(ev)
        else:
            if ev["kind"] != "commit":
                _bad("line %d: more events than the begin marker declared" % ev["seq"])
            _check_commit(ev, tx, begin, events)
            if ev["time"] != cursor.isoformat():
                _bad("line %d: the commit marker does not carry the time of the transaction's last event" % ev["seq"])
            view.last_time = cursor
            view.committed.extend([begin] + events + [ev])
            tx += 1
            view.generation, view.head, view.committed_end = tx, ev["hash"], pos
            view.commits[ev["hash"]] = {"generation": tx, "events": len(view.committed), "end": pos}
            begin, events = None, []
    if begin is not None:
        view.tail_events = [begin] + events
    return view


def read_journal(path):
    """Read and verify the journal file, or None if there is none. Never creates anything."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        _bad("cannot open %s: %s" % (path, exc))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            _bad("%s is not a regular file" % path)
        if st.st_size > MAX_JOURNAL_BYTES:
            _bad("%s is larger than %d bytes" % (path, MAX_JOURNAL_BYTES))
        chunks, remaining = [], st.st_size
        while remaining > 0:
            block = os.read(fd, min(remaining, 1 << 20))
            if not block:
                break
            chunks.append(block)
            remaining -= len(block)
    except OSError as exc:
        _bad("cannot read %s: %s" % (path, exc))
    finally:
        os.close(fd)
    return parse(b"".join(chunks))


# ---- durable writes ---------------------------------------------------------------------

def sync(fd):
    """Flush to stable storage (F_FULLFSYNC on macOS, where plain fsync does not flush the drive's cache)."""
    full = getattr(fcntl, "F_FULLFSYNC", None)
    if full is not None:
        try:
            fcntl.fcntl(fd, full)
            return
        except OSError:
            pass
    os.fsync(fd)


def sync_dir(folder):
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def append(path, payload, expected_size, create_new=False):
    """Append `payload` (whole transaction) to the journal and make it durable, or leave the file exactly as it was.

    On any failure the bytes this call wrote are cut off again (rollback of our OWN write) and
    LedgerCommitError says so; if even that fails, the error says the journal may hold a partial tail that
    the recover command will quarantine.

    An append that would take the journal past MAX_JOURNAL_BYTES is refused before the file is opened: a larger
    journal could not be read back. The caller holds the writer lock and passes the size it verified under it."""
    if expected_size + len(payload) > MAX_JOURNAL_BYTES:
        raise LedgerCommitError("the journal is at capacity: this save would make %s %d bytes, over the limit of "
                                "%d. Nothing was written. The ledger can still be read." %
                                (path, expected_size + len(payload), MAX_JOURNAL_BYTES))
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    if create_new:
        flags |= os.O_EXCL
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        raise LedgerCommitError("cannot open the journal %s: %s. Nothing was written." % (path, exc))
    try:
        if os.fstat(fd).st_size != expected_size:
            raise LedgerCommitError("the journal changed size while it was locked. Nothing was written.")
        try:
            view, done = memoryview(payload), 0
            while done < len(payload):
                n = os.write(fd, view[done:])
                if n <= 0:
                    raise OSError("short write to the journal")
                done += n
            sync(fd)
            sync_dir(os.path.dirname(os.path.abspath(path)))
        except BaseException as exc:
            try:
                os.ftruncate(fd, expected_size)
                sync(fd)
                if create_new:
                    os.unlink(path)
            except BaseException:
                raise LedgerCommitError("the journal append failed (%s) and the partial bytes could not be removed. "
                                        "The journal may hold an uncommitted tail; it is never replayed, and the "
                                        "recover command will quarantine it." % (exc,))
            if isinstance(exc, Exception):
                raise LedgerCommitError("the journal append failed and was rolled back; nothing was committed: %s"
                                        % (exc,))
            raise
    finally:
        os.close(fd)
