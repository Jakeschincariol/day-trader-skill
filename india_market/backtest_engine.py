import argparse
import json
import math
import re
import sqlite3
import sys
from decimal import Decimal, InvalidOperation, ROUND_FLOOR, ROUND_HALF_UP
from pathlib import Path

BASE = Path(__file__).resolve().parent
CENT = Decimal("0.01")


def safe_path(filename):
    path = Path(filename)
    if not path.is_absolute():
        path = BASE / path
    path = path.resolve()

    try:
        path.relative_to(BASE.resolve())
    except ValueError:
        raise ValueError("Path must remain inside india_market.")

    return path


def money(value):
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def number(value, name):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Invalid numeric value: " + name)

    if not result.is_finite():
        raise ValueError("Non-finite numeric value: " + name)

    return result


def load_config(filename):
    path = safe_path(filename)

    if not path.is_file():
        raise FileNotFoundError("Strategy configuration not found: " + str(path))

    config = json.loads(path.read_text(encoding="utf-8-sig"))
    validate_config(config)
    return config


def validate_config(config):
    if config.get("strategy_name") != "previous_day_high_breakout":
        raise ValueError("Unsupported strategy name.")

    if config.get("market") != "INDIA":
        raise ValueError("This engine currently supports INDIA only.")

    if config.get("timeframe") != "1d":
        raise ValueError("This engine supports daily bars only.")

    if config.get("direction") != "LONG_ONLY":
        raise ValueError("Only LONG_ONLY is supported.")

    if config.get("paper_only") is not True:
        raise ValueError("Safety check failed: paper_only must be true.")

    if config.get("live_orders_enabled") is not False:
        raise ValueError("Safety check failed: live orders must be disabled.")

    signal = config.get("signal", {})
    entry = config.get("entry", {})
    stop = config.get("stop_loss", {})
    target = config.get("target", {})

    if signal.get("condition") != "close_above_previous_high":
        raise ValueError("Unsupported signal condition.")

    if signal.get("evaluation") != "AFTER_CLOSE":
        raise ValueError("Signal must be evaluated after market close.")

    if entry.get("type") != "NEXT_SESSION_OPEN":
        raise ValueError("Unsupported entry rule.")

    if stop.get("type") != "SIGNAL_SESSION_LOW":
        raise ValueError("Unsupported stop-loss rule.")

    if target.get("type") != "R_MULTIPLE":
        raise ValueError("Unsupported target rule.")

    if config.get("same_bar_stop_target_policy") != "STOP_FIRST":
        raise ValueError("Only STOP_FIRST execution policy is supported.")

    if config.get("max_holding_sessions") != 1:
        raise ValueError("This engine supports maximum one-session holding.")

    capital = number(config.get("initial_capital_inr"), "initial_capital_inr")
    risk_pct = number(config.get("risk_per_trade_pct"), "risk_per_trade_pct")
    target_r = number(target.get("multiple"), "target.multiple")
    slippage = number(config.get("slippage_bps"), "slippage_bps")
    commission = number(config.get("commission_bps"), "commission_bps")

    if capital <= 0:
        raise ValueError("Initial capital must be positive.")

    if risk_pct <= 0 or risk_pct > 100:
        raise ValueError("Risk percentage must be between 0 and 100.")

    if target_r <= 0:
        raise ValueError("Target multiple must be positive.")

    if slippage < 0 or slippage >= 10000:
        raise ValueError("Invalid slippage bps.")

    if commission < 0 or commission >= 10000:
        raise ValueError("Invalid commission bps.")

    return {
        "initial_capital": capital,
        "risk_pct": risk_pct,
        "target_r": target_r,
        "slippage_rate": slippage / Decimal("10000"),
        "commission_rate": commission / Decimal("10000")
    }


