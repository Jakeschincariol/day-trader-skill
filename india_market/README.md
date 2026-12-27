# india_market: shared NSE module and paper ledger

Standard library only. **Paper trading only**: no broker, no credentials, no network, no real orders.
This is a shared module (no `SKILL.md`); the skills will import it in later stages.

## What is here

| File | Purpose |
|---|---|
| `clock.py` | IST (fixed UTC+5:30, no DST) and an injectable clock (`FixedClock`) so nothing depends on the real date |
| `money.py` | Decimal rupee maths, tick rounding, Indian digit grouping (₹12,34,567.50) |
| `symbols.py` | NSE/BSE ticker parsing (`M&M`, `BAJAJ-AUTO`, `.NS`, `.BO`), Yahoo forms, derivative detection |
| `nse_calendar.py` + `data/nse_calendar.json` | Holidays and special sessions from a file you can edit; unconfirmed dates are "unknown" |
| `instruments.py` + `data/instruments.SAMPLE_NOT_VERIFIED.json` | Instrument master (series, tick size, surveillance). Shipped file is a SAMPLE |
| `master_bundle.py`, `master_import.py` | Offline import with retained originals and hashes (synthetic test format only) |
| `charges.py` + `data/charges.json` | Brokerage, STT, exchange, SEBI, stamp, GST, depository and square-off charges; break-even price |
| `ledger.py` | The paper ledger: cash, holdings (FIFO lots), trades, realised/unrealised P&L, refusals |
| `settings.py` | Your rules in rupees. Strict: unknown keys refused, limits that cannot be switched off, no paper/live/margin/short switch exists |
| `sizing.py` | Whole-share sizing and affordability with every estimated charge included; refuses with stable codes (used by `trader-budget`) |
| `orders.py` | The proposal order `trader-budget` writes: shape, fingerprint, tamper check |
| `store.py`, `runtime.py`, `runtime_text.py` | Atomic JSON state files, shared tool set-up and warning banners |
| `cli.py` | `python3 -m india_market demo/status/costs/init/portfolio/history`. The `demo` command is a fixed fictional presentation; normal entry/exit use the verified-data and risk gates (run from the repo root, options after the subcommand) |

## Guarantees enforced in code (and tested)

- Paper is the only mode: `paper=true` is written into every ledger and a file that says otherwise will not load. No function accepts a paper/live setting.
- Cash only: a buy must be fully covered by cash including charges. No margin, no leverage, no short selling (a sell needs shares held).
- Cash equities on NSE, series EQ, no surveillance flag, present in the instrument master. Futures, options, indices, BSE and unknown tickers are refused.
- Orders fill only inside a confirmed session, on the tick grid, with a fresh price (if a price time is given), never earlier than the previous trade. Unconfirmed calendar dates are refused, never guessed open.
- A refused order raises `OrderRejected` with a stable code and changes nothing (it is only logged).
- No network or process modules are imported (AST-checked), sockets are booby-trapped in tests, and a ledger file containing credential-like fields will not load. Cash, charges and holdings are re-derived from the trade history on every load, so a hand-edited file is refused.
- Free text (notes, headlines you paste) is stored as inert, capped, single-line text. Nothing ever interprets it.

## Assumptions you should check

- **Rates are unverified.** `data/charges.json` comes from third-party summaries of Groww's pricing and the statutory schedule. Compare it with Groww's pricing page and a real contract note.
- **INTRADAY / DELIVERY** are costing labels for a same-day cash-funded round trip and a held position. How Groww bills a same-day cash buy-and-sell (and its tax treatment) is not verified; ask Groww / a chartered accountant.
- **There is no usable real instrument master.** See "Instrument master" below.
- **Calendar is partial on purpose.** Covered: 18 Nov to 31 Dec 2026 (from a secondary source) and all of 2027 (Capital Market circular NSE/CMTR/78111, 22 Dec 2026). The Muhurat session on 29 Oct 2027 has no notified timings, so that date is treated as closed. 2028 onwards is unknown. Closing-auction and post-close sessions are not modelled; only the continuous session is tradable.
- STT is not rounded to the rupee (conservative at tiny sizes). Settlement timing (T+1), price bands and circuit limits are not modelled.

## Instrument master

**No command can currently place a paper order with real instrument data.** NSE's website terms restrict automated
collection and use for virtual trading or simulation, and written permission has not been obtained. Do not import,
store or share real NSE security or surveillance files until it is.

