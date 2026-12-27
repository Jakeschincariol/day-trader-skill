"""Tiny parsing helpers shared by settings and the tools."""

import datetime as _dt
import re

from .errors import SettingsError

_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def hhmm(value, key):
    m = _HHMM.match(str(value).strip())
    if not m:
        raise SettingsError('%s must be a time like "09:30" (IST)' % key)
    return _dt.time(int(m.group(1)), int(m.group(2)))
