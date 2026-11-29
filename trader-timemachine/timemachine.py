#!/usr/bin/env python3
"""Time Machine for trader-timemachine. Standard library only.

Replays a planned day trade before you risk a dollar: 10,000 simulated runs of
the rest of the session from your entry, plus the same rule on every past
session in the data.

    python3 timemachine.py run                          # trader/plan.json, 10,000 replays, seed 19
    python3 timemachine.py run --write                  # also save trader/timemachine.json
    python3 timemachine.py run --until 16:00            # run to the close, not the plan's flat_by
    python3 timemachine.py run --seed 7 --replays 20000 --json
    python3 timemachine.py run --symbol TSLA --date 2026-10-19 --entry 364.18 \\
        --stop 358.32 --target 370.04 --entry-time "10:15 AM"
    python3 timemachine.py chart                        # ASCII fan chart of the replays
    python3 timemachine.py chart --from trader/timemachine.json

How the replays work:
  1. Fetch 60 days of 5-minute bars (Yahoo v8 chart, range=60d interval=5m;
     one request). Keep only FULL sessions before the plan's date: 78 bars,
     9:30 to 4:00 New York time. Half days, gaps and today are left out.
  2. The pool. Every bar becomes ratios to the previous bar's close:
     (open, high, low, close) / prev close. Then two filters (both skipped,
     with a note, when they would leave fewer than 20 sessions):
     outliers (an earnings or news proxy): a session whose largest bar range up
       to the plan's entry bar, (high - low) / prev close, is over 3x the median
       of every session's largest range up to that bar is left out (nothing after
       the entry bar decides it; --keep-outliers keeps it);
     --pool triggered (default): only the sessions where the plan's own entry
       rule (the history's orb rule, below) fired at or before the plan's
       entry bar. --pool all keeps every session.
     The history (6) always runs on every full session.
  3. One replay starts at the entry price and walks the rest of the session,
     scaling each drawn bar's ratios to the current price. --method:
     block (default): the bars come in runs of --block (default 6, 30
       minutes). Each run is a real stretch of ONE randomly chosen past
       session (random.randrange) at the same slots shifted by one
       randint(-window, window), the shift reflected off the slot edges 1 and
       77 (not clipped). Runs chain by ratios, so the price carries on from the
       last close. Within a run the stock's own autocorrelation and volatility
       clustering survive; across runs there are still far more distinct paths
       than sessions.
     bar: the reel's sim.py, draw for draw: for each bar i a slot j = i +
       randint(-window, window) clipped to 1..77, then one past bar from that
       slot (random.choice). Every bar comes from a different random day, so
       the day's volatility regime, trend and fat tails average away. With
       --pool all --keep-outliers --until 16:00 on the reel's plan it gives the
       reel's numbers bit for bit.
     day: one random past session's own bars, whole, from the entry bar on.
       It keeps everything about a real day, but 10,000 replays of N sessions
       have at most N different outcomes.
     The stop is checked before the target in every bar, so a bar that
     touches both counts as the stop (the conservative call).
  4. Outcomes: "target" or "stop" (whichever was touched first), or "neither"
     when the trade is still open at --until (default: the plan's flat_by,
     rounded down to the bar that closes by then and moved up with a 1:00 p.m.
     early close as trader-exit does it; with no flat_by, 16:00, the close,
     or 13:00 on an NYSE early-close day).
     "green" = target first, or above the entry at --until (below for a sell).
     R = the target's R at the target, otherwise (fill - entry) / risk. A
     stop fills at the worse of the stop and that bar's open, so a bar that
     opens through the stop costs more than 1R; a target fills at the target
     (no gap bonus); a trade still open fills at the price at --until.
     --cost-bps B (default 0, not modeled) takes B basis points a side off
     every R, (entry + fill) x B / 10,000 / risk, and moves break-even to
     (1 + c) / (1 + R) with c = the round trip at the entry price, in R.
     The report also counts the replays whose stop bar also touched the
     target (counted as the stop) and those that gapped through the stop.
  5. The price at --until: median and the 5th to 95th percentile of all
     replays (pct(a, q) = sorted a at index int(q * n)). The fan chart uses a
     second run of 2,000 paths with the same seed (the same draws as the
     first 2,000 replays). The histogram has 24 bins
     between the 1st and 99th percentile.
  6. History: the plan's own rule (an opening-range breakout with the same
     opening range, stop rule and target R) re-run on every one of those past
     full sessions, same stop-first rule. The entry follows trader-entry: the
     first bar after the range to close beyond it, closing no earlier than
     no_entries_before and no later than no_entries_after (trader/config.json,
     default 09:45 and 15:30; on an early close the cutoff moves up with the
     close), with volume of at least min_volume_x times the range bars'
     average when the plan carries min_volume_x. A bar closing at --until is
     never an entry (nothing left to hold). An atr stop is K x ATR(14) of
     each past session's own bars up to its entry bar (trader-exit's ATR:
     true range, the session's first bar high - low); a fixed-price stop
     becomes the plan's stop distance as a percent of the entry.

The verdict line looks at the replays that hit one side (target or stop) and
compares the target's share of them, target / (target + stop), with the share
that breaks even at the plan's target R: 1 / (1 + R), so 50 % at 1R and 33 % at
2R. The gap, in percentage points:
  less than 5 points    "Close to a coin flip" (1R) / "Close to break-even" (other R)
  5 to 15 points        "Leans toward the target" / "Leans toward the stop"
  15 points or more     "Strongly toward the target" / "Strongly toward the stop"
First, though, the sampling error. 10,000 replays built from 59 past days are
still 59 days of evidence, so the 95 % Wilson interval on the target's share
(z = 1.96) uses n = the past sessions behind the replays that hit a side (the
pool's sessions times p_target + p_stop), never the replay count and never every
session when most replays hit neither. When that interval covers the break-even share, the verdict reads
  "Inconclusive: the past sessions cannot tell this apart from break-even. ..."
and the lean wording above is printed under it as "For information only: ...".
The history's target share gets its own Wilson interval, n = target + stop.
Below it: a note when more than 40 % of the replays hit neither (the price at
--until decides those), and the average R when its sign goes against the lean.

5-minute bars only: Yahoo keeps 60 days of 5-min bars but only about 7 days of
1-min bars, too few sessions for a fair pool. The run refuses with a plain
message when there are fewer than 20 full sessions or the entry bar is not in
the data. Same plan, same data and same --seed give the same numbers on any
machine. A simulation built from the stock's own recent bars is not a
prediction: earnings, news and halts can do what the last 60 days never did.

Data: https://query2.finance.yahoo.com/v8/finance/chart/<T>?range=60d&interval=5m
(unofficial and free, can lag; falls back to query1 on 429 or 5xx).
--offline FILE reads a saved chart JSON (.json or .json.gz) instead.
Times are New York (ET) wall-clock; --now "2026-10-19 10:15" pins the clock.
"""

import argparse
import datetime
import gzip
import json
import math
import os
import random
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


# >>> schema-version (generated from tools/schema_block.py by tools/sync_calendar.py; edit it there, not here)
# The files the skills pass to each other carry a top-level "schema" number (see SCHEMAS.md).
# A file without the key is version 1 (older files). A newer or malformed number is refused.
SCHEMA_VERSION = 1


def schema_problem(doc, what):
    """None when this tool may read doc, else a message naming `what` (the file) to show the user."""
    if not isinstance(doc, dict) or "schema" not in doc:
        return None
    v = doc["schema"]
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        return ("%s has \"schema\": %s, which is not a whole number from 1 up. Not guessing what it "
                "means: fix or remove that key (this tool writes schema %d)." % (what, json.dumps(v), SCHEMA_VERSION))
    if v > SCHEMA_VERSION:
        return ("%s is schema %d, but this tool only knows schema %d (the file was written by a newer "
                "day-trader-skill). Update the plugin before using this file; not guessing at a newer format."
                % (what, v, SCHEMA_VERSION))
    return None
# <<< schema-version


# >>> nyse-calendar (generated from tools/calendar_block.py by tools/sync_calendar.py; edit it there, not here)
CALENDAR_FIRST_YEAR = 2022  # the market has closed for Juneteenth since 2022
CALENDAR_LAST_YEAR = 2030   # years past the published calendars are rule-derived; extend with care
CALENDAR_YEARS = tuple(range(CALENDAR_FIRST_YEAR, CALENDAR_LAST_YEAR + 1))
# One-off closures no rule can predict (days of mourning, storms). Add a line when NYSE announces one.
NYSE_EXTRA_CLOSURES = {
    "2025-01-09": "National Day of Mourning (President Carter)",
}


def _easter(year):
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    x = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * x) // 451
    month = (h + x - 7 * m + 114) // 31
    day = (h + x - 7 * m + 114) % 31 + 1
    return datetime.date(year, month, day)


def _nth_weekday(year, month, weekday, n):
    d = datetime.date(year, month, 1)
    d += datetime.timedelta(days=(weekday - d.weekday()) % 7)
    return d + datetime.timedelta(weeks=n - 1)


