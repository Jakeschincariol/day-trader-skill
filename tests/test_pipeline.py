"""Tests for the coordinated trader-* pipeline (.claude/workflow/pipeline).

They run the real skill scripts on real saved bars (the backtest CSV) in temporary folders.
Nothing here touches the repo's trader/ folder or any broker.
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, ".."))
PIPE = os.path.join(REPO, ".claude", "workflow", "pipeline")
BARS = os.path.join(REPO, ".claude", "workflow", "backtest", "bars_5min.csv.gz")
sys.path.insert(0, PIPE)
import adapter  # noqa: E402

spec = importlib.util.spec_from_file_location("pipeline", os.path.join(PIPE, "pipeline.py"))
pipeline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pipeline)

NY = ZoneInfo("America/New_York")
DAY = date(2026, 12, 11)           # a Friday inside the backtest window; INTC triggers at 10:15
OPEN_STAGES = ["scan", "entry", "exit", "timemachine", "budget", "risk", "broker", "alerts"]


def make_root(config=True):
    root = tempfile.mkdtemp(prefix="pipe-test-")
    os.makedirs(os.path.join(root, "trader"))
    if config:
        shutil.copy(os.path.join(REPO, "trader", "config.json"), os.path.join(root, "trader", "config.json"))
    return root


def stages(root, stamp="2026-12-11-1015"):
    with open(os.path.join(root, "trader", "state", "pipeline", stamp + ".json")) as fh:
        return {s["stage"]: s for s in json.load(fh)["stages"]}


class Adapter(unittest.TestCase):
    def test_regular_hours_and_as_of_cut(self):
        out = tempfile.mkdtemp()
        written = adapter.day_charts(BARS, DAY, out, syms=["INTC"],
                                     until=datetime(2026, 12, 11, 10, 15, tzinfo=NY))
        self.assertEqual(written, ["INTC"])
        doc = json.load(open(os.path.join(out, "INTC.json")))["chart"]["result"][0]
        last = datetime.fromtimestamp(doc["timestamp"][-1], NY)
        self.assertLessEqual(last.time().hour * 60 + last.time().minute, 10 * 60 + 15)  # nothing after 10:15
        self.assertGreaterEqual(datetime.fromtimestamp(doc["timestamp"][0], NY).hour, 9)  # no pre-market
        self.assertIn("chartPreviousClose", doc["meta"])
        self.assertEqual(len(doc["indicators"]["quote"][0]["close"]), len(doc["timestamp"]))
        shutil.rmtree(out)

    def test_raw_and_csv_sources_agree(self):
        """Saved Alpaca JSON and the CSV give the same bars for one day."""
        from_csv = [b for b in adapter.load_bars(BARS)["INTC"] if b["t"].date() == DAY]
        self.assertGreater(len(from_csv), 50)
        bars = [{"t": b["t"].astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": b["v"]} for b in from_csv]
        bars += bars[:5]  # overlapping duplicates must be ignored
        out = tempfile.mkdtemp()
        raw = os.path.join(out, "intc.json")
        with open(raw, "w") as fh:
            json.dump({"data": {"bars": {"INTC": bars}}}, fh)
        from_raw = [b for b in adapter.load_bars([raw])["INTC"] if b["t"].date() == DAY]
        self.assertEqual([b["c"] for b in from_raw], [b["c"] for b in from_csv])
        shutil.rmtree(out)

    def test_history_chart_spans_the_window(self):
        out = tempfile.mkdtemp()
        path = os.path.join(out, "hist.json")
        n = adapter.hist_chart(BARS, date(2026, 9, 25), date(2026, 12, 18), path, "INTC")
        self.assertGreater(n, 4000)
        shutil.rmtree(out)


class FullRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = make_root()
        cls.rc = pipeline.main(["run", "--root", cls.root, "--day", DAY.isoformat(), "--now", "10:15",
                                "--syms", "INTC"])
        cls.st = stages(cls.root)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)

    def test_each_skill_script_runs(self):
        self.assertEqual(self.rc, 0)
        for name in OPEN_STAGES:
            self.assertIn(name, self.st, name)
        self.assertEqual(self.st["scan"]["status"], "ok")
        self.assertEqual(self.st["entry"]["status"], "ok")
        self.assertEqual(self.st["exit"]["status"], "ok")
        self.assertEqual(self.st["timemachine"]["status"], "ok")
        self.assertEqual(self.st["budget"]["status"], "ok")
        self.assertEqual(self.st["risk"]["status"], "pass")
        self.assertEqual(self.st["alerts"]["status"], "ok")

    def test_ticket_waits_for_approval_and_nothing_is_sent(self):
        self.assertEqual(self.st["broker"]["status"], "awaiting_approval")
        text = open(os.path.join(self.root, "trader", "state", "ticket-2026-12-11-1015.txt")).read()
        self.assertIn("waiting for your yes", text)
        self.assertIn('"order_class": "bracket"', text)
        with open(os.path.join(self.root, "trader", "state", "pipeline", "2026-12-11-1015.json")) as fh:
            summary = json.load(fh)
        self.assertEqual(summary["orders_placed"], 0)
        self.assertTrue(summary["execution"].startswith("none"))

    def test_plan_and_orders_are_written_by_the_scripts(self):
        plan = json.load(open(os.path.join(self.root, "trader", "plan.json")))
        self.assertEqual(plan["symbol"], "INTC")
        orders = json.load(open(os.path.join(self.root, "trader", "orders.json")))
        self.assertIsInstance(orders, (list, dict))

    def test_pipeline_has_no_execution_path(self):
        src = open(os.path.join(PIPE, "pipeline.py")).read()
        # The only paper_exec call allowed is the read-only "requests" listing.
        self.assertEqual(src.count('paper_exec.py"), "requests"'), 1)
        self.assertNotIn("place_stock_order", src)
        self.assertNotIn("ticket.py approve", src)
        self.assertNotIn('"record"', src)
        self.assertNotIn('"reconcile"', src)


class SafeguardsAndStates(unittest.TestCase):
    def test_halt_is_reported_and_analysis_still_runs(self):
        root = make_root()
        os.makedirs(os.path.join(root, "trader", "state"), exist_ok=True)
        open(os.path.join(root, "trader", "state", "HALT"), "w").close()
        pipeline.main(["run", "--root", root, "--day", DAY.isoformat(), "--now", "10:15", "--syms", "INTC"])
        st = stages(root)
        with open(os.path.join(root, "trader", "state", "pipeline", "2026-12-11-1015.json")) as fh:
            self.assertTrue(json.load(fh)["halted"])
        self.assertEqual(st["broker"]["status"], "awaiting_approval")  # analysis runs, nothing is sent
        shutil.rmtree(root, ignore_errors=True)

    def test_second_run_reuses_cached_results(self):
        root = make_root()
        args = ["run", "--root", root, "--day", DAY.isoformat(), "--now", "10:15", "--syms", "INTC"]
        pipeline.main(args)
        first = stages(root)
        self.assertFalse(any(s["cached"] for s in first.values()))
        pipeline.main(args)
        second = stages(root)
        for name in ["scan", "entry", "exit", "timemachine", "budget", "risk", "broker", "alerts"]:
            self.assertTrue(second[name]["cached"], name)
        shutil.rmtree(root, ignore_errors=True)

    def test_changed_time_is_a_new_computation(self):
        root = make_root()
        pipeline.main(["run", "--root", root, "--day", DAY.isoformat(), "--now", "10:15", "--syms", "INTC"])
        pipeline.main(["run", "--root", root, "--day", DAY.isoformat(), "--now", "11:15", "--syms", "INTC"])
        with open(os.path.join(root, "trader", "state", "pipeline", "2026-12-11-1115.json")) as fh:
            st = {s["stage"]: s for s in json.load(fh)["stages"]}
        self.assertFalse(st["scan"]["cached"])
        shutil.rmtree(root, ignore_errors=True)

    def test_no_setup_day_is_a_normal_result(self):
        root = make_root()
        # a window with no breakout for this symbol set (a weekday in the sample, early morning)
        pipeline.main(["run", "--root", root, "--day", DAY.isoformat(), "--now", "09:50", "--syms", "KO"])
        st = stages(root, "2026-12-11-0950")
        self.assertIn(st["scan"]["status"], ("ok", "no_setup"))  # both are normal outcomes
        shutil.rmtree(root, ignore_errors=True)

    def test_no_data_stops_cleanly(self):
        root = make_root()
        raw = os.path.join(root, "raw.txt")
        with open(raw, "w") as fh:
            fh.write('{"data":{"bars":{"AAPL":[]}}}')
        pipeline.main(["run", "--root", root, "--day", "2026-12-11", "--now", "10:15", "--raw", raw])
        st = stages(root)
        self.assertEqual(st["data"]["status"], "no_data")
        self.assertEqual(st["scan"]["status"], "skipped")
        self.assertEqual(st["broker"]["status"], "skipped")
        shutil.rmtree(root, ignore_errors=True)

    def test_analyst_is_blocked_without_a_real_sec_contact(self):
        root = make_root()
        cfg = os.path.join(root, "trader", "config.json")
        json.dump({"sec_user_agent": "Your Name you@example.com"}, open(cfg, "w"))
        run = pipeline.Run(root, DAY, "08:00", None, None)
        os.environ.pop("SEC_USER_AGENT", None)
        run.premarket_analyst()
        self.assertEqual(run.stages[-1]["status"], "blocked")
        shutil.rmtree(root, ignore_errors=True)

    def test_executor_refuses_until_reconciled(self):
        root = make_root()
        pipeline.main(["run", "--root", root, "--day", DAY.isoformat(), "--now", "10:15", "--syms", "AMD"])
        run = pipeline.Run(root, DAY, "10:15", None, None)
        run.stages = [{"stage": "risk", "status": "pass"}]
        run.partial = False
        run.executor()
        self.assertEqual(run.stages[-1]["status"], "blocked")
        shutil.rmtree(root, ignore_errors=True)

    def test_partial_run_never_reaches_executor(self):
        root = make_root()
        pipeline.main(["run", "--root", root, "--day", DAY.isoformat(), "--now", "10:15", "--syms", "AMD"])
        st = stages(root)
        self.assertEqual(st["executor"]["status"], "skipped")
        self.assertEqual(st["data"]["status"], "partial")
        shutil.rmtree(root, ignore_errors=True)

    def test_crash_detection_is_strict(self):
        self.assertTrue(pipeline.crashed("Traceback (most recent call last):\n  boom"))
        self.assertFalse(pipeline.crashed("No order: one share risks $3.39."))


class RiskPath(unittest.TestCase):
    def test_a_trade_over_the_loss_limit_is_refused_by_budget(self):
        root = make_root()
        pipeline.main(["run", "--root", root, "--day", DAY.isoformat(), "--now", "10:15", "--syms", "AMD"])
        st = stages(root)
        budget = [s for s in json.load(open(os.path.join(root, "trader", "state", "pipeline",
                  "2026-12-11-1015.json")))["stages"] if s["stage"] == "budget"]
        self.assertEqual(budget[0]["status"], "no_order")  # the first sizing attempt is the real answer
        self.assertIn("max loss", budget[0]["detail"])
        self.assertEqual(budget[-1]["status"], "skipped")
        self.assertEqual(st["risk"]["status"], "skipped")
        self.assertEqual(st["broker"]["status"], "skipped")
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
