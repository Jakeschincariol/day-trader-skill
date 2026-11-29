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