def _last_weekday(year, month, weekday):
    d = datetime.date(year + (month == 12), month % 12 + 1, 1) - datetime.timedelta(days=1)
    return d - datetime.timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d, name, new_year=False):
    """(date, label) with the NYSE weekend rule: Saturday is taken on Friday, Sunday on Monday.
    New Year's Day on a Saturday is not moved, so that Friday is a trading day (returns None)."""
    if d.weekday() == 5:
        if new_year:
            return None
        return d - datetime.timedelta(days=1), name + " (observed)"
    if d.weekday() == 6:
        return d + datetime.timedelta(days=1), name + " (observed)"
    return d, name


def nyse_holidays(year):
    """{"YYYY-MM-DD": name} for the ten regular NYSE holidays of one year."""
    rows = [
        _observed(datetime.date(year, 1, 1), "New Year's Day", True),
        (_nth_weekday(year, 1, 0, 3), "Martin Luther King, Jr. Day"),
        (_nth_weekday(year, 2, 0, 3), "Washington's Birthday"),
        (_easter(year) - datetime.timedelta(days=2), "Good Friday"),
        (_last_weekday(year, 5, 0), "Memorial Day"),
        _observed(datetime.date(year, 6, 19), "Juneteenth National Independence Day"),
        _observed(datetime.date(year, 7, 4), "Independence Day"),
        (_nth_weekday(year, 9, 0, 1), "Labor Day"),
        (_nth_weekday(year, 11, 3, 4), "Thanksgiving Day"),
        _observed(datetime.date(year, 12, 25), "Christmas Day"),
    ]
    return {r[0].isoformat(): r[1] for r in rows if r}


def nyse_early_closes(year):
    """{"YYYY-MM-DD": name} for the 1:00 p.m. ET closes of one year."""
    out = {}
    thanks = _nth_weekday(year, 11, 3, 4)
    out[(thanks + datetime.timedelta(days=1)).isoformat()] = "day after Thanksgiving"
    if datetime.date(year, 7, 3).weekday() < 5 and datetime.date(year, 7, 4).weekday() < 5:
        out[datetime.date(year, 7, 3).isoformat()] = "day before Independence Day"
    if datetime.date(year, 12, 24).weekday() < 5 and datetime.date(year, 12, 25).weekday() < 5:
        out[datetime.date(year, 12, 24).isoformat()] = "Christmas Eve"
    return out


NYSE_HOLIDAYS = {}
NYSE_EARLY_CLOSE = {}  # 1:00 p.m. ET
for _year in CALENDAR_YEARS:
    NYSE_HOLIDAYS.update(nyse_holidays(_year))
    NYSE_EARLY_CLOSE.update(nyse_early_closes(_year))
NYSE_HOLIDAYS.update(NYSE_EXTRA_CLOSURES)
# <<< nyse-calendar

UA = "Mozilla/5.0 (compatible; day-trader-skill/2.0; +https://github.com/Jakeschincariol/day-trader-skill)"
PAUSE = 0.5          # seconds between requests: be polite to free endpoints
BACKOFF = 5.0        # seconds to wait once after a 429
HOSTS = ("query2", "query1")
INTERVAL = 300       # 5-minute bars, in seconds
SESSION_BARS = 78    # 9:30 to 16:00 in 5-minute bars
OPEN_MIN = 9 * 60 + 30
CLOSE_MIN = 16 * 60
MIN_SESSIONS = 20
SAMPLE_PATHS = 160
BAND_PATHS = 2000
BAND_Q = (0.05, 0.25, 0.5, 0.75, 0.95)
HIST_BINS = 24
COIN_FLIP = 0.05     # verdict thresholds, see the docstring
STRONG = 0.15
MANY_NEITHER = 0.40
EPOCH = datetime.datetime(1970, 1, 1)
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
EARLY_MIN = 13 * 60


class TMError(Exception):
    pass


# ---------------------------------------------------------------- time (copied from trader-alerts)

def _nth_sunday(year, month, n):
    d = datetime.date(year, month, 1)
    d += datetime.timedelta(days=(6 - d.weekday()) % 7)
    return d + datetime.timedelta(weeks=n - 1)


def eastern_offset(utc):
    """Hours from UTC for New York: -4 in daylight time, -5 otherwise.
    DST runs from 2:00 a.m. on the second Sunday of March to 2:00 a.m. on the
    first Sunday of November (US rule since 2007)."""
    y = utc.year
    start = datetime.datetime.combine(_nth_sunday(y, 3, 2), datetime.time(7, 0))   # 2:00 EST
    end = datetime.datetime.combine(_nth_sunday(y, 11, 1), datetime.time(6, 0))    # 2:00 EDT
    naive = utc.replace(tzinfo=None)
    return -4 if start <= naive < end else -5


def to_eastern(utc):
    return utc.replace(tzinfo=None) + datetime.timedelta(hours=eastern_offset(utc))


def eastern_to_utc(local):
    for off in (-4, -5):
        utc = local - datetime.timedelta(hours=off)
        if eastern_offset(utc) == off:
            return utc
    return local + datetime.timedelta(hours=5)


def parse_now(text):
    """ISO time -> naive UTC. A time without an offset is taken as New York time."""
    if not text:
        return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None)
    t = text.strip().replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(t)
    except ValueError:
        raise TMError("--now wants a time like \"2026-10-19 10:15\" (New York) or ...Z (UTC)")
    if dt.tzinfo is None:
        return eastern_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def utc_of(ts):
    return EPOCH + datetime.timedelta(seconds=int(ts))


def parse_clock(text, what):
    """'10:15 AM', '10:15am', '15:55' or '3:55' (a bare 1 to 8 o'clock means p.m.) -> minutes after midnight."""
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*(?:([AaPp])\.?\s*[Mm]\.?)?\s*$", str(text or ""))
    if not m:
        raise TMError("%s wants a New York time like 10:15 AM or 15:55, not %r" % (what, text))
    h, mi, ap = int(m.group(1)), int(m.group(2)), (m.group(3) or "").lower()
    if mi > 59 or h > 23 or (ap and not 1 <= h <= 12):
        raise TMError("%s %r is not a clock time" % (what, text))
    if ap == "p" and h != 12:
        h += 12
    elif ap == "a" and h == 12:
        h = 0
    elif not ap and 1 <= h <= 8:
        h += 12
    return h * 60 + mi


def clock12(minutes):
    h, m = divmod(minutes, 60)
    return "%d:%02d %s" % (h % 12 or 12, m, "AM" if h < 12 else "PM")


def clock24(minutes):
    return "%02d:%02d" % divmod(minutes, 60)


# ---------------------------------------------------------------- data

def chart_url(sym, host="query2"):
    return "https://%s.finance.yahoo.com/v8/finance/chart/%s?range=60d&interval=5m" % (
        host, urllib.parse.quote(sym.upper().replace(".", "-")))


def _sleep(seconds):
    time.sleep(seconds)


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def fetch_chart(sym):
    """One request for 60 days of 5-min bars. query2 first, one retry after a 429,
    then query1 on 429 or 5xx."""
    last = None
    for n, host in enumerate(HOSTS):
        if n:
            _sleep(PAUSE)
        for attempt in (0, 1):
            url = chart_url(sym, host)
            try:
                return _get(url)
            except urllib.error.HTTPError as e:
                last = e.code
                try:
                    e.close()
                except Exception:
                    pass
                if e.code == 429 and attempt == 0:
                    _sleep(BACKOFF)
                    continue
                if e.code == 429 or e.code >= 500:
                    break
                if e.code == 404:
                    raise TMError("Yahoo has no chart for %s (HTTP 404): check the ticker" % sym.upper())
                raise TMError("Yahoo answered HTTP %d for %s" % (e.code, sym.upper()))
            except urllib.error.URLError as e:
                raise TMError("could not reach Yahoo: %s" % e.reason)
            except OSError as e:
                raise TMError("could not reach Yahoo: %s" % e)
    if last == 429:
        raise TMError("Yahoo is rate limiting (HTTP 429). Wait a minute and run it again.")
    raise TMError("Yahoo answered HTTP %s for %s on both hosts. Try again later." % (last, sym.upper()))


def read_offline(path, sym):
    """A saved Yahoo chart file (.json or .json.gz), or a folder holding <SYM>-60d5m.json(.gz)."""
    if os.path.isdir(path):
        for name in ("%s-60d5m.json" % sym.upper(), "%s-60d5m.json.gz" % sym.upper()):
            if os.path.exists(os.path.join(path, name)):
                path = os.path.join(path, name)
                break
        else:
            raise TMError("no %s-60d5m.json(.gz) in %s" % (sym.upper(), path))
    if not os.path.exists(path):
        raise TMError("no offline chart file %s" % path)
    opener = gzip.open if path.endswith(".gz") else open
    try:
        with opener(path, "rt", encoding="utf-8") as fh:
            return fh.read()
    except OSError as e:
        raise TMError("could not read %s: %s" % (path, e))


def chart_result(text, sym):
    try:
        data = json.loads(text)
    except ValueError:
        raise TMError("Yahoo returned something that is not JSON for %s" % sym.upper())
    chart = data.get("chart") if isinstance(data, dict) else None
    if not isinstance(chart, dict):
        raise TMError("Yahoo returned something unexpected for %s" % sym.upper())
    res = chart.get("result")
    if not res:
        err = chart.get("error") or {}
        raise TMError("Yahoo has no data for %s: %s" % (sym.upper(), err.get("description") or "unknown ticker"))
    return res[0]


