"""Imported instrument masters: parsing, provenance and validation. Offline; nothing is ever fetched.

A bundle is a folder holding `master.json` plus the original files it was built
from (two securities files and the calendar used), each named by its SHA-256.
Every load re-hashes and re-parses the originals, and the result must equal what
master.json says, so editing master.json (a flag, a tick size, a date) achieves
nothing.

THE ONLY SUPPORTED FORMAT IS SYNTHETIC. `synthetic-v1` was invented for testing.
It is NOT the format of any NSE file, and there is no NSE parser here: real
source support stays off until permission, original files, headers, encoding and
field meanings have all been verified.

A hash shows that a file has not changed since it was imported. It says nothing
about who produced it.
"""

import csv
import datetime as _dt
import hashlib
import io
import json
import os
import re

from .clock import IST, parse_ist
from .errors import CalendarError, ClockError, InstrumentError, MoneyError, SymbolError
from .money import D, MIN_TICK
from .nse_calendar import NSECalendar
from .symbols import parse_symbol

SCHEMA = 2
SOURCE_TYPE = "synthetic"
PARSER = "synthetic-v1"
MARKER = "SYNTHETIC-NOT-NSE"
MAX_SOURCE_BYTES = 10 * 1024 * 1024
MAX_MANIFEST_BYTES = 20 * 1024 * 1024
MAX_ROWS = 100000
MANIFEST_NAME = "master.json"
ROLES = ("securities", "surveillance", "calendar")

SECURITIES_HEADER = ["SYN_SYMBOL", "SYN_ISIN", "SYN_NAME", "SYN_SEGMENT", "SYN_KIND", "SYN_SERIES", "SYN_LOT",
                     "SYN_TICK", "SYN_PERMITTED", "SYN_STATUS", "SYN_ELIGIBLE", "SYN_DELETED"]
SURVEILLANCE_HEADER = ["SYN_SYMBOL", "SYN_ISIN", "SYN_FLAG"]

# A value outside these sets is ambiguous and fails the whole import.
_CLOSED_SETS = {"SYN_PERMITTED": ("Y", "N"), "SYN_STATUS": ("ACTIVE", "SUSPENDED", "INACTIVE"),
                "SYN_ELIGIBLE": ("Y", "N"), "SYN_DELETED": ("Y", "N")}
# A row is included only if every one of these holds; otherwise it is left out, with this reason.
_REQUIRED = (("SYN_SEGMENT", "CM", "unsupported segment"), ("SYN_KIND", "EQUITY_SHARE", "not an ordinary equity share"),
             ("SYN_SERIES", "EQ", "series is not EQ"), ("SYN_LOT", "1", "lot size is not 1"),
             ("SYN_PERMITTED", "Y", "not permitted to trade"), ("SYN_STATUS", "ACTIVE", "not active"),
             ("SYN_ELIGIBLE", "Y", "not eligible"), ("SYN_DELETED", "N", "deleted"))


def _isin_ok(text):
    """Shape and check digit. Synthetic ISINs must start ZZ, which no country uses, so a real one cannot appear."""
    if not re.match(r"^ZZ[A-Z0-9]{9}[0-9]$", text):
        return False
    digits = "".join(str(int(ch, 36)) for ch in text)
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch) * (2 if i % 2 else 1)
        total += n // 10 + n % 10
    return total % 10 == 0


def _date(text, what):
    try:
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", str(text)):
            raise ValueError
        return _dt.date.fromisoformat(text)
    except ValueError:
        raise InstrumentError("%s: %r is not a date like 2030-03-05" % (what, text))


def parse_source(raw, kind, header):
    """bytes -> (data_date, session_date, rows). Any structural problem refuses the whole file."""
    what = "%s file" % kind.lower()
    if not raw:
        raise InstrumentError("%s is empty" % what)
    if len(raw) > MAX_SOURCE_BYTES:
        raise InstrumentError("%s is larger than %d bytes" % (what, MAX_SOURCE_BYTES))
    if b"\x00" in raw:
        raise InstrumentError("%s holds NUL bytes: not a text file" % what)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InstrumentError("%s is not valid UTF-8" % what)
    if not text.endswith("\n"):
        raise InstrumentError("%s is truncated: it does not end with a line break" % what)
    try:
        lines = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error as exc:
        raise InstrumentError("%s is malformed: %s" % (what, exc))
    if len(lines) < 4 or len(lines) > MAX_ROWS + 3:
        raise InstrumentError("%s has an impossible number of lines" % what)
    first, head, rows, last = lines[0], lines[1], lines[2:-1], lines[-1]
    if len(first) != 5 or first[:3] != [MARKER, "1", kind]:
        raise InstrumentError("%s is not a synthetic-v1 %s file. Only the synthetic test format is supported; "
                              "real NSE files are not." % (what, kind))
    if head != header:
        raise InstrumentError("%s: unexpected column header" % what)
    if last != ["END", str(len(rows))]:
        raise InstrumentError("%s is truncated or its row count is wrong" % what)
    out = []
    for n, row in enumerate(rows, 3):
        if len(row) != len(header):
            raise InstrumentError("%s line %d: expected %d fields, got %d" % (what, n, len(header), len(row)))
        for name, value in zip(header, row):
            if not value or value != value.strip() or not value.isprintable() or len(value) > 100:
                raise InstrumentError("%s line %d: %s is missing or malformed" % (what, n, name))
        out.append((n, dict(zip(header, row))))
    return _date(first[3], what), _date(first[4], what), out


