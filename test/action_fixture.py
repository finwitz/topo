"""Write the small shop of test_changes.py as a repository with its map in .topo and a change on a
branch, to run action.yml on (.github/workflows/checks.yml).

usage: python3 -I test/action_fixture.py FOLDER
"""
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_changes  # noqa: E402

shop = test_changes.Changes()
shop.setUp()
try:
    shop.git("switch", "-q", "-c", "feature")
    shop.write("src/pay.py", "import bank\n\ndef take(total):\n    bank.take(total)\n")
    shop.commit("rename charge")
    shutil.copytree(shop.repo, sys.argv[1])
    shutil.copytree(shop.map, os.path.join(sys.argv[1], ".topo"), ignore=shutil.ignore_patterns("clones.json"))
finally:
    shop.tearDown()