def parse_bars(result, now_utc):
    """Yahoo chart result -> (meta, bars, dropped). Regular-session 5-min bars only,
    oldest first. Dropped: bars with a missing price, bars off the 5-minute grid
    (the live tick, e.g. 10:49:45), bars not complete yet (now < start + 5 min,
    where now is the earlier of --now and the data's own regularMarketTime), and
    bars outside 9:30 to 16:00 New York time."""
    meta = result.get("meta") or {}
    stamps = result.get("timestamp") or []
    q = ((result.get("indicators") or {}).get("quote") or [{}])[0] or {}
    cols = [q.get(k) or [] for k in ("open", "high", "low", "close", "volume")]
    as_of = now_utc
    rmt = meta.get("regularMarketTime")
    if isinstance(rmt, (int, float)) and utc_of(rmt) < as_of:
        as_of = utc_of(rmt)
    dropped = {"no_price": 0, "off_grid": 0, "not_complete": 0, "outside_hours": 0}
    bars = {}
    for i, ts in enumerate(stamps):
        o, h, l, c, v = [col[i] if i < len(col) else None for col in cols]
        if ts is None or None in (o, h, l, c):
            dropped["no_price"] += 1
            continue
        ts = int(ts)
        if ts % INTERVAL:
            dropped["off_grid"] += 1
            continue
        start = utc_of(ts)
        local = to_eastern(start)
        mins = local.hour * 60 + local.minute - OPEN_MIN
        if mins < 0 or mins >= SESSION_BARS * 5:
            dropped["outside_hours"] += 1
            continue
        if start + datetime.timedelta(seconds=INTERVAL) > as_of:
            dropped["not_complete"] += 1
            continue
        bars[ts] = {"date": local.date().isoformat(), "slot": mins // 5, "start": local.strftime("%H:%M"),
                    "o": o, "h": h, "l": l, "c": c, "v": v or 0}
    return meta, [bars[t] for t in sorted(bars)], dropped


def split_sessions(bars):
    """{date: {slot: bar}}."""
    days = {}
    for b in bars:
        days.setdefault(b["date"], {})[b["slot"]] = b
    return days


def full_sessions(days, before):
    """Full sessions (all 78 bars) strictly before the plan's date, oldest first,
    and the short ones that were left out (half days, gaps)."""
    full, short = [], []
    for d in sorted(days):
        if d >= before:
            continue
        s = days[d]
        if len(s) == SESSION_BARS:
            full.append((d, [s[i] for i in range(SESSION_BARS)]))
        else:
            short.append({"date": d, "bars": len(s)})
    return full, short


# ---------------------------------------------------------------- the simulation (sim.py)

def build_pool(sessions):
    """pool[i] = every past session's bar i as (o, h, l, c) / bar i-1's close, in date order."""
    pool = [[] for _ in range(SESSION_BARS)]
    for _, D in sessions:
        for i in range(1, SESSION_BARS):
            pc = D[i - 1]["c"]
            pool[i].append((D[i]["o"] / pc, D[i]["h"] / pc, D[i]["l"] / pc, D[i]["c"] / pc))
    return pool


def pct(a, q):
    return a[min(len(a) - 1, int(q * len(a)))]


def cost_r(bps, entry, exit_price, risk):
    """Round-trip cost in R: bps per side on the entry and on the exit price."""
    return bps / 10000.0 * (entry + exit_price) / risk


METHODS = ("block", "bar", "day")
BLOCK = 6            # bars per block in the block bootstrap (30 minutes)


def build_ratios(sessions):
    """Per session, bar i as (o, h, l, c) / bar i-1's close (index 0 unused): the
    block and day methods take whole runs of bars from one session."""
    return [[None] + [(D[i]["o"] / D[i - 1]["c"], D[i]["h"] / D[i - 1]["c"], D[i]["l"] / D[i - 1]["c"],
                       D[i]["c"] / D[i - 1]["c"]) for i in range(1, SESSION_BARS)] for _, D in sessions]


def reflect_shift(d, first, end):
    """Shift d of a block covering slots first..end, reflected back off the slot
    edges 1 and 77. Clipping would pile draws onto the edge slot; reflecting does the
    opposite and draws the edge slot a little LESS often (a shift of 0 is one outcome
    where the interior slots get two), so the 3:55 PM bar is used about a fifth of
    the time when a block ends there. The effect is small and is not corrected."""
    lo, hi = 1 - first, SESSION_BARS - 1 - end
    if d > hi:
        d = 2 * hi - d
    if d < lo:
        d = 2 * lo - d
    return max(lo, min(hi, d))


def drawer(method, pool, k, last, window, block):
    """f(rng) -> the (o, h, l, c) ratios for bars k+1..last of one replay.
    bar:   each bar from pool[slot] (build_pool), slot = i +- window clipped to
           1..77, the reel's sim.py draw for draw.
    block: runs of `block` bars, each run from one random past session (pool =
           build_ratios) at the same slots shifted by one +- window draw per run,
           reflected at the slot edges.
    day:   one random past session's own bars k+1..last, whole (at most one
           outcome per past session)."""
    if method == "bar":
        def slot(rng, i):
            return i if window == 0 else min(SESSION_BARS - 1, max(1, i + rng.randint(-window, window)))

        def draw(rng):
            choice = rng.choice
            return [choice(pool[slot(rng, i)]) for i in range(k + 1, last + 1)]
        return draw
    n_s = len(pool)
    if method == "day":
        def draw_day(rng):
            return pool[rng.randrange(n_s)][k + 1:last + 1]
        return draw_day

    def draw_block(rng):
        out, i = [], k + 1
        while i <= last:
            end = min(last, i + block - 1)
            R = pool[rng.randrange(n_s)]
            d = reflect_shift(rng.randint(-window, window), i, end) if window else 0
            out.extend(R[i + d:end + d + 1])
            i = end + 1
        return out
    return draw_block


def simulate(pool, entry, stop, target, k, last, replays=10000, seed=19, window=2, side="buy", cost_bps=0.0,
             method="bar", block=BLOCK):
    """Monte Carlo replays of bars k+1..last, drawn by `method` (see drawer). With
    method "bar" (and pool = build_pool) the draws and their order are the reel's
    sim.py. A stop fills at the worse of the stop and the bar's open (a gap through
    the stop costs more than 1R); a target fills at the target. cost_bps per side
    comes off every replay's R."""
    long = side == "buy"
    risk = (entry - stop) if long else (stop - entry)
    r_target = round(((target - entry) if long else (entry - target)) / risk, 4)
    fills, gaps, both = [], 0, 0
    draw = drawer(method, pool, k, last, window, block)

    rng = random.Random(seed)
    outcomes, closes, paths = [], [], []
    for n in range(replays):
        p = entry
        outcome = None
        keep = n < SAMPLE_PATHS
        path = [entry]
        fill = None
        for o, h, l, c in draw(rng):
            hi, lo, cl = p * h, p * l, p * c
            if outcome is None:
                if long:
                    if lo <= stop:
                        outcome = "stop"        # both inside one bar: count the loss (conservative)
                        fill = min(stop, p * o)
                        both += hi >= target
                    elif hi >= target:
                        outcome = "target"
                else:
                    if hi >= stop:
                        outcome = "stop"
                        fill = max(stop, p * o)
                        both += lo <= target
                    elif lo <= target:
                        outcome = "target"
                if fill is not None and fill != stop:
                    gaps += 1
            p = cl
            if keep:
                path.append(round(p, 2))
        fills.append(fill)
        outcomes.append(outcome or "close")
        closes.append(p)
        if keep:
            paths.append(path)
    cnt = {x: outcomes.count(x) for x in ("target", "stop", "close")}
    green = sum(1 for o, p in zip(outcomes, closes)
                if o == "target" or (o == "close" and (p > entry if long else p < entry)))
    Rs, stop_Rs = [], []
    for o, p, f in zip(outcomes, closes, fills):
        x = target if o == "target" else f if o == "stop" else p
        gross = r_target if o == "target" else ((x - entry) if long else (entry - x)) / risk
        if o == "stop":
            stop_Rs.append(gross)
        Rs.append(gross - cost_r(cost_bps, entry, x, risk))
    srt = sorted(closes)
    # percentile bands per bar for the fan chart: a second run of 2,000 paths, same seed
    rng = random.Random(seed)
    allp = []
    for n in range(BAND_PATHS):
        p = entry
        path = [entry]
        for o, h, l, c in draw(rng):
            p = p * c
            path.append(p)
        allp.append(path)
    distinct = len(set(tuple(round(x, 6) for x in pp) for pp in allp))
    bands = []
    for j in range(last - k + 1):
        col = sorted(pp[j] for pp in allp)
        bands.append([round(pct(col, q), 2) for q in BAND_Q])
    lo_, hi_ = pct(srt, 0.01), pct(srt, 0.99)
    W = (hi_ - lo_) / HIST_BINS
    bins = [0] * HIST_BINS
    for c in srt:
        b = int((c - lo_) / W) if W > 0 else 0
        if 0 <= b < HIST_BINS:
            bins[b] += 1
    return {
        "replays": replays, "seed": seed, "window": window, "bars_left": last - k,
        "method": method, "block": block if method == "block" else None,
        "distinct_band_paths": distinct,
        "p_target": round(cnt["target"] / replays, 4), "p_stop": round(cnt["stop"] / replays, 4),
        "p_neither": round(cnt["close"] / replays, 4), "p_green": round(green / replays, 4),
        "median_close": round(pct(srt, 0.5), 2), "p5_close": round(pct(srt, 0.05), 2),
        "p95_close": round(pct(srt, 0.95), 2), "avg_R": round(statistics.mean(Rs), 3),
        "r_at_target": r_target, "cost_bps": cost_bps, "cost_r": round(cost_r(cost_bps, entry, entry, risk), 4),
        "p_stop_gap": round(gaps / replays, 4), "p_both_touched": round(both / replays, 4),
        "avg_stop_R": round(statistics.mean(stop_Rs), 3) if stop_Rs else None,
        "band_paths": BAND_PATHS, "bands": bands, "sample_paths": paths,
        "hist": {"lo": round(lo_, 2), "hi": round(hi_, 2), "bins": bins},
    }


