"""Shared helpers for the India tests: path setup and fixture loaders."""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

FIXTURES = os.path.join(HERE, "fixtures", "india")


def fixture(name):
    return os.path.join(FIXTURES, name)


def test_calendar():
    from india_market.nse_calendar import NSECalendar
    return NSECalendar.from_file(fixture("calendar-test.json"))


def test_master():
    from india_market.instruments import InstrumentMaster
    with open(fixture("instruments-test.json"), encoding="utf-8") as fh:
        return InstrumentMaster.from_dict(json.load(fh))


def test_charges():
    from india_market.charges import ChargesConfig
    return ChargesConfig.from_file(fixture("charges-test.json"))
