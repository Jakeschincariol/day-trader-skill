import argparse
import csv
import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent

REQUIRED_COLUMNS = [
    "TradDt", "Sgmt", "Src", "FinInstrmTp", "FinInstrmId",
    "ISIN", "TckrSymb", "SctySrs", "FinInstrmNm",
    "OpnPric", "HghPric", "LwPric", "ClsPric",
    "PrvsClsgPric", "TtlTradgVol", "TtlTrfVal"
]


def safe_path(filename):
    if not isinstance(filename, str) or not filename.strip():
        raise ValueError("Invalid file path.")

    path = Path(filename)
    if not path.is_absolute():
        path = BASE / path

    path = path.resolve()

    try:
        path.relative_to(BASE.resolve())
    except ValueError:
        raise ValueError("File must remain inside india_market: " + filename)

    return path


def load_manifest(filename):
    path = safe_path(filename)

    if not path.is_file():
        raise FileNotFoundError("Manifest not found: " + str(path))

    data = json.loads(path.read_text(encoding="utf-8-sig"))

    if data.get("version") != 1:
        raise ValueError("Unsupported manifest version.")

    sessions = data.get("sessions")

    if not isinstance(sessions, list) or not sessions:
        raise ValueError("Manifest has no sessions.")

    seen = set()

    for session in sessions:
        if not isinstance(session, dict):
            raise ValueError("Invalid session entry.")

        trade_date = session.get("trade_date")

        try:
            datetime.strptime(trade_date, "%Y-%m-%d")
        except (ValueError, TypeError):
            raise ValueError("Invalid trade date: " + str(trade_date))

        if trade_date in seen:
            raise ValueError("Duplicate manifest date: " + trade_date)

        seen.add(trade_date)

        for key in ("nse_csv", "bse_csv"):
            source = safe_path(session.get(key))

            if not source.is_file():
                raise FileNotFoundError("Missing source file: " + str(source))

    return sessions


