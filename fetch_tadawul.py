import json
import math
import re
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
from pathlib import Path

import requests

CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
AST = timezone(timedelta(hours=3))
CENT = Decimal("0.01")
MARKET_OPEN = (10, 0)
RANGE_END = (10, 15)
ENTRY_CUTOFF = (14, 30)
MARKET_CLOSE = (15, 0)
ROOT = Path(__file__).resolve().parent
WATCHLIST_FILE = ROOT / "tadawul_watchlist.json"
OUTPUT_FILE = ROOT / "tadawul_snapshot.json"

HEADERS = {
    "User-Agent": "day-trader-skill Tadawul quote reader (public Yahoo Finance chart endpoint)",
    "Accept": "application/json",
}


def load_watchlist(path=WATCHLIST_FILE):
    try:
        stocks = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("could not load Tadawul watchlist: %s" % exc)
    if not isinstance(stocks, list) or not stocks:
        raise ValueError("Tadawul watchlist must be a non-empty JSON list")

    seen = set()
    result = []
    for stock in stocks:
        if not isinstance(stock, dict):
            raise ValueError("each watchlist entry must be an object")
        symbol = stock.get("symbol")
        name = stock.get("name")
        if not isinstance(symbol, str) or not re.fullmatch(r"\d{4}", symbol):
            raise ValueError("invalid Tadawul symbol: %r" % symbol)
        if not isinstance(name, str) or not name.strip():
            raise ValueError("missing company name for %s" % symbol)
        if symbol in seen:
            raise ValueError("duplicate Tadawul symbol: %s" % symbol)
        seen.add(symbol)
        result.append({"symbol": symbol, "name": name.strip(), "yahoo_symbol": symbol + ".SR"})
    return result


def _quote_time(timestamp):
    if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)) or timestamp <= 0:
        raise ValueError("Yahoo response has no valid quote timestamp")
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _money(value, rounding=ROUND_HALF_UP):
    return Decimal(str(value)).quantize(CENT, rounding=rounding)


def _plan_error(reason):
    return {"status": "blocked", "detail": reason}


