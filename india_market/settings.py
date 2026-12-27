"""Your trading rules, in rupees. Strict on purpose.

Unknown keys are refused (a typo must not silently turn a limit off), and anything that
sounds like a paper/live switch, margin, leverage, shorting, options, a broker or a secret is
refused with an explanation: those capabilities do not exist in this pack, so there is nothing
to configure. Limits cannot be disabled: max loss per trade, the daily loss limit, a stop and a
minimum reward:risk of at least 1 are always on.
"""

import datetime as _dt
import re
from decimal import Decimal

from .errors import MoneyError, SettingsError, SymbolError
from .money import D
from .symbols import parse_symbol
from .runtime_text import hhmm

DEFAULTS = {
    "budget_inr": "1000",
    "cash_buffer_pct": "10",
    "max_loss_per_trade_inr": "20",     # ALL-IN: price loss at the stop plus both legs' charges
    "max_position_pct": "90",
    "max_order_inr": "900",
    "min_order_inr": "50",
    "max_daily_loss_inr": "40",
    "max_trades_per_day": 2,            # entries per day; each round trip costs real charges
    "min_reward_risk": "1.5",           # judged AFTER charges (net reward / all-in loss)
    "require_stop": True,
    "no_entries_before": "09:30",
    "no_entries_after": "14:30",
    "flat_by": "15:15",
    "max_price_age_seconds": 120,
    "blocked": [],
}
_SUGGESTS_A_SWITCH = re.compile(r"paper|live|broker|margin|leverage|short|option|futur|fractional|pdt|api|token|"
                                r"secret|pass|totp|key|agent|credential", re.I)
MAX_PRICE_AGE_CAP = 300


def _dec(data, key, low=None, high=None, low_open=False):
    try:
        v = D(data[key])
    except (MoneyError, TypeError) as exc:
        raise SettingsError("%s: %s" % (key, exc))
    if low is not None and (v <= low if low_open else v < low):
        raise SettingsError("%s must be %s %s (got %s)" % (key, "above" if low_open else "at least", low, v))
    if high is not None and v > high:
        raise SettingsError("%s must be at most %s (got %s)" % (key, high, v))
    return v


def _int(data, key, low, high):
    v = data[key]
    if isinstance(v, bool) or not isinstance(v, int) or not low <= v <= high:
        raise SettingsError("%s must be a whole number from %d to %d" % (key, low, high))
    return v


class Settings(object):
    def __init__(self, data=None):
        merged = dict(DEFAULTS)
        for key, value in (data or {}).items():
            if key not in DEFAULTS:
                if _SUGGESTS_A_SWITCH.search(str(key)):
                    raise SettingsError(
                        "%r is not a setting and cannot be added: this pack is paper-only, cash-only, long-only "
                        "equities with no broker connection and no secrets, so there is nothing to switch" % key)
                raise SettingsError("unknown setting %r (a typo could silently change a limit)" % key)
            merged[key] = value
        if merged["require_stop"] is not True:
            raise SettingsError("require_stop cannot be turned off: every trade needs a stop")
        self.budget = _dec(merged, "budget_inr", 0, None, True)
        self.cash_buffer_pct = _dec(merged, "cash_buffer_pct", 0, 99)
        self.max_loss = _dec(merged, "max_loss_per_trade_inr", 0, None, True)
        self.max_position_pct = _dec(merged, "max_position_pct", 0, 100, True)
        self.max_order = _dec(merged, "max_order_inr", 0, None, True)
        self.min_order = _dec(merged, "min_order_inr", 0)
        self.max_daily_loss = _dec(merged, "max_daily_loss_inr", 0, None, True)
        self.max_trades = _int(merged, "max_trades_per_day", 1, 20)
        self.min_reward_risk = _dec(merged, "min_reward_risk", 1)
        self.max_price_age = _int(merged, "max_price_age_seconds", 5, MAX_PRICE_AGE_CAP)
        self.no_entries_before = hhmm(merged["no_entries_before"], "no_entries_before")
        self.no_entries_after = hhmm(merged["no_entries_after"], "no_entries_after")
        self.flat_by = hhmm(merged["flat_by"], "flat_by")
        if not (_dt.time(9, 15) <= self.no_entries_before < self.no_entries_after < self.flat_by <= _dt.time(15, 30)):
            raise SettingsError("times must satisfy 09:15 <= no_entries_before < no_entries_after < flat_by <= 15:30")
        if self.min_order > self.max_order:
            raise SettingsError("min_order_inr is above max_order_inr")
        if self.max_order > self.budget:
            raise SettingsError("max_order_inr is above the budget")
        if self.max_loss > self.max_daily_loss:
            raise SettingsError("max_loss_per_trade_inr is above max_daily_loss_inr: one trade could break the daily limit")
        if self.max_daily_loss > self.budget:
            raise SettingsError("max_daily_loss_inr is above the budget")
        blocked = merged["blocked"]
        if not isinstance(blocked, list):
            raise SettingsError("blocked must be a list of tickers")
        self.blocked = set()
        for item in blocked:
            try:
                self.blocked.add(parse_symbol(item).code)
            except SymbolError as exc:
                raise SettingsError("blocked: %s" % exc)
        self.cash_buffer = (self.budget * self.cash_buffer_pct / 100).quantize(Decimal("0.01"))

    @classmethod
    def from_file(cls, path):
        """(Settings, used_defaults). A missing file means the built-in defaults, and callers say so."""
        from .store import read_json
        data = read_json(path, "config", missing_ok=True)
        if data is None:
            return cls(), True
        if not isinstance(data, dict):
            raise SettingsError("config must be a JSON object")
        return cls(data), False