# ---------------------------------------------------------------- stop rules and the history replay

def cents_away(x, long):
    """Round a stop to the cent, away from the entry: down for a buy, up for a sell."""
    c = round(x * 100, 4)
    return (math.floor(c) if long else math.ceil(c)) / 100.0


def opening_range(D, n):
    """(high, low) of the first n bars of a session given as {slot: bar} or a list."""
    rows = [D[i] for i in range(n)]
    return max(b["h"] for b in rows), min(b["l"] for b in rows)


ATR_BARS = 14        # trader-exit's ATR(14)
ENTRY_DEFAULTS = {"no_entries_before": "09:45", "no_entries_after": "15:30"}   # trader-entry's config defaults


def atr_of(bars, n=ATR_BARS):
    """trader-exit's ATR: the average true range of the last n bars (all of them if
    fewer). The session's first bar uses its own high - low (no overnight gap)."""
    trs, prev = [], None
    for b in bars:
        tr = b["h"] - b["l"]
        if prev is not None:
            tr = max(tr, abs(b["h"] - prev), abs(b["l"] - prev))
        trs.append(tr)
        prev = b["c"]
    use = trs[-n:]
    return sum(use) / len(use), len(use)


def hhmm_min(text, what):
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", str(text or ""))
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise TMError("%s wants HH:MM (New York), not %r" % (what, text))
    return int(m.group(1)) * 60 + int(m.group(2))


def entry_window(cfg, end_min):
    """(first, last) entry-bar CLOSE times in minutes, as trader-entry sets them: no
    entries before no_entries_before or after no_entries_after; on an early close
    the cutoff moves up with the close (15:30 becomes 12:30), and one already
    before the early close stays."""
    cfg = cfg or ENTRY_DEFAULTS
    before = hhmm_min(cfg.get("no_entries_before") or ENTRY_DEFAULTS["no_entries_before"], "no_entries_before")
    after = hhmm_min(cfg.get("no_entries_after") or ENTRY_DEFAULTS["no_entries_after"], "no_entries_after")
    if after >= end_min:
        moved = after - (CLOSE_MIN - end_min)
        after = moved if moved > OPEN_MIN else end_min
    return before, after


def rule_stop(rule, oh, ol, entry, long, bars=None):
    """The rule's stop for one session. An atr stop is K x ATR(14) of that session's
    own bars up to and including its entry bar (bars), as trader-exit computes it."""
    r = rule["stop_rule"]
    if r == "or_mid":
        return cents_away((oh + ol) / 2, long)
    if r in ("or_low", "or_high"):
        return cents_away(ol if long else oh, long)
    if r == "atr":
        a = atr_of(bars)[0] * rule["atr_k"]
        return cents_away(entry - a if long else entry + a, long)
    frac = rule["stop_pct"] / 100.0
    return cents_away(entry * (1 - frac) if long else entry * (1 + frac), long)


def trigger_bar(D, rule, last, long, window=None):
    """The session's entry bar under the plan's own rule, as trader-entry finds it:
    the first bar after the opening range that closes beyond it, closing inside the
    entry window, with volume of at least min_volume_x times the range bars'
    average when the rule has one (a thin bar is skipped, the scan goes on). The
    last bar (the --until bar) never counts: an entry there has nothing left to
    hold. None when nothing qualifies."""
    n = rule["or_minutes"] // 5
    first, cutoff = window or entry_window(None, CLOSE_MIN)
    oh, ol = opening_range(D, n)
    mvx = rule.get("min_volume_x")
    avg = sum(D[i]["v"] for i in range(n)) / float(n)
    for i in range(n, last):
        end = OPEN_MIN + 5 * (i + 1)
        if end < first or end > cutoff:
            continue
        if D[i]["c"] > oh if long else D[i]["c"] < ol:
            if mvx and (not avg or D[i]["v"] / avg < mvx):
                continue
            return i
    return None


def history_replay(sessions, rule, last, side="buy", cost_bps=0.0, window=None):
    """The plan's rule on every past full session: entry = trigger_bar (the entry
    window, min_volume_x, never the last bar), then stop first, then target, bar by
    bar, else the close at --until. A stop fills at the worse of the stop and that
    bar's real open; cost_bps per side comes off each trade's R."""
    long = side == "buy"
    n = rule["or_minutes"] // 5
    trades = []
    for d, D in sessions:
        oh, ol = opening_range(D, n)
        kk = trigger_bar(D, rule, last, long, window)
        if kk is None:
            continue
        e = round(D[kk]["c"], 2)
        s = rule_stop(rule, oh, ol, e, long, D[:kk + 1])
        risk = (e - s) if long else (s - e)
        if risk <= 0:
            continue
        t = round(e + rule["target_r"] * risk, 2) if long else round(e - rule["target_r"] * risk, 2)
        oc, x = None, D[last]["c"]
        for b in D[kk + 1:last + 1]:
            if (b["l"] <= s) if long else (b["h"] >= s):
                oc, x = "stop", (min(s, b["o"]) if long else max(s, b["o"]))
                break
            if (b["h"] >= t) if long else (b["l"] <= t):
                oc, x = "target", t
                break
        R = ((x - e) if long else (e - x)) / risk - cost_r(cost_bps, e, x, risk)
        trades.append({"date": d, "time": clock12(OPEN_MIN + 5 * (kk + 1)), "entry": e, "stop": s, "target": t,
                       "outcome": oc or "close", "R": round(R, 2)})
        if oc == "stop" and x != s:
            trades[-1]["fill"] = round(x, 2)
        if rule["stop_rule"] == "atr":
            trades[-1]["atr"] = round(atr_of(D[:kk + 1])[0], 4)
    first, cutoff = window or entry_window(None, CLOSE_MIN)
    return {
        "entry_window": [clock24(first), clock24(cutoff)],
        "sessions": len(sessions), "triggered": len(trades),
        "target": sum(1 for x in trades if x["outcome"] == "target"),
        "stop": sum(1 for x in trades if x["outcome"] == "stop"),
        "close": sum(1 for x in trades if x["outcome"] == "close"),
        "green": sum(1 for x in trades if x["R"] > 0),
        "avg_R": round(statistics.mean(x["R"] for x in trades), 3) if trades else None,
        "rule": rule, "trades": trades,
    }


# ---------------------------------------------------------------- the plan

def _num(v, what):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise TMError("the plan needs a number for %s, got %r" % (what, v))
    if not x > 0 or math.isinf(x):
        raise TMError("the plan's %s must be a positive price, got %r" % (what, v))
    return x


def load_plan(a, now_utc):
    """The plan from --plan (trader/plan.json) or from the flags, checked and normalized."""
    if a.symbol:
        missing = [f for f in ("entry", "stop", "target", "entry_time") if getattr(a, f) is None]
        if missing:
            raise TMError("with --symbol also give %s" % ", ".join("--" + m.replace("_", "-") for m in missing))
        raw = {"symbol": a.symbol, "side": a.side, "date": a.date or to_eastern(now_utc).date().isoformat(),
               "entry": a.entry, "stop": a.stop, "target": a.target, "entry_time": a.entry_time,
               "setup": a.setup, "opening_range": {"minutes": a.or_minutes}, "stop_rule": a.stop_rule,
               "interval": "5m"}
        src = "flags"
    else:
        if not os.path.exists(a.plan):
            raise TMError("no plan at %s: run /trader-exit first, or pass --symbol --date --entry --stop "
                          "--target --entry-time" % a.plan)
        try:
            with open(a.plan, encoding="utf-8") as fh:
                raw = json.load(fh)
        except ValueError as e:
            raise TMError("%s is not valid JSON: %s" % (a.plan, e))
        if not isinstance(raw, dict):
            raise TMError("%s is not a plan" % a.plan)
        problem = schema_problem(raw, a.plan)
        if problem:
            raise TMError(problem)
        src = a.plan
    return normalize_plan(raw, src)


