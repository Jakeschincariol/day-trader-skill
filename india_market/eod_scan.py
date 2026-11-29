"""NSE daily equity scanner. EOD analysis only; no trade execution."""

import argparse
import csv
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path


class ScanError(ValueError):
    pass


REQUIRED = (
    "TradDt", "Sgmt", "FinInstrmTp", "TckrSymb",
    "SctySrs", "ISIN", "OpnPric", "HghPric",
    "LwPric", "ClsPric", "PrvsClsgPric",
    "TtlTradgVol", "TtlTrfVal", "SsnId"
)


def decimal_value(row, field):
    try:
        value = Decimal((row.get(field) or "").strip())
    except (InvalidOperation, ValueError):
        raise ScanError("Invalid numeric field: " + field)

    if not value.is_finite():
        raise ScanError("Non-finite numeric field: " + field)

    return value


def scan_nse_eod(path):
    path = Path(path)

    if not path.is_file():
        raise ScanError("Input CSV does not exist")

    records = []
    invalid = 0
    eq_rows_seen = 0
    excluded_mutual_fund_units = 0
    excluded_different_rights_equity = 0
    excluded_other_issuer_types = 0
    seen = set()
    trade_dates = set()

    try:
        with path.open(
            "r", encoding="utf-8-sig", newline=""
        ) as handle:
            reader = csv.DictReader(handle)

            if not reader.fieldnames:
                raise ScanError("CSV has no header")

            missing = set(REQUIRED) - set(reader.fieldnames)
            if missing:
                raise ScanError(
                    "Missing columns: " + ", ".join(sorted(missing))
                )

            for row in reader:
                if row.get("Sgmt", "").strip() != "CM":
                    continue
                if row.get("FinInstrmTp", "").strip() != "STK":
                    continue
                if row.get("SctySrs", "").strip().upper() != "EQ":
                    continue
                if row.get("SsnId", "").strip() != "F1":
                    continue

                eq_rows_seen += 1
                row_date = (row.get("TradDt") or "").strip()
                if row_date:
                    trade_dates.add(row_date)

                isin_check = (row.get("ISIN") or "").strip().upper()

                if len(isin_check) != 12 or not isin_check.startswith("IN"):
                    invalid += 1
                    continue

                issuer_type = isin_check[2]

                if issuer_type == "F":
                    excluded_mutual_fund_units += 1
                    continue

                if issuer_type == "9":
                    excluded_different_rights_equity += 1
                    continue

                if issuer_type != "E":
                    excluded_other_issuer_types += 1
                    continue

                try:
                    symbol = row["TckrSymb"].strip().upper()
                    isin = row["ISIN"].strip()
                    trade_date = row["TradDt"].strip()

                    if not re.fullmatch(r"[A-Z0-9&._-]+", symbol):
                        raise ScanError("Invalid ticker")

                    if not isin or not trade_date:
                        raise ScanError("Missing identifier or date")

                    key = (symbol, isin)
                    if key in seen:
                        raise ScanError("Duplicate equity record")

                    trade_dates.add(trade_date)

                    opening = decimal_value(row, "OpnPric")
                    high = decimal_value(row, "HghPric")
                    low = decimal_value(row, "LwPric")
                    close = decimal_value(row, "ClsPric")
                    previous = decimal_value(row, "PrvsClsgPric")
                    volume = decimal_value(row, "TtlTradgVol")
                    value = decimal_value(row, "TtlTrfVal")

                    prices = (opening, high, low, close, previous)

                    if any(x <= 0 for x in prices):
                        raise ScanError("Non-positive price")

                    if high < max(opening, low, close):
                        raise ScanError("Invalid high price")

                    if low > min(opening, high, close):
                        raise ScanError("Invalid low price")

                    if volume < 0 or value < 0:
                        raise ScanError("Negative volume or value")

                    change = (close - previous) / previous * 100
                    range_pct = (high - low) / previous * 100

                    records.append({
                        "symbol": symbol,
                        "isin": isin,
                        "trade_date": trade_date,
                        "open": str(opening),
                        "high": str(high),
                        "low": str(low),
                        "close": str(close),
                        "previous_close": str(previous),
                        "change_pct": round(float(change), 3),
                        "range_pct": round(float(range_pct), 3),
                        "volume": str(volume),
                        "traded_value": str(value),
                    })
                    seen.add(key)

                except ScanError:
                    invalid += 1

    except (OSError, UnicodeError, csv.Error) as exc:
        raise ScanError("CSV read failed: " + str(exc))

    if not trade_dates:
        raise ScanError("NSE EQ-series records have no trading date")

    if len(trade_dates) > 1:
        raise ScanError("CSV contains multiple trading dates")

    records.sort(
        key=lambda r: Decimal(r["traded_value"]),
        reverse=True
    )

    return {
        "exchange": "NSE",
        "segment": "CM",
        "series": "EQ",
        "trade_date": next(iter(trade_dates)),
        "total_valid_equities": len(records),
        "total_eq_series_rows": eq_rows_seen,
        "invalid_records": invalid,
        "excluded_mutual_fund_units": excluded_mutual_fund_units,
        "excluded_different_rights_equity": excluded_different_rights_equity,
        "excluded_other_issuer_types": excluded_other_issuer_types,
        "data_type": "end_of_day",
        "paper_only": True,
        "buy_sell_signals": False,
        "records": records,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("csv_file")
    parser.add_argument("--top", type=int, default=20)
    parser.add_argument(
        "--out", default="india_market/nse_daily_watchlist.json"
    )
    args = parser.parse_args()

    if args.top < 1:
        parser.error("--top must be at least 1")

    try:
        result = scan_nse_eod(args.csv_file)
        result["records"] = result["records"][:args.top]

        destination = Path(args.out)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            json.dumps(result, indent=2) + "\n",
            encoding="utf-8"
        )

        print("Exchange:", result["exchange"])
        print("Trade date:", result["trade_date"])
        print("Valid EQ stocks:", result["total_valid_equities"])
        print("Invalid records:", result["invalid_records"])
        print("\nTop stocks by traded value:")

        for item in result["records"]:
            print(
                item["symbol"],
                "Change:", str(item["change_pct"]) + "%",
                "Volume:", item["volume"],
                "Close:", item["close"]
            )

        print("\nSaved:", destination)
        print("PAPER ANALYSIS ONLY. No orders generated.")

    except ScanError as exc:
        parser.exit(1, "Scanner error: " + str(exc) + "\n")


if __name__ == "__main__":
    main()