def create_schema(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS imports (
            id INTEGER PRIMARY KEY,
            exchange TEXT NOT NULL,
            trade_date TEXT NOT NULL,
            filename TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            row_count INTEGER NOT NULL,
            imported_at TEXT NOT NULL,
            UNIQUE(exchange, trade_date)
        );

        CREATE TABLE IF NOT EXISTS bhavcopy_records (
            id INTEGER PRIMARY KEY,
            import_id INTEGER NOT NULL,
            exchange TEXT NOT NULL,
            trade_date TEXT NOT NULL,
            instrument_id TEXT NOT NULL,
            isin TEXT,
            symbol TEXT,
            series TEXT,
            instrument_type TEXT,
            segment TEXT,
            security_name TEXT,
            open_price TEXT,
            high_price TEXT,
            low_price TEXT,
            close_price TEXT,
            previous_close TEXT,
            volume TEXT,
            traded_value TEXT,
            raw_json TEXT NOT NULL,
            FOREIGN KEY(import_id) REFERENCES imports(id)
                ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_records_exchange_date
        ON bhavcopy_records(exchange, trade_date);

        CREATE INDEX IF NOT EXISTS idx_records_symbol_date
        ON bhavcopy_records(symbol, trade_date);

        CREATE INDEX IF NOT EXISTS idx_records_isin_date
        ON bhavcopy_records(isin, trade_date);

        CREATE INDEX IF NOT EXISTS idx_records_series
        ON bhavcopy_records(exchange, series, trade_date);
    """)


def file_hash(path):
    digest = hashlib.sha256()

    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)

    return digest.hexdigest()


def import_csv(conn, exchange, trade_date, filename):
    path = safe_path(filename)

    if not path.is_file():
        raise FileNotFoundError("CSV not found: " + str(path))

    digest = file_hash(path)

    existing = conn.execute(
        """
        SELECT id, sha256, row_count
        FROM imports
        WHERE exchange = ? AND trade_date = ?
        """,
        (exchange, trade_date)
    ).fetchone()

    if existing:
        if existing[1] == digest:
            print(
                exchange, trade_date,
                "- already imported; skipping duplicate."
            )
            return 0

        raise ValueError(
            exchange + " " + trade_date +
            ": different data already exists in database. "
            "No overwrite performed."
        )

    rows = []

    with path.open("r", encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)

        if not reader.fieldnames:
            raise ValueError("CSV has no header: " + path.name)

        missing = [
            column for column in REQUIRED_COLUMNS
            if column not in reader.fieldnames
        ]

        if missing:
            raise ValueError(
                path.name + ": missing columns " + str(missing)
            )

        for line_number, row in enumerate(reader, start=2):
            if None in row:
                raise ValueError(
                    path.name + ": extra CSV columns at line " +
                    str(line_number)
                )

            if row.get("TradDt") != trade_date:
                raise ValueError(
                    path.name + ": trade date mismatch at line " +
                    str(line_number)
                )

            if row.get("Src") != exchange:
                raise ValueError(
                    path.name + ": exchange mismatch at line " +
                    str(line_number)
                )

            if row.get("Sgmt") != "CM":
                raise ValueError(
                    path.name + ": unexpected segment at line " +
                    str(line_number)
                )

            if row.get("FinInstrmTp") != "STK":
                raise ValueError(
                    path.name + ": unexpected instrument type at line " +
                    str(line_number)
                )

            if not (row.get("FinInstrmId") or "").strip():
                raise ValueError(
                    path.name + ": blank instrument ID at line " +
                    str(line_number)
                )

            rows.append(row)

    if not rows:
        raise ValueError("CSV contains no records: " + path.name)

    cursor = conn.execute(
        """
        INSERT INTO imports
        (exchange, trade_date, filename, sha256, row_count, imported_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            exchange,
            trade_date,
            path.name,
            digest,
            len(rows),
            datetime.now(timezone.utc).isoformat(timespec="seconds")
        )
    )

    import_id = cursor.lastrowid

    values = []

    for row in rows:
        values.append((
            import_id,
            exchange,
            trade_date,
            row["FinInstrmId"],
            row.get("ISIN"),
            row.get("TckrSymb"),
            row.get("SctySrs"),
            row.get("FinInstrmTp"),
            row.get("Sgmt"),
            row.get("FinInstrmNm"),
            row.get("OpnPric"),
            row.get("HghPric"),
            row.get("LwPric"),
            row.get("ClsPric"),
            row.get("PrvsClsgPric"),
            row.get("TtlTradgVol"),
            row.get("TtlTrfVal"),
            json.dumps(row, ensure_ascii=False, sort_keys=True)
        ))

    conn.executemany(
        """
        INSERT INTO bhavcopy_records (
            import_id, exchange, trade_date, instrument_id, isin,
            symbol, series, instrument_type, segment, security_name,
            open_price, high_price, low_price, close_price,
            previous_close, volume, traded_value, raw_json
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        values
    )

    print(
        exchange, trade_date,
        "- imported", len(rows), "raw records."
    )

    return len(rows)


def print_summary(conn):
    total = conn.execute(
        "SELECT COUNT(*) FROM bhavcopy_records"
    ).fetchone()[0]

    print("\nDATABASE SUMMARY")
    print("Total raw records:", total)

    results = conn.execute("""
        SELECT exchange, trade_date, COUNT(*)
        FROM bhavcopy_records
        GROUP BY exchange, trade_date
        ORDER BY trade_date, exchange
    """).fetchall()

    for exchange, trade_date, count in results:
        print(exchange, trade_date, ":", count, "records")

    print("\nSERIES / GROUP COUNTS")

    results = conn.execute("""
        SELECT exchange, series, COUNT(*)
        FROM bhavcopy_records
        GROUP BY exchange, series
        ORDER BY exchange, series
    """).fetchall()

    for exchange, series, count in results:
        print(exchange, series or "[blank]", ":", count)


def main():
    parser = argparse.ArgumentParser(
        description="Import NSE/BSE historical Bhavcopy into SQLite."
    )

    parser.add_argument(
        "--manifest",
        default="historical_manifest.json"
    )

    parser.add_argument(
        "--db",
        default="historical_market.sqlite3"
    )

    args = parser.parse_args()

    db_path = safe_path(args.db)
    sessions = load_manifest(args.manifest)

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys = ON")

    try:
        create_schema(conn)

        with conn:
            for session in sessions:
                trade_date = session["trade_date"]

                import_csv(
                    conn, "NSE", trade_date, session["nse_csv"]
                )

                import_csv(
                    conn, "BSE", trade_date, session["bse_csv"]
                )

        print("\nDatabase saved:", db_path.name)
        print("Historical sessions:", len(sessions))
        print_summary(conn)

    finally:
        conn.close()


if __name__ == "__main__":
    try:
        main()
    except (
        ValueError,
        FileNotFoundError,
        json.JSONDecodeError,
        sqlite3.Error,
        OSError
    ) as error:
        print("DATABASE IMPORT FAILED:", str(error), file=sys.stderr)
        sys.exit(1)