- The importer reads only `synthetic-v1`, a format invented for tests. **It is not NSE's format.** Real NSE support
  is disabled: there is no parser for it.
- A master loaded from a file is usable only if it is an imported bundle. A hand-written JSON file is refused even
  with `"verified": true`.
- **Synthetic bundles are always refused for orders.** No environment variable, command-line option or setting
  changes that. Tests allow them inside their own process only.
- A bundle is valid for one trading session: on that date, until the close. Sells need a current master too.
- Originals are kept, re-hashed and re-parsed on every load. A hash shows a file is unchanged, **not** that it is
  authentic. Someone who can write the files can build a self-consistent bundle.

    python3 -m india_market.master_import import --securities S.csv --surveillance V.csv --securities-url TEXT \
        --surveillance-url TEXT --retrieved-at "2030-03-04 18:00" --session 2030-03-05 --calendar C.json --out FOLDER
    python3 -m india_market.master_import inspect FOLDER

`--instruments FOLDER/master.json` loads and checks a bundle, but orders against it are refused. Nothing is
downloaded, and a failed import keeps the previous master.

## Test-only utilities

`tests/synthetic_allowance.py` and `tests/run_allowing_synthetic.py` are **for the test suite only. Never use them in
a normal application workflow**: not to run a tool, not to size or check a trade, and not to record anything in a
ledger. They switch off, inside one Python process, the refusal of synthetic data. Anything produced that way rests on
invented instruments and means nothing. They are not an option or a way around the missing NSE permission.

## Using it

    python3 -m india_market status
    python3 -m india_market costs --qty 1 --buy 500 --sell 512 --product INTRADAY
    python3 -m india_market init --cash 1000
    python3 -m india_market portfolio --price RELIANCE=506
    python3 -m india_market history

Trades are recorded only through the risk gate (see `risk.py` and `trader-risk`); this command line has no buy, sell or square-off.

The ledger lives in `trader/india/ledger.json` (git-ignored, owner-only permissions). Prices are typed by you; nothing is fetched.

## Backups (`backup create`, `list`, `verify`, `show`)

    python3 -m india_market backup create [--archive FOLDER] [--keep-invalid]
    python3 -m india_market backup list [--all]
    python3 -m india_market backup verify [ID]
    python3 -m india_market backup show ID

A backup is a new folder holding byte copies of `ledger.json` and `ledger.journal` (and, for reading only,
`config.json`, `orders.json` and `risk.json`), with a manifest written last. The default place is
`trader/india-backups/`. Nothing is made automatically, nothing is deleted, and **there is no restore command**.

- **What it shows.** `verify` re-reads the files and checks that they agree with each other. It cannot show that
  they are complete, genuine or current. SHA-256 detects change; it does not prove who wrote a file.
- **Durability is shown separately.** `list`, `verify` and `show` say `confirmed` only if every flush succeeded when
  the backup was made (recorded in `durability.json`). Everything else is `UNCONFIRMED`: do not rely on it. A later
  check never upgrades it; make a new backup. "Confirmed" is not proof of power-loss safety, and it describes the
  original files: it says nothing about a copy of the archive made with other tools.
- **Same disk by default.** Use `--archive` on another disk to survive losing this one. `trader/` is git-ignored, so
  `git clean -x` removes the ledger and the default backups together.
- **The ledger's real path names its backup folder.** If you move the ledger, its old backups stay under the old name.
- **Exit codes.** 0 done; 4 done with a warning (an INVALID source kept with `--keep-invalid`, or durability is
  unconfirmed); 1 nothing usable was made, a backup is damaged, or a flush failed during `create`.
- **Limits.** Credential screening goes by field names. Malformed reference files are recorded but not copied. A
  program that ignores the lock can change files while they are being copied. macOS has not been tested on a real Mac.

## Evidence copies (`recover`, `migrate`)

The quarantine file and the `.pre-migration` file are written to a temporary file (`.copy-*.tmp`), flushed, read
back, and then published with `os.link()`. The operating system refuses a link to a name that is taken, so
**publication never overwrites a file, even one created by a program that ignores the ledger's writer lock.** There
is no fallback. The journal is cut only after the published copy and its folder have been flushed.

- **Hard links are required.** On a filesystem without them, `migrate --apply`, and `recover --apply` when the
  journal has an uncommitted tail, stop with an explanation and leave the ledger files unchanged.
