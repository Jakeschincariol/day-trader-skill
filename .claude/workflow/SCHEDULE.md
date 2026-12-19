# Paper scan schedule (audit record)

- Trigger: hourly at :20, 10:20 to 15:20 New York time, Mon-Fri (`CRON_TZ=America/New_York 20 10-15 * * 1-5`).
- Entry window: 09:45 to 15:30 (from trader/config.json `no_entries_before` / `no_entries_after`). The scanner enforces it.
- Why the old schedule was wrong: it fired at :30 and started at 09:30, before the 09:45 entry window, and the 15:30 fire fell on the cutoff.
- Fetch: 4 batches of 5 symbols, each with an explicit `start` (now minus 150 minutes), `end` omitted, `limit` 1000.
  The `minutes` parameter was ignored by the tool, so each symbol returned about 3 days of bars and the 1000-bar limit cut off most symbols.
- Completeness: a batch with a non-null `next_page_token` is rejected. Bars older than 15 minutes are rejected as stale. Coverage is reported as usable out of 20.
- Limits and approvals are unchanged: orders are only proposed; trader-risk checks them; you approve each one.

## Coordinated trader pipeline (all 11 skills)

Entry point: `.claude/workflow/pipeline/pipeline.py`. It runs each original skill script
unchanged, in stage order. It has no order-placing code; `trader/state/HALT` is reported in
every summary, and analysis still runs while halted.

| Phase | When (New York time) | Stages |
|---|---|---|
| premarket | 08:00 weekdays | news, analyst, pelosi (need live Yahoo/SEC/House feeds; skipped where unreachable) |
| open_scan | hourly 10:20 to 15:20 weekdays | scan, entry, exit, timemachine, budget, risk, broker, alerts |
| eod | 16:15 weekdays | summary |

Commands:

```bash
python3 .claude/workflow/pipeline/pipeline.py run --day 2026-12-11 --now 10:15 --raw FILE...
python3 .claude/workflow/pipeline/pipeline.py run --phase premarket --day 2026-12-11 --now 08:00
```

- `--raw` takes the saved Alpaca bar files from the day's `get_stock_bars` calls. `--bars` takes the backtest CSV.
- Charts are cut at `--now`, so no script sees prices after the as-of time.
- Results are cached under `trader/cache/stages`, keyed on the script, its arguments and its input contents. An unchanged rerun reuses them.
- Each run writes `trader/state/pipeline/<day>-<HHMM>.json` and appends to `trader/state/pipeline/log.jsonl`.
- Approval: the broker stage writes a ticket to `trader/state/ticket-<day>-<HHMM>.txt` that waits for your yes. Standing authorization stays in `paper_exec.py` and is not called from the pipeline.
- The scheduled task still runs `scan_prompt.md`. Switching it to the pipeline is a separate change that needs your approval.
