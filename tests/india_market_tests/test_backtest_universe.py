import json
import sqlite3
import unittest

from india_market import historical_db, backtest_universe


class BacktestUniverseTests(unittest.TestCase):

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        historical_db.create_schema(self.conn)
        self.counter = 0

    def tearDown(self):
        self.conn.close()

    def add_record(
        self,
        exchange="NSE",
        trade_date="2026-11-26",
        series="EQ",
        isin="INE040A01034",
        session="F1",
        open_price="100",
        high_price="110",
        low_price="95",
        close_price="105",
        previous_close="98",
        segment="CM",
        instrument_type="STK"
    ):
        self.counter += 1
        instrument_id = str(self.counter)
        symbol = "TEST" + instrument_id

        existing = self.conn.execute(
            "SELECT id FROM imports WHERE exchange=? AND trade_date=?",
            (exchange, trade_date)
        ).fetchone()

        if existing:
            import_id = existing[0]
        else:
            cursor = self.conn.execute("""
                INSERT INTO imports (
                    exchange, trade_date, filename,
                    sha256, row_count, imported_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                exchange, trade_date, "test.csv",
                "test-hash", 1, "2026-11-29T00:00:00+00:00"
            ))
            import_id = cursor.lastrowid

        raw = {
            "SsnId": session,
            "TradDt": trade_date,
            "Src": exchange,
            "FinInstrmId": instrument_id
        }

        self.conn.execute("""
            INSERT INTO bhavcopy_records (
                import_id, exchange, trade_date, instrument_id,
                isin, symbol, series, instrument_type, segment,
                security_name, open_price, high_price, low_price,
                close_price, previous_close, volume, traded_value,
                raw_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            import_id, exchange, trade_date, instrument_id,
            isin, symbol, series, instrument_type, segment,
            "Test Security", open_price, high_price, low_price,
            close_price, previous_close, "1000", "100000",
            json.dumps(raw)
        ))

        return instrument_id

    def create_view(self):
        backtest_universe.create_view(self.conn)

    def test_nse_eq_is_included(self):
        self.add_record(exchange="NSE", series="EQ")
        self.create_view()

        count = self.conn.execute(
            "SELECT COUNT(*) FROM backtest_equity_daily"
        ).fetchone()[0]
        self.assertEqual(count, 1)

    def test_bse_mainboard_groups_are_included(self):
        for group in ("A", "B", "X"):
            self.add_record(exchange="BSE", series=group)

        self.create_view()

        count = self.conn.execute(
            "SELECT COUNT(*) FROM backtest_equity_daily"
        ).fetchone()[0]
        self.assertEqual(count, 3)

    def test_non_equity_series_and_groups_are_excluded(self):
        for series in ("BL", "SM", "BE"):
            self.add_record(exchange="NSE", series=series)

        for group in ("M", "T", "F"):
            self.add_record(exchange="BSE", series=group)

        self.create_view()

        count = self.conn.execute(
            "SELECT COUNT(*) FROM backtest_equity_daily"
        ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_non_f1_session_is_excluded(self):
        self.add_record(session="F2")
        self.create_view()

        count = self.conn.execute(
            "SELECT COUNT(*) FROM backtest_equity_daily"
        ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_non_company_issuer_isin_is_excluded(self):
        self.add_record(isin="INF000000000")
        self.add_record(isin="IN9000000000")
        self.create_view()

        count = self.conn.execute(
            "SELECT COUNT(*) FROM backtest_equity_daily"
        ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_invalid_ohlc_is_excluded(self):
        self.add_record(
            open_price="120",
            high_price="110",
            low_price="90",
            close_price="100"
        )
        self.create_view()

        count = self.conn.execute(
            "SELECT COUNT(*) FROM backtest_equity_daily"
        ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_zero_previous_close_is_excluded(self):
        self.add_record(previous_close="0")
        self.create_view()

        count = self.conn.execute(
            "SELECT COUNT(*) FROM backtest_equity_daily"
        ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_raw_records_are_preserved(self):
        self.add_record()
        before = self.conn.execute(
            "SELECT COUNT(*) FROM bhavcopy_records"
        ).fetchone()[0]

        self.create_view()

        after = self.conn.execute(
            "SELECT COUNT(*) FROM bhavcopy_records"
        ).fetchone()[0]

        self.assertEqual(before, after)
        self.assertEqual(before, 1)

    def test_summary_returns_exchange_date_counts(self):
        self.add_record(exchange="NSE", trade_date="2026-11-26")
        self.add_record(exchange="NSE", trade_date="2026-11-27")
        self.add_record(exchange="BSE", trade_date="2026-11-26", series="A")

        self.create_view()

        total, rows = backtest_universe.get_summary(self.conn)

        self.assertEqual(total, 3)
        self.assertEqual(len(rows), 3)

    def test_view_can_be_recreated(self):
        self.add_record()
        self.create_view()
        self.create_view()

        count = self.conn.execute(
            "SELECT COUNT(*) FROM backtest_equity_daily"
        ).fetchone()[0]

        self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
