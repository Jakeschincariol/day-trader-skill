"""Builds SYNTHETIC instrument source files for tests. Nothing here is NSE data or NSE's format."""
import os

import india_support
from india_market import master_bundle as mb
from india_market.clock import FixedClock
from india_market.master_import import import_master

SESSION, DATA_DATE = "2030-03-05", "2030-03-02"     # previous session: 2 Mar special; 4 Mar is a holiday


def isin(n):
    stem = "ZZ%09d" % n
    for check in "0123456789":
        if mb._isin_ok(stem + check):
            return stem + check


def row(symbol, n, **changes):
    values = dict(zip(mb.SECURITIES_HEADER, [symbol, isin(n), "Synthetic " + symbol, "CM", "EQUITY_SHARE", "EQ", "1",
                                             "0.05", "Y", "ACTIVE", "Y", "N"]))
    values.update({"SYN_" + k.upper(): v for k, v in changes.items()})
    return [values[h] for h in mb.SECURITIES_HEADER]


def rows():
    return [row("RELIANCE", 1), row("TCS", 2), row("M&M", 3), row("BAJAJ-AUTO", 4), row("PENNYONE", 5, tick="0.01"),
            row("TESTBE", 6, series="BE"), row("TESTASM", 7), row("TESTETF", 8, kind="ETF")]


def flags(securities, **named):
    return [[r[0], r[1], named.get(r[0], "NONE")] for r in securities]


def text(kind, header, body, data_date=DATA_DATE, session=SESSION):
    lines = [[mb.MARKER, "1", kind, data_date, session], header] + body + [["END", str(len(body))]]
    return "".join(",".join(line) + "\n" for line in lines).encode("utf-8")


def sources(securities=None, surveillance=None, **dates):
    securities = rows() if securities is None else securities
    surveillance = flags(securities, TESTASM="ASM-2") if surveillance is None else surveillance
    return (text("SECURITIES", mb.SECURITIES_HEADER, securities, **dates),
            text("SURVEILLANCE", mb.SURVEILLANCE_HEADER, surveillance, **dates))


def build(folder, out=None, securities_raw=None, surveillance_raw=None, **changes):
    """Write the two source files into `folder` and import them into `out`. Returns the path of master.json."""
    default = sources()
    paths = []
    for name, data in (("securities.csv", default[0] if securities_raw is None else securities_raw),
                       ("surveillance.csv", default[1] if surveillance_raw is None else surveillance_raw)):
        paths.append(os.path.join(folder, name))
        with open(paths[-1], "wb") as fh:
            fh.write(data)
    out = out or os.path.join(folder, "master")
    args = dict(securities_url="synthetic://securities", surveillance_url="synthetic://surveillance",
                retrieved_at="2030-03-02 18:00", session=SESSION, out=out,
                calendar=india_support.fixture("calendar-test.json"), clock=FixedClock("2030-03-02 18:05"))
    args.update(changes)
    import_master(paths[0], paths[1], **args)
    return os.path.join(out, mb.MANIFEST_NAME)