def normalize_plan(raw, src="flags"):
    """A plan dict (trader/plan.json shape) -> the checked plan the time machine runs."""
    sym = str(raw.get("symbol") or "").strip().upper()
    if not re.match(r"^[A-Z][A-Z0-9.\-]{0,9}$", sym):
        raise TMError("the plan needs a ticker symbol, got %r" % raw.get("symbol"))
    side = str(raw.get("side") or "buy").lower()
    if side not in ("buy", "sell"):
        raise TMError("side must be buy or sell, got %r" % raw.get("side"))
    interval = str(raw.get("interval") or "5m")
    if interval != "5m":
        raise TMError("5-minute bars only (the plan says %s): Yahoo keeps 60 days of 5-min bars but only about "
                      "7 days of 1-min bars, too few sessions for a fair replay pool" % interval)
    try:
        date = datetime.date.fromisoformat(str(raw.get("date") or "")).isoformat()
    except ValueError:
        raise TMError("the plan needs a date like 2026-10-19, got %r" % raw.get("date"))
    entry, stop, target = (_num(raw.get(k), k) for k in ("entry", "stop", "target"))
    long = side == "buy"
    if long and not stop < entry < target:
        raise TMError("a buy needs stop < entry < target (got stop %s, entry %s, target %s)" % (stop, entry, target))
    if not long and not target < entry < stop:
        raise TMError("a sell needs target < entry < stop (got target %s, entry %s, stop %s)" % (target, entry, stop))
    k = None
    if raw.get("entry_time"):
        close_min = parse_clock(raw["entry_time"], "entry_time")
        if (close_min - OPEN_MIN) % 5:
            raise TMError("entry_time %s is not on the 5-minute grid (use the bar's close, e.g. 10:15 AM)"
                          % raw["entry_time"])
        k = (close_min - OPEN_MIN) // 5 - 1
    if raw.get("entry_bar") is not None:
        try:
            kb = int(raw["entry_bar"])
        except (TypeError, ValueError):
            raise TMError("entry_bar must be a bar number, got %r" % raw["entry_bar"])
        if k is not None and kb != k:
            raise TMError("the plan disagrees with itself: entry_bar %d but entry_time %s is bar %d"
                          % (kb, raw["entry_time"], k))
        k = kb
    if k is None:
        raise TMError("the plan needs entry_time (the entry bar's close, e.g. 10:15 AM) or entry_bar")
    if not 0 <= k <= SESSION_BARS - 2:
        raise TMError("the entry must close between 9:35 AM and 3:55 PM to leave bars to replay "
                      "(got %s)" % clock12(OPEN_MIN + 5 * (k + 1)))
    orng = raw.get("opening_range") or {}
    or_min = orng.get("minutes", 15) if isinstance(orng, dict) else 15
    try:
        or_min = int(or_min)
    except (TypeError, ValueError):
        raise TMError("opening_range.minutes must be a number")
    if or_min < 5 or or_min % 5 or or_min >= 390:
        raise TMError("opening_range.minutes must be a multiple of 5 (got %s)" % or_min)
    risk = (entry - stop) if long else (stop - entry)
    extra = {}
    for key in ("atr", "min_volume_x"):
        if raw.get(key) is not None:
            try:
                extra[key] = float(raw[key])
            except (TypeError, ValueError):
                raise TMError("%s must be a number, got %r" % (key, raw[key]))
            if not extra[key] > 0 or math.isinf(extra[key]):
                raise TMError("%s must be above 0, got %r" % (key, raw[key]))
    if raw.get("stop_label"):
        extra["stop_label"] = str(raw["stop_label"])
    flat_by = raw.get("flat_by")
    if flat_by is not None:
        hhmm_min(flat_by, "flat_by")
    return dict(extra, **{
        "symbol": sym, "side": side, "date": date, "setup": str(raw.get("setup") or "orb"),
        "entry": entry, "entry_time": clock12(OPEN_MIN + 5 * (k + 1)), "entry_bar": k,
        "stop": stop, "target": target, "risk_per_share": round(risk, 2),
        "target_r": round(((target - entry) if long else (entry - target)) / risk, 2),
        "opening_range": dict(orng, minutes=or_min) if isinstance(orng, dict) else {"minutes": or_min},
        "stop_rule": str(raw.get("stop_rule") or "auto"), "interval": "5m",
        "flat_by": flat_by, "from": src,
    })


def resolve_rule(plan, entry_day):
    """The rule the history replay uses: orb, the plan's opening range, its stop rule
    (or_mid, or_low / or_high, or 'pct' = the plan's stop distance as a percent of
    the entry), and the plan's target R. 'auto' works the stop rule out from the
    plan day's own opening range. None when the setup is not orb."""
    if plan["setup"].lower() != "orb":
        return None
    long = plan["side"] == "buy"
    n = plan["opening_range"]["minutes"] // 5
    rule = {"setup": "orb", "or_minutes": plan["opening_range"]["minutes"], "stop_rule": plan["stop_rule"],
            "target_r": plan["target_r"],
            "stop_pct": round(100.0 * plan["risk_per_share"] / plan["entry"], 4)}
    far = "or_low" if long else "or_high"
    if rule["stop_rule"] == "auto":
        rule["stop_rule"] = "pct"
        if all(i in entry_day for i in range(n)):
            oh, ol = opening_range(entry_day, n)
            if abs(cents_away((oh + ol) / 2, long) - plan["stop"]) < 0.005:
                rule["stop_rule"] = "or_mid"
            elif abs(cents_away(ol if long else oh, long) - plan["stop"]) < 0.005:
                rule["stop_rule"] = far
    elif rule["stop_rule"] in ("or_low", "or_high") and rule["stop_rule"] != far:
        rule["stop_rule"] = "pct"
    elif rule["stop_rule"] == "atr" and plan.get("atr"):
        # K from trader-exit's label ("1.5 x ATR(14) under the entry"), else the plan's risk over its ATR
        m = re.match(r"^\s*([0-9]*\.?[0-9]+)\s*x\s*ATR", plan.get("stop_label") or "")
        rule["atr_k"] = float(m.group(1)) if m else round(plan["risk_per_share"] / plan["atr"], 4)
    elif rule["stop_rule"] not in ("or_mid", far):
        rule["stop_rule"] = "pct"     # a fixed price (or an atr plan without its ATR) becomes a percent
    if rule["stop_rule"] != "pct":
        del rule["stop_pct"]
    if plan.get("min_volume_x"):
        rule["min_volume_x"] = plan["min_volume_x"]
    return rule


# ---------------------------------------------------------------- the run

def _until12(mc):
    t = mc.get("until") or "16:00"
    return clock12(int(t[:2]) * 60 + int(t[3:]))


Z95 = 1.96           # two-sided 95 % normal quantile for the Wilson interval
INCONCLUSIVE = "Inconclusive: the past sessions cannot tell this apart from break-even"


def wilson(share, n, z=Z95):
    """Wilson score interval (lo, hi) for a share observed over n independent trials.
    None when n is 0. share may come from more draws than n (the replays): only n counts."""
    if not n:
        return None
    n = float(n)
    z2 = z * z
    mid = (share + z2 / (2 * n)) / (1 + z2 / n)
    half = z * math.sqrt(share * (1 - share) / n + z2 / (4 * n * n)) / (1 + z2 / n)
    return max(0.0, mid - half), min(1.0, mid + half)


def lean(mc):
    """(gap, share, break_even): the target's share of the replays that hit one side,
    minus the share that breaks even at the target's R. None when nothing hit a side."""
    pt, ps = mc["p_target"], mc["p_stop"]
    if pt + ps <= 0:
        return None
    r = mc.get("r_at_target") or 1.0
    c = mc.get("cost_r") or 0.0       # a round trip's cost in R: a win nets r - c, a loss costs 1 + c
    share, even = pt / (pt + ps), min(1.0, (1.0 + c) / (1.0 + r))
    return share - even, share, even


def share_interval(mc):
    """(lo, hi, n) of the target's share. The share is measured only over the replays
    that hit a side, so the evidence is the past sessions behind THOSE replays:
    n = pool_sessions x (p_target + p_stop), never the replay count (10,000 replays of
    59 days are still 59 days of evidence) and never every session (when 70 % of the
    replays hit neither, 59 sessions are about 18 sessions of evidence on the share).
    None when mc carries no pool_sessions or nothing hit a side."""
    lv, n = lean(mc), mc.get("pool_sessions")
    if lv is None or not n:
        return None
    n_eff = n * (mc["p_target"] + mc["p_stop"])
    if n_eff <= 0:
        return None
    lo, hi = wilson(lv[1], n_eff)
    return lo, hi, n_eff


def inconclusive(mc):
    """True when the interval on the target's share covers the break-even share."""
    ci, lv = share_interval(mc), lean(mc)
    return bool(ci and ci[0] <= lv[2] <= ci[1])


def verdict(mc):
    """One line from the numbers, see the docstring for the thresholds. When the
    interval on the target's share covers break-even, the head is INCONCLUSIVE and
    the lean wording moves under it (verdict_notes), as information only."""
    lv = lean(mc)
    if lv is None:
        return "No replay reached the target or the stop by %s: the price at %s decides every one." % (
            _until12(mc), _until12(mc))
    if inconclusive(mc):
        lo, hi, n = share_interval(mc)
        return ("%s. The target came first in %.1f %% of the replays that hit one side; about %d past sessions "
                "of such replays give a 95 %% interval of %.1f %% to %.1f %%, and break-even is %.1f %%."
                % (INCONCLUSIVE, 100 * lv[1], max(1, int(round(n))), 100 * lo, 100 * hi, 100 * lv[2]))
    return lean_line(mc)


