"""Mocked order lifecycle for paper_exec. The broker is a fake; no network, nothing sent."""
import datetime as dt, importlib.util, json, os, shutil, tempfile, unittest

ROOT = tempfile.mkdtemp(prefix="pexec_")
os.environ["TRADER_ROOT"] = ROOT
SPEC = importlib.util.spec_from_file_location(
    "paper_exec", os.path.join(os.path.dirname(__file__), "..", ".claude", "workflow", "paper_exec.py"))
PE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PE)

CFG = {"budget": 100, "max_loss_per_trade_usd": 1, "max_daily_loss_usd": 2, "max_order_usd": 100,
       "allow_margin": False, "allow_short": False, "allow_options": False,
       "paper": True, "broker": "alpaca"}


def order(qty=2, entry=25.4, stop=24.9, target=26.4, bar="2026-12-14T15:05:00Z"):
    return {"symbol": "AMD", "side": "buy", "qty": str(qty), "type": "market", "time_in_force": "day",
            "order_class": "bracket", "take_profit_limit_price": "%.2f" % target,
            "stop_loss_stop_price": "%.2f" % stop,
            "plan": {"entry": entry, "stop": stop, "target": target, "risk_per_share": round(entry - stop, 2),
                     "max_loss": round(qty * (entry - stop), 2), "bar_time": bar}}


class FakeBroker:
    def __init__(self):
        self.sent, self.status = [], {}

    def __call__(self, req):
        self.sent.append(req)
        self.status[req["client_order_id"]] = "filled"
        return {"status": "filled", "order_id": "mock-%d" % len(self.sent)}


