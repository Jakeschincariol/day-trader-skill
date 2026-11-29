# The files the skills pass to each other

Every skill is a standalone folder, so the only thing that ties them together is a handful of JSON
files under `trader/` in your project. This page is the one place that says what is in each file,
which script writes it, which scripts read it, and which fields a reader cannot do without.

Everything here was taken from the code (`grep` the script names below) and the real outputs in
`tests/fixtures`, not from memory. If a script and this page disagree, the script wins and this
page has a bug: tests/test_contracts.py runs the real scripts against these shapes.

| File | Written by | Read by |
| --- | --- | --- |
| `trader/watchlist.json` | `scan.py daily`, `scan.py orb` | `entry.py watchlist`, `news.py`, `scan.py --watchlist` |
| `trader/entry.json` | `entry.py check --write`, `entry.py watch` | `exit.py plan --from` |
| `trader/plan.json` | `exit.py plan --write` | `size.py`, `alerts.py`, `ticket.py flatten`, `news.py`, `exit.py show`, `timemachine.py` |
| `trader/orders.json` | `size.py --write`, `ticket.py flatten` | `check.py`, `ticket.py` |
| `trader/state/risk.json` | `check.py` | `ticket.py` |
| `trader/prices.json` | `alerts.py quote --write`, `alerts.py check --prices-out` | `check.py`, `size.py`, `alerts.py` (merges its own previous quotes) |
| `trader/portfolio.json` | `ticket.py result`, `ticket.py fill` (you may also write it by hand) | `check.py`, `size.py`, `ticket.py`, `alerts.py`, `news.py`, `ptr.py` |
| `trader/state/broker.json` | `ticket.py` (approve, decline, result, fill) | `check.py`, `ticket.py` |
| `trader/timemachine.json` | `timemachine.py run --write` | `timemachine.py chart --from` |
| `trader/config.json` | you | most scripts, see the last section |

The script names are `trader-scanner/scan.py`, `trader-entry/entry.py`, `trader-exit/exit.py`,
`trader-budget/size.py`, `trader-risk/check.py`, `trader-broker/ticket.py`,
`trader-alerts/alerts.py`, `trader-news/news.py`, `trader-pelosi/ptr.py`,
`trader-timemachine/timemachine.py`. `trader-analyst/facts.py` only reads `config.json`.

## Versioning

Every document a script **writes** to a file above has a top-level key `"schema": 1`. It sits at
the top level of the document only: never inside an order, never inside a position, never inside
anything a fingerprint covers. (trader-risk and trader-broker fingerprint only the Alpaca fields of
one order, `ALPACA_FIELDS`, so a document-level key cannot change a fingerprint. A test pins that.)

Every script that **reads** one of these files applies the same rule, from one block of code that
`tools/sync_calendar.py` copies into each script (`tools/schema_block.py` is the master):

| The file has | The reader does |
| --- | --- |
| no `schema` key | treats it as version 1. Files written before this page existed stay valid. |
| `"schema": 1` | reads it. |
| a whole number greater than the reader knows | **refuses**, naming the file, the version found and the version known, and says to update the plugin. It never guesses. |
| anything else (`true`, `0`, `-1`, `"1"`, `1.0`, `null`, a list) | **refuses**, naming the file. |

The message, as `ticket.py` prints it:

```
ticket.py: trader/orders.json is schema 2, but this tool only knows schema 1 (the file was written by a newer day-trader-skill). Update the plugin before using this file; not guessing at a newer format.
```

`config.json` is read leniently: no key is fine, and `"schema": 1` is fine. The same refusals apply
if the key is there and wrong. A script that reads a file, changes it and writes it back (the
portfolio and the broker log) keeps every key it did not touch, including keys it has never heard
of, and writes `"schema": 1` first.

Adding a field is not a version change: readers ignore keys they do not know. The number goes up
only when a field changes meaning or a required field goes away. When that happens, the new
readers keep reading the old number for as long as it is cheap to, and `SCHEMA_VERSION` in
`tools/schema_block.py` is the one line to change.

