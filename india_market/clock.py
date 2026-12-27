"""IST time and an injectable clock.

India has one fixed offset, UTC+05:30, and no daylight saving, so there is no
DST arithmetic anywhere. Code that needs "now" takes a clock object; tests pass
a FixedClock so no test depends on the real date.
"""

import datetime as _dt
import re

from .errors import ClockConfigError, ClockError

IST = _dt.timezone(_dt.timedelta(hours=5, minutes=30), "IST")
UTC = _dt.timezone.utc


def to_ist(moment):
    """An aware datetime -> the same instant in IST. A naive one is an error:
    guessing a time zone is how paper results quietly go wrong."""
    if not isinstance(moment, _dt.datetime):
        raise ClockError("expected a datetime, got %r" % (moment,))
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ClockError("naive datetime %s: attach a time zone (use parse_ist or IST)" % moment)
    return moment.astimezone(IST)


_TEXT = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T](\d{1,2}:\d{2})(:\d{2})?\s*(Z|[+-]\d{2}:?\d{2})?$", re.I)


def parse_ist(text):
    """'2026-12-17 10:15' -> IST. Text with Z or an offset is converted;
    text with neither is read as IST (the only zone this package knows)."""
    m = _TEXT.match(str(text).strip())
    if not m:
        raise ClockError('time %r is not like "2026-12-17 10:15" (IST), or with Z / +05:30' % (text,))
    day, hm, sec, zone = m.group(1), m.group(2), m.group(3) or ":00", m.group(4)
    h, mi = hm.split(":")
    try:
        naive = _dt.datetime.strptime("%s %02d:%s%s" % (day, int(h), mi, sec), "%Y-%m-%d %H:%M:%S")
    except ValueError as exc:
        raise ClockError("time %r is not a real date and time (%s)" % (text, exc))
    if not zone:
        tz = IST
    elif zone.upper() == "Z":
        tz = UTC
    else:
        sign = 1 if zone[0] == "+" else -1
        digits = zone[1:].replace(":", "")
        tz = _dt.timezone(sign * _dt.timedelta(hours=int(digits[:2]), minutes=int(digits[2:])))
    return naive.replace(tzinfo=tz).astimezone(IST)


# The largest gap allowed between a caller's timestamp and the authoritative clock, either way. Anything
# further away is refused: a caller never gets to choose the time an order is judged at.
CLOCK_TOLERANCE = _dt.timedelta(seconds=5)


def require_clock(clock):
    """A clock is any object with a callable now(). Raises ClockConfigError (also a ValueError) otherwise."""
    if clock is None or not callable(getattr(clock, "now", None)):
        raise ClockConfigError("a clock with a now() method is required here: the time is never taken from the caller")
    return clock


def clock_now(clock):
    """The authoritative time, in IST. A clock that returns anything but an aware datetime is an error (ClockError)."""
    return to_ist(require_clock(clock).now())


def ist_date(moment):
    return to_ist(moment).date()


class SystemClock(object):
    """The real time. Only the command line should ever construct this."""

    def now(self):
        return _dt.datetime.now(UTC).astimezone(IST)


class FixedClock(object):
    """A clock that says one chosen moment until told otherwise."""

    def __init__(self, moment):
        self._now = to_ist(moment) if isinstance(moment, _dt.datetime) else parse_ist(moment)

    def now(self):
        return self._now

    def set(self, moment):
        self._now = to_ist(moment) if isinstance(moment, _dt.datetime) else parse_ist(moment)

    def advance(self, **kwargs):
        self._now = self._now + _dt.timedelta(**kwargs)
        return self._now
