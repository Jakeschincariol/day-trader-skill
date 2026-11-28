"""India cash-equity market clock. Paper mode only; no order execution."""

import datetime

IST = datetime.timezone(
    datetime.timedelta(hours=5, minutes=30),
    name="IST"
)

MARKET_OPEN = datetime.time(9, 15)
MARKET_CLOSE = datetime.time(15, 30)

SUPPORTED_EXCHANGES = {"NSE", "BSE"}
CAS_SUPPORTED = False


def to_ist(value=None):
    """Convert an aware datetime to IST; treat naive datetime as IST."""
    if value is None:
        return datetime.datetime.now(IST)

    if not isinstance(value, datetime.datetime):
        raise TypeError("now must be a datetime object")

    if value.tzinfo is None or value.utcoffset() is None:
        value = value.replace(tzinfo=IST)

    return value.astimezone(IST)


def market_status(exchange="NSE", now=None, holidays=None):
    """
    Return continuous-session status.

    holidays must be a verified iterable of YYYY-MM-DD strings.
    None means no verified holiday calendar is loaded.
    """
    exchange = str(exchange).strip().upper()

    if exchange not in SUPPORTED_EXCHANGES:
        raise ValueError("exchange must be NSE or BSE")

    local = to_ist(now)
    date_text = local.date().isoformat()
    weekday = local.weekday() < 5
    inside_hours = MARKET_OPEN <= local.time().replace(tzinfo=None) < MARKET_CLOSE

    calendar_loaded = holidays is not None
    holiday_dates = set(holidays) if calendar_loaded else set()

    scheduled_open = weekday and inside_hours
    is_holiday = date_text in holiday_dates

    is_open = (
        calendar_loaded
        and scheduled_open
        and not is_holiday
    )

    if not weekday:
        reason = "weekend"
    elif is_holiday:
        reason = "exchange holiday"
    elif not calendar_loaded:
        reason = "holiday calendar not loaded; market status unverified"
    elif not inside_hours:
        reason = "outside normal continuous trading hours"
    else:
        reason = "normal continuous session"

    return {
        "exchange": exchange,
        "timezone": "Asia/Kolkata",
        "now_ist": local.isoformat(),
        "date": date_text,
        "continuous_open": MARKET_OPEN.strftime("%H:%M"),
        "continuous_close": MARKET_CLOSE.strftime("%H:%M"),
        "calendar_loaded": calendar_loaded,
        "scheduled_open": scheduled_open,
        "is_open": is_open,
        "cas_supported": CAS_SUPPORTED,
        "paper_only": True,
        "reason": reason,
    }

def load_exchange_holidays(exchange, year, path=None):
    """Load a verified exchange-specific equity holiday calendar."""
    import json
    from pathlib import Path

    exchange = str(exchange).strip().upper()
    year = int(year)

    if exchange not in SUPPORTED_EXCHANGES:
        raise ValueError("exchange must be NSE or BSE")

    if path is None:
        path = Path(__file__).with_name("holidays_%d.json" % year)
    else:
        path = Path(path)

    data = json.loads(path.read_text(encoding="utf-8-sig"))

    if data.get("year") != year:
        raise ValueError("holiday calendar year does not match")

    if data.get("segment") != "equity_cash":
        raise ValueError("calendar must be for equity_cash")

    if data.get("timezone") != "Asia/Kolkata":
        raise ValueError("calendar timezone must be Asia/Kolkata")

    section = data.get("exchanges", {}).get(exchange)

    if not isinstance(section, dict) or section.get("verified") is not True:
        raise ValueError("%s holiday calendar is not verified" % exchange)

    notices = section.get("notices")
    if not isinstance(notices, list) or not notices:
        raise ValueError("%s calendar has no source notices" % exchange)

    rows = section.get("holidays")
    if not isinstance(rows, list) or not rows:
        raise ValueError("%s calendar has no holiday dates" % exchange)

    dates = set()

    for item in rows:
        if not isinstance(item, dict) or not item.get("date"):
            raise ValueError("invalid holiday entry")

        date_text = item["date"]
        parsed = datetime.date.fromisoformat(date_text)

        if parsed.year != year:
            raise ValueError("holiday date belongs to another year")

        if date_text in dates:
            raise ValueError("duplicate holiday date: " + date_text)

        dates.add(date_text)

    return dates


def market_status_from_calendar(exchange="NSE", now=None, calendar_path=None):
    """Market status using the verified JSON calendar; fails closed."""
    local = to_ist(now)

    try:
        holidays = load_exchange_holidays(
            exchange, local.year, calendar_path
        )
    except (OSError, ValueError, TypeError, KeyError) as exc:
        result = market_status(exchange, local, holidays=None)
        result["calendar_error"] = str(exc)
        return result

    return market_status(exchange, local, holidays=holidays)

