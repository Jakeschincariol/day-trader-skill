"""Instrument metadata: which tickers exist, their series, tick size, flags.

An instrument that is not in the master is rejected, never guessed. The shipped
file is a SAMPLE for development only.

A master loaded from a FILE can be used for orders only if it is an imported
bundle (see master_bundle.py). Only synthetic test bundles exist today and the
application always refuses them, so no file is currently usable for orders. A
hand-written JSON file is never usable, whatever its "verified" flag says. No
real NSE source is enabled.
"""

import datetime as _dt
import json
import os

from . import master_bundle
from .clock import to_ist
from .errors import InstrumentError, UnknownInstrument
from .money import D, MIN_TICK
from .symbols import parse_symbol

DEFAULT_MASTER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data",
                                   "instruments.SAMPLE_NOT_VERIFIED.json")
SURVEILLANCE_OK = "none"
# Series and tick sizes change rarely, but surveillance (ASM/GSM) lists change often, so a
# master older than this is treated as unverified rather than trusted.
MAX_MASTER_AGE_DAYS = 7


class Instrument(object):
    def __init__(self, symbol, name, series, tick_size, surveillance="none", exchange="NSE", notes="",
                 isin="", lot_size=None):
        self.isin, self.lot_size = isin, lot_size
        self.symbol, self.name, self.series = symbol, name, series
        self.tick_size, self.surveillance, self.exchange, self.notes = tick_size, surveillance, exchange, notes

    def paper_tradable(self):
        """(True, '') or (False, why). Series EQ and no surveillance flag only:
        BE/T2T names cannot be squared off intraday and flagged names are
        exactly the ones a beginner should not be near."""
        if self.series != "EQ":
            return False, "series %s is not allowed (only EQ; BE/trade-for-trade stocks cannot be traded intraday)" % self.series
        if self.surveillance != SURVEILLANCE_OK:
            return False, "%s is under surveillance stage %s" % (self.symbol, self.surveillance)
        return True, ""


