import argparse
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
DEFAULT_DB = BASE / "historical_market.sqlite3"

VIEW_SQL = """
CREATE VIEW backtest_equity_daily AS
SELECT
    r.id AS record_id,
    r.exchange,
    r.trade_date,
    r.instrument_id,
    r.isin,
    r.symbol,
    r.series,
    r.security_name,
    CAST(r.open_price AS REAL) AS open_price,
    CAST(r.high_price AS REAL) AS high_price,
    CAST(r.low_price AS REAL) AS low_price,
    CAST(r.close_price AS REAL) AS close_price,
    CAST(r.previous_close AS REAL) AS previous_close,
    CAST(r.volume AS INTEGER) AS volume,
    CAST(r.traded_value AS REAL) AS traded_value
FROM bhavcopy_records AS r
WHERE
    r.exchange IN ('NSE', 'BSE')
    AND r.segment = 'CM'
    AND r.instrument_type = 'STK'
    AND json_extract(r.raw_json, '$.SsnId') = 'F1'
    AND length(trim(r.isin)) = 12
    AND substr(trim(r.isin), 3, 1) = 'E'
    AND CAST(r.open_price AS REAL) > 0
    AND CAST(r.high_price AS REAL) > 0
    AND CAST(r.low_price AS REAL) > 0
    AND CAST(r.close_price AS REAL) > 0
    AND CAST(r.previous_close AS REAL) > 0
    AND CAST(r.high_price AS REAL) >= CAST(r.low_price AS REAL)
    AND CAST(r.high_price AS REAL) >=
        MAX(CAST(r.open_price AS REAL), CAST(r.close_price AS REAL))
    AND CAST(r.low_price AS REAL) <=
        MIN(CAST(r.open_price AS REAL), CAST(r.close_price AS REAL))
    AND (
        (r.exchange = 'NSE' AND r.series = 'EQ')
        OR
        (r.exchange = 'BSE' AND r.series IN ('A', 'B', 'X'))
    );
"""


def create_view(conn):
    conn.execute("DROP VIEW IF EXISTS backtest_equity_daily")
    conn.execute(VIEW_SQL)


def get_summary(conn):
    total = conn.execute(
        "SELECT COUNT(*) FROM backtest_equity_daily"
    ).fetchone()[0]

    rows = conn.execute("""
        SELECT exchange, trade_date, COUNT(*)
        FROM backtest_equity_daily
        GROUP BY exchange, trade_date
        ORDER BY trade_date, exchange
    """).fetchall()

    return total, rows


def main():
    parser = argparse.ArgumentParser(
        description="Create a filtered NSE/BSE backtesting research view."
    )
    parser.add_argument("--db", default=str(DEFAULT_DB))
    args = parser.parse_args()

    db_path = Path(args.db).resolve()

    if not db_path.is_file():
        raise FileNotFoundError("Database not found: " + str(db_path))

    conn = sqlite3.connect(str(db_path))

    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise ValueError("Database integrity check failed: " + integrity)

        with conn:
            create_view(conn)

        total, rows = get_summary(conn)

        print("Backtesting research view created.")
        print("View: backtest_equity_daily")
        print("Database:", db_path.name)
        print("Total selected records:", total)

        print("\nEXCHANGE / DATE COUNTS:")
        for exchange, trade_date, count in rows:
            print(exchange, trade_date, count)

        print("\nOriginal raw record count:",
              conn.execute(
                  "SELECT COUNT(*) FROM bhavcopy_records"
              ).fetchone()[0])

        print("\nPAPER RESEARCH ONLY.")
        print("This view does not verify live tradability or generate orders.")

    finally:
        conn.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, FileNotFoundError, sqlite3.Error, OSError) as exc:
        print("BACKTEST UNIVERSE ERROR:", str(exc), file=sys.stderr)
        sys.exit(1)
