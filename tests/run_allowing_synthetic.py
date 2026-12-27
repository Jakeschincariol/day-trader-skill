"""TEST ONLY launcher: runs one of the real scripts in a process where synthetic bundles are allowed.

NEVER use this in a normal application workflow. It exists only for the test suite; whatever a script reports when
started this way rests on invented instruments and means nothing.

    python tests/run_allowing_synthetic.py SCRIPT.py [args...]

Subprocess tests use it because the application itself can never be told to accept synthetic data.
"""
import runpy
import sys

import synthetic_allowance

if __name__ == "__main__":
    synthetic_allowance.allowance().start()         # for the life of this test process
    sys.argv = sys.argv[1:]
    runpy.run_path(sys.argv[0], run_name="__main__")
