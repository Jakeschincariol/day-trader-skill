"""BSE cash-equity EOD scanner. Watchlist only; no order execution."""

import argparse
import csv
import json
import re
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path


class ScanError(ValueError):
    pass


REQUIRED = (
    "TradDt", "Sgmt", "Src", "FinInstrmTp", "FinInstrmId", "TckrSymb",
    "SctySrs", "ISIN", "FinInstrmNm",
    "OpnPric", "HghPric", "LwPric", "ClsPric",
    "PrvsClsgPric", "TtlTradgVol", "TtlTrfVal", "SsnId"
)

MAINBOARD_GROUPS = {"A", "B", "X"}
SME_GROUPS = {"M", "MS", "MT", "TS"}
SME_TT_GROUPS = {"MT", "TS"}
TT_GROUPS = {"T", "XT", "P", "Z", "Y", "ZY", "ZP"}


def decimal_value(row, field):
    try:
        value = Decimal((row.get(field) or "").strip())
    except (InvalidOperation, ValueError):
        raise ScanError("Invalid numeric field: " + field)

    if not value.is_finite():
        raise ScanError("Non-finite numeric field: " + field)

    return value


def scan_bse_eod(path):
    path = Path(path)

    if not path.is_file():
        raise ScanError("Input CSV does not exist")

    records = []
    invalid = 0
    seen = set()
    dates = set()
    group_counts = Counter()
    counts = Counter()

    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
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

                dates.add((row.get("TradDt") or "").strip())

                if row.get("Src", "").strip().upper() != "BSE":
                    continue
                if row.get("FinInstrmTp", "").strip() != "STK":
                    continue
                if row.get("SsnId", "").strip() != "F1":
                    continue

                group = (row.get("SctySrs") or "").strip().upper()
                isin = (row.get("ISIN") or "").strip().upper()
                group_counts[group] += 1

                if len(isin) != 12 or not isin.startswith("IN"):
                    invalid += 1
                    continue

                issuer_type = isin[2]

                # Mutual fund / ETF units
                if issuer_type == "F":
                    counts["mutual_fund_units"] += 1
                    continue

                # Different-rights equity
                if issuer_type == "9":
                    counts["different_rights_equity"] += 1
                    continue

                # Government securities
                if group == "G" or issuer_type in {"0", "1", "3"}:
                    counts["government_securities"] += 1
                    continue

                # REIT / InvIT units
                if group in {"IF", "IT"}:
                    counts["invit_reit_units"] += 1
                    continue

                if issuer_type != "E":
                    counts["other_issuer_types"] += 1
                    continue

                # SME securities are kept separate from mainboard stocks.
                if group in SME_GROUPS:
                    counts["sme_equity"] += 1
                    if group in SME_TT_GROUPS:
                        counts["sme_trade_to_trade_subset"] += 1
                    continue

                # Other trade-to-trade groups.
                if group in TT_GROUPS:
                    counts["trade_to_trade_equity"] += 1
                    continue

                # BSE Group F is kept out of the equity watchlist.
                if group == "F":
                    counts["fixed_income_group_F"] += 1
                    continue

                # Group R is not auto-classified.
                if group == "R":
                    counts["manual_review_R"] += 1
                    continue

                # Only A, B and X groups enter the primary EOD watchlist.
                if group not in MAINBOARD_GROUPS:
                    counts["other_unclassified"] += 1
                    continue

                try:
                    symbol = (row.get("TckrSymb") or "").strip().upper()
                    name = (row.get("FinInstrmNm") or "").strip()
                    code = (row.get("FinInstrmId") or "").strip()
                    trade_date = (row.get("TradDt") or "").strip()

                    if not re.fullmatch(r"[A-Z0-9&._-]+", symbol):
                        raise ScanError("Invalid ticker")
                    if not name or not code or not trade_date:
                        raise ScanError("Missing stock identity")

                    key = (code, isin)
                    if key in seen:
                        raise ScanError("Duplicate BSE security")

                    opening = decimal_value(row, "OpnPric")
                    high = decimal_value(row, "HghPric")
                    low = decimal_value(row, "LwPric")
                    close = decimal_value(row, "ClsPric")
                    previous = decimal_value(row, "PrvsClsgPric")
                    volume = decimal_value(row, "TtlTradgVol")
                    value = decimal_value(row, "TtlTrfVal")

                    if any(x <= 0 for x in (
                        opening, high, low, close
                    )):
                        raise ScanError("Non-positive OHLC price")

                    if previous <= 0:
                        counts["missing_previous_close"] += 1
                        continue

                    if high < max(opening, low, close):
                        raise ScanError("Invalid high price")
                    if low > min(opening, high, close):
                        raise ScanError("Invalid low price")
                    if volume < 0 or value < 0:
                        raise ScanError("Negative volume or value")

                    change = (close - previous) / previous * 100
                    range_pct = (high - low) / previous * 100

                    records.append({
                        "exchange": "BSE",
                        "symbol": symbol,
                        "scrip_code": code,
                        "name": name,
                        "isin": isin,
                        "group": group,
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
                    counts["mainboard_watchlist_candidates"] += 1

                except ScanError:
                    invalid += 1

    except (OSError, UnicodeError, csv.Error) as exc:
        raise ScanError("CSV read failed: " + str(exc))

    if not dates or "" in dates:
        raise ScanError("Missing BSE trading date")
    if len(dates) != 1:
        raise ScanError("CSV contains multiple trading dates")

    records.sort(
        key=lambda item: Decimal(item["traded_value"]),
        reverse=True
    )

    return {
        "exchange": "BSE",
        "segment": "CM",
        "trade_date": next(iter(dates)),
        "currency": "INR",
        "total_mainboard_candidates": len(records),
        "invalid_records": invalid,
        "classification_counts": dict(sorted(counts.items())),
        "group_counts": dict(sorted(group_counts.items())),
        "data_type": "end_of_day",
        "paper_only": True,
        "buy_sell_signals": False,
        "live_tradability_verified": False,
        "records": records,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("csv_file")
    parser.add_argument("--top", type=int, default=20)
    parser.add_argument(
        "--out", default="india_market/bse_daily_watchlist.json"
    )
    args = parser.parse_args()

    if args.top < 1:
        parser.error("--top must be at least 1")

    try:
        result = scan_bse_eod(args.csv_file)
        result["records"] = result["records"][:args.top]

        destination = Path(args.out)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            json.dumps(result, indent=2) + "\n",
            encoding="utf-8"
        )

        print("Exchange:", result["exchange"])
        print("Trade date:", result["trade_date"])
        print("Mainboard candidates:", result["total_mainboard_candidates"])
        print("Invalid records:", result["invalid_records"])
        print("Classification counts:")

        for category, count in result["classification_counts"].items():
            print(category + ":", count)

        print("\nTop stocks by traded value:")
        for item in result["records"]:
            print(
                item["symbol"],
                "Group:", item["group"],
                "Change:", str(item["change_pct"]) + "%",
                "Volume:", item["volume"],
                "Close:", item["close"]
            )

        print("\nSaved:", destination)
        print("EOD PAPER ANALYSIS ONLY. No orders generated.")

    except ScanError as exc:
        parser.exit(1, "Scanner error: " + str(exc) + "\n")


if __name__ == "__main__":
    main()
