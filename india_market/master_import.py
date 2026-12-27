"""Offline import of an instrument master from files you already have. SYNTHETIC test format only.

    python3 -m india_market.master_import import --securities FILE --surveillance FILE \\
        --securities-url TEXT --surveillance-url TEXT --retrieved-at "2030-03-04 18:00" \\
        --session 2030-03-05 --out FOLDER [--calendar FILE]
    python3 -m india_market.master_import inspect FOLDER

Nothing is downloaded. A failed import leaves the previous master in FOLDER as it was.
"""

import argparse
import hashlib
import json
import os
import sys

from . import master_bundle as bundle
from .clock import parse_ist
from .errors import IndiaMarketError, InstrumentError
from .nse_calendar import DEFAULT_CALENDAR_PATH
from .runtime import line_writer, system_now
from .store import publish_file


def import_master(securities, surveillance, securities_url, surveillance_url, retrieved_at, session, out,
                  calendar=None, clock=None):
    """Build a bundle in `out`. Everything is checked in memory before anything is written; master.json is
    replaced last, so until then the old master (and the originals it names) is untouched."""
    paths = {"securities": securities, "surveillance": surveillance, "calendar": calendar or DEFAULT_CALENDAR_PATH}
    urls = {"securities": securities_url, "surveillance": surveillance_url, "calendar": "local calendar file"}
    raw = {role: bundle.read_regular(path) for role, path in paths.items()}
    try:
        retrieved = parse_ist(retrieved_at).isoformat()
    except ValueError as exc:
        raise InstrumentError("bad retrieval time %r: %s" % (retrieved_at, exc))
    _, file_session, instruments, excluded = bundle.build_records(raw["securities"], raw["surveillance"])
    if str(file_session) != str(session):
        raise InstrumentError("the files are for the %s session, not %s" % (file_session, session))
    sources = {}
    for role in bundle.ROLES:
        digest = hashlib.sha256(raw[role]).hexdigest()
        sources[role] = {"file": digest + ".dat", "sha256": digest, "bytes": len(raw[role]),
                         "source_url": urls[role], "retrieved_at": retrieved}
    manifest = {"schema": bundle.SCHEMA, "source_type": bundle.SOURCE_TYPE, "parser": bundle.PARSER,
                "valid_session": str(session), "imported_at": (clock.now() if clock else system_now()).isoformat(),
                "sources": sources, "instruments": instruments, "excluded": excluded}
    originals = {sources[role]["file"]: raw[role] for role in bundle.ROLES}
    bundle.validate(manifest, originals.__getitem__)
    try:
        for name, data in originals.items():
            publish_file(os.path.join(out, name), data)
        publish_file(os.path.join(out, bundle.MANIFEST_NAME),
                     (json.dumps(manifest, indent=1, sort_keys=True) + "\n").encode("utf-8"))
    except OSError as exc:
        raise InstrumentError("could not write the master in %s: %s" % (out, exc))
    return manifest


def main(argv=None, clock=None, out=None):
    say = line_writer(out or sys.stdout)
    ap = argparse.ArgumentParser(prog="india_market.master_import",
                                 description="Offline instrument master import (synthetic test data only).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    imp = sub.add_parser("import", help="build a master from two local files")
    for flag in ("--securities", "--surveillance", "--securities-url", "--surveillance-url", "--retrieved-at",
                 "--session", "--out"):
        imp.add_argument(flag, required=True)
    imp.add_argument("--calendar", help="calendar JSON (default: the one shipped with india_market)")
    ins = sub.add_parser("inspect", help="check a master and show its provenance (read-only)")
    ins.add_argument("folder")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "import":
            m = import_master(args.securities, args.surveillance, args.securities_url, args.surveillance_url,
                              args.retrieved_at, args.session, args.out, args.calendar, clock)
            folder = args.out
        else:
            folder = args.folder
            raw = bundle.read_regular(os.path.join(folder, bundle.MANIFEST_NAME), bundle.MAX_MANIFEST_BYTES)
            try:
                m = json.loads(raw.decode("utf-8"))
            except ValueError as exc:
                raise InstrumentError("master.json is not valid JSON: %s" % exc)
            bundle.validate(m, lambda name: bundle.read_regular(os.path.join(folder, name)))
    except IndiaMarketError as exc:
        say("error: %s" % exc)
        return 1
    say("SYNTHETIC TEST DATA: not NSE data, not verified for any real use")
    say("valid for the %s session only | parser %s | imported %s" % (m["valid_session"], m["parser"], m["imported_at"]))
    for role in bundle.ROLES:
        s = m["sources"][role]
        say("%s: sha256 %s (%d bytes)" % (role, s["sha256"], s["bytes"]))
        say("  from %s, retrieved %s" % (s["source_url"], s["retrieved_at"]))
    say("eligible: %d | left out: %d" % (len(m["instruments"]), len(m["excluded"])))
    for symbol, why in sorted(m["excluded"].items()):
        say("  %s: %s" % (symbol, why))
    say("A matching hash shows a file is unchanged since import. It does not show who made it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
