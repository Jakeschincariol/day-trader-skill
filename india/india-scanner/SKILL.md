---
name: india-scanner
description: >-
  Chart Scanner for the Indian stock market (NSE). Scans the Nifty 500, or every EQ-series NSE stock, for 20-day breakouts, bull flags, oversold bounces and opening-range breakouts, and writes india-trader/watchlist.json. Use for Indian or NSE stocks when the user says "scan the Indian market", "scan NSE", "scan Nifty 500", "Indian stocks breaking out", "find setups in India". For US stocks use trader-scanner.
argument-hint: "[universe | daily | orb]"
---

# india-scanner

Lists NSE charts that match a rule. A match is not a reason to buy.

```bash
python "${CLAUDE_SKILL_DIR}/scan.py" universe            # Nifty 500 list from NSE; --all for about 2,450 stocks
python "${CLAUDE_SKILL_DIR}/scan.py" daily               # before 9:15, on completed daily closes
python "${CLAUDE_SKILL_DIR}/scan.py" orb                 # from 9:35, opening-range breakouts so far
python "${CLAUDE_SKILL_DIR}/scan.py" daily --symbols RELIANCE,TCS,INFY
```

1. If `india-trader/universe.txt` is missing, run `universe` first. Refresh it about once a month.
2. Before the open run `daily`; from 9:35 run `orb`. The Nifty 500 takes about 25 to 60 seconds.
3. Say how many charts were scanned and how many failed. Show the top few, most traded first.
4. Next: check the company's news (results, board meetings, orders) with a web search, then `/india-entry SYMBOL`.

Defaults: price at least Rs 50 and, for `daily`, 500,000 shares traded. Series BE and BZ are left out because they cannot be day traded.
A stock locked at its circuit limit may be impossible to exit: check its price band before going further.

## Ground rules

- Run the script with `python` (on Windows `python3` is often only a Store shortcut). `${CLAUDE_SKILL_DIR}` is this skill's folder.
- Data files live in `india-trader/` in the current folder, separate from the US skills' `trader/`. All times are IST.
- Symbols are plain NSE symbols: `RELIANCE`, `M&M`, `BAJAJ-AUTO`. Quote `"M&M"` in a shell. `.NS` is optional.
- Prices are Yahoo's free NSE data: unofficial, and they can lag. Never call them live. The broker's price is what counts.
- Education and tooling, not financial advice. Report what the rule says; never tell the user to buy or predict a price. Most people who day trade lose money.
- This pack has no broker connection and cannot place an order. Never use another connector to place one from here.
- Long intraday trades in NSE cash shares only: no short selling, futures, options or leverage.