def _identity(row, n, what):
    """The symbol and ISIN exactly as written: nothing is repaired or inferred."""
    symbol, isin = row["SYN_SYMBOL"], row["SYN_ISIN"]
    try:
        parsed = parse_symbol(symbol)
    except SymbolError as exc:
        raise InstrumentError("%s line %d: %s" % (what, n, exc))
    if parsed.code != symbol or parsed.kind != "equity":
        raise InstrumentError("%s line %d: %r is not a plain equity symbol" % (what, n, symbol))
    if not _isin_ok(isin):
        raise InstrumentError("%s line %d: %r is not a valid synthetic ISIN" % (what, n, isin))
    return symbol, isin


def build_records(securities_raw, surveillance_raw):
    """-> (data_date, session_date, instruments, excluded). Deterministic: the same bytes give the same result."""
    data_date, session, rows = parse_source(securities_raw, "SECURITIES", SECURITIES_HEADER)
    s_date, s_session, s_rows = parse_source(surveillance_raw, "SURVEILLANCE", SURVEILLANCE_HEADER)
    if (s_date, s_session) != (data_date, session):
        raise InstrumentError("the two files are for different dates or sessions")

    flags, isins = {}, set()
    for n, row in s_rows:
        symbol, isin = _identity(row, n, "surveillance file")
        if symbol in flags or isin in isins:
            raise InstrumentError("surveillance file line %d: duplicate symbol or ISIN (%s, %s)" % (n, symbol, isin))
        flags[symbol] = (isin, row["SYN_FLAG"])
        isins.add(isin)

    seen_symbols, seen_isins, instruments, excluded = set(), set(), [], {}
    for n, row in rows:
        symbol, isin = _identity(row, n, "securities file")
        if symbol in seen_symbols:
            raise InstrumentError("securities file line %d: duplicate symbol %s" % (n, symbol))
        if isin in seen_isins:
            raise InstrumentError("securities file line %d: duplicate ISIN %s" % (n, isin))
        seen_symbols.add(symbol)
        seen_isins.add(isin)
        for name, allowed in _CLOSED_SETS.items():
            if row[name] not in allowed:
                raise InstrumentError("securities file line %d: %s=%r is ambiguous" % (n, name, row[name]))
        try:
            tick = D(row["SYN_TICK"])
            on_grid = MIN_TICK <= tick <= 100 and tick % MIN_TICK == 0
        except (MoneyError, ArithmeticError):
            on_grid = False
        if not on_grid or not re.match(r"^\d{1,3}(\.\d{1,2})?$", row["SYN_TICK"]):
            raise InstrumentError("securities file line %d: bad tick size %r" % (n, row["SYN_TICK"]))
        if not re.match(r"^[1-9]\d{0,8}$", row["SYN_LOT"]):
            raise InstrumentError("securities file line %d: bad lot size %r" % (n, row["SYN_LOT"]))
        if symbol in flags and flags[symbol][0] != isin:
            raise InstrumentError("%s has different ISINs in the two files" % symbol)

        reason = next((why for name, wanted, why in _REQUIRED if row[name] != wanted), "")
        if not reason and symbol not in flags:
            reason = "no surveillance record"
        if not reason and flags[symbol][1] != "NONE":
            reason = "under surveillance or restriction"
        if reason:
            excluded[symbol] = reason
        else:
            instruments.append({"symbol": symbol, "isin": isin, "name": row["SYN_NAME"], "series": "EQ",
                                "lot_size": 1, "tick_size": row["SYN_TICK"]})
    if set(flags) - seen_symbols:
        raise InstrumentError("the surveillance file names securities that the securities file does not")
    if not instruments:
        raise InstrumentError("no eligible instrument in these files")
    return data_date, session, sorted(instruments, key=lambda i: i["symbol"]), excluded