Files that are not contracts and carry no `schema` key: the alert rules (`trader/alerts.json`),
the per-script state (`trader/state/alerts.json`, `trader/state/news.json`, the pelosi state), the
weights file given to `size.py --targets`, the metrics file of `facts.py`, and saved Yahoo charts.

In the tables, "required by" names the reader that stops with an error without the field. A field
with no "required by" is optional for every reader.

---

## trader/watchlist.json

Written by `scan.py daily` and `scan.py orb` (`--out`, default `trader/watchlist.json`; not with
`--no-write`). Rewritten whole on every scan.

| Field | Type | Notes |
| --- | --- | --- |
| `schema` | int | 1 |
| `created_by` | string | `"trader-scanner"` |
| `created_at` | string | UTC, `2026-10-19T14:15:00Z` |
| `mode` | string | `"daily"` or `"orb"` |
| `as_of` | string or null | `"2026-10-19 10:15 ET"` (orb) or `"2026-10-19 close"` (daily) |
| `universe`, `scanned`, `failed` | int | how many symbols were asked for, charted, and missing |
| `unconfirmed` | int | orb only |
| `or_minutes`, `interval` | int, string | orb only (`15`, `"5m"`) |
| `source` | string | `"yahoo"` |
| `filters` | object | `min_price`, `min_volume` |
| `note` | string | |
| `offline` | string | only when run with `--offline` |
| `hits` | list | required by `entry.py watchlist` (it stops when there are none) |

Hit, orb mode: `symbol` (required by every reader), `setups` (`["orb"]`), `price`, `at`,
`bar_start`, `bar_index`, `or_high`, `or_low`, `pct_over`.
Hit, daily mode: `symbol`, `setups`, `price`, `close_date`, `rsi`, `volume`.
`entry.py watchlist --setup level` also reads an optional `level` per hit. `news.py` reads `symbol`
(or `ticker`) and an optional `name`.

```json
{
  "schema": 1,
  "created_by": "trader-scanner",
  "created_at": "2026-10-19T14:15:00Z",
  "mode": "orb",
  "as_of": "2026-10-19 10:15 ET",
  "universe": 234, "scanned": 231, "failed": 1, "unconfirmed": 0,
  "source": "yahoo", "or_minutes": 15, "interval": "5m",
  "filters": {"min_price": 0.0, "min_volume": 0},
  "note": "A scan is a list of charts that match a rule, not a list of stocks to buy.",
  "hits": [
    {"symbol": "TSLA", "setups": ["orb"], "price": 364.18, "at": "10:15 AM", "bar_start": "10:10",
     "bar_index": 8, "or_high": 362.18, "or_low": 354.47, "pct_over": 0.55}
  ]
}
```

## trader/entry.json

Written by `entry.py check --write [PATH]` and by `entry.py watch` when it triggers (`--out`).
Read by `exit.py plan --from` (default `trader/entry.json`).

| Field | Type | Required by `exit.py` | Notes |
| --- | --- | --- | --- |
| `schema` | int | | 1 |
| `created_by` | string | | `"trader-entry"` |
| `symbol` | string | yes | |
| `status` | string | yes, unless `--entry` is given | `triggered`, `waiting`, `expired` or `no-data`; exit plans only a `triggered` entry |
| `price` | number | yes, unless `--entry` is given | the trigger bar's close, the entry |
| `setup` | string | | `orb` or `level` (default `orb`) |
| `side` | string | | must be `buy` or `long` when present |
| `date` | string | | session date, `YYYY-MM-DD` |
| `time`, `bar_start` | string | | `"10:15 AM"`, `"10:10"` |
| `bar_index` | int | | 5-minute bars after 9:30 |
| `level` | number | | the price that had to be closed above |
| `interval` | string | | `5m` or `1m` (default `5m`) |
| `opening_range` | object or null | | `high`, `low`, `minutes` |
| `source`, `checked_at`, `reason` | string | | |