class PaperExec(unittest.TestCase):
    def setUp(self):
        PE.ROOT = ROOT  # isolate this fixture from the other test classes
        shutil.rmtree(os.path.join(ROOT, "trader"), ignore_errors=True)
        os.makedirs(os.path.join(ROOT, "trader", "state"))
        self.write("config.json", CFG)
        self.broker = FakeBroker()

    def write(self, name, obj):
        with open(os.path.join(ROOT, "trader", name), "w") as f:
            json.dump(obj, f)

    def propose(self, *orders):
        self.write("orders.json", {"orders": list(orders)})
        self.write("state/approvals.json", {PE.client_id(o): "yes" for o in orders})

    def test_lifecycle_sends_one_bracket_after_approval(self):
        self.propose(order())
        res = PE.run_check(send=self.broker)
        self.assertEqual(res[0]["blocked"], [])
        self.assertEqual(len(self.broker.sent), 1)
        req = self.broker.sent[0]
        self.assertEqual(req["order_class"], "bracket")
        self.assertEqual(req["stop_loss_stop_price"], "24.90")
        self.assertEqual(req["take_profit_limit_price"], "26.40")

    def test_no_approval_means_nothing_is_sent(self):
        self.write("orders.json", {"orders": [order()]})
        res = PE.run_check(send=self.broker)
        self.assertEqual(self.broker.sent, [])
        self.assertTrue(any("no approval" in r for r in res[0]["blocked"]))

    def test_duplicate_is_never_sent_twice(self):
        self.propose(order())
        PE.run_check(send=self.broker)
        res = PE.run_check(send=self.broker)
        self.assertEqual(len(self.broker.sent), 1)
        self.assertTrue(any("duplicate" in r for r in res[0]["blocked"]))

    def test_stop_and_target_must_bracket_entry(self):
        bad = order(stop=25.5)  # stop above entry
        why = PE.check_order(bad, CFG, {"positions": [], "sent": {}, "realized_pnl_today": 0},
                             {PE.client_id(bad): "yes"})
        self.assertTrue(any("bracket" in r for r in why))

    def test_per_trade_risk_limit_blocks(self):
        big = order(qty=4)  # 4 x 0.50 = $2 at the stop, over $1
        why = PE.check_order(big, CFG, {"positions": [], "sent": {}, "realized_pnl_today": 0},
                             {PE.client_id(big): "yes"})
        self.assertTrue(any("per-trade" in r for r in why))

    def test_total_exposure_cap_blocks(self):
        o = order(qty=4, entry=30, stop=29.5, target=31)  # $120 cost, over $100
        why = PE.check_order(o, CFG, {"positions": [], "sent": {}, "realized_pnl_today": 0},
                             {PE.client_id(o): "yes"})
        self.assertTrue(any("exposure" in r for r in why))

    def test_daily_loss_limit_blocks_new_risk(self):
        o = order()
        state = {"positions": [{"symbol": "X", "exposure": 10, "max_loss": 1.9}], "sent": {},
                 "realized_pnl_today": 0}
        why = PE.check_order(o, CFG, state, {PE.client_id(o): "yes"})
        self.assertTrue(any("daily loss" in r for r in why))

    def test_daily_loss_already_hit_stops_everything(self):
        o = order()
        state = {"positions": [], "sent": {}, "realized_pnl_today": -2.0}
        why = PE.check_order(o, CFG, state, {PE.client_id(o): "yes"})
        self.assertTrue(any("already reached" in r for r in why))

    def test_emergency_stop_blocks_then_resume_allows(self):
        self.propose(order())
        open(os.path.join(ROOT, "trader", "state", "HALT"), "w").close()
        PE.run_check(send=self.broker)
        self.assertEqual(self.broker.sent, [])
        os.remove(os.path.join(ROOT, "trader", "state", "HALT"))
        PE.run_check(send=self.broker)
        self.assertEqual(len(self.broker.sent), 1)

    STANDING = {"authorized": True, "paper": True, "expires": "2099-01-01", "max_total_exposure_usd": 100,
                "max_loss_per_trade_usd": 1, "max_daily_loss_usd": 2}

    def test_unattended_send_with_standing_authorization_and_no_per_order_yes(self):
        self.write("state/standing.json", self.STANDING)
        self.write("orders.json", {"orders": [order()]})  # no approvals.json at all
        res = PE.run_check(send=self.broker, today="2026-12-16")
        self.assertEqual(res[0]["blocked"], [])
        self.assertEqual(res[0]["authorization"], "standing")
        self.assertEqual(len(self.broker.sent), 1)
        log = open(os.path.join(ROOT, "trader", "state", "exec_log.jsonl")).read().strip().splitlines()
        self.assertEqual(json.loads(log[-1])["auth"], "standing")

    def test_no_standing_and_no_approval_sends_nothing(self):
        self.write("orders.json", {"orders": [order()]})
        PE.run_check(send=self.broker, today="2026-12-16")
        self.assertEqual(self.broker.sent, [])

    def test_expired_standing_is_refused(self):
        self.write("state/standing.json", dict(self.STANDING, expires="2020-01-01"))
        self.write("orders.json", {"orders": [order()]})
        res = PE.run_check(send=self.broker, today="2026-12-16")
        self.assertEqual(self.broker.sent, [])
        self.assertIn("expired", res[0]["authorization"])

    def test_standing_wider_than_saved_rules_is_refused(self):
        self.write("state/standing.json", dict(self.STANDING, max_loss_per_trade_usd=5))
        self.write("orders.json", {"orders": [order()]})
        PE.run_check(send=self.broker, today="2026-12-16")
        self.assertEqual(self.broker.sent, [])

    def test_emergency_stop_overrides_standing(self):
        self.write("state/standing.json", self.STANDING)
        self.write("orders.json", {"orders": [order()]})
        open(os.path.join(ROOT, "trader", "state", "HALT"), "w").close()
        PE.run_check(send=self.broker, today="2026-12-16")
        self.assertEqual(self.broker.sent, [])
        os.remove(os.path.join(ROOT, "trader", "state", "HALT"))

    def test_standing_still_enforces_bracket_and_risk_limits(self):
        self.write("state/standing.json", self.STANDING)
        bad = order(stop=25.5)  # stop above entry
        self.write("orders.json", {"orders": [bad, order(qty=4)]})  # bad bracket, then $2 loss
        PE.run_check(send=self.broker, today="2026-12-16")
        self.assertEqual(self.broker.sent, [])

    def test_standing_duplicate_is_never_sent_twice(self):
        self.write("state/standing.json", self.STANDING)
        self.write("orders.json", {"orders": [order()]})
        PE.run_check(send=self.broker, today="2026-12-16")
        PE.run_check(send=self.broker, today="2026-12-16")
        self.assertEqual(len(self.broker.sent), 1)

    def test_grant_and_revoke_standing(self):
        self.assertIsNone(PE.standing_auth(CFG, "2026-12-16")[0])
        PE.grant_standing(7)
        auth, why = PE.standing_auth(dict(CFG), dt.date.today().isoformat())
        self.assertIsNotNone(auth, why)
        os.remove(os.path.join(ROOT, "trader", "state", "standing.json"))
        self.assertIsNone(PE.standing_auth(CFG, "2026-12-16")[0])

    def test_requests_lists_only_passing_orders_with_flat_fields(self):
        self.write("state/standing.json", self.STANDING)
        self.write("orders.json", {"orders": [order(), order(qty=4)]})  # second breaks the $1 limit
        ready = [r["request"] for r in PE.run_check(send=None, today="2026-12-16") if not r["blocked"]]
        self.assertEqual(len(ready), 1)
        self.assertEqual(ready[0]["stop_loss_stop_price"], "24.90")

    def test_record_fill_once_and_blocks_duplicate_records(self):
        self.write("state/standing.json", self.STANDING)
        o = order()
        self.write("orders.json", {"orders": [o]})
        cid = PE.client_id(o)
        self.assertTrue(PE.record_fill(cid, {"status": "filled", "order_id": "x"})["recorded"])
        self.assertFalse(PE.record_fill(cid, {"status": "filled"})["recorded"])
        blocked = PE.run_check(send=None, today="2026-12-16")[0]["blocked"]
        self.assertIn("duplicate: already sent as %s" % cid, blocked)

    def test_day_summary_counts_orders_sent_today(self):
        self.write("state/standing.json", self.STANDING)
        self.write("orders.json", {"orders": [order()]})
        PE.run_check(send=self.broker, today="2026-12-16")
        day = dt.datetime.now().strftime("%Y-%m-%d")
        summ = PE.day_summary(day)
        self.assertEqual(summ["orders_sent"], 1)
        self.assertEqual(summ["symbols"], ["AMD"])

    def test_no_leverage_or_short_flags_allowed(self):
        self.write("config.json", dict(CFG, allow_margin=True))
        self.propose(order())
        res = PE.run_check(send=None)
        self.assertTrue(any("margin" in r for r in res[0]["blocked"]))

    def test_daily_report_sums_today_only(self):
        fills = [{"date": "2026-12-14", "symbol": "AMD", "pnl": 0.8},
                 {"date": "2026-12-14", "symbol": "KO", "pnl": -1.0},
                 {"date": "2026-12-13", "symbol": "AAPL", "pnl": 5}]
        rep = PE.daily_report(fills, "2026-12-14")
        self.assertEqual((rep["trades"], rep["wins"], rep["losses"], rep["pnl"]), (2, 1, 1, -0.2))

    def test_client_id_is_stable_for_same_proposal(self):
        self.assertEqual(PE.client_id(order()), PE.client_id(order()))
        self.assertNotEqual(PE.client_id(order()), PE.client_id(order(bar="2026-12-14T15:10:00Z")))


