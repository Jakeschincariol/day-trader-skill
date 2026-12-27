"""Import hygiene, companion to test_india_safety.test_importing_the_package_loads_no_network_module (which is unchanged).

That test asks a child interpreter whether any network-capable module is loaded after importing the package. It passes
or fails with the interpreter's own start-up too: a sitecustomize/usercustomize hook, a .pth file or an embedding
environment that imports `socket` or `subprocess` before our code runs makes it fail although our code imported nothing.
These two tests separate the two causes, so a failure can be told apart:

* the DELTA test: modules the package ADDS to whatever the interpreter had already loaded. Any network-capable module
  that appears here is a genuine regression, in any environment.
* the CLEAN-ROOM test: a child started with -S (no site, so no sitecustomize/usercustomize/.pth) and -E (no PYTHON*
  variables) must hold no network-capable module after importing the package and the modules the tools use.
"""
import json
import os
import site
import subprocess
import sys
import unittest

import india_support
from india_support import ROOT

NETWORK = ("socket", "ssl", "http", "http.client", "urllib.request", "requests", "subprocess")
IMPORTS = ("india_market, india_market.ledger, india_market.cli, india_market.charges, india_market.runtime, "
           "india_market.risk, india_market.store, india_market.orders, india_market.sizing, india_market.settings")


def child(flags, env_extra=None, imports=IMPORTS):
    code = ("import sys, json;"
            "W=%r;"
            "start=[m for m in W if m in sys.modules];"
            "import %s;"
            "end=[m for m in W if m in sys.modules];"
            "print(json.dumps({'start': start, 'end': end}))") % (NETWORK, imports)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH="")
    env.update(env_extra or {})
    r = subprocess.run([sys.executable] + flags + ["-c", code], cwd=ROOT, capture_output=True, text=True, env=env)
    if r.returncode != 0:
        raise AssertionError("child failed: %s" % r.stderr[-500:])
    return json.loads(r.stdout.strip().splitlines()[-1])


class NetworkImports(unittest.TestCase):
    def test_the_package_adds_no_network_module_to_whatever_the_interpreter_already_had(self):
        got = child([])
        added = sorted(set(got["end"]) - set(got["start"]))
        self.assertEqual(added, [], "importing the package itself loaded: %s (the interpreter had already loaded: %s)"
                         % (added, got["start"]))

    def test_in_a_clean_room_interpreter_nothing_network_capable_is_loaded_at_all(self):
        got = child(["-S", "-E"])
        self.assertEqual(got["start"], [], "even a bare interpreter loaded %s" % got["start"])
        self.assertEqual(got["end"], [], "the package loaded %s" % got["end"])

    def test_the_delta_test_notices_a_module_the_package_really_adds(self):
        # guards the guard: if an import of a network module appeared in the package this test would see it
        got = child(["-S", "-E"], imports="india_market, socket")
        self.assertEqual(sorted(set(got["end"]) - set(got["start"])), ["socket"])

    @unittest.skipUnless(site.ENABLE_USER_SITE, "user site-packages are disabled here (virtual environment, -s or "
                         "PYTHONNOUSERSITE), so the usercustomize.py this test plants would never be loaded")
    def test_the_delta_test_ignores_a_module_the_interpreter_loads_for_its_own_reasons(self):
        import tempfile
        home = tempfile.mkdtemp()
        site = os.path.join(home, "lib", "python%d.%d" % sys.version_info[:2], "site-packages")
        os.makedirs(site)
        with open(os.path.join(site, "usercustomize.py"), "w", encoding="utf-8") as fh:
            fh.write("import socket, subprocess\n")
        got = child([], {"PYTHONUSERBASE": home})
        self.assertIn("socket", got["start"])                              # the contamination is real in this child...
        self.assertEqual(sorted(set(got["end"]) - set(got["start"])), [])  # ...and the package still added nothing
        clean = child(["-S", "-E"], {"PYTHONUSERBASE": home})              # while the clean-room child ignores it entirely
        self.assertEqual(clean["end"], [])


if __name__ == "__main__":
    unittest.main()
