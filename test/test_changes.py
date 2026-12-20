"""Tests for pipeline/changes.py: what a change in git touches on a map, and what depends on it.
usage (from the repository root): python3 -I -m unittest discover -s test -p 'test_*.py'
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

PIPELINE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pipeline")
sys.path.insert(0, PIPELINE)
import changes  # noqa: E402
import mcp_server  # noqa: E402

ORDERS = ["import pay", "", "def list_orders():", "    rows = load()", "    return rows", "",
          "def place_order(cart):", "    total = cart.total()", "    pay.charge(total)", "    return total", ""]


class LinesBack(unittest.TestCase):
    """A line of the newer commit, carried back to the older one the map was read at"""

    def test_lines_around_and_inside_earlier_changes(self):
        # since the map: 3 lines added after line 2, line 10 (now 13) rewritten as two, line 20 (now 24) deleted
        lines = changes.Lines([(2, 0, 3, 3), (10, 1, 13, 2), (20, 1, 23, 0)])
        self.assertEqual(lines.back(2), (2, True))
        self.assertEqual(lines.back(4), (2, False))        # a line the map never saw
        self.assertEqual(lines.back(6), (3, True))
        self.assertEqual(lines.back(13), (10, False))
        self.assertEqual(lines.back(15), (11, True))
        self.assertEqual(lines.back(23), (19, True))
        self.assertEqual(lines.back(24), (21, True))

    def test_a_change_is_exact_only_away_from_earlier_ones(self):
        lines = changes.Lines([(2, 0, 3, 3), (20, 1, 22, 0)])
        self.assertEqual(lines.touched(8, 2), (5, 6, False, True))
        self.assertEqual(lines.touched(22, 2), (19, 21, False, False))   # a line between them was deleted since
        self.assertEqual(lines.touched(8, 0), (5, 5, True, True))

    def test_added_lines_touch_a_box_only_from_inside(self):
        self.assertTrue(changes.hits((3, 5), (3, 3, True, True)))
        self.assertFalse(changes.hits((3, 5), (5, 5, True, True)))       # added right after it
        self.assertFalse(changes.hits((3, 5), (2, 2, True, True)))       # added right before it
        self.assertTrue(changes.hits((3, 5), (5, 8, False, True)))


class Changes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = os.path.realpath(self.tmp.name)
        self.repo = os.path.join(self.t, "shop")
        os.makedirs(self.repo)
        self.git("init", "-q", "-b", "main")
        for k, v in (("user.email", "t@example.invalid"), ("user.name", "t"), ("commit.gpgsign", "false")):
            self.git("config", k, v)
        self.write("src/orders.py", "\n".join(ORDERS))
        self.write("src/pay.py", "import bank\n\ndef charge(total):\n    bank.take(total)\n")
        self.write("src/old.py", "def old():\n    pass\n")
        self.write("web/buy.js", "button.onclick = () => {\n  fetch('/orders', {method: 'POST'})\n}\n")
        self.write("README.txt", "Shop\n")
        self.mapped = self.commit("mapped")
        self.map = os.path.join(self.t, "maps", "shop")
        os.makedirs(os.path.join(self.map, "parts"))
        self.config(self.mapped)
        self.put("clones.json", {"app:shop": self.repo})
        self.put("skeleton.json", {"nodes": [
            {"id": "app:shop", "name": "Shop", "kind": "app", "summary": "The API."},
            {"id": "app:web", "name": "Web", "kind": "app", "summary": "The site."},
            {"id": "shop.core", "parent": "app:shop", "name": "Core", "kind": "group", "summary": "Orders."}]})
        fn = {"kind": "function", "summary": "Does it."}
        self.put("parts/core.json", {"area": "core", "nodes": [
            {"id": "f:src/orders.py", "parent": "shop.core", "name": "Orders", "kind": "module", "summary": "O.", "paths": ["src/orders.py"]},
            {"id": "f:src/orders.py#list_orders", "parent": "f:src/orders.py", "name": "list_orders", "paths": ["src/orders.py:3-5"], **fn},
            {"id": "f:src/orders.py#place_order", "parent": "f:src/orders.py", "name": "place_order", "paths": ["src/orders.py:7"], **fn},
            {"id": "f:src/pay.py", "parent": "shop.core", "name": "Pay", "kind": "module", "summary": "P.", "paths": ["src/pay.py"]},
            {"id": "f:src/pay.py#charge", "parent": "f:src/pay.py", "name": "charge", "paths": ["src/pay.py:3-4"], **fn},
            {"id": "f:src/old.py#old", "parent": "shop.core", "name": "old", "paths": ["src/old.py:1-2"], **fn},
            {"id": "t:orders", "parent": "shop.core", "name": "Order tests", "kind": "module", "summary": "T.", "paths": ["tests/orders.py"]},
            {"id": "f:web/buy.js", "parent": "app:web", "name": "Buy button", "kind": "module", "summary": "B.", "paths": ["web/buy.js"]}],
            "edges": [
                {"from": "f:src/orders.py#place_order", "to": "f:src/pay.py#charge", "kind": "calls", "label": "charges", "evidence": "src/orders.py:9"},
                {"from": "f:web/buy.js", "to": "f:src/orders.py#place_order", "kind": "http", "label": "orders", "evidence": "web/buy.js:2"},
                {"from": "t:orders", "to": "f:src/orders.py#place_order", "kind": "tests", "label": "tests it"}],
            "flows": [{"id": "flow.buy", "name": "Buying", "summary": "Buy.", "steps": [
                {"node": "f:web/buy.js", "text": "Click."}, {"node": "f:src/orders.py#place_order", "text": "Order."},
                {"node": "f:src/pay.py#charge", "text": "Pay."}]}]})
        self.put("features.json", {"features": [
            {"id": "feat.shop", "name": "Shopping", "summary": "Shop."},
            {"id": "feat.shop.pay", "parent": "feat.shop", "name": "Paying", "summary": "Pay.", "boxes": ["f:src/pay.py"]},
            {"id": "feat.shop.buy", "parent": "feat.shop", "name": "Buying", "summary": "Buy.", "entry": ["f:src/orders.py#place_order"]}]})

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-C", cwd or self.repo, *args], check=True, capture_output=True, text=True, encoding="utf-8").stdout

    def write(self, path, text, root=None):
        full = Path(root or self.repo, path)
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(text.encode("utf-8"))

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)
        return self.git("rev-parse", "HEAD").strip()

    def put(self, name, data):
        Path(self.map, name).write_text(json.dumps(data), encoding="utf-8")

    def config(self, commit):
        self.put("topo.config.json", {"title": "Shop", "regions": [{"id": "app:shop", "rect": [0, 0, 100, 100]}, {"id": "app:web", "rect": [100, 0, 100, 100]}],
                                      "repos": [{"key": "app:shop", "name": "Shop", "commit": commit, "url": "https://github.com/acme/shop"}]})

    def read(self, folder=None, **kw):
        m = mcp_server.Map(self.map)
        return changes.report(m, changes.impact(m, changes.checkouts(m, folder), **kw))

    def touched(self, rep):
        return {x["id"]: x["change"] for x in rep["touched"]}

    def test_uncommitted_work_and_what_depends_on_it(self):
        self.write("src/pay.py", "import bank\n\ndef charge(total):\n    bank.take(total, 'EUR')\n")
        self.write("src/refunds.py", "def refund(): pass\n")
        before = Path(self.repo, ".git", "index").read_bytes()
        rep = self.read()
        self.assertEqual(self.touched(rep), {"f:src/pay.py#charge": "changed"})
        self.assertEqual([(x["id"], x["hop"], x["through"]) for x in rep["affected"]],
                         [("f:src/orders.py#place_order", 1, "f:src/pay.py#charge"),
                          ("f:web/buy.js", 2, "f:src/orders.py#place_order")])
        (cross,) = rep["crosses_apps"]
        self.assertEqual((cross["from"]["id"], cross["to"]["id"], cross["hop"]), ("f:web/buy.js", "f:src/orders.py#place_order", 2))
        self.assertEqual([x["id"] for x in rep["features"]], ["feat.shop.pay"])
        self.assertEqual([x["id"] for x in rep["features_downstream"]], ["feat.shop.buy"])
        self.assertEqual(rep["flows"], [{"id": "flow.buy", "name": "Buying", "steps": [3]}])
        self.assertEqual([(x["path"], x["would_sit_in"]["id"]) for x in rep["new_files"]], [("src/refunds.py", "shop.core")])
        self.assertIn("2 boxes depend on it, 1 in other applications", rep["summary"])
        self.assertEqual(Path(self.repo, ".git", "index").read_bytes(), before)   # read only, git's index included
        self.assertEqual([x["id"] for x in self.read(depth=1)["affected"]], ["f:src/orders.py#place_order"])

    def test_a_branch_started_long_after_the_map(self):
        # the project moves on: lines shift in orders.py, pay.py is renamed, list_orders is rewritten
        moved = ["# one", "# two", "# three"] + ORDERS
        moved[6] = "    rows = load(limit=10)"
        self.write("src/orders.py", "\n".join(moved))
        self.git("mv", "src/pay.py", "src/payments.py")
        self.commit("main moves on")
        self.git("switch", "-q", "-c", "mine")
        mine = list(moved)
        mine[6] = "    rows = load(limit=20)"
        mine[9] = "def submit_order(cart):"
        self.write("src/orders.py", "\n".join(mine))
        self.write("src/payments.py", "import bank\n\ndef charge(total):\n    bank.take(total, 'EUR')\n")
        self.commit("my change")
        self.git("switch", "-q", "main")
        self.write("README.txt", "Shop, later\n")
        self.commit("main moves on again")
        rep = self.read(base="main", head="mine")
        self.assertEqual(self.touched(rep), {"f:src/orders.py#place_order": "removed or renamed",
                                             "f:src/pay.py#charge": "changed", "f:src/orders.py#list_orders": "changed"})
        # the box whose line had changed since the map is marked; the shifted and the renamed are exact
        self.assertEqual([x["id"] for x in rep["touched"] if x.get("sure") is False], ["f:src/orders.py#list_orders"])
        self.assertEqual(rep["repositories"][0]["commits_since_the_map"], 1)
        self.assertIn("1 removed or renamed box is still in use", rep["summary"])
        self.assertEqual([x["id"] for x in rep["tests"]], ["t:orders"])
        self.assertNotIn("still_named_in", rep["touched"][0])

    def test_a_removed_name_that_other_files_still_use(self):
        # a caller the map doesn't know, committed or not yet
        self.write("src/admin.py", "from pay import charge\n")
        self.commit("a caller the map lacks")
        self.write("src/pay.py", "import bank\n\ndef take(total):\n    bank.take(total)\n")
        self.write("src/new.py", "import pay\npay.charge(3)\n")
        (x,) = self.read()["touched"]
        self.assertEqual((x["change"], x["still_named_in"]),
                         ("removed or renamed", ["src/admin.py", "src/new.py", "src/orders.py"]))
        self.commit("renamed")
        (x,) = [x for x in self.read(base="HEAD~1", head="HEAD")["touched"] if x["id"] == "f:src/pay.py#charge"]
        self.assertEqual(x["still_named_in"], ["src/admin.py", "src/new.py", "src/orders.py"])

    def test_added_code_deleted_files_and_changed_evidence(self):
        text = "\n".join(ORDERS).replace("    pay.charge(total)", "    pay.charge(total, cart.currency)")
        self.write("src/orders.py", text + "\ndef brand_new():\n    pass\n")
        self.write("src/pay.py", "import bank\n\ndef charge(total):\n    bank.take(total)\n\ndef brand_new():\n    pass\n")
        self.git("rm", "-q", "src/old.py")
        self.write("README.txt", "Shop, changed\n")
        rep = self.read()
        self.assertEqual(self.touched(rep), {"f:src/old.py#old": "file deleted", "f:src/orders.py#place_order": "changed",
                                             "f:src/orders.py": "code added outside its boxes",
                                             "f:src/pay.py": "code added outside its boxes"})
        self.assertEqual([x["id"] for x in rep["affected"]], ["f:web/buy.js"])    # new code has no users yet
        self.assertEqual([x["evidence"] for x in rep["connections_to_check"]], ["src/orders.py:9"])
        self.assertEqual(rep["not_on_map"], ["README.txt"])

    def test_another_checkout_of_the_same_repository(self):
        tree = os.path.join(self.t, "worktree")
        self.git("worktree", "add", "-q", "-b", "side", tree)
        self.write("src/pay.py", "import bank\n\ndef charge(total):\n    bank.take(1)\n", tree)
        self.assertEqual(self.touched(self.read()), {})
        rep = self.read(tree)
        self.assertEqual(self.touched(rep), {"f:src/pay.py#charge": "changed"})
        # the map server finds the map from the folder the client works in, with other maps around
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "topo_changes", "arguments": {}}}]
        env = dict(os.environ, TOPO_MAPS=os.path.dirname(self.map), HOME=self.t, USERPROFILE=self.t)
        r = subprocess.run([sys.executable, "-I", os.path.join(PIPELINE, "mcp_server.py")], cwd=os.path.join(tree, "src"),
                           input="".join(json.dumps(x) + "\n" for x in msgs), capture_output=True, text=True, env=env, timeout=60, encoding="utf-8")
        res = json.loads(r.stdout.splitlines()[1])["result"]
        self.assertFalse(res["isError"], res)
        answer = json.loads(res["content"][0]["text"])
        self.assertEqual(self.touched(answer), {"f:src/pay.py#charge": "changed"})
        # the server writes nothing itself; the command it names draws this change on the map
        self.assertFalse(Path(self.map, "dist").exists())
        subprocess.run(answer["draw_it_on_the_map"], shell=True, check=True, capture_output=True)
        self.assertIn('"change":"changed"', Path(self.map, "dist", "changes.html").read_text(encoding="utf-8"))
        other = os.path.join(self.t, "other")
        os.makedirs(other)
        self.git("init", "-q", cwd=other)
        with self.assertRaisesRegex(changes.ChangeError, "isn't a checkout of a repository on the map"):
            self.read(other)

    def test_refs_that_are_not_commits(self):
        for ref in ("nowhere", "--output=/tmp/x"):
            with self.subTest(ref=ref), self.assertRaisesRegex(changes.ChangeError, "no commit"):
                self.read(base=ref)
        with self.assertRaisesRegex(changes.ChangeError, "needs a base"):
            self.read(head="main")

    def test_a_map_whose_commit_the_checkout_lacks(self):
        self.config("b" * 40)
        self.write("src/pay.py", "import bank\n\ndef charge(total):\n    bank.take(1)\n")
        rep = self.read()
        self.assertIn("isn't in this checkout", rep["repositories"][0]["note"])
        self.assertEqual([x.get("sure") for x in rep["touched"]], [False])

    def test_a_persons_git_settings_change_nothing(self):
        for k, v in (("color.ui", "always"), ("diff.noprefix", "true"), ("diff.interHunkContext", "50"),
                     ("diff.external", "false"), ("diff.renames", "false")):
            self.git("config", k, v)
        self.write("src/pay.py", "import bank\n\ndef charge(total):\n    bank.take(1)\n")
        self.assertEqual(self.touched(self.read()), {"f:src/pay.py#charge": "changed"})

    def test_the_page_with_the_change_on_it(self):
        self.write("src/pay.py", "import bank\n\ndef take(total):\n    bank.take(1)\n")
        r = subprocess.run([sys.executable, "-I", os.path.join(PIPELINE, "changes.py"), self.map, "--page"],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        page = Path(self.map, "dist", "changes.html").read_text(encoding="utf-8")
        data = json.loads(page.split('id="topo-data">', 1)[1].split("</script>", 1)[0])
        self.assertEqual([(x["id"], x["change"]) for x in data["changes"]["touched"]], [("f:src/pay.py#charge", "removed or renamed")])
        self.assertEqual(len(data["changes"]["affected"]), 2)
        self.assertEqual(len(data["nodes"]), len(mcp_server.Map(self.map).nodes))
        self.assertNotIn(json.dumps(self.repo)[1:-1], page)            # a shared page doesn't say where the checkout is
        self.assertFalse(Path(self.map, "dist", "index.html").exists())   # the map's own page is left as it is
        elsewhere = os.path.join(self.t, "out", "mine.html")
        r = subprocess.run([sys.executable, "-I", os.path.join(PIPELINE, "changes.py"), self.map, "--page", elsewhere],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertTrue(os.path.exists(elsewhere), r.stderr)

    def test_no_change_says_where_to_look_and_writes_no_page(self):
        r = subprocess.run([sys.executable, "-I", os.path.join(PIPELINE, "changes.py"), self.map, "--page"],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no page was written. Name the checkout you work in with --folder", r.stdout)
        self.assertFalse(Path(self.map, "dist").exists())

    def test_a_full_report_leaves_nothing_out(self):
        self.write("src/pay.py", "import bank\n\ndef take(total):\n    bank.take(1)\n")
        for i in range(20):
            self.write(f"src/caller{i}.py", "import pay\npay.charge(1)\n")
        m = mcp_server.Map(self.map)
        found = changes.impact(m, changes.checkouts(m))
        self.assertIn({"more": 9}, changes.report(m, found)["touched"][0]["still_named_in"])
        self.assertEqual(len(changes.report(m, found, changes.END)["touched"][0]["still_named_in"]), 21)

    def test_the_command_line(self):
        self.write("src/pay.py", "import bank\n\ndef charge(total):\n    bank.take(1)\n")
        out = os.path.join(self.t, "changes.json")
        r = subprocess.run([sys.executable, "-I", os.path.join(PIPELINE, "changes.py"), self.map, "--out", out],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("changed: f:src/pay.py#charge (1 use it)", r.stdout)
        self.assertEqual(json.loads(Path(out).read_text(encoding="utf-8"))["touched"][0]["id"], "f:src/pay.py#charge")


if __name__ == "__main__":
    unittest.main()