def calculate_exit_plan(chart_result, now=None):
    """Apply trader-entry/exit ORB rules to today's closed Tadawul 5-minute bars."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    now_ast = now.astimezone(AST)
    local_day = now_ast.date()
    if local_day.weekday() not in (6, 0, 1, 2, 3):
        return {"status": "market_closed", "detail": "Tadawul is normally closed Friday and Saturday."}

    timestamps = chart_result.get("timestamp")
    quote_groups = (chart_result.get("indicators") or {}).get("quote")
    if not isinstance(timestamps, list) or not quote_groups or not isinstance(quote_groups[0], dict):
        return {"status": "unavailable", "detail": "Yahoo returned no 5-minute intraday bars."}
    series = quote_groups[0]
    highs, lows, closes = series.get("high"), series.get("low"), series.get("close")
    if not all(isinstance(values, list) for values in (highs, lows, closes)):
        return {"status": "unavailable", "detail": "Yahoo intraday bars are missing high, low, or close data."}

    bars = []
    for index, timestamp in enumerate(timestamps):
        if index >= len(highs) or index >= len(lows) or index >= len(closes):
            continue
        if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)):
            continue
        values = (highs[index], lows[index], closes[index])
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
               for value in values):
            continue
        start = datetime.fromtimestamp(timestamp, timezone.utc).astimezone(AST)
        end = start + timedelta(minutes=5)
        if start.date() == local_day and start.weekday() in (6, 0, 1, 2, 3) and end <= now_ast:
            bars.append({"start": start, "end": end, "high": values[0], "low": values[1], "close": values[2]})

    if now_ast.hour < MARKET_OPEN[0] or (now_ast.hour == MARKET_OPEN[0] and now_ast.minute < MARKET_OPEN[1]):
        return {"status": "waiting", "detail": "Waiting for the Tadawul session to open at 10:00 AST."}
    session_closed = now_ast.hour > MARKET_CLOSE[0] or (
        now_ast.hour == MARKET_CLOSE[0] and now_ast.minute >= MARKET_CLOSE[1])
    if session_closed:
        if not bars:
            return {"status": "unavailable", "detail": "No closed 5-minute bars were available for today's session."}
    if len(bars) < 3:
        if session_closed:
            return {"status": "unavailable", "detail": "Today's opening-range bars are incomplete."}
        return {"status": "waiting", "detail": "Waiting for the three completed opening-range bars (10:00-10:15 AST)."}

    opening_bars = {
        (bar["start"].hour, bar["start"].minute): bar
        for bar in bars if (bar["start"].hour, bar["start"].minute) in ((10, 0), (10, 5), (10, 10))
    }
    if len(opening_bars) != 3:
        return {"status": "unavailable", "detail": "Yahoo data is missing one or more opening-range bars."}

    opening_high = _money(max(bar["high"] for bar in opening_bars.values()))
    opening_low = _money(min(bar["low"] for bar in opening_bars.values()))
    if opening_high <= opening_low:
        return {"status": "unavailable", "detail": "Yahoo opening-range prices are invalid."}

    later_bars = [
        bar for bar in bars
        if bar["start"].date() == local_day
        and (bar["start"].hour, bar["start"].minute) >= RANGE_END
        and (bar["end"].hour, bar["end"].minute) <= ENTRY_CUTOFF
    ]
    trigger = next((bar for bar in sorted(later_bars, key=lambda item: item["start"])
                    if _money(bar["close"]) > opening_high), None)
    if trigger is None:
        if (now_ast.hour, now_ast.minute) > ENTRY_CUTOFF:
            return {
                "status": "expired",
                "detail": "No completed 5-minute bar closed above the opening-range high before 14:30 AST.",
                "opening_range": {"high": float(opening_high), "low": float(opening_low)},
            }
        return {
            "status": "waiting",
            "detail": "Waiting for a completed 5-minute close above the opening-range high.",
            "opening_range": {"high": float(opening_high), "low": float(opening_low)},
        }

    entry = _money(trigger["close"])
    stop = _money((opening_high + opening_low) / 2, ROUND_FLOOR)
    if stop >= entry:
        return _plan_error("Opening-range midpoint is at or above the triggered entry; no valid long exit plan.")
    risk = entry - stop
    if risk < entry * Decimal("0.0005"):
        return _plan_error("Opening-range midpoint stop is less than 0.05% below entry; no valid exit plan.")
    target = _money(entry + 2 * risk)
    reward_risk = _money((target - entry) / risk)
    signal_age = now_ast - trigger["end"]
    return {
        "status": "triggered",
        "detail": "Confirmed opening-range breakout; stop uses OR midpoint and target uses 2R.",
        "entry": float(entry),
        "entry_time_ast": trigger["end"].strftime("%H:%M"),
        "entry_time_utc": trigger["end"].astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "entry_bar_start_ast": trigger["start"].strftime("%H:%M"),
        "signal_age_minutes": max(0, int(math.ceil(signal_age.total_seconds() / 60))),
        "late_trigger": signal_age > timedelta(minutes=5),
        "opening_range": {"high": float(opening_high), "low": float(opening_low), "minutes": 15},
        "stop": float(stop),
        "stop_rule": "or_mid",
        "target": float(target),
        "target_r": 2.0,
        "risk_per_share": float(risk),
        "reward_risk": float(reward_risk),
        "flat_by_ast": "14:55",
        "source": "Yahoo Finance 5-minute bars",
    }


def fetch_yahoo_quote(yahoo_symbol, code, name, get=requests.get):
    response = get(
        CHART_URL.format(symbol=yahoo_symbol),
        params={"range": "1d", "interval": "5m"},
        headers=HEADERS,
        timeout=20,
    )
    response.raise_for_status()
    payload = response.json()
    chart = payload.get("chart") if isinstance(payload, dict) else None
    if not isinstance(chart, dict):
        raise ValueError("Yahoo response has no chart data")
    if chart.get("error"):
        raise ValueError("Yahoo returned an error: %s" % chart["error"])
    results = chart.get("result")
    if not isinstance(results, list) or not results:
        raise ValueError("Yahoo returned no quote for %s" % yahoo_symbol)

    meta = results[0].get("meta") or {}
    price = meta.get("regularMarketPrice")
    if isinstance(price, bool) or not isinstance(price, (int, float)) or price <= 0:
        raise ValueError("Yahoo returned no valid market price for %s" % yahoo_symbol)
    currency = meta.get("currency")
    if currency != "SAR":
        raise ValueError("expected SAR quote for %s, received %r" % (yahoo_symbol, currency))

    prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")
    change = None
    change_percent = None
    if isinstance(prev_close, (int, float)) and not isinstance(prev_close, bool) and prev_close > 0:
        change = round(float(price) - float(prev_close), 4)
        change_percent = round(change / float(prev_close) * 100, 2)

    return {
        "symbol": code,
        "yahoo_symbol": yahoo_symbol,
        "name": meta.get("shortName") or meta.get("longName") or name,
        "price": round(float(price), 2),
        "quote_time_utc": _quote_time(meta.get("regularMarketTime")),
        "prev_close": round(float(prev_close), 2) if isinstance(prev_close, (int, float)) else None,
        "change": change,
        "change_percent": change_percent,
        "currency": currency,
        "volume": meta.get("regularMarketVolume"),
        "source": "Yahoo Finance chart",
        "data_delay_note": "Yahoo Finance quote; exact delay is not guaranteed by this endpoint.",
        "exit_plan": calculate_exit_plan(results[0]),
    }


def main():
    stocks = load_watchlist()
    quotes = []
    for idx, stock in enumerate(stocks):
        try:
            quote = fetch_yahoo_quote(
                stock["yahoo_symbol"], stock["symbol"], stock["name"])
            print("Fetched %s: %s SAR at %s" % (
                stock["yahoo_symbol"], quote["price"], quote["quote_time_utc"]))
        except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
            quote = {
                "symbol": stock["symbol"],
                "yahoo_symbol": stock["yahoo_symbol"],
                "name": stock["name"],
                "price": None,
                "quote_time_utc": None,
                "currency": None,
                "error": str(exc),
                "source": "Yahoo Finance chart",
            }
            print("Unavailable %s: %s" % (stock["yahoo_symbol"], exc))
        quotes.append(quote)
        if idx < len(stocks) - 1:
            time.sleep(0.5)

    snapshot = {
        "updated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "source": "Yahoo Finance chart endpoint",
        "quote_delay_note": "Yahoo Finance quote delays vary; check each quote timestamp.",
        "quotes": quotes,
    }
    OUTPUT_FILE.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")
    print("Saved %d quote rows (%d valid) to %s" % (
        len(quotes), sum(q.get("price") is not None for q in quotes), OUTPUT_FILE))


if __name__ == "__main__":
    main()
