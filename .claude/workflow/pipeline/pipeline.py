#!/usr/bin/env python3
"""Coordinated trader-* pipeline. Runs the 11 original skill scripts in stage order.

  python3 pipeline.py run --day 2026-12-11 --now 10:15 [--bars CSV | --raw FILE...] [--root DIR] [--syms A,B]
  python3 pipeline.py run --phase premarket --day ... --now 08:00
  python3 pipeline.py run --phase eod --day ... --now 16:15

Phases (when the scheduled task fires them, New York time):
  premarket  08:00   news, analyst, pelosi  (they need live Yahoo/SEC/House feeds)
  open_scan  10:20-15:20 every hour  scan, entry, exit, timemachine, budget, risk, broker, alerts
  eod        16:15   summary

Safeguards:
  * Every skill runs as its own script from its own folder, unchanged.
  * The pipeline has no order placement. It writes tickets that wait for your yes.
  * trader/state/HALT is reported in every summary. Analysis still runs while halted.
  * Charts are cut at --now, so no script sees prices after the as-of time.
  * Stage results are cached under trader/cache/stages, keyed on script, arguments and
    input contents. A rerun with the same inputs reuses the result and does not recompute.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
sys.path.insert(0, HERE)
import adapter  # noqa: E402

NY = ZoneInfo("America/New_York")
DEFAULT_BARS = os.path.join(REPO, ".claude", "workflow", "backtest", "bars_5min.csv.gz")
CODE_VERSION = "1"
REPLAYS = 10000
CANDIDATES = 3          # scan hits checked for a trigger, in scan order
HIST_DAYS = 100         # calendar days of history for the Time Machine (about 60 sessions)
PHASES = {
    "premarket": ["news", "analyst", "pelosi"],
    "open_scan": ["scan", "entry", "exit", "timemachine", "budget", "risk", "broker", "alerts"],
    "eod": ["summary"],
}


def script(name):
    return os.path.join(REPO, name)


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:20]


class Run:
    def __init__(self, root, day, now, bars, syms):
        self.root = root
        self.day = day
        self.now = now
        self.now_str = "%s %s" % (day.isoformat(), now)
        self.until = dt.datetime.combine(day, dt.time(*map(int, now.split(":"))), tzinfo=NY)
        self.bars = bars
        self.syms = syms
        self.stamp = "%s-%s" % (day.isoformat(), now.replace(":", ""))
        self.stages = []
        self.halted = os.path.exists(self.p("trader", "state", "HALT"))
        self.candidates = []
        self.triggered = None
        self.charts = self.p("trader", "cache", "charts", self.stamp)

    def p(self, *parts):
        return os.path.join(self.root, *parts)

    def rel(self, path):
        return os.path.relpath(path, self.root)

    def record(self, name, status, detail="", cached=False):
        self.stages.append({"stage": name, "status": status, "detail": detail, "cached": cached})

    # ---------- cached subprocess ----------
    def call(self, name, args, inputs, outputs):
        """Run one skill script. Cache on (args, input contents). Restore outputs on a hit."""
        in_hash = [(p, _file_digest(p)) for p in inputs]
        key = digest({"v": CODE_VERSION, "stage": name, "args": args, "inputs": in_hash})
        cdir = self.p("trader", "cache", "stages", name, key)
        if os.path.exists(os.path.join(cdir, "meta.json")):
            meta = json.load(open(os.path.join(cdir, "meta.json")))
            for o in outputs:  # mirror the cached result, including its absences
                dst = self.p(o)
                if o in meta["present"]:
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copy(os.path.join(cdir, o.replace("/", "__")), dst)
                elif os.path.exists(dst):
                    os.remove(dst)
            return meta["rc"], meta["stdout"], meta["stderr"], True
        for o in outputs:
            if os.path.exists(self.p(o)):
                os.remove(self.p(o))
        proc = subprocess.run([sys.executable, "-I", script(args[0])] + args[1:], cwd=self.root,
                              capture_output=True, text=True, timeout=1800)
        if not crashed(proc.stderr):  # exit 1 is an ordinary result, so cache it too
            os.makedirs(cdir, exist_ok=True)
            present = []
            for o in outputs:
                if os.path.exists(self.p(o)):
                    shutil.copy(self.p(o), os.path.join(cdir, o.replace("/", "__")))
                    present.append(o)
            json.dump({"rc": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr, "present": present},
                      open(os.path.join(cdir, "meta.json"), "w"))
        return proc.returncode, proc.stdout, proc.stderr, False

    # ---------- stages ----------
    def scan(self):
        rc, out, err, cached = self.call(
            "scan", [script("trader-scanner/scan.py"), "orb", "--offline", self.charts,
                     "--now", self.now_str, "--json"],
            _files(self.charts), ["trader/watchlist.json"])
        try:
            doc = json.loads(out)
        except ValueError:
            doc = None
        if doc is None or crashed(err):  # zero hits exits 1, so read the JSON before deciding
            return self.record("scan", "error", err.strip()[-200:])
        hits = doc.get("hits", [])
        self.candidates = [h["symbol"] for h in hits]
        if not self.candidates:
            return self.record("scan", "no_setup", "no opening-range breakouts so far", cached)
        self.record("scan", "ok", "%d hits: %s" % (len(hits), ", ".join(self.candidates)), cached)

    def entry(self):
        if not self.candidates:
            return self.record("entry", "skipped", "no scan hits")
        for sym in self.candidates[:CANDIDATES]:
            rc, out, err, cached = self.call(
                "entry:" + sym, [script("trader-entry/entry.py"), "check", sym, "--now", self.now_str,
                                 "--offline", self.charts, "--write", "trader/entry.json"],
                _files(self.charts), ["trader/entry.json"])
            if rc != 0:
                continue
            ent = json.load(open(self.p("trader", "entry.json")))
            if ent.get("status") == "triggered":
                self.triggered = sym
                return self.record("entry", "ok", "%s triggered" % sym, cached)
        self.record("entry", "no_trigger", "no candidate triggered by %s" % self.now)

    def exit(self):
        if not self.triggered:
            return self.record("exit", "skipped", "no entry")
        rc, out, err, cached = self.call(
            "exit", [script("trader-exit/exit.py"), "plan", "--from", "trader/entry.json", "--target", "2R",
                     "--config", "trader/config.json", "--write", "trader/plan.json"],
            [self.p("trader", "entry.json"), self.p("trader", "config.json")], ["trader/plan.json"])
        if rc != 0:
            return self.record("exit", "refused", (out + err).strip().splitlines()[-1][:200])
        self.record("exit", "ok", "stop and 2R target set", cached)

    def hist(self):
        """Time Machine history: last ~100 calendar days, cut at --now. Cached per symbol and time."""
        sym = json.load(open(self.p("trader", "plan.json")))["symbol"]
        first = self.day - dt.timedelta(days=HIST_DAYS)
        path = self.p("trader", "cache", "hist", "%s-%s-%s.json" % (sym, self.stamp, first))
        if not os.path.exists(path):
            adapter.hist_chart(self.bars, first, self.day, path, sym, until=self.until)
        return sym, path

    def timemachine(self):
        if not os.path.exists(self.p("trader", "plan.json")):
            return self.record("timemachine", "skipped", "no plan")
        sym, hist = self.hist()
        rc, out, err, cached = self.call(
            "timemachine", [script("trader-timemachine/timemachine.py"), "run", "--plan", "trader/plan.json",
                            "--offline", hist, "--now", self.now_str, "--replays", str(REPLAYS),
                            "--write", "trader/timemachine.json", "--json"],
            [self.p("trader", "plan.json"), hist], ["trader/timemachine.json"])
        if rc != 0:
            return self.record("timemachine", "error", (out + err).strip()[-200:])
        self.record("timemachine", "ok", "%d replays + history for %s" % (REPLAYS, sym), cached)

    def budget(self):
        if not os.path.exists(self.p("trader", "plan.json")):
            return self.record("budget", "skipped", "no plan")
        rc, out, err, cached = self.call(
            "budget", [script("trader-budget/size.py"), "--plan", "trader/plan.json", "--config",
                       "trader/config.json", "--now", self.now_str, "--write", "trader/orders.json"],
            [self.p("trader", "plan.json"), self.p("trader", "config.json")], ["trader/orders.json"])
        if crashed(err):
            return self.record("budget", "error", err.strip()[-200:])
        if os.path.exists(self.p("trader", "orders.json")):
            return self.record("budget", "ok", "one bracket order sized", cached)
        why = [l for l in (out + err).splitlines() if l.startswith("No order") or l.startswith("size.py:")]
        self.record("budget", "no_order", (why[-1] if why else "no order")[:200], cached)

    def risk(self):
        if not os.path.exists(self.p("trader", "orders.json")):
            return self.record("risk", "skipped", "no order to check")
        rc, out, err, cached = self.call(
            "risk", [script("trader-risk/check.py"), "--orders", "trader/orders.json", "--config",
                     "trader/config.json", "--now", self.now_str, "--today", self.day.isoformat(),
                     "--out", "trader/state/risk.json"],
            [self.p("trader", "orders.json"), self.p("trader", "config.json")], ["trader/state/risk.json"])
        m = re.search(r"(\d+) passed, (\d+) blocked", out)
        if crashed(err) or not m:
            return self.record("risk", "error", (out + err).strip()[-200:])
        passed, blocked = int(m.group(1)), int(m.group(2))
        self.record("risk", "pass" if passed else "blocked", "%d passed, %d blocked" % (passed, blocked), cached)

    def broker(self):
        if not self.passed_risk():
            return self.record("broker", "skipped", "no order passed risk")
        rc, out, err, cached = self.call(
            "broker", [script("trader-broker/ticket.py"), "show", "--orders", "trader/orders.json",
                       "--config", "trader/config.json", "--risk", "trader/state/risk.json",
                       "--now", self.now_str, "--today", self.day.isoformat()],
            [self.p("trader", "orders.json"), self.p("trader", "state", "risk.json")], [])
        if rc != 0:
            return self.record("broker", "error", err.strip()[-200:])
        path = self.p("trader", "state", "ticket-%s.txt" % self.stamp)
        with open(path, "w") as fh:
            fh.write(out)
        waiting = "waiting for your yes" in out
        self.record("broker", "awaiting_approval" if waiting else "not_ready",
                    "ticket at %s; nothing sent" % self.rel(path), cached)

    def passed_risk(self):
        return any(s["stage"] == "risk" and s["status"] == "pass" for s in self.stages)

    def alerts(self):
        if not os.path.exists(self.p("trader", "plan.json")):
            return self.record("alerts", "skipped", "no plan")
        quotes = self.p("trader", "cache", "quotes", self.stamp)
        adapter.day_charts(self.bars, self.day, quotes, syms=[self.triggered] if self.triggered else None,
                           until=self.until, prefix="yahoo-")
        rules = self.p("trader", "state", "alerts.json")
        if os.path.exists(rules):
            os.remove(rules)
        rc, out, err, _ = self.call(
            "alerts-add", [script("trader-alerts/alerts.py"), "add", "--from-plan", "--plan", "trader/plan.json",
                           "--config", "trader/config.json", "--rules", "trader/state/alerts.json"],
            [self.p("trader", "plan.json")], ["trader/state/alerts.json"])
        if crashed(err):
            return self.record("alerts", "error", (out + err).strip()[-200:])
        rc, out, err, cached = self.call(
            "alerts-check", [script("trader-alerts/alerts.py"), "check", "--offline", quotes, "--now", self.now_str,
                             "--rules", "trader/state/alerts.json", "--state", "trader/state/alerts_state.json",
                             "--prices-out", "trader/prices.json"],
            [self.p("trader", "plan.json")], [])
        if crashed(err):
            return self.record("alerts", "error", (out + err).strip()[-200:])
        self.record("alerts", "ok", out.strip().splitlines()[-1][:200], cached)

    def skipped_network(self, name, why):
        self.record(name, "skipped", why)

    def summary(self):
        out = {
            "day": self.day.isoformat(), "as_of": self.now + " ET", "halted": self.halted,
            "execution": "none: this pipeline sends no orders; trader-broker tickets wait for your yes",
            "orders_placed": 0, "stages": self.stages,
        }
        path = self.p("trader", "state", "pipeline", self.stamp + ".json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            json.dump(out, fh, indent=2)
        with open(self.p("trader", "state", "pipeline", "log.jsonl"), "a") as fh:
            fh.write(json.dumps({"stamp": self.stamp, "halted": self.halted,
                                 "stages": [(s["stage"], s["status"]) for s in self.stages]}) + "\n")
        return out, path


def crashed(err):
    """Skill scripts exit 1 for ordinary results (no order, nothing rang). A traceback is a crash."""
    return "Traceback" in err


def _files(folder):
    if not os.path.isdir(folder):
        return []
    return [os.path.join(folder, f) for f in sorted(os.listdir(folder))]


def _file_digest(path):
    if not os.path.exists(path):
        return None
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def run(args):
    day = dt.date.fromisoformat(args.day)
    root = os.path.abspath(args.root or REPO)
    bars = args.raw if args.raw else (args.bars or DEFAULT_BARS)
    r = Run(root, day, args.now, bars, args.syms)
    if args.phase == "eod":
        out, path = r.summary()
        print("summary written to " + r.rel(path))
        return 0
    if args.phase == "premarket":
        for name in PHASES["premarket"]:
            r.skipped_network(name, "needs a live feed this environment cannot reach (Yahoo/SEC/House)")
        out, path = r.summary()
        print(json.dumps({"phase": "premarket", "stages": out["stages"], "halted": r.halted}, indent=2))
        return 0
    # open_scan: build the as-of charts once, then run the chain
    shutil.rmtree(r.charts, ignore_errors=True)  # no files left over from an earlier run
    written = adapter.day_charts(r.bars, day, r.charts, syms=args.syms.split(",") if args.syms else None,
                                 until=r.until)
    if not written:
        r.record("scan", "no_data", "no bars for %s up to %s in the supplied files" % (day, args.now))
        for name in PHASES["open_scan"][1:]:
            r.record(name, "skipped", "no charts")
        out, path = r.summary()
        print(json.dumps({"day": out["day"], "stages": [(s["stage"], s["status"], s["detail"]) for s in r.stages],
                          "summary": r.rel(path)}, indent=2))
        return 0
    r.scan()
    r.entry()
    r.exit()
    r.timemachine()
    r.budget()
    r.risk()
    r.broker()
    r.alerts()
    out, path = r.summary()
    print(json.dumps({"day": out["day"], "as_of": out["as_of"], "halted": out["halted"],
                      "orders_placed": out["orders_placed"],
                      "stages": [(s["stage"], s["status"], s["detail"]) for s in r.stages],
                      "summary": r.rel(path)}, indent=2))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run")
    p.add_argument("--phase", choices=["premarket", "open_scan", "eod"], default="open_scan")
    p.add_argument("--day", required=True, help="session date, YYYY-MM-DD")
    p.add_argument("--now", required=True, help="as-of New York time, HH:MM")
    p.add_argument("--bars", help="saved bars CSV (default: the backtest bars file)")
    p.add_argument("--raw", nargs="+", help="saved Alpaca get_stock_bars result files (live day)")
    p.add_argument("--root", help="working folder holding trader/ (default: the repo)")
    p.add_argument("--syms", help="comma-separated tickers to limit the charts to")
    p.set_defaults(func=run)
    a = ap.parse_args(argv)
    return a.func(a)


if __name__ == "__main__":
    sys.exit(main())
