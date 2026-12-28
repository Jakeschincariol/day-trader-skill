import json
import time
from datetime import datetime, timezone
from pathlib import Path
import requests

CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
OUTPUT_FILE = Path("tadawul_snapshot.json")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "application/json",
}

WATCHLIST = [
    ("2222.SR", "2222", "Saudi Aramco"),
    ("1180.SR", "1180", "Al Rajhi Bank"),
    ("2010.SR", "2010", "SABIC"),
    ("7010.SR", "7010", "stc"),
    ("1120.SR", "1120", "Alinma Bank"),
    ("1150.SR", "1150", "Saudi Awwal Bank / SAB"),
    ("2380.SR", "2380", "Petro Rabigh"),
    ("4030.SR", "4030", "Bahri"),
    ("4190.SR", "4190", "Jarir Marketing"),
    ("6010.SR", "6010", "Dar Al Arkan"),
]


def fetch_yahoo_quote(yahoo_symbol: str, code: str, fallback_name: str) -> dict:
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
        return {
            "symbol": code,
            "yahoo_symbol": yahoo_symbol,
            "name": fallback_name,
            "price": None,
            "prev_close": None,
            "change": None,
            "change_percent": None,
            "currency": "SAR",
            "volume": None,
        }

    meta = results[0].get("meta") or {}
    price = meta.get("regularMarketPrice")
    prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")

    change = None
    change_percent = None
    if isinstance(price, (int, float)) and isinstance(prev_close, (int, float)) and prev_close:
        change = round(price - prev_close, 4)
        change_percent = round((change / prev_close) * 100, 2)

    return {
        "symbol": code,
        "yahoo_symbol": yahoo_symbol,
        "name": meta.get("shortName") or meta.get("longName") or fallback_name,
        "price": price,
        "prev_close": prev_close,
        "change": change,
        "change_percent": change_percent,
        "currency": meta.get("currency") or "SAR",
        "volume": meta.get("regularMarketVolume"),
    }


def main() -> None:
    quotes = []
    for idx, (yahoo_sym, code, name) in enumerate(WATCHLIST):
        try:
            q = fetch_yahoo_quote(yahoo_sym, code, name)
            quotes.append(q)
            print(f"Fetched {yahoo_sym}: {q['price']} {q['currency']} ({q['change_percent']}%)")
        except requests.RequestException as exc:
            print(f"Error fetching {yahoo_sym}: {exc}")
            quotes.append(
                {
                    "symbol": code,
                    "yahoo_symbol": yahoo_sym,
                    "name": name,
                    "error": str(exc),
                    "price": None,
                    "change_percent": None,
                    "currency": "SAR",
                }
            )
        if idx < len(WATCHLIST) - 1:
            time.sleep(0.5)

    snapshot = {
        "updated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "source": "Yahoo Finance (.SR)",
        "quotes": quotes,
    }
    OUTPUT_FILE.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
    print(f"Saved {len(quotes)} quotes to {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