def load_security_bars(conn, exchange, symbol=None, isin=None,
                       instrument_id=None):
    exists = conn.execute("""
        SELECT 1
        FROM sqlite_master
        WHERE type = 'view'
          AND name = 'backtest_equity_daily'
    """).fetchone()

    if not exists:
        raise ValueError(
            "Backtesting view is missing. Run backtest_universe.py first."
        )

    if not symbol and not instrument_id:
        raise ValueError("Provide --symbol or --instrument-id.")

    clauses = ["exchange = ?"]
    params = [exchange]

    if symbol:
        clauses.append("UPPER(symbol) = UPPER(?)")
        params.append(symbol.strip())

    if isin:
        clauses.append("isin = ?")
        params.append(isin.strip().upper())

    if instrument_id:
        clauses.append("instrument_id = ?")
        params.append(str(instrument_id).strip())

    where = " AND ".join(clauses)

    identities = conn.execute(
        """
        SELECT DISTINCT instrument_id, isin, symbol, series
        FROM backtest_equity_daily
        WHERE """ + where + """
        ORDER BY instrument_id
        """,
        params
    ).fetchall()

    if not identities:
        raise ValueError("No matching security in the backtesting universe.")

    ids = set(row["instrument_id"] for row in identities)

    if len(ids) != 1:
        raise ValueError(
            "Security selection is ambiguous. Provide --instrument-id."
        )

    selected_id = next(iter(ids))

    rows = conn.execute(
        """
        SELECT
            record_id, exchange, trade_date, instrument_id,
            isin, symbol, series, open_price, high_price,
            low_price, close_price, previous_close, volume
        FROM backtest_equity_daily
        WHERE exchange = ? AND instrument_id = ?
        ORDER BY trade_date
        """,
        (exchange, selected_id)
    ).fetchall()

    if isin:
        rows = [row for row in rows if row["isin"] == isin.strip().upper()]

    if symbol:
        rows = [
            row for row in rows
            if row["symbol"].upper() == symbol.strip().upper()
        ]

    if not rows:
        raise ValueError("No historical bars found for selected security.")

    isins = set(row["isin"] for row in rows)

    if len(isins) != 1:
        raise ValueError(
            "ISIN changed for this instrument ID. Manual identity review required."
        )

    bars = []
    seen_dates = set()

    for row in rows:
        trade_date = row["trade_date"]

        if trade_date in seen_dates:
            raise ValueError("Duplicate daily bar: " + trade_date)

        seen_dates.add(trade_date)

        bar = {
            "record_id": row["record_id"],
            "exchange": row["exchange"],
            "trade_date": trade_date,
            "instrument_id": row["instrument_id"],
            "isin": row["isin"],
            "symbol": row["symbol"],
            "series": row["series"]
        }

        for field in (
            "open_price", "high_price", "low_price",
            "close_price", "previous_close"
        ):
            value = number(row[field], field)

            if value <= 0:
                raise ValueError(
                    "Invalid price in " + trade_date + ": " + field
                )

            bar[field.replace("_price", "")] = value

        if bar["high"] < max(bar["open"], bar["close"]):
            raise ValueError("Invalid high price: " + trade_date)

        if bar["low"] > min(bar["open"], bar["close"]):
            raise ValueError("Invalid low price: " + trade_date)

        if bar["low"] > bar["high"]:
            raise ValueError("Low exceeds high: " + trade_date)

        bar["volume"] = int(row["volume"] or 0)
        bars.append(bar)

    return bars