class FillAccounting(unittest.TestCase):
    """Regression: a rejected order must not reserve exposure, and a partial fill counts only what filled."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="pexec_fill_")
        PE.ROOT = self.root  # the module reads its root once at import
        os.makedirs(os.path.join(self.root, "trader", "state"), exist_ok=True)
        with open(os.path.join(self.root, "trader", "config.json"), "w") as f:
            json.dump(CFG, f)
        o = order(qty=10, entry=25.0, stop=24.5, target=26.0)
        with open(os.path.join(self.root, "trader", "orders.json"), "w") as f:
            json.dump({"orders": [o]}, f)
        self.cid = PE.client_id(o)

    def positions(self):
        return json.load(open(os.path.join(self.root, "trader", "state", "broker.json")))["positions"]

    def test_rejected_order_reserves_no_exposure(self):
        PE.record_fill(self.cid, {"status": "rejected", "filled_qty": "0", "filled_avg_price": None})
        self.assertEqual(self.positions(), [])

    def test_partial_fill_counts_only_filled_quantity(self):
        PE.record_fill(self.cid, {"status": "partially_filled", "filled_qty": "4", "filled_avg_price": "25.10"})
        self.assertEqual(len(self.positions()), 1)
        self.assertAlmostEqual(self.positions()[0]["exposure"], 4 * 25.10, places=2)
        self.assertAlmostEqual(self.positions()[0]["max_loss"], 4 * 0.5, places=2)

    def test_full_fill_uses_fill_price_not_proposal_price(self):
        PE.record_fill(self.cid, {"status": "filled", "filled_qty": "10", "filled_avg_price": "25.20"})
        self.assertAlmostEqual(self.positions()[0]["exposure"], 10 * 25.20, places=2)


class Reconcile(unittest.TestCase):
    """Regression: unknown broker state must halt, never read as zero positions."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="pexec_rec_")
        PE.ROOT = self.root
        os.makedirs(os.path.join(self.root, "trader", "state"), exist_ok=True)
        with open(os.path.join(self.root, "trader", "config.json"), "w") as f:
            json.dump(CFG, f)

    def halted(self):
        return os.path.exists(os.path.join(self.root, "trader", "state", "HALT"))

    def test_unreadable_broker_state_halts_and_is_not_ok(self):
        r = PE.reconcile({"__unreadable__": "timeout"}, "2026-12-19")
        self.assertFalse(r["ok"])
        self.assertTrue(self.halted())

    def test_matching_empty_state_passes_and_is_recorded_for_today(self):
        r = PE.reconcile({"data": {"result": []}}, "2026-12-19")
        self.assertTrue(r["ok"])
        self.assertTrue(PE.is_reconciled("2026-12-19"))
        self.assertFalse(PE.is_reconciled("2026-12-20"))

    def test_broker_position_missing_locally_halts(self):
        r = PE.reconcile({"data": {"result": [{"symbol": "AMD", "qty": "3"}]}}, "2026-12-19")
        self.assertFalse(r["ok"])
        self.assertTrue(self.halted())

    def test_quantity_mismatch_halts(self):
        PE.save(PE.P("state", "broker.json"), {"positions": [{"symbol": "AMD", "qty": 3, "exposure": 75,
                                                             "max_loss": 1.5}], "sent": {}, "realized_pnl_today": 0})
        r = PE.reconcile([{"symbol": "AMD", "qty": "2"}], "2026-12-19")
        self.assertFalse(r["ok"])
        self.assertTrue(self.halted())

    def test_matching_position_passes(self):
        PE.save(PE.P("state", "broker.json"), {"positions": [{"symbol": "AMD", "qty": 3, "exposure": 75,
                                                             "max_loss": 1.5}], "sent": {}, "realized_pnl_today": 0})
        self.assertTrue(PE.reconcile([{"symbol": "AMD", "qty": "3"}], "2026-12-19")["ok"])


class PendingOrders(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="pexec_open_")
        PE.ROOT = self.root
        os.makedirs(os.path.join(self.root, "trader", "state"), exist_ok=True)

    def test_open_broker_order_halts_reconcile(self):
        r = PE.reconcile_all({"data": {"result": []}}, {"data": {"result": [{"symbol": "AMD", "id": "x"}]}}, "2026-12-19")
        self.assertFalse(r["ok"])
        self.assertTrue(os.path.exists(PE.P("state", "HALT")))

    def test_unreadable_orders_halts(self):
        r = PE.reconcile_all({"data": {"result": []}}, {"__unreadable__": "timeout"}, "2026-12-19")
        self.assertFalse(r["ok"])

    def test_no_open_orders_and_matching_positions_pass(self):
        r = PE.reconcile_all({"data": {"result": []}}, {"data": {"result": []}}, "2026-12-19")
        self.assertTrue(r["ok"])


if __name__ == "__main__":
    unittest.main()