```json
{
  "schema": 1,
  "created_by": "trader-entry",
  "symbol": "TSLA", "setup": "orb", "side": "buy", "date": "2026-10-19",
  "status": "triggered", "time": "10:15 AM", "bar_start": "10:10", "bar_index": 8,
  "price": 364.18, "level": 362.18, "interval": "5m",
  "opening_range": {"high": 362.18, "low": 354.47, "minutes": 15},
  "source": "yahoo", "checked_at": "2026-10-19T14:15:00Z",
  "reason": "the 10:10 bar closed above the range high"
}
```

## trader/plan.json

Written by `exit.py plan --write [PATH]`. The stop and target are decided before the entry and
everything downstream reads them from here.

| Field | Type | Required by | Notes |
| --- | --- | --- | --- |
| `schema` | int | | 1 |
| `created_by` | string | | `"trader-exit"` |
| `symbol` | string | `size.py`, `alerts.py`, `exit.py show`, `ticket.py flatten` (to match a plan to a symbol) | |
| `side` | string | | `"buy"`; `size.py` refuses anything else |
| `date` | string | `size.py` refuses a plan for another day; `exit.py show` | `YYYY-MM-DD` |
| `entry` | number | `size.py`, `exit.py show` | positive |
| `stop` | number | `size.py`, `alerts.py add --from-plan`, `exit.py show` | positive |
| `target` | number | `size.py`, `alerts.py add --from-plan`, `exit.py show` | positive |
| `risk_per_share`, `reward_risk`, `flat_by` | number, number, string | `exit.py show` | `flat_by` is `HH:MM` New York; `alerts.py` and `ticket.py flatten` use it when present |
| `setup`, `entry_time`, `entry_bar`, `interval` | | `timemachine.py` | `entry_time` like `"10:15 AM"` |
| `opening_range` | object | `timemachine.py` | `high`, `low`, `minutes` |
| `stop_rule`, `stop_label`, `stop_detail` | string | | `size.py` and `alerts.py` print the labels |
| `target_r`, `target_label` | number, string | | |
| `atr`, `atr_bars` | number, int | | only with an `atr:K` stop |
| `created_at`, `note` | string | | |

```json
{
  "schema": 1,
  "created_by": "trader-exit",
  "symbol": "TSLA", "side": "buy", "date": "2026-10-19", "setup": "orb",
  "entry": 364.18, "entry_time": "10:15 AM", "entry_bar": 8, "interval": "5m",
  "opening_range": {"high": 362.18, "low": 354.47, "minutes": 15},
  "stop": 358.32, "stop_rule": "or_mid", "stop_label": "opening-range midpoint",
  "target": 370.04, "target_r": 1.0, "target_label": "1R (one times the risk)",
  "risk_per_share": 5.86, "reward_risk": 1.0, "flat_by": "15:55",
  "stop_detail": "($362.18 + $354.47) / 2 = $358.325, rounded down",
  "created_at": "2026-10-19T14:16:00Z",
  "note": "A stop is a plan, not a guarantee: a gap or a fast market can fill past it."
}
```

`tests/fixtures/trader-budget/plan-tsla.json` is the same plan as an old file without `schema`.

## trader/orders.json

Proposals only; nothing here is placed. Written by `size.py --write [PATH]` (plan mode and weights
mode) and by `ticket.py flatten`, each replacing the whole file. Read by `check.py` and `ticket.py`.
Readers also accept a bare JSON list of orders in place of the document (an old shape); a list has
nowhere to carry `schema` and counts as version 1.

Document:

| Field | Type | Required by | Notes |
| --- | --- | --- | --- |
| `schema` | int | | 1 |
| `orders` | list | `check.py`, `ticket.py` (non-empty) | |
| `created_by` | string | | `"trader-budget"` or `"trader-broker"` |
| `created_at` | string | | UTC |
| `status` | string | | `"proposed"` |
| `paper` | bool | | from the config |
| `note`, `source` | string | | |

Order (one object per order; `schema` never goes in here):

