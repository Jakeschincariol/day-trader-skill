import copy
import gzip
import hashlib
import io
import json
import os
import random
import shutil
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout, redirect_stderr

from _load import load, FIX

tm = load("trader-timemachine", "timemachine")

DIR = os.path.join(FIX, "trader-timemachine")
TSLA = os.path.join(DIR, "TSLA-60d5m.json.gz")   # Yahoo v8 chart, range=60d interval=5m, fetched 2026-10-19 10:49 ET
with gzip.open(TSLA, "rt", encoding="utf-8") as _fh:
    TEXT = _fh.read()
NOW = "2026-10-19 10:50"
NOW_UTC = tm.parse_now(NOW)

# the reel's plan, as trader-exit writes it (CONTRACT.md)
PLAN = {"created_by": "trader-exit", "symbol": "TSLA", "side": "buy", "date": "2026-10-19", "setup": "orb",
        "entry": 364.18, "entry_time": "10:15 AM", "entry_bar": 8, "interval": "5m",
        "opening_range": {"high": 362.18, "low": 354.47, "minutes": 15},
        "stop": 358.32, "stop_rule": "or_mid", "stop_label": "opening-range midpoint",
        "target": 370.04, "target_r": 1.0, "target_label": "1R (one times the risk)",
        "risk_per_share": 5.86, "reward_risk": 1.0, "flat_by": "15:55"}

# fingerprints of the reel's refs/sim-out.json (sim.py mid 1, seed 19): proves bit-for-bit equality
SIM_BANDS = "b9b7c006a733c68b"
SIM_PATHS = "90f313ef40c576a0"
SIM_TRADES = "0058bef72b0dcdee"
SIM_HIST = {"lo": 351.75, "hi": 377.39,
            "bins": [107, 109, 128, 199, 252, 331, 465, 571, 689, 694, 757, 811, 761, 732, 686, 558, 503, 452,
                     327, 244, 160, 125, 102, 78]}
REEL_VERDICT = ("Inconclusive: the past sessions cannot tell this apart from break-even. The target came "
                "first in 53.6 % of the replays that hit one side; about 32 past sessions of such replays "
                "give a 95 % interval of 36.9 % to 69.4 %, and break-even is 50.0 %.")
REEL_LEAN = "Close to a coin flip: target first 29.4 % vs stop first 25.5 %."
# The reel's sim.py, reproduced draw for draw: the old bar-by-bar method over every full session (no
# outlier rule), run to the 4:00 PM close (the plan's own flat_by, 15:55, is now the default end).
# The defaults are now method block, pool triggered, outliers left out.
REEL = {"until": "16:00", "method": "bar", "pool": "all", "keep_outliers": True}
REEL_ARGS = ["--until", "16:00", "--method", "bar", "--pool", "all", "--keep-outliers"]


def sha(x):
    return hashlib.sha256(json.dumps(x).encode("utf-8")).hexdigest()[:16]


def plan(**kw):
    raw = dict(PLAN)
    raw.update(kw)
    return tm.normalize_plan(raw)


def machine(p=None, text=TEXT, now=NOW_UTC, **kw):
    return tm.time_machine(text, p or plan(), now, **kw)


def edited(fn):
    """The fixture's chart JSON, changed by fn(result), back as text."""
    doc = json.loads(TEXT)
    fn(doc["chart"]["result"][0])
    return json.dumps(doc)


def keep_bars(result, keep):
    """Keep only the bars where keep(ts) is true."""
    q = result["indicators"]["quote"][0]
    idx = [i for i, ts in enumerate(result["timestamp"]) if keep(ts)]
    result["timestamp"] = [result["timestamp"][i] for i in idx]
    for k in q:
        q[k] = [q[k][i] for i in idx]


def et(ts):
    return tm.to_eastern(tm.utc_of(ts))


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = tm.main(argv)
    return code, out.getvalue(), err.getvalue()


class Reel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = machine(**REEL)

    def test_the_reel_odds(self):
        m = self.doc["mc"]
        self.assertEqual((m["replays"], m["seed"], m["window"], m["until"]), (10000, 19, 2, "16:00"))
        self.assertEqual(m["pool_sessions"], 59)
        self.assertEqual(m["bars_left"], 69)
        self.assertEqual((m["pool_from"], m["pool_to"]), ("2026-07-27", "2026-10-16"))
        self.assertEqual(m["p_target"], 0.2938)
        self.assertEqual(m["p_stop"], 0.2548)
        self.assertEqual(m["p_neither"], 0.4514)
        self.assertEqual(m["p_green"], 0.5168)
        self.assertEqual(m["median_close"], 364.36)
        self.assertEqual(m["p5_close"], 355.54)
        self.assertEqual(m["p95_close"], 373.54)
        self.assertEqual(m["avg_R"], 0.034)
        self.assertEqual(m["r_at_target"], 1.0)

    def test_bit_for_bit_with_the_reel_sim(self):
        m = self.doc["mc"]
        self.assertEqual(sha(m["bands"]), SIM_BANDS)
        self.assertEqual(len(m["sample_paths"]), 160)
        self.assertEqual(sha(m["sample_paths"]), SIM_PATHS)
        self.assertEqual(m["hist"], SIM_HIST)
        self.assertEqual(m["bands"][-1], [355.42, 360.91, 364.46, 368.12, 373.65])

    def test_the_history_replay(self):
        h = self.doc["history"]
        self.assertEqual((h["sessions"], h["triggered"]), (59, 33))
        self.assertEqual((h["target"], h["stop"], h["close"], h["green"]), (13, 15, 5, 15))
        self.assertEqual(h["avg_R"], -0.062)
        self.assertEqual(h["rule"], {"setup": "orb", "or_minutes": 15, "stop_rule": "or_mid", "target_r": 1.0})
        slim = [{"date": t["date"], "entry": t["entry"], "outcome": t["outcome"], "R": t["R"]} for t in h["trades"]]
        self.assertEqual(sha(slim), SIM_TRADES)
        first = h["trades"][0]
        self.assertEqual((first["date"], first["entry"], first["stop"], first["target"], first["outcome"]),
                         ("2026-07-28", 307.97, 304.89, 311.05, "target"))

    def test_the_verdict_is_inconclusive(self):
        # 1R breaks even at 50 % of the replays that hit one side; the reel's target got 53.6 %, but 45 % of
        # the 59 sessions' replays hit neither, so the share rests on about 32 sessions and the 95 % Wilson
        # interval runs 36.9 % to 69.4 %: break-even is inside it
        self.assertEqual(self.doc["verdict"], REEL_VERDICT)
        self.assertTrue(self.doc["inconclusive"])
        gap, share, even = tm.lean(self.doc["mc"])
        self.assertEqual((round(share, 3), even), (0.536, 0.5))
        self.assertEqual(self.doc["verdict_notes"],
                         ["For information only: " + REEL_LEAN,
                          "45.1 % of the replays hit neither by 4:00 PM; the price at 4:00 PM decides those."])
        m = self.doc["mc"]
        self.assertEqual((m["n_sessions"], m["n_effective"], m["target_share"], m["target_share_ci95"],
                          m["break_even_share"]), (59, 32.4, 0.5355, [0.3693, 0.6943], 0.5))

    def test_the_interval_uses_sessions_not_replays(self):
        # the same odds from 10,000 replays of 59 sessions and of 5,000 sessions: only n changes the interval
        mc = {"p_target": 0.2938, "p_stop": 0.2548, "r_at_target": 1.0, "replays": 10000}
        self.assertTrue(tm.verdict(dict(mc, pool_sessions=59)).startswith(tm.INCONCLUSIVE))
        self.assertTrue(tm.verdict(dict(mc, pool_sessions=5000)).startswith("Close to a coin flip"))
        lo, hi = tm.wilson(0.5, 100)
        self.assertEqual((round(lo, 4), round(hi, 4)), (0.4038, 0.5962))
        self.assertIsNone(tm.wilson(0.5, 0))
        # a lopsided share stays conclusive even over 59 sessions
        self.assertTrue(tm.verdict({"p_target": 0.10, "p_stop": 0.60, "pool_sessions": 59}).startswith(
            "Strongly toward the stop"))

    def test_the_history_interval(self):
        # 13 target vs 15 stop: 46.4 % of 28 trades, and the interval covers 50 % by a wide margin
        h = self.doc["history"]
        self.assertEqual((h["target_share"], h["target_share_ci95"]), (0.4643, [0.2953, 0.6419]))
        self.assertIn("Target share 46.4 % of 28, 95 % interval 29.5 % to 64.2 %.", "\n".join(tm.report(self.doc)))

    def test_bands_start_at_the_entry(self):
        m = self.doc["mc"]
        self.assertEqual(m["bands"][0], [364.18] * 5)
        self.assertEqual(len(m["bands"]), 70)
        self.assertEqual((m["band_times"][0], m["band_times"][-1], len(m["band_times"])), ("10:15", "16:00", 70))
        self.assertTrue(all(p[0] == 364.18 and len(p) == 70 for p in m["sample_paths"]))

    def test_the_plan_is_carried_through(self):
        p = self.doc["plan"]
        self.assertEqual((p["symbol"], p["entry"], p["stop"], p["target"], p["entry_bar"], p["entry_time"]),
                         ("TSLA", 364.18, 358.32, 370.04, 8, "10:15 AM"))
        self.assertEqual((p["risk_per_share"], p["target_r"], p["flat_by"]), (5.86, 1.0, "15:55"))
        self.assertEqual(self.doc["warnings"], [])

    def test_the_text_report(self):
        text = "\n".join(tm.report(self.doc))
        for line in ("TSLA buy, Monday 2026-10-19: entry 364.18 at 10:15 AM (bar 8), stop 358.32, target 370.04",
                     "10,000 replays", "69 five-minute bars", "seed 19", "59 full sessions",
                     "target first   29.4 %", "stop first     25.5 %", "neither        45.1 %   still open at 4:00 PM",
                     "green          51.7 %", "median 364.36, 90 % of replays between 355.54 and 373.54",
                     "Average R: +0.034", "fired 33 times: 13 target, 15 stop, 5 neither. Average R -0.062",
                     REEL_VERDICT + "\nFor information only: " + REEL_LEAN + "\n45.1 % of the replays "
                     "hit neither by 4:00 PM; the price at 4:00 PM decides those.", "not a prediction", "--seed 19",
                     "95 % interval 36.9 % to 69.4 % over about 32 past sessions' worth of replays that hit a side "
                     "(break-even 50.0 %)"):
            self.assertIn(line, text)
        for word in ("profit", "P&L", "guarantee", "real time", "tick by tick"):
            self.assertNotIn(word, text)


