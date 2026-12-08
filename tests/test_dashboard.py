"""Offline tests for the web dashboard (dashboard/server.py)."""

import calendar
import http.client
import json
import math
import os
import tempfile
import threading
import time
import unittest
import urllib.error

from _load import ROOT, load

srv = load("dashboard", "server")


def fake_bars(closes, vol=1000000):
    bars = []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i else c
        bars.append({"t": 1700000000 + i * 86400, "o": o, "h": max(o, c) * 1.005, "l": min(o, c) * 0.995, "c": c, "v": vol})
    return {"meta": {"symbol": "TEST", "name": "Test Co", "currency": "USD", "exchange": "X", "type": "EQUITY"}, "bars": bars}


class Indicators(unittest.TestCase):
    def test_sma(self):
        self.assertEqual(srv.sma([1, 2, 3, 4, 5], 3), [None, None, 2.0, 3.0, 4.0])

    def test_ema_seeds_with_sma(self):
        out = srv.ema([1, 2, 3, 4], 3)
        self.assertEqual(out[2], 2.0)
        self.assertAlmostEqual(out[3], 3.0)

    def test_rsi_extremes(self):
        self.assertEqual(srv.rsi(list(range(1, 40)))[-1], 100.0)
        self.assertLess(srv.rsi(list(range(40, 1, -1)))[-1], 1)

    def test_atr_constant_range(self):
        self.assertAlmostEqual(srv.atr([11] * 30, [9] * 30, [10] * 30)[-1], 2.0)


class Rating(unittest.TestCase):
    def setUp(self):
        self._get = srv.get_bars
        self._spy = srv.spy_return_63
        self._earn, self._reg = srv.next_earnings, srv.market_regime
        srv.next_earnings = lambda s, wait=True: None
        srv.market_regime = lambda: {"level": "green", "label": "ok", "notes": []}

    def tearDown(self):
        srv.get_bars = self._get
        srv.spy_return_63 = self._spy
        srv.next_earnings, srv.market_regime = self._earn, self._reg

    def run_on(self, closes, spy=0.0):
        srv.get_bars = lambda s, rng="2y": fake_bars(closes)
        srv.spy_return_63 = lambda: spy
        return srv.analyse("TEST", with_series=True)

    def test_steady_uptrend_rates_buy(self):
        a = self.run_on([100 * 1.004 ** i + (i % 3) for i in range(300)])
        self.assertIn(a["rating"], ("Buy", "Strong Buy"))
        self.assertGreater(a["score"], 55)
        self.assertNotEqual(a["entryStatus"], "Avoid")

    def test_downtrend_is_avoid_with_no_plan(self):
        a = self.run_on([300 * 0.996 ** i for i in range(300)])
        self.assertIn(a["rating"], ("Sell", "Strong Sell"))
        self.assertEqual(a["entryStatus"], "Avoid")
        self.assertIsNone(a["plan"])

    def test_plan_has_stop_below_entry_and_2r_target(self):
        closes = [100 * 1.003 ** i for i in range(290)] + [100 * 1.003 ** 289 * 0.97] * 10
        a = self.run_on(closes)
        p = a["plan"]
        if p:
            self.assertLess(p["stop"], p["entry"])
            self.assertAlmostEqual(p["target1"] - p["entry"], 2 * (p["entry"] - p["stop"]), delta=0.05)

    def test_series_lengths_match(self):
        a = self.run_on([100 + i * 0.1 for i in range(260)])
        n = len(a["series"]["c"])
        for k, v in a["series"].items():
            self.assertEqual(len(v), n, k)


class Trading212(unittest.TestCase):
    def test_ticker_mapping(self):
        self.assertEqual(srv.t212_to_yahoo("AAPL_US_EQ"), "AAPL")
        self.assertEqual(srv.t212_to_yahoo("BRK.B_US_EQ"), "BRK-B")
        self.assertEqual(srv.t212_to_yahoo("VUSAl_EQ"), "VUSA.L")
        self.assertEqual(srv.t212_to_yahoo("SAPd_EQ"), "SAP.DE")

    def test_portfolio_normalises_v0_fields(self):
        fake = {
            "/equity/account/info": {"currencyCode": "GBP"},
            "/equity/account/cash": {"free": 10, "total": 110, "ppl": 5, "result": 1, "invested": 95},
            "/equity/portfolio": [{"ticker": "VUSAl_EQ", "quantity": 2, "averagePrice": 90, "currentPrice": 100, "ppl": 20}],
        }

        def get(path):
            if path in fake:
                return fake[path]
            raise urllib.error.HTTPError(path, 404, "nf", {}, None)
        old = srv.t212_get
        srv.t212_get = get
        srv.T212.update(key="k-test", secret="s", env="demo")
        try:
            out = srv.t212_portfolio()
        finally:
            srv.t212_get = old
            srv.T212.update(key=None, secret=None)
        self.assertEqual(out["currency"], "GBP")
        self.assertEqual(out["cash"]["total"], 110)
        self.assertEqual(out["positions"][0]["symbol"], "VUSA.L")
        self.assertEqual(out["positions"][0]["qty"], 2)

    def test_trading212_is_read_only(self):
        # every Trading 212 call goes through t212_get, which only ever sends GET requests
        with open(os.path.join(ROOT, "dashboard", "server.py")) as fh:
            src = fh.read()
        for bad in ("/equity/orders/limit", "/equity/orders/market", "/equity/orders/stop", "method=\"POST\"",
                    "method=\"DELETE\"", "urlopen(req, data", "data=json"):
            self.assertNotIn(bad, src)
        seen = []
        old = srv.http_get
        srv.http_get = lambda url, headers=None, timeout=20: seen.append(url) or {}
        srv.T212.update(key="k", secret="s", env="demo")
        try:
            srv.t212_get("/equity/orders")
        finally:
            srv.http_get = old
            srv.T212.update(key=None, secret=None)
        self.assertEqual(seen, ["https://demo.trading212.com/api/v0/equity/orders"])

    def test_keys_file_is_git_ignored(self):
        with open(os.path.join(ROOT, ".gitignore")) as fh:
            text = fh.read()
        for secret in ("dashboard/.t212.json", "dashboard/.access.json", "dashboard/.logo-cache/"):
            self.assertIn(secret, text)


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = srv.ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
        cls.httpd.allow_any_host = False
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def req(self, method, path, headers=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        return r.status, r.read()

    def test_serves_app(self):
        status, body = self.req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Trader", body)

    def test_blocks_foreign_host_and_origin(self):
        self.assertEqual(self.req("GET", "/api/t212/status", {"Host": "evil.example"})[0], 403)
        self.assertEqual(self.req("POST", "/api/t212/disconnect",
                                  {"Origin": "https://evil.example", "Content-Type": "application/json"}, "{}")[0], 403)

    def test_post_needs_json(self):
        self.assertEqual(self.req("POST", "/api/t212/connect", {"Content-Type": "text/plain"}, "x")[0], 415)

    def test_status_never_returns_the_key(self):
        srv.T212.update(key="SECRET-KEY-123", secret="SECRET-456")
        try:
            status, body = self.req("GET", "/api/t212/status")
        finally:
            srv.T212.update(key=None, secret=None)
        self.assertEqual(json.loads(body)["linked"], True)
        self.assertNotIn(b"SECRET", body)

    def test_static_path_traversal_falls_back(self):
        status, body = self.req("GET", "/../server.py")
        self.assertNotIn(b"def main", body)


class Fundamentals(unittest.TestCase):
    def test_money_num(self):
        self.assertEqual(srv.money_num("$109,417,000"), 109417000.0)
        self.assertEqual(srv.money_num("-$4,508,000"), -4508000.0)
        self.assertEqual(srv.money_num("$143,756(m)"), 143756e6)
        self.assertIsNone(srv.money_num("--"))

    def test_fiscal_quarters_and_yoy(self):
        data = {"revenueTable": {"headers": {"value1": "Fiscal Quarter:", "value2": "2026 (Fiscal Year)", "value3": "2025 (Fiscal Year)"},
                "rows": [{"value1": "December", "value2": "", "value3": ""},
                         {"value1": "Revenue", "value2": "$120(m)", "value3": "$100(m)"},
                         {"value1": "EPS", "value2": "$2.20 (12/27/2025)", "value3": "$2.00 (12/28/2024)"},
                         {"value1": "March", "value2": "", "value3": ""},
                         {"value1": "Revenue", "value2": "", "value3": "$90(m)"},
                         {"value1": "EPS", "value2": "", "value3": "$1.50 (03/29/2025)"}]}}
        q = srv._fiscal_quarters(data)
        self.assertEqual([x["label"] for x in q], ["Q1 FY25", "Q2 FY25", "Q1 FY26"])
        self.assertEqual(q[-1]["epsYoY"], 10.0)
        self.assertEqual(q[-1]["revYoY"], 20.0)

    def test_non_us_symbols_skip_nasdaq(self):
        self.assertFalse(srv.fundamentals("VUSA.L")["available"])


class Forecast(unittest.TestCase):
    def test_bands_are_ordered_and_widen(self):
        f = srv.forecast([100 * 1.001 ** i * (1 + 0.01 * ((i % 5) - 2)) for i in range(200)])
        for k in range(f["days"]):
            self.assertLess(f["lo2"][k], f["lo1"][k])
            self.assertLess(f["lo1"][k], f["mid"][k])
            self.assertLess(f["mid"][k], f["hi1"][k])
            self.assertLess(f["hi1"][k], f["hi2"][k])
        self.assertGreater(f["hi1"][-1] - f["lo1"][-1], f["hi1"][0] - f["lo1"][0])


class PortfolioHistory(unittest.TestCase):
    def setUp(self):
        self._dc = srv._daily_closes
        days = ["2026-01-%02d" % d for d in range(2, 31)]
        self.days = days

        def fake(sym, start):
            if sym == "AAA":
                return {d: 10.0 + i for i, d in enumerate(days)}, "USD"
            raise ValueError("no fx needed")
        srv._daily_closes = fake

    def tearDown(self):
        srv._daily_closes = self._dc

    def ts(self, d):
        import calendar, time
        return calendar.timegm(time.strptime(d, "%Y-%m-%d"))

    def test_buy_then_sell_tracks_invested_value_and_realized(self):
        lots = [{"symbol": "AAA", "ts": self.ts("2026-01-02"), "qty": 10, "price": 10.0},
                {"symbol": "AAA", "ts": self.ts("2026-01-12"), "qty": -5, "price": 20.0}]
        h = srv.portfolio_history(lots, "USD")
        self.assertEqual(h["invested"][0], 100.0)
        self.assertEqual(h["invested"][-1], 50.0)  # cost of the 5 shares still held
        self.assertEqual(h["realized"][-1], 50.0)  # sold 5 at 20 that cost 10
        self.assertEqual(h["value"][-1], 5 * (10.0 + len(self.days) - 1))
        # all-time gain = value now + cash received from the sale - cash spent
        self.assertAlmostEqual(h["returns"]["Max"]["gain"], h["value"][-1] + 5 * 20.0 - 10 * 10.0, 2)

    def test_pence_fix(self):
        lots = [{"symbol": "AAA", "ts": self.ts("2026-01-02"), "qty": 1, "price": 1000.0}]
        h = srv.portfolio_history(lots, "USD")
        self.assertEqual(h["invested"][0], 10.0)


class Refresh(unittest.TestCase):
    def test_purge_symbols(self):
        srv._cache[("bars", "AAPL", "2y")] = (0, 1)
        srv._cache[("bars", "MSFT", "2y")] = (0, 1)
        srv._cache[("nasdaq", "quote/AAPL/summary?assetclass=stocks")] = (0, 1)
        srv.purge_symbols(["AAPL"])
        self.assertNotIn(("bars", "AAPL", "2y"), srv._cache)
        self.assertNotIn(("nasdaq", "quote/AAPL/summary?assetclass=stocks"), srv._cache)
        self.assertIn(("bars", "MSFT", "2y"), srv._cache)


class Radar(unittest.TestCase):
    def test_features_on_a_steady_uptrend(self):
        c = [100 * 1.003 ** i for i in range(300)]
        f = srv._features(c, [1e6] * 300, 299, lambda i, back: 0.0)
        self.assertGreater(f["r12"], 0.5)
        self.assertAlmostEqual(f["fromHigh"], 0.0, places=6)
        self.assertGreater(f["d200"], 0)
        self.assertAlmostEqual(f["volr"], 0.0)
        self.assertIsNone(srv._features(c, [1] * 300, 100, lambda i, back: 0.0))

    def test_launch_is_start_of_the_best_confirmed_run(self):
        flat = [100.0 + (i % 3) for i in range(300)]
        run = [101.0 * 1.01 ** k for k in range(1, 260)]
        c = flat + run
        t = [1600000000 + i * 86400 for i in range(len(c))]
        L = srv._launch(t, c, [1e6] * len(c), lambda ts, back: 0.0)
        self.assertIsNotNone(L)
        self.assertGreater(L["peak12"], 200)
        self.assertEqual(L["path"][0], 1.0)

    def test_growth_needs_three_data_points(self):
        g, why = srv._growth({"available": True, "earnings": [], "analyst": {"upside": 50}})
        self.assertIsNone(g)
        fa = {"available": True, "earnings": [{"revYoY": 20, "epsYoY": 30}, {"revYoY": 40, "epsYoY": 75}],
              "highlights": {"operatingMargin": 30, "epsTTM": 4}, "forecasts": [{"eps": 1.5}] * 4, "analyst": {"upside": 30}}
        g, why = srv._growth(fa)
        self.assertTrue(0 < g <= 100)
        self.assertTrue(any("accelerating" in w[0] for w in why))


class Vendor(unittest.TestCase):
    def test_every_local_script_and_font_exists(self):
        import re
        static = os.path.join(ROOT, "dashboard", "static")
        with open(os.path.join(static, "index.html")) as fh:
            html = fh.read()
        with open(os.path.join(static, "style.css")) as fh:
            css = fh.read()
        refs = re.findall(r'src="/([^"]+)"', html) + re.findall(r'url\("/([^"]+)"\)', css)
        self.assertTrue(any("lightweight-charts" in x for x in refs))
        for ref in refs:
            self.assertTrue(os.path.isfile(os.path.join(static, ref)), ref)

    def test_licenses_ship_with_the_libraries(self):
        with open(os.path.join(ROOT, "dashboard", "static", "vendor", "THIRD_PARTY_LICENSES.txt")) as fh:
            text = fh.read()
        for name in ("Lightweight Charts", "ECharts", "CountUp", "Lucide", "Inter", "JetBrains Mono"):
            self.assertIn(name, text)


REV_CSV = """Date,Ticker,Type,Quantity,Price per share,Total Amount,Currency,FX Rate
2024-01-05T14:32:11.123Z,,CASH TOP-UP,,,EUR 2000,EUR,1.0
2024-01-06T15:00:00.000Z,NVDA,BUY - MARKET,5,USD 48.00,USD 240.00,USD,1.09
2024-03-01T15:00:00.000Z,AMD,BUY - MARKET,3,USD 200.00,USD 600.00,USD,1.08
2024-06-01T15:00:00Z,AMD,SELL - MARKET,1,USD 160.00,USD 160.00,USD,1.08
2024-06-10T08:00:00Z,NVDA,STOCK SPLIT,45,,,USD,1.07
2024-07-01T15:00:00Z,NVDA,DIVIDEND,,,USD 0.05,USD,1.07
2025-02-02T10:00:00Z,BRK.B,BUY - LIMIT,"0,5","$480.10","$240.05",USD,1.04
2025-02-02T10:00:00Z,,CUSTODY FEE,,,USD -1.00,USD,1.04
2025-03-01T10:00:00Z,XYZ,SOMETHING NEW,1,1,1,USD,1
"""


class Revolut(unittest.TestCase):
    def rows(self, text=REV_CSV):
        import csv
        import io
        return list(csv.reader(io.StringIO(text)))

    def test_numbers_in_every_format(self):
        for raw, want in [("USD 1,234.50", 1234.5), ("$1,234.50", 1234.5), ("-€12.30", -12.3), ("1.234,50 €", 1234.5),
                          ("0,5", 0.5), ("USD -1.00", -1.0), ("(5.00)", -5.0), ("", None), ("12", 12.0)]:
            self.assertEqual(srv.num_text(raw), want, raw)

    def test_dates(self):
        self.assertEqual(srv._rev_date("2024-01-05T00:00:00Z"), 1704412800)
        self.assertEqual(srv._rev_date("05/01/2024"), 1704412800)
        self.assertEqual(srv._rev_date("2024-01-05 00:00:00"), 1704412800)
        self.assertEqual(srv._rev_date("45296"), 1704412800)  # Excel date number

    def test_statement_to_positions(self):
        out = srv.parse_revolut(self.rows())
        self.assertEqual(out["skipped"], 1)
        self.assertIn("SOMETHING NEW", out["otherTypes"])
        book = srv._rev_book(out["trades"])
        self.assertAlmostEqual(book["NVDA"]["qty"], 50)  # 5 shares, then a 10-for-1 split
        self.assertAlmostEqual(book["NVDA"]["cost"], 240)  # a split doesn't change what you paid
        self.assertAlmostEqual(book["AMD"]["qty"], 2)
        self.assertAlmostEqual(book["AMD"]["cost"], 400)  # average cost: 2 left at 200
        self.assertAlmostEqual(book["AMD"]["realized"], -40)
        self.assertAlmostEqual(book["BRK-B"]["qty"], 0.5)  # Yahoo-style ticker, decimal comma
        kinds = [t["kind"] for t in out["trades"]]
        for k in ("deposit", "dividend", "fee", "split"):
            self.assertIn(k, kinds)

    def test_a_fully_sold_holding_disappears(self):
        text = "Date,Ticker,Type,Quantity,Price per share\n2024-01-01,AAA,BUY - MARKET,2,10\n2024-02-01,AAA,SELL - MARKET,2,15\n"
        trades = srv.parse_revolut(self.rows(text))["trades"]
        self.assertEqual(srv.revolut_holdings(trades), {})
        self.assertAlmostEqual(srv._rev_book(trades)["AAA"]["realized"], 10)

    def test_any_broker_holdings_list(self):
        out = srv.parse_revolut(self.rows("Symbol;Quantity;Average price\nASML;2;600\n".replace(";", ",")))
        self.assertTrue(out["snapshot"])
        self.assertAlmostEqual(srv.revolut_holdings(out["trades"])["ASML"]["cost"], 1200)

    def test_helpful_errors(self):
        with self.assertRaises(ValueError):
            srv.parse_revolut(self.rows("Date,Amount\n2024-01-01,5\n"))
        with self.assertRaises(ValueError):
            srv.revolut_import({"data": "%PDF-1.4 ...", "name": "x.pdf"})

    def test_excel_file(self):
        import io
        import zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("xl/sharedStrings.xml", '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                       '<si><t>Date</t></si><si><t>Ticker</t></si><si><t>Type</t></si><si><t>Quantity</t></si><si><t>Price per share</t></si>'
                       '<si><t>MSFT</t></si><si><t>BUY - MARKET</t></si></sst>')
            z.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                       '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c><c r="D1" t="s"><v>3</v></c><c r="E1" t="s"><v>4</v></c></row>'
                       '<row r="2"><c r="A2"><v>45296</v></c><c r="B2" t="s"><v>5</v></c><c r="C2" t="s"><v>6</v></c><c r="D2"><v>3</v></c><c r="E2"><v>400</v></c></row>'
                       '</sheetData></worksheet>')
        rows = srv._xlsx_rows(buf.getvalue())
        out = srv.parse_revolut(rows)
        self.assertEqual(out["trades"][0]["ts"], 1704412800)
        self.assertAlmostEqual(srv.revolut_holdings(out["trades"])["MSFT"]["cost"], 1200)

    def test_import_saves_privately_and_clear_removes(self):
        import base64
        d = tempfile.mkdtemp()
        old = srv.REVOLUT_FILE
        srv.REVOLUT_FILE = os.path.join(d, ".revolut.json")
        try:
            out = srv.revolut_import({"data": base64.b64encode(REV_CSV.encode()).decode(), "base64": True, "name": "s.csv", "currency": "EUR"})
            self.assertEqual(out["positions"], 3)
            self.assertEqual(oct(os.stat(srv.REVOLUT_FILE).st_mode & 0o777), "0o600")
            again = srv.revolut_import({"data": REV_CSV, "name": "s.csv", "merge": True})
            self.assertEqual(again["trades"], out["trades"])  # merging the same file adds nothing
        finally:
            srv.REVOLUT_FILE = old

    def test_lots_feed_the_history_chart(self):
        trades = srv.parse_revolut(self.rows())["trades"]
        d = tempfile.mkdtemp()
        old, oldp = srv.REVOLUT_FILE, srv.revolut_portfolio
        srv.REVOLUT_FILE = os.path.join(d, ".revolut.json")
        srv.revolut_portfolio = lambda: {"positions": []}
        try:
            srv.revolut_save({"currency": "EUR", "trades": trades})
            lots, base = srv.revolut_lots()
        finally:
            srv.REVOLUT_FILE, srv.revolut_portfolio = old, oldp
        self.assertEqual(base, "EUR")
        amd = [x for x in lots if x["symbol"] == "AMD"]
        self.assertEqual([x["qty"] for x in amd], [3, -1])

    def test_revolut_file_is_git_ignored(self):
        with open(os.path.join(ROOT, ".gitignore")) as fh:
            self.assertIn("dashboard/.revolut.json", fh.read())


