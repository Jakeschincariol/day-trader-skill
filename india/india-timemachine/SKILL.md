---
name: india-timemachine
description: >-
  Time Machine for Indian (NSE) stocks. Replays a planned day trade 10,000 times from the stock's own recent 5-minute bars, and runs the same rule on each past session, to show the odds of target first or stop first. Use for NSE or Indian stocks when the user says "what are the odds", "simulate this trade", "backtest this setup", or after /india-exit. For US stocks use trader-timemachine.
---

# india-timemachine

```bash
python "${CLAUDE_SKILL_DIR}/timemachine.py" run --until 15:10 --write     # india-trader/plan.json
python "${CLAUDE_SKILL_DIR}/timemachine.py" chart --from
```

- Report target first, stop first, neither, the average R after charges, the history line and the verdict, all of them, good or bad.
- Results come from under 60 past sessions. It is a reality check, not a prediction. News, results and circuit limits are not in it.
- Replays end by 15:15 at the latest: from 3 August to 4 December 2026 NSE stopped continuous trading then in F&O stocks, so later bars are missing for those days.
- A trade that is negative after charges is a good one to skip. Say so. Next: `/india-budget`.

## Ground rules

- Run the script with `python` (on Windows `python3` is often only a Store shortcut). `${CLAUDE_SKILL_DIR}` is this skill's folder.
- Data files live in `india-trader/` in the current folder, separate from the US skills' `trader/`. All times are IST.
- Symbols are plain NSE symbols: `RELIANCE`, `M&M`, `BAJAJ-AUTO`. Quote `"M&M"` in a shell. `.NS` is optional.
- Prices are Yahoo's free NSE data: unofficial, and they can lag. Never call them live. The broker's price is what counts.
- Education and tooling, not financial advice. Report what the rule says; never tell the user to buy or predict a price. Most people who day trade lose money.
- This pack has no broker connection and cannot place an order. Never use another connector to place one from here.
- Long intraday trades in NSE cash shares only: no short selling, futures, options or leverage.
