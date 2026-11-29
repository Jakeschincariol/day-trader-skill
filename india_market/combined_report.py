import json
import argparse
from pathlib import Path
from datetime import datetime

BASE = Path(__file__).resolve().parent

def load_json(filename):
    path = BASE / filename
    if not path.is_file():
        raise FileNotFoundError(f"Source file not found: {path}")
    with path.open("r", encoding="utf-8-sig") as f:
        return json.load(f)

def normalize_records(data, exchange):
    records = data.get("records")
    if not isinstance(records, list):
        raise ValueError(f"{exchange}: records must be a list")

    output = []
    required = [
        "trade_date", "open", "high", "low", "close",
        "previous_close", "change_pct", "range_pct",
        "volume", "traded_value"
    ]

    for item in records:
        if not isinstance(item, dict):
            raise ValueError(f"{exchange}: invalid record")

        row = dict(item)
        missing = [key for key in required if key not in row]
        if missing:
            raise ValueError(f"{exchange}: missing fields {missing}")

        if row["trade_date"] != data.get("trade_date"):
            raise ValueError(f"{exchange}: record trade date mismatch")

        row["exchange"] = exchange
        output.append(row)

    return output

def main(nse_filename="nse_daily_watchlist.json",
         bse_filename="bse_daily_watchlist.json"):

    nse = load_json(nse_filename)
    bse = load_json(bse_filename)

    if nse.get("paper_only") is not True or bse.get("paper_only") is not True:
        raise ValueError("Safety check failed: paper_only must be true")

    if nse.get("buy_sell_signals") is not False or bse.get("buy_sell_signals") is not False:
        raise ValueError("Safety check failed: buy_sell_signals must be false")

    nse_date = nse.get("trade_date")
    bse_date = bse.get("trade_date")

    if not nse_date or nse_date != bse_date:
        raise ValueError(f"Trade date mismatch: NSE={nse_date}, BSE={bse_date}")

    records = (
        normalize_records(nse, "NSE")
        + normalize_records(bse, "BSE")
    )

    records.sort(key=lambda x: float(x["change_pct"]), reverse=True)

    report = {
        "report_type": "combined_india_eod_watchlist",
        "trade_date": nse_date,
        "generated_at": datetime.now().astimezone().isoformat(),
        "data_type": "end_of_day",
        "paper_only": True,
        "buy_sell_signals": False,
        "live_tradability_verified": False,
        "summary": {
            "nse_records": len(nse["records"]),
            "bse_records": len(bse["records"]),
            "combined_records": len(records),
            "nse_total_valid_equities": nse.get("total_valid_equities"),
            "bse_total_mainboard_candidates": bse.get("total_mainboard_candidates"),
            "bse_classification_counts": bse.get("classification_counts", {})
        },
        "warnings": [
            "This is an end-of-day research report, not a live market feed.",
            "Only records supplied by the source scanners are included.",
            "BSE live tradability has not been verified.",
            "No buy or sell signals are generated.",
            "Paper research only; no broker orders are placed."
        ],
        "records": records
    }

    json_path = BASE / f"combined_india_report_{nse_date}.json"
    md_path = BASE / f"combined_india_report_{nse_date}.md"

    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    lines = [
        f"# India Combined EOD Report - {nse_date}",
        "",
        "**Mode:** PAPER ONLY - No buy/sell signals",
        "",
        "## Summary",
        "",
        f"- NSE watchlist records: {report['summary']['nse_records']}",
        f"- BSE watchlist records: {report['summary']['bse_records']}",
        f"- Combined records: {report['summary']['combined_records']}",
        f"- NSE valid EQ equities in source: {nse.get('total_valid_equities')}",
        f"- BSE mainboard candidates in source: {bse.get('total_mainboard_candidates')}",
        "",
        "## Combined Watchlist",
        "",
        "| Exchange | Symbol | ISIN | Close | Change % | Volume | Traded Value |",
        "|---|---|---|---:|---:|---:|---:|"
    ]

    for r in records:
        lines.append(
            f"| {r['exchange']} | {r.get('symbol', '')} | "
            f"{r.get('isin', '')} | {r['close']} | "
            f"{r['change_pct']} | {r['volume']} | {r['traded_value']} |"
        )

    lines += ["", "## Warnings", ""]
    lines += [f"- {warning}" for warning in report["warnings"]]

    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("Combined report created successfully.")
    print("Trade date:", nse_date)
    print("NSE records:", report["summary"]["nse_records"])
    print("BSE records:", report["summary"]["bse_records"])
    print("Combined records:", report["summary"]["combined_records"])
    print("JSON:", json_path.name)
    print("Markdown:", md_path.name)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Create combined NSE/BSE EOD report")
    parser.add_argument("--nse", default="nse_daily_watchlist.json")
    parser.add_argument("--bse", default="bse_daily_watchlist.json")
    args = parser.parse_args()
    main(args.nse, args.bse)