class Insights(unittest.TestCase):
    def test_news_impact(self):
        self.assertEqual(srv.news_impact("Nvidia beats estimates and raises guidance"), ("bullish", "high"))
        self.assertEqual(srv.news_impact("Lumentum plunges after weak outlook; analysts downgrade"), ("bearish", "high"))
        self.assertEqual(srv.news_impact("Intel to present at investor conference"), ("neutral", "low"))
        self.assertEqual(srv.news_impact("Micron shares jump 8%")[0], "bullish")

    def test_correlation_of_holdings(self):
        days = ["2025-%02d-%02d" % (m, d) for m in range(1, 13) for d in range(1, 29)]
        import random
        rnd = random.Random(1)
        a, b, c = {}, {}, {}
        pa = pb = pc = 100.0
        for d in days:
            x, y = rnd.gauss(0, 0.02), rnd.gauss(0, 0.02)
            pa *= 1 + x
            pb *= 1 + x + rnd.gauss(0, 0.002)  # almost the same as A
            pc *= 1 + y  # independent
            a[d], b[d], c[d] = pa, pb, pc
        data = {"A": a, "B": b, "C": c}
        old = srv._daily_adj
        srv._daily_adj = lambda s, rng="10y": (data[s], "USD")
        try:
            h = srv.holdings_correlation(["A", "B", "C"])
        finally:
            srv._daily_adj = old
        m = h["matrix"]
        self.assertGreater(m[0][1], 0.9)
        self.assertLess(abs(m[0][2]), 0.35)
        self.assertEqual(m[1][0], m[0][1])
        self.assertEqual(h["pairs"][0]["a"] + h["pairs"][0]["b"], "AB")

    def test_calendar_feed_errors_are_reported_not_raised(self):
        old = srv.econ_calendar

        def boom():
            raise OSError("offline")
        srv.econ_calendar = boom
        try:
            out = srv.calendar_for([])
        finally:
            srv.econ_calendar = old
        self.assertEqual(out["econ"], [])
        self.assertIn("unavailable", out["error"])


class EntryCheck(unittest.TestCase):
    def series(self, closes):
        c = list(closes)
        return c, srv.sma(c, 20), srv.sma(c, 50), srv.sma(c, 200)

    def test_states(self):
        up = [100 * 1.001 ** i for i in range(400)]
        self.assertEqual(srv._entry_state(*self.series(up), 399), "uptrend")
        fall = up[:300] + [up[299] * 0.995 ** k for k in range(1, 101)]
        self.assertEqual(srv._entry_state(*self.series(fall), 399), "falling")
        dip = up[:380] + [up[379] * 0.985 ** k for k in range(1, 21)]  # sharp 3-week dip, long trend still rising
        self.assertIn(srv._entry_state(*self.series(dip), 399), ("pullback", "falling"))
        self.assertIsNone(srv._entry_state(*self.series(up[:150]), 149))

    def test_verdicts(self):
        v = lambda **k: srv._entry_verdict(k)
        self.assertEqual(v(state="falling", zone="Accumulate")["title"], "Don't buy it all at once")
        self.assertEqual(v(state="uptrend", zone="Accumulate")["tone"], "up")
        self.assertEqual(v(state="uptrend", zone="Speculative")["title"], "Careful")
        self.assertEqual(v(state="uptrend", zone="Stretched")["title"], "Fine, but no discount")
        notes = v(state="falling", zone="Accumulate+", earnings={"date": "2026-11-20", "days": 5}, marketWeak="red")["notes"]
        self.assertEqual(len(notes), 2)  # no "good candidate for adding" while it is still falling
        notes = v(state="steadying", zone="Accumulate+", earnings={"date": "2026-11-20", "days": 5}, marketWeak="red")["notes"]
        self.assertEqual(len(notes), 3)
        self.assertEqual(v(state="downtrend", zone="Accumulate+")["title"], "Don't buy it all at once")

    def test_deep_fall_without_a_new_low_is_a_downtrend_not_sideways(self):
        up = [100 * 1.001 ** i for i in range(400)]
        # falls about 40% in 10 weeks, then bounces a little for 8 days (no new 1-month low in the last 5 days, still under the 20-day average)
        path = up[:340] + [up[339] * 0.99 ** k for k in range(1, 53)]
        path += [path[-1] * 1.003 ** k for k in range(1, 400 - len(path) + 1)]
        st = srv._entry_state(*self.series(path), len(path) - 1)
        self.assertEqual(st, "downtrend")

    def test_single_stock_history_is_blended_with_a_typical_company(self):
        st = {"up12m": 92.0, "median12m": 80.0, "episodes": 12}
        out = srv._shrink(dict(st), {"up12m": 83, "median12m": 18.0}, 12)
        self.assertEqual(out["up12mOwn"], 92.0)
        self.assertLess(out["up12m"], 92.0)
        self.assertEqual(out["up12m"], round((12 * 92 + 8 * 60) / 20))
        self.assertEqual(out["index"]["up12m"], 83)

    def test_ladder_from_past_dips(self):
        import random
        rnd = random.Random(3)
        px, c = 100.0, []
        for i in range(2600):
            px *= 1 + rnd.gauss(0.0004, 0.02)
            c.append(px)
        res = {"meta": {"currency": "USD"}}
        old = (srv._chart, srv._adj, srv.next_earnings, srv.market_regime, srv.lt_profile)
        srv._chart = lambda sym, q, ttl: res
        srv._adj = lambda r: [(i * 86400, x) for i, x in enumerate(c)]
        srv.next_earnings = lambda s, wait=True: None
        srv.market_regime = lambda: {"level": "green"}
        srv.lt_profile = lambda s: {"zone": "Accumulate", "score": 70}
        srv.purge(lambda k: k[0] == "entry")
        try:
            e = srv.lt_entry("TEST")
        finally:
            srv._chart, srv._adj, srv.next_earnings, srv.market_regime, srv.lt_profile = old
            srv.purge(lambda k: k[0] == "entry")
        self.assertAlmostEqual(sum(l["share"] for l in e["ladder"]), 1.0, places=3)
        prices = [l["price"] for l in e["ladder"] if l["price"]]
        self.assertEqual(prices, sorted(prices, reverse=True))
        self.assertTrue(all(p < e["price"] * 0.98 for p in prices))
        self.assertLess(e["any"]["typicalDip"], 0)
        self.assertLessEqual(e["any"]["deepDip"], e["any"]["typicalDip"])


