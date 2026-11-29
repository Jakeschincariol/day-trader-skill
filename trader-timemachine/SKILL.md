---
name: trader-timemachine
description: >-
  Time Machine. Replays every possible outcome of a trade before you risk a
  dollar: 10,000 simulated sessions plus every past time the setup fired.
  Takes the plan from trader-exit (entry, stop, target), rebuilds the rest of
  the day 10,000 times from the stock's own 5-minute bars over the last 60
  days, and re-runs the same rule on every past session. Prints the odds of
  target first, stop first, or neither by the close, where the price sits at
  the close, the average R, the history, and one honest verdict, then hands
  off to /trader-budget. Use when the user says "run the time machine",
  "replay this trade", "what are the odds", "simulate this trade", "monte
  carlo", "backtest this setup", "how often does this hit the target", "is
  this a coin flip", or after /trader-exit writes a plan, before
  /trader-budget.
argument-hint: "[path to plan.json, or TICKER]"
---

# trader-timemachine

The Time Machine sits between the plan and the money. trader-exit has set
the entry, the stop and the target. Before anything is sized or sent, this
skill asks one question: if today plays out like the stock's own last 60
days, how often does this plan hit the target first, the stop first, or
neither? It answers with 10,000 replays and with the real record of the same
rule on every past session. It is a simulation built from the stock's own
recent bars, not a prediction. Day trading loses most people money, and a
good-looking replay does not change that.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run                    # trader/plan.json, 10,000 replays, seed 19
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --write            # also save trader/timemachine.json
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --until 16:00      # run to the close instead of the plan's flat_by
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --json
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --symbol TSLA --date 2026-10-19 \
    --entry 364.18 --stop 358.32 --target 370.04 --entry-time "10:15 AM"
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" chart --from           # ASCII fan chart of the saved run
```

Other flags: `--replays N`, `--seed N` (default 19), `--window N` (default 2
bars), `--method block|bar|day` (default block), `--block N` (default 6),
`--pool triggered|all` (default triggered), `--keep-outliers`, `--cost-bps B` (per side; default `cost_bps` in the config, else 0),
`--config FILE` (default `trader/config.json`, optional), `--offline FILE`
(a saved Yahoo chart JSON, `.json` or `.json.gz`), `--now "2026-10-19 10:15"`
(New York time) to pin the clock.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/plan.json` | the plan from trader-exit: symbol, date, entry, entry_time / entry_bar, stop, stop_rule (and atr, stop_label for an atr stop), target, target_r, opening range, flat_by, and min_volume_x if it has one |
| `trader/config.json` | optional: `no_entries_before` (09:45), `no_entries_after` (15:30), as trader-entry reads them, and `cost_bps` |
| Yahoo chart API | one request: 60 days of 5-minute bars (`range=60d&interval=5m`), free and unofficial, can lag |
| `trader/timemachine.json` | with `--write`: `{plan, mc, history}` plus the verdict. `mc` holds the odds, percentiles, the fan-chart bands, 160 sample paths and a 24-bin histogram of the close |

## How it works

1. **The pool.** It keeps only FULL sessions before the plan's date: all 78
   five-minute bars, 9:30 to 4:00 New York time. Half days, gaps and today
   are left out. Every bar becomes four ratios to the bar before it:
   open, high, low and close over the previous close. Two filters follow,
   each skipped with a printed note when it would leave fewer than 20
   sessions. **Outliers**: a session whose largest bar range up to the entry
   bar is over 3 times the median of every session's largest range up to that
   bar (an earnings or news proxy; nothing after the entry decides it)
   is left out; `--keep-outliers` keeps it. **`--pool triggered`** (the
   default): only the past sessions where the plan's own entry rule fired by
   the plan's entry bar, so the replays come from days that looked like
   today at the entry. `--pool all` keeps every session. The history (4)
   always runs on every full session.
2. **One replay.** Start at the entry price and walk the rest of the day,
   scaling each past bar to the current price. `--method` picks how:
   - **block** (the default): the day comes in runs of 6 bars (30 minutes,
     `--block N`). Each run is a real stretch of one random past session,
     at the same time of day (plus or minus 2 bars, reflected at the edges
     of the day), and the runs chain on from the last close. Each run keeps
     that day's trend, volatility and fat tails, and 10,000 replays are
     still 10,000 different paths.
   - **bar**: the original reel method. Every bar comes from a different
     random past day, so a day's character averages away and the spread is
     too calm. `--method bar --pool all --keep-outliers --until 16:00`
     gives the reel's numbers exactly.
   - **day**: one whole past session from the entry on. Fully real, but
     10,000 replays of N sessions can only have N different outcomes.
   Bar by bar, it checks the stop first, then the target. A bar that touches
   both counts as the stop.