class Default(unittest.TestCase):
    """The default run on the reel's plan: method block, pool triggered, outliers out, to its flat_by."""

    @classmethod
    def setUpClass(cls):
        cls.doc = machine()

    def test_the_default_numbers(self):
        m = self.doc["mc"]
        self.assertEqual((m["method"], m["block"], m["window"], m["pool"], m["until"], m["bars_left"]),
                         ("block", 6, 2, "triggered", "15:55", 68))
        self.assertEqual((m["pool_sessions"], m["full_sessions"], m["pool_from"], m["pool_to"]),
                         (24, 59, "2026-07-30", "2026-10-09"))
        self.assertEqual(m["outliers_left_out"], ["2026-09-25"])
        self.assertEqual((m["p_target"], m["p_stop"], m["p_neither"], m["p_green"]), (0.2821, 0.2267, 0.4912, 0.5212))
        self.assertEqual((m["median_close"], m["p5_close"], m["p95_close"], m["avg_R"]), (364.34, 356.05, 372.44, 0.045))
        self.assertEqual(sha(m["bands"]), "e40e3d2ed0e8d065")
        self.assertEqual(sha(m["sample_paths"]), "e699e2537f755b56")
        self.assertEqual(m["distinct_band_paths"], 2000)       # a real spread, not 24 outcomes

    def test_the_tsla_fixture_reads_inconclusive(self):
        # the history is 13 target vs 15 stop; the replays' 55.4 % rests on about 12 sessions that hit a side
        # (24 sessions, 49 % of the replays hit neither): 29.8 % to 78.5 %
        self.assertTrue(self.doc["inconclusive"])
        self.assertEqual(self.doc["verdict"], tm.INCONCLUSIVE + ". The target came first in 55.4 % of the replays "
                                              "that hit one side; about 12 past sessions of such replays give a 95 % "
                                              "interval of 29.8 % to 78.5 %, and break-even is 50.0 %.")
        self.assertEqual(self.doc["verdict_notes"][0], "For information only: Leans toward the target: target first "
                                                       "28.2 % vs stop first 22.7 %.")
        h = self.doc["history"]
        self.assertEqual((h["target"], h["stop"], h["sessions"]), (13, 15, 59))
        text = "\n".join(tm.report(self.doc))
        for line in ("Method block: each replay chains runs of 6 bars",
                     "Pool: the 24 of 59 full sessions where the plan's own rule triggered by 10:15 AM.",
                     "Left out 1 outlier session(s), largest bar range over 3x the median",
                     "over about 12 past sessions' worth of replays that hit a side", "built from 24 of TSLA's own last 59 full sessions"):
            self.assertIn(line, text)

    def test_the_new_default_differs_from_the_old_method(self):
        old = machine(**REEL)["mc"]
        new = machine(until="16:00", pool="all", keep_outliers=True)["mc"]     # only the method differs
        self.assertEqual((old["method"], new["method"]), ("bar", "block"))
        self.assertNotEqual((old["p_target"], old["p_stop"], old["median_close"]),
                            (new["p_target"], new["p_stop"], new["median_close"]))
        self.assertNotEqual(sha(old["bands"]), sha(new["bands"]))

    def test_block_is_deterministic_for_a_seed(self):
        a = machine(replays=1500, seed=5)["mc"]
        self.assertEqual(a, machine(replays=1500, seed=5)["mc"])
        self.assertNotEqual(a["sample_paths"], machine(replays=1500, seed=6)["mc"]["sample_paths"])
        self.assertNotEqual(a["bands"], machine(replays=1500, seed=5, block=3)["mc"]["bands"])

    def test_a_block_is_a_real_stretch_of_one_session(self):
        # session s, slot i: close ratio 1 + s / 1000 + i / 10**6, so every draw names its session and slot
        ratios = [[None] + [(1.0, 1.0, 1.0, 1 + s / 1000.0 + i / 1e6) for i in range(1, tm.SESSION_BARS)]
                  for s in range(30)]
        draw = tm.drawer("block", ratios, 8, 77, 2, 6)
        bars = draw(tm.random.Random(3))
        self.assertEqual(len(bars), 69)
        for b0 in range(0, 69, 6):
            run_ = [int(round((c - 1) * 1e6)) for _, _, _, c in bars[b0:b0 + 6]]
            s = {x // 1000 for x in run_}
            slots = [x % 1000 for x in run_]
            self.assertEqual(len(s), 1, run_)                                      # one session per block
            self.assertEqual(slots, list(range(slots[0], slots[0] + len(slots))))  # contiguous slots
            self.assertLessEqual(abs(slots[0] - (9 + b0)), 2)                      # same time of day +- 2
            self.assertTrue(1 <= slots[0] and slots[-1] <= 77)

    def test_day_yields_at_most_one_outcome_per_session(self):
        m = machine(method="day")["mc"]
        self.assertEqual((m["method"], m["pool_sessions"]), ("day", 24))
        self.assertLessEqual(m["distinct_band_paths"], 24)
        self.assertIn("at most 24 different outcomes", "\n".join(tm.report(machine(method="day", replays=200))))

    def test_reflection_at_the_slot_edges(self):
        # a block ending at slot 77 with a +2 shift is reflected to -2, never clipped onto 77
        self.assertEqual(tm.reflect_shift(2, 72, 77), -2)
        self.assertEqual(tm.reflect_shift(1, 72, 77), -1)
        self.assertEqual(tm.reflect_shift(-2, 1, 6), 2)
        self.assertEqual(tm.reflect_shift(1, 40, 45), 1)
        # over many draws the last slot is drawn no more often than the others
        ratios = [[None] + [(1.0, 1.0, 1.0, 1 + i / 1e6) for i in range(1, tm.SESSION_BARS)]]
        draw = tm.drawer("block", ratios, 76, 77, 2, 1)
        rng = tm.random.Random(1)
        seen = [int(round((draw(rng)[-1][3] - 1) * 1e6)) for _ in range(5000)]
        self.assertEqual(sorted(set(seen)), [75, 76, 77])
        self.assertLess(seen.count(77), seen.count(76))
        # the bar method keeps the reel's clipping, bit for bit (see Reel): slot 77 takes 3 of 5 draws there

    def test_the_pool_options(self):
        allp = machine(replays=200, pool="all")["mc"]
        self.assertEqual((allp["pool"], allp["pool_sessions"], allp["outliers_left_out"]), ("all", 58, ["2026-09-25"]))
        kept = machine(replays=200, pool="all", keep_outliers=True)["mc"]
        self.assertEqual((kept["pool_sessions"], kept["outliers_left_out"]), (59, []))
        # a 9:50 entry: only 9 past sessions had triggered by then, so the pool falls back to all, with a note
        doc = machine(plan(entry_bar=3, entry_time=None, stop_rule="pct"), replays=200)
        self.assertEqual((doc["mc"]["pool"], doc["mc"]["pool_sessions"]), ("all", 58))
        self.assertIn("only 9 past session(s) triggered by the entry bar", "\n".join(tm.report(doc)))
        # a setup the history does not know cannot pick triggered sessions either
        doc = machine(plan(setup="flag"), replays=200)
        self.assertEqual(doc["mc"]["pool"], "all")
        self.assertIn("pool triggered needs an orb plan", doc["mc"]["pool_notes"][0])
        for bad in (dict(method="tick"), dict(pool="some"), dict(block=0)):
            with self.assertRaises(tm.TMError):
                machine(replays=10, **bad)

    def test_an_outlier_is_left_out(self):
        def spike(res):   # one 10:00 bar on 2026-08-12 with a 12 % range, an earnings-sized candle
            q = res["indicators"]["quote"][0]
            for i, ts in enumerate(res["timestamp"]):
                t = et(ts)
                if t.date().isoformat() == "2026-08-12" and (t.hour, t.minute) == (10, 0):
                    q["high"][i] = q["close"][i] * 1.06
                    q["low"][i] = q["close"][i] * 0.94
        m = machine(text=edited(spike), replays=200, pool="all")["mc"]
        self.assertEqual(m["outliers_left_out"], ["2026-08-12", "2026-09-25"])
        self.assertEqual(machine(text=edited(spike), replays=200, pool="all", keep_outliers=True)["mc"]
                         ["outliers_left_out"], [])

    def test_the_cli_flags(self):
        code, text, err = run(["run", "--symbol", "TSLA", "--date", "2026-10-19", "--entry", "364.18", "--stop",
                               "358.32", "--target", "370.04", "--entry-time", "10:15 AM", "--offline", TSLA,
                               "--now", NOW, "--replays", "300", "--method", "day", "--pool", "all", "--json"])
        self.assertEqual(code, 0, err)
        m = json.loads(text)["mc"]
        self.assertEqual((m["method"], m["pool"], m["pool_sessions"]), ("day", "all", 58))
        code, text, err = run(["run", "--symbol", "TSLA", "--date", "2026-10-19", "--entry", "364.18", "--stop",
                               "358.32", "--target", "370.04", "--entry-time", "10:15 AM", "--offline", TSLA,
                               "--now", NOW, "--replays", "300", "--block", "12", "--json"])
        self.assertEqual(json.loads(text)["mc"]["block"], 12)


class Seeds(unittest.TestCase):
    def test_same_seed_same_numbers(self):
        a = machine(replays=2000, seed=5)["mc"]
        b = machine(replays=2000, seed=5)["mc"]
        self.assertEqual(a, b)

    def test_another_seed_gives_other_numbers(self):
        m = machine(seed=7)["mc"]
        self.assertNotEqual((m["p_target"], m["p_stop"], m["median_close"]), (0.2938, 0.2548, 364.36))
        self.assertAlmostEqual(m["p_target"] + m["p_stop"] + m["p_neither"], 1.0, places=6)
        self.assertNotEqual(sha(m["bands"]), SIM_BANDS)

    def test_the_draws_are_stable_across_pythons(self):
        # random.Random(seed), randint and choice are stable since Python 3.2; the reel numbers above
        # are the real proof, this pins the first draws so a failure points at the RNG
        r = random.Random(19)
        self.assertEqual([r.randint(-2, 2) for _ in range(8)], [-2, 2, -2, 2, -1, 1, 0, 2])
        self.assertEqual(r.choice(range(59)), 18)

    def test_window_and_replays(self):
        a = machine(replays=500, window=0)["mc"]
        self.assertEqual((a["replays"], a["window"]), (500, 0))
        self.assertNotEqual(a["bands"], machine(replays=500)["mc"]["bands"])
        with self.assertRaises(tm.TMError):
            machine(replays=0)
        with self.assertRaises(tm.TMError):
            machine(window=11)


class Fills(unittest.TestCase):
    def test_costs_come_off_r_and_move_break_even(self):
        free = machine(replays=2000)
        paid = machine(replays=2000, cost_bps=5)
        a, b = free["mc"], paid["mc"]
        # the same draws: the odds do not move, only R and break-even do
        self.assertEqual((a["p_target"], a["p_stop"], a["bands"]), (b["p_target"], b["p_stop"], b["bands"]))
        self.assertEqual((a["cost_bps"], a["cost_r"]), (0.0, 0.0))
        # 5 bps a side on 364.18 with a 5.86 risk: 2 x 0.0005 x 364.18 / 5.86 = 0.062R a round trip
        self.assertEqual((b["cost_bps"], b["cost_r"]), (5.0, 0.0621))
        self.assertAlmostEqual(a["avg_R"] - b["avg_R"], 0.062, delta=0.0015)
        self.assertEqual(tm.lean(a)[2], 0.5)
        self.assertAlmostEqual(tm.lean(b)[2], 1.0621 / 2, places=6)
        self.assertLess(paid["history"]["avg_R"], free["history"]["avg_R"])
        self.assertIn("Costs: not modeled (--cost-bps 0)", "\n".join(tm.report(free)))
        self.assertIn("Costs: modeled, 5 bps a side, about 0.062R a round trip", "\n".join(tm.report(paid)))
        self.assertIn("after costs", "\n".join(tm.report(paid)))
        with self.assertRaises(tm.TMError):
            machine(replays=10, cost_bps=-1)

    def test_a_gap_through_the_stop_fills_at_the_open(self):
        # one pool bar that opens 3 % down and never trades back up to the stop
        pool = [[(1.0, 1.0, 1.0, 1.0)] for _ in range(tm.SESSION_BARS)]
        pool[10] = [(0.97, 0.975, 0.96, 0.965)]
        mc = tm.simulate(pool, 100.0, 99.0, 102.0, 8, 20, replays=3, window=0)
        self.assertEqual((mc["p_stop"], mc["p_stop_gap"]), (1.0, 1.0))
        self.assertAlmostEqual(mc["avg_R"], -3.0, places=6)        # filled at 97.00, not at 99.00
        self.assertEqual(mc["avg_stop_R"], -3.0)
        # a sell mirrors it: a gap up through the stop
        pool[10] = [(1.03, 1.04, 1.025, 1.035)]
        mc = tm.simulate(pool, 100.0, 101.0, 98.0, 8, 20, replays=3, window=0, side="sell")
        self.assertAlmostEqual(mc["avg_R"], -3.0, places=6)
        # a bar that opens above the stop and trades down through it fills at the stop
        pool[10] = [(1.0, 1.0, 0.98, 0.985)]
        mc = tm.simulate(pool, 100.0, 99.0, 102.0, 8, 20, replays=3, window=0)
        self.assertEqual((mc["p_stop_gap"], mc["avg_R"]), (0.0, -1.0))

    def test_the_history_fills_a_gap_at_the_real_open(self):
        D = [{"o": 100.0, "h": 100.5, "l": 99.5, "c": 100.0, "v": 1000} for _ in range(tm.SESSION_BARS)]
        D[3] = {"o": 100.0, "h": 101.0, "l": 100.0, "c": 101.0, "v": 1000}   # closes above the range: entry 101
        D[4] = {"o": 98.0, "h": 98.5, "l": 97.5, "c": 98.0, "v": 1000}       # opens through the 100.00 stop
        rule = {"setup": "orb", "or_minutes": 15, "stop_rule": "or_mid", "target_r": 1.0}
        t = tm.history_replay([("2026-01-05", D)], rule, 77)["trades"][0]
        self.assertEqual((t["entry"], t["stop"], t["outcome"], t["fill"], t["R"]), (101.0, 100.0, "stop", 98.0, -3.0))

    def test_a_bar_that_touches_both_counts_as_the_stop(self):
        pool = [[(1.0, 1.0, 1.0, 1.0)] for _ in range(tm.SESSION_BARS)]
        pool[10] = [(1.0, 1.03, 0.98, 1.0)]
        mc = tm.simulate(pool, 100.0, 99.0, 102.0, 8, 20, replays=4, window=0)
        self.assertEqual((mc["p_stop"], mc["p_target"], mc["p_both_touched"]), (1.0, 0.0, 1.0))
        doc = machine(replays=500)
        self.assertIn("Both stop and target inside one bar: ", "\n".join(tm.report(doc)))


def flat_session(n=tm.SESSION_BARS):
    """A quiet session at 100: opening range 99.5 to 100.5, volume 1,000 a bar."""
    return [{"o": 100.0, "h": 100.5, "l": 99.5, "c": 100.0, "v": 1000} for _ in range(n)]


class EntryRules(unittest.TestCase):
    RULE = {"setup": "orb", "or_minutes": 15, "stop_rule": "or_mid", "target_r": 1.0}

    def test_flat_by_is_the_default_end(self):
        doc = machine(replays=300)
        m = doc["mc"]
        self.assertEqual((m["until"], m["until_from"], m["bars_left"]), ("15:55", "flat_by", 68))
        self.assertIn("end at 3:55 PM, the plan's flat-by time", "\n".join(tm.report(doc)))
        self.assertEqual(machine(plan(flat_by=None), replays=300)["mc"]["until"], "16:00")
        self.assertEqual(machine(replays=300, until="14:00")["mc"]["until_from"], "--until")
        # off the grid: the last bar that closes by then
        self.assertEqual(machine(plan(flat_by="15:52"), replays=300)["mc"]["until"], "15:50")
        with self.assertRaises(tm.TMError):
            plan(flat_by="late")

    def test_the_entry_window(self):
        D = flat_session()
        D[73]["c"] = 101.0                       # the 15:35 bar closes above the range: after the 15:30 cutoff
        self.assertIsNone(tm.trigger_bar(D, self.RULE, 77, True))
        D[70]["c"] = 101.0                       # 15:25 to 15:30: inside it
        self.assertEqual(tm.trigger_bar(D, self.RULE, 77, True), 70)
        self.assertIsNone(tm.trigger_bar(D, self.RULE, 77, True, (9 * 60 + 45, 15 * 60)))
        # a 5-minute opening range: the 9:35 to 9:40 bar closes before 9:45 and does not count
        D = flat_session()
        D[1]["c"] = 101.0
        D[2]["c"] = 101.0
        rule5 = dict(self.RULE, or_minutes=5)
        self.assertEqual(tm.trigger_bar(D, rule5, 77, True), 2)

    def test_a_last_bar_entry_is_not_a_trade(self):
        D = flat_session()
        D[60]["c"] = 101.0                       # closes at 14:35; replays end at 14:35 (last = 60)
        self.assertIsNone(tm.trigger_bar(D, self.RULE, 60, True))
        self.assertEqual(tm.history_replay([("2026-01-05", D)], self.RULE, 60)["triggered"], 0)
        self.assertEqual(tm.trigger_bar(D, self.RULE, 61, True), 60)

    def test_min_volume_x_skips_thin_bars(self):
        D = flat_session()
        D[5]["c"], D[5]["v"] = 101.0, 1200       # 1.2x the range bars' volume
        D[6]["c"], D[6]["v"] = 101.0, 2500       # 2.5x
        self.assertEqual(tm.trigger_bar(D, self.RULE, 77, True), 5)
        self.assertEqual(tm.trigger_bar(D, dict(self.RULE, min_volume_x=1.5), 77, True), 6)
        self.assertIsNone(tm.trigger_bar(D, dict(self.RULE, min_volume_x=3.0), 77, True))
        doc = machine(plan(min_volume_x=1.5), replays=200, **REEL)
        self.assertEqual(doc["history"]["rule"]["min_volume_x"], 1.5)
        self.assertLess(doc["history"]["triggered"], 33)

    def test_the_fixture_history_uses_the_window(self):
        h = machine(replays=200)["history"]
        self.assertEqual(h["entry_window"], ["09:45", "15:30"])
        self.assertEqual((h["triggered"], h["target"], h["stop"], h["close"], h["avg_R"]), (33, 13, 15, 5, -0.07))
        for t in h["trades"]:
            close = tm.parse_clock(t["time"], "t")
            self.assertTrue(9 * 60 + 45 <= close <= 15 * 60 + 30, t)

    def test_an_atr_stop_is_recomputed_on_each_session(self):
        p = plan(stop_rule="atr", stop=360.0, target=372.54, atr=2.7867, stop_label="1.5 x ATR(14) under the entry")
        doc = machine(p, replays=200)
        rule = doc["history"]["rule"]
        self.assertEqual((rule["stop_rule"], rule["atr_k"]), ("atr", 1.5))
        self.assertNotIn("stop_pct", rule)
        days = dict(tm.full_sessions(tm.split_sessions(tm.parse_bars(tm.chart_result(TEXT, "TSLA"), NOW_UTC)[1]),
                                     "2026-10-19")[0])
        stops = set()
        for t in doc["history"]["trades"]:
            D = days[t["date"]]
            kk = (tm.parse_clock(t["time"], "t") - tm.OPEN_MIN) // 5 - 1
            # trader-exit's ATR(14): true range over the last 14 bars up to and including the entry bar
            trs = [D[0]["h"] - D[0]["l"]] + [max(D[i]["h"] - D[i]["l"], abs(D[i]["h"] - D[i - 1]["c"]),
                                                 abs(D[i]["l"] - D[i - 1]["c"])) for i in range(1, kk + 1)]
            atr = sum(trs[-14:]) / len(trs[-14:])
            self.assertAlmostEqual(t["atr"], atr, places=4)
            self.assertEqual(t["stop"], tm.cents_away(t["entry"] - 1.5 * atr, True))
            stops.add(round((t["entry"] - t["stop"]) / t["entry"], 4))
        self.assertGreater(len(stops), 10)       # not one fixed percent
        # without a label, K is the plan's risk over its ATR; without an ATR it stays a percent
        rule = machine(dict(p, stop_label=None), replays=50)["history"]["rule"]
        self.assertEqual(rule["atr_k"], round(4.18 / 2.7867, 4))
        rule = machine(plan(stop_rule="atr", stop=360.0, target=372.54), replays=50)["history"]["rule"]
        self.assertEqual(rule["stop_rule"], "pct")

    def test_an_entry_outside_the_window_is_flagged(self):
        doc = machine(plan(entry_time="9:40 AM", entry_bar=1, entry=355.0, stop=352.0, target=358.0,
                           stop_rule="pct"), replays=100)
        self.assertTrue(any("outside trader-entry's window" in w for w in doc["warnings"]), doc["warnings"])

    def test_the_config_sets_the_window_and_the_costs(self):
        d = tempfile.mkdtemp()
        try:
            p, cfg = os.path.join(d, "plan.json"), os.path.join(d, "config.json")
            with open(p, "w") as fh:
                json.dump(PLAN, fh)
            with open(cfg, "w") as fh:
                json.dump({"no_entries_after": "10:00", "cost_bps": 3}, fh)
            code, text, err = run(["run", "--plan", p, "--offline", TSLA, "--now", NOW, "--replays", "200",
                                   "--config", cfg, "--json"])
            self.assertEqual(code, 0, err)
            doc = json.loads(text)
            self.assertEqual(doc["history"]["entry_window"], ["09:45", "10:00"])
            self.assertLess(doc["history"]["triggered"], 33)
            self.assertEqual(doc["mc"]["cost_bps"], 3.0)
            code, text, err = run(["run", "--plan", p, "--offline", TSLA, "--now", NOW, "--replays", "200",
                                   "--config", cfg, "--cost-bps", "0", "--json"])
            self.assertEqual(json.loads(text)["mc"]["cost_bps"], 0.0)       # the flag wins over the config
            with open(cfg, "w") as fh:
                fh.write("{nope")
            code, _, err = run(["run", "--plan", p, "--offline", TSLA, "--now", NOW, "--config", cfg])
            self.assertEqual(code, 1)
            self.assertIn("not valid JSON", err)
        finally:
            shutil.rmtree(d)


class Bars(unittest.TestCase):
    def setUp(self):
        self.result = tm.chart_result(TEXT, "TSLA")

    def test_the_in_progress_tick_is_dropped(self):
        meta, bars, dropped = tm.parse_bars(self.result, NOW_UTC)
        self.assertEqual(dropped, {"no_price": 0, "off_grid": 1, "not_complete": 1, "outside_hours": 0})
        last = bars[-1]
        self.assertEqual((last["date"], last["start"], last["slot"]), ("2026-10-19", "10:40", 14))
        # with the real clock (any time later) the data's own time still marks 10:45 as in progress
        self.assertEqual(tm.parse_bars(self.result, tm.parse_now(None))[1][-1]["start"], "10:40")
        entry = [b for b in bars if b["date"] == "2026-10-19" and b["slot"] == 8][0]
        self.assertEqual((entry["start"], entry["c"]), ("10:10", 364.1759948730469))

    def test_now_pins_the_clock(self):
        bars = tm.parse_bars(self.result, tm.parse_now("2026-10-19 10:12"))[1]
        today = [b for b in bars if b["date"] == "2026-10-19"]
        self.assertEqual(len(today), 8)
        with self.assertRaises(tm.TMError) as cm:
            machine(now=tm.parse_now("2026-10-19 10:12"))
        self.assertIn("not in the data", str(cm.exception))
        self.assertIn("10:05 bar", str(cm.exception))
        self.assertEqual(machine(now=tm.parse_now("2026-10-19 10:15"), replays=200)["mc"]["full_sessions"], 59)

    def test_daylight_saving(self):
        stamps = [1793367000,   # 2026-10-30 13:30Z = 9:30 EDT
                  1793629800,   # 2026-11-02 14:30Z = 9:30 EST
                  1793626200,   # 2026-11-02 13:30Z = 8:30 EST, before the open
                  1793649600]   # 2026-11-02 20:00Z = 15:00 EST
        res = {"meta": {"symbol": "X"}, "timestamp": stamps,
               "indicators": {"quote": [{"open": [1] * 4, "high": [1] * 4, "low": [1] * 4, "close": [1] * 4,
                                         "volume": [0] * 4}]}}
        meta, bars, dropped = tm.parse_bars(res, tm.parse_now("2026-11-03T00:00Z"))
        self.assertEqual([(b["date"], b["start"], b["slot"]) for b in bars],
                         [("2026-10-30", "09:30", 0), ("2026-11-02", "09:30", 0), ("2026-11-02", "15:00", 66)])
        self.assertEqual(dropped["outside_hours"], 1)
        self.assertEqual(tm.eastern_offset(tm.utc_of(1793367000)), -4)
        self.assertEqual(tm.eastern_offset(tm.utc_of(1793629800)), -5)

    def test_a_half_day_is_left_out(self):
        def cut(res):  # 2026-09-04 ends at 1:00 PM, like a real early close: 42 bars
            keep_bars(res, lambda ts: not (et(ts).date().isoformat() == "2026-09-04" and et(ts).hour >= 13))
        doc = machine(text=edited(cut), replays=300)
        self.assertEqual(doc["mc"]["full_sessions"], 58)
        self.assertEqual(doc["data"]["short_sessions_left_out"], [{"date": "2026-09-04", "bars": 42}])
        self.assertEqual(doc["history"]["sessions"], 58)
        self.assertNotIn("2026-09-04", [t["date"] for t in doc["history"]["trades"]])
        self.assertIn("Left out 1 short session", "\n".join(tm.report(doc)))

    def test_today_is_not_in_the_pool(self):
        doc = machine(replays=200, pool="all")
        self.assertEqual(doc["mc"]["pool_to"], "2026-10-16")
        self.assertNotIn("2026-10-19", [t["date"] for t in doc["history"]["trades"]])

    def test_a_missing_price_is_dropped(self):
        def hole(res):
            res["indicators"]["quote"][0]["close"][5] = None
        doc = machine(text=edited(hole), replays=200)
        self.assertEqual(doc["data"]["dropped"]["no_price"], 1)
        self.assertEqual(doc["mc"]["full_sessions"], 58)   # 2026-07-27 now has a gap

    def test_empty_and_broken_data(self):
        empty = json.dumps({"chart": {"result": [{"meta": {"symbol": "TSLA"}, "timestamp": [],
                                                  "indicators": {"quote": [{}]}}], "error": None}})
        with self.assertRaises(tm.TMError) as cm:
            machine(text=empty)
        self.assertIn("no complete 5-minute bars", str(cm.exception))
        gone = json.dumps({"chart": {"result": None, "error": {"code": "Not Found",
                                                               "description": "No data found, symbol may be delisted"}}})
        with self.assertRaises(tm.TMError) as cm:
            machine(text=gone)
        self.assertIn("No data found", str(cm.exception))
        with self.assertRaises(tm.TMError):
            machine(text="<html>rate limited</html>")

    def test_fewer_than_20_sessions_is_refused(self):
        def trim(res):
            keep_bars(res, lambda ts: et(ts).date().isoformat() >= "2026-09-22")
        with self.assertRaises(tm.TMError) as cm:
            machine(text=edited(trim))
        self.assertIn("only 19 full session(s)", str(cm.exception))
        self.assertIn("at least 20", str(cm.exception))

        def twenty(res):
            keep_bars(res, lambda ts: et(ts).date().isoformat() >= "2026-09-21")
        self.assertEqual(machine(text=edited(twenty), replays=200)["mc"]["full_sessions"], 20)

    def test_an_early_close_day_ends_the_replay_at_1_pm(self):
        # the fixture's bars moved onto the 30 trading days up to Friday 2026-11-27 (an NYSE 1:00 PM
        # close), across the Nov 1 clock change, with real New York times for every bar
        sessions = tm.full_sessions(tm.split_sessions(tm.parse_bars(tm.chart_result(TEXT, "TSLA"), NOW_UTC)[1]),
                                    "2026-10-19")[0][-30:]
        days, d = [], tm.datetime.date(2026, 11, 27)
        while len(days) < 30:
            if d.weekday() < 5 and d.isoformat() != "2026-11-26":
                days.append(d)
            d -= tm.datetime.timedelta(days=1)
        stamps, cols = [], {"open": [], "high": [], "low": [], "close": [], "volume": []}
        for day, (_, bars) in zip(sorted(days), sessions):
            for b in bars[:42] if day.isoformat() == "2026-11-27" else bars:
                local = tm.datetime.datetime.combine(day, tm.datetime.time(9, 30)) + tm.datetime.timedelta(
                    minutes=5 * b["slot"])
                stamps.append(int((tm.eastern_to_utc(local) - tm.EPOCH).total_seconds()))
                for k, f in (("open", "o"), ("high", "h"), ("low", "l"), ("close", "c"), ("volume", "v")):
                    cols[k].append(b[f])
        text = json.dumps({"chart": {"result": [{"meta": {"symbol": "TSLA"}, "timestamp": stamps,
                                                 "indicators": {"quote": [cols]}}]}})
        last = sessions[-1][1]
        p = plan(date="2026-11-27", entry=round(last[8]["c"], 2), stop=round(last[8]["c"], 2) - 5,
                 target=round(last[8]["c"], 2) + 5, stop_rule="pct")
        later = tm.parse_now("2026-11-28 12:00")
        doc = machine(dict(p, flat_by=None), text=text, now=later, replays=300)
        self.assertEqual((doc["mc"]["until"], doc["mc"]["bars_left"], doc["mc"]["full_sessions"]), ("13:00", 33, 29))
        self.assertIn("to 1:00 PM", "\n".join(tm.report(doc)))
        # the plan's flat_by 15:55 moves up with the early close, as trader-exit does it: 12:55
        doc = machine(p, text=text, now=later, replays=300)
        self.assertEqual((doc["mc"]["until"], doc["mc"]["until_from"], doc["mc"]["bars_left"]), ("12:55", "flat_by", 32))
        self.assertIn("moved up to 12:55 for the early close", doc["warnings"][0])
        # and the entry cutoff moves up three hours with the close: 15:30 becomes 12:30
        self.assertEqual(doc["history"]["entry_window"], ["09:45", "12:30"])
        self.assertEqual(tm.entry_window(None, tm.EARLY_MIN), (9 * 60 + 45, 12 * 60 + 30))
        self.assertEqual(tm.entry_window({"no_entries_after": "11:00"}, tm.EARLY_MIN), (9 * 60 + 45, 11 * 60))
        with self.assertRaises(tm.TMError) as cm:
            machine(p, text=text, now=later, until="15:55", replays=10)
        self.assertIn("early close", str(cm.exception))

    def test_the_data_must_be_the_plans_ticker(self):
        with self.assertRaises(tm.TMError) as cm:
            machine(plan(symbol="AAPL"))
        self.assertIn("data is for TSLA", str(cm.exception))


class Plans(unittest.TestCase):
    def test_an_entry_not_in_the_data_is_refused(self):
        with self.assertRaises(tm.TMError) as cm:
            machine(plan(date="2026-10-20"))
        self.assertIn("not in the data", str(cm.exception))
        self.assertIn("no bars for that day", str(cm.exception))
        with self.assertRaises(tm.TMError) as cm:      # 10:50 has not happened in this data yet
            machine(plan(entry_time="10:55 AM", entry_bar=None))
        self.assertIn("not in the data", str(cm.exception))

    def test_plan_checks(self):
        cases = [
            (dict(entry_time="10:17 AM", entry_bar=None), "5-minute grid"),
            (dict(entry_time="4:00 PM", entry_bar=None), "between 9:35 AM and 3:55 PM"),
            (dict(entry_bar=9), "disagrees with itself"),
            (dict(entry_time=None, entry_bar=None), "entry_time"),
            (dict(interval="1m"), "7 days of 1-min bars"),
            (dict(stop=365.0), "stop < entry < target"),
            (dict(side="short"), "buy or sell"),
            (dict(symbol=""), "ticker"),
            (dict(entry="abc"), "number for entry"),
            (dict(date="Oct 19"), "date like"),
            (dict(opening_range={"minutes": 7}), "multiple of 5"),
        ]
        for change, words in cases:
            with self.assertRaises(tm.TMError, msg=change) as cm:
                plan(**change)
            self.assertIn(words, str(cm.exception), change)

    def test_entry_bar_or_entry_time_alone(self):
        self.assertEqual(plan(entry_time=None)["entry_time"], "10:15 AM")
        self.assertEqual(plan(entry_bar=None)["entry_bar"], 8)
        self.assertEqual(plan(entry_time="10:15", entry_bar=None)["entry_bar"], 8)
        self.assertEqual(plan(entry_time="10:15am", entry_bar=None)["entry_bar"], 8)

    def test_until_cuts_the_replay(self):
        doc = machine(until="15:55", replays=500)
        m = doc["mc"]
        self.assertEqual((m["until"], m["bars_left"], m["band_times"][-1]), ("15:55", 68, "15:55"))
        self.assertIn("still open at 3:55 PM", "\n".join(tm.report(doc)))
        self.assertEqual(machine(until="3:55 PM", replays=500)["mc"], m)
        for bad, words in (("10:15 AM", "nothing to replay"), ("16:05", "no later than 4:00 PM"),
                           ("15:57", "5-minute grid"), ("noon", "New York time")):
            with self.assertRaises(tm.TMError) as cm:
                machine(until=bad, replays=10)
            self.assertIn(words, str(cm.exception), bad)

    def test_an_entry_outside_its_bar_is_flagged(self):
        doc = machine(plan(entry=368.0, stop=362.0, target=374.0), replays=200)
        self.assertIn("outside that bar's range", doc["warnings"][0])

    def test_stop_rounds_away_from_the_entry(self):
        self.assertEqual(tm.cents_away(358.325, True), 358.32)
        self.assertEqual(tm.cents_away(358.325, False), 358.33)
        self.assertEqual(tm.cents_away(354.4700012207031, True), 354.47)
        self.assertEqual(tm.cents_away(354.46999999999997, True), 354.47)

    def test_the_stop_rule_is_worked_out_when_not_given(self):
        rule = machine(plan(stop_rule=None), replays=100)["history"]["rule"]
        self.assertEqual(rule["stop_rule"], "or_mid")
        rule = machine(plan(stop_rule=None, stop=354.47, target=373.89), replays=100)["history"]["rule"]
        self.assertEqual((rule["stop_rule"], rule["target_r"]), ("or_low", 1.0))
        rule = machine(plan(stop_rule="atr", stop=360.0, target=372.54), replays=100)["history"]["rule"]
        self.assertEqual((rule["stop_rule"], rule["stop_pct"], rule["target_r"]), ("pct", 1.1478, 2.0))

    def test_a_setup_other_than_orb_skips_the_history(self):
        doc = machine(plan(setup="flag"), replays=200)
        self.assertIsNone(doc["history"]["rule"])
        self.assertIn("orb", doc["history"]["note"])
        self.assertEqual(doc["mc"]["full_sessions"], 59)
        self.assertIn("History: skipped", "\n".join(tm.report(doc)))

    def test_a_sell_plan_mirrors_the_rules(self):
        doc = machine(plan(side="sell", stop=370.04, target=358.32, stop_rule="or_high"), replays=2000)
        m = doc["mc"]
        self.assertAlmostEqual(m["p_target"] + m["p_stop"] + m["p_neither"], 1.0, places=6)
        self.assertEqual(m["r_at_target"], 1.0)
        self.assertEqual(doc["history"]["rule"]["stop_rule"], "or_high")
        for t in doc["history"]["trades"]:
            self.assertTrue(t["target"] < t["entry"] < t["stop"], t)
        self.assertIn("below the entry", "\n".join(tm.report(doc)))

    def test_the_verdict_thresholds_at_1r(self):
        # 1R: the target's share of the replays that hit one side against 50 %
        self.assertTrue(tm.verdict({"p_target": 0.30, "p_stop": 0.26}).startswith("Close to a coin flip"))
        self.assertTrue(tm.verdict({"p_target": 0.40, "p_stop": 0.30}).startswith("Leans toward the target"))
        self.assertTrue(tm.verdict({"p_target": 0.20, "p_stop": 0.30}).startswith("Leans toward the stop"))
        self.assertTrue(tm.verdict({"p_target": 0.60, "p_stop": 0.30}).startswith("Strongly toward the target"))
        self.assertEqual(tm.verdict({"p_target": 0.10, "p_stop": 0.60, "r_at_target": 1.0}),
                         "Strongly toward the stop: target first 10.0 % vs stop first 60.0 %.")
        self.assertEqual(tm.verdict({"p_target": 0.0, "p_stop": 0.0, "until": "15:55"}),
                         "No replay reached the target or the stop by 3:55 PM: the price at 3:55 PM decides every one.")

    def test_a_2r_target_is_judged_against_its_break_even(self):
        # the live TSLA run of 2026-10-20 (entry 370.58, stop 367.06, 2R target 377.62): it needs 33 %, got 32 %
        mc = {"p_target": 0.241, "p_stop": 0.505, "p_neither": 0.254, "r_at_target": 2.0, "avg_R": 0.095}
        self.assertEqual(tm.verdict(mc), "Close to break-even: at 2R the target has to come first in 33 % of the "
                                         "replays that hit one side; it did in 32 % (target first 24.1 % vs stop "
                                         "first 50.5 %).")
        self.assertEqual(tm.verdict_notes(mc), [])
        lean = dict(mc, p_target=0.15, p_stop=0.55)
        self.assertTrue(tm.verdict(lean).startswith("Leans toward the stop: at 2R the target has to come first in "
                                                    "33 % of the replays that hit one side; it did in 21 %"))
        self.assertEqual(tm.verdict_notes(lean), ["Average R is +0.095 all the same: the replays that hit neither "
                                                  "pull it the other way."])
        self.assertTrue(tm.verdict(dict(mc, p_target=0.30, p_stop=0.40)).startswith("Leans toward the target"))
        self.assertTrue(tm.verdict(dict(mc, p_target=0.40, p_stop=0.40)).startswith("Strongly toward the target"))
        self.assertIn("at 1.5R the target has to come first in 40 %", tm.verdict(dict(mc, r_at_target=1.5)))

    def test_2r_on_the_fixture_near_break_even(self):
        # stop 362.00, 2R target 368.54: 33.5 % vs 62.4 % looks lopsided, but 2R only needs a third
        doc = machine(plan(stop=362.0, target=368.54, stop_rule="pct"), **REEL)
        m = doc["mc"]
        # avg_R was +0.068 while every stop filled at exactly -1R; 0.43 % of the replays gap through the
        # 362.00 stop and fill at the bar's open, which takes it to +0.067 (the draws are unchanged)
        self.assertEqual((m["r_at_target"], m["p_target"], m["p_stop"], m["avg_R"]), (2.0, 0.3345, 0.6238, 0.067))
        self.assertEqual((m["p_stop_gap"], m["avg_stop_R"]), (0.0043, -1.001))
        self.assertEqual(doc["verdict"], tm.INCONCLUSIVE + ". The target came first in 34.9 % of the replays that "
                                         "hit one side; about 57 past sessions of such replays give a 95 % interval of "
                                         "23.8 % to 47.9 %, and break-even is 33.3 %.")
        self.assertEqual(doc["verdict_notes"], [
            "For information only: Close to break-even: at 2R the target has to come first in 33 % of the "
            "replays that hit one side; it did in 35 % (target first 33.5 % vs stop first 62.4 %)."])

    def test_2r_on_the_fixture_a_clear_lean(self):
        # the reel's entry and stop with a 2R target 375.90: the target first only 4.0 % vs stop first 25.6 %
        doc = machine(plan(target=375.90), **REEL)
        m = doc["mc"]
        self.assertEqual((m["r_at_target"], m["p_target"], m["p_stop"], m["p_neither"], m["avg_R"]),
                         (2.0, 0.0397, 0.2558, 0.7045, 0.042))
        # 70 % of the replays hit neither, so the 13 % share rests on about 17 sessions: 4.1 % to 36.0 % covers
        # the 33 % break-even. Before the interval used every session it read "Strongly toward the stop" while
        # the same run's average R was +0.042.
        self.assertTrue(doc["inconclusive"])
        self.assertEqual(doc["verdict"], tm.INCONCLUSIVE + ". The target came first in 13.4 % of the replays that "
                                         "hit one side; about 17 past sessions of such replays give a 95 % interval "
                                         "of 4.1 % to 36.0 %, and break-even is 33.3 %.")
        self.assertEqual(doc["verdict_notes"], [
            "For information only: Strongly toward the stop: at 2R the target has to come first in 33 % of the "
            "replays that hit one side; it did in 13 % (target first 4.0 % vs stop first 25.6 %).",
            "70.5 % of the replays hit neither by 4:00 PM; the price at 4:00 PM decides those.",
            "Average R is +0.042 all the same: the replays that hit neither pull it the other way."])
        text = "\n".join(tm.report(doc))
        self.assertIn(doc["verdict"] + "\n" + doc["verdict_notes"][0] + "\n" + doc["verdict_notes"][1]
                      + "\n" + doc["verdict_notes"][2], text)


class IntervalEvidence(unittest.TestCase):
    """The interval's n is the sessions behind the replays that hit a side, not every session."""

    def test_n_is_the_sessions_that_hit_a_side(self):
        mc = {"pool_sessions": 59, "p_target": 0.04, "p_stop": 0.26, "r_at_target": 2.0, "cost_r": 0.0}
        lo, hi, n = tm.share_interval(mc)
        self.assertAlmostEqual(n, 59 * 0.30, places=6)
        wide = tm.wilson(0.04 / 0.30, 59)
        self.assertLess(lo, wide[0])          # fewer trials, a wider interval
        self.assertGreater(hi, wide[1])

    def test_day_method_reads_inconclusive_where_the_old_n_overclaimed(self):
        # one whole past session per replay: 24 sessions, only about half hit a side. With n = 24 the share
        # 74.6 % came out "Strongly toward the target" (interval 54.7 % to 87.7 %); on the 12 sessions that
        # actually hit a side it is inconclusive.
        doc = machine(**dict(REEL, method="day", pool="triggered", keep_outliers=False))
        m = doc["mc"]
        self.assertLess(m["n_effective"], m["n_sessions"])
        self.assertTrue(doc["inconclusive"], doc["verdict"])

    def test_no_side_hit_means_no_interval(self):
        self.assertIsNone(tm.share_interval({"pool_sessions": 24, "p_target": 0.0, "p_stop": 0.0}))


class OutlierFilterHasNoLookahead(unittest.TestCase):
    def session(self, spike_at=None):
        D = [{"o": 100.0, "h": 100.1, "l": 99.9, "c": 100.0} for _ in range(tm.SESSION_BARS)]
        if spike_at is not None:
            D[spike_at] = {"o": 100.0, "h": 110.0, "l": 90.0, "c": 100.0}
        return D

    def test_a_spike_after_the_entry_bar_is_not_counted(self):
        quiet, late, early = self.session(), self.session(spike_at=40), self.session(spike_at=3)
        k = 8
        self.assertEqual(tm.largest_range(late, k), tm.largest_range(quiet, k))
        self.assertGreater(tm.largest_range(early, k), tm.largest_range(quiet, k))
        self.assertGreater(tm.largest_range(late), tm.largest_range(quiet))   # the whole day still sees it


class Network(unittest.TestCase):
    def setUp(self):
        self.calls, self.sleeps = [], []
        self._get, self._sleep = tm._get, tm._sleep
        tm._sleep = self.sleeps.append

    def tearDown(self):
        tm._get, tm._sleep = self._get, self._sleep

    def answer(self, codes):
        codes = list(codes)

        def fake(url, timeout=20):
            self.calls.append(url.split(".finance")[0].split("//")[1])
            code = codes.pop(0)
            if code != 200:
                raise urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(b""))
            return TEXT
        tm._get = fake

    def test_url_and_user_agent(self):
        self.assertEqual(tm.chart_url("tsla"),
                         "https://query2.finance.yahoo.com/v8/finance/chart/TSLA?range=60d&interval=5m")
        self.assertIn("/chart/BRK-B?", tm.chart_url("brk.b", "query1"))
        self.assertEqual(tm.UA, "Mozilla/5.0 (compatible; day-trader-skill/2.0; "
                                "+https://github.com/Jakeschincariol/day-trader-skill)")

    def test_429_waits_retries_then_falls_back_to_query1(self):
        self.answer([429, 429, 200])
        self.assertEqual(tm.fetch_chart("TSLA"), TEXT)
        self.assertEqual(self.calls, ["query2", "query2", "query1"])
        self.assertEqual(self.sleeps, [tm.BACKOFF, tm.PAUSE])

    def test_one_429_then_ok(self):
        self.answer([429, 200])
        self.assertEqual(tm.fetch_chart("TSLA"), TEXT)
        self.assertEqual(self.calls, ["query2", "query2"])

    def test_5xx_falls_back(self):
        self.answer([503, 200])
        self.assertEqual(tm.fetch_chart("TSLA"), TEXT)
        self.assertEqual(self.calls, ["query2", "query1"])

    def test_rate_limited_everywhere_is_one_plain_line(self):
        self.answer([429, 429, 429, 429])
        with self.assertRaises(tm.TMError) as cm:
            tm.fetch_chart("TSLA")
        self.assertIn("rate limiting", str(cm.exception))

    def test_404(self):
        self.answer([404])
        with self.assertRaises(tm.TMError) as cm:
            tm.fetch_chart("ZZZZ")
        self.assertIn("check the ticker", str(cm.exception))

    def test_run_over_the_network_path(self):
        self.answer([200])
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, "plan.json")
            with open(p, "w") as fh:
                json.dump(PLAN, fh)
            code, text, _ = run(["run", "--plan", p, "--now", NOW, "--replays", "300"])
            self.assertEqual(code, 0)
            self.assertEqual(self.calls, ["query2"])
        finally:
            shutil.rmtree(d)


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.plan = os.path.join(self.d, "trader", "plan.json")
        os.makedirs(os.path.dirname(self.plan))
        with open(self.plan, "w") as fh:
            json.dump(PLAN, fh, indent=2)
        self.out = os.path.join(self.d, "trader", "timemachine.json")

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_run_with_the_plan_end_to_end(self):
        code, text, err = run(["run", "--plan", self.plan, "--offline", TSLA, "--now", NOW, *REEL_ARGS, "--write", self.out])
        self.assertEqual(code, 0, err)
        self.assertIn("target first   29.4 %", text)
        self.assertIn(REEL_VERDICT + "\nFor information only: " + REEL_LEAN, text)
        self.assertIn("Wrote %s." % self.out, text)
        self.assertIn("/trader-budget", text)
        with open(self.out) as fh:
            doc = json.load(fh)
        self.assertEqual(sorted(k for k in ("plan", "mc", "history") if k in doc), ["history", "mc", "plan"])
        self.assertEqual(doc["created_by"], "trader-timemachine")
        self.assertEqual(doc["source"], "offline")
        self.assertEqual((doc["mc"]["p_target"], doc["mc"]["avg_R"]), (0.2938, 0.034))
        self.assertEqual(sha(doc["mc"]["sample_paths"]), SIM_PATHS)
        self.assertEqual((doc["history"]["triggered"], doc["history"]["avg_R"]), (33, -0.062))
        self.assertEqual(doc["plan"]["from"], self.plan)

    def test_json_output(self):
        code, text, _ = run(["run", "--plan", self.plan, "--offline", TSLA, "--now", NOW, *REEL_ARGS, "--json"])
        self.assertEqual(code, 0)
        doc = json.loads(text)
        self.assertEqual(doc["mc"]["p_stop"], 0.2548)
        self.assertNotIn("sample_paths", doc["mc"])
        self.assertEqual(doc["verdict"], REEL_VERDICT)
        self.assertEqual((doc["mc"]["n_sessions"], doc["mc"]["target_share_ci95"]), (59, [0.3693, 0.6943]))
        self.assertFalse(os.path.exists(self.out))

    def test_the_plan_as_flags_matches_the_file(self):
        code, text, err = run(["run", "--symbol", "tsla", "--date", "2026-10-19", "--entry", "364.18",
                               "--stop", "358.32", "--target", "370.04", "--entry-time", "10:15 AM",
                               "--offline", TSLA, "--now", NOW, "--json", *REEL_ARGS])
        self.assertEqual(code, 0, err)
        doc = json.loads(text)
        self.assertEqual((doc["mc"]["p_target"], doc["mc"]["p_green"]), (0.2938, 0.5168))
        self.assertEqual(doc["plan"]["stop_rule"], "or_mid")
        self.assertEqual((doc["history"]["target"], doc["history"]["stop"], doc["history"]["avg_R"]), (13, 15, -0.062))
        code, _, err = run(["run", "--symbol", "TSLA", "--entry", "364.18", "--offline", TSLA])
        self.assertEqual(code, 1)
        self.assertIn("--stop", err)

    def test_offline_folder_and_default_paths(self):
        shutil.copy(TSLA, self.d)
        cwd = os.getcwd()
        os.chdir(self.d)
        try:
            code, text, err = run(["run", "--offline", ".", "--now", NOW, "--replays", "500", "--write"])
            self.assertEqual(code, 0, err)
            self.assertTrue(os.path.exists(os.path.join("trader", "timemachine.json")))
            code, text, err = run(["chart", "--from"])
            self.assertEqual(code, 0, err)
            self.assertIn("* median", text)
            with open(os.path.join("trader", "timemachine.json")) as fh:
                self.assertEqual(json.load(fh)["mc"]["replays"], 500)
        finally:
            os.chdir(cwd)

    def test_errors_are_one_plain_line(self):
        for argv in (["run", "--plan", os.path.join(self.d, "nope.json")],
                     ["run", "--plan", self.plan, "--offline", os.path.join(self.d, "missing.json.gz")],
                     ["run", "--plan", self.plan, "--offline", TSLA, "--until", "9:00"],
                     ["chart", "--from", os.path.join(self.d, "nope.json")]):
            code, text, err = run(argv)
            self.assertEqual(code, 1, argv)
            self.assertEqual(len(err.strip().splitlines()), 1, err)
            self.assertTrue(err.startswith("timemachine.py: "), err)
            self.assertNotIn("Traceback", err)
        self.assertEqual(run([])[0], 1)

    def test_chart(self):
        run(["run", "--plan", self.plan, "--offline", TSLA, "--now", NOW, *REEL_ARGS, "--write", self.out])
        code, text, _ = run(["chart", "--from", self.out])
        self.assertEqual(code, 0)
        lines = text.splitlines()
        self.assertIn("2,000 replay paths from the 10:15 AM entry (seed 19)", lines[0])
        self.assertTrue(any(l.startswith("   370.04 |") and l.endswith("  target") for l in lines))
        self.assertTrue(any(l.startswith("   358.32 |") and l.endswith("  stop") for l in lines))
        self.assertTrue(any(l.startswith("   364.18 |*") and l.endswith("  entry") for l in lines))
        self.assertIn("10:15", text)
        self.assertIn("4:00", text)
        self.assertEqual(lines[-3:], [REEL_VERDICT, "For information only: " + REEL_LEAN,
                                      "45.1 % of the replays hit neither by 4:00 PM; the price at 4:00 PM decides those."])
        code, again, _ = run(["chart", "--plan", self.plan, "--offline", TSLA, "--now", NOW, *REEL_ARGS])
        self.assertEqual(again, text)


