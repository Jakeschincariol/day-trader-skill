# Breakout backtest: results and cause analysis

Reproduce (standard library only):

```bash
cd .claude/workflow/backtest
python3 backtest.py run          # reads bars_5min.csv.gz, writes results.json
```

`bars_5min.csv.gz` was built from the saved Alpaca `get_stock_bars` pulls (5Min, iex feed)
with `python3 backtest.py build RAW_DIR FILE...`. 20 symbols, 131,735 bars.

## Setup

- **Rules:** the `paper_loop.py` breakout. Close above the prior 1-hour high, volume at least
  1.5x the prior 12-bar average, stop at the lowest low of the last 3 bars, target at 2R.
- **Limits:** $100 capital, $1 max loss per trade, $2 planned loss per day, 3 trades per day,
  one position at a time, no leverage, no shorts, flat by 15:55 ET, entries 09:45 to 15:30 ET.
- **Fills:** next bar's open, plus 5 bps adverse slippage on every fill.
- **Fees:** SEC 0.0000278 x sale value, FINRA TAF 0.000166 x shares (capped $8.30).
- **In-sample:** 60 sessions, 2026-09-25 to 2026-12-18. The rules were first tested here.
- **Out-of-sample:** 22 sessions, 2026-08-25 to 2026-09-24. Separate, earlier data, not used
  to pick the variants.

## Baseline

| Window | Trades | Net | Win rate | Profit factor | Max drawdown | Slippage | Fees |
|---|---|---|---|---|---|---|---|
| In-sample | 77 | -$2.79 | 36.4% | 0.82 | $4.47 (4.5%) | $5.60 | $0.18 |
| Out-of-sample | 25 | -$4.69 | 12.0% | 0.27 | $4.69 (4.7%) | $2.01 | $0.06 |

## Causes of the negative return (in-sample)

1. **Costs turn a small gross edge negative.** Before costs the strategy made **+$2.99**.
   Slippage cost **$5.60** and fees $0.18. Gross per trade is about $0.04; slippage is about
   $0.07 per trade. The edge breaks even at roughly 2.7 bps of slippage per side, against the
   5 bps assumed. This is the main cause.
2. **Stop exits lose money by design.** 38 stops (49% of trades) lost **-$13.96**. Targets made
   +$5.95 (11 trades) and flat-by-close made +$5.22 (28 trades).
3. **Tight stops do worst.** Stops under 0.3% of price had a 27.6% win rate and lost -$2.02.
   Stops of 0.6% or more made +$0.69.
4. **Weak entry-hour and symbol pockets.** 14:00 entries had 0 of 9 wins. BAC (-$1.59) and
   NFLX (-$2.19) lost the most. INTC (+$2.45) made the most.
5. **Out-of-sample is worse.** Gross before costs was -$2.62 there, so the rule itself had no
   edge in that period. Costs made it worse.

## Predefined variants (one change each, set before the out-of-sample test)

| Variant | In-sample net | In-sample DD | Out-of-sample net | Out-of-sample DD | Out-of-sample trades |
|---|---|---|---|---|---|
| baseline | -$2.79 | $4.47 | -$4.69 | $4.69 | 25 |
| min stop 0.3% of price | -$1.24 | $6.06 | -$1.41 | $1.70 | 10 |
| trend filter (close > 20-bar SMA) | -$1.34 | $3.74 | -$4.83 | $4.83 | 24 |
| time stop after 12 bars | -$2.78 | $3.67 | -$4.54 | $4.54 | 29 |

## Verdict

- No variant is profitable in either window. The best, the 0.3% minimum stop, cuts the loss by more
  than half in both windows, but out-of-sample it rests on 10 trades.
- The 0.3% filter came from the in-sample stop pattern, so its in-sample gain is partly fitted.
  Its out-of-sample result is encouraging but too small to rely on.
- The trend filter improves in-sample and fails out-of-sample, which is the overfitting pattern
  to watch for. It is rejected.
- The time stop changes almost nothing in-sample. It is rejected.
- **Do not change the live rules on these results.** Trading stays halted (emergency stop on). The strategy needs
  more data, or a lower cost basis (cheaper execution), before it can show a positive edge.

## Limitations

- Only 22 out-of-sample sessions and 25 trades. Results are not statistically significant.
- The iex feed reports only part of consolidated volume, so the volume filter is noisy.
- Slippage is a flat 5 bps assumption. Real slippage on $1-risk orders may be larger.
- One position at a time and a $100 budget mean tiny orders, so fees and rounding matter.
- Nothing here places an order. No broker call is made.
