import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent


def load_manifest(path):
    if not path.is_absolute():
        path = BASE / path

    if not path.is_file():
        raise FileNotFoundError("Manifest not found: " + str(path))

    data = json.loads(path.read_text(encoding="utf-8-sig"))

    if data.get("version") != 1:
        raise ValueError("Unsupported manifest version.")

    top = data.get("top", 20)
    if isinstance(top, bool) or not isinstance(top, int) or top < 1:
        raise ValueError("Manifest top must be a positive integer.")

    sessions = data.get("sessions")
    if not isinstance(sessions, list) or not sessions:
        raise ValueError("Manifest must contain at least one session.")

    seen_dates = set()

    for session in sessions:
        if not isinstance(session, dict):
            raise ValueError("Each session must be an object.")

        trade_date = session.get("trade_date")

        try:
            datetime.strptime(trade_date, "%Y-%m-%d")
        except (ValueError, TypeError):
            raise ValueError("Invalid trade_date: " + str(trade_date))

        if trade_date in seen_dates:
            raise ValueError("Duplicate trade date: " + trade_date)

        seen_dates.add(trade_date)

        for key in ("nse_csv", "bse_csv"):
            filename = session.get(key)

            if not isinstance(filename, str) or not filename:
                raise ValueError("Missing filename: " + key)

            source = (BASE / filename).resolve()

            try:
                source.relative_to(BASE.resolve())
            except ValueError:
                raise ValueError("Source must remain inside india_market: " + filename)

            if source.suffix.lower() != ".csv":
                raise ValueError("Source must be a CSV file: " + filename)

            if not source.is_file():
                raise FileNotFoundError("Missing source file: " + str(source))

    return top, sessions


def run_command(command):
    print("\nRunning:", " ".join(str(x) for x in command))
    subprocess.run(command, cwd=str(BASE), check=True)


def verify_watchlist(filename, exchange, expected_date):
    path = BASE / filename
    data = json.loads(path.read_text(encoding="utf-8-sig"))

    if data.get("exchange") != exchange:
        raise ValueError(exchange + ": incorrect exchange in output.")

    if data.get("trade_date") != expected_date:
        raise ValueError(exchange + ": output trade date mismatch.")

    if data.get("paper_only") is not True:
        raise ValueError(exchange + ": paper_only safety check failed.")

    if data.get("buy_sell_signals") is not False:
        raise ValueError(exchange + ": unexpected buy/sell signals.")

    if not isinstance(data.get("records"), list):
        raise ValueError(exchange + ": records must be a list.")

    return len(data["records"])


def process_session(session, top):
    trade_date = session["trade_date"]
    compact_date = trade_date.replace("-", "")

    print("\n" + "=" * 55)
    print("PROCESSING SESSION:", trade_date)
    print("=" * 55)

    nse_output = "nse_daily_watchlist_" + compact_date + ".json"
    bse_output = "bse_daily_watchlist_" + compact_date + ".json"

    run_command([
        sys.executable,
        str(BASE / "eod_scan.py"),
        str((BASE / session["nse_csv"]).resolve()),
        "--top", str(top),
        "--out", nse_output
    ])

    run_command([
        sys.executable,
        str(BASE / "bse_eod_scan.py"),
        str((BASE / session["bse_csv"]).resolve()),
        "--top", str(top),
        "--out", bse_output
    ])

    nse_count = verify_watchlist(nse_output, "NSE", trade_date)
    bse_count = verify_watchlist(bse_output, "BSE", trade_date)

    run_command([
        sys.executable,
        str(BASE / "combined_report.py"),
        "--nse", nse_output,
        "--bse", bse_output
    ])

    report_name = "combined_india_report_" + trade_date + ".json"
    report_path = BASE / report_name

    if not report_path.is_file():
        raise FileNotFoundError("Combined report was not created: " + report_name)

    report = json.loads(report_path.read_text(encoding="utf-8"))

    if report.get("trade_date") != trade_date:
        raise ValueError("Combined report trade date mismatch.")

    if report.get("paper_only") is not True:
        raise ValueError("Combined report failed paper-only check.")

    if report.get("buy_sell_signals") is not False:
        raise ValueError("Combined report contains unexpected signals.")

    print("\nSESSION SUCCESS:", trade_date)
    print("NSE watchlist records:", nse_count)
    print("BSE watchlist records:", bse_count)
    print("Combined records:", len(report["records"]))

    return {
        "trade_date": trade_date,
        "nse_records": nse_count,
        "bse_records": bse_count,
        "combined_records": len(report["records"]),
        "report": report_name
    }


def main():
    parser = argparse.ArgumentParser(
        description="Multi-day NSE/BSE historical EOD batch processor"
    )
    parser.add_argument(
        "--manifest",
        default="historical_manifest.json",
        help="Manifest filename inside india_market"
    )
    args = parser.parse_args()

    try:
        top, sessions = load_manifest(Path(args.manifest))

        print("Manifest validated.")
        print("Sessions:", len(sessions))
        print("Top records per exchange:", top)
        print("Mode: PAPER ANALYSIS ONLY")

        results = []

        for session in sessions:
            results.append(process_session(session, top))

        print("\n" + "=" * 55)
        print("ALL HISTORICAL SESSIONS PROCESSED")
        print("=" * 55)

        for item in results:
            print(
                item["trade_date"],
                "| NSE:", item["nse_records"],
                "| BSE:", item["bse_records"],
                "| Combined:", item["combined_records"],
                "| Report:", item["report"]
            )

        print("\nTotal combined records:", sum(
            item["combined_records"] for item in results
        ))
        print("All sessions passed paper-only checks.")

    except (ValueError, FileNotFoundError, json.JSONDecodeError,
            subprocess.CalledProcessError) as exc:
        print("\nBATCH PROCESSING FAILED:", str(exc), file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
