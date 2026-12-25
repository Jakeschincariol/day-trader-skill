---
name: india-entry
description: >-
  Entry Timer for Indian (NSE) stocks. Watches one stock bar by bar and says when it closes above its opening range or a level, or that it is waiting or expired. Writes india-trader/entry.json. Use for NSE or Indian stocks when the user says "watch RELIANCE", "tell me when to get in", "has TCS broken out", "opening range breakout" on an Indian stock. For US stocks use trader-entry.
argument-hint: "SYMBOL"
---

# india-entry

```bash
python "${CLAUDE_SKILL_DIR}/entry.py" check RELIANCE --write
python "${CLAUDE_SKILL_DIR}/entry.py" check RELIANCE --setup level --level 1250 --write
python "${CLAUDE_SKILL_DIR}/entry.py" watch RELIANCE              # run in the background; stops on a trigger or expiry
python "${CLAUDE_SKILL_DIR}/entry.py" watchlist                   # every hit from the scanner
```

- The opening range is 9:15 to 9:30. A trigger is a completed 5-minute bar that CLOSES above its high. A wick does not count.
- New entries count from 9:30 to 14:45 (`no_entries_before`, `no_entries_after` in the config).
- Say the status and the numbers as printed. If the trigger is more than a bar old, say a late entry is a different trade.
- On a trigger, go to `/india-exit` before anything else.

## Ground rules

- Run the script with `python` (on Windows `python3` is often only a Store shortcut). `${CLAUDE_SKILL_DIR}` is this skill's folder.
- Data files live in `india-trader/` in the current folder, separate from the US skills' `trader/`. All times are IST.
- Symbols are plain NSE symbols: `RELIANCE`, `M&M`, `BAJAJ-AUTO`. Quote `"M&M"` in a shell. `.NS` is optional.
- Prices are Yahoo's free NSE data: unofficial, and they can lag. Never call them live. The broker's price is what counts.
- Education and tooling, not financial advice. Report what the rule says; never tell the user to buy or predict a price. Most people who day trade lose money.
- This pack has no broker connection and cannot place an order. Never use another connector to place one from here.
- Long intraday trades in NSE cash shares only: no short selling, futures, options or leverage.