def simulate_bars(bars, config):
    settings = validate_config(config)

    equity = settings["initial_capital"]
    initial_capital = equity
    risk_pct = settings["risk_pct"] / Decimal("100")
    slip = settings["slippage_rate"]
    commission = settings["commission_rate"]
    target_r = settings["target_r"]

    trades = []
    skipped = []
    unfilled = []
    equity_curve = [{
        "date": bars[0]["trade_date"] if bars else None,
        "equity": float(equity)
    }]

    for index in range(1, len(bars)):
        previous = bars[index - 1]
        signal = bars[index]

        # Signal is known only after the signal day's close.
        if signal["close"] <= previous["high"]:
            continue

        signal_info = {
            "signal_date": signal["trade_date"],
            "symbol": signal["symbol"],
            "isin": signal["isin"],
            "breakout_pct": float(
                (signal["close"] / previous["high"] - 1) * 100
            )
        }

        # No future session is available to execute the entry.
        if index + 1 >= len(bars):
            unfilled.append(dict(
                signal_info,
                reason="no_next_session_data"
            ))
            continue

        entry_bar = bars[index + 1]
        stop_price = signal["low"]
        raw_entry = entry_bar["open"]

        # A gap through the stop means the proposed trade is refused.
        if raw_entry <= stop_price:
            skipped.append(dict(
                signal_info,
                entry_date=entry_bar["trade_date"],
                reason="entry_open_at_or_below_stop"
            ))
            continue

        entry_fill = money(raw_entry * (1 + slip))
        stop_fill = money(stop_price * (1 - slip))

        if entry_fill <= stop_fill:
            skipped.append(dict(
                signal_info,
                entry_date=entry_bar["trade_date"],
                reason="non_positive_risk_distance"
            ))
            continue

        risk_budget = equity * risk_pct

        risk_per_share = (
            entry_fill - stop_fill
            + entry_fill * commission
            + stop_fill * commission
        )

        risk_quantity = int(
            (risk_budget / risk_per_share).to_integral_value(
                rounding=ROUND_FLOOR
            )
        )

        cash_per_share = entry_fill * (1 + commission)
        cash_quantity = int(
            (equity / cash_per_share).to_integral_value(
                rounding=ROUND_FLOOR
            )
        )

        quantity = min(risk_quantity, cash_quantity)

        if quantity < 1:
            skipped.append(dict(
                signal_info,
                entry_date=entry_bar["trade_date"],
                reason="risk_or_capital_too_small"
            ))
            continue

        target_price = money(
            entry_fill + target_r * (entry_fill - stop_fill)
        )

        stop_hit = entry_bar["low"] <= stop_price
        target_hit = entry_bar["high"] >= target_price

        if stop_hit:
            exit_reason = "STOP_LOSS"
            raw_exit = stop_price
        elif target_hit:
            exit_reason = "TARGET"
            raw_exit = target_price
        else:
            exit_reason = "TIME_EXIT"
            raw_exit = entry_bar["close"]

        exit_fill = money(raw_exit * (1 - slip))

        buy_value = quantity * entry_fill
        sell_value = quantity * exit_fill
        buy_fee = money(buy_value * commission)
        sell_fee = money(sell_value * commission)
        fees = buy_fee + sell_fee

        gross_pnl = money(sell_value - buy_value)
        net_pnl = money(gross_pnl - fees)

        equity = money(equity + net_pnl)

        trade = {
            **signal_info,
            "exchange": entry_bar["exchange"],
            "instrument_id": entry_bar["instrument_id"],
            "series": entry_bar["series"],
            "entry_date": entry_bar["trade_date"],
            "exit_date": entry_bar["trade_date"],
            "entry_price": float(entry_fill),
            "stop_price": float(stop_price),
            "target_price": float(target_price),
            "exit_price": float(exit_fill),
            "quantity": quantity,
            "exit_reason": exit_reason,
            "gross_pnl": float(gross_pnl),
            "fees": float(fees),
            "net_pnl": float(net_pnl),
            "equity_after_trade": float(equity)
        }

        trades.append(trade)
        equity_curve.append({
            "date": entry_bar["trade_date"],
            "equity": float(equity)
        })

    net_values = [Decimal(str(t["net_pnl"])) for t in trades]
    winning = [x for x in net_values if x > 0]
    losing = [x for x in net_values if x < 0]

    gross_profit = sum(winning, Decimal("0"))
    gross_loss = abs(sum(losing, Decimal("0")))

    if gross_loss > 0:
        profit_factor = float(gross_profit / gross_loss)
    elif gross_profit > 0:
        profit_factor = None
    else:
        profit_factor = None

    peak = initial_capital
    max_drawdown = Decimal("0")

    for point in equity_curve:
        current = Decimal(str(point["equity"]))
        peak = max(peak, current)

        if peak > 0:
            drawdown = (peak - current) / peak
            max_drawdown = max(max_drawdown, drawdown)

    final_equity = equity
    total_pnl = money(final_equity - initial_capital)

    return {
        "strategy": config["strategy_name"],
        "exchange": bars[0]["exchange"] if bars else None,
        "symbol": bars[0]["symbol"] if bars else None,
        "isin": bars[0]["isin"] if bars else None,
        "instrument_id": bars[0]["instrument_id"] if bars else None,
        "timeframe": "1d",
        "simulation_scope": "single_security_sequential_trades",
        "paper_only": True,
        "live_orders_enabled": False,
        "summary": {
            "bars_available": len(bars),
            "signals_detected": len(trades) + len(skipped) + len(unfilled),
            "completed_trades": len(trades),
            "skipped_entries": len(skipped),
            "unfilled_signals": len(unfilled),
            "wins": len(winning),
            "losses": len(losing),
            "win_rate_pct": (
                round(len(winning) / len(trades) * 100, 2)
                if trades else None
            ),
            "initial_capital": float(initial_capital),
            "final_equity": float(final_equity),
            "gross_pnl": float(sum(
                (Decimal(str(t["gross_pnl"])) for t in trades),
                Decimal("0")
            )),
            "fees": float(sum(
                (Decimal(str(t["fees"])) for t in trades),
                Decimal("0")
            )),
            "net_pnl": float(total_pnl),
            "return_pct": float(total_pnl / initial_capital * 100),
            "profit_factor": profit_factor,
            "max_drawdown_pct": float(max_drawdown * 100)
        },
        "equity_curve": equity_curve,
        "trades": trades,
        "skipped_entries": skipped,
        "unfilled_signals": unfilled,
        "warnings": [
            "Daily-bar backtest only; this is not intraday execution simulation.",
            "Results are for one security, not a multi-stock portfolio.",
            "Same-bar stop and target ambiguity is resolved conservatively using stop first.",
            "Historical results do not establish future profitability.",
            "No broker orders are created or submitted."
        ]
    }


