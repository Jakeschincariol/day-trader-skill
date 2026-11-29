import copy
import unittest

from india_market import backtest_engine


def make_config():
    return {
        "strategy_name": "previous_day_high_breakout",
        "version": 1,
        "market": "INDIA",
        "timeframe": "1d",
        "direction": "LONG_ONLY",
        "signal": {
            "condition": "close_above_previous_high",
            "evaluation": "AFTER_CLOSE"
        },
        "entry": {"type": "NEXT_SESSION_OPEN"},
        "stop_loss": {"type": "SIGNAL_SESSION_LOW"},
        "target": {"type": "R_MULTIPLE", "multiple": 2.0},
        "max_holding_sessions": 1,
        "same_bar_stop_target_policy": "STOP_FIRST",
        "initial_capital_inr": 100000,
        "risk_per_trade_pct": 0.5,
        "slippage_bps": 5,
        "commission_bps": 3,
        "paper_only": True,
        "live_orders_enabled": False
    }


def make_bar(day, open_price, high, low, close):
    return {
        "record_id": day,
        "exchange": "NSE",
        "trade_date": day,
        "instrument_id": "10001",
        "isin": "INE040A01034",
        "symbol": "TEST",
        "series": "EQ",
        "open": open_price,
        "high": high,
        "low": low,
        "close": close,
        "previous_close": 98,
        "volume": 100000
    }


def make_history(entry_open=100, entry_high=120,
                 entry_low=99, entry_close=115):
    return [
        make_bar("2026-11-25", 95, 100, 90, 98),
        make_bar("2026-11-26", 98, 108, 95, 105),
        make_bar(
            "2026-11-27",
            entry_open,
            entry_high,
            entry_low,
            entry_close
        )
    ]


class BacktestEngineTests(unittest.TestCase):

    def setUp(self):
        self.config = make_config()

    def test_paper_only_configuration_is_valid(self):
        settings = backtest_engine.validate_config(self.config)
        self.assertEqual(settings["initial_capital"], 100000)

    def test_live_trading_configuration_is_rejected(self):
        config = copy.deepcopy(self.config)
        config["live_orders_enabled"] = True

        with self.assertRaises(ValueError):
            backtest_engine.validate_config(config)

    def test_non_paper_configuration_is_rejected(self):
        config = copy.deepcopy(self.config)
        config["paper_only"] = False

        with self.assertRaises(ValueError):
            backtest_engine.validate_config(config)

    def test_no_breakout_creates_no_trade(self):
        bars = [
            make_bar("2026-11-26", 95, 100, 90, 98),
            make_bar("2026-11-27", 98, 105, 94, 99)
        ]

        result = backtest_engine.simulate_bars(bars, self.config)

        self.assertEqual(result["summary"]["signals_detected"], 0)
        self.assertEqual(result["summary"]["completed_trades"], 0)
        self.assertEqual(result["summary"]["net_pnl"], 0)

    def test_last_day_signal_is_marked_unfilled(self):
        bars = make_history()[:2]

        result = backtest_engine.simulate_bars(bars, self.config)

        self.assertEqual(result["summary"]["signals_detected"], 1)
        self.assertEqual(result["summary"]["unfilled_signals"], 1)
        self.assertEqual(result["summary"]["completed_trades"], 0)

    def test_target_hit_completes_profitable_trade(self):
        result = backtest_engine.simulate_bars(
            make_history(), self.config
        )

        self.assertEqual(result["summary"]["completed_trades"], 1)
        self.assertEqual(result["trades"][0]["exit_reason"], "TARGET")
        self.assertGreater(result["summary"]["net_pnl"], 0)

    def test_stop_first_when_target_and_stop_both_hit(self):
        bars = make_history(entry_high=120, entry_low=90)

        result = backtest_engine.simulate_bars(bars, self.config)

        self.assertEqual(
            result["trades"][0]["exit_reason"], "STOP_LOSS"
        )
        self.assertLess(result["summary"]["net_pnl"], 0)

    def test_entry_below_stop_is_skipped(self):
        bars = make_history(
            entry_open=94,
            entry_high=110,
            entry_low=90,
            entry_close=100
        )

        result = backtest_engine.simulate_bars(bars, self.config)

        self.assertEqual(result["summary"]["skipped_entries"], 1)
        self.assertEqual(result["summary"]["completed_trades"], 0)

    def test_brokerage_and_slippage_are_included(self):
        result = backtest_engine.simulate_bars(
            make_history(), self.config
        )

        trade = result["trades"][0]

        self.assertGreater(trade["fees"], 0)
        self.assertLess(trade["net_pnl"], trade["gross_pnl"])
        self.assertEqual(
            result["summary"]["final_equity"],
            100000 + result["summary"]["net_pnl"]
        )


if __name__ == "__main__":
    unittest.main()
