"""python -m unittest discover -s tests   (offline; fixtures are real Yahoo NSE bars, 28 Sep to 24 Dec 2026)"""
import contextlib, datetime as dt, gzip, importlib.util, io, json, os, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures", "india")
PACK = os.path.join(HERE, "..", "india")


def load(skill, f):
    spec = importlib.util.spec_from_file_location(skill.replace("-", "_") + f, os.path.join(PACK, skill, f + ".py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


entry, exit_, scan, tm = load("india-entry", "entry"), load("india-exit", "exit"), load("india-scanner", "scan"), load("india-timemachine", "timemachine")
size, check, alerts, paper = load("india-budget", "size"), load("india-risk", "check"), load("india-alerts", "alerts"), load("india-risk", "paper")
CFG = {"budget": 100000}


def plan(**k):
    p = {"symbol": "RELIANCE", "side": "buy", "date": "2026-12-18", "setup": "orb", "entry": 1249.6, "stop": 1243.0,
         "target": 1262.8, "entry_time": "10:25 AM", "flat_by": "15:10"}
    p.update(k)
    return p


class Clock(unittest.TestCase):
    def test_same_calendar_and_hours_everywhere(self):
        for m in (entry, exit_, scan, check, alerts):
            self.assertEqual(len(m.NSE_HOLIDAYS), 25)
            self.assertEqual(m.NSE_HOLIDAYS, alerts.NSE_HOLIDAYS)
            self.assertEqual((m.OPEN, m.CLOSE), (dt.time(9, 15), dt.time(15, 30)))
            for d in m.NSE_HOLIDAYS:
                self.assertLess(dt.date.fromisoformat(d).weekday(), 5, d)

    def test_calendar_matches_the_days_that_really_traded(self):
        with gzip.open(os.path.join(FIX, "RELIANCE.json.gz"), "rt") as fh:
            ts = json.load(fh)["chart"]["result"][0]["timestamp"]
        real = {alerts.to_ist(dt.datetime(1970, 1, 1) + dt.timedelta(seconds=t)).date() for t in ts}
        d, want = min(real), set()
        while d <= max(real):
            if alerts.trading_day(d)[0]:
                want.add(d)
            d += dt.timedelta(days=1)
        self.assertEqual(real, want)

    def test_open_close_edges(self):
        for t, is_open in (("09:14", False), ("09:15", True), ("15:29", True), ("15:30", False)):
            self.assertEqual(alerts.market_status(alerts.parse_now("2026-12-24 " + t))["open"], is_open, t)
        st = alerts.market_status(alerts.parse_now("2026-12-25 11:00"))
        self.assertEqual((st["open"], st["next_open"]), (False, "2026-12-28 09:15"))

    def test_ist(self):
        self.assertEqual(alerts.parse_now("2026-07-01 09:15"), dt.datetime(2026, 7, 1, 3, 45))
        self.assertEqual(entry.parse_now("2026-07-01 09:15 IST"), dt.datetime(2026, 7, 1, 3, 45))


class Symbols(unittest.TestCase):
    def test_yahoo_names(self):
        for m in (entry, exit_, scan, tm, alerts):
            self.assertEqual(m.yahoo_quoted("m&m"), "M%26M.NS")
            self.assertEqual(m.yahoo_symbol("BAJAJ-AUTO.NS"), "BAJAJ-AUTO.NS")
            self.assertEqual(m.clean_symbol("reliance.ns"), "RELIANCE")

    def test_universe_keeps_eq_only(self):
        kept, dropped = scan.parse_nse_list("SYMBOL,NAME OF COMPANY, SERIES\nM&M,Mahindra,EQ\nABC,Abc,BE\nDUMMYX,x,EQ\n360ONE,360,EQ\n")
        self.assertEqual(([k for k, _ in kept], dropped), (["360ONE", "M&M"], 2))


class Entry(unittest.TestCase):
    def at(self, t, sym="RELIANCE"):
        ch = entry.get_chart(sym, "5m", offline=FIX)
        return entry.evaluate(ch, entry.parse_now("2026-12-18 " + t))

    def test_trigger(self):
        r = self.at("10:25")
        self.assertEqual((r["symbol"], r["status"], r["trigger"]["time"], r["trigger"]["price"], r["level"]),
                         ("RELIANCE", "triggered", "10:25 AM", 1249.6, 1247.9))

    def test_not_before_the_bar_closes(self):
        self.assertEqual(self.at("10:24")["status"], "waiting")

    def test_forming_and_preopen(self):
        self.assertEqual(self.at("09:20")["phase"], "forming")
        self.assertEqual(self.at("09:10")["phase"], "pre-open")


class Exit(unittest.TestCase):
    def test_price_steps(self):
        for m in (exit_, tm):
            got = [m.tick_paise(p) for p in (249.99, 250, 1000, 1000.1, 5000, 5001, 10001, 20001)]
            self.assertEqual(got, [1, 5, 5, 10, 10, 50, 100, 500])

    def test_plan_is_on_the_step(self):
        c = exit_.compute(1249.6, "or_mid", None, "r", exit_.D("2"), 1247.9, 1238.13)
        self.assertEqual((str(c["stop"]), str(c["target"])), ("1243.00", "1262.80"))


class Money(unittest.TestCase):
    def test_charges_by_hand(self):
        # 1,00,000 in and out: brokerage 20+20, exchange 6.14, SEBI 0.20, GST 18% of 46.34 = 8.3412, STT 25, stamp 3
        self.assertEqual(size.charges(100000, 100000), 82.68)
        # 10,000: brokerage 3+3, exchange 0.614, SEBI 0.02, GST 1.19412, STT 2.5, stamp 0.3
        self.assertEqual(size.charges(10000, 10000), 10.63)
        self.assertEqual(check.charges(12345, 12300), size.charges(12345, 12300))

    def test_loss_with_charges_fits_the_limit(self):
        for ml in (100, 250, 500, 1000):
            s = size.size_trade(plan(), dict(CFG, max_loss_per_trade_inr=ml))
            self.assertLessEqual(s["max_loss"], ml)
            if s["bound_by"] == "max loss":
                n = s["qty"] + 1
                self.assertGreater(n * 6.6 + size.charges(n * 1249.6, n * 1243.0), ml)

    def test_refuses_a_target_eaten_by_charges(self):
        s = size.size_trade(plan(stop=1249.0, target=1250.2), CFG)
        self.assertIsNotNone(s["refusal"])


class Risk(unittest.TestCase):
    def run_check(self, now="2026-12-18 10:26", order=None, state=None, **cfg):
        s = size.size_trade(plan(), dict(CFG, max_loss_per_trade_inr=500))
        o = dict(size.bracket_order(s), **(order or {}))
        return check.check([o], dict(CFG, max_loss_per_trade_inr=500, **cfg), state=state, now=check.parse_now(now))["results"][0], s

    def test_pass_and_same_loss_as_sizing(self):
        r, s = self.run_check()
        self.assertEqual((r["verdict"], r["max_loss"]), ("PASS", s["max_loss"]), r["reasons"])

    def test_blocks(self):
        for kw, word in (({"now": "2026-12-18 09:20"}, "window"), ({"now": "2026-12-18 14:50"}, "window"),
                         ({"now": "2026-12-25 11:00"}, "Christmas"), ({"order": {"symbol": "RELIANCE26DEC1300CE"}}, "option"),
                         ({"order": {"symbol": "NIFTY26DECFUT"}}, "option"), ({"order": {"qty": "70"}}, "loss"),
                         ({"order": {"stop_loss_stop_price": None, "plan": {}}}, "stop"), ({"order": {"side": "sell"}}, "short")):
            r, _ = self.run_check(**kw)
            self.assertEqual(r["verdict"], "BLOCK", kw)
            self.assertIn(word, " ".join(r["reasons"]), kw)

    def test_ordinary_symbols_are_not_options(self):
        for s in ("RELIANCE", "M&M", "BAJAJ-AUTO", "360ONE", "BAJFINANCE", "20MICRONS", "UCOBANK", "NIACL"):
            self.assertFalse(check.OCC.search(s), s)
            self.assertTrue(check.TICKER.match(s), s)

    def test_daily_loss_limit(self):
        st = {"orders": [{"status": "placed", "kind": "entry", "side": "buy", "symbol": "TCS", "date": "2026-12-18", "max_loss": 2800}]}
        r, _ = self.run_check(state=st)
        self.assertIn("daily loss", " ".join(r["reasons"]))


class Machine(unittest.TestCase):
    def test_keeps_the_auction_era_sessions(self):
        text = tm.read_offline(os.path.join(FIX, "RELIANCE.json.gz"), "RELIANCE")
        p = tm.normalize_plan(plan(opening_range={"minutes": 15}, stop_rule="or_mid"))
        d = tm.time_machine(text, p, tm.parse_now("2026-12-18 10:26"), replays=300, until="15:10")
        self.assertGreaterEqual(d["mc"]["pool_sessions"], 45)
        self.assertAlmostEqual(d["mc"]["p_target"] + d["mc"]["p_stop"] + d["mc"]["p_neither"], 1, places=3)
        self.assertLess(max(t["date"] for t in d["history"]["trades"]), "2026-12-18")   # no peeking at the day itself
        self.assertIn("Charges are NOT", "\n".join(tm.report(d)))


class Paper(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as root:
            cfg = dict(CFG, max_loss_per_trade_inr=500)
            paper.write(root + "/config.json", cfg)
            o = size.bracket_order(size.size_trade(plan(), cfg))
            paper.write(root + "/orders.json", {"orders": [o]})
            now = check.parse_now("2026-12-18 10:26")
            with self.assertRaises(paper.PaperError):
                paper.buy(root, 1, None, now)                           # not checked yet
            paper.write(root + "/state/risk.json", check.check([o], cfg, now=now))
            with self.assertRaises(paper.PaperError):
                paper.buy(root, 1, None, now + dt.timedelta(minutes=20))   # stale check
            paper.buy(root, 1, None, now)
            with self.assertRaises(paper.PaperError):
                paper.buy(root, 1, None, now)                           # twice
            q = int(o["qty"])
            half = q // 2
            paper.sell(root, "RELIANCE.NS", 1262.8, half, now)
            paper.sell(root, "RELIANCE", 1262.8, None, now)
            pf, st = paper.read(root + "/portfolio.json"), paper.read(root + "/state/paper.json")
            self.assertEqual(pf["positions"], [])
            self.assertAlmostEqual(pf["cash"] - 100000, sum(r["net"] for r in st["orders"] if r["side"] == "sell"), places=2)
            with self.assertRaises(paper.PaperError):
                paper.sell(root, "RELIANCE", 1262.8, None, now)


class Console(unittest.TestCase):
    def test_scripts_are_plain_ascii(self):   # Windows consoles choke on the rupee sign
        for d in os.listdir(PACK):
            if d.startswith("india-"):
                for f in os.listdir(os.path.join(PACK, d)):
                    if f.endswith((".py", ".md")):
                        with open(os.path.join(PACK, d, f), "rb") as fh:
                            fh.read().decode("ascii")


if __name__ == "__main__":
    unittest.main()