3. **10,000 replays** give four odds. Target first. Stop first. Neither,
   which means the trade was still open at `--until` (default: the plan's
   flat_by, moved up with a 1:00 PM early close as trader-exit does; with no
   flat_by, 4:00 PM, the close, or 1:00 PM on an NYSE early-close day). Green, which means target
   first or above the entry at `--until`.
   R is +1 at a 1R target, -1 at the stop, and otherwise the distance from
   the entry at `--until` divided by the risk. A bar that opens through the
   stop fills at its open, so that loss is worse than -1R, and the report
   says how often that happened. It also says how often one bar touched both
   the stop and the target (counted as the stop).
   **Costs.** `--cost-bps B` takes B basis points a side (commission plus
   slippage) off every replay's R and every history trade's R, and moves
   break-even up to match. The default is 0, and the report then says
   plainly that costs were not modeled: the entry fills at the trigger bar's
   exact close, with no commission and no slippage.
4. **The history.** The plan's own rule (the same opening range, stop rule
   and target R) runs again on every one of those past sessions. That is
   what really happened, not a simulation. The entry follows trader-entry's
   own rules: no entries before `no_entries_before` or after
   `no_entries_after` (09:45 and 15:30 by default, the cutoff moved up on an
   early close), `min_volume_x` when the plan carries it, and a bar closing
   at the end of the replay is never an entry. An ATR stop is recomputed on
   each past session from its own bars up to its entry bar, the way
   trader-exit computes it; a fixed-price stop becomes the same percent
   from the entry.