def lean_line(mc):
    """The lean wording alone (no interval), from the 5 and 15 point cutoffs."""
    pt, ps = mc["p_target"], mc["p_stop"]
    d, share, even = lean(mc)
    r = mc.get("r_at_target") or 1.0
    one_r = abs(r - 1.0) < 0.005
    if abs(d) < COIN_FLIP:
        head = "Close to a coin flip" if one_r else "Close to break-even"
    elif abs(d) < STRONG:
        head = "Leans toward the target" if d > 0 else "Leans toward the stop"
    else:
        head = "Strongly toward the target" if d > 0 else "Strongly toward the stop"
    odds = "target first %.1f %% vs stop first %.1f %%" % (100 * pt, 100 * ps)
    if one_r:
        return "%s: %s." % (head, odds)
    return ("%s: at %gR the target has to come first in %.0f %% of the replays that hit one side; "
            "it did in %.0f %% (%s)." % (head, round(r, 2), 100 * even, 100 * share, odds))


def verdict_notes(mc):
    """The lines printed right below the verdict, so nothing reads as one-sided."""
    notes = []
    if inconclusive(mc):
        notes.append("For information only: " + lean_line(mc))
    pn = mc.get("p_neither", 0)
    if pn > MANY_NEITHER and lean(mc) is not None:
        notes.append("%.1f %% of the replays hit neither by %s; the price at %s decides those."
                     % (100 * pn, _until12(mc), _until12(mc)))
    lv = lean(mc)
    avg = mc.get("avg_R")
    if lv and abs(lv[0]) >= COIN_FLIP and avg is not None and avg != 0 and (avg > 0) != (lv[0] > 0):
        notes.append("Average R is %+.3f all the same: the replays that hit neither pull it the other way." % avg)
    return notes


def interval_fields(mc):
    """The JSON fields of the verdict's interval: n_sessions (the pool), n_effective (the
    sessions behind the replays that hit a side, the n of the interval), target_share, the
    95 % Wilson interval on it and the break-even share."""
    lv, ci = lean(mc), share_interval(mc)
    return {"n_sessions": mc.get("pool_sessions"),
            "n_effective": round(ci[2], 1) if ci else None,
            "target_share": round(lv[1], 4) if lv else None,
            "target_share_ci95": [round(ci[0], 4), round(ci[1], 4)] if ci else None,
            "break_even_share": round(lv[2], 4) if lv else None}


def history_interval(h):
    """The 95 % Wilson interval on the history's target share, n = target + stop trades."""
    n = h.get("target", 0) + h.get("stop", 0)
    if not n:
        return {"target_share": None, "target_share_ci95": None}
    share = h["target"] / float(n)
    lo, hi = wilson(share, n)
    return {"target_share": round(share, 4), "target_share_ci95": [round(lo, 4), round(hi, 4)]}


OUTLIER_X = 3.0      # a session whose largest bar range is over 3x the pool's median largest range


def largest_range(D, upto=SESSION_BARS - 1):
    """A session's largest bar range through bar `upto`, relative: (high - low) / the
    previous close (the first bar: / its own open). The pool filter passes the plan's
    entry bar, so a session is never kept or dropped for what happened after it."""
    return max([(D[0]["h"] - D[0]["l"]) / D[0]["o"]] +
               [(D[i]["h"] - D[i]["l"]) / D[i - 1]["c"] for i in range(1, upto + 1)])


def select_pool(sessions, rule, k, last, side, entry_win, pool="triggered", keep_outliers=False):
    """(the sessions the replays are drawn from, info). First the outlier rule (an
    earnings or news proxy): leave out a session whose largest bar range is over
    OUTLIER_X times the median of every session's largest range. Then, with pool
    "triggered", keep only the sessions where the plan's own entry rule (orb,
    trigger_bar) fired at or before the plan's entry bar. Either step is skipped,
    with a note, when it would leave fewer than MIN_SESSIONS."""
    info = {"pool": pool, "keep_outliers": bool(keep_outliers), "outlier_x": OUTLIER_X,
            "outliers_left_out": [], "pool_notes": []}
    use = list(sessions)
    if not keep_outliers:
        big = [largest_range(D, k) for _, D in use]
        med = statistics.median(big)
        out = [d for (d, _), b in zip(use, big) if b > OUTLIER_X * med]
        if out and len(use) - len(out) >= MIN_SESSIONS:
            info["outliers_left_out"] = out
            use = [s for s in use if s[0] not in out]
        elif out:
            info["pool_notes"].append("kept %d outlier session(s) (%s): leaving them out would leave fewer than %d"
                                      % (len(out), ", ".join(out), MIN_SESSIONS))
    if pool == "triggered":
        if rule is None:
            info["pool"] = "all"
            info["pool_notes"].append("pool triggered needs an orb plan; using every full session")
        else:
            long = side == "buy"
            hit = [s for s in use if (lambda kk: kk is not None and kk <= k)(trigger_bar(s[1], rule, last, long,
                                                                                          entry_win))]
            if len(hit) >= MIN_SESSIONS:
                use = hit
            else:
                info["pool"] = "all"
                info["pool_notes"].append("only %d past session(s) triggered by the entry bar, fewer than %d: "
                                          "using every full session instead" % (len(hit), MIN_SESSIONS))
    return use, info