class InstrumentMaster(object):
    """from_file() is what every command uses. from_dict() builds an in-memory master from a hand-attested
    dictionary for library tests; no command reaches it."""

    def __init__(self, instruments, as_of="", source="", sample=False, verified=False, verified_by=""):
        self._by_code = dict((i.symbol, i) for i in instruments)
        self.as_of, self.source, self.sample = as_of, source, sample
        self.verified, self.verified_by = bool(verified), verified_by
        self.unprovenanced = False          # set by from_file for hand-written files
        self.valid_session = self.session_close = None      # set for imported bundles

    def disclosure(self):
        if self.valid_session:
            return "SYNTHETIC TEST INSTRUMENT DATA (session %s): this is not NSE data." % self.valid_session
        return ""

    def verification_problem(self, now):
        """None if this master may be used for paper orders at `now`, else (code, reason)."""
        if self.sample:
            return ("UNVERIFIED_INSTRUMENT_DATA",
                    "this is the SAMPLE instrument master: its series, tick sizes and surveillance flags are "
                    "NOT verified, so it can never be used for paper orders")
        if self.valid_session:
            return self._bundle_problem(now)
        if self.unprovenanced:
            return ("UNVERIFIED_INSTRUMENT_DATA",
                    "this instrument file has no retained source files and hashes; a \"verified\" flag alone is "
                    "not proof, and no real NSE source is enabled yet")
        if not self.verified:
            return ("UNVERIFIED_INSTRUMENT_DATA",
                    "the instrument master is not marked verified (verified, source, as_of and verified_by are required)")
        try:
            as_of = _dt.date.fromisoformat(self.as_of)
        except ValueError:
            return ("UNVERIFIED_INSTRUMENT_DATA", "the instrument master has no valid as_of date")
        today = now.date() if hasattr(now, "date") else now
        age = (today - as_of).days
        if age < -1:
            return ("UNVERIFIED_INSTRUMENT_DATA", "the instrument master is dated %s, in the future" % self.as_of)
        if age > MAX_MASTER_AGE_DAYS:
            return ("STALE_INSTRUMENT_DATA", "the instrument master is %d days old (as_of %s, limit %d): refresh it"
                    % (age, self.as_of, MAX_MASTER_AGE_DAYS))
        return None

    def _synthetic_refusal(self):
        """Why a synthetic bundle may not be used: always. Deliberately, no environment variable, option or setting
        changes this. Only the test suite replaces this method,
        inside its own process."""
        return ("UNVERIFIED_INSTRUMENT_DATA",
                "no permitted real NSE instrument source is currently enabled, so paper orders remain disabled. "
                "This master holds SYNTHETIC test data, not NSE data; it is never usable for paper orders")

    def _bundle_problem(self, now):
        """One trading session: usable on that date until its close, and at no other time."""
        refusal = self._synthetic_refusal()
        if refusal:
            return refusal
        if not isinstance(now, _dt.datetime):
            return ("UNVERIFIED_INSTRUMENT_DATA", "a date and time are needed to check the master's session")
        moment = to_ist(now)
        if moment.date() < self.valid_session:
            return ("UNVERIFIED_INSTRUMENT_DATA",
                    "the instrument master is for the %s session, which has not started" % self.valid_session)
        if moment >= master_bundle.closes_at(self.valid_session, self.session_close):
            return ("STALE_INSTRUMENT_DATA",
                    "the instrument master was for the %s session, which has closed: refresh it by importing a new one"
                    % self.valid_session)
        return None

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or data.get("schema") != 1:
            raise InstrumentError("instrument file must be an object with schema 1")
        sample, verified = bool(data.get("sample", False)), data.get("verified", False)
        if verified is not True and verified is not False:
            raise InstrumentError('"verified" must be true or false')
        if sample and verified:
            raise InstrumentError("a sample instrument file can never be marked verified")
        if verified:
            for key in ("source", "as_of", "verified_by"):
                if not str(data.get(key, "")).strip():
                    raise InstrumentError('a verified instrument file needs a non-empty "%s"' % key)
            try:
                _dt.date.fromisoformat(str(data["as_of"]))
            except ValueError:
                raise InstrumentError('"as_of" must be a date like 2026-12-17')
        rows = data.get("instruments") or []
        if verified and ("SAMPLE" in str(data.get("WARNING", "")).upper() or any(
                isinstance(r, dict) and (str(r.get("name", "")).startswith("[SAMPLE]") or r.get("verified") is False)
                for r in rows)):
            raise InstrumentError("this is sample data with its labels changed: it can never be marked verified")
        items, symbols, isins = [], set(), set()
        for i, row in enumerate(rows):
            try:
                code = parse_symbol(row["symbol"]).code
                tick = D(row["tick_size"])
                if tick < MIN_TICK:
                    raise InstrumentError("tick_size below 0.01")
                isin = str(row.get("isin", "")).strip().upper()
                if code in symbols:
                    raise InstrumentError("duplicate symbol %s" % code)
                if isin and isin in isins:
                    raise InstrumentError("duplicate ISIN %s" % isin)
                symbols.add(code)
                isins.add(isin)
                items.append(Instrument(code, row.get("name", code), str(row.get("series", "")).upper(), tick,
                                        str(row.get("surveillance", "none")), "NSE", row.get("notes", ""), isin))
            except (KeyError, InstrumentError, Exception) as exc:
                raise InstrumentError("instruments[%d]: %s" % (i, exc))
        return cls(items, str(data.get("as_of", "")), str(data.get("source", "")), sample, bool(verified),
                   str(data.get("verified_by", "")))

    @classmethod
    def from_file(cls, path=None):
        path = path or DEFAULT_MASTER_PATH
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError, RecursionError) as exc:
            raise InstrumentError("cannot read instrument file %s: %s" % (path, exc))
        if isinstance(data, dict) and data.get("schema") == master_bundle.SCHEMA:
            return cls._from_bundle(data, os.path.dirname(os.path.abspath(path)))
        master = cls.from_dict(data)
        master.unprovenanced = True
        return master

    @classmethod
    def _from_bundle(cls, manifest, folder):
        session, close, rows, _ = master_bundle.validate(
            manifest, lambda name: master_bundle.read_regular(os.path.join(folder, name)))
        items = [Instrument(r["symbol"], r["name"], r["series"], D(r["tick_size"]), isin=r["isin"],
                            lot_size=r["lot_size"]) for r in rows]
        master = cls(items, manifest["sources"]["securities"]["retrieved_at"][:10], "synthetic test bundle")
        master.valid_session, master.session_close = session, close
        return master

    def get(self, code):
        try:
            return self._by_code[code]
        except KeyError:
            raise UnknownInstrument("%s is not in the instrument master" % code)

    def codes(self):
        return sorted(self._by_code)