5. **The verdict** is one line from the numbers. It looks only at the
   replays that hit one side, and asks how often the target came first. A
   bigger target needs to win less often to break even: 1 in (1 + R). That
   is 50 % at 1R, 33 % at 2R, 25 % at 3R. Less than 5 points from break-even:
   "Close to a coin flip" at 1R, "Close to break-even" at any other R. 5 to
   15 points: "Leans toward the target" or "Leans toward the stop". 15 or
   more: "Strongly toward" one of them. So a 2R plan with target first
   24.1 % and stop first 50.5 % is close to break-even (it needs 33 % of
   the 74.6 % that hit a side, and got 32 %), not a loser.
   **But first the sampling error.** 10,000 replays built from 59 past
   days are still only 59 days of evidence. The tool puts a 95 % Wilson
   interval on the target's share. The share is measured over the replays
   that hit a side, so n = the past sessions behind those replays (the
   pool's sessions times the share of replays that hit a side), never the
   10,000 replays and never every session when most replays hit neither.
   When that interval covers break-even, the verdict reads, word for word,
   "Inconclusive: the past sessions cannot tell this apart from
   break-even." followed by the share, n and the interval, and the lean wording above moves to the next line as
   "For information only: ...". Expect most real plans to read
   inconclusive: 20 to 60 past sessions can rarely tell a few points of
   edge from none. The history line carries its own interval (n = its
   target plus stop trades).
6. **Below the verdict**, when it applies: a line when more than 40 % of the
   replays hit neither (the price at `--until` decides those), and the
   average R when its sign goes against the lean. Those can only point the
   other way because of the replays that hit neither.

**The seed.** The draws come from Python's `random.Random(seed)`, seed 19 by
default. Same plan, same data, same seed: the same numbers, on any machine.
Say the seed with every result so the user can repeat it.

**5-minute bars only.** Yahoo keeps 60 days of 5-min bars but only about 7
days of 1-min bars, too few sessions for a fair pool. It refuses, in one
plain line, when there are fewer than 20 full sessions, when the entry bar is
not in the data (wrong date, not closed yet, a future day), or when the plan
does not make sense (a stop above a buy's entry, an entry off the 5-minute
grid). A live in-progress bar is never used.

## Steps

1. Make sure `trader/plan.json` is today's plan from `/trader-exit`. If there
   is none, run that first, or pass the plan as flags.
2. Run `timemachine.py run --write`. The replays end at the plan's flat-by
   time, so "neither" means still open at the time you would get out. Pass
   `--until` only when the user wants another end time.
3. Tell the user, in this order: the four odds, the median and the 5 to 95
   range of the price at the close, the average R, the costs line (say
   plainly when costs were not modeled), how many past sessions the pool
   holds, the history line, then the verdict line and any line under it
   exactly as printed. Say the seed and the method.
4. If the verdict is inconclusive, a coin flip or close to break-even, say so
   plainly. Do not dress it up. An inconclusive verdict means the data cannot
   tell this plan from break-even: never present the "For information only"
   lean as the answer. If the history and the replays disagree, say that too.
5. Say once that this is built from the last 60 days and is not a prediction.
   Earnings, news and halts can do things those 60 days never did. Check
   `/trader-news` for the stock before going on.
6. If the user still wants the trade, hand off to `/trader-budget` to size it.

## Example: the reel

TSLA, Monday 2026-10-19. The 15-minute opening range is 354.47 to 362.18.
The 10:10 bar closes above it: entry 364.18 at 10:15 AM (bar 8), stop 358.32
(the range midpoint, rounded down), target 370.04 (1R, risk 5.86 a share).

The default run on that plan (flat by 3:55 PM), abridged:

```
10,000 replays of the rest of the session, 10:15 AM to 3:55 PM (68 five-minute bars), seed 19.
Method block: each replay chains runs of 6 bars, each run a real stretch of one random past session of TSLA at the same time of day (+-2 bars, reflected at the edges), from 24 full sessions (2026-07-30 to 2026-10-09).
Pool: the 24 of 59 full sessions where the plan's own rule triggered by 10:15 AM.
Left out 1 outlier session(s), largest bar range over 3x the median (an earnings or news proxy, --keep-outliers to keep them): 2026-09-25.
  target first   28.2 %
  stop first     22.7 %
  neither        49.1 %   still open at 3:55 PM
  green          52.1 %   target first, or above the entry at 3:55 PM
  Price at 3:55 PM: median 364.34, 90 % of replays between 356.05 and 372.44.
  Average R: +0.045
  Costs: not modeled (--cost-bps 0): no commission, no slippage, the entry at the trigger bar's exact close.
  Target's share of the replays that hit one side: 55.4 %, 95 % interval 29.8 % to 78.5 % over about 12 past sessions' worth of replays that hit a side (break-even 50.0 %).
History: ... on each of the 59 real full sessions fired 33 times: 13 target, 15 stop, 5 neither. Average R -0.070. Target share 46.4 % of 28, 95 % interval 29.5 % to 64.2 %.
Inconclusive: the past sessions cannot tell this apart from break-even. The target came first in 55.4 % of the replays that hit one side; about 12 past sessions of such replays give a 95 % interval of 29.8 % to 78.5 %, and break-even is 50.0 %.
For information only: Leans toward the target: target first 28.2 % vs stop first 22.7 %.
49.1 % of the replays hit neither by 3:55 PM; the price at 3:55 PM decides those.
```

At 1R the target has to come first in half of the replays that hit one
side. It did in 55.4 %, which used to read "Leans toward the target". But
those replays rest on about 12 past sessions that hit a side (24 sessions
in the pool, and half of their replays hit neither), and 12 sessions cannot
tell 55 % from 50 %: the interval runs from 30 % to 78 %. The real history (13
target, 15 stop) cannot either. That is the honest answer for this setup,
and it is what the user should hear before `/trader-budget` sizes 8 shares.

The reel's original numbers (target first 29.4 %, stop first 25.5 %,
neither 45.1 %, history 13 / 15 / 5, average R -0.062 to 4:00 PM) come back
exactly with `--method bar --pool all --keep-outliers --until 16:00`; that
run reads inconclusive too (53.6 %, 95 % interval 41.0 % to 65.7 % over 59
sessions).

## Rules

- Every number comes from the run. Never round a coin flip up into an edge,
  and never read an inconclusive verdict as a lean.
- The verdict line and the lines under it are printed by the tool. Repeat
  them, do not rewrite them. Never judge a 2R or 3R plan by target first vs
  stop first alone: the verdict already weighs the target's R.
- Simulated odds are not predictions and not promises. Say it once, plainly.
- Free Yahoo data is unofficial and can lag. Bars are 5-minute bars, checked
  bar by bar, never tick by tick and never real time.
- Always say the seed, so any run can be repeated.
- One plan per run. A changed entry, stop, target or date is a new run.

## What it never does

It never places an order, never sizes a position, never changes the plan,
and never calls a result a sure thing. It never prints a P&L or a profit.
It never uses a bar that has not closed yet, and never mixes today's bars
into the pool.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- No options, margin, short selling or leverage unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
