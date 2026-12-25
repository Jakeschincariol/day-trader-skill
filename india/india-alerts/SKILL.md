---
name: india-alerts
description: >-
  Price Alerts and market clock for the Indian stock market (NSE). Gets NSE quotes in rupees, says if the NSE is open and when it next opens, and rings when a price, stop, target or square-off time hits. Use for NSE or Indian stocks when the user says "is the Indian market open", "price of RELIANCE", "alert me if TCS hits", "watch my stop". For US stocks use trader-alerts.
---

# india-alerts

```bash
python "${CLAUDE_SKILL_DIR}/alerts.py" clock
python "${CLAUDE_SKILL_DIR}/alerts.py" quote RELIANCE TCS --write
python "${CLAUDE_SKILL_DIR}/alerts.py" add --from-plan                       # stop, target and flat-by
python "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol RELIANCE --above 1250
python "${CLAUDE_SKILL_DIR}/alerts.py" check                                  # exit 0 = something rang
```

- Alerts only ring when `check` runs. While a paper trade is open, run it every few minutes (for example with `/loop 5m`), and tell the user it stops when this session does.
- A price can pass a level between checks. This never replaces a stop-loss order at a broker.
- NSE hours: 9:15 to 15:30, then a closing auction from 15:30 to 15:40 for F&O stocks. Holidays come from NSE's circulars for 2026 and 2027. NSE can add a closure (such as an election) or a special session: this list will not know.
- Rings once each. `reset ID` re-arms one.

## Ground rules

- Run the script with `python` (on Windows `python3` is often only a Store shortcut). `${CLAUDE_SKILL_DIR}` is this skill's folder.
- Data files live in `india-trader/` in the current folder, separate from the US skills' `trader/`. All times are IST.
- Symbols are plain NSE symbols: `RELIANCE`, `M&M`, `BAJAJ-AUTO`. Quote `"M&M"` in a shell. `.NS` is optional.
- Prices are Yahoo's free NSE data: unofficial, and they can lag. Never call them live. The broker's price is what counts.
- Education and tooling, not financial advice. Report what the rule says; never tell the user to buy or predict a price. Most people who day trade lose money.
- This pack has no broker connection and cannot place an order. Never use another connector to place one from here.
- Long intraday trades in NSE cash shares only: no short selling, futures, options or leverage.
