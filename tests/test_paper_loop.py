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

    def run_scan(self, bars_path, now="2026-12-14 10:15"):
        r = subprocess.run([sys.executable, SCRIPT, "--bars", bars_path, "--now", now],
                           capture_output=True, text=True, env=self.env)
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
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["proposed"], 0)

    def test_no_qualifying_setups_is_a_successful_scan(self):
        flat = {"data": {"bars": {"KO": flat_then(bar("2026-12-14T15:05:00Z", 25, 25.1, 24.95, 25.0, 1000))}}}
        out = self.run_scan(self.write_bars(flat))
        self.assertEqual((out["status"], out["result"]), ("ok", "no_qualifying_setups"))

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

    def test_script_has_no_broker_or_network_calls(self):
        src = open(SCRIPT).read()
        for banned in ("place_stock_order", "urllib", "requests", "socket", "http"):
            self.assertNotIn(banned, src)


if __name__ == "__main__":
    unittest.main()
