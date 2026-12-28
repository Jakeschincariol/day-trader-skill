import json
import time
from datetime import datetime, timezone
from pathlib import Path
import requests

CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
OUTPUT_FILE = Path("tadawul_snapshot.json")

STOP_LOSS_PCT = 0.01    # 1.0% below entry price
TARGET_GAIN_PCT = 0.02  # 2.0% above entry price (1:2 risk-reward)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}

WATCHLIST = [
    ("4020.SR", "4020", "Saudi Real Estate Company", 13.80),
    ("2223.SR", "2223", "Saudi Aramco Base Oil Company - Luberef", 104.00),
    ("2190.SR", "2190", "Sustained Infrastructure Holding Company", 35.50),
    ("8200.SR", "8200", "Saudi Reinsurance Company", 24.21),
    ("1834.SR", "1834", "Saudi Manpower Solutions Company", 3.95),
    ("2080.SR", "2080", "National Gas and Industrialization Company", 62.25),
    ("1831.SR", "1831", "Maharah for Human Resources Company", 3.00),
    ("2320.SR", "2320", "Al-Babtain Power and Telecommunications Company", 48.10),
    ("2300.SR", "2300", "Saudi Paper Manufacturing Company", 40.80),
    ("2040.SR", "2040", "Saudi Ceramic Company", 19.00),
    ("3004.SR", "3004", "Northern Region Cement Company", 6.04),
    ("2150.SR", "2150", "The National Company for Glass Industries", 35.88),
    ("6016.SR", "6016", "Shatirah House Restaurant Co.", 6.00),
    ("1301.SR", "1301", "United Wire Factories Company", 15.90),
    ("4162.SR", "4162", "Almunajem Foods Company", 50.00),
    ("4030.SR", "4030", "The National Shipping Company of Saudi Arabia", 35.20),
    ("1833.SR", "1833", "Almawarid Manpower Company", 79.75),
    ("9541.SR", "9541", "Academy of Learning Company", 5.59),
    ("2370.SR", "2370", "Middle East Specialized Cables Company", 25.10),
    ("1304.SR", "1304", "Al Yamamah Steel Industries Company", 33.44),
    ("2110.SR", "2110", "Saudi Cable Company", 187.50),
    ("4009.SR", "4009", "Middle East Healthcare Company", 21.13),
    ("9522.SR", "9522", "Alhasoob Co.", 32.00),
]


def build_levels(entry_price):
    if not isinstance(entry_price, (int, float)) or entry_price <= 0:
        return None, None
    stop_loss = round(entry_price * (1.0 - STOP_LOSS_PCT), 2)
    target_price = round(entry_price * (1.0 + TARGET_GAIN_PCT), 2)
    return stop_loss, target_price


def fetch_yahoo_quote(yahoo_symbol: str, code: str, fallback_name: str, fallback_price: float) -> dict:
    resp = requests.get(
        CHART_URL.format(symbol=yahoo_symbol),
        params={"range": "5d", "interval": "1d"},
        headers=HEADERS,
        timeout=20,
    )
    resp.raise_for_status()
    payload = resp.json()

    results = ((payload.get("chart") or {}).get("result")) or []
    if not results:
        stop_loss, target_price = build_levels(fallback_price)
        return {
            "symbol": code,
            "yahoo_symbol": yahoo_symbol,
            "name": fallback_name,
            "price": fallback_price,
            "stop_loss": stop_loss,
            "target_price": target_price,
            "prev_close": None,
            "change": None,
            "change_percent": None,
            "currency": "SAR",
            "volume": None,
            "data_delay_note": "Fallback price (no Yahoo chart result)",
        }

    meta = results[0].get("meta") or {}
    price = meta.get("regularMarketPrice")
    if not isinstance(price, (int, float)) or price <= 0:
        price = fallback_price

    prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")
    change = None
    change_percent = None
    if isinstance(price, (int, float)) and isinstance(prev_close, (int, float)) and prev_close:
        change = round(float(price) - float(prev_close), 4)
        change_percent = round((change / float(prev_close)) * 100, 2)

    rounded_price = round(float(price), 2)
    stop_loss, target_price = build_levels(rounded_price)

    return {
        "symbol": code,
        "yahoo_symbol": yahoo_symbol,
        "name": meta.get("shortName") or meta.get("longName") or fallback_name,
        "price": rounded_price,
        "stop_loss": stop_loss,
        "target_price": target_price,
        "prev_close": round(float(prev_close), 2) if isinstance(prev_close, (int, float)) else None,
        "change": change,
        "change_percent": change_percent,
        "currency": meta.get("currency") or "SAR",
        "volume": meta.get("regularMarketVolume"),
        "data_delay_note": "Yahoo Finance delayed quote (~15 min delay typical)",
    }


def main() -> None:
    quotes = []
    for idx, (yahoo_sym, code, name, fallback_price) in enumerate(WATCHLIST):
        try:
            q = fetch_yahoo_quote(yahoo_sym, code, name, fallback_price)
            quotes.append(q)
            print(
                f"Fetched {yahoo_sym}: entry={q['price']} SAR | "
                f"stop={q['stop_loss']} SAR | target={q['target_price']} SAR"
            )
        except requests.RequestException as exc:
            rounded_fallback = round(float(fallback_price), 2)
            stop_loss, target_price = build_levels(rounded_fallback)
            print(f"Error fetching {yahoo_sym}: {exc} (using fallback {rounded_fallback})")
            quotes.append(
                {
                    "symbol": code,
                    "yahoo_symbol": yahoo_sym,
                    "name": name,
                    "error": str(exc),
                    "price": rounded_fallback,
                    "stop_loss": stop_loss,
                    "target_price": target_price,
                    "change_percent": None,
                    "currency": "SAR",
                    "data_delay_note": "Fallback price (request failed)",
                }
            )
        if idx < len(WATCHLIST) - 1:
            time.sleep(0.5)

    snapshot = {
        "updated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "source": "Yahoo Finance (Delayed .SR)",
        "rules": {
            "stop_loss_pct": STOP_LOSS_PCT,
            "target_gain_pct": TARGET_GAIN_PCT,
        },
        "quotes": quotes,
    }
    OUTPUT_FILE.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
    print(f"Saved {len(quotes)} quotes to {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