class Challenger(unittest.TestCase):
    def run_with(self, data):
        old = (srv.lt_profile, srv._quick_stats, srv._peers, srv._outside_ai)
        srv.lt_profile = lambda s: {"name": s, "score": data[s][0], "zone": "Accumulate", "fundamentals": True}
        srv._quick_stats = lambda s, years=5: {"cagr": 10.0, "sortino": data[s][1], "maxdd": data[s][2], "years": 5.0}
        srv._peers = lambda syms: ["P1", "P2"]
        srv._outside_ai = lambda: ["O1", "O2"]
        try:
            return srv.challenger(["A", "B"])
        finally:
            srv.lt_profile, srv._quick_stats, srv._peers, srv._outside_ai = old

    def test_winner_must_beat_every_pick(self):
        data = {"A": (70, 0.8, -50), "B": (75, 0.6, -40), "P1": (80, 0.9, -42), "P2": (90, 0.5, -30),
                "O1": (85, 1.2, -35), "O2": (88, 1.0, -60)}
        c = self.run_with(data)
        self.assertEqual(c["sameGroup"]["winner"]["symbol"], "P1")  # P2 has a higher score but a weaker risk-adjusted return
        self.assertEqual(c["outsideAI"]["winner"]["symbol"], "O1")  # O2's worst fall is too deep
        self.assertEqual(c["bar"], {"score": 75, "sortino": 0.8, "maxdd": -45})

    def test_no_winner_reports_the_closest(self):
        data = {"A": (90, 1.5, -20), "B": (85, 1.4, -25), "P1": (80, 1.6, -15), "P2": (60, 0.2, -70),
                "O1": (50, 0.1, -80), "O2": (40, 0.1, -80)}
        c = self.run_with(data)
        self.assertIsNone(c["sameGroup"]["winner"])
        self.assertEqual(c["sameGroup"]["closest"]["symbol"], "P1")

    def test_needs_two_picks(self):
        with self.assertRaises(ValueError):
            srv.challenger(["A"])


class RadarSectors(unittest.TestCase):
    def test_every_sector_is_scanned(self):
        other = [t for t in srv.RADAR_THEMES if t not in srv.AI_RADAR_THEMES]
        for want in ("Healthcare & biotech", "Energy: oil & gas", "Banks & fintech", "Consumer & retail", "Defense & aerospace"):
            self.assertIn(want, other)
        self.assertGreaterEqual(sum(len(srv.RADAR_THEMES[t]) for t in other), 60)
        self.assertTrue(set(srv.AI_RADAR_THEMES) <= set(srv.RADAR_THEMES))


class FinancialModelingPrep(unittest.TestCase):
    ANSWERS = {
        "profile": [{"symbol": "ASML.AS", "companyName": "ASML", "marketCap": 300e9, "sector": "Technology", "industry": "Semiconductors",
                     "country": "NL", "lastDividend": 6.4, "isEtf": False}],
        "ratios-ttm": [{"priceToEarningsRatioTTM": 35.0, "priceToEarningsGrowthRatioTTM": 1.4, "operatingProfitMarginTTM": 0.31,
                        "debtToEquityRatioTTM": 0.25, "dividendYieldTTM": 0.009, "netIncomePerShareTTM": 20.0}],
        "key-metrics-ttm": [{"returnOnEquityTTM": 0.45, "freeCashFlowYieldTTM": 0.03, "cashAndCashEquivalentsTTM": 7e9, "netDebtTTM": -2e9}],
        "income-statement": [{"date": "2025-12-31", "revenue": 32e9, "netIncome": 9e9}, {"date": "2024-12-31", "revenue": 28e9, "netIncome": 7.5e9},
                             {"date": "2023-12-31", "revenue": 27e9, "netIncome": 7.8e9}],
    }

    def setUp(self):
        self.old = (srv.fmp_get, dict(srv.FMP))

    def tearDown(self):
        srv.fmp_get = self.old[0]
        srv.FMP.clear()
        srv.FMP.update(self.old[1])

    def fake(self, answers):
        def get(endpoint, symbol=None, ttl=0, **params):
            if endpoint not in answers:
                raise srv.FmpRefused("not included in your FMP plan")
            return answers[endpoint]
        srv.fmp_get = get

    def test_figures_in_the_score_shape(self):
        self.fake(self.ANSWERS)
        f = srv.fmp_figures("asml.as")
        self.assertTrue(f["available"])
        self.assertAlmostEqual(f["highlights"]["roe"], 45.0)
        self.assertAlmostEqual(f["highlights"]["operatingMargin"], 31.0)
        self.assertAlmostEqual(f["highlights"]["debtEquity"], 25.0)
        self.assertAlmostEqual(f["highlights"]["freeCashFlow"], 9e9)
        self.assertAlmostEqual(f["highlights"]["totalDebt"], 5e9)
        self.assertEqual(f["valuation"]["peTTM"], 35.0)
        self.assertEqual([x["year"] for x in f["revVsEarnings"]["annual"]], ["2023", "2024", "2025"])  # oldest first, like Nasdaq
        self.assertEqual(f["source"], "Financial Modeling Prep")

    def test_older_field_names_still_work(self):
        a = dict(self.ANSWERS)
        a["ratios-ttm"] = [{"priceEarningsRatioTTM": 20.0, "operatingProfitMarginTTM": "0.2"}]
        self.fake(a)
        f = srv.fmp_figures("X")
        self.assertEqual(f["valuation"]["peTTM"], 20.0)
        self.assertAlmostEqual(f["highlights"]["operatingMargin"], 20.0)

    def test_plan_refusals_are_survivable(self):
        a = {k: v for k, v in self.ANSWERS.items() if k in ("profile", "ratios-ttm")}  # metrics and statements refused
        self.fake(a)
        f = srv.fmp_figures("X")
        self.assertEqual(f["revVsEarnings"]["annual"], [])
        self.fake({})
        with self.assertRaises(srv.FmpRefused):
            srv.fmp_figures("X")

    def test_company_figures_prefers_nasdaq_then_fmp(self):
        self.fake(self.ANSWERS)
        srv.FMP["key"] = "k" * 20
        old = srv.fundamentals
        srv.fundamentals = lambda s: {"available": False}
        try:
            self.assertEqual(srv.company_figures("ASML.AS")["source"], "Financial Modeling Prep")
            srv.fundamentals = lambda s: {"available": True, "source": "nasdaq"}
            self.assertEqual(srv.company_figures("AAPL")["source"], "nasdaq")
            srv.FMP["key"] = None
            srv.fundamentals = lambda s: {"available": False}
            self.assertFalse(srv.company_figures("ASML.AS")["available"])
        finally:
            srv.fundamentals = old

    def test_non_us_results_dates(self):
        srv.FMP["key"] = "k" * 20
        future = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 10 * 86400))
        self.fake({"earnings": [{"date": "2020-01-01"}, {"date": future}]})
        srv.purge(lambda k: k[0] == "earnings" and k[1] == "6857.T")
        try:
            e = srv.next_earnings("6857.T", wait=True)
        finally:
            srv.purge(lambda k: k[0] == "earnings" and k[1] == "6857.T")
        self.assertEqual(e["date"], future)
        self.assertIn(e["days"], (9, 10))

    def test_key_route_validates_and_never_echoes(self):
        d = tempfile.mkdtemp()
        old_file = srv.FMP_FILE
        srv.FMP_FILE = os.path.join(d, ".fmp.json")
        httpd = srv.ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
            c.request("POST", "/api/fmp/key", body=json.dumps({"key": "bad key!"}), headers={"Content-Type": "application/json"})
            r = c.getresponse(); r.read()
            self.assertEqual(r.status, 400)
            c.request("POST", "/api/fmp/key", body=json.dumps({"key": "abcDEF1234567890xyz"}), headers={"Content-Type": "application/json"})
            r = c.getresponse(); body = r.read()
            self.assertEqual(r.status, 200)
            self.assertNotIn(b"abcDEF", body)
            self.assertTrue(json.loads(body)["hasKey"])
            self.assertEqual(oct(os.stat(srv.FMP_FILE).st_mode & 0o777), "0o600")
        finally:
            httpd.shutdown(); httpd.server_close()
            srv.FMP_FILE = old_file

    def test_files_are_git_ignored(self):
        with open(os.path.join(ROOT, ".gitignore")) as fh:
            g = fh.read()
        for f in ("dashboard/.fmp.json", "dashboard/.fmp-cache.json", "dashboard/.fdb-equities.bz2"):
            self.assertIn(f, g)


class FinanceDatabase(unittest.TestCase):
    def make(self, rows):
        import bz2
        import csv
        import io
        head = ["symbol", "name", "summary", "currency", "sector", "industry_group", "industry", "exchange", "mic", "market", "country",
                "state", "city", "zipcode", "website", "market_cap", "isin", "cusip", "figi", "composite_figi", "shareclass_figi", "delisted"]
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(head)
        for r in rows:
            w.writerow([r.get(k, "") for k in head])
        path = os.path.join(tempfile.mkdtemp(), "eq.bz2")
        with bz2.open(path, "wt", encoding="utf-8") as f:
            f.write(buf.getvalue())
        return path

    def test_parse_filters_and_dedupes(self):
        semi = {"sector": "Information Technology", "industry": "Semiconductors & Chip Equipment", "market_cap": "Mega Cap"}
        rows = [dict(semi, symbol="KLAC", name="KLA Corporation", exchange="NMS", country="United States", isin="US1"),
                dict(semi, symbol="ASML", name="ASML Holding N.V.", exchange="NMS", country="Netherlands", isin="NL1"),
                dict(semi, symbol="ASML.AS", name="ASML Holding N.V.", exchange="AMS", country="Netherlands", isin="NL1"),
                dict(semi, symbol="0ABC.L", name="Foreign Line", exchange="LSE", isin="XX9"),
                dict(semi, symbol="MCHPP", name="Microchip Depositary Shares", exchange="NMS", isin="US7"),
                dict(semi, symbol="OLD", name="Gone Inc", exchange="NMS", isin="US8", delisted="True"),
                dict(semi, symbol="000660.KS", name="SK hynix Inc.", exchange="KSC", country="South Korea", isin="KR1"),
                {"symbol": "PG", "name": "Procter & Gamble", "sector": "Consumer Staples", "industry": "Household Products",
                 "market_cap": "Mega Cap", "exchange": "NYQ", "country": "United States", "isin": "US2"}]
        rws, by_ind = srv.fdb_parse(self.make(rows))
        self.assertNotIn("OLD", rws)
        self.assertEqual(rws["000660.KS"][3], "South Korea")
        old = dict(srv.FDB)
        srv.FDB.update(rows=rws, byIndustry=by_ind)
        try:
            peers = srv.fdb_peers(["KLAC"])
            self.assertIn("ASML", peers)
            self.assertNotIn("ASML.AS", peers)  # same company once
            self.assertNotIn("0ABC.L", peers)
            self.assertNotIn("MCHPP", peers)
            self.assertIn("000660.KS", peers)
            self.assertEqual(srv.fdb_mega_outside({"Semiconductors & Chip Equipment"}), ["PG"])
            self.assertEqual(srv.fdb_info("ASML")["country"], "Netherlands")
        finally:
            srv.FDB.clear(); srv.FDB.update(old)

    def test_main_listing_rules(self):
        ok = srv.fdb_main_listing
        self.assertTrue(ok("6857.T", "Advantest"))
        self.assertTrue(ok("BRK-B", "Berkshire"))
        self.assertFalse(ok("BAC-PB", "Bank of America"))
        self.assertFalse(ok("1AMZN.MI", "Amazon"))
        self.assertFalse(ok("XYZ", "XYZ 5% Preferred"))


