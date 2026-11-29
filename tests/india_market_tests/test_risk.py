import copy
import unittest

from india_market.risk import (
    RiskError,
    load_config,
    preview_buy,
    validate_config,
)


class IndiaRiskTests(unittest.TestCase):

    def setUp(self):
        self.config = load_config(
            "india_market/risk_nse.example.json"
        )

    def funded_config(self):
        config = copy.deepcopy(self.config)
        config.update({
            "cash_budget_inr": 100000,
            "max_position_pct": 20,
            "max_order_inr": 20000,
            "max_loss_per_trade_inr": 1000,
            "max_daily_loss_inr": 2000,
            "max_trades_per_day": 3,
            "max_orders_per_day": 10,
        })
        return config

    def test_zero_budget_blocks_trade(self):
        result = preview_buy(
            self.config, 100, 95, 110
        )
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["quantity"], 0)
        self.assertFalse(result["order_created"])

    def test_valid_paper_buy_calculates_quantity(self):
        result = preview_buy(
            self.funded_config(), 100, 95, 110
        )
        self.assertEqual(result["status"], "PAPER_PREVIEW_ONLY")
        self.assertEqual(result["quantity"], 200)
        self.assertEqual(result["notional_inr"], "20000")
        self.assertEqual(result["planned_loss_inr"], "1000")
        self.assertFalse(result["order_created"])

    def test_daily_loss_caps_remaining_risk(self):
        result = preview_buy(
            self.funded_config(), 100, 95, 110,
            current_day_loss_inr=1500
        )
        self.assertEqual(result["quantity"], 100)
        self.assertEqual(result["planned_loss_inr"], "500")

    def test_low_reward_risk_is_blocked(self):
        result = preview_buy(
            self.funded_config(), 100, 95, 104
        )
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["quantity"], 0)

    def test_invalid_buy_stop_is_blocked(self):
        result = preview_buy(
            self.funded_config(), 100, 100, 110
        )
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["quantity"], 0)

    def test_daily_trade_limit_blocks(self):
        result = preview_buy(
            self.funded_config(), 100, 95, 110,
            trades_today=3
        )
        self.assertEqual(result["status"], "BLOCKED")

    def test_daily_order_limit_blocks(self):
        result = preview_buy(
            self.funded_config(), 100, 95, 110,
            orders_today=10
        )
        self.assertEqual(result["status"], "BLOCKED")

    def test_live_trading_cannot_be_enabled(self):
        config = self.funded_config()
        config["live_trading"] = True
        with self.assertRaises(RiskError):
            validate_config(config)

    def test_options_cannot_be_enabled(self):
        config = self.funded_config()
        config["allow_options"] = True
        with self.assertRaises(RiskError):
            validate_config(config)


if __name__ == "__main__":
    unittest.main()