| Field | Required by | Notes |
| --- | --- | --- |
| `symbol`, `side` | `check.py`, `ticket.py` | `side` is `buy` or `sell` |
| `qty` or `notional` | `check.py` | strings of numbers; exactly one |
| `type`, `time_in_force` | `check.py` | default `market`, `day` |
| `limit_price`, `stop_price`, `order_class`, `take_profit_limit_price`, `stop_loss_stop_price`, ... | `check.py` | the Alpaca `place_stock_order` fields. A `bracket` needs both leg prices. |
| `why` | | shown on the ticket |
| `plan` | `check.py` (entry, for the risk math), `ticket.py` (stop, max_loss, entry) | `entry`, `stop`, `target`, `risk_per_share`, `max_loss`, `setup`, `entry_time`, `flat_by` |

The fingerprint of an order is a hash of exactly these Alpaca fields and nothing else:
`symbol side qty notional type time_in_force limit_price stop_price trail_price trail_percent
extended_hours client_order_id order_class take_profit_limit_price stop_loss_stop_price
stop_loss_limit_price advanced_instructions`. `why`, `plan` and the document keys (`schema`
included) are outside it, so adding or bumping them never invalidates a risk check or a recorded yes.

```json
{
  "schema": 1,
  "created_by": "trader-budget",
  "created_at": "2026-10-19T14:15:00Z",
  "status": "proposed",
  "paper": true,
  "note": "Proposals only. Nothing is placed until trader-risk passes each order and you say yes to it in the chat.",
  "source": "trader/plan.json (TSLA orb 2026-10-19)",
  "orders": [
    {"symbol": "TSLA", "side": "buy", "qty": "8", "type": "market", "time_in_force": "day",
     "order_class": "bracket", "take_profit_limit_price": "370.04", "stop_loss_stop_price": "358.32",
     "why": "opening-range breakout on TSLA: 8 shares, bound by your $50 max loss per trade (8 x 5.86 = $46.88 at the stop)",
     "plan": {"entry": 364.18, "stop": 358.32, "target": 370.04, "risk_per_share": 5.86,
              "max_loss": 46.88, "setup": "orb", "entry_time": "10:15 AM", "flat_by": "15:55"}}
  ]
}
```

(`tests/fixtures/trader-risk/orders-tsla.json` is this document as an old file without `schema`.)

## trader/state/risk.json

The verdicts of the last `check.py` run, one per order, keyed by fingerprint. Rewritten whole on
every run (`--out`; not with `--no-write`). Read by `ticket.py`, which will not mark an order READY
without a PASS for its exact fingerprint from today and no older than `risk_max_age_minutes`
(default 15) of the config.

| Field | Type | Required by `ticket.py` | Notes |
| --- | --- | --- | --- |
| `schema` | int | | 1 |
| `date` | string | yes | the New York day checked; must be today |
| `now_new_york` | string | | `2026-10-19 10:15`; used for the age limit |
| `results` | list | yes | one per order, see below |
| `paper`, `pass`, `block`, `cash_after` | | | |
| `warnings` | list | | |
| `today` | object | | `orders_placed`, `entries_placed`, `loss_at_risk`, `day_trades_5d` |
| `prices_as_of` | string | | when `prices.json` had one |
| `checked_at`, `orders_file` | string | | |

Result: `fingerprint` and `verdict` (`PASS` or `BLOCK`) are required by `ticket.py`; `reasons`
(why it blocked) and `warnings` are shown; `kind` (`entry` or `exit`; older files: a buy is an
entry) is copied into the broker log; `index`, `symbol`, `side`, `amount`, `value_usd`,
`entry_ref`, `entry_ref_from`, `stop`, `target`, `risk_per_share`, `max_loss`, `reward_risk`,
`info` are informational.

