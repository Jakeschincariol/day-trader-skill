# TraderDash design

How the dashboard looks and speaks. Read this before adding a page or a card, so the app stays one thing.
Tokens live at the top of `static/style.css`.

## 1. Theme and voice

- Dark only. One page background, cards on top, nothing brighter than the text.
- The reader can change the interface colour (palette button in the top bar; on phones More → Colours):
  5 main colours (blue, purple, teal, pink, silver) set `--accent`, `--accent-strong` and `--accent-text`,
  and 4 dark backgrounds (dark, black, navy, soft grey) set `--page`, `--surface-1..3`, `--grid` and `--axis`
  through `html[data-accent]` and `html[data-bg]`. `static/theme.js` applies the saved choice before the page draws.
  Green, red and amber are never main colours: they mean up, down and "check this".
  New CSS must use these tokens (tints with `color-mix(in srgb, var(--accent) 18%, transparent)`), never a fixed blue or background.
- Plain English for a reader whose second language is English: short sentences, no jargon
  ("its average of the last 2 months", not "50-day SMA"). Sentence case everywhere, no capital-letter labels.
- Every number that is a guess says so ("not a forecast"). The site never places orders.

## 2. Surfaces

| Token | Value | Use |
| --- | --- | --- |
| `--page` | `#0d0d0d` | page background |
| `--surface-1` | `#1a1a19` | cards |
| `--surface-2` | `#232321` | tiles and rows inside cards |
| `--surface-3` | `#2c2c2a` | inputs, loading bars, hover |
| `--border` | `rgba(255,255,255,.10)` | every border |

## 3. Text

`--text-primary #f0efec` for content, `--text-secondary #c3c2b7` for explanations, `--text-muted #9a9891`
for labels and notes. Nothing lighter than muted (it must pass WCAG AA on `--surface-1`).

## 4. Meaning colours

- `--good-text #3fcf3f` / `--bad-text #ff7a7a`: **only** on changes (a price move, a gain, a loss), always with a
  `+` or `−` sign or a word, never colour alone.
- `--warning #fab219`: "check this". The market banner that says "keep your monthly plan" is amber, not red.
- `--serious #ec835a`: cuts and sales by others (famous funds), softer than red.
- Colour-blind switch (footer): `html.cb` swaps up/down to blue `#59b8ff` / orange `#ff9f43`.
- Status lists use an icon and a word (`circle-check` / `triangle-alert`), not a coloured stripe.

## 5. Action

`--accent #4a95ee` for links and focus. `--accent-strong #2a6fc4` for **one** primary button per view.
When the advice is Trim, Theme full, Review it first or Don't buy it all at once, "Buy an amount" is not the primary button.

## 6. Chart series

`--series-1` … `--series-8`. Never use the up/down colours for a series. Axis labels 12px, `--text-secondary`,
not rotated when they fit. Labels on dark cells are light, on light cells dark.

## 7. Type

Inter for words, JetBrains Mono (`--mono`) with tabular figures for numbers only ("+€1,200" in mono, "gain so far" in Inter).
Sizes: **12, 13, 14, 15, 17, 20, 24, 30, 32 px**. 12 is the smallest; inputs are 16 on phones (iOS would zoom otherwise).

## 8. Numbers

A currency sign on every amount; 2 decimals for money in tables, none in big tiles; 1 decimal for %;
a muted "–" when a value is missing. Dates as "1 Dec 2026".

## 9. Components

- `.btn`, `.btn.primary`, `.btn.sm`; `.seg` for 2–5 choices; `.pill` (one definition) for chips.
- `.badge` = a symbol + a word (▲ Buy, ‖ Wait, ○ Watch, ✕ Avoid). No emoji: they look different on Windows.
- `.chg` for "New / Added +12% / Cut −5% / Same / Sold out".
- `.card` with `.card-head` (h2 with a lucide icon + a short muted line on the right).
- One disclosure arrow for every `<details>` (a rotated chevron drawn in CSS).

## 10. Layout

Cards: `--radius 12px`; controls 8px; spacing on a 4px base (8, 12, 16, 24).
Desktop: side menu (220px) and a fixed 60px search row. Long pages (Portfolio) get a section bar
(`.sec-bar`) that stays under the top bar; buttons scroll to a card.

## 11. States

- Loading: one sentence of what is happening and how long it takes ("about 10 seconds the first time"), then grey bars.
- Empty: what to do next ("Link Trading 212 to see …"). Never an empty chart with a legend.
- Error: what failed in plain words, and what still works.

## 12. Phone

Five tabs (Home, Portfolio, Markets, Quality, More); "More" opens one panel built from the menu links marked `hide-m`.
Table rows keep their column names. No sideways scrolling of the page (tables scroll inside their card).
Tap targets at least 44px. Long cards (`data-fold`) start closed and open with a tap on the title.

## 13. Do and don't

- Do: say what a number means for the reader's money, in euros.
- Do: show where data comes from and how old it is (13F filings are up to 45 days late).
- Don't: add a second verdict that competes with the combined advice (insiders, famous funds and momentum are information only).
- Don't: use red for anything that isn't a loss or a real warning.

### For AI agents editing this app

Use the tokens above, never raw hex in new CSS. Reuse `.card`, `.btn`, `.pill`, `.chg`, `skeleton(rows, message)`.
New pages: add a menu link (with `hide-m` if it belongs in "More" on phones) and a `pages.<name>` route in `app.js`.
Run `python3 -m unittest discover -s tests -q` and eslint (`no-undef`) before committing.