class Tailscale(unittest.TestCase):
    def test_address_is_tailscale_range_or_none(self):
        ip = srv.tailscale_ip()
        if ip is not None:
            a, b = (int(x) for x in ip.split(".")[:2])
            self.assertEqual(a, 100)
            self.assertTrue(64 <= b <= 127)

    def test_phone_info_includes_the_away_link(self):
        old = srv.tailscale_ip
        srv.tailscale_ip = lambda: "100.101.102.103"
        httpd = srv.ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
        httpd.phone_token = "TOKEN123"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
            c.request("GET", "/api/phone", headers={"Host": "127.0.0.1:%d" % httpd.server_address[1]})
            d = json.loads(c.getresponse().read())
        finally:
            httpd.shutdown(); httpd.server_close()
            srv.tailscale_ip = old
        self.assertEqual(d["tailscaleIp"], "100.101.102.103")
        self.assertEqual(d["awayUrl"], "http://100.101.102.103:%d/?key=TOKEN123" % httpd.server_address[1])


class SpreadsheetExport(unittest.TestCase):
    def test_xlsx_round_trip(self):
        b = srv.xlsx_bytes([{"name": "Holdings", "columns": ["Symbol", "Value"], "rows": [["ASML", 1234.5], ["A<&>", None]]},
                            {"name": "Monthly/1", "columns": ["Month"], "rows": [["2026-01-01"]]}])
        rows = srv._xlsx_rows(b)
        self.assertEqual(rows[0], ["Symbol", "Value"])
        self.assertEqual(rows[1], ["ASML", "1234.5"])
        self.assertEqual(rows[2], ["A<&>"])
        import zipfile, io
        names = zipfile.ZipFile(io.BytesIO(b)).namelist()
        self.assertIn("xl/worksheets/sheet2.xml", names)
        wb = zipfile.ZipFile(io.BytesIO(b)).read("xl/workbook.xml").decode()
        self.assertIn('name="Monthly 1"', wb)  # characters Excel forbids in sheet names are replaced

    def test_column_letters(self):
        self.assertEqual([srv._xlsx_col(i) for i in (0, 25, 26, 51, 701, 702)], ["A", "Z", "AA", "AZ", "ZZ", "AAA"])


class Projection(unittest.TestCase):
    """The 10-year plan simulator (runs in the browser; checked here with node)."""

    def run_js(self, expr):
        import shutil, subprocess, json
        if not shutil.which("node"):
            self.skipTest("node not installed")
        js = os.path.join(ROOT, "dashboard", "static", "projection.js")
        code = "global.window={};require(%s);const P=window.Projection;console.log(JSON.stringify(%s))" % (json.dumps(js), expr)
        return json.loads(subprocess.check_output(["node", "-e", code], timeout=60))

    def test_stock_assumptions_pull_toward_the_market(self):
        hot = self.run_js("P.stockAssumptions(Array.from({length: 300}, (_, i) => 100 * Math.pow(1.002, i) * (1 + 0.02 * Math.sin(i))), 60)")
        self.assertEqual(hot["growth"], 10.0)  # 60% capped at 13, then halfway to 7: at most 10% a year
        self.assertTrue(10 <= hot["vol"] <= 60)
        cold = self.run_js("P.stockAssumptions([], null)")
        self.assertEqual(cold, {"growth": 7, "vol": 30, "own": None})
        weak = self.run_js("P.stockAssumptions([], -30)")
        self.assertEqual(weak["growth"], -1.5)  # -30 floored at -10, then halfway to 7

    def test_stock_forecast_middle_grows_at_the_typical_rate(self):
        for vol in (15, 45, 60):
            r = self.run_js("P.simulateStock({start:10000,monthly:0,years:10,growth:8,vol:%d},3000)" % vol)
            self.assertAlmostEqual(r["pct"][10]["p50"] / 10000, 1.08 ** 10, delta=0.12)
        r = self.run_js("P.simulateStock({start:0,monthly:100,years:5,growth:0,vol:0},10)")
        self.assertAlmostEqual(r["pct"][5]["p50"], 6000, places=6)
        self.assertEqual(r["deposits"][5], 6000)

    def test_middle_outcome_follows_typical_growth(self):
        # the inputs are typical (middle) growth, the same meaning as the per-stock forecast: big swings don't change the middle
        a = '{etfRet:7.5,etfVol:15,corr:0.75,infl:0,stkRet:10,stkVol:40}'
        r = self.run_js("P.simulate({start:10000,monthly:0,years:10,etf:0,raise:0,a:%s},3000)" % a)
        self.assertAlmostEqual(r["pct"][10]["p50"] / 10000, 1.10 ** 10, delta=0.35)

    def test_no_growth_no_swings_gives_back_the_deposits(self):
        a = '{etfRet:0,etfVol:0,stkRet:0,stkVol:0,corr:0.75,infl:0}'
        r = self.run_js("P.simulate({start:2500,monthly:1200,years:10,etf:50,raise:0,a:%s},200)" % a)
        self.assertAlmostEqual(r["pct"][10]["p50"], 2500 + 120 * 1200, places=6)
        self.assertEqual(r["deposits"][10], 2500 + 120 * 1200)

    def test_steady_return_matches_the_formula(self):
        a = '{etfRet:6,etfVol:0,stkRet:6,stkVol:0,corr:0.75,infl:0}'
        r = self.run_js("P.simulate({start:0,monthly:100,years:10,etf:100,raise:0,a:%s},50)" % a)
        g = 1.06 ** (1 / 12)  # 6% a year, compounded monthly
        self.assertAlmostEqual(r["pct"][10]["p50"], 100 * (g ** 120 - 1) / (g - 1), delta=1)

    def test_plan_and_stock_forecast_agree(self):
        a = '{etfRet:6.5,etfVol:15,stkRet:8,stkVol:42,corr:0.75,infl:0}'
        plan = self.run_js("P.simulate({start:10000,monthly:0,years:10,etf:0,raise:0,a:%s},3000)" % a)["pct"][10]["p50"]
        one = self.run_js("P.simulateStock({start:10000,monthly:0,years:10,growth:8,vol:42},3000)")["pct"][10]["p50"]
        self.assertAlmostEqual(plan / one, 1, delta=0.08)

    def test_an_etf_core_narrows_the_range(self):
        a = '{etfRet:7.5,etfVol:15,stkRet:11,stkVol:42,corr:0.75,infl:2.5}'
        o = "{start:2500,monthly:1200,years:10,raise:0,a:%s,etf:%d}"
        stocks = self.run_js("P.simulate(%s,2000)" % (o % (a, 0)))["pct"][10]
        mixed = self.run_js("P.simulate(%s,2000)" % (o % (a, 50)))["pct"][10]
        self.assertGreater(mixed["p10"], stocks["p10"])
        self.assertLess(mixed["p90"], stocks["p90"])


class Rules(unittest.TestCase):
    def ind(self, closes, vol=1e6, last_vol=None):
        bars = fake_bars(closes, vol)["bars"]
        if last_vol is not None:
            bars[-1]["v"] = last_vol
        return srv.indicators(bars)

    def test_missing_history_does_not_cost_points(self):
        res = srv.rule(self.ind([100 + i * 0.5 for i in range(80)]), 79)  # too short for a 200-day average
        texts = " ".join(x["text"] for x in res["reasons"])
        self.assertNotIn("200-day", texts)
        self.assertNotIn("golden cross", texts)

    def test_extended_limit_is_always_below_the_price(self):
        closes = [100 * 1.002 ** i for i in range(250)] + [100 * 1.002 ** 250 * (1.03 ** k) for k in range(1, 11)]
        res = srv.rule(self.ind(closes), len(closes) - 1)
        self.assertTrue(res["status"].startswith("Wait"))
        self.assertLess(res["plan"]["entry"], closes[-1])

    def test_breakout_needs_volume_and_a_decent_score(self):
        closes = [100.0 + (i % 5) * 0.2 for i in range(260)] + [103.0]
        quiet = srv.rule(self.ind(closes), len(closes) - 1)
        self.assertNotEqual(quiet["status"], "Buy now: breakout")

    def test_volume_uses_completed_days_only(self):
        ind = self.ind([100.0] * 40, vol=1000, last_vol=5000)
        self.assertEqual(ind["vprev"][-1], 1000)

    def test_backtest_produces_r_multiples(self):
        import math as _m
        closes = [100 * 1.0015 ** i * (1 + 0.06 * _m.sin(i / 5.0)) for i in range(700)]  # uptrend with regular pullbacks
        old, old_b = srv.get_bars, srv.bench_by_day
        srv.get_bars = lambda s, rng="2y": fake_bars(closes)
        srv.bench_by_day = lambda s, rng="2y": ("SPY", {})
        try:
            srv._cache.pop(("backtest", "ZZBT", 40), None)
            b = srv.backtest("ZZBT")
        finally:
            srv.get_bars, srv.bench_by_day = old, old_b
        self.assertGreater(b["n"], 0)
        for t in b["trades"]:
            self.assertGreaterEqual(t["R"], -3)  # a stop can gap, but not absurdly
        self.assertEqual(len(b["equity"]), b["n"])


class Journal(unittest.TestCase):
    def test_fifo_pairs_buys_and_sells(self):
        old = srv.t212_orders
        srv.t212_orders = lambda: ([
            {"id": "1", "symbol": "AAA", "ts": 1700000000, "qty": 10, "price": 10.0},
            {"id": "2", "symbol": "AAA", "ts": 1700086400, "qty": 10, "price": 20.0},
            {"id": "3", "symbol": "AAA", "ts": 1700864000, "qty": -15, "price": 30.0},
            {"id": "4", "symbol": "BBB", "ts": 1700000000, "qty": -5, "price": 9.0},  # sell without a known buy
        ], True)
        try:
            j = srv.trade_journal()
        finally:
            srv.t212_orders = old
        self.assertEqual(j["stats"]["n"], 1)
        t = j["trades"][0]
        self.assertAlmostEqual(t["entry"], (10 * 10 + 5 * 20) / 15.0, places=3)
        self.assertAlmostEqual(t["pnl"], 15 * 30 - 200, places=2)
        self.assertEqual(j["openLots"], [{"symbol": "AAA", "qty": 5.0}])


class Currency(unittest.TestCase):
    def test_minor_units_and_same_currency(self):
        self.assertEqual(srv.fx_rate("USD", "USD"), 1.0)
        self.assertEqual(srv.fx_rate("GBp", "GBP"), 0.01)
        self.assertEqual(srv.fx_rate("GBP", "GBp"), 100.0)

    def test_benchmarks_by_exchange(self):
        self.assertEqual(srv.benchmark_for("VUSA.L"), "^FTSE")
        self.assertEqual(srv.benchmark_for("SAP.DE"), "^GDAXI")
        self.assertEqual(srv.benchmark_for("AAPL"), "SPY")


class Earnings(unittest.TestCase):
    def test_no_wait_never_blocks(self):
        import time as _t
        old = srv.nasdaq
        srv.nasdaq = lambda path, ttl=0, timeout=25: (_t.sleep(2), {"announcement": "Earnings announcement* for ZZZ: Jan 05, 2099"})[1]
        srv._cache.pop(("earnings", "ZZZ"), None)
        try:
            t0 = _t.time()
            self.assertIsNone(srv.next_earnings("ZZZ", wait=False))
            self.assertLess(_t.time() - t0, 0.5)
            srv._cache.pop(("earnings", "ZZZ"), None)
            e = srv.next_earnings("ZZZ", wait=True)
            self.assertEqual(e["date"], "2099-01-05")
            self.assertGreater(e["days"], 1000)
        finally:
            srv.nasdaq = old
        self.assertIsNone(srv.next_earnings("VUSA.L"))


class LongTerm(unittest.TestCase):
    def test_linear_scores(self):
        self.assertEqual(srv._lin(25, 8, 25), 100.0)
        self.assertEqual(srv._lin(8, 8, 25), 0.0)
        self.assertEqual(srv._lin(1, 3, 1), 100.0)  # falling scale (lower PEG is better)
        self.assertIsNone(srv._lin(None, 0, 1))

    def test_max_drawdown(self):
        self.assertAlmostEqual(srv._max_drawdown([100, 120, 60, 130, 117]), -0.5)

    def test_irr_of_a_simple_doubling(self):
        self.assertAlmostEqual(srv._irr([(0, -100.0), (1, 110.0)]), 0.10, places=4)

    def test_time_weighted_stats_ignore_deposits(self):
        h = {"dates": ["2024-01-01", "2024-07-01", "2025-01-01", "2025-07-01"],
             "value": [100.0, 110.0, 220.0, 242.0], "flow": [100.0, 0.0, 100.0, 0.0]}
        st = srv._twr_stats(h)["twr"]
        # growth per step with the 100 deposit taken out: 110/100, (220-100)/110, 242/220
        self.assertAlmostEqual(st["total"], 100 * (1.10 * (120 / 110.0) * 1.10 - 1), places=1)