def session_close(calendar_raw, data_date, session):
    """The closing time of `session`, after checking it is a confirmed regular session and the data is current:
    dated that day or the trading day before it."""
    try:
        cal = NSECalendar.from_dict(json.loads(calendar_raw.decode("utf-8")))
    except (ValueError, AttributeError, TypeError, RecursionError, CalendarError) as exc:
        raise InstrumentError("the calendar kept with this master cannot be used: %s" % exc)
    sess = cal.session(session) if cal.is_covered(session) else None
    if sess is None or sess.kind != "regular":
        raise InstrumentError("%s is not a confirmed regular trading session" % session)
    day = session - _dt.timedelta(days=1)
    for _ in range(14):
        if not cal.is_covered(day):
            raise InstrumentError("the calendar cannot say which trading day preceded %s" % session)
        if cal.is_trading_day(day):
            break
        day -= _dt.timedelta(days=1)
    else:
        raise InstrumentError("no trading day found before %s" % session)
    if data_date not in (session, day):
        raise InstrumentError("the data is dated %s; for the %s session it must be dated %s or %s"
                              % (data_date, session, day, session))
    return sess.close


def _provenance(entry, role, session):
    if not isinstance(entry, dict) or set(entry) != {"file", "sha256", "bytes", "source_url", "retrieved_at"}:
        raise InstrumentError("missing or unexpected provenance for the %s file" % role)
    url, when = entry["source_url"], entry["retrieved_at"]
    if not isinstance(url, str) or not url.strip() or not url.isprintable() or len(url) > 300:
        raise InstrumentError("%s: a source URL is required" % role)
    try:
        moment = parse_ist(when)
    except (ClockError, ValueError) as exc:
        raise InstrumentError("%s: %s" % (role, exc))
    if not isinstance(when, str) or not when.endswith("+05:30"):
        raise InstrumentError("%s: the retrieval time must be written in IST, ending +05:30" % role)
    if moment.date() > session:
        raise InstrumentError("%s: retrieved after the session it claims to be for" % role)


def validate(manifest, read_original):
    """Check a manifest against its originals. `read_original(file_name)` returns the bytes.
    Returns (session_date, close_time, instruments, excluded)."""
    keys = {"schema", "source_type", "parser", "valid_session", "imported_at", "sources", "instruments", "excluded"}
    if not isinstance(manifest, dict) or set(manifest) != keys or manifest.get("schema") != SCHEMA:
        raise InstrumentError("the master manifest is missing fields or has unexpected ones")
    if manifest["source_type"] != SOURCE_TYPE or manifest["parser"] != PARSER:
        raise InstrumentError("unsupported source type or parser: only %s is implemented; NSE source support "
                              "is disabled" % PARSER)
    sources = manifest["sources"]
    if not isinstance(sources, dict) or set(sources) != set(ROLES):
        raise InstrumentError("provenance is missing for one of: %s" % ", ".join(ROLES))
    session = _date(manifest["valid_session"], "valid_session")
    raw = {}
    for role in ROLES:
        entry = sources[role]
        _provenance(entry, role, session)
        digest = entry["sha256"]
        if not isinstance(digest, str) or not re.match(r"^[0-9a-f]{64}$", digest) or entry["file"] != digest + ".dat":
            raise InstrumentError("%s: bad hash or file name" % role)
        data = read_original(entry["file"])
        if len(data) != entry["bytes"] or hashlib.sha256(data).hexdigest() != digest:
            raise InstrumentError("%s: the original file does not match its recorded size and SHA-256" % role)
        raw[role] = data
    data_date, file_session, instruments, excluded = build_records(raw["securities"], raw["surveillance"])
    if file_session != session:
        raise InstrumentError("the files are for the %s session, not %s" % (file_session, session))
    for role in ("securities", "surveillance"):
        if parse_ist(sources[role]["retrieved_at"]).date() < data_date:
            raise InstrumentError("%s: retrieved before the date the file says it is for" % role)
    close = session_close(raw["calendar"], data_date, session)
    if manifest["instruments"] != instruments or manifest["excluded"] != excluded:
        raise InstrumentError("master.json does not match what its original files say: it was edited")
    return session, close, instruments, excluded


def read_regular(path, limit=MAX_SOURCE_BYTES):
    """The bytes of an ordinary file of a sensible size. Links and special files are refused."""
    try:
        if os.path.islink(path) or not os.path.isfile(path):
            raise InstrumentError("%s is missing or not an ordinary file" % path)
        with open(path, "rb") as fh:
            data = fh.read(limit + 1)
    except OSError as exc:
        raise InstrumentError("cannot read %s: %s" % (path, exc))
    if len(data) > limit:
        raise InstrumentError("%s is too large" % path)
    return data


def closes_at(session, close):
    return _dt.datetime.combine(session, close, tzinfo=IST)