- **Temporary files can be left behind.** A verified copy whose publication failed is kept, and the error names it.
  A crash can also leave a `.copy-*.tmp` file. `verify` does not list them. Look at one before deleting it.
- **What this does not cover.** A program that ignores the lock can still edit or delete any of these files before
  or after publication, or change the journal while `recover` is cutting it. Do not run other tools on the ledger
  folder during `recover --apply` or `migrate --apply`.

## Version 1: manual intraday paper entry and exit

The India CLI supports a deliberately small, manual-price, cash-funded intraday workflow. It does not fetch quotes,
connect to a broker, submit orders, use margin or support delivery positions. You must supply the time at which you
actually observed each price; the application checks that it is no more than the configured quote-age limit old.

Create a paper ledger:

```sh
python3 -m india_market init --cash 1000
```

Propose and record an entry (the stop and target are mandatory):

```sh
python3 -m india_market entry --symbol TCS --qty 1 --price 100 \
  --stop 99 --target 130 --price-time "2027-01-04 10:00:00"
```

Record an exit for shares already held:

```sh
python3 -m india_market exit --symbol TCS --qty 1 --price 105 \
  --price-time "2027-01-04 10:05:00"
```

Use `--ledger`, `--calendar`, `--instruments`, `--charges` and `--config` to select files. `--price-time` is the
actual observation time in IST (or an explicit timezone offset); do not invent or backdate it. Entries are risk
checked twice: once for the displayed explanation and again by the ledger at record time. Exits are cash-equity
sales only and cannot exceed the open intraday holding. Every charge and P&L figure remains an estimate while the
charges configuration is unverified. The bundled sample instrument master is still refused for normal paper orders;
the synthetic instrument allowance used in automated tests is test-only and is not a user option.

## Portfolio demo (fictional only)

The project demonstrates a paper-trading workflow without using real securities or market data. The normal instrument
master shipped with the project is explicitly sample data, and normal `entry` / `exit` commands refuse it. NSE's
website terms also restrict use of NSE website/app data for virtual trading and simulation; written permission or a
suitable data licence has not been obtained. For that reason, this portfolio demo uses only invented symbols and
invented prices. It is not a substitute for real-market validation.

Run the complete scripted presentation:

```sh
python3 -m india_market demo
```

The script runs one blocked entry, one winning round trip and one losing round trip using only `MOONMINT`, `PAPERFOX`
and `CLOUDKITE`. Those names are fictional. The script accepts no ticker, price, instrument file, calendar or ledger
arguments. It uses a fixed demonstration clock and a fictional session calendar, creates a temporary ledger, and
deletes that ledger when it exits. Its session checks are explicitly labelled as fictional; they are not an NSE
calendar assertion. The demo does not load the sample master or any external instrument file.

### Design and risk rules

The demo reuses the project's existing order construction, risk evaluator, cost calculations, ledger and gated entry
path. Its private in-memory instrument master contains exactly the three hard-coded fictional names. The normal
`entry` and `exit` commands do not import or call that demo master. There is no demo flag, environment switch, custom
instrument override or user-supplied symbol path. The demo command itself has no symbol or data-file options.

The existing default risk limits apply unchanged: ₹1,000 budget, 10% cash buffer, ₹900 maximum order, ₹20 maximum
all-in loss per trade, ₹40 maximum daily loss, two entries per day, a minimum 1.5 net reward-to-risk ratio after
estimated charges, mandatory stop and target, entry window 09:30–14:30 IST, and flat-by 15:15. The blocked example
is refused because its target does not cover estimated costs. The other two entries pass the configured checks;
one is exited profitably and one at its stop. No limit is loosened to force an example through.

### Limitations

- All symbols, prices, timestamps and the demo session are fictional. The demo says nothing about whether a real
  security is eligible for intraday trading, or whether a real quote could be executed at the shown price.
- Charge rates are still unverified estimates, so all displayed charges and P&L are estimates, not expected returns.
- There is no strategy, live feed, broker connection, order routing, slippage model or market-impact model.
- The temporary demo ledger is discarded at the end; it is a presentation, not a persistent trading journal.
- Normal commands still refuse the sample instrument master and unknown / unverified instrument data. Real NSE data
  remains disabled until written permission or a suitable licence is obtained and reviewed.