def main():
    parser = argparse.ArgumentParser(
        description="Paper-only daily breakout backtesting engine."
    )

    parser.add_argument("--db", default="historical_market.sqlite3")
    parser.add_argument(
        "--config", default="backtest_strategy.example.json"
    )
    parser.add_argument(
        "--exchange", required=True, choices=("NSE", "BSE")
    )
    parser.add_argument("--symbol")
    parser.add_argument("--instrument-id")
    parser.add_argument("--isin")
    parser.add_argument("--output")

    args = parser.parse_args()

    if not args.symbol and not args.instrument_id:
        parser.error("Provide --symbol or --instrument-id.")

    db_path = safe_path(args.db)
    if not db_path.is_file():
        raise FileNotFoundError("Database not found: " + str(db_path))

    config = load_config(args.config)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row

    try:
        bars = load_security_bars(
            conn,
            args.exchange,
            symbol=args.symbol,
            isin=args.isin,
            instrument_id=args.instrument_id
        )

        result = simulate_bars(bars, config)

    finally:
        conn.close()

    symbol = re.sub(
        r"[^A-Za-z0-9_-]+",
        "_",
        result["symbol"] or args.instrument_id
    )

    output_name = args.output or (
        "backtest_result_" + args.exchange + "_" + symbol + ".json"
    )

    output_path = safe_path(output_name)
    output_path.write_text(
        json.dumps(result, indent=2),
        encoding="utf-8"
    )

    summary = result["summary"]

    print("\nBACKTEST COMPLETED")
    print("Exchange:", result["exchange"])
    print("Symbol:", result["symbol"])
    print("Available daily bars:", summary["bars_available"])
    print("Signals detected:", summary["signals_detected"])
    print("Completed trades:", summary["completed_trades"])
    print("Skipped entries:", summary["skipped_entries"])
    print("Unfilled signals:", summary["unfilled_signals"])
    print("Initial capital:", summary["initial_capital"])
    print("Final equity:", summary["final_equity"])
    print("Net P&L:", summary["net_pnl"])
    print("Win rate:", summary["win_rate_pct"])
    print("Max drawdown %:", summary["max_drawdown_pct"])
    print("Report:", output_path.name)
    print("\nPAPER RESEARCH ONLY. No orders placed.")


if __name__ == "__main__":
    try:
        main()
    except (
        ValueError, FileNotFoundError, sqlite3.Error,
        OSError, json.JSONDecodeError
    ) as exc:
        print("BACKTEST ERROR:", str(exc), file=sys.stderr)
        sys.exit(1)
