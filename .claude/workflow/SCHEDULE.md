# Paper scan schedule (audit record)

- Trigger: hourly at :20, 10:20 to 15:20 New York time, Mon-Fri (`CRON_TZ=America/New_York 20 10-15 * * 1-5`).
- Entry window: 09:45 to 15:30 (from trader/config.json `no_entries_before` / `no_entries_after`). The scanner enforces it.
- Why the old schedule was wrong: it fired at :30 and started at 09:30, before the 09:45 entry window, and the 15:30 fire fell on the cutoff.
- Fetch: 4 batches of 5 symbols, each with an explicit `start` (now minus 150 minutes), `end` omitted, `limit` 1000.
  The `minutes` parameter was ignored by the tool, so each symbol returned about 3 days of bars and the 1000-bar limit cut off most symbols.
- Completeness: a batch with a non-null `next_page_token` is rejected. Bars older than 15 minutes are rejected as stale. Coverage is reported as usable out of 20.
- Limits and approvals are unchanged: orders are only proposed; trader-risk checks them; you approve each one.
