#!/usr/bin/env python3
"""Turn Alpaca 5Min bars into the Yahoo v8 chart JSON the trader-* scripts read offline.

The skills fetch from Yahoo/Stooq/SEC, which this environment cannot reach. Their scripts
take a saved chart file (--offline), so this adapter writes that file from bars that the
Alpaca paper tool returned. The skill scripts themselves are not changed.

  python3 adapter.py day   BARS_CSV_GZ DAY OUT_DIR [SYM ...]   one session, one chart per symbol
  (BARS can also be a list of saved Alpaca get_stock_bars files; see load_bars)
  python3 adapter.py hist  BARS_CSV_GZ FIRST LAST OUT_DIR SYM  60-day history for timemachine
"""
import csv
import gzip
import json
import os
import sys
from collections import defaultdict
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
REG_OPEN, REG_CLOSE = time(9, 30), time(16, 0)


def _rows_csv(csv_path):
    with gzip.open(csv_path, "rt", newline="") as fh:
        for r in csv.DictReader(fh):
            yield r["sym"], r["t"], r["o"], r["h"], r["l"], r["c"], r["v"]


def _rows_raw(paths):
    """Saved Alpaca get_stock_bars results (the tool's own JSON, one or more files)."""
    for p in paths:
        with open(p) as fh:
            text = fh.read()
        for sym, rows in json.loads(text[text.find("{"):])["data"]["bars"].items():
            for b in rows:
                if all(k in b for k in ("t", "o", "h", "l", "c", "v")):
                    yield sym, b["t"], b["o"], b["h"], b["l"], b["c"], b["v"]


def load_bars(src):
    """sym -> sorted list of {t (NY datetime), o, h, l, c, v} for regular-hours bars.

    src is a bars CSV (.csv.gz) or a list of saved Alpaca bar files. Raw bars are de-duplicated
    by bar start, so overlapping pulls are safe."""
    rows = _rows_raw(src) if isinstance(src, (list, tuple)) else _rows_csv(src)
    seen, out = set(), defaultdict(list)
    for sym, ts, o, h, l, c, v in rows:
        t = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(NY)
        if not (REG_OPEN <= t.time() < REG_CLOSE) or (sym, t) in seen:
            continue
        seen.add((sym, t))
        out[sym].append({"t": t, "o": float(o), "h": float(h), "l": float(l), "c": float(c), "v": float(v)})
    for sym in out:
        out[sym].sort(key=lambda b: b["t"])
    return out


def chart(sym, rows, prev_close):
    """One Yahoo v8 chart document for the given rows (all the same session or a history)."""
    last = rows[-1]
    meta = {
        "currency": "USD", "symbol": sym, "exchangeName": "NMS", "fullExchangeName": "NasdaqGS",
        "instrumentType": "EQUITY", "gmtoffset": -14400, "timezone": "EDT",
        "exchangeTimezoneName": "America/New_York",
        "regularMarketPrice": last["c"], "regularMarketTime": int(last["t"].timestamp()),
        "regularMarketVolume": int(sum(r["v"] for r in rows)),
        "chartPreviousClose": prev_close, "previousClose": prev_close,
        "dataGranularity": "5m", "validRanges": ["1d", "5d", "1mo", "3mo", "60d"],
    }
    return {"chart": {"result": [{
        "meta": meta,
        "timestamp": [int(r["t"].timestamp()) for r in rows],
        "indicators": {"quote": [{
            "open": [r["o"] for r in rows], "high": [r["h"] for r in rows],
            "low": [r["l"] for r in rows], "close": [r["c"] for r in rows],
            "volume": [int(r["v"]) for r in rows],
        }]},
    }], "error": None}}


def write(path, doc):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        json.dump(doc, fh)


def day_charts(csv_path, day, out_dir, syms=None, until=None, prefix=""):
    """Write <prefix><SYM>.json for one session day, cut at `until` (NY datetime) if given.

    Bars after `until` are never written, so no script can see the future."""
    bars = load_bars(csv_path)
    written = []
    for sym in sorted(bars):
        if syms and sym not in syms:
            continue
        today = [r for r in bars[sym] if r["t"].date() == day and (until is None or r["t"] <= until)]
        prior = [r for r in bars[sym] if r["t"].date() < day]
        if not today:
            continue
        prev = prior[-1]["c"] if prior else today[0]["o"]
        write(os.path.join(out_dir, prefix + sym + ".json"), chart(sym, today, prev))
        written.append(sym)
    return written


def hist_chart(csv_path, first, last, out_path, sym, until=None):
    """Write one symbol's regular-hours bars for first..last (inclusive), cut at `until`."""
    rows = [r for r in load_bars(csv_path).get(sym, [])
            if first <= r["t"].date() <= last and (until is None or r["t"] <= until)]
    if not rows:
        raise ValueError("no bars for %s between %s and %s" % (sym, first, last))
    write(out_path, chart(sym, rows, rows[0]["o"]))
    return len(rows)


if __name__ == "__main__":
    if len(sys.argv) >= 5 and sys.argv[1] == "day":
        n = day_charts(sys.argv[2], date.fromisoformat(sys.argv[3]), sys.argv[4], sys.argv[5:] or None)
        print("wrote %d charts" % len(n))
    elif len(sys.argv) == 7 and sys.argv[1] == "hist":
        n = hist_chart(sys.argv[2], date.fromisoformat(sys.argv[3]), date.fromisoformat(sys.argv[4]),
                       sys.argv[5], sys.argv[6])
        print("wrote %d bars" % n)
    else:
        print(__doc__)
