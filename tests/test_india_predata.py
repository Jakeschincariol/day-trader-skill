"""Pre-Stage-2 requirements: calendar consistency, the sample master can never pass as verified,
and unverified charge rates are disclosed in every calculation."""
import contextlib
import copy
import datetime as dt
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

import india_support
import synthetic_allowance
from india_support import ROOT, fixture
from india_market import cli
from india_market.charges import (UNVERIFIED_BANNER, UNVERIFIED_SHORT, ChargesConfig, leg_charges, round_trip)
from india_market.clock import parse_ist
from india_market.errors import CalendarError, ChargesError, InstrumentError
from india_market.instruments import DEFAULT_MASTER_PATH, MAX_MASTER_AGE_DAYS, InstrumentMaster
from india_market.ledger import PaperLedger
from india_market.nse_calendar import DEFAULT_CALENDAR_PATH, NSECalendar

# TEST ONLY: this module uses the synthetic instrument bundle through the command-line tools
setUpModule, tearDownModule = synthetic_allowance.for_module()

T = parse_ist


def raw(name):
    with open(fixture(name), encoding="utf-8") as fh:
        return json.load(fh)


class CalendarConsistency(unittest.TestCase):
    def test_every_shipped_claim_is_inside_confirmed_coverage(self):
        with open(DEFAULT_CALENDAR_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        cal = NSECalendar.from_dict(data)               # loading enforces the rule
        for day in list(cal.holidays) + list(cal.special):
            self.assertTrue(cal.is_covered(day), day)
        self.assertEqual(data["special_sessions"], [])  # the unconfirmed Muhurat claim is gone
        self.assertTrue(any("Muhurat" in n for n in data["notes"]))

    def test_claims_outside_coverage_are_refused(self):
        for key, entry in (("holidays", None), ("special_sessions", None)):
            data = raw("calendar-test.json")
            if key == "holidays":
                data["holidays"]["2031-05-01"] = "unconfirmed"
            else:
                data["special_sessions"].append({"date": "2031-05-03", "open": "10:00", "close": "11:00", "name": "x"})
            with self.assertRaises(CalendarError, msg=key):
                NSECalendar.from_dict(data)

    def test_the_removed_session_date_is_unknown_not_open_or_closed(self):
        cal = NSECalendar.from_file()
        self.assertEqual(cal.market_state(T("2026-11-08 14:30"))["state"], "unknown_calendar")


class SampleMasterCanNeverPassAsVerified(unittest.TestCase):
    def test_file_name_and_content_say_so(self):
        self.assertIn("SAMPLE_NOT_VERIFIED", os.path.basename(DEFAULT_MASTER_PATH))
        with open(DEFAULT_MASTER_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertIs(data["sample"], True)
        self.assertIs(data["verified"], False)
        self.assertIn("SAMPLE DATA, NOT VERIFIED", data["WARNING"])
        for row in data["instruments"]:
            self.assertTrue(row["name"].startswith("[SAMPLE] "), row["name"])
            self.assertIs(row["verified"], False)

    def test_the_shipped_sample_is_never_usable(self):
        m = InstrumentMaster.from_file()
        self.assertTrue(m.sample)
        self.assertFalse(m.verified)
        for when in ("2026-12-17 10:00", "2026-12-18 10:00", "2027-06-01 10:00"):
            self.assertEqual(m.verification_problem(T(when))[0], "UNVERIFIED_INSTRUMENT_DATA")

    def test_a_sample_file_cannot_be_marked_verified(self):
        data = raw("instruments-test.json")
        data["sample"] = True
        with self.assertRaises(InstrumentError):
            InstrumentMaster.from_dict(data)
        with open(DEFAULT_MASTER_PATH, encoding="utf-8") as fh:
            shipped = json.load(fh)
        shipped["verified"] = True
        shipped.update(source="x", verified_by="me")
        with self.assertRaises(InstrumentError):
            InstrumentMaster.from_dict(shipped)

    def test_verified_needs_a_human_attestation(self):
        for key in ("source", "verified_by", "as_of"):
            data = raw("instruments-test.json")
            data[key] = ""
            with self.assertRaises(InstrumentError, msg=key):
                InstrumentMaster.from_dict(data)
        data = raw("instruments-test.json")
        data["verified"] = "yes"
        with self.assertRaises(InstrumentError):
            InstrumentMaster.from_dict(data)
        data = raw("instruments-test.json")
        data["as_of"] = "last week"
        with self.assertRaises(InstrumentError):
            InstrumentMaster.from_dict(data)

    def test_default_is_unverified_when_the_flag_is_absent(self):
        data = raw("instruments-test.json")
        del data["verified"]
        m = InstrumentMaster.from_dict(data)
        self.assertEqual(m.verification_problem(T("2030-03-05 10:00"))[0], "UNVERIFIED_INSTRUMENT_DATA")

    def test_age_limit(self):
        m = InstrumentMaster.from_dict(raw("instruments-test.json"))           # as_of 2030-03-03
        base = dt.date(2030, 3, 3)

        def at(days):
            return T((base + dt.timedelta(days=days)).isoformat() + " 10:00")
        self.assertIsNone(m.verification_problem(at(0)))
        self.assertIsNone(m.verification_problem(at(MAX_MASTER_AGE_DAYS)))      # exactly at the limit: fine
        code, why = m.verification_problem(at(MAX_MASTER_AGE_DAYS + 1))         # one day over: stale
        self.assertEqual(code, "STALE_INSTRUMENT_DATA")
        self.assertIn("refresh", why)
        self.assertIsNone(m.verification_problem(at(-1)))                       # a day of timezone slack
        self.assertEqual(m.verification_problem(at(-2))[0], "UNVERIFIED_INSTRUMENT_DATA")   # future-dated

    def test_ledger_refuses_the_sample_and_stale_masters_and_changes_nothing(self):
        cal, cfg = india_support.test_calendar(), india_support.test_charges()
        for master, expected, when in ((InstrumentMaster.from_file(), "UNVERIFIED_INSTRUMENT_DATA", "2030-03-05 10:00"),
                                       (india_support.test_master(), "STALE_INSTRUMENT_DATA", "2030-03-12 10:00")):
            led = PaperLedger.create("1000", T("2030-03-05 09:00"), cal, master, cfg)
            before = copy.deepcopy({k: v for k, v in led.state.items() if k != "rejections"})
            with self.assertRaises(Exception) as ctx:
                led.buy("RELIANCE", 1, "500", T(when))
            self.assertEqual(getattr(ctx.exception, "code", None), expected)
            self.assertEqual({k: v for k, v in led.state.items() if k != "rejections"}, before)
            self.assertEqual(led.rejections(1)[0]["code"], expected)

    def test_cli_banner_names_the_problem_on_every_command(self):
        for argv in (["status"], ["costs", "--qty", "1", "--buy", "500", "--sell", "512"]):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                cli.main(argv + ["--now", "2026-12-17 10:00"])
            first = buf.getvalue().splitlines()[0]
            self.assertTrue(first.startswith("*** INSTRUMENT DATA NOT VERIFIED"), first)
            self.assertIn("SAMPLE", first)


class UnverifiedChargesAreDisclosed(unittest.TestCase):
    def verified_cfg(self):
        data = raw("charges-test.json")
        data.update(verified=True, source="Groww pricing page and contract note 2030-03-01",
                    verified_by="test suite", verified_on="2030-03-01")
        return ChargesConfig(data)

    def test_default_rates_are_unverified_and_say_so(self):
        cfg = india_support.test_charges()
        self.assertFalse(cfg.verified)
        self.assertEqual(cfg.disclosure(), UNVERIFIED_BANNER)
        self.assertIn("ESTIMATE", UNVERIFIED_BANNER)
        self.assertFalse(ChargesConfig.from_file().verified)

    def test_every_calculation_result_carries_the_flag_and_text(self):
        cfg = india_support.test_charges()
        self.assertFalse(leg_charges(cfg, "BUY", 1, "500", "INTRADAY").rates_verified)
        rt = round_trip(cfg, 1, "500", "512", "INTRADAY")
        self.assertIs(rt["rates_verified"], False)
        self.assertEqual(rt["disclosure"], UNVERIFIED_BANNER)

    def test_verified_requires_provenance(self):
        for key in ("source", "verified_by", "verified_on"):
            data = raw("charges-test.json")
            data.update(verified=True, source="s", verified_by="v", verified_on="d")
            data[key] = " "
            with self.assertRaises(ChargesError, msg=key):
                ChargesConfig(data)
        data = raw("charges-test.json")
        data["verified"] = "true"
        with self.assertRaises(ChargesError):
            ChargesConfig(data)

    def test_attested_rates_drop_the_warning(self):
        cfg = self.verified_cfg()
        self.assertTrue(cfg.verified)
        self.assertEqual(cfg.disclosure(), "")
        rt = round_trip(cfg, 1, "500", "512", "INTRADAY")
        self.assertEqual((rt["rates_verified"], rt["disclosure"]), (True, ""))

    def test_ledger_trades_and_valuations_carry_it(self):
        cal, master = india_support.test_calendar(), india_support.test_master()
        for cfg, flag in ((india_support.test_charges(), False), (self.verified_cfg(), True)):
            led = PaperLedger.create("1000", T("2030-03-05 09:00"), cal, master, cfg)
            t = led.buy("RELIANCE", 1, "500", T("2030-03-05 10:00"))
            self.assertIs(t["charges_verified"], flag)
            self.assertEqual(UNVERIFIED_SHORT in t["warnings"], not flag)
            m = led.mark_to_market({"RELIANCE": "505"})
            self.assertIs(m["charges_verified"], flag)
            self.assertEqual(bool(m["disclosure"]), not flag)

    def test_cli_discloses_at_the_top_and_after_the_figures(self):
        base = ["--calendar", fixture("calendar-test.json"), "--instruments", fixture("master-synthetic/master.json"),
                "--now", "2030-03-05 10:00"]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(["costs", "--qty", "1", "--buy", "500", "--sell", "512", "--charges", fixture("charges-test.json")] + base)
        lines = buf.getvalue().splitlines()
        self.assertTrue(lines[0].startswith("*** UNVERIFIED CHARGE RATES"), lines[0])
        self.assertTrue(lines[-1].startswith("NOTE: every charge"), lines[-1])
        self.assertIn("(est.)", buf.getvalue())
        # once the rates are attested, neither line appears
        d = tempfile.mkdtemp()
        data = raw("charges-test.json")
        data.update(verified=True, source="s", verified_by="v", verified_on="2030-03-01")
        path = os.path.join(d, "c.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cli.main(["costs", "--qty", "1", "--buy", "500", "--sell", "512", "--charges", path] + base)
        self.assertNotIn("UNVERIFIED", buf.getvalue())


class DateIndependence(unittest.TestCase):
    """Permanent guard: the modules that read the real clock must pass when 'today' is years away."""

    def test_clock_sensitive_suites_pass_on_a_far_future_date(self):
        site = tempfile.mkdtemp()
        with open(os.path.join(site, "sitecustomize.py"), "w") as fh:
            fh.write(
                "import os, time as t, datetime as d\n"
                "off = d.datetime(2040, 1, 1, 10, tzinfo=d.timezone.utc).timestamp() - t.time()\n"
                "rt = t.time\n"
                "t.time = lambda: rt() + off\n"
                "class FD(d.datetime):\n"
                "    @classmethod\n"
                "    def now(cls, tz=None):\n"
                "        x = d.datetime.fromtimestamp(rt() + off, tz=d.timezone.utc)\n"
                "        return x.astimezone(tz) if tz else x.replace(tzinfo=None)\n"
                "    @classmethod\n"
                "    def utcnow(cls):\n"
                "        return d.datetime.fromtimestamp(rt() + off, tz=d.timezone.utc).replace(tzinfo=None)\n"
                "class FT(d.date):\n"
                "    @classmethod\n"
                "    def today(cls):\n"
                "        return d.datetime.fromtimestamp(rt() + off, tz=d.timezone.utc).date()\n"
                "d.datetime, d.date = FD, FT\n")
        env = dict(os.environ, PYTHONPATH=site, PYTHONDONTWRITEBYTECODE="1")
        proc = subprocess.run([sys.executable, "-m", "unittest", "test_entry", "test_exit", "test_alerts",
                               "test_timemachine", "test_news"], cwd=os.path.join(ROOT, "tests"),
                              env=env, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr[-1500:])


if __name__ == "__main__":
    unittest.main()
