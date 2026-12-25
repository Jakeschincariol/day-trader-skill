---
name: india-budget
description: >-
  Budget Manager for Indian (NSE) day trades, in rupees. Works out how many shares fit the user's budget and maximum loss per trade, with brokerage, STT, stamp duty, exchange fees and GST included, and writes a paper order to india-trader/orders.json. Use for NSE or Indian stocks when the user says "how many shares", "size this trade", "set my rules" in rupees, or after /india-exit. For US stocks use trader-budget.
---

# india-budget

```bash
python "${CLAUDE_SKILL_DIR}/size.py" --write
python "${CLAUDE_SKILL_DIR}/size.py" --limit --write        # a limit order at the plan's entry
```

1. If `india-trader/config.json` is missing, ask the user for their practice budget and maximum loss per trade in rupees. Copy `config.example.json` from this folder and set `budget`, `max_loss_per_trade_inr` and `max_daily_loss_inr`. Do not choose the amounts for them.
2. Refresh the price: `/india-alerts` `quote SYMBOL --write`. A price under 15 minutes old that is above the plan's entry is used for sizing.
3. Report the shares, which limit decided it, the loss at the stop with charges, and the reward:risk after charges. A refusal is final: do not loosen a limit to make a trade fit.

Charges default to Zerodha's published intraday rates, read on 25 December 2026: 0.03% brokerage capped at Rs 20 an order, 0.025% STT on the sell side, 0.00307% NSE fee, 0.003% stamp duty on the buy side, SEBI fee and 18% GST. For another broker set `"charges"` in the config, for example `{"brokerage_pct": 0.05, "brokerage_cap": 20}`.
Next: `/india-risk`.

## Ground rules

- Run the script with `python` (on Windows `python3` is often only a Store shortcut). `${CLAUDE_SKILL_DIR}` is this skill's folder.
- Data files live in `india-trader/` in the current folder, separate from the US skills' `trader/`. All times are IST.
- Symbols are plain NSE symbols: `RELIANCE`, `M&M`, `BAJAJ-AUTO`. Quote `"M&M"` in a shell. `.NS` is optional.
- Prices are Yahoo's free NSE data: unofficial, and they can lag. Never call them live. The broker's price is what counts.
- Education and tooling, not financial advice. Report what the rule says; never tell the user to buy or predict a price. Most people who day trade lose money.
- This pack has no broker connection and cannot place an order. Never use another connector to place one from here.
- Long intraday trades in NSE cash shares only: no short selling, futures, options or leverage.