class SchemaVersion(unittest.TestCase):
    """trader/timemachine.json and the plan it reads are contract files (SCHEMAS.md)."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.plan = os.path.join(self.d, "plan.json")
        self.out = os.path.join(self.d, "timemachine.json")

    def tearDown(self):
        shutil.rmtree(self.d)

    def put(self, plan):
        with open(self.plan, "w") as fh:
            json.dump(plan, fh)

    def test_the_result_file_is_stamped_schema_1_first(self):
        self.put(PLAN)
        code, _, err = run(["run", "--plan", self.plan, "--offline", TSLA, "--now", NOW, "--replays", "200",
                            "--write", self.out])
        self.assertEqual(code, 0, err)
        with open(self.out) as fh:
            doc = json.load(fh)
        self.assertEqual(doc["schema"], 1)
        self.assertEqual(next(iter(doc)), "schema")
        code, text, _ = run(["chart", "--from", self.out])        # and chart still reads its own file
        self.assertEqual(code, 0)

    def test_a_plan_with_schema_1_or_no_key_runs_and_a_newer_one_is_refused(self):
        for plan in (PLAN, dict(PLAN, schema=1)):
            self.put(plan)
            code, _, err = run(["run", "--plan", self.plan, "--offline", TSLA, "--now", NOW, "--replays", "100"])
            self.assertEqual(code, 0, err)
        self.put(dict(PLAN, schema=2))
        code, _, err = run(["run", "--plan", self.plan, "--offline", TSLA, "--now", NOW, "--replays", "100"])
        self.assertEqual(code, 1)
        self.assertIn("schema 2", err)
        self.assertIn("only knows schema 1", err)
        self.put(dict(PLAN, schema=True))
        code, _, err = run(["run", "--plan", self.plan, "--offline", TSLA, "--now", NOW, "--replays", "100"])
        self.assertEqual(code, 1)
        self.assertIn("not a whole number", err)

    def test_a_newer_result_file_is_refused_by_chart(self):
        self.put(PLAN)
        run(["run", "--plan", self.plan, "--offline", TSLA, "--now", NOW, "--replays", "100", "--write", self.out])
        with open(self.out) as fh:
            doc = json.load(fh)
        doc["schema"] = 2
        with open(self.out, "w") as fh:
            json.dump(doc, fh)
        code, _, err = run(["chart", "--from", self.out])
        self.assertEqual(code, 1)
        self.assertIn("schema 2", err)


if __name__ == "__main__":
    unittest.main()
