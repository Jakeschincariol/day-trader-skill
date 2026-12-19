"""Dry-run tests for the paper setup scanner. Mocked bars only; nothing is sent anywhere."""
import json, os, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPT = os.path.join(ROOT, ".claude", "workflow", "paper_loop.py")
CHECK = os.path.join(ROOT, "trader-risk", "check.py")
CONFIG = {"budget": 100, "max_loss_per_trade_usd": 1, "max_daily_loss_usd": 2, "max_trades_per_day": 3,
          "max_order_usd": 100, "flat_by": "15:55", "no_entries_after": "15:30", "paper": True,
          "broker": "alpaca", "allow_margin": False, "allow_short": False, "allow_options": False}


def bar(t, o, h, l, c, v):
    return {"t": t, "o": o, "h": h, "l": l, "c": c, "v": v}


def flat_then(last, n=13):
    rows = [bar("2026-12-11T14:%02d:00Z" % (30 + i * 5 - 60 * ((30 + i * 5) // 60)), 25, 25.1, 24.95, 25.05, 1000)
            for i in range(n)]
    return rows + [last]


class PaperLoop(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="paper_")
        os.makedirs(os.path.join(self.root, "trader"))
        with open(os.path.join(self.root, "trader", "config.json"), "w") as f:
            json.dump(CONFIG, f)
        self.env = dict(os.environ, TRADER_ROOT=self.root)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def write_bars(self, data):
        p = os.path.join(self.root, "bars.json")
        with open(p, "w") as f:
            json.dump(data, f)
        return p

    def run_scan(self, bars_paths, now="2026-12-14 10:15"):
        if isinstance(bars_paths, str):
            bars_paths = [bars_paths]
        args = [sys.executable, SCRIPT, "--now", now]
        for p in bars_paths:
            args += ["--bars", p]
        r = subprocess.run(args, capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def breakout_bars(self):
        last = bar("2026-12-14T15:05:00Z", 25.1, 25.45, 25.20, 25.40, 3000)
        return {"data": {"bars": {"AMD": flat_then(last)}}}

    def test_breakout_becomes_a_proposed_bracket_within_limits(self):
        out = self.run_scan(self.write_bars(self.breakout_bars()))
        self.assertEqual(out["result"], "proposals")
        orders = json.load(open(os.path.join(self.root, "trader", "orders.json")))["orders"]
        self.assertEqual(len(orders), 1)
        o = orders[0]
        self.assertEqual(o["order_class"], "bracket")
        self.assertLessEqual(o["plan"]["max_loss"], 1.0)
        self.assertLessEqual(int(o["qty"]) * o["plan"]["entry"], 100.0)
        self.assertEqual(o["plan"]["bar_time"], "2026-12-14T15:05:00Z")

    def test_orders_file_is_replaced_each_scan(self):
        self.run_scan(self.write_bars(self.breakout_bars()))
        self.run_scan(self.write_bars({"data": {"bars": {}}}))
        orders = json.load(open(os.path.join(self.root, "trader", "orders.json")))["orders"]
        self.assertEqual(orders, [])

    def test_duplicate_bar_is_not_proposed_twice(self):
        p = self.write_bars(self.breakout_bars())
        self.run_scan(p)
        out = self.run_scan(p)
        self.assertEqual(out["proposed"], 0)
        self.assertEqual(out["result"], "no_qualifying_setups")

    def test_missing_and_malformed_bars_are_skipped_safely(self):
        data = {"data": {"bars": {"AMD": None, "AAPL": "oops", "MSFT": [{"t": "x"}],
                                  "NVDA": [None, 5], "TSLA": flat_then(bar("2026-12-14T15:05:00Z", 1, 1, 1, None, 1))}}}
        out = self.run_scan(self.write_bars(data))
        self.assertIn(out["status"], ("ok", "partial"))
        self.assertEqual(out["proposed"], 0)

    def test_no_qualifying_setups_is_a_successful_scan(self):
        flat = {"data": {"bars": {"KO": flat_then(bar("2026-12-14T15:05:00Z", 25, 25.1, 24.95, 25.0, 1000))}}}
        out = self.run_scan(self.write_bars(flat))
        # one symbol of 20 is partial coverage, but a clean scan with no setup is still a success
        self.assertEqual(out["result"], "no_qualifying_setups")
        self.assertEqual(out["coverage"]["usable"], 1)

    def test_closed_market_is_refused_without_writes(self):
        out = self.run_scan(self.write_bars(self.breakout_bars()), now="2026-12-14 17:00")
        self.assertEqual(out["status"], "outside_entry_window")
        self.assertFalse(os.path.exists(os.path.join(self.root, "trader", "orders.json")))

    def test_dry_run_proposal_passes_the_risk_check(self):
        self.run_scan(self.write_bars(self.breakout_bars()))
        r = subprocess.run([sys.executable, CHECK, "--orders", os.path.join(self.root, "trader", "orders.json"),
                            "--config", os.path.join(self.root, "trader", "config.json"),
                            "--portfolio", os.path.join(self.root, "trader", "portfolio.json"),
                            "--prices", os.path.join(self.root, "trader", "prices.json"),
                            "--state", os.path.join(self.root, "trader", "state", "broker.json"),
                            "--now", "2026-12-14 10:15", "--no-write"],
                           capture_output=True, text=True, env=self.env)
        self.assertIn("passed", r.stdout)
        self.assertNotIn("BLOCK #", r.stdout)

    def test_entry_window_starts_at_0945_from_saved_rules(self):
        out = self.run_scan(self.write_bars(self.breakout_bars()), now="2026-12-14 09:40")
        self.assertEqual(out["status"], "outside_entry_window")

    def test_entry_window_closes_at_1530(self):
        out = self.run_scan(self.write_bars(self.breakout_bars()), now="2026-12-14 15:30")
        self.assertEqual(out["status"], "outside_entry_window")

    def test_batches_are_merged_and_coverage_reported(self):
        amd = self.breakout_bars()["data"]["bars"]["AMD"]
        b1 = self.write_bars({"data": {"bars": {"AMD": amd}, "next_page_token": None}})
        p2 = os.path.join(self.root, "b2.json")
        with open(p2, "w") as f:
            json.dump({"data": {"bars": {"KO": [], "MSFT": None}, "next_page_token": None}}, f)
        out = self.run_scan([b1, p2])
        self.assertEqual(out["proposed"], 1)
        self.assertEqual(out["coverage"]["expected"], 20)
        self.assertIn("KO", out["coverage"]["missing"])
        self.assertEqual(out["status"], "partial")

    def test_pagination_not_exhausted_rejects_that_batch(self):
        data = self.breakout_bars()
        data["data"]["next_page_token"] = "more-pages"
        out = self.run_scan(self.write_bars(data))
        self.assertEqual(out["proposed"], 0)
        self.assertIn("AMD", out["coverage"]["rejected"])
        self.assertIn("pagination", out["coverage"]["rejected"]["AMD"])

    def test_stale_bars_are_rejected(self):
        old = {"data": {"bars": {"AMD": flat_then(bar("2026-12-14T14:05:00Z", 25.1, 25.45, 25.2, 25.4, 3000))}}}
        out = self.run_scan(self.write_bars(old))
        self.assertEqual(out["proposed"], 0)
        self.assertIn("stale", out["coverage"]["rejected"]["AMD"])

    def test_full_coverage_is_status_ok(self):
        bars = {sym: flat_then(bar("2026-12-14T15:05:00Z", 25, 25.1, 24.95, 25.0, 1000))
                for sym in ["AMD", "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AVGO", "NFLX",
                            "JPM", "BAC", "WMT", "KO", "PEP", "XOM", "CVX", "DIS", "INTC", "ORCL"]}
        out = self.run_scan(self.write_bars({"data": {"bars": bars}}))
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["coverage"]["missing"], [])

    def test_script_has_no_broker_or_network_calls(self):
        src = open(SCRIPT).read()
        for banned in ("place_stock_order", "urllib", "requests", "socket", "http"):
            self.assertNotIn(banned, src)


if __name__ == "__main__":
    unittest.main()
