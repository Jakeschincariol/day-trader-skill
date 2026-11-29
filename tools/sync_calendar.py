#!/usr/bin/env python3
"""Copy tools/calendar_block.py into every script that carries the NYSE calendar.

The skills stay standalone (you can copy one folder into ~/.claude/skills), so each script
embeds the same block between the "# >>> nyse-calendar" and "# <<< nyse-calendar" lines.
tests/test_calendar.py fails when a copy drifts. Run `python3 tools/sync_calendar.py` after
editing tools/calendar_block.py.
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGETS = ["trader-alerts/alerts.py", "trader-entry/entry.py", "trader-exit/exit.py",
           "trader-risk/check.py", "trader-scanner/scan.py"]
BLOCK_RE = re.compile(r"^# >>> nyse-calendar.*?^# <<< nyse-calendar\n", re.S | re.M)
LEGACY_RE = re.compile(r"NYSE_HOLIDAYS = \{.*?\n\}\nNYSE_EARLY_CLOSE = \{.*?\n\}\n(CALENDAR_YEARS = [^\n]*\n)?", re.S)


def block():
    with open(os.path.join(ROOT, "tools", "calendar_block.py"), encoding="utf-8") as fh:
        text = fh.read()
    if not BLOCK_RE.fullmatch(text):
        raise SystemExit("tools/calendar_block.py must start with the >>> line and end with the <<< line")
    return text


def main():
    new = block()
    for rel in TARGETS:
        path = os.path.join(ROOT, rel)
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        if BLOCK_RE.search(src):
            out = BLOCK_RE.sub(lambda m: new, src, count=1)
        elif LEGACY_RE.search(src):
            out = LEGACY_RE.sub(lambda m: new, src, count=1)
        else:
            raise SystemExit("%s: no calendar block and no old table to replace" % rel)
        if out != src:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(out)
            print("updated", rel)
    return 0


if __name__ == "__main__":
    sys.exit(main())
