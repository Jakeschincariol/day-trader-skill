"""NSE trading calendar, driven by a JSON file you can edit.

Design rule: the calendar only claims to know dates it was told about.
`coverage` lists the date ranges whose holidays are confirmed; anything outside
them is "unknown", never guessed as open. The paper ledger refuses to trade on
unknown dates. Special sessions (Muhurat, weekend test sessions) are explicit
entries and override weekends and holidays for that date only.
"""

import datetime as _dt
import json
import os

from .clock import IST, to_ist
from .errors import CalendarError

DEFAULT_CALENDAR_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "nse_calendar.json")


def _t(text, where):
    try:
        h, m = str(text).split(":")
        return _dt.time(int(h), int(m))
    except Exception:
        raise CalendarError("%s: %r is not a time like 09:15" % (where, text))


def _d(text, where):
    try:
        return _dt.date.fromisoformat(str(text))
    except Exception:
        raise CalendarError("%s: %r is not a date like 2026-12-25" % (where, text))


class Session(object):
    """One trading session on one date, in IST."""

    def __init__(self, date, open_, close, kind="regular", name=""):
        self.date, self.open, self.close, self.kind, self.name = date, open_, close, kind, name

    def opens_at(self):
        return _dt.datetime.combine(self.date, self.open, tzinfo=IST)

    def closes_at(self):
        return _dt.datetime.combine(self.date, self.close, tzinfo=IST)

    def to_dict(self):
        return {"date": self.date.isoformat(), "open": self.open.strftime("%H:%M"),
                "close": self.close.strftime("%H:%M"), "kind": self.kind, "name": self.name}


class NSECalendar(object):
    def __init__(self, regular_open, regular_close, pre_open_open, coverage, holidays, special):
        self.regular_open, self.regular_close, self.pre_open_open = regular_open, regular_close, pre_open_open
        self.coverage = coverage          # list of (from_date, to_date, info dict)
        self.holidays = holidays          # {date: name}
        self.special = special            # {date: Session}

    # ---- loading -------------------------------------------------------
    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or data.get("schema") != 1:
            raise CalendarError("calendar file must be an object with schema 1")
        if data.get("exchange") != "NSE":
            raise CalendarError('calendar exchange must be "NSE"')
        reg = data.get("regular_session") or {}
        ro, rc = _t(reg.get("open"), "regular_session.open"), _t(reg.get("close"), "regular_session.close")
        if not ro < rc:
            raise CalendarError("regular_session open must be before close")
        pre = _t((data.get("pre_open") or {}).get("open", "09:00"), "pre_open.open")
        if not pre <= ro:
            raise CalendarError("pre_open must start at or before the regular open")
        coverage = []
        for i, c in enumerate(data.get("coverage") or []):
            a, b = _d(c.get("from"), "coverage[%d].from" % i), _d(c.get("to"), "coverage[%d].to" % i)
            if a > b:
                raise CalendarError("coverage[%d]: from is after to" % i)
            coverage.append((a, b, {"source": c.get("source", ""), "confidence": c.get("confidence", "")}))
        holidays = {}
        for k, v in (data.get("holidays") or {}).items():
            holidays[_d(k, "holidays")] = str(v)
        special = {}
        for i, s in enumerate(data.get("special_sessions") or []):
            day = _d(s.get("date"), "special_sessions[%d].date" % i)
            o, c = _t(s.get("open"), "special_sessions[%d].open" % i), _t(s.get("close"), "special_sessions[%d].close" % i)
            if not o < c:
                raise CalendarError("special_sessions[%d]: open must be before close" % i)
            if day in special:
                raise CalendarError("two special sessions on %s" % day)
            special[day] = Session(day, o, c, "special", str(s.get("name", "special session")))
        # Self-consistency: the file may not make claims about dates it also says it has not confirmed.
        def inside(day):
            return any(a <= day <= b for a, b, _ in coverage)
        for day in sorted(holidays):
            if not inside(day):
                raise CalendarError("holiday %s is outside every coverage range: confirm that range or remove the entry" % day)
        for day in sorted(special):
            if not inside(day):
                raise CalendarError("special session %s is outside every coverage range: confirm that range or remove the entry" % day)
        return cls(ro, rc, pre, coverage, holidays, special)

    @classmethod
    def from_file(cls, path=None):
        path = path or DEFAULT_CALENDAR_PATH
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return cls.from_dict(json.load(fh))
        except (OSError, ValueError) as exc:
            raise CalendarError("cannot read calendar %s: %s" % (path, exc))

    # ---- questions -----------------------------------------------------
    def is_covered(self, day):
        return any(a <= day <= b for a, b, _ in self.coverage)

    def holiday_name(self, day):
        return self.holidays.get(day)

    def session(self, day):
        """The session on `day`, or None if the exchange is closed.
        Callers that must not guess should check is_covered() first."""
        if day in self.special:
            return self.special[day]
        if day.weekday() >= 5 or day in self.holidays:
            return None
        return Session(day, self.regular_open, self.regular_close, "regular", "regular session")

    def closed_reason(self, day):
        if day in self.special:
            return None
        if day in self.holidays:
            return "market holiday (%s)" % self.holidays[day]
        if day.weekday() >= 5:
            return "weekend"
        return None

    def is_trading_day(self, day):
        return self.session(day) is not None

    def market_state(self, now):
        """What the market is doing at `now` (an aware datetime)."""
        n = to_ist(now)
        day, tm = n.date(), n.time()
        out = {"date": day.isoformat(), "time": n.strftime("%H:%M:%S"), "calendar_known": self.is_covered(day),
               "session": None, "reason": ""}
        if not out["calendar_known"]:
            out["state"] = "unknown_calendar"
            out["reason"] = "no confirmed holiday data for %s; add it to the calendar file" % day
            return out
        sess = self.session(day)
        if sess is None:
            out["state"], out["reason"] = "closed", self.closed_reason(day)
            return out
        out["session"] = sess.to_dict()
        if sess.open <= tm < sess.close:
            out["state"] = "open"
        elif sess.kind == "regular" and self.pre_open_open <= tm < sess.open:
            out["state"], out["reason"] = "pre_open", "order matching has not started; paper orders are not accepted"
        elif tm < sess.open:
            out["state"], out["reason"] = "before_open", "session opens at %s" % sess.open.strftime("%H:%M")
        else:
            out["state"], out["reason"] = "after_close", "session closed at %s" % sess.close.strftime("%H:%M")
        return out

    def next_session(self, now, max_days=14):
        """The next session starting after `now`, or None if the calendar cannot say."""
        n = to_ist(now)
        day = n.date()
        for _ in range(max_days + 1):
            if not self.is_covered(day):
                return None
            sess = self.session(day)
            if sess is not None and sess.opens_at() > n:
                return sess
            day += _dt.timedelta(days=1)
        return None

    def trading_days(self, start, end):
        """Trading dates from start to end inclusive; every date must be covered."""
        out, day = [], start
        while day <= end:
            if not self.is_covered(day):
                raise CalendarError("calendar has no confirmed data for %s" % day)
            if self.is_trading_day(day):
                out.append(day)
            day += _dt.timedelta(days=1)
        return out
