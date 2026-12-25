---
name: india-exit
description: >-
  Exit Planner for Indian (NSE) stocks. Sets the stop-loss, the target and the square-off time before entry, rounded to NSE price steps, and writes india-trader/plan.json. Use for NSE or Indian stocks when the user says "set my stop and target", "where's my stop loss", "plan the exit", or after /india-entry triggers. For US stocks use trader-exit.
---

# india-exit

```bash
python "${CLAUDE_SKILL_DIR}/exit.py" plan --write                             # from india-trader/entry.json
python "${CLAUDE_SKILL_DIR}/exit.py" plan --stop or-low --target 1.5R --write
python "${CLAUDE_SKILL_DIR}/exit.py" plan --symbol RELIANCE --entry 1228.80 --stop pct:0.8 --write
```

- Stops: `or-mid` (default), `or-low`, `price:X`, `pct:X`, `atr:K`. Targets: `2R` (default), `1R`, `price:X`.
- The stop rounds down to a price NSE accepts. NSE resets steps monthly, so near Rs 250, 1,000, 5,000, 10,000 or 20,000 check the step in the broker's app.
- `flat_by` is 15:10, meant to be ahead of brokers' automatic square-off. Cut-offs differ and changed with NSE's closing auction: tell the user to check their broker's time.
- Never move a stop further away. Next: `/india-timemachine`.

## Ground rules

- Run the script with `python` (on Windows `python3` is often only a Store shortcut). `${CLAUDE_SKILL_DIR}` is this skill's folder.
- Data files live in `india-trader/` in the current folder, separate from the US skills' `trader/`. All times are IST.
- Symbols are plain NSE symbols: `RELIANCE`, `M&M`, `BAJAJ-AUTO`. Quote `"M&M"` in a shell. `.NS` is optional.
- Prices are Yahoo's free NSE data: unofficial, and they can lag. Never call them live. The broker's price is what counts.
- Education and tooling, not financial advice. Report what the rule says; never tell the user to buy or predict a price. Most people who day trade lose money.
- This pack has no broker connection and cannot place an order. Never use another connector to place one from here.
- Long intraday trades in NSE cash shares only: no short selling, futures, options or leverage.