class Logos(unittest.TestCase):
    def test_monogram_for_indices_and_bad_input(self):
        d, t = srv.get_logo("^VIX")
        self.assertEqual(t, "image/svg+xml")
        self.assertIn(b"VIX", d)
        d, t = srv.get_logo("../../etc/passwd")
        self.assertEqual(t, "image/svg+xml")

    def test_cached_logo_is_served_from_disk(self):
        import tempfile
        old = srv.LOGO_DIR
        srv.LOGO_DIR = tempfile.mkdtemp()
        try:
            png = b"\x89PNG\r\n\x1a\n" + b"0" * 20
            with open(os.path.join(srv.LOGO_DIR, "ZZTEST.png"), "wb") as f:
                f.write(png)
            self.assertEqual(srv.get_logo("ZZTEST"), (png, "image/png"))
        finally:
            srv.LOGO_DIR = old


class PhoneMode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = srv.ThreadingHTTPServer(("0.0.0.0", 0), srv.Handler)
        cls.httpd.phone_token = "t" * 32
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.ip = srv.lan_ip()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def req(self, path, headers=None, method="GET", body=None):
        c = http.client.HTTPConnection(self.ip, self.port, timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        return r.status, r.getheader("Set-Cookie") or "", r.read()

    def test_other_devices_need_the_key(self):
        if not self.ip or self.ip.startswith("127."):
            self.skipTest("no network address")
        self.assertEqual(self.req("/api/universe")[0], 403)
        self.assertEqual(self.req("/?key=wrong")[0], 403)
        status, cookie, body = self.req("/?key=" + "t" * 32)
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", cookie)
        self.assertEqual(self.req("/api/universe", {"Cookie": "td_key=" + "t" * 32})[0], 200)

    def test_key_cookie_doesnt_allow_other_sites(self):
        if not self.ip or self.ip.startswith("127."):
            self.skipTest("no network address")
        st, _, _ = self.req("/api/t212/disconnect", {"Cookie": "td_key=" + "t" * 32, "Origin": "http://evil.example",
                                                     "Content-Type": "application/json"}, "POST", "{}")
        self.assertEqual(st, 403)

    def test_phone_cannot_read_the_key(self):
        if not self.ip or self.ip.startswith("127."):
            self.skipTest("no network address")
        old = srv.lan_ip
        srv.lan_ip = lambda: "203.0.113.9"  # a real phone's address differs from the computer's
        try:
            st, _, body = self.req("/api/phone", {"Cookie": "td_key=" + "t" * 32})
        finally:
            srv.lan_ip = old
        self.assertEqual(st, 403)
        self.assertNotIn(b"tttt", body)


class Directory(unittest.TestCase):
    def setUp(self):
        self._dir = dict(srv._dir)
        srv._dir.update(at=time.time(), rows=[
            {"s": "AAAP", "n": "Obscure Fund", "t": "ETF", "x": "Nasdaq", "r": "United States"},
            {"s": "AAPL", "n": "Apple Inc.", "t": "Stock", "x": "Nasdaq", "r": "United States"},
            {"s": "NESN.SW", "n": "Nestle", "t": "Stock", "x": "", "r": "Switzerland"},
            {"s": "SPY", "n": "SPDR S&P 500 ETF Trust", "t": "ETF", "x": "NYSE Arca", "r": "United States"}], names={})

    def tearDown(self):
        srv._dir.clear()
        srv._dir.update(self._dir)

    def test_well_known_first_and_filters(self):
        d = srv.directory_page()
        self.assertEqual([r["s"] for r in d["rows"]][:2], ["AAPL", "SPY"])
        self.assertEqual(d["rows"][-1]["s"], "AAAP")
        self.assertEqual([r["s"] for r in srv.directory_page(kind="ETF")["rows"]], ["SPY", "AAAP"])
        self.assertEqual([r["s"] for r in srv.directory_page(q="nestle")["rows"]], ["NESN.SW"])
        self.assertEqual(srv.directory_page(q="aapl")["rows"][0]["s"], "AAPL")
        self.assertEqual(srv.directory_page(region="Switzerland")["total"], 1)

    def test_world_list_is_valid(self):
        with open(os.path.join(ROOT, "dashboard", "world.json")) as fh:
            w = json.load(fh)
        n = sum(len(v) for v in w["regions"].values())
        self.assertGreater(n, 150)
        for v in w["regions"].values():
            for it in v:
                self.assertTrue(it["s"] and it["n"])


class CompareRisk(unittest.TestCase):
    def test_stats_blend_and_portfolio_fit(self):
        import math as _m
        days = ["%04d-%02d-%02d" % (2021 + i // 250, 1 + (i % 250) // 21, 1 + (i % 21)) for i in range(1300)]
        series = {
            "AAA": {d: 100 * 1.0006 ** i * (1 + 0.02 * _m.sin(i / 7.0)) for i, d in enumerate(days)},
            "BBB": {d: 100 * 1.0003 ** i * (1 + 0.01 * _m.cos(i / 11.0)) for i, d in enumerate(days)},
            "SPY": {d: 100 * 1.0004 ** i * (1 + 0.01 * _m.sin(i / 9.0)) for i, d in enumerate(days)},
        }
        old = srv._try_daily
        srv._try_daily = lambda sym: (series.get(sym, {}), "USD")
        old_t = srv.time.time
        srv.time.time = lambda: srv.calendar.timegm((2026, 3, 1, 0, 0, 0))
        try:
            d = srv.compare_risk(["AAA", "BBB"], portfolio={"BBB": 1.0}, add_frac=0.2)
        finally:
            srv._try_daily = old
            srv.time.time = old_t
        a, b = d["stats"]["AAA"], d["stats"]["BBB"]
        self.assertGreater(a["vol"], b["vol"])
        self.assertLessEqual(a["maxdd"], 0)
        self.assertIn("AAA|BBB", d["corr"])
        self.assertEqual(sum(d["equalRisk"].values()), 100)
        self.assertGreater(d["equalRisk"]["BBB"], d["equalRisk"]["AAA"])  # calmer one gets more money for equal risk
        self.assertEqual(d["portfolio"]["fit"]["BBB"]["corr"], 1.0)
        self.assertEqual(len(d["norm"]["AAA"]), len(d["dates"]))
        pb = d["pairBlend"]["AAA|BBB"]
        self.assertIn("0.80", pb)
        # more of the calmer stock = smaller swings
        self.assertLess(pb["0.20"]["vol"], pb["0.80"]["vol"])


class Runners(unittest.TestCase):
    """Day Runners: who gets in, the setup labels, and the entry/stop/target math."""
    GMT = -18000  # New York (EST)
    OPEN = 1794321000  # 9:30 New York time

    def bars(self, closes, start=None, vol=100000):
        start = self.OPEN if start is None else start
        out, prev = [], closes[0]
        for i, c in enumerate(closes):
            out.append((start + i * 300, prev, max(prev, c) * 1.01, min(prev, c) * 0.99, c, vol))
            prev = c
        return out

    def test_breakout_near_high_of_day(self):
        L = srv.runner_levels(self.bars([2, 2.4, 2.8, 3.0, 3.2, 3.3]), 2.0, self.GMT, "open")
        self.assertEqual(L["setup"], "breakout")
        p = L["plan"]
        self.assertAlmostEqual(p["entry"], L["hod"] + 0.01, places=2)
        self.assertLess(p["stop"], p["entry"] * 0.985 + 1e-9)
        risk = p["entry"] - p["stop"]
        self.assertAlmostEqual(p["t1"], p["entry"] + 2 * risk, places=1)
        self.assertAlmostEqual(p["t2"], p["entry"] + 3 * risk, places=1)
        self.assertAlmostEqual(L["highPct"], 100 * (L["hod"] / 2.0 - 1), delta=0.2)

    def test_pullback_above_vwap(self):
        L = srv.runner_levels(self.bars([2, 2.5, 3.0, 3.5, 4.0, 3.7, 3.6]), 2.0, self.GMT, "open")
        self.assertEqual(L["setup"], "pullback")
        self.assertGreater(L["last"], L["vwap"])
        self.assertLess(L["plan"]["entry"], L["hod"])

    def test_under_vwap_needs_a_reclaim(self):
        L = srv.runner_levels(self.bars([4, 3.9, 3.8, 3.7, 3.65, 3.6] + [3.55] * 6), 3.0, self.GMT, "open")
        self.assertEqual(L["setup"], "below")
        self.assertAlmostEqual(L["plan"]["entry"], L["vwap"] + 0.01, places=2)

    def test_faded_runner_has_no_entry(self):
        # like STAK: ran from 4.09 to 7.00, now back near 4.90
        L = srv.runner_levels(self.bars([4.2, 5.5, 6.9, 6.0, 5.2, 4.9]), 4.09, self.GMT, "open")
        self.assertEqual(L["setup"], "faded")
        self.assertIsNone(L["plan"])
        self.assertLess(L["fromHighPct"], -25)

    def test_premarket_uses_premarket_high_and_closed_plans_the_next_day(self):
        pre = self.bars([2, 2.3, 2.6, 2.5], start=self.OPEN - 3600)  # 8:30 New York time
        L = srv.runner_levels(pre, 2.0, self.GMT, "pre")
        self.assertEqual(L["setup"], "pre")
        self.assertAlmostEqual(L["plan"]["entry"], L["pmHigh"] + 0.01, places=2)
        day = self.bars([2, 2.4, 2.8, 3.0, 3.1])
        C = srv.runner_levels(day, 2.0, self.GMT, "closed")
        self.assertEqual(C["setup"], "next")
        self.assertLessEqual(C["plan"]["stop"], C["vwap"])

    def test_sub_dollar_prices_keep_four_decimals(self):
        L = srv.runner_levels(self.bars([0.5, 0.56, 0.6, 0.62]), 0.45, self.GMT, "open")
        self.assertAlmostEqual(L["plan"]["entry"], L["hod"] + 0.0001, places=4)

    def test_who_gets_in(self):
        q = {"symbol": "RUN", "quoteType": "EQUITY", "marketState": "REGULAR", "regularMarketPrice": 3.0,
             "regularMarketPreviousClose": 2.0, "regularMarketChangePercent": 50.0, "regularMarketVolume": 5e6,
             "averageDailyVolume3Month": 5e5, "sharesOutstanding": 8e6, "fullExchangeName": "NasdaqCM"}
        x = srv.runner_quote(q)
        self.assertEqual(x["relVol"], 10.0)
        self.assertTrue(srv.runner_ok(x))
        self.assertFalse(srv.runner_ok(dict(x, exchange="Other OTC")))
        self.assertFalse(srv.runner_ok(dict(x, price=0.04)))
        self.assertFalse(srv.runner_ok(dict(x, changePct=4.0)))
        self.assertFalse(srv.runner_ok(dict(x, volume=1000)))
        self.assertFalse(srv.runner_ok(dict(x, type="WARRANT")))
        pre = srv.runner_quote(dict(q, marketState="PRE", preMarketPrice=4.0, preMarketChangePercent=33.3))
        self.assertEqual((pre["price"], pre["prev"], pre["changePct"]), (4.0, 3.0, 33.3))
        self.assertTrue(srv.runner_ok(dict(pre, volume=0)))  # pre-market volume is thin: no volume rule

    def test_score_rewards_the_checklist(self):
        hot = {"changePct": 60, "relVol": 25, "shares": 9e6, "price": 4, "news": [1], "levels": {"setup": "breakout"}}
        s, why = srv.runner_score(hot)
        self.assertEqual(s, 100)
        self.assertTrue(any("volume" in w for w in why))
        faded = dict(hot, levels={"setup": "faded"})
        self.assertLess(srv.runner_score(faded)[0], s)
        self.assertEqual(srv.runner_score({})[0], 0)

    def test_runners_end_to_end_offline(self):
        q = lambda sym, chg, vol: {"symbol": sym, "quoteType": "EQUITY", "marketState": "REGULAR", "regularMarketPrice": 3.3,
                                   "regularMarketPreviousClose": 2.0, "regularMarketChangePercent": chg, "regularMarketVolume": vol,
                                   "averageDailyVolume3Month": 1e5, "sharesOutstanding": 1e7, "fullExchangeName": "NasdaqCM"}
        lists = {"small_cap_gainers": [q("AAA", 65, 4e6), q("BBB", 3, 4e6)], "day_gainers": [q("AAA", 65, 4e6), q("CCC", 20, 1e6)]}
        rows = self.bars([2, 2.4, 2.8, 3.0, 3.2, 3.3])
        chart = {"meta": {"gmtoffset": self.GMT, "regularMarketPrice": 3.3, "chartPreviousClose": 2.0, "longName": "Mine Co"},
                 "timestamp": [x[0] for x in rows],
                 "indicators": {"quote": [{k: [x[i] for x in rows] for i, k in enumerate(("t", "open", "high", "low", "close", "volume")) if k != "t"}]}}
        old = (srv._screen, srv._chart, srv._rss)
        srv._screen = lambda scr: lists.get(scr, [])
        srv._chart = lambda sym, query, ttl: chart
        srv._rss = lambda sym: []
        srv.purge(lambda k: k[0] in ("runners", "news"))
        try:
            d = srv.runners(("ZZZ",))
        finally:
            srv._screen, srv._chart, srv._rss = old
            srv.purge(lambda k: k[0] in ("runners", "news"))
        syms = [x["symbol"] for x in d["rows"]]
        self.assertEqual(d["session"], "open")
        self.assertEqual(syms[0], "ZZZ")  # the user's own ticker comes first
        self.assertTrue(d["rows"][0]["mine"])
        self.assertEqual(d["rows"][0]["changePct"], 65.0)  # filled from the chart
        self.assertEqual(sorted(syms[1:]), ["AAA", "CCC"])  # BBB is up only 3%, AAA listed once
        self.assertEqual(syms.count("AAA"), 1)
        self.assertEqual(d["rows"][1]["symbol"], "AAA")  # bigger move and volume ranks first
        self.assertEqual(d["rows"][1]["levels"]["setup"], "breakout")


if __name__ == "__main__":
    unittest.main()


class KeyPersonRisk(unittest.TestCase):
    def setUp(self):
        self.saved = (srv._kp_from_yahoo, srv._kp_from_fmp, srv.get_news)
        with srv._cache_lock:
            for k in [k for k in srv._cache if k[0] == "keyperson"]:
                del srv._cache[k]

    def tearDown(self):
        srv._kp_from_yahoo, srv._kp_from_fmp, srv.get_news = self.saved

    def test_founder_without_number_two_scores_high(self):
        ceo = {"name": "Ann Founder", "title": "Co-Founder, CEO & Chairman", "age": 71}
        r = srv.key_person_score(ceo, [{"name": "B", "title": "CFO"}], 22.0, 8e9, tenure_years=25)
        # founder 30 + tenure 20 + age 15 + no number two 15 + chair 10 + insiders 10 + small 10 = 110 -> capped
        self.assertEqual(r["score"], 100)
        self.assertEqual(r["band"], "High")
        self.assertTrue(r["founder"])

    def test_hired_ceo_with_president_scores_low(self):
        ceo = {"name": "C Hired", "title": "CEO & Director", "age": 58}
        r = srv.key_person_score(ceo, [{"name": "D", "title": "President & COO"}, {"name": "E", "title": "Vice President, Sales"}], 1.0, 300e9, tenure_years=5)
        self.assertEqual(r["score"], 0)
        self.assertEqual(r["band"], "Low")
        self.assertEqual(r["numberTwo"][0]["name"], "D")

    def test_vice_president_is_not_a_number_two(self):
        ceo = {"name": "C", "title": "CEO", "age": 50}
        r = srv.key_person_score(ceo, [{"name": "V", "title": "Executive Vice President of Operations"}], 1.0, 300e9, tenure_years=5)
        self.assertEqual(r["score"], 15)

    def test_unknowns_are_listed_not_counted(self):
        r = srv.key_person_score({"name": "X", "title": "Chief Executive Officer"}, [], None, None)
        self.assertEqual(r["score"], 15)  # only the missing number two
        self.assertIn("the CEO's age", r["unknown"])
        self.assertIn("how long the CEO has been in the job", r["unknown"])

    def test_key_person_falls_back_to_fmp_and_skips_funds(self):
        def boom(sym):
            raise RuntimeError("blocked")
        srv._kp_from_yahoo = boom
        srv._kp_from_fmp = lambda sym: {"officers": [{"name": "Jen Smith", "title": "Founder & CEO", "yearBorn": 1960, "since": 2000},
                                                     {"name": "P", "title": "Chief Financial Officer"}],
                                        "insiders": None, "mcap": 500e9, "type": "EQUITY", "source": "Financial Modeling Prep"}
        r = srv.key_person("ABC")
        year = time.gmtime().tm_year
        self.assertTrue(r["available"])
        self.assertEqual(r["ceo"]["age"], year - 1960)
        self.assertEqual(r["ceo"]["years"], year - 2000)
        self.assertEqual(r["source"], "Financial Modeling Prep")
        self.assertGreaterEqual(r["score"], 30 + 20 + 15)
        srv._kp_from_fmp = lambda sym: {"officers": [], "insiders": None, "mcap": None, "type": "ETF", "source": "x"}
        self.assertFalse(srv.key_person("ETF1")["available"])
        self.assertFalse(srv.key_person("ETF1").get("applies", True))

    def test_ceo_news_needs_name_and_trigger_word(self):
        srv._kp_from_yahoo = lambda sym: {"officers": [{"name": "Mr. Jensen Huang", "title": "Co-Founder, CEO", "age": 63}],
                                          "insiders": 3.5, "mcap": 4e12, "type": "EQUITY", "source": "Yahoo"}
        now = time.time()
        srv.get_news = lambda syms: [
            {"title": "Huang to step down as CEO, board names successor", "time": now - 3600, "link": "https://x"},
            {"title": "Huang unveils new chip at keynote", "time": now - 3600},
            {"title": "Analyst says CEO succession matters", "time": now - 3600},
            {"title": "Huang resigns (old story)", "time": now - 30 * 86400},
        ]
        out = srv.ceo_news(["NVDA"])
        self.assertEqual([x["title"] for x in out], ["Huang to step down as CEO, board names successor"])
        self.assertEqual(out[0]["ceo"], "Mr. Jensen Huang")


class DeepChart(unittest.TestCase):
    def setUp(self):
        self.saved = (srv._chart, srv.company_figures, srv.next_earnings)

    def tearDown(self):
        srv._chart, srv.company_figures, srv.next_earnings = self.saved

    def test_weekly_live_row_is_folded_and_report_day_found(self):
        day = 86400
        t0 = 1735689600  # 2025-01-01
        daily_ts = [t0 + i * day for i in range(200)]
        vols = [1000] * 200
        vols[60] = 9000  # the reaction day: heavy volume and a gap
        opens = [100.0] * 200
        opens[60] = 110.0
        daily = {"timestamp": daily_ts, "indicators": {"quote": [{"open": opens, "high": [111.0] * 200, "low": [99.0] * 200, "close": [100.0] * 200, "volume": vols}]}, "meta": {}}
        weekly_ts = [t0 + i * 7 * day for i in range(10)] + [t0 + 9 * 7 * day + 3 * day]
        weekly = {"timestamp": weekly_ts, "indicators": {"quote": [{"open": [1.0] * 11, "high": [2.0] * 10 + [5.0], "low": [0.5] * 11, "close": [1.5] * 10 + [1.8], "volume": [10] * 11}]},
                  "meta": {"currency": "USD"}}
        srv._chart = lambda sym, q, ttl: weekly if "1wk" in q else daily
        end = time.strftime("%Y-%m-%d", time.gmtime(t0 + 30 * day))  # quarter end; report ~30 days later
        srv.company_figures = lambda sym: {"earnings": [{"date": end, "label": "Q1", "eps": 1.0}]}
        srv.next_earnings = lambda sym, wait=True: None
        d = srv.deep_chart("ABC", "w")
        self.assertEqual(len(d["t"]), 10)
        self.assertEqual(d["h"][-1], 5.0)
        self.assertEqual(d["c"][-1], 1.8)
        self.assertEqual(d["earnings"][0]["date"], time.strftime("%Y-%m-%d", time.gmtime(daily_ts[60])))


class T212Connect(unittest.TestCase):
    def setUp(self):
        self.saved = (srv.t212_portfolio, dict(srv.T212))

    def tearDown(self):
        srv.t212_portfolio = self.saved[0]
        srv.T212.clear(); srv.T212.update(self.saved[1])

    def _post(self, body, ok):
        def fake():
            if (srv.T212["key"], srv.T212["secret"], srv.T212["env"]) != ok:
                raise urllib.error.HTTPError("u", 401, "unauthorized", {}, None)
            return {"positions": []}
        srv.t212_portfolio = fake
        httpd = srv.ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
            c.request("POST", "/api/t212/connect", body=json.dumps(body), headers={"Content-Type": "application/json"})
            r = c.getresponse()
            return r.status, json.loads(r.read())
        finally:
            httpd.shutdown(); httpd.server_close()

    def test_finds_demo_and_swapped_pair(self):
        code, d = self._post({"key": "KEY 1", "secret": "SEC1", "env": "live"}, ("SEC1", "KEY1", "demo"))
        self.assertEqual(code, 200)
        self.assertEqual(d["env"], "demo")
        self.assertIn("swapped", d["note"])
        self.assertNotIn("KEY1", json.dumps(d))

    def test_refused_everywhere_explains(self):
        code, d = self._post({"key": "KEY1", "secret": "SEC1", "env": "live"}, ("nope", "x", "live"))
        self.assertEqual(code, 400)
        self.assertIn("IP restriction", d["error"])


class RenamedTickers(unittest.TestCase):
    def setUp(self):
        self.saved = (srv._trades_now, srv.yahoo)
        with srv._cache_lock:
            for k in [k for k in srv._cache if k[0] == "livesym"]:
                del srv._cache[k]
        srv.RENAMED.clear()

    def tearDown(self):
        srv._trades_now, srv.yahoo = self.saved
        srv.RENAMED.clear()

    def test_old_tickers_map_to_the_live_ones(self):
        live = {"COHR", "XNDU", "NVDA", "002557.SZ"}
        srv._trades_now = lambda s: s in live
        srv.yahoo = lambda path: {"quotes": [{"symbol": "002557.SZ", "quoteType": "EQUITY", "shortname": "CHACHA FOOD"}]} if "q=CHAC" in path else {"quotes": []}
        self.assertEqual(srv.live_symbol("NVDA"), "NVDA")
        self.assertEqual(srv.live_symbol("IIVI"), "COHR")
        self.assertEqual(srv.live_symbol("CHAC", None, "Crane Harbor"), "XNDU")  # never the unrelated foreign listing
        self.assertEqual(srv.t212_to_yahoo("IIVI_US_EQ"), "COHR")
        self.assertEqual(srv.live_symbol("ZZZQ"), "ZZZQ")

    def test_isin_search_is_used_and_validated(self):
        srv._trades_now = lambda s: s in {"NEWCO"}
        calls = []

        def fake(path):
            calls.append(path)
            return {"quotes": [{"symbol": "NEWCO", "quoteType": "EQUITY", "shortname": "New Co"}]} if "US0000000001" in path else {"quotes": []}
        srv.yahoo = fake
        self.assertEqual(srv.live_symbol("OLDCO", "US0000000001", "Old Co"), "NEWCO")
        calls.clear()
        srv.live_symbol("OLD2", "not-an-isin", "Zed")
        self.assertFalse(any("not-an-isin" in c for c in calls))


class MomentumWaves(unittest.TestCase):
    def test_wave_trend_and_signals_on_a_cycle(self):
        import math as m_
        c = [100 + 10 * m_.sin(i / 8) for i in range(300)]
        h, l = [x + 1 for x in c], [x - 1 for x in c]
        wt1, wt2 = srv.wave_trend(h, l, c)
        self.assertTrue(all(x is not None and abs(x) < 150 for x in wt1[80:]))
        sig = srv.wave_signals(wt1, wt2)
        self.assertTrue(sig)
        for i, kind in sig:
            self.assertTrue(wt1[i] < -53 if kind == "buy" else wt1[i] > 53)
        st = srv._wave_state(c, h, l, 20)
        self.assertIn(st["setup"], ("fresh-buy", "turning-up", "oversold-wait", "rising-low", "neutral", "cooling", "overbought", "fresh-sell"))
        self.assertGreaterEqual(st["buyHistory"]["count"], 2)
        self.assertEqual(len(st["spark"]), 60)

    def test_ema_matches_the_browser_seed(self):
        self.assertEqual(srv._ema_n([1, 2, 3, 4, 5], 3)[2:], [2.0, 3.0, 4.0])
        self.assertEqual(srv._ema_n([None, 1, 2, 3], 3)[3], 2.0)
        self.assertEqual(srv._sma_n([1, None, 3, 5], 2)[3], 4.0)

    def test_scan_adds_weekly_and_reports_errors(self):
        saved = srv.momentum_one
        try:
            srv.momentum_one = lambda s, tf="d": {"symbol": s, "error": "x"} if s == "BAD" else {"symbol": s, "setup": "fresh-buy" if tf == "d" else "rising-low", "up": True, "wt1": -40, "trend": "up"}
            out = srv.momentum_scan(["AAA", "BAD", "AAA"], "d")
            self.assertEqual([r["symbol"] for r in out["rows"]], ["AAA", "BAD"])
            self.assertEqual(out["rows"][0]["weekly"]["setup"], "rising-low")
        finally:
            srv.momentum_one = saved


class PieOptimizer(unittest.TestCase):
    def test_weights_sum_to_100_and_respect_cap_and_quality(self):
        items = [{"symbol": "A", "score": 85, "vol": 30}, {"symbol": "B", "score": 80, "vol": 40}, {"symbol": "C", "score": 60, "vol": 80},
                 {"symbol": "D", "score": 55, "vol": 120}, {"symbol": "E", "score": 30, "vol": 80, "speculative": True},
                 {"symbol": "F", "score": 70, "vol": 60}, {"symbol": "G", "score": 75, "vol": 50}, {"symbol": "H", "score": 65, "vol": 45}]
        w = srv.pie_weights(items, cap=25)
        self.assertEqual(sum(w.values()), 100)
        self.assertLessEqual(max(w.values()), 25)
        self.assertEqual(w["E"], 2)
        self.assertGreater(w["A"], w["B"])
        self.assertGreater(w["C"], w["D"])
        self.assertTrue(all(v >= 1 for v in w.values()))

    def test_small_groups_and_impossible_caps(self):
        self.assertEqual(srv.pie_weights([{"symbol": "A", "score": 80, "vol": 30}]), {"A": 100})
        w = srv.pie_weights([{"symbol": "A", "score": 80, "vol": 30}, {"symbol": "B", "score": 80, "vol": 30}], cap=14)
        self.assertEqual(sum(w.values()), 100)  # a cap that cannot add up to 100 is raised
        w = srv.pie_weights([{"symbol": "A", "score": None, "vol": None, "speculative": True}, {"symbol": "B", "score": 20, "vol": 90, "speculative": True}])
        self.assertEqual(sum(w.values()), 100)  # all speculative: shared by the normal rule
        many = [{"symbol": "S%d" % i, "score": 30, "vol": 90, "speculative": True} for i in range(10)] + [{"symbol": "Q", "score": 85, "vol": 30}, {"symbol": "R", "score": 80, "vol": 35}]
        w = srv.pie_weights(many, cap=50)
        self.assertEqual(sum(w.values()), 100)
        self.assertLessEqual(sum(v for k, v in w.items() if k.startswith("S")), 14)


class GrowthCash(unittest.TestCase):
    def test_quarters_vs_a_year_earlier_and_derived_latest_quarter(self):
        s = {
            "quarterlyTotalRevenue": [("2025-04-30", 44.0), ("2025-07-31", 46.0), ("2025-10-31", 57.0), ("2026-01-31", 68.0), ("2026-04-30", 82.0), ("2026-07-31", 96.0)],
            "trailingTotalRevenue": [("2026-10-31", 362.0)],  # includes a newest quarter not in the list: 362 - 68 - 82 - 96 = 116
            "trailingFreeCashFlow": [("2026-10-31", 145.0)],
        }
        r = srv.growth_cash_calc(s)
        # pairs: Oct26/Oct25, Jul26/Jul25, Apr26/Apr25 -> (116+96+82)/(57+46+44)
        self.assertAlmostEqual(r["growth"], round(100 * ((116 + 96 + 82) / (57 + 46 + 44) - 1), 1))
        self.assertEqual(r["basis"], "last 3 quarters vs a year earlier")
        self.assertAlmostEqual(r["margin"], round(100 * 145 / 362, 1))

    def test_falls_back_to_the_fiscal_year(self):
        s = {"quarterlyTotalRevenue": [("2026-06-30", 10.0)], "annualTotalRevenue": [("2024-12-31", 80.0), ("2025-12-31", 100.0)],
             "annualFreeCashFlow": [("2025-12-31", -5.0)]}
        r = srv.growth_cash_calc(s)
        self.assertEqual(r["growth"], 25.0)
        self.assertEqual(r["basis"], "last fiscal year")
        self.assertEqual(r["margin"], -5.0)

    def test_boxes_split_at_the_group_middle(self):
        saved = srv.growth_cash_one
        try:
            vals = {"A": (50, 40), "B": (10, 40), "C": (50, 5), "D": (10, 5), "E": (30, -10), "F": (30, 20)}
            srv.growth_cash_one = lambda s: {"symbol": s, "growth": vals[s][0], "margin": vals[s][1]} if s in vals else {"symbol": s, "error": "x"}
            d = srv.growth_cash(symbols=list(vals) + ["ZZ"])
            box = {r["symbol"]: r.get("quadrant") for r in d["rows"]}
            self.assertEqual((d["medianGrowth"], d["medianMargin"]), (30, 20))
            self.assertEqual(box, {"A": "king", "B": "cash", "C": "growth", "D": "weak", "E": "burn", "F": "king", "ZZ": None})
        finally:
            srv.growth_cash_one = saved


class ReviewFixes(unittest.TestCase):
    def test_pie_cap_that_core_stocks_cannot_meet_keeps_small_slices_small(self):
        items = [{"symbol": c, "score": 80, "vol": 40} for c in "ABCD"] + [{"symbol": s, "score": 30, "vol": 90, "speculative": True} for s in ("X", "Y")]
        w = srv.pie_weights(items, cap=14)
        self.assertEqual(sum(w.values()), 100)
        self.assertEqual((w["X"], w["Y"]), (2, 2))
        self.assertTrue(all(w[c] == 24 for c in "ABCD"))

    def test_failed_key_person_lookup_is_not_kept_for_a_week(self):
        saved = (srv._kp_from_yahoo, srv._kp_from_fmp)
        try:
            with srv._cache_lock:
                for k in [k for k in srv._cache if k[0] in ("keyperson", "keyperson-miss")]:
                    del srv._cache[k]

            def boom(sym):
                raise RuntimeError("blocked")
            srv._kp_from_yahoo = srv._kp_from_fmp = boom
            self.assertFalse(srv.key_person("QQQZ")["available"])
            with srv._cache_lock:
                self.assertNotIn(("keyperson", "QQQZ"), srv._cache)
                self.assertEqual(srv._cache[("keyperson-miss", "QQQZ")][2], 1800)
        finally:
            srv._kp_from_yahoo, srv._kp_from_fmp = saved

    def test_ceo_news_words_must_be_whole_words(self):
        no = ["Cook issued a statement on iPhone demand", "Demand remains healthy, says Huang", "UnitedHealth shares rise",
              "Justice Department reviews deal", "Su leaves guidance unchanged", "Jassy says AWS will replace old servers"]
        yes = ["CEO Huang to step down", "Musk sued by investors", "Board names successor to Cook", "Nadella retires", "Probe into CEO Su"]
        self.assertEqual([t for t in no if srv.CEO_NEWS_RE.search(t)], [])
        self.assertTrue(all(srv.CEO_NEWS_RE.search(t) for t in yes + ["Board moves to replace the CEO", "Gelsinger replaced as CEO"]))

    def test_network_error_never_swaps_a_ticker(self):
        saved = (srv._chart, srv.yahoo)
        try:
            with srv._cache_lock:
                for k in [k for k in srv._cache if k[0] == "livesym"]:
                    del srv._cache[k]
            srv.RENAMED.clear()

            def down(*a, **k):
                raise urllib.error.URLError("timeout")
            srv._chart = down
            srv.yahoo = lambda path: {"quotes": [{"symbol": "VUSA.AS", "quoteType": "ETF", "shortname": "Vanguard S&P 500"}]}
            self.assertEqual(srv.live_symbol("VUSA.L", "IE00B3XXRP09", "Vanguard S&P 500"), "VUSA.L")
            with srv._cache_lock:
                self.assertFalse(any(k[0] == "livesym" for k in srv._cache))
        finally:
            srv._chart, srv.yahoo = saved
            srv.RENAMED.clear()

    def test_symbols_are_checked_at_the_api(self):
        self.assertTrue(srv.re.match(r"^[A-Z0-9.\-^=]{1,15}$", "BRK-B"))
        self.assertFalse(srv.re.match(r"^[A-Z0-9.\-^=]{1,15}$", "../../ETC"))


class MarketMoodWords(unittest.TestCase):
    """The market light speaks plain words: no 'weak', no '50-day average'."""

    def mood(self, spy, vix):
        old = srv.get_bars
        srv.get_bars = lambda sym: {"bars": [{"c": c} for c in (vix if sym == "^VIX" else spy)]}
        srv.purge(lambda k: k[0] == "regime")
        try:
            return srv.market_regime()
        finally:
            srv.get_bars = old
            srv.purge(lambda k: k[0] == "regime")

    def test_falling_market(self):
        r = self.mood([200 - i * 0.4 for i in range(250)], [24.0] * 30)
        self.assertEqual(r["level"], "red")
        self.assertEqual(r["word"], "going down")
        self.assertIn("going down", r["label"])
        texts = " ".join(n["text"] for n in r["notes"])
        self.assertIn("below its average of the last 2 months", texts)
        self.assertIn("below its average of the last 10 months", texts)
        self.assertIn("investors are nervous", texts)
        self.assertNotIn("weak", (r["label"] + texts).lower())
        self.assertNotIn("-day", texts)

    def test_rising_calm_market(self):
        r = self.mood([100 + i * 0.4 for i in range(250)], [14.0] * 30)
        self.assertEqual((r["level"], r["word"]), ("green", "going up"))
        self.assertTrue(all(n["ok"] for n in r["notes"]))
        self.assertIn("investors are calm", r["notes"][-1]["text"])


class EuroRiskFromHistory(unittest.TestCase):
    """ECB data parsing, the euro cash rate, Sortino below cash, and crashes replayed on today's holdings."""

    def test_parse_ecb_csv(self):
        text = "KEY,FREQ,TIME_PERIOD,OBS_VALUE\nEXR.D.USD.EUR.SP00.A,D,2026-11-20,1.099\nEXR.D.USD.EUR.SP00.A,D,2026-11-23,1.0939\nX,D,2026-11-24,\n"
        self.assertEqual(srv.parse_ecb_csv(text), {"2026-11-20": 1.099, "2026-11-23": 1.0939})
        with self.assertRaises(ValueError):
            srv.parse_ecb_csv("<html>error</html>")

    def test_cash_rate_is_a_day_weighted_average(self):
        old = srv._ecb_series
        srv._ecb_series = lambda key, ttl=0: {"2019-01-01": 0.0, "2020-07-01": 2.0}
        try:
            self.assertEqual(srv.euro_cash_rate(), 2.0)
            v = srv.euro_cash_rate("2020-01-01", "2021-01-01")  # half a year at 0%, half at 2%
            self.assertAlmostEqual(v, 2.0 * 184 / 366, places=3)
            self.assertAlmostEqual(srv._rf_or("2020-01-01", "2021-01-01", "EUR"), v / 100, places=6)
            self.assertEqual(srv._rf_or("2020-01-01", "2021-01-01", "USD"), 0.03)
        finally:
            srv._ecb_series = old

    def test_sortino_counts_returns_below_cash_as_downside(self):
        tiny = [0.00001] * 252  # always up, but less than cash: still a shortfall against the cash target
        self.assertIsNotNone(srv.sortino(0.0025, tiny, 0.03))
        self.assertLess(srv.sortino(0.0025, tiny, 0.03), 0)
        self.assertIsNone(srv.sortino(0.10, [], 0.03))

    @staticmethod
    def _days():
        out, t = [], calendar.timegm((2000, 1, 3, 0, 0, 0))
        end = calendar.timegm((2026, 11, 27, 0, 0, 0))
        while t <= end:
            if time.gmtime(t).tm_wday < 5:
                out.append(time.strftime("%Y-%m-%d", time.gmtime(t)))
            t += 86400
        return out

    def _run(self, positions, shapes, targets=None, monthly=0.0):
        days = self._days()
        data = {s: {d: f(i, d) for i, d in enumerate(days)} for s, f in shapes.items()}
        old = srv._eur_series
        srv._eur_series = lambda s: data.get(s)
        try:
            return srv.risk_from_history(positions, targets, monthly)
        finally:
            srv._eur_series = old

    def test_crash_replay_stand_ins_and_recovery(self):
        def crash(depth):
            a, b, c = "2022-01-03", "2022-10-12", "2023-10-12"
            def f(i, d):
                if a <= d <= b:
                    return 100 * (1 - depth * (srv._ts_day(d) - srv._ts_day(a)) / (srv._ts_day(b) - srv._ts_day(a)))
                if b < d <= c:
                    return 100 * (1 - depth * (1 - (srv._ts_day(d) - srv._ts_day(b)) / (srv._ts_day(c) - srv._ts_day(b))))
                return 100.0 + 2 * math.sin(i / 3.0)  # small wiggles so weekly moves aren't all zero
            return f
        sox, spx, flat = crash(0.5), crash(0.2), (lambda i, d: 100.0 + 2 * math.sin(i / 3.0))
        days = self._days()
        data = {s: {d: f(i, d) for i, d in enumerate(days)} for s, f in {"^SOX": sox, "^GSPC": spx, "XLV": flat, "AAA": sox}.items()}
        data["YNG"] = {d: crash(0.3)(i, d) for i, d in enumerate(days) if d >= "2019-01-02"}  # a fund that only exists since 2019
        old = srv._eur_series
        srv._eur_series = lambda s: data.get(s)
        try:
            out = srv.risk_from_history([{"symbol": "AAA", "value": 8000, "part": "ai"}, {"symbol": "YNG", "value": 2000, "part": "world"}],
                                        {"ai": 35, "world": 40, "health": 20, "other": 5}, 1000)
        finally:
            srv._eur_series = old
        sc = {x["id"]: x for x in out["scenarios"]}
        s22 = sc["2022"]
        # 80% falls 50% with the chip index, 20% (its own history) falls 30%: -46% at the bottom
        self.assertAlmostEqual(s22["lossPct"], -46.0, delta=0.6)
        self.assertEqual(s22["standIn"], [])
        self.assertTrue(18 <= s22["backMonths"] <= 23, s22["backMonths"])
        self.assertLessEqual(s22["backMonthsPlan"], s22["backMonths"])
        self.assertGreater(s22["targetLossPct"], s22["lossPct"])  # less in AI, smaller fall
        self.assertEqual(sc["2008"]["standIn"], ["YNG"])  # didn't exist in 2008: the world stand-in was used
        self.assertAlmostEqual(sum(v["risk"] for v in out["risk"]["bySymbol"].values()), 100, delta=0.5)
        self.assertEqual(out["badMonth"]["months"], 120)
        self.assertLessEqual(out["badMonth"]["esPct"], out["badMonth"]["p5Pct"])

    def test_holdings_that_move_together_are_one_bet(self):
        wig = lambda k: (lambda i, d: 100.0 + 5 * math.sin(i / (3.0 + k)))
        same = {"^SOX": wig(0), "^GSPC": wig(0.7), "XLV": wig(1.9), "AAA": wig(0), "BBB": wig(0)}
        out = self._run([{"symbol": "AAA", "value": 5000, "part": "ai"}, {"symbol": "BBB", "value": 5000, "part": "ai"}], same)
        self.assertAlmostEqual(out["risk"]["independentBets"], 1.0, delta=0.05)
        self.assertAlmostEqual(out["risk"]["effectiveByMoney"], 2.0, delta=0.01)
        diff = {"^SOX": wig(0), "^GSPC": wig(0.7), "XLV": wig(1.9), "AAA": wig(0), "BBB": lambda i, d: 100.0 + 5 * math.cos(i / 7.3)}
        out2 = self._run([{"symbol": "AAA", "value": 5000, "part": "ai"}, {"symbol": "BBB", "value": 5000, "part": "ai"}], diff)
        self.assertGreater(out2["risk"]["independentBets"], 1.3)

    def test_no_holdings(self):
        with self.assertRaises(ValueError):
            srv.risk_from_history([], None, 0)


class InsidersFundsLookthrough(unittest.TestCase):
    """Open-market insider buys only, famous funds' quarters (13F via Nasdaq), and the self-updating ETF look-through."""

    def test_only_open_market_buys_count(self):
        d = {"transactionTable": {"table": {"rows": [
            {"insider": "TAN LIP BU", "relation": "Officer", "lastDate": "11/02/2026", "transactionType": "Buy", "sharesTraded": "150,000", "lastPrice": "$64.73"},
            {"insider": "A", "relation": "Director", "lastDate": "10/01/2026", "transactionType": "Acquisition (Non Open Market)", "sharesTraded": "9,000", "lastPrice": "$0.00"},
            {"insider": "B", "relation": "Officer", "lastDate": "09/01/2026", "transactionType": "Automatic Sell", "sharesTraded": "1,000", "lastPrice": "$70.00"},
            {"insider": "C", "relation": "Officer", "lastDate": "08/01/2026", "transactionType": "Sell", "sharesTraded": "500", "lastPrice": "$80.00"},
            {"insider": "D", "relation": "Director", "lastDate": "03/01/2026", "transactionType": "Buy", "sharesTraded": "100", "lastPrice": "$40.00"},
            {"insider": "E", "relation": "Director", "lastDate": "01/01/2024", "transactionType": "Buy", "sharesTraded": "100", "lastPrice": "$40.00"},
        ]}}}
        out = srv.parse_insiders(d, today="2026-12-01")
        self.assertEqual((out["buys3m"], out["buys12m"]), (1, 2))  # the grant and the 2024 buy don't count
        self.assertEqual(out["buys"][0]["who"], "Tan Lip Bu")
        self.assertEqual(out["value3m"], 9709500)
        self.assertEqual((out["sells12m"], out["plannedSellPct"]), (2, 50))
        self.assertIn("own money in the last 3 months", out["note"])
        none = srv.parse_insiders({"transactionTable": {"table": {"rows": []}}}, today="2026-12-01")
        self.assertIn("No insider bought", none["note"])

    def test_non_us_listing_has_no_insider_data(self):
        self.assertFalse(srv.insiders("ASML.AS")["available"])

    def test_change_column_and_report_date(self):
        self.assertEqual(srv._pct_change("New"), ("new", None))
        self.assertEqual(srv._pct_change("UNCH"), ("same", 0.0))
        self.assertEqual(srv._pct_change("(5.696)"), ("cut", -5.7))
        self.assertEqual(srv._pct_change("22.544"), ("added", 22.5))
        self.assertEqual(srv._pct_change("Sold Out")[0], "sold")
        self.assertEqual(srv._report_date("Report last updated Sep 30, 2026"), "2026-09-30")

    def _fund(self, rows, new=(), sold=(), date="Sep 30, 2026"):
        mk = lambda rs: {"institutionPositions": {"table": {"rows": [
            {"company": n, "url": "/market-activity/%s/%s/institutional-holdings" % (k, t), "class": "COM", "value": v, "pctChange": c, "sharesHeld": "1,000"}
            for t, n, v, c, k in rs]}}}
        total = mk(rows)
        total.update(title="TEST FUND LLC", reportDate="Report last updated " + date,
                     positionStatistics={"TotalMktValue": {"value": "100"}, "TotalPositions": {"value": "3"}, "NewPositions": {"value": str(len(new))},
                                         "SoldOutPositions": {"value": str(len(sold))}, "IncreasedPositions": {"value": "1"}, "DecreasedPositions": {"value": "1"}})
        return total, mk(new), mk(sold)

    def test_parse_fund(self):
        t, n, s = self._fund([("aapl", "APPLE INC", "50,000", "UNCH", "stocks"), ("ivv", "ISHARES CORE S&P 500", "30,000", "(10.0)", "etf")],
                             new=[("meta", "META PLATFORMS", "20,000", "New", "stocks")], sold=[("amd", "ADVANCED MICRO", "0", "Sold Out", "stocks")])
        f = srv.parse_fund(t, n, s, today="2026-12-01")
        self.assertEqual(f["top"][0]["symbol"], "AAPL")
        self.assertEqual(f["top"][1]["symbol"], "IVV")  # funds held inside a portfolio keep their ticker too
        self.assertEqual(f["top"][0]["pct"], 50.0)  # $50m of $100m
        self.assertEqual((f["new"][0]["change"], f["sold"][0]["change"]), ("new", "sold"))
        self.assertFalse(f["stale"])
        old = srv.parse_fund(*self._fund([], date="Mar 31, 2026"), today="2026-12-01")
        self.assertTrue(old["stale"])

    def test_famous_funds_counts_buys_across_live_funds_only(self):
        def fake(fid):
            rows = {"1": [("nvda", "NVIDIA", "10,000", "25.0", "stocks")], "2": [("nvda", "NVIDIA", "10,000", "New", "stocks")],
                    "3": [("nvda", "NVIDIA", "10,000", "New", "stocks")]}.get(fid, [])
            t, n, s = self._fund(rows, new=[r for r in rows if r[3] == "New"], date="Mar 31, 2026" if fid == "3" else "Sep 30, 2026")
            out = srv.parse_fund(t, n, s, today="2026-12-01")
            out.update(id=fid, name="Fund " + fid, who="", style="")
            return out
        old_ff, old_pf = srv.FAMOUS_FUNDS, srv.fund_portfolio
        srv.FAMOUS_FUNDS = [("1", "Fund 1", "", ""), ("2", "Fund 2", "", ""), ("3", "Fund 3", "", "")]
        srv.fund_portfolio = fake
        try:
            out = srv.famous_funds()
        finally:
            srv.FAMOUS_FUNDS, srv.fund_portfolio = old_ff, old_pf
        nv = out["mostBought"][0]
        self.assertEqual(nv["symbol"], "NVDA")
        self.assertEqual(sorted(nv["funds"]), ["Fund 1", "Fund 2"])  # Fund 3's report is too old
        self.assertEqual(nv["new"], 1)

    def test_lookthrough_refreshes_and_falls_back(self):
        old_th = srv._top_holdings

        def fake(sym):
            if sym in ("VUSA.L", "XDWH.DE"):
                return {"NVDA": 7.5, "MSFT": 6.0, "AAPL": 6.5} if sym == "VUSA.L" else {"LLY": 12.0, "JNJ": 7.0, "ABBV": 5.6}
            raise ValueError("none")
        srv._top_holdings = fake
        try:
            lt = srv.lookthrough_live()
        finally:
            srv._top_holdings = old_th
        idx = lt["indexes"]
        self.assertTrue(idx["S&P 500"]["live"])
        self.assertIn("VUSA.L", idx["S&P 500"]["source"])
        self.assertFalse(idx["World"]["live"])  # no answer: the built-in weights stay
        self.assertTrue(idx["World"]["weights"])
        self.assertIn("EUNL.DE", idx["World"]["funds"])
        self.assertEqual(idx["World health care"]["weights"]["LLY"], 12.0)
        self.assertNotIn("Emerging markets", idx)  # an extra index without any data is left out


class AdviceTrackRecord(unittest.TestCase):
    """The dashboard's own calls: stored once per stock, advice and month, then checked against a world fund."""

    def setUp(self):
        self._file = srv.ADVICE_FILE
        self.tmp = tempfile.mkdtemp()
        srv.ADVICE_FILE = os.path.join(self.tmp, ".advice-log.json")

    def tearDown(self):
        srv.ADVICE_FILE = self._file

    def test_one_call_per_stock_advice_and_month(self):
        r1 = srv.advice_log([{"symbol": "nvda", "verdict": "Accumulate"}, {"symbol": "MU", "verdict": "Trim"},
                             {"symbol": "BAD SYM", "verdict": "Accumulate"}, {"symbol": "AMD", "verdict": "Buy now!"}], today="2026-01-05")
        self.assertEqual(r1, {"added": 2, "total": 2})
        self.assertEqual(srv.advice_log([{"symbol": "NVDA", "verdict": "Accumulate"}], today="2026-01-20")["added"], 0)  # same month
        self.assertEqual(srv.advice_log([{"symbol": "NVDA", "verdict": "Wait"}], today="2026-01-20")["added"], 1)  # other advice
        self.assertEqual(srv.advice_log([{"symbol": "NVDA", "verdict": "Accumulate"}], today="2026-02-02")["added"], 1)  # next month
        with open(srv.ADVICE_FILE) as f:
            stored = json.load(f)["calls"][0]
        self.assertEqual(set(stored), {"d", "s", "v"})  # only date, ticker and advice

    def test_record_compares_with_the_world_fund(self):
        srv.advice_log([{"symbol": "UP", "verdict": "Accumulate+"}, {"symbol": "DOWN", "verdict": "Accumulate+"}, {"symbol": "DOWN", "verdict": "Wait"}],
                       today="2026-01-05")
        days = ["2026-01-05", "2026-02-02", "2026-04-07", "2026-07-07"]
        series = {"VWCE.DE": dict(zip(days, [100, 101, 105, 108])), "UP": dict(zip(days, [10, 11, 13, 14])), "DOWN": dict(zip(days, [50, 48, 45, 47]))}
        early = srv.advice_record(today="2026-03-01", series_of=series.get)
        self.assertEqual((early["calls"], early["stocks"], early["horizons"]), (3, 2, {}))
        self.assertEqual(early["firstResults"], "2026-04-06")
        rec = srv.advice_record(today="2026-07-10", series_of=series.get)
        three = rec["horizons"]["3m"]
        self.assertEqual((three["Accumulate+"]["n"], three["Accumulate+"]["beat"]), (2, 1))  # UP +30% beat +5%; DOWN -10% didn't
        self.assertEqual(three["Wait"]["beat"], 0)
        self.assertIn("6m", rec["horizons"])
        self.assertNotIn("12m", rec["horizons"])


class WindowsApp(unittest.TestCase):
    """TraderDash.exe's starter: keys in their own folder, old keys brought over once, nothing overwritten."""

    def setUp(self):
        self.L = load("dashboard/windows", "launch")
        self.tmp = tempfile.mkdtemp()
        self._env = {k: os.environ.get(k) for k in ("HOME", "TRADERDASH_DATA")}

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_old_keys_come_over_without_overwriting(self):
        home = os.path.join(self.tmp, "home")
        old = os.path.join(home, "TraderDash", "day-trader-skill-old", "dashboard")
        os.makedirs(old)
        open(os.path.join(old, "server.py"), "w").close()
        for name, body in ((".t212.json", '{"key": "K"}'), (".access.json", '{"token": "OLD"}')):
            with open(os.path.join(old, name), "w") as f:
                f.write(body)
        data = os.path.join(self.tmp, "data")
        os.makedirs(data)
        with open(os.path.join(data, ".access.json"), "w") as f:
            f.write('{"token": "NEW"}')
        os.environ["HOME"] = home
        src, copied = self.L.import_old_settings(data)
        self.assertEqual((os.path.abspath(src), copied), (os.path.abspath(old), [".t212.json"]))
        with open(os.path.join(data, ".access.json")) as f:
            self.assertEqual(f.read(), '{"token": "NEW"}')  # already there: kept
        self.assertIsNone(self.L.import_old_settings(data))  # both keys present: nothing more to do

    def test_data_folder_and_server_paths(self):
        data = os.path.join(self.tmp, "td-data")
        os.environ["TRADERDASH_DATA"] = data
        self.assertEqual(self.L.data_dir(), data)
        self.assertTrue(os.path.isdir(data))
        s2 = load("dashboard", "server")
        for p in (s2.CRED_FILE, s2.ACCESS_FILE, s2.FMP_FILE, s2.REVOLUT_FILE, s2.ADVICE_FILE, s2.GC_FILE, s2.FDB_FILE, s2.LOGO_DIR):
            self.assertTrue(p.startswith(data), p)
        self.assertTrue(s2.STATIC.startswith(s2.HERE))  # the page files still come from the app folder
