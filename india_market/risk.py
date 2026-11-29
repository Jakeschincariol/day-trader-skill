"""INR paper-risk checks. Preview only; never sends broker orders."""

import json
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
from pathlib import Path


class RiskError(ValueError):
    pass


def number(value, name):
    if isinstance(value, bool):
        raise RiskError(name + " must be numeric")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise RiskError(name + " must be numeric")
    if not result.is_finite():
        raise RiskError(name + " must be finite")
    return result


def load_config(path):
    try:
        config = json.loads(
            Path(path).read_text(encoding="utf-8-sig")
        )
    except (OSError, ValueError) as exc:
        raise RiskError("Cannot load risk config: " + str(exc))
    validate_config(config)
    return config


def validate_config(c):
    if not isinstance(c, dict):
        raise RiskError("config must be a JSON object")

    if c.get("exchange") not in ("NSE", "BSE"):
        raise RiskError("exchange must be NSE or BSE")
    if c.get("currency") != "INR":
        raise RiskError("currency must be INR")
    if c.get("paper_only") is not True:
        raise RiskError("paper_only must remain true")
    if c.get("live_trading") is not False:
        raise RiskError("live trading must remain disabled")
    if c.get("require_stop") is not True:
        raise RiskError("a stop-loss is mandatory")

    for flag in (
        "allow_options", "allow_margin", "allow_short",
        "allow_cas", "allow_special_sessions"
    ):
        if c.get(flag) is not False:
            raise RiskError(flag + " must remain false")

    for key in (
        "cash_budget_inr", "max_order_inr",
        "max_loss_per_trade_inr", "max_daily_loss_inr"
    ):
        if number(c.get(key), key) < 0:
            raise RiskError(key + " cannot be negative")

    for key in ("cash_buffer_pct", "max_position_pct"):
        value = number(c.get(key), key)
        if value < 0 or value > 100:
            raise RiskError(key + " must be between 0 and 100")

    for key in ("max_trades_per_day", "max_orders_per_day"):
        value = c.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise RiskError(key + " must be a non-negative integer")

    rr = number(c.get("min_reward_risk"), "min_reward_risk")
    if rr < 1:
        raise RiskError("min_reward_risk must be at least 1")

    return True


def preview_buy(
    config, entry_price, stop_price, target_price,
    current_day_loss_inr=0, trades_today=0, orders_today=0
):
    """
    Calculate a BUY paper preview.
    Assumes no existing position or pending orders.
    Does not execute or submit an order.
    """
    validate_config(config)

    entry = number(entry_price, "entry_price")
    stop = number(stop_price, "stop_price")
    target = number(target_price, "target_price")
    day_loss = number(current_day_loss_inr, "current_day_loss_inr")

    for name, value in (
        ("entry_price", entry),
        ("stop_price", stop),
        ("target_price", target),
    ):
        if value <= 0:
            raise RiskError(name + " must be greater than zero")

    if day_loss < 0:
        raise RiskError("current day loss cannot be negative")

    for name, value in (
        ("trades_today", trades_today),
        ("orders_today", orders_today),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise RiskError(name + " must be a non-negative integer")

    reasons = []

    if entry <= stop:
        reasons.append("stop must be below entry for a BUY")
    if target <= entry:
        reasons.append("target must be above entry for a BUY")

    budget = number(config["cash_budget_inr"], "cash_budget_inr")
    buffer_pct = number(config["cash_buffer_pct"], "cash_buffer_pct")
    position_pct = number(config["max_position_pct"], "max_position_pct")
    max_order = number(config["max_order_inr"], "max_order_inr")
    max_trade_loss = number(
        config["max_loss_per_trade_inr"], "max_loss_per_trade_inr"
    )
    max_daily_loss = number(
        config["max_daily_loss_inr"], "max_daily_loss_inr"
    )

    if budget <= 0:
        reasons.append("virtual cash budget is zero")
    if position_pct <= 0:
        reasons.append("maximum position percentage is zero")
    if max_order <= 0:
        reasons.append("maximum order limit is zero")
    if max_trade_loss <= 0:
        reasons.append("per-trade loss limit is zero")
    if max_daily_loss <= 0:
        reasons.append("daily loss limit is zero")
    if trades_today >= config["max_trades_per_day"]:
        reasons.append("daily trade limit reached")
    if orders_today >= config["max_orders_per_day"]:
        reasons.append("daily order limit reached")
    if day_loss >= max_daily_loss:
        reasons.append("daily loss limit reached")

    if reasons:
        return {
            "status": "BLOCKED",
            "quantity": 0,
            "reasons": reasons,
            "paper_only": True,
            "order_created": False,
        }

    risk_per_share = entry - stop
    reward_per_share = target - entry
    reward_risk = reward_per_share / risk_per_share

    minimum_rr = number(config["min_reward_risk"], "min_reward_risk")
    if reward_risk < minimum_rr:
        return {
            "status": "BLOCKED",
            "quantity": 0,
            "reasons": ["reward-to-risk is below configured minimum"],
            "paper_only": True,
            "order_created": False,
        }

    available_cash = budget * (Decimal("1") - buffer_pct / 100)
    position_cap = budget * position_pct / 100
    remaining_daily_loss = max_daily_loss - day_loss
    risk_cap = min(max_trade_loss, remaining_daily_loss)

    caps = (
        available_cash / entry,
        position_cap / entry,
        max_order / entry,
        risk_cap / risk_per_share,
    )
    quantity = int(min(x.to_integral_value(rounding=ROUND_FLOOR) for x in caps))

    if quantity <= 0:
        return {
            "status": "BLOCKED",
            "quantity": 0,
            "reasons": ["risk or cash limits allow zero whole shares"],
            "paper_only": True,
            "order_created": False,
        }

    return {
        "status": "PAPER_PREVIEW_ONLY",
        "exchange": config["exchange"],
        "currency": "INR",
        "side": "BUY",
        "quantity": quantity,
        "entry_price_inr": str(entry),
        "stop_price_inr": str(stop),
        "target_price_inr": str(target),
        "notional_inr": str(entry * quantity),
        "planned_loss_inr": str(risk_per_share * quantity),
        "reward_risk": str(reward_risk),
        "paper_only": True,
        "order_created": False,
        "broker_connected": False,
        "note": "Preview assumes no existing positions or pending orders."
    }
