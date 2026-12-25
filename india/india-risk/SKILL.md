---
name: india-risk
description: >-
  Risk Manager and paper-trade log for Indian (NSE) day trades. Gives PASS or BLOCK for an order against the user's limits (stop, loss per trade, daily loss, trades per day, market hours, NSE holidays), and logs paper buys and sells with charges and net result. Use for NSE or Indian stocks when the user says "risk check", "can I take this trade", "log this paper trade", "I sold", "how are my paper trades doing". For US stocks use trader-risk.
---

# india-risk

```bash
python "${CLAUDE_SKILL_DIR}/check.py"                                            # PASS or BLOCK, with reasons
python "${CLAUDE_SKILL_DIR}/paper.py" buy --index 1 --price 1228.80              # after a PASS under 15 minutes old
python "${CLAUDE_SKILL_DIR}/paper.py" sell --symbol RELIANCE --price 1240.50
python "${CLAUDE_SKILL_DIR}/paper.py" log
```

- Run `check.py` for every trade. Give every reason for a BLOCK. Never edit the config, the clock or the orders file to turn a BLOCK into a PASS.
- A PASS means the trade fits the user's own rules. It is not a recommendation.
- Log a paper buy only when the user says they are taking the paper trade, then run `/india-alerts` `add --from-plan`.
- When a stop, target or the flat-by time hits, log the sell at the price the user gives, or the latest quote if they agree.
- The daily loss and trade-count limits only see trades logged with `paper.py`, so log every one.

## Ground rules

- Run the script with `python` (on Windows `python3` is often only a Store shortcut). `${CLAUDE_SKILL_DIR}` is this skill's folder.
- Data files live in `india-trader/` in the current folder, separate from the US skills' `trader/`. All times are IST.
- Symbols are plain NSE symbols: `RELIANCE`, `M&M`, `BAJAJ-AUTO`. Quote `"M&M"` in a shell. `.NS` is optional.
- Prices are Yahoo's free NSE data: unofficial, and they can lag. Never call them live. The broker's price is what counts.
- Education and tooling, not financial advice. Report what the rule says; never tell the user to buy or predict a price. Most people who day trade lose money.
- This pack has no broker connection and cannot place an order. Never use another connector to place one from here.
- Long intraday trades in NSE cash shares only: no short selling, futures, options or leverage.
