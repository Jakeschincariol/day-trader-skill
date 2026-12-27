"""TEST ONLY: lets synthetic instrument bundles pass verification inside the current Python process.

NEVER use this in a normal application workflow. Do not import it from a tool, a script or a notebook that sizes,
checks or records trades: the instruments it lets through are invented.

The application always refuses them. A test module that needs otherwise says so:

    setUpModule, tearDownModule = synthetic_allowance.for_module()

Nothing outside tests/ imports this, and no environment variable turns it on.
"""
from unittest import mock

import india_support  # noqa: F401  (puts the project on sys.path)
from india_market.instruments import InstrumentMaster


def allowance():
    """A patcher: start()/stop(), or use it in a `with` block."""
    return mock.patch.object(InstrumentMaster, "_synthetic_refusal", lambda self: None)


def for_module():
    patcher = allowance()

    def set_up():
        patcher.start()

    def tear_down():
        patcher.stop()
    return set_up, tear_down
