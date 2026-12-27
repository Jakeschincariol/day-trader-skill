"""Indian ticker handling.

Accepts RELIANCE, reliance.ns, NSE:RELIANCE, M&M, BAJAJ-AUTO, RELIANCE.BO and
the index form ^NSEI. Derivative contract names (futures/options) are refused
at parse time: this assistant is cash-equity only.
"""

import re
from collections import namedtuple
from urllib.parse import quote  # string quoting only; no network code is imported

from .errors import SymbolError

_EQUITY = re.compile(r"^[A-Z0-9][A-Z0-9&\-]{0,19}$")
_INDEX = re.compile(r"^\^[A-Z0-9&\-]{1,20}$")

_MONTHS = "JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC"
_DERIVATIVE = [
    re.compile(r"\d{2}(%s)(\d{2})?\d*(FUT|CE|PE)$" % _MONTHS),   # NIFTY24DECFUT, X24DEC24000CE
    re.compile(r"\d{2}[1-9OND]\d{2}\d+(CE|PE)$"),                  # weekly: NIFTY2412524000CE
    re.compile(r"-(FUT|CE|PE)$"),                                  # NIFTY-30SEP25-24650-CE
]

Symbol = namedtuple("Symbol", "code exchange kind")


def _yahoo(sym):
    if sym.kind == "index":
        return sym.code
    return sym.code + (".NS" if sym.exchange == "NSE" else ".BO")


def yahoo_symbol(sym):
    """The Yahoo Finance form, e.g. RELIANCE.NS or M&M.NS."""
    return _yahoo(sym)


def yahoo_url_symbol(sym):
    """The same, quoted for use inside a URL path (M&M.NS -> M%26M.NS)."""
    return quote(_yahoo(sym), safe="")


def display(sym):
    return sym.code if sym.kind == "index" else "%s:%s" % (sym.exchange, sym.code)


def looks_like_derivative(code):
    c = str(code).upper()
    return any(p.search(c) for p in _DERIVATIVE)


def parse_symbol(text):
    if not isinstance(text, str) or not text.strip():
        raise SymbolError("empty ticker", "BAD_SYMBOL")
    s = text.strip().upper()
    exchange = "NSE"
    if s.startswith("NSE:"):
        s = s[4:]
    elif s.startswith("BSE:"):
        exchange, s = "BSE", s[4:]
    if s.startswith("^"):
        if not _INDEX.match(s):
            raise SymbolError("%r is not a valid index ticker" % text, "BAD_SYMBOL")
        return Symbol(s, "NSE", "index")
    if s.endswith(".NS"):
        s = s[:-3]
    elif s.endswith(".BO"):
        exchange, s = "BSE", s[:-3]
    # Derivative check first: contract names can be longer than an equity ticker,
    # and the person should be told the real reason, not "bad ticker".
    if re.match(r"^[A-Z0-9&\-]+$", s) and looks_like_derivative(s):
        raise SymbolError("%r looks like a futures/options contract; only cash equities are supported" % text,
                          "DERIVATIVE")
    if not _EQUITY.match(s):
        raise SymbolError(
            "%r is not a valid NSE/BSE ticker (letters, digits, & and - only, up to 20 characters)" % text,
            "BAD_SYMBOL")
    return Symbol(s, exchange, "equity")
