# Trader Dashboard

A trading website you run on your own computer: every tracked stock and ETF
rated, the best moment to buy each one, trading news, and your Trading 212
portfolio linked in, read-only.

```bash
python3 dashboard/server.py
```

Then open **http://127.0.0.1:8212** in your browser. Python 3.8+ only, nothing
to install, no signup.

**Easiest start on Windows:** double-click `dashboard/start.bat` (or
`start-phone.bat` to also use it on your iPhone). On a Mac: `start-phone.command`.

## Windows app (TraderDash.exe): no Python needed

Download [`dashboard/windows/TraderDash-windows.zip`](windows/TraderDash-windows.zip), right-click it → **Extract All**, and
double-click **TraderDash.exe** in the new folder. It starts the dashboard in phone mode and opens the page with the iPhone QR
code already showing: scan it with the iPhone camera (same Wi-Fi) and you're in.

- Windows may say "Windows protected your PC" (the app isn't signed): **More info → Run anyway**. If Windows asks whether Python
  may use the network, allow **Private networks** (that's what lets the iPhone connect).
- Keys and settings live in `%LOCALAPPDATA%\TraderDash` (outside OneDrive, only your Windows account). The first time, keys saved
  by an older unzipped copy (for example `C:\Users\you\TraderDash\...\dashboard`) are brought over, including the phone
  secret, so an iPhone that was already set up keeps working.
- It bundles the official Windows Python 3.13 (from NuGet) and a small starter; nothing is installed. To update, extract the new
  zip and use the new folder. To build the zip yourself on Linux: `python3 dashboard/windows/build.py` (needs the MinGW
  compiler and Pillow; see the top of that file).

## Use it on your iPhone

1. Start the dashboard in phone mode: `python3 dashboard/server.py --phone`
   (or double-click `start-phone.bat` / `start-phone.command`). If Windows asks
   whether Python may use the network, allow **Private networks**.
2. On the computer, click **Use on iPhone** at the bottom of any page. A QR code appears.
3. On the iPhone (same Wi-Fi), point the **Camera** at the code and tap the link.
4. In Safari: **Share → Add to Home Screen → Add**. TraderDash now opens full screen like an app.

The link carries a secret key (stored in `dashboard/.access.json`, git-ignored).
Without it the dashboard refuses every other device; with it, other websites
still can't reach it. To log every phone out: `--phone --new-key`. The computer
must stay on with the dashboard running. Away from home, install the free
**Tailscale** app on both the computer and the iPhone and use the computer's
Tailscale address instead.

## Long-term or swing

A switch in the header (and on the Portfolio page) picks the style. **Long-term**
is the default.

| | Long-term investing | Swing trading |
| --- | --- | --- |
| Rating | **Long-term score** 0-100: quality 25% (ROE, margins, free cash flow, profitable years), growth 20%, valuation 20% (PEG, FCF yield, analyst upside), balance sheet 15%, trend 15% (vs its index, 200-day, worst fall), dividend 5%. Bands: Core quality 75+, Good 60+, Fair 45+, Speculative. ETFs and non-US listings are scored on their track record | Trend/momentum/volume rating |
| When to buy | **Buy zone**: Accumulate+ (good business on sale: below the 200-day, P/E low in its range, or down 15%+ without a recent run-up), Accumulate, Stretched, Speculative | Breakout / pullback / extended / avoid |
| Stock page | Long-term card, 1/3/5/10-year buy-and-hold results and a 5-year monthly investing test vs the index (dividends reinvested), "Buy an amount" ticket | Entry, stop, targets, order ticket, 40-day signal backtest |
| Strong Buys tab | **Quality**: on sale now, core quality, best ETFs | Strong Buys and setups |
| Portfolio | Action per holding (the same words as everywhere: see *One piece of advice per stock* below), **Stress test** (what a bad year would do to your money), **Monthly plan** (splits your monthly amount towards targets, ready for a Trading 212 Pie), **Diversification** with ETF look-through and overlap (e.g. VUSA + CSPX, world fund + S&P 500), dividends received, yearly growth, worst fall and your portfolio vs the same money in a world index fund. **10-year plan**: simulates 4,000 possible markets for your current value plus a monthly deposit, with sliders for years and world-ETF share, bad/middle/great cases, odds of ending below what you put in, and a comparison of mixes (scenarios, not a forecast) | Stops, risk check, trade journal |

ETF look-through weights live in `dashboard/etf_lookthrough.json` (approximate;
refresh them now and then). The first long-term scan of all stocks takes a few
minutes; results are cached for hours.

## Forecast for each stock (stock page)

Every stock page has **"If you invest every month in …"**: set the monthly amount, what you already hold in it, the number of years and, if you like, your own growth estimate. It simulates 3,000 possible futures and shows what you put in, the bad / middle / great case, the chance of ending below what you put in, and the same money in a world fund. The default growth is the stock's own past yearly return pulled halfway toward the market's ~7% (the own return is capped between -10% and 13% first, so the default is at most 10% a year), so a hot run isn't assumed to repeat; swings come from its last two years of prices (between 10% and 60% a year). In euros, ignoring currency moves, fees and taxes. Not a forecast or advice.

**What "growth" means in every forecast (stock pages and the 10-year plan):** the *typical* yearly growth, the middle case. Half of the
simulated futures end above it, half below. Years are simulated with log-normal returns, so a stock that swings a lot does not get a
bonus from its swings: a one-off amount grows at exactly the typical growth in the middle case. The plan's default mix (world fund 6.5%,
single stocks 8% typical growth) uses the same meaning, so the plan and the stock pages agree.

## One piece of advice per stock (Home, stock page, Portfolio, Momentum)

Every page uses the same words and checks them in the same order. The first rule that fits wins:

1. **Review it first**: weak long-term score or growth has stalled. Check the story before adding; if you buy, keep it small.
2. **Trim: too big**: one company is more than 20% of your money (funds don't count), or 1.5× your own target for it.
3. **Theme full**: its theme (for example the AI build-out: chips, chip equipment, memory, optics, power) is already more than 40%
   of your money, free cash included. Holding is fine; new money goes elsewhere first.
4. **Don't buy it all at once**: the price is still falling or in a downtrend. Split any buy, most of it for lower prices.
5. **Pricey: buy small**: priced above its usual range.
6. **Good time to add**: on sale *and* no longer falling hard (a pullback or steadying after a drop).
7. **Keep buying as planned**: nothing special; your regular monthly amount is fine. (**Hold** on the Portfolio page when you set a target and are at it.)

Momentum only adds a short note ("momentum has just turned up", "momentum is high"); it never changes the advice, because on its
own it is a timing hint, not a reason to buy. When the stock is still falling the note says it is an early sign only.

## Where your monthly amount goes (Home)

The Home page splits your monthly amount (Settings, default €1,200) over the four parts of the rebalancing tracker and names a
fund or stock for each part, for example "€700 → a world fund, e.g. EUNL or VWCE; €500 → a health care fund, e.g. XDWH". Parts above their
target get nothing. Set the targets on the Portfolio page. It is a suggestion to copy into your Trading 212 Pie by hand; the site
never places orders.

## Stress test (Portfolio page, long-term mode)

Real past crashes replayed on what you own today, with daily prices (dividends in) converted to euros at the ECB rate of each day:
**the dot-com crash** (March 2000 to October 2002), **the financial crisis** (October 2007 to March 2009), **the Covid crash** (2020),
**the 2022 bear market** and **the 2025 tariff drop**. For each: how much you'd be down at the lowest point of your mix, how long until
your money is back to today's value, how long while you keep buying your monthly amount, the fall per part (AI build-out / world funds /
health care / everything else) and what your target mix would have lost. A holding that didn't exist yet (or has no prices that far back)
uses its part's stand-in for those years: the chip index (SOX) for AI build-out, the S&P 500 for world funds and everything else, and the
US health care fund XLV for health care. The card names them. The stocks you hold today are the ones that did well since, so a future fall
could hit them harder. Not a forecast.

## Where your ups and downs come from (Portfolio page, long-term mode)

- **Separate bets**: how many independent bets your holdings add up to. Holdings that always move together count as one bet
  (the diversification ratio squared, from 2 years of weekly moves in euros).
- **Share of money vs share of ups and downs**, per part and per holding: for example AI build-out 84% of the money but 96% of the swings.
- **A bad month**: today's mix over the last 10 years of month-end prices in euros. "1 month in 20 you lose more than €X", the average of
  those months, and the worst month (holdings with a shorter history use their part's stand-in for the missing years).

## How the advice did (Portfolio page, long-term mode)

Each time Home, a stock page or the Portfolio page shows advice, it is noted on your computer (`dashboard/.advice-log.json`, git-ignored:
date, ticker and advice only; one entry per stock, advice and month). 3, 6 and 12 months later each call is compared with a world fund
(VWCE) in euros: "Good time to add: 11 of 19 beat it after 3 months". Until the first 3 months have passed, the card says when the first
results come. With few calls, the result is luck more than skill.

## Famous funds (menu: Find stocks → Famous funds)

What 20 well-known investors held at the end of the last quarter, from their US 13F filings (read from Nasdaq, no key): Berkshire Hathaway,
Situational Awareness, Altimeter, Coatue, Tiger Global, Whale Rock, ARK, Duquesne (Druckenmiller), Appaloosa (Tepper), Baillie Gifford,
Fundsmith, Pershing Square, D1, Dragoneer, Lone Pine, Viking, Third Point, Soros, Bridgewater and Renaissance.

- **Bought by several of them**: stocks that two or more of them opened or raised by 10% or more last quarter.
- **Your holdings in their portfolios** and **sold out by several**.
- **One fund at a time**: its 20 biggest positions (% of the fund, change since the quarter before: New, Added, Cut, Same), new positions and sales.

Funds report up to 45 days after the quarter ends, and only US-listed shares: this is the past, not what they hold today. A fund whose last
report is older than about 200 days is marked "old report" and left out of the totals. Use it to see how others think, not to copy trades.

## Insiders and big funds (stock page, US-listed stocks)

- **Insider buying**: open-market buys by the company's own directors and officers (Form 4 via Nasdaq) in the last 3 and 12 months.
  Share grants, option exercises and planned sales don't count as buys. Sales are shown with the share planned in advance; insiders sell for
  many reasons, so sales say much less than buys.
- **Famous funds that hold it** (from the list above) and how they changed it, plus how all reporting funds moved (added, cut, new, sold out).

Information only: it never changes the advice on the page.

## Export to a spreadsheet

**Portfolio → Positions → Export** downloads `TraderDash-<date>.xlsx` with sheets **Holdings** (shares, value and invested in your currency, gain, weight, sector, industry, country, theme, long-term score, buy zone, action), **Monthly** (value vs money put in each month, and the same money in VWRL) and, with Trading 212 linked, **Dividends by month** and **Dividends by stock**. It opens in Excel, Google Sheets or Numbers, and can be uploaded to a dashboard tool such as Mizantiq for a shareable review.

## Data connections (Portfolio page)

- **Financial Modeling Prep** (optional key): company figures (return on equity, margins, debt, free cash flow, P/E, yearly results) and results dates for **non-US** stocks such as SK hynix, Advantest and ASM International, so they get a full long-term score instead of "price only", plus earnings warnings. Get a free key at financialmodelingprep.com, paste it under **Data connections** and press **Test the key** to see what your plan covers (non-US data may need a paid plan). About 4 calls per stock; answers are saved for 7 days in `dashboard/.fmp-cache.json`; the key stays in `dashboard/.fmp.json` (or the `FMP_API_KEY` environment variable). US stocks keep using Nasdaq.com (free, no key).
- **FinanceDatabase** (free, MIT licence, by Jeroen Bouma): about 95,000 active companies worldwide with sector, industry, country and size, downloaded automatically (18 MB, refreshed monthly, `dashboard/.fdb-equities.bz2`). Used for: sector and country of every holding (Diversification shows **Countries**), spotting chip companies anywhere as part of the AI build-out theme, and a much wider **Challenger** search (large and mega companies in the same industry worldwide, and mega companies in every other sector).
- **Tailscale** (free app): install it on the PC and on the iPhone with the same account, start with `start-phone.bat`, and **Use on iPhone** shows a second QR code that works away from home (4G, any Wi-Fi); only your own devices can reach it.

## Compare: Challenger

At the end of Compare, the **Challenger** looks for one stock or ETF that beats **every** stock you compared: a higher long-term score, a better 5-year return per unit of downside risk, and a worst fall no more than 5 points deeper than your mildest pick. It shows two: one from the **same group** (theme or sector of your picks) and one from **outside the AI theme** (to spread risk). If nothing beats them all it says so and names the closest. **Swap** replaces your weakest pick with the challenger. It searches the stocks and ETFs the dashboard tracks; the first search takes 1-3 minutes.

## Radar: every sector

The Radar (formerly AI Radar) now scans about 120 stocks in every sector: AI and tech, healthcare and biotech, oil and gas, clean energy and nuclear, defense, banks and fintech, consumer and retail, industrials, mining, software. Its pattern also learns from winners outside AI (Eli Lilly, Vistra, Axon, Celsius, Robinhood). Filter with **All sectors / Not AI / AI & tech** or by theme. The first full scan takes about 4 minutes.

## Expert review (November 2026)

Four reviewers (long-term investing, trading and risk, visual design, mobile use) checked the dashboard. Changes made:

- **One bet, not many**: chip, chip-equipment, memory, optics and AI-power stocks count together as the **AI build-out** theme. Diversification shows its share and warns above 40%; holdings in a full theme say *Theme full: send new money elsewhere*.
- **Monthly plan rebalances**: with no targets set it uses a starting model (AI build-out names share at most 40%, a world ETF such as VWCE is the core when you hold nothing else) instead of copying today's mix, and stops tilting extra money into holdings when most of them are "on sale" at once.
- **Price-only scores are labelled**: listings with no company figures (e.g. SK hynix, Advantest, ASM International) show *price only* and can't get *Good time to add*.
- **Honest entry check**: counts separate past episodes, hides the 12-month figure when there are too few, softens the advice when the stock's own record after similar drops was poor, and says when to stop adding.
- **Fixes**: positions already below their stop are flagged in the risk panel; the stock *Max* return compares from the same start date as the S&P 500; weak stocks say *Avoid*; swing backtests include 0.4% costs and buy-and-hold; Copy works on the iPhone; sparkline colours follow the day's change; one €1,200 monthly default.
- **Clearer pages**: portfolio value first on the Dashboard; positions first on Portfolio; on stock pages (long-term mode) a verdict strip under the price, a full-width calm chart (price and 200-day average; tick *Trader view* for candles, volume and RSI), and Statistics / Earnings folded; plainer labels (*Good time to add*, *Keep buying as planned*, *Pricey: buy small*, *Gain so far*); compact market banner on the iPhone.

## Rebalancing tracker (Portfolio page, long-term mode)

Four parts with a target each (default AI build-out 35%, world and broad funds 40%, health care and biotech 20%, everything else 5%;
edit the targets, they are saved in this browser). Holdings are sorted automatically: AI build-out by theme, health care by name or
sector, world/broad funds by fund name (world, ACWI, Europe, emerging markets, S&P 500, factor funds; sector funds such as an energy
ETF count as "everything else"). For each part: where you are now, the target, and how much of your monthly amount to put in.
It shows how many months of buying get you to the target without selling (prices assumed flat, parts above target get nothing).
Includes a list of UCITS ETF ideas per part, alternatives to VWCE included (Xetra tickers; FWRA in London).

**ETF look-through** (Diversification card): what is inside your index funds. Each index's 10 largest holdings are refreshed daily from
Yahoo (VWCE, EUNL, XDWH, VVSM and others are read directly), with the built-in list (`etf_lookthrough.json`) as the fallback. Indexes:
S&P 500, Nasdaq 100, World, World health care, US health care, Semiconductors (US-listed and global) and Emerging markets.
"Inside your funds" shows what they add, for example "NVDA in total: €9,234 (€8,000 direct + €1,234 through funds)".
The 40% theme limit used for the AI build-out everywhere else is the same here (Diversification: *Biggest other theme* shows the
biggest theme outside the AI build-out, which has its own row).

## Growth & Cash (menu: Find stocks → Growth & Cash)

A scatter chart per group: sales growth across (latest quarters against the same quarters a year earlier, or the last fiscal year
when quarters are missing) and free cash flow margin up (free cash flow ÷ sales over the last 12 months). The chart is split at the
group's middle values into four boxes: **Growth + cash** (top right), **Cash machine**, **Growing, thin cash**, **Slow, thin cash**,
plus **Burning cash** for negative free cash flow. Groups: My stocks (holdings and watchlist), AI chips, chip equipment, memory and
storage, AI networking and optics, AI power and data centres, cloud and AI software, pharma and health care, biotech, energy,
food/drinks/household, industry and defence, consumer and internet (`GC_GROUPS` in `server.py`). Stocks you own get a white ring;
far-off points are drawn at the edge with ›. "What it suggests" names the best balance of growth and cash and explains each box;
a table lists the numbers. Figures come from Yahoo's company reports (`/ws/fundamentals-timeseries`, no key needed), cached for a day
in `dashboard/.fund-cache.json`. Banks and insurers are left out. Not advice.

## Pie optimizer (Portfolio page, long-term mode)

Type the tickers of a pie (or press **Use my stocks**) and get a whole-number percentage for each, summing to 100%: weight follows
(long-term score)² divided by the yearly swing of the last 12 months, so steady quality gets more; stocks with a score under 45 or
less than 40 weeks of prices get a small fixed slice (2% each, 12% together at most); nothing goes above the maximum you set
(default 14%). The table shows the score, yearly swing, your current share and the reason for each weight, plus the pie's average
swing against equal slices. **Copy the list** puts "TICKER %" lines on the clipboard. The site never changes your Trading 212 pie:
type the percentages in the app yourself and avoid its Rebalance button, which sells shares.

## Momentum (menu: Find stocks → Momentum)

Momentum waves (WaveTrend 10/21) and MACD (12/26/9) for your holdings and watchlist (or both), plus any ticker you add, on hourly,
daily or weekly candles. Each stock gets a status (Buy signal, Turning up, Rising, Oversold, Neutral, Cooling, Overbought, Sell signal;
the buy and sell signals are the green and red dots on the chart),
when the last dot happened, the weekly picture as a confirmation, the MACD, a plain tip for a long-term buyer, and how past buy signals
worked out on that stock (how often it was higher 20 days, 13 weeks or 35 hours later, and the typical move), next to the same
numbers for **any day** on that stock. When buy signals did no better than an ordinary day, the tip says so. Fewer than 8 past dots
are flagged as too few to judge. A dot on a candle that hasn't closed yet (today, this week or this hour) is marked **forming**: it can
still disappear before the close. Buy moments count only fresh buy signals and turning-up waves. Filters: buy moments, oversold (wait), overbought. Clicking a stock opens its page with **Dig deeper**
already open. **Hourly check** (optional): every hour, while the dashboard is open in a browser tab, it looks for new buy signals on closed
candles on your stocks and watchlist (in Long-term mode daily dots only; in Swing mode daily and hourly) and shows a message (and a browser notification if you allow it). A guide explains how to use
it for entries. Standard public indicators; not advice.

## Dig deeper (stock page)

The **Dig deeper** button on the price chart opens a trader's chart below it, weekly (10 years), daily (2 years) or hourly (6 months, for picking the exact day):
candles with a fast average (EMA 21, orange) and a slow one (SMA 50, white), a dashed line at the highest price of the period,
**E** markers on results days, **momentum waves** (WaveTrend 10/21, oversold below -53, overbought above +53, with green and red
dots where momentum turns in those zones) and **MACD** (12/26/9 with histogram), all on the same time axis. On top, a plain-English
reading of the last bar: trend, momentum, MACD, distance from the high and the next results date. Results days come from the
company's quarter-end dates, its own usual reporting delay (from the next announced date) and the strongest price gap on heavy
volume around that point, so they are estimates. Standard public indicators; not advice. It stays open for the next stock until closed.

## Key person risk (stock page)

How much a stock depends on one leader, usually the CEO, from 0 to 100 (0-29 low, 30-54 medium, 55+ high). Points per warning sign:
the CEO founded the company +30; CEO more than 15 years in the job +20, 8-15 years +10, less than 3 years +10; CEO aged 70+ +15, 65-69 +8;
no President or COO besides the CEO +15; CEO is also Chair +10; insiders own 10%+ +10; company worth under $20 billion +10 (max 100).
Data: Yahoo's company profile (officers, ages, titles, insider ownership), with a Financial Modeling Prep key as backup and for "years in the job"
(Yahoo doesn't give it: without a key that sign is listed as *not known* and not counted). Refreshed weekly. Funds and ETFs get no score.
It is shown as information only and never changes the buy advice. It also appears as a red flag in **Compare** (high only), as a line in
**Diversification** on the Portfolio page (share of your money in high key-person-risk stocks), and the home **briefing** shows
**CEO in the news** when a headline from the last 7 days names a holding's CEO with words like resign, step down, successor, health or investigation.

## Right moment to buy? (long-term entry check)

On every stock page in Long-term mode, above the Long-term view. It answers "should I buy it all now, in parts, or wait?":

- **Trend state today**: *Still falling* (below a falling 50-day average and making new 1-month lows), *In a downtrend* (below the 50-day and 200-day averages and the 50-day is falling or the price is down more than 15% in 3 months, or down more than 15% and below the 50-day), *Steadying after a drop*, *Pullback in an uptrend*, *Rising trend* or *No clear trend*, combined with the long-term buy zone, upcoming results and the market mood into one verdict.
- **Buy in parts**: a third now and the rest at two lower prices when it is still falling; half and half when steadying; most now in a pullback; all now in a rising trend. The lower prices are how far the stock typically fell further within 3 months after past days in the same state (10 years of daily prices). Set them as limit orders or price alerts. The **Buy an amount** dialog splits the amount you type the same way.
- **What usually happens after buying**: the typical (and 1-in-5) further dip within 3 months after days like today and after any day, and how often it was higher 12 months later. A dip right after buying is normal.
- **Honest 12-month numbers**: one stock rarely has many past days in the same state, so its own "higher 12 months later" rate and typical move are blended with a typical stock (higher 60% of the time, +6% typical) as if the typical stock were 8 more past episodes. The tile shows the blended number, the stock's own number and the S&P 500 in the same state, so a lucky run on a few episodes doesn't look like a sure thing.
- **If you already own it at a loss**: whether adding at the lower prices makes sense (good long-term score) or not (weak score: don't average down just to get even).

## Use Revolut

Revolut has no API for personal investing accounts, so the dashboard reads your statement file:

1. In the Revolut app open **Invest** → **…** (More) → **Documents** → **Brokerage account** → **Account statement** (menu names can differ a little between app versions).
2. Choose **Excel** (not PDF) and the period **All time**, then get the file onto your computer (email, OneDrive, AirDrop), or pick it from Files on the iPhone.
3. On **Portfolio**, under **Use Revolut?**, choose the file and your account currency.

Holdings are rebuilt from the trades (average cost, sells, stock splits, dividends, fees), priced live, and shown with your Trading 212 positions everywhere: dashboard, plan, diversification, correlation, Compare and the history chart. The file stays on your computer in `dashboard/.revolut.json` (git-ignored). Import a new statement after you trade. Any broker's CSV or Excel file with **Symbol** and **Quantity** columns (plus an average price) also works.

## Briefing, news impact, calendar and correlation (no AI key)

- **Your briefing** (Home): the market, your holdings' day, big moves, important headlines that name your stocks, earnings this week and the next big US/EU economic events, built with fixed rules from live data.
- **News impact badges**: every headline is tagged Bullish or Bearish and High or Medium impact from keyword rules. Filter by "Important only", "Bullish" or "Bearish". Click a ticker chip to open its stock page.
- **Calendar** (News → Calendar): earnings dates of your US-listed stocks and this week's and next week's medium and high impact economic events (Forex Factory feed), with what each one usually moves.
- **How your holdings move together** (Portfolio): a correlation heatmap of weekly returns over two years, the pairs that move most alike and the best diversifiers.
- **Shortcuts**: Ctrl+K or / jumps to search; watchlist and trending prices flash green or red when they change.

## Logos

Company and fund logos come from Financial Modeling Prep and Parqet, fetched by
the server once and cached in `dashboard/.logo-cache` (git-ignored). Indices,
currencies and unknown tickers get a generated monogram. Logos are trademarks of
their owners; the footer credits the sources.

## Euro numbers (ECB, no key)

Exchange rates since 1999 and the ECB deposit rate come from the ECB's public data service. Returns per unit of risk (Sharpe, Sortino)
use what cash in euros earned over the same years instead of a fixed 3%, and the Sortino ratio measures the downside below that cash
rate. Compare measures how a pick moves with your portfolio on weekly steps (US, European and Asian markets close at different hours,
which makes daily numbers look calmer than they are).

## Design

`dashboard/DESIGN.md` describes the colours, type sizes, components and phone rules, so new pages look like the rest.
On phones the bottom bar has five tabs (Home, Portfolio, Markets, Quality, More); More opens every other page. Table rows keep their
column names, long Portfolio cards start folded (tap the title), and a section bar on the Portfolio page jumps to each card.
**Interface colour** (palette button next to the bell; on phones More → Colours): pick a main colour (blue, purple, teal, pink or
silver) for buttons, links and the page you're on, and a background (dark, black, navy or soft grey). Green, red and amber stay for up,
down and warnings. **Colour-blind friendly colours** (in the same panel, or the footer button): blue for up, orange for down.
The choice is saved in that browser, so choose once on the PC and once on the iPhone.

## Pages

| Page | What you get |
| --- | --- |
| **Home** | Portfolio first: your total value and gain with a line of value against money put in (6M / 1Y / All), **this month's plan** (how much of your monthly amount you have invested this calendar month, from your buys, and a warning when one theme such as AI chips is above 40% of your money), **your stocks today** (your biggest holdings, each with the entry check: buy now, in parts, or wait), the market mood, your briefing, then the watchlist, top quality, news and trending tickers. The monthly amount comes from the 10-year plan on the Portfolio page |
| **Portfolio page** | Opens with one strip: total value and gain, free cash, how many positions to trim or review, and the number of holdings. Then positions, diversification and allocation, monthly plan and dividends, performance, the 10-year plan and correlation; account links and settings sit at the bottom under *Accounts and settings* |
| **Stock page** | The top card holds price, labels and buttons, a **You own** line (shares, value, average buy price and gain) when you hold it, and the entry check strip |
| **App icon** | A white "T" with a green rising arrow (`static/icon.svg`, PNGs for iPhone and Android home screens) |
| **Side menu** | On wide screens the pages sit in a menu on the left, grouped as My money, Find stocks and Stay informed; search, Long-term / Swing and alerts stay in the bar at the top. Tablets keep the two-row header and iPhones the bottom tab bar |
| **Home (live)** | Quality on sale, your watchlist and **Trending tickers** as live rows: logo, today's intraday chart (with yesterday's close dotted), price and change, refreshed every minute |
| **Markets → All stocks & ETFs** | Every US-listed stock and ETF (Nasdaq Trader directory, ~11,700, refreshed daily) plus about 175 major stocks and UCITS ETFs from Europe, the UK, Switzerland, the Nordics, Japan, Hong Kong, Korea, Taiwan, India, Australia and Canada (`dashboard/world.json`). Search by symbol or name, filter by type and region, each with its live day trend. Any other ticker on any exchange opens from the search box |
| **Compare** | 2 or 3 stocks or ETFs side by side (Compare button on any stock page, or the Compare tab). A verdict that *leans* ("Leans A for a long-term investor, 62 vs 51" or "too close to call: split it"), red flags (shrinking margins, profit falling while revenue rises, high debt, payout over 100%, earnings within days, price above analyst target), and sections with a winner dot per row: fit with my portfolio (what you already own incl. inside ETFs, after buying your amount, correlation, portfolio swings), quality, growth, valuation (also vs its own history), financial health, risk (volatility, beta, worst fall and time to recover, worst 12 months, Sharpe, up/down capture, COVID / 2022 / 2025 crash replays), track record (in your currency too), momentum, analysts, dividends, events, news. Plus "pick one or split?": equal split vs each alone, correlation between the picks, equal-risk amounts, and what a 2022-style crash would cost your amount. Charts: growth of 100, falls from peak, risk vs return, score radar. Weights follow the Long-term / Swing switch |
| **Compare → Pick for me** | Advice designed by the trading expert. **One pick**: "best risk-adjusted odds" (never "most profitable") from an expected-return estimate (growth, free-cash-flow yield, analyst upside, dividend; past returns shrunk for funds), return for downside risk, long-term score, worst fall, valuation and portfolio fit, with penalties for red flags, near earnings and stretched prices, vetoes (speculative, weak score, 3+ red flags, heavy debt, short history) and High / Medium / Low confidence ("no clear winner" when close). **Or a pair**: a calmer core (lowest swings, a broad ETF if there is one) + a higher-growth satellite (25%+ more volatile, acceptable quality, not too correlated), split Cautious 80/20, Balanced 65/35 or Bold 50/50, with the satellite capped so a 2022-style fall in it costs at most 5 / 8 / 12% of the amount; shows the mix's 5-year return, worst fall, worst and typical 12 months and a 2022 replay in euros, and "invest at most €X" to keep one company under 10%. Swing mode ranks setups instead. **Save this pick** records it so you can see later how it really did |
| **Market Map** | A heat map of every tracked stock or ETF grouped by sector: tile size = money traded per day, colour = today, 1 month, 3 months or signal score. Click a tile to open the stock |
| **Markets** | 100+ US stocks by sector and ETFs (US plus UCITS ETFs sold on Trading 212 such as VUSA, CSPX, VWRL, EQQQ). Sort by any column, filter by sector or rating, ★ to watch. Use the search box for any other ticker in the world |
| **Strong Buys / Quality** | Cards for every stock with a buy signal: why, entry, stop loss, target 1 (2R) and target 2 (3R) |
| **Stock page** | Charts for 1D (5-minute bars), 7D (hourly bars) and 3M to 2Y (daily, with 20/50/200-day averages, volume, RSI, your entry/stop/target lines, and a forecast cone plus the analysts' average target). 1D and 7D add tables of hourly levels and the last 7 days. "Best moment to buy" verdict with the reason, position size calculator, the checklist behind the rating, performance (1W, 1M, 3M, 6M, YTD, 1Y, 2Y, 5Y, Max) against the S&P 500, statistics (P/E TTM, forward P/E, PEG, price/sales, price/book, EV/EBITDA, margins, ROE, cash, debt, free cash flow), analyst price targets and buy/hold/sell counts, earnings trends (EPS per quarter with year-over-year growth and the next quarters' forecasts, revenue vs net income by quarter or year), and news |
| **Runners** | Day-trading scanner for small caps up 10%+ today (or 20, 30, 50%) on heavy volume, from Yahoo's gainers lists: listed US stocks only (no OTC), $0.50 or more. Each card shows the move, volume vs normal, shares outstanding, VWAP, fresh news, a 0-100 runner score and a setup: **Breakout** (near the high of day), **Pullback** (above VWAP), **Pre-market**, **Next session**, **Under VWAP** or **Faded** (already gave back 25%+, no entry). The plan comes from today's 5-minute bars: buy above the high of day / latest candle / pre-market high / VWAP, stop at the lowest price of the last 30 minutes, sell half at 2R and the rest at 3R, shares for your risk %. Track any ticker, and stocks you hold are added automatically. One tap sets price alerts at all four levels. Rules, not predictions: most runners fade |
| **✦ AI Radar** | Scans 45 AI-economy stocks (memory, chip equipment, AI chips, networking, power and data centers, quantum and space, AI software) for the price "fingerprint" NVIDIA, Micron, SanDisk, ASML, Western Digital, Palantir, AppLovin and Broadcom showed on the day their big runs began, then checks the earnings growth behind them. Animated radar, the legends' runs, theme heat map, and for each stock a score ring, a spider chart vs the legends and a "what if it repeated a legend's 12 months" chart |
| **Portfolio** | Trading 212 cash, value, open and realised P/L; gain or loss in % and money for today, 1 week, 1 month, this year, 1 year, 5 years and all time; a graph of money invested vs portfolio value over time; every position with its live rating and an exit check; allocation chart; add holdings by hand with their buy date |
| **News** | Headlines for your holdings and watchlist or the whole market, tagged #earnings, #analyst, #deal, #legal, #macro |

Every section has a **↻ refresh** button with the time it last updated. Refresh skips
the server's short-term cache (quotes 2 minutes, news 5, fundamentals 6 hours) and
fetches the newest data.

## Link Trading 212

1. In the Trading 212 app: **Settings → API (Beta) → Generate API key**.
2. Give it **read** permissions only (account data, portfolio). Leave order
   execution off. This site never places orders anyway.
3. Copy the key and secret (the secret is shown once).
4. In the dashboard open **Portfolio → Link Trading 212**, paste both, pick
   **Live** or **Practice**, and connect.

The key goes only to the server on your computer, which calls Trading 212
directly. Tick "Remember" and it is saved to `dashboard/.t212.json` (only your
user can read it, and git ignores it). On Windows, file permissions don't protect
it the same way, so keep the dashboard folder **inside your own user folder**, for
example `C:\Users\<you>\TraderDash` (`%USERPROFILE%\TraderDash`): not straight on
`C:\` (other accounts on the PC can read it there) and not in OneDrive (it would be
copied to the cloud). Or set it in the environment instead:

```bash
T212_API_KEY=... T212_API_SECRET=... T212_ENV=live python3 dashboard/server.py
```

The API works for Trading 212 **Invest** and **Stocks ISA** accounts (not CFD).

## Trading tools

| Tool | Where | What it does |
| --- | --- | --- |
| **Order ticket** | Stock page, Strong Buys cards | Shares sized to your risk % in your account currency (FX and pence converted), capped at your max position size and halved on an amber market. Shows cost, max loss, both targets, warnings (free cash, earnings, weak market, limit above price) and the exact steps for Trading 212. Copy it in one tap. Never sent anywhere |
| **Market mood** | Home, header chip | "Markets going up" (green), "mixed" (amber) or "going down" (red), from 5 signs: the S&P 500 and the Nasdaq 100 against their average of the last 2 months and of the last 10 months (50 and 200 trading days), and the fear gauge (VIX). Shown as "3 of 5 good signs". Long-term mode: keep your monthly plan; when red, buy in 2 or 3 parts. Swing mode: red puts new "Buy" signals on hold; amber halves the suggested size |
| **Earnings warning** | Every signal, position and ticket | Next report date (Nasdaq.com, US stocks). Within 7 days a buy becomes "Wait: earnings" |
| **Signal backtest** | Stock page | Replays the same buy rules over 5 years on that stock: % that hit 2R, win rate, average R per trade, hold time, running total |
| **Risk check** | Portfolio | Money lost if every stop hits (vs your max open risk), positions with no stop order in Trading 212, largest position, biggest sector, cash |
| **Stop column** | Portfolio | Your Trading 212 stop order, or a suggested trailing stop (highest close of 22 days minus 3 ATR) flagged "none set" |
| **Trade journal** | Portfolio | Closed trades from your Trading 212 history (first-in first-out): win rate, average win and loss, per-trade average, profit factor, hold time, by month |
| **Price alerts** | Bell icon, stock page, ticket | Alert above/below a price; checked every minute while the dashboard is open, with a browser notification |

Risk settings (Portfolio page): risk per trade %, max position %, max open risk %,
account size and currency when Trading 212 isn't linked. Give your Trading 212
API key the **orders: read** permission so the stop check can see your stop orders.

## How the rating works

Each stock earns points for: price above its 20, 50 and 200-day averages; the
50-day above the 200-day; RSI in the healthy 45 to 68 zone; MACD above its
signal and rising; up over 3 months; beating the S&P 500 over 3 months; and
an up day on above-average volume. The score is 0 to 100:

| Score | Rating |
| --- | --- |
| 78+ | Strong Buy |
| 60 to 77 | Buy |
| 40 to 59 | Hold |
| 22 to 39 | Sell |
| under 22 | Strong Sell |

A check that can't be computed yet (a recent listing has no 200-day average)
is left out rather than counted as failed. Relative strength is measured
against the stock's home index (S&P 500, FTSE 100, DAX, CAC 40, AEX...).
Each stock page lists every check it passed and failed, so nothing is hidden.

## Best moment to buy

| Verdict | Meaning |
| --- | --- |
| **Buy now: breakout** | Above the 20-day high on 1.3x+ normal volume (scaled to the time of day), score 55+, not stretched |
| **Buy zone: pullback** | An uptrend pulled back to its 20-day average: buying near support keeps the stop close |
| **Wait: extended** | Ran too far above the 20-day average or RSI above 72. Suggests a limit price, always below the market |
| **Wait: earnings** | A buy setup, but earnings are due within 7 days |
| **Watch: market going down** | A buy setup, but the market light is red |
| **Watch** | Trend fine, price between levels. Shows the pullback and breakout prices to wait for |
| **Avoid** | Downtrend (below the 50-day, which is below the 200-day) |

Stops sit 2 ATR (average daily range) below entry or under the 10-day low,
never more than 3 ATR or 15% away. Targets are 2x and 3x the risk. Position
size = (account × risk %) ÷ (entry − stop).

## Forecast, P/E and earnings

- **Forecast cone**: the last 6 months' price trend (halved and capped at about
  ±10% a year, since trends fade)
  projected 3 months ahead, with ranges from recent volatility: the darker band
  holds about 68% of outcomes, the lighter one 95%. It is a statistical range,
  not a prediction.
- **P/E, statistics, earnings, analyst targets**: Nasdaq.com's free data (estimates
  from Zacks), US-listed stocks only. P/E (TTM) = price / EPS of the last 4
  reported quarters. Forward P/E uses the analysts' EPS forecast for the next 4
  quarters. Free data doesn't include past EPS estimates, so earnings show
  reported EPS with year-over-year growth instead of "beat/miss".

## AI Radar

1. **Launch fingerprint.** For each legend: the first day of a confirmed uptrend
   (price above a rising 50-day average that is above the 200-day) before its best
   12 months. On that day it measures 9 traits: 3, 6 and 12-month returns, strength
   vs the S&P 500, distance from the 52-week high and the 200-day average, the
   50-day slope, the volume trend and volatility. The fingerprint is the median
   across the legends.
2. **Pattern match (0 to 100)**: how close a stock's traits are today.
3. **Growth (0 to 100)**: revenue and EPS growth, acceleration, forecast EPS growth,
   operating margin and analyst upside (needs at least 3 of these; otherwise
   counted as 35).
4. **Radar score** = 55% pattern + 45% growth.

The first scan takes about 2 minutes, then it is cached for 30 minutes. The
legends were chosen because they won, and the method has not been tested on
look-alikes that failed: use it as a research shortlist, not a buy list. These
stocks can fall 50% or more.

## Portfolio history

Built from your Trading 212 order history (loaded a few pages a minute, as the
API allows) and the buy dates of manual holdings, valued each day at the
closing price and converted to your account currency. "Money invested" is the
cost of the shares you hold. Period gains leave out money you add or withdraw,
so a deposit never shows up as profit.

## Libraries

Bundled in `dashboard/static/vendor` (no internet needed, nothing to install):

| Library | Used for | Licence |
| --- | --- | --- |
| [TradingView Lightweight Charts](https://github.com/tradingview/lightweight-charts) 4.2.3 | price charts (zoom, scroll, crosshair) | Apache 2.0, TradingView credit on the chart |
| [Apache ECharts](https://github.com/apache/echarts) 5.5.1 | market map, allocation donut | Apache 2.0 |
| [Lucide](https://github.com/lucide-icons/lucide) 0.460.0 | icons | ISC |
| [CountUp.js](https://github.com/inorganik/countUp.js) 2.8.0 | numbers that count up | MIT |
| [Inter](https://github.com/rsms/inter), [JetBrains Mono](https://github.com/JetBrains/JetBrainsMono) | fonts | SIL Open Font License |

Full licence texts: `dashboard/static/vendor/THIRD_PARTY_LICENSES.txt`. If a
library file is missing, the dashboard falls back to its built-in charts.

## Notes

- Market data comes from Yahoo Finance's public endpoints: free, unofficial,
  can be delayed or briefly unavailable.
- Ratings are rules applied to price data, not a forecast and not financial
  advice. Always check the chart and the news before you trade.
- The server listens on 127.0.0.1 and refuses requests from other websites, so
  nothing on the internet can read your portfolio through it. To open it from
  your phone on the same Wi-Fi, run `python3 dashboard/server.py --host 0.0.0.0`
  and browse to your computer's IP; anyone on that network could then see your
  portfolio, so only do this on a network you trust.