def flat_by_until(flat_by, end_min, k, warn):
    """The plan's flat_by as the replay's end: the last 5-minute bar closing at or
    before it. On an early close a flat_by at or after the close moves up with the
    close, as trader-exit does (15:55 becomes 12:55)."""
    t = hhmm_min(flat_by, "flat_by")
    if t >= end_min:
        moved = t - (CLOSE_MIN - end_min)
        t = moved if moved > OPEN_MIN else end_min
        if end_min != CLOSE_MIN:
            warn.append("the plan's flat_by %s moved up to %s for the early close" % (flat_by, clock24(t)))
    t = min(end_min, OPEN_MIN + 5 * ((t - OPEN_MIN) // 5))
    if (t - OPEN_MIN) // 5 - 1 <= k:
        warn.append("the plan's flat_by %s leaves no bar after the entry; the replays run to the close" % flat_by)
        return end_min
    return t


def time_machine(text, plan, now_utc, replays=10000, seed=19, window=2, until=None, source="yahoo",
                 cost_bps=0.0, cfg=None, method="block", block=BLOCK, pool="triggered", keep_outliers=False):
    """Chart JSON text + a normalized plan -> the timemachine.json document. The
    replays end at until, else at the plan's flat_by, else at the close.
    method="bar", pool="all", keep_outliers=True, until="16:00" on the reel's plan
    reproduces the reel's sim.py draw for draw."""
    if not 1 <= replays <= 1000000:
        raise TMError("--replays must be between 1 and 1,000,000")
    if not 0 <= window <= 10:
        raise TMError("--window must be between 0 and 10 bars")
    if method not in METHODS:
        raise TMError("--method is block, bar or day, not %r" % method)
    if not 1 <= int(block) <= SESSION_BARS:
        raise TMError("--block must be between 1 and %d bars" % SESSION_BARS)
    if pool not in ("triggered", "all"):
        raise TMError("--pool is triggered or all, not %r" % pool)
    cost_bps = float(cost_bps or 0)
    if not 0 <= cost_bps <= 500 or math.isnan(cost_bps):
        raise TMError("--cost-bps must be between 0 and 500 (basis points per side)")
    sym = plan["symbol"]
    result = chart_result(text, sym)
    meta, bars, dropped = parse_bars(result, now_utc)
    msym = str(meta.get("symbol") or "").upper()
    if msym and msym != sym.replace(".", "-"):
        raise TMError("the data is for %s but the plan is for %s" % (msym, sym))
    gran = meta.get("dataGranularity")
    if gran and gran != "5m":
        raise TMError("the data has %s bars; the time machine needs 5-minute bars" % gran)
    if not bars:
        raise TMError("no complete 5-minute bars for %s in the data" % sym)
    k = plan["entry_bar"]
    early = plan["date"] in NYSE_EARLY_CLOSE
    end_min = EARLY_MIN if early else CLOSE_MIN
    warn = []
    until_from = "--until"
    if until is not None:
        until_min = parse_clock(until, "--until")
    elif plan.get("flat_by"):
        until_min, until_from = flat_by_until(plan["flat_by"], end_min, k, warn), "flat_by"
    else:
        until_min, until_from = end_min, "the close"
    if (until_min - OPEN_MIN) % 5 or until_min > end_min:
        raise TMError("--until must be on the 5-minute grid and no later than %s%s"
                      % (clock12(end_min), " (an early close)" if early else ""))
    last = (until_min - OPEN_MIN) // 5 - 1
    if last <= k:
        raise TMError("--until %s leaves nothing to replay after the %s entry" % (clock12(until_min),
                                                                             plan["entry_time"]))
    days = split_sessions(bars)
    entry_day = days.get(plan["date"], {})
    if k not in entry_day:
        reason = ("no bars for that day" if not entry_day else
                  "the data stops at the %s bar" % entry_day[max(entry_day)]["start"])
        raise TMError("the entry is not in the data: no complete %s bar (closing %s) on %s for %s (%s)"
                      % (clock24(OPEN_MIN + 5 * k), plan["entry_time"], plan["date"], sym, reason))
    eb = entry_day[k]
    entry_win = entry_window(cfg, end_min)
    if not entry_win[0] <= OPEN_MIN + 5 * (k + 1) <= entry_win[1]:
        warn.append("the plan's entry at %s is outside trader-entry's window (no entries before %s or after %s); "
                    "the history only takes entries inside it" % (plan["entry_time"], clock12(entry_win[0]),
                                                                   clock12(entry_win[1])))
    if not eb["l"] - 0.01 <= plan["entry"] <= eb["h"] + 0.01:
        warn.append("the plan's entry %.2f is outside that bar's range %.2f to %.2f"
                    % (plan["entry"], eb["l"], eb["h"]))
    sessions, short = full_sessions(days, plan["date"])
    if len(sessions) < MIN_SESSIONS:
        raise TMError("only %d full session(s) of %s before %s in the data; the time machine needs at least %d"
                      % (len(sessions), sym, plan["date"], MIN_SESSIONS))
    rule = resolve_rule(plan, entry_day)
    use, pool_info = select_pool(sessions, rule, k, last, plan["side"], entry_win, pool, keep_outliers)
    src = build_pool(use) if method == "bar" else build_ratios(use)
    mc = simulate(src, plan["entry"], plan["stop"], plan["target"], k, last, replays, seed, window, plan["side"],
                  cost_bps, method, block)
    mc = dict(mc, until=clock24(until_min), until_from=until_from, pool_sessions=len(use), pool_from=use[0][0],
              pool_to=use[-1][0], full_sessions=len(sessions),
              band_times=[clock24(OPEN_MIN + 5 * (j + 1)) for j in range(k, last + 1)], **pool_info)
    mc.update(interval_fields(mc))
    plan_out = {kk: v for kk, v in plan.items() if v is not None}
    if rule:
        plan_out["stop_rule"] = rule["stop_rule"]
        history = history_replay(sessions, rule, last, plan["side"], cost_bps, entry_win)
        history.update(history_interval(history))
    else:
        history = {"sessions": len(sessions), "triggered": 0, "rule": None, "trades": [],
                   "note": "skipped: the history replay knows the opening-range breakout (orb) only, "
                           "this plan's setup is %r" % plan["setup"]}
    last_bar = bars[-1]
    return {
        "created_by": "trader-timemachine",
        "created_at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": source,
        "data": {"symbol": msym or sym, "interval": "5m", "range": "60d",
                 "last_bar": "%s %s ET" % (last_bar["date"], last_bar["start"]),
                 "dropped": dropped, "short_sessions_left_out": short},
        "plan": plan_out,
        "mc": mc,
        "history": history,
        "verdict": verdict(mc),
        "verdict_notes": verdict_notes(mc),
        "inconclusive": inconclusive(mc),
        "warnings": warn,
        "note": ("A simulation built from %s%s's own last %d full sessions. It is not a prediction: earnings, "
                 "news and halts can do things those sessions never did. Same seed, same numbers."
                 % ("%d of " % len(use) if len(use) != len(sessions) else "", sym, len(sessions))),
    }


# ---------------------------------------------------------------- output

def pc(x):
    return "%.1f %%" % (100.0 * x)


def method_line(m, sym):
    span = "%d full sessions (%s to %s)" % (m["pool_sessions"], m["pool_from"], m["pool_to"])
    method = m.get("method", "bar")
    if method == "bar":
        return ("Method bar: each bar is drawn whole from %s's own 5-min bars at the same time of day (+-%d bars) "
                "over its last %s, every bar from a different random day." % (sym, m["window"], span))
    if method == "day":
        return ("Method day: each replay walks one whole past session of %s from the entry bar on, drawn from %s: "
                "at most %d different outcomes." % (sym, span, m["pool_sessions"]))
    return ("Method block: each replay chains runs of %d bars, each run a real stretch of one random past session "
            "of %s at the same time of day (+-%d bars, reflected at the edges), from %s." % (
                m["block"], sym, m["window"], span))


def pool_lines(m, p):
    out = []
    if m.get("pool") == "triggered":
        out.append("Pool: the %d of %d full sessions where the plan's own rule triggered by %s."
                   % (m["pool_sessions"], m["full_sessions"], p["entry_time"]))
    elif m.get("full_sessions") is not None and m["full_sessions"] != m["pool_sessions"]:
        out.append("Pool: %d of %d full sessions." % (m["pool_sessions"], m["full_sessions"]))
    if m.get("outliers_left_out"):
        out.append("Left out %d outlier session(s), largest bar range over %gx the median (an earnings or news "
                   "proxy, --keep-outliers to keep them): %s." % (len(m["outliers_left_out"]), m["outlier_x"],
                                                                 ", ".join(m["outliers_left_out"])))
    for note in m.get("pool_notes") or []:
        out.append("Note: " + note + ".")
    return out


def report(doc):
    p, m, h = doc["plan"], doc["mc"], doc["history"]
    long = p["side"] == "buy"
    until = clock12(int(m["until"][:2]) * 60 + int(m["until"][3:]))
    wd = WEEKDAYS[datetime.date.fromisoformat(p["date"]).weekday()]
    r = p["target_r"]
    lines = [
        "%s %s, %s %s: entry %.2f at %s (bar %d), stop %.2f, target %.2f (%sR, risk %.2f a share)."
        % (p["symbol"], p["side"], wd, p["date"], p["entry"], p["entry_time"], p["entry_bar"], p["stop"],
           p["target"], ("%g" % r), p["risk_per_share"]),
        "%s replays of the rest of the session, %s to %s (%d five-minute bars), seed %d."
        % ("{:,}".format(m["replays"]), p["entry_time"], until, m["bars_left"], m["seed"]),
        method_line(m, p["symbol"]),
    ] + pool_lines(m, p) + [
        "",
        "  target first   %s" % pc(m["p_target"]),
        "  stop first     %s" % pc(m["p_stop"]),
        "  neither        %-8s still open at %s" % (pc(m["p_neither"]), until),
        "  green          %-8s target first, or %s the entry at %s" % (pc(m["p_green"]),
                                                                       "above" if long else "below", until),
        "",
        "  Price at %s: median %.2f, 90 %% of replays between %.2f and %.2f."
        % (until, m["median_close"], m["p5_close"], m["p95_close"]),
        "  Average R: %+.3f (R = the %.2f risk: %sR at the target, -1R at the stop, worse through a gap%s)."
        % (m["avg_R"], p["risk_per_share"], ("+%g" % m["r_at_target"]),
           ", after costs" if m.get("cost_bps") else ""),
    ]
    if m.get("p_stop"):
        lines.append("  Gaps: %s of the replays opened a bar through the stop and filled there; average R at the "
                     "stop %+.3f." % (pc(m.get("p_stop_gap", 0)), m.get("avg_stop_R") or -1.0))
    lines.append("  Both stop and target inside one bar: %s of the replays (counted as the stop)."
                 % pc(m.get("p_both_touched", 0)))
    if m.get("cost_bps"):
        lines.append("  Costs: modeled, %g bps a side, about %.3fR a round trip, taken off every replay's R and the "
                     "history's; break-even moves to %s." % (m["cost_bps"], m["cost_r"], pc(lean(m)[2]) if lean(m) else "n/a"))
    else:
        lines.append("  Costs: not modeled (--cost-bps 0): no commission, no slippage, the entry at the trigger "
                     "bar's exact close.")
    if m.get("until_from") == "flat_by":
        lines.insert(3, "The replays and the history end at %s, the plan's flat-by time (--until to change it)." % until)
    ci = share_interval(m)
    if ci:
        lv = lean(m)
        lines.append("  Target's share of the replays that hit one side: %s, 95 %% interval %s to %s over about %d past "
                     "sessions' worth of replays that hit a side (break-even %s)." % (pc(lv[1]), pc(ci[0]), pc(ci[1]), max(1, int(round(ci[2]))), pc(lv[2])))
    lines.append("")
    hist_ci = ""
    if h.get("target_share_ci95"):
        hist_ci = " Target share %s of %d, 95 %% interval %s to %s." % (
            pc(h["target_share"]), h["target"] + h["stop"], pc(h["target_share_ci95"][0]), pc(h["target_share_ci95"][1]))
    if h.get("rule"):
        ru = h["rule"]
        stop_words = {"or_mid": "opening-range midpoint", "or_low": "opening-range low",
                      "or_high": "opening-range high",
                      "atr": "%g x ATR(14) of each session's own bars to its entry" % ru.get("atr_k", 0)
                      }.get(ru["stop_rule"], "%.2f %% from the entry" % ru.get("stop_pct", 0))
        if ru.get("min_volume_x"):
            stop_words += ", entry volume at least %gx the range's" % ru["min_volume_x"]
        if h.get("entry_window"):
            w0, w1 = h["entry_window"]
            stop_words += ", entries %s to %s" % (clock12(hhmm_min(w0, "w")), clock12(hhmm_min(w1, "w")))
        if h["triggered"]:
            lines.append("History: the same rule (%d-min opening range, stop at the %s, %gR target) on each of "
                         "the %d real full sessions fired %d times: %d target, %d stop, %d neither. Average R %+.3f.%s"
                         % (ru["or_minutes"], stop_words, ru["target_r"], h["sessions"], h["triggered"],
                            h["target"], h["stop"], h["close"], h["avg_R"], hist_ci))
        else:
            lines.append("History: the same rule never fired in the %d full sessions." % h["sessions"])
    else:
        lines.append("History: " + h.get("note", "skipped."))
    lines += ["", doc["verdict"]] + list(doc.get("verdict_notes") or []) + [""]
    for w in doc.get("warnings") or []:
        lines.append("Note: " + w + ".")
    if doc["data"]["short_sessions_left_out"]:
        lines.append("Left out %d short session(s) (half days or gaps): %s."
                     % (len(doc["data"]["short_sessions_left_out"]),
                        ", ".join(x["date"] for x in doc["data"]["short_sessions_left_out"])))
    lines.append(doc["note"] + " Repeat this run with --seed %d --method %s." % (m["seed"], m.get("method", "bar")))
    return lines


def render_chart(doc, height=17):
    """ASCII fan chart of the bands: one column per 5-min bar."""
    p, m = doc["plan"], doc["mc"]
    bands, times = m["bands"], m["band_times"]
    lo = min([b[0] for b in bands] + [p["stop"], p["target"]])
    hi = max([b[4] for b in bands] + [p["stop"], p["target"]])
    pad = (hi - lo) * 0.04 or 0.01
    lo, hi = lo - pad, hi + pad
    step = (hi - lo) / (height - 1)

    def row(price):
        return max(0, min(height - 1, int(round((hi - price) / step))))
    grid = [[" "] * len(bands) for _ in range(height)]
    for j, b in enumerate(bands):
        r5, r25, r50, r75, r95 = [row(x) for x in b]
        for r in range(r95, r5 + 1):
            grid[r][j] = "."
        for r in range(r75, r25 + 1):
            grid[r][j] = ":"
        grid[r50][j] = "*"
    marks = {row(p["target"]): "target", row(p["stop"]): "stop"}
    if row(p["entry"]) not in marks:
        marks[row(p["entry"])] = "entry"
    for r in (row(p["target"]), row(p["stop"])):
        grid[r] = ["-" if ch == " " else ch for ch in grid[r]]
    out = ["%s %s, %s replay paths from the %s entry (seed %d)" % (
        p["symbol"], p["date"], "{:,}".format(m.get("band_paths", BAND_PATHS)), p["entry_time"], m["seed"])]
    for r in range(height):
        label = marks.get(r)
        price = {"target": p["target"], "stop": p["stop"], "entry": p["entry"]}.get(label, hi - r * step)
        left = ("%9.2f |" % price) if (label or r in (0, height - 1)) else "          |"
        out.append(left + "".join(grid[r]) + ("  " + label if label else ""))
    axis = [" "] * len(bands)
    for j in sorted({0, len(bands) // 2, len(bands) - 1}):
        t = times[j]
        hh, mm = int(t[:2]), t[3:]
        lab = "%d:%s" % (hh % 12 or 12, mm)
        s = max(0, min(j, len(bands) - len(lab)))
        axis[s:s + len(lab)] = list(lab)
    out.append("          +" + "-" * len(bands))
    out.append("           " + "".join(axis))
    out.append("* median   : middle half of the paths   . 90 % of the paths   - stop and target")
    return out


# ---------------------------------------------------------------- commands

def _write(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    if isinstance(doc, dict):
        doc = dict([("schema", SCHEMA_VERSION)] + [(k, v) for k, v in doc.items() if k != "schema"])
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1)
        fh.write("\n")


def read_config(path):
    """trader/config.json (optional): no_entries_before, no_entries_after (as
    trader-entry reads them) and cost_bps. A missing file means the defaults."""
    cfg = dict(ENTRY_DEFAULTS)
    if path and os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                doc = json.load(fh)
        except ValueError as e:
            raise TMError("%s is not valid JSON: %s" % (path, e))
        if not isinstance(doc, dict):
            raise TMError("%s is not a config" % path)
        problem = schema_problem(doc, path)
        if problem:
            raise TMError(problem)
        for k in ("no_entries_before", "no_entries_after", "cost_bps"):
            if doc.get(k) is not None:
                cfg[k] = doc[k]
    for k in ENTRY_DEFAULTS:
        hhmm_min(cfg[k], k)
    if "cost_bps" in cfg:
        try:
            cfg["cost_bps"] = float(cfg["cost_bps"])
        except (TypeError, ValueError):
            raise TMError("cost_bps in %s must be a number" % path)
    return cfg


def compute(a):
    now = parse_now(a.now)
    plan = load_plan(a, now)
    cfg = read_config(a.config)
    cost = a.cost_bps if a.cost_bps is not None else cfg.get("cost_bps", 0.0)
    if a.offline:
        text, source = read_offline(a.offline, plan["symbol"]), "offline"
    else:
        text, source = fetch_chart(plan["symbol"]), "yahoo"
    return time_machine(text, plan, now, a.replays, a.seed, a.window, a.until, source, cost, cfg, a.method, a.block,
                        a.pool, a.keep_outliers)


def cmd_run(a):
    doc = compute(a)
    if a.write:
        _write(a.write, doc)
    if a.json:
        slim = dict(doc, mc={k: v for k, v in doc["mc"].items() if k != "sample_paths"})
        print(json.dumps(slim, indent=2))
    else:
        print("\n".join(report(doc)))
        if a.write:
            print("Wrote %s." % a.write)
        print("Next: /trader-budget sizes it to your budget and your max loss per trade.")
    return 0


def cmd_chart(a):
    if a.from_file:
        if not os.path.exists(a.from_file):
            raise TMError("no %s: run timemachine.py run --write first" % a.from_file)
        try:
            with open(a.from_file, encoding="utf-8") as fh:
                doc = json.load(fh)
            doc["mc"]["bands"]
        except (ValueError, KeyError, TypeError):
            raise TMError("%s is not a time machine result" % a.from_file)
        problem = schema_problem(doc, a.from_file)
        if problem:
            raise TMError(problem)
    else:
        doc = compute(a)
    print("\n".join(render_chart(doc)))
    print("\n".join([doc.get("verdict", "")] + list(doc.get("verdict_notes") or [])))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Time Machine: replay a planned day trade (trader-timemachine).")
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        p.add_argument("--plan", default="trader/plan.json", help="the plan from trader-exit")
        p.add_argument("--symbol", help="or give the plan as flags: ticker")
        p.add_argument("--side", default="buy", choices=["buy", "sell"])
        p.add_argument("--date", help="the plan's day, YYYY-MM-DD (default today, New York)")
        p.add_argument("--entry", type=float)
        p.add_argument("--stop", type=float)
        p.add_argument("--target", type=float)
        p.add_argument("--entry-time", help='the entry bar\'s close, e.g. "10:15 AM"')
        p.add_argument("--setup", default="orb")
        p.add_argument("--or-minutes", type=int, default=15)
        p.add_argument("--stop-rule", default="auto", choices=["auto", "or_mid", "or_low", "or_high", "pct"])
        p.add_argument("--replays", type=int, default=10000)
        p.add_argument("--seed", type=int, default=19)
        p.add_argument("--window", type=int, default=2, help="draw from the same time of day +- this many bars")
        p.add_argument("--method", default="block", choices=list(METHODS),
                       help="block (default): runs of --block bars from one past session each; bar: the reel's "
                            "bar-by-bar draw; day: one whole past session per replay (at most N outcomes)")
        p.add_argument("--block", type=int, default=BLOCK, help="bars per block for --method block (default 6)")
        p.add_argument("--pool", default="triggered", choices=["triggered", "all"],
                       help="triggered (default): only past sessions where the plan's rule fired by the entry bar")
        p.add_argument("--keep-outliers", action="store_true",
                       help="keep sessions whose largest bar range is over 3x the median (earnings or news days)")
        p.add_argument("--until", help="end each replay at this time (default: the plan's flat_by, else the close)")
        p.add_argument("--cost-bps", type=float, default=None,
                       help="commission plus slippage per side, in basis points (default: cost_bps in the "
                            "config, else 0: not modeled)")
        p.add_argument("--config", default="trader/config.json",
                       help="no_entries_before, no_entries_after and cost_bps (optional file)")
        p.add_argument("--offline", metavar="FILE", help="a saved Yahoo chart JSON (.json or .json.gz), no network")
        p.add_argument("--now", help='pretend it is this time ("2026-10-19 10:15" New York, or ISO with Z)')

    p = sub.add_parser("run", help="replay the plan: 10,000 simulated sessions plus the history")
    common(p)
    p.add_argument("--json", action="store_true")
    p.add_argument("--write", nargs="?", const="trader/timemachine.json", metavar="PATH",
                   help="save the result (default trader/timemachine.json)")
    p = sub.add_parser("chart", help="ASCII fan chart of the replays")
    common(p)
    p.add_argument("--from", dest="from_file", nargs="?", const="trader/timemachine.json", metavar="PATH",
                   help="draw a saved result instead of running again")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"run": cmd_run, "chart": cmd_chart}[a.cmd](a)
    except TMError as e:
        print("timemachine.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
