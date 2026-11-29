#!/usr/bin/env python3
"""Copy the shared blocks in tools/ into every script that carries them.

The skills stay standalone (you can copy one folder into ~/.claude/skills), so shared code is
embedded, not imported. Two blocks live here:

  tools/calendar_block.py  -> "# >>> nyse-calendar" ... "# <<< nyse-calendar"
  tools/schema_block.py    -> "# >>> schema-version" ... "# <<< schema-version"

tests/test_calendar.py and tests/test_contracts.py fail when a copy drifts. Run
`python3 tools/sync_calendar.py` after editing either block. A script that has no copy yet
gets the schema block right after its imports.
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CALENDAR_TARGETS = ["trader-alerts/alerts.py", "trader-entry/entry.py", "trader-exit/exit.py",
                    "trader-risk/check.py", "trader-scanner/scan.py", "trader-timemachine/timemachine.py"]
# Every script that reads or writes a file in SCHEMAS.md.
SCHEMA_TARGETS = ["trader-alerts/alerts.py", "trader-analyst/facts.py", "trader-broker/ticket.py",
                  "trader-budget/size.py", "trader-entry/entry.py", "trader-exit/exit.py",
                  "trader-news/news.py", "trader-pelosi/ptr.py", "trader-risk/check.py",
                  "trader-scanner/scan.py", "trader-timemachine/timemachine.py"]

CALENDAR_RE = re.compile(r"^# >>> nyse-calendar.*?^# <<< nyse-calendar\n", re.S | re.M)
SCHEMA_RE = re.compile(r"^# >>> schema-version.*?^# <<< schema-version\n", re.S | re.M)
LEGACY_RE = re.compile(r"NYSE_HOLIDAYS = \{.*?\n\}\nNYSE_EARLY_CLOSE = \{.*?\n\}\n(CALENDAR_YEARS = [^\n]*\n)?", re.S)
IMPORT_RE = re.compile(r"^(?:import|from) \S.*\n", re.M)


def block(filename, pattern):
    with open(os.path.join(ROOT, "tools", filename), encoding="utf-8") as fh:
        text = fh.read()
    if not pattern.fullmatch(text):
        raise SystemExit("tools/%s must start with the >>> line and end with the <<< line" % filename)
    return text


def after_imports(src):
    """Index just past the last top-level import line (a blank-line gap is kept before the block)."""
    last = None
    for m in IMPORT_RE.finditer(src):
        last = m
    if last is None:
        raise SystemExit("no import lines to put the block after")
    return last.end()


def sync(rel, new, pattern, legacy=None, insert=False):
    path = os.path.join(ROOT, rel)
    with open(path, encoding="utf-8") as fh:
        src = fh.read()
    if pattern.search(src):
        out = pattern.sub(lambda m: new, src, count=1)
    elif legacy is not None and legacy.search(src):
        out = legacy.sub(lambda m: new, src, count=1)
    elif insert:
        at = after_imports(src)
        out = src[:at] + "\n\n" + new + src[at:]
    else:
        raise SystemExit("%s: no block to replace" % rel)
    if out != src:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(out)
        print("updated", rel)


def main():
    cal = block("calendar_block.py", CALENDAR_RE)
    for rel in CALENDAR_TARGETS:
        sync(rel, cal, CALENDAR_RE, legacy=LEGACY_RE, insert=True)
    sch = block("schema_block.py", SCHEMA_RE)
    for rel in SCHEMA_TARGETS:
        sync(rel, sch, SCHEMA_RE, insert=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
