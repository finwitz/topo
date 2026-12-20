"""Tests for the MCP server (pipeline/mcp_server.py): the protocol over stdio, and what each tool answers
about a small map that the server builds on first use.
usage (from the repository root): python3 -I -m unittest discover -s test -p 'test_*.py'
"""
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import unittest

SERVER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pipeline", "mcp_server.py")


def session(calls, maps, cwd=None):
    """Run the server for one session: initialize, list the tools, then each (tool, arguments) call."""
    msgs = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}]
    msgs += [{"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": n, "arguments": a}}
             for i, (n, a) in enumerate(calls, 2)]
    env = dict(os.environ, TOPO_MAPS=maps, HOME=maps, USERPROFILE=maps)   # no ~/topo-maps of the machine running the tests
    r = subprocess.run([sys.executable, "-I", SERVER], input="".join(json.dumps(m) + "\n" for m in msgs),
                       capture_output=True, text=True, env=env, cwd=cwd, timeout=60, encoding="utf-8")
    replies = {x["id"]: x for x in map(json.loads, r.stdout.splitlines())}
    return replies


def answer(reply):
    res = reply["result"]
    text = res["content"][0]["text"]
    return (text if res["isError"] else json.loads(text)), res["isError"]


class Server(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.t = os.path.realpath(self.tmp.name)
        self.clone = os.path.join(t, "shop")
        os.makedirs(os.path.join(self.clone, "src"))
        subprocess.run(["git", "init", "-q", self.clone], check=True)
        m = self.map = os.path.join(t, "maps", "shop")
        os.makedirs(os.path.join(m, "parts"))
        Path(m, "topo.config.json").write_text(json.dumps({
            "title": "Shop", "regions": [{"id": "app:shop", "rect": [0, 0, 100, 100]}],
            "repos": [{"key": "app:shop", "name": "Shop", "commit": "a" * 40, "url": "https://github.com/acme/shop"}]}), encoding="utf-8")
        Path(m, "clones.json").write_text(json.dumps({"app:shop": self.clone}), encoding="utf-8")
        Path(m, "skeleton.json").write_text(json.dumps({"nodes": [
            {"id": "app:shop", "name": "Shop", "kind": "app", "summary": "The shop."},
            {"id": "shop.orders", "parent": "app:shop", "name": "Orders", "kind": "group", "summary": "Orders."}]}), encoding="utf-8")
        Path(m, "parts", "core.json").write_text(json.dumps({"area": "core", "nodes": [
            {"id": "f:src/orders.py", "parent": "shop.orders", "name": "Order views", "kind": "module",
             "summary": "Lists and places orders.", "paths": ["src/orders.py"]},
            {"id": "f:src/orders.py#list_orders", "parent": "f:src/orders.py", "name": "list_orders", "kind": "function",
             "summary": "Returns the orders.", "paths": ["src/orders.py:1"]},
            {"id": "f:src/orders.py#place_order", "parent": "f:src/orders.py", "name": "place_order", "kind": "function",
             "summary": "Places an order and charges the card.", "paths": ["src/orders.py:10-30"]},
            {"id": "f:src/pay.py#charge", "parent": "shop.orders", "name": "charge", "kind": "function",
             "summary": "Charges a card.", "paths": ["src/pay.py:4"]}],
            "edges": [{"from": "f:src/orders.py#place_order", "to": "f:src/pay.py#charge", "kind": "calls",
                       "label": "charges the card", "evidence": "src/orders.py:22"}],
            "flows": [{"id": "flow.core.buy", "name": "A shopper buys", "summary": "From order to charge.",
                       "steps": [{"node": "f:src/orders.py#place_order", "text": "The order is placed."},
                                 {"node": "f:src/pay.py#charge", "text": "The card is charged."}]}]}), encoding="utf-8")
        self.maps = os.path.join(t, "maps")

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_protocol(self):
        r = session([("no_such_tool", {})], self.maps)
        self.assertEqual(r[0]["result"]["serverInfo"]["name"], "topo")
        tools = {t["name"]: t for t in r[1]["result"]["tools"]}
        self.assertEqual(sorted(tools), ["topo_analysis", "topo_box", "topo_changes", "topo_connections", "topo_features", "topo_find",
                                         "topo_flow", "topo_maps", "topo_owner"])
        self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in tools.values()))
        self.assertIn("error", r[2])
        self.assertNotIn(1, [k for k in r if "error" in r[k] and k != 2])

    def test_a_map_answers_about_its_code(self):
        r = session([
            ("topo_owner", {"path": os.path.join(self.clone, "src", "orders.py"), "line": 15}),
            ("topo_owner", {"path": "src/orders.py:5"}),
            ("topo_box", {"id": "f:src/orders.py#place_order"}),
            ("topo_connections", {"id": "f:src/pay.py#charge", "direction": "in"}),
            ("topo_find", {"query": "charge card", "map": "shop"}),
            ("topo_flow", {"id": "flow.core.buy"}),
            ("topo_owner", {"path": "src/nowhere.py"}),
        ], self.maps)
        # an absolute path in the map's clone, and a line inside a cited range
        owner, err = answer(r[2])
        self.assertFalse(err, owner)
        (o,) = owner["owners"]
        self.assertEqual((o["map"], o["path"], o["box"]["id"]), ("shop", "src/orders.py", "f:src/orders.py#place_order"))
        self.assertEqual(o["box"]["in"], "Shop > Orders > Order views")
        # a box that cites only its first line runs until the next box in the file starts
        owner, _ = answer(r[3])
        self.assertEqual(owner["owners"][0]["box"]["id"], "f:src/orders.py#list_orders")
        box, _ = answer(r[4])
        self.assertEqual(box["calls_out"][0]["to"]["id"], "f:src/pay.py#charge")
        self.assertEqual(box["paths"][0]["url"], f"https://github.com/acme/shop/blob/{'a' * 40}/src/orders.py#L10-L30")
        self.assertEqual(box["paths"][0]["local"], os.path.join(self.clone, "src/orders.py") + ":10-30")
        self.assertEqual(box["flows"], [{"id": "flow.core.buy", "name": "A shopper buys"}])
        self.assertEqual(box["mapped_at"][0]["mapped_at"], "a" * 12)
        conn, _ = answer(r[5])
        self.assertEqual(conn["depended_on_by"][0]["from"]["id"], "f:src/orders.py#place_order")
        found, _ = answer(r[6])
        self.assertEqual(found["results"][0]["id"], "f:src/pay.py#charge")
        flow, _ = answer(r[7])
        self.assertEqual([s["id"] for s in flow["steps"]], ["f:src/orders.py#place_order", "f:src/pay.py#charge"])
        missing, err = answer(r[8])
        self.assertTrue(err)
        self.assertIn("no box cites src/nowhere.py", missing)
        # the server built the map's data on first use, without touching its page
        self.assertTrue(os.path.exists(os.path.join(self.map, "topo-data.json")))
        self.assertFalse(os.path.exists(os.path.join(self.map, "dist")))

    def test_the_features_view_in_every_answer(self):
        # no Features view yet: the tool says so, and the box answers carry no features
        # (Topo's own example map is served too, so the calls that name no box name the map)
        r = session([("topo_features", {"map": "shop"}), ("topo_box", {"id": "f:src/orders.py#place_order"})], self.maps)
        msg, err = answer(r[2])
        self.assertTrue(err)
        self.assertIn("has no Features view", msg)
        self.assertNotIn("features", answer(r[3])[0])
        # features.json added after the map was built: the server builds the map's data again
        feats = Path(self.map, "features.json")
        feats.write_text(json.dumps({"features": [
            {"id": "feat.orders", "name": "Orders", "summary": "Ordering."},
            {"id": "feat.orders.buy", "parent": "feat.orders", "name": "Buying", "summary": "Place an order and pay.",
             "entry": ["f:src/orders.py#place_order"], "boxes": ["f:src/pay.py#charge"], "flows": ["flow.core.buy"]},
            {"id": "feat.orders.history", "parent": "feat.orders", "name": "Order history", "summary": "See past orders.",
             "boxes": ["f:src/orders.py"]}],
            "reference": {"name": "Roadmap", "items": [
                {"text": "Buying", "state": "matched", "feature": "feat.orders.buy"},
                {"text": "Wishlists", "state": "not found", "searched": ["wishlist"]}]}}), encoding="utf-8")
        later = os.path.getmtime(Path(self.map, "topo-data.json")) + 5
        os.utime(feats, (later, later))
        r = session([
            ("topo_maps", {}),
            ("topo_box", {"id": "f:src/orders.py#place_order"}),
            ("topo_box", {"id": "app:shop"}),
            ("topo_owner", {"path": "src/orders.py:15"}),
            ("topo_features", {"map": "shop"}),
            ("topo_features", {"id": "feat.orders.buy"}),                 # the only map with that feature
            ("topo_features", {"query": "past orders", "map": "shop"}),
            ("topo_features", {"id": "feat.orders.nope", "map": "shop"}),
        ], self.maps)
        maps, _ = answer(r[2])
        shop = next(x for x in maps["maps"] if x["map"] == "shop")
        self.assertEqual(shop["features_view"], {"areas": 1, "features": 2, "reference": "Roadmap"})
        # a box names the features that cite it, then those citing a box it sits in
        box, _ = answer(r[3])
        self.assertEqual([(f["id"], f["cites"]) for f in box["features"]],
                         [("feat.orders.buy", "this box"), ("feat.orders.history", "a box it sits in")])
        self.assertEqual((box["features"][0]["status"], box["features"][0]["in"]), ("built", "Orders"))
        self.assertEqual(box["features"][1]["via"]["id"], "f:src/orders.py")
        # a box higher up names the features citing boxes inside it, the most boxes first
        app, _ = answer(r[4])
        self.assertEqual([(f["id"], f["cites"]) for f in app["features"]],
                         [("feat.orders.buy", "2 boxes inside it"), ("feat.orders.history", "1 box inside it")])
        owner, _ = answer(r[5])
        self.assertEqual([f["id"] for f in owner["owners"][0]["features"]], ["feat.orders.buy", "feat.orders.history"])
        tree, _ = answer(r[6])
        self.assertEqual(tree["counts"], {"areas": 1, "features": 2, "built": 2, "partial": 0, "docs": 0})
        self.assertEqual([f["id"] for f in tree["areas"][0]["features"]], ["feat.orders.buy", "feat.orders.history"])
        self.assertEqual(tree["reference"]["score"], {"matched": 1, "not found": 1, "check": 0, "out of scope": 0})
        one, _ = answer(r[7])
        self.assertEqual((one["in"], [b["id"] for b in one["entry"]], one["flows"]),
                         ("Orders", ["f:src/orders.py#place_order"], [{"id": "flow.core.buy", "name": "A shopper buys"}]))
        self.assertEqual(one["reference_items"], [{"text": "Buying", "state": "matched"}])
        found, _ = answer(r[8])
        self.assertEqual([f["id"] for f in found["features"]], ["feat.orders.history"])
        msg, err = answer(r[9])
        self.assertTrue(err)
        self.assertIn("close: feat.orders", msg)

    def test_which_map_when_there_are_several(self):
        other = os.path.join(self.maps, "other")
        os.makedirs(os.path.join(other, "parts"))
        for f in ("topo.config.json", "skeleton.json"):
            Path(other, f).write_text(Path(self.map, f).read_text(encoding="utf-8"), encoding="utf-8")
        Path(other, "parts", "x.json").write_text(json.dumps({"area": "x", "nodes": [
            {"id": "f:src/x.py", "parent": "shop.orders", "name": "X", "kind": "module", "summary": "X.",
             "paths": ["src/x.py"]}], "edges": []}), encoding="utf-8")
        r = session([("topo_box", {"id": "f:src/pay.py#charge"}), ("topo_flow", {})], self.maps)
        box, err = answer(r[2])
        self.assertEqual(box["map"], "shop")              # the only map with that box
        msg, err = answer(r[3])
        self.assertTrue(err)
        self.assertIn("several maps", msg)
        r = session([("topo_flow", {})], self.maps, cwd=self.clone)
        flows, err = answer(r[2])
        self.assertEqual(flows["map"], "shop")            # the map whose clone the client works in

    def test_the_map_from_the_clients_workspace_roots(self):
        # two maps, and a client (Codex, say) that starts the server outside both clones but shares its roots
        other = os.path.join(self.maps, "other")
        os.makedirs(os.path.join(other, "parts"))
        for f in ("topo.config.json", "skeleton.json"):
            Path(other, f).write_text(Path(self.map, f).read_text(encoding="utf-8"), encoding="utf-8")
        Path(other, "clones.json").write_text(json.dumps({"app:shop": os.path.join(self.t, "elsewhere")}), encoding="utf-8")
        Path(other, "parts", "x.json").write_text(Path(self.map, "parts", "core.json").read_text(encoding="utf-8"), encoding="utf-8")
        env = dict(os.environ, TOPO_MAPS=self.maps, HOME=self.maps, USERPROFILE=self.maps)
        p = subprocess.Popen([sys.executable, "-I", SERVER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             text=True, env=env, cwd=self.t, encoding="utf-8")
        lines = queue.Queue()
        threading.Thread(target=lambda: [lines.put(x) for x in p.stdout], daemon=True).start()

        def send(msg, reply=True):
            p.stdin.write(json.dumps(msg) + "\n")
            p.stdin.flush()
            if not reply:
                return None
            try:
                return json.loads(lines.get(timeout=30))
            except queue.Empty:
                self.fail(f"the server didn't answer {msg.get('method') or 'our answer'} in 30 seconds")

        try:
            send({"jsonrpc": "2.0", "id": 0, "method": "initialize",
                  "params": {"protocolVersion": "2025-06-18", "capabilities": {"roots": {"listChanged": True}}}})
            ask = send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            self.assertEqual(ask["method"], "roots/list")
            root = Path(self.clone, "src", "my orders")   # a folder inside the shop clone, with a space in its URI
            root.mkdir()
            self.assertIsNone(send({"jsonrpc": "2.0", "id": ask["id"],
                                    "result": {"roots": [{"uri": "https://example.com/not-a-folder"},
                                                         {"uri": root.as_uri(), "name": "shop"}]}}, reply=False))
            flows, err = answer(send({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                      "params": {"name": "topo_flow", "arguments": {}}}))
            self.assertFalse(err, flows)
            self.assertEqual(flows["map"], "shop")
            # the roots change to a folder no map's clone holds: back to today's rules, which can't choose
            ask = send({"jsonrpc": "2.0", "method": "notifications/roots/list_changed"})
            self.assertEqual((ask["method"], ask["id"]), ("roots/list", "topo-roots-2"))
            send({"jsonrpc": "2.0", "id": ask["id"], "result": {"roots": [{"uri": Path(self.t).as_uri()}]}}, reply=False)
            msg, err = answer(send({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                    "params": {"name": "topo_flow", "arguments": {}}}))
            self.assertTrue(err)
            self.assertIn("several maps", msg)
        finally:
            p.stdin.close()
            p.wait(timeout=30)
            p.stdout.close()


if __name__ == "__main__":
    unittest.main()