```json
{
  "schema": 1,
  "date": "2026-10-19",
  "now_new_york": "2026-10-19 10:15",
  "paper": true,
  "results": [
    {"index": 1, "symbol": "TSLA", "side": "buy", "kind": "entry", "amount": "8 shares",
     "value_usd": 2913.44, "entry_ref": 364.18, "entry_ref_from": "plan", "stop": 358.32,
     "target": 370.04, "risk_per_share": 5.86, "max_loss": 46.88, "reward_risk": 1.0,
     "fingerprint": "c38dc9bf3e621b26", "verdict": "PASS", "reasons": [], "warnings": [],
     "info": ["max loss $46.88 (limit $50), reward:risk 1.00 (min 1)"]}
  ],
  "pass": 1, "block": 0, "warnings": [], "cash_after": 2086.56,
  "today": {"orders_placed": 0, "entries_placed": 0, "loss_at_risk": 0.0, "day_trades_5d": null},
  "checked_at": "2026-10-19T14:15:03Z",
  "orders_file": "trader/orders.json"
}
```

## trader/prices.json

Delayed quotes. Written by `alerts.py quote --write [PATH]` and `alerts.py check --prices-out`;
each write merges into the symbols already there (the old file is read, so a file with a newer
`schema` is refused instead of overwritten). Read by `check.py` and `size.py`. A bare
`{"TSLA": 366.4}` map is also accepted by both (an old shape; `schema` is ignored there).

| Field | Type | Required by | Notes |
| --- | --- | --- | --- |
| `schema` | int | | 1 |
| `prices` | object | `check.py`, `size.py` | `{SYMBOL: last price}` |
| `as_of` | string | | UTC; the price time when a symbol has no `detail` |
| `detail` | object | | per symbol: `time` (the quote's own time), `fetched` (when it was read), `prev_close`, `source`. A price older than 15 minutes is not used to size or to check. |
| `source`, `note` | string | | |

```json
{
  "schema": 1,
  "as_of": "2026-10-13T20:00:01Z",
  "source": "yahoo",
  "note": "Delayed quotes for alerts and sizing checks. Your broker's price is the one that fills. detail.fetched is when each price was read.",
  "prices": {"AAPL": 341.27},
  "detail": {"AAPL": {"prev_close": 340.97, "time": "2026-10-13T20:00:01Z", "source": "yahoo",
                      "fetched": "2026-10-13T20:00:01Z"}}
}
```

## trader/portfolio.json

Your account: cash and what you hold. You can write it by hand; `ticket.py result --filled-qty
--filled-price` and `ticket.py fill` update it, creating it from the config `budget` when it does
not exist. Keys you add (a `name` on a position, a note) are kept.

| Field | Type | Required by | Notes |
| --- | --- | --- | --- |
| `schema` | int | | 1 |
| `cash` | number | `check.py` (when the file exists) | |
| `positions` | list | | each: `ticker` (or `symbol`), `shares` (or `qty`), optional `name`, `lots` |
| `positions[].lots` | list | | `id`, `date`, `shares`, `cost` (total dollars); `ticket.py` relieves the oldest first on a sell; `check.py` values a position without a price at its lots' cost |

```json
{
  "schema": 1,
  "cash": 2086.56,
  "positions": [
    {"ticker": "TSLA", "shares": 8.0,
     "lots": [{"id": "TSLA-1", "date": "2026-10-19", "shares": 8.0, "cost": 2913.44}]}
  ]
}
```

## trader/state/broker.json

An append-only log of your decisions, written by `ticket.py` (never by a skill that places orders;
placing is Claude's own `place_stock_order` call after your yes). `check.py` reads it to count
today's orders, trades and day trades; `ticket.py` reads it to know an order was already answered.

| Field | Type | Required by | Notes |
| --- | --- | --- | --- |
| `schema` | int | | 1 |
| `orders` | list | `check.py`, `ticket.py` | records, oldest first |

Record: `at` (New York time with offset), `date`, `status` (`approved`, `declined`, `placed`,
`denied`, `failed`, or `filled` for a fill log line), `symbol`, `side`, and `fingerprint` (required
by `ticket.py` to match a record to an order; fills have none). Optional: `index`, `qty`, `kind`
(`entry` or `exit`; `check.py` uses it, older records: a buy is an entry), `max_loss`, `stop`,
`plain`, `reply`, `paper`, `broker`, `broker_order_id`, `note`, `price` (fills).

```json
{
  "schema": 1,
  "orders": [
    {"at": "2026-10-19T10:16:00-04:00", "date": "2026-10-19", "status": "filled", "symbol": "TSLA",
     "side": "buy", "qty": "8", "price": 364.18, "plain": "BUY 8 TSLA at 364.18"}
  ]
}
```

## trader/timemachine.json

Written by `timemachine.py run --write [PATH]`, read back by `timemachine.py chart --from`.
It carries `"schema": 1` as its first key, and `timemachine.py` refuses a newer one in the plan, the
config and a result file, like every other reader.

Top level: `schema`, `created_by`, `created_at`, `source`, `data` (`symbol`, `interval`, `range`,
`last_bar`, `dropped`, `short_sessions_left_out`), `plan` (the plan it replayed), `mc` (the
simulation), `history` (the replay of past sessions), `verdict`, `verdict_notes`, `inconclusive`
(true when the sampling interval covers break-even), `warnings`, `note`.

- `mc`: the odds (`p_target`, `p_stop`, `p_neither`, `p_green`, `avg_R`), the price at `until`
  (`median_close`, `p5_close`, `p95_close`), the bands and sample paths for the chart, the method
  used (`method`, `block`, `window`), costs (`cost_bps`, `cost_r`), gap and both-touched rates
  (`p_stop_gap`, `p_both_touched`, `avg_stop_R`), the pool (`pool_sessions` is the sessions actually
  used, `full_sessions` all of them, `pool`, `keep_outliers`, `outliers_left_out`, `pool_notes`), and
  the sampling error: `n_sessions`, `n_effective` (the sessions behind the replays that hit a side,
  the n of the interval), `target_share`, `target_share_ci95` (a 95 % Wilson interval,
  never n = the replay count) and `break_even_share`.
- `history`: the plan's own rule replayed on every full past session: `entry_window`, `sessions`,
  `triggered`, `target`, `stop`, `close`, `green`, `avg_R`, `rule`, `trades`, plus
  `target_share` and `target_share_ci95`.

Nothing else in the plugin reads this file.

## trader/config.json

Your rules. Optional everywhere: a missing file means the defaults below. Read by many scripts, each
taking only the keys it needs; a script ignores keys it does not know. `schema` is optional
(see Versioning). `trader-budget/config.example.json` is the full starting file.

| Key | Default | Read by |
| --- | --- | --- |
| `budget` | none | `size.py`, `check.py`, `ticket.py` (to start `portfolio.json`) |
| `cash_buffer_pct` | 10 | `size.py`, `check.py` |
| `max_position_pct` | 75 | `size.py`, `check.py` |
| `max_order_usd`, `min_order_usd` | 4000, 5 | `size.py`, `check.py` |
| `max_loss_per_trade_usd` | 50 | `size.py`, `check.py` |
| `max_daily_loss_usd` | 150 | `check.py` |
| `max_trades_per_day`, `max_orders_per_day` | 3, 10 | `check.py` |
| `min_reward_risk` | 1.0 | `exit.py` (a warning), `size.py`, `check.py` |
| `require_stop` | true | `check.py` |
| `no_entries_before`, `no_entries_after` | `"09:45"`, `"15:30"` | `entry.py`, `check.py`; `scan.py orb` (`no_entries_after`, as the `--until` default) |
| `flat_by` | `"15:55"` | `exit.py`, `size.py`, `alerts.py`, `ticket.py flatten` |
| `fractional` | false | `size.py` |
| `broker` | `"alpaca"` | `ticket.py`, `size.py` |
| `paper` | true | `size.py` (stamped on `orders.json`), `check.py`, `ticket.py` |
| `blocked` | `[]` | `size.py`, `check.py` |
| `allow_options`, `allow_margin`, `allow_short`, `pdt_guard` | false | `check.py` |
| `risk_max_age_minutes` | 15 | `ticket.py` |
| `cost_bps` | 0 | `timemachine.py` (cost per side, in basis points of the price) |
| `sec_user_agent` | none | `facts.py`, `news.py` (`"Your Name you@example.com"`; SEC requires a real contact) |

`flat_by` in a plan wins over the config's when both exist.
