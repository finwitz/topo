"""Tests for pipeline/pr_comment.py: the pull request comment and how it is posted.
usage (from the repository root): python3 -I -m unittest discover -s test -p 'test_*.py'
"""
import http.server
import json
import os
import re
import subprocess
import sys
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PIPELINE = os.path.join(HERE, "..", "pipeline")
sys.path[:0] = [PIPELINE, HERE]
import changes  # noqa: E402
import mcp_server  # noqa: E402
import pr_comment  # noqa: E402
import test_changes  # noqa: E402


class Names(unittest.TestCase):
    def test_a_name_stays_code(self):
        self.assertEqual(pr_comment.code("a b"), "`a b`")
        self.assertEqual(pr_comment.code("x` @someone"), "`` x` @someone ``")
        self.assertEqual(pr_comment.code("a\n\n# b"), "`a # b`")
        self.assertEqual(pr_comment.code("a|b", cell=True), "`a\\|b`")
        self.assertEqual(pr_comment.code(""), "`?`")
        self.assertLess(len(pr_comment.code("x" * 999)), 130)

    def test_words_carry_no_markup_mention_or_link(self):
        out = pr_comment.words("@someone <img src=x> [a](https://b.example) #1 **b** www.c.example")
        for active in ("@someone", "<img", "[a](", "https://", "#1", "**b**", "www.c"):
            self.assertNotIn(active, out)


class Comment(test_changes.Changes):
    """On the small shop of test_changes.py"""

    def comment(self, **kw):
        m = mcp_server.Map(self.map)
        found = changes.impact(m, changes.checkouts(m, kw.pop("folder", None)), **kw)
        return pr_comment.markdown(m, found, changes.report(m, found, changes.END))

    def test_what_it_says(self):
        self.write("src/pay.py", "import bank\n\ndef take(total):\n    bank.take(total)\n")
        self.write("src/new|@someone.py" if os.name != "nt" else "src/new@someone.py", "x = 1\n")
        text = self.comment()
        self.assertTrue(text.startswith(pr_comment.MARK + "\n"))
        self.assertIn("**1 box** on the map of Shop, and **2 more** that depend on it, 1 of them outside Shop.", text)
        self.assertIn("**Still in use:** `charge` was removed or renamed, and 1 file still uses the name: `src/orders.py`.", text)
        self.assertIn("| `charge` | removed or renamed | Shop › Core › Pay | 1 |", text)
        self.assertIn("- `Buy button` → `place_order`: orders (`web/buy.js:2`)", text)
        self.assertIn("**Features:** Paying", text)
        self.assertIn("**Features further on:** Buying", text)
        self.assertIn("**Flows:** Buying (step 3)", text)
        self.assertNotIn(self.repo, text)                 # nothing about the machine it ran on
        chart = re.search(r"```mermaid\n(.*?)\n```", text, re.S).group(1)
        self.assertIn('["Core (Shop)<br>1 changed, 1 depends on it"]:::changed', chart)
        self.assertRegex(chart, r"a\d -->\|1\| a0")
        self.assertEqual(text.count("<details>"), text.count("</details>"))

    def test_one_dependent_and_two_steps(self):
        self.write("src/pay.py", "import bank\n\ndef take(total):\n    bank.take(total)\n")
        with open(os.path.join(self.repo, "src", "orders.py"), encoding="utf-8") as f:
            self.write("src/orders.py", f.read().replace("pay.charge", "pay.take"))
        text = self.comment()
        self.assertIn("**2 boxes** on the map of Shop, and **1 more** that depends on them, outside Shop.", text)
        self.assertIn("**Flows:** Buying (steps 2, 3)", text)
        self.assertNotIn("Still in use", text)

    def test_names_in_the_chart_cannot_break_out_of_it(self):
        with open(os.path.join(self.map, "skeleton.json"), encoding="utf-8") as f:
            skeleton = json.load(f)
        skeleton["nodes"][2]["name"] = 'Core"]; click a0 "https://b.example" %%{init}%%\n```\n@someone'
        self.put("skeleton.json", skeleton)
        self.write("src/pay.py", "import bank\n\ndef charge(total):\n    bank.take(1)\n")
        text = self.comment()
        self.assertEqual(text.count("```"), 2)
        self.assertIn('a0["Core click a0 https://b.example init someone (Shop)<br>', text)
        self.assertNotRegex(re.sub(r"```mermaid.*?```|`[^`\n]*`", "", text, flags=re.S), r"@someone|https://")

    def test_a_change_off_the_map_is_marked_as_nothing(self):
        self.write("README.txt", "Shop, changed\n")
        self.write("src/fresh.py", "x = 1\n")
        text = self.comment()
        self.assertIn(pr_comment.NOTHING, text)
        self.assertIn("no box cites a line of the 2 changed files, and 1 new file is not on it yet.", text)

    def test_a_map_kept_in_the_repository_is_not_part_of_the_change(self):
        inside = os.path.join(self.repo, ".topo")
        os.rename(self.map, inside)
        self.map = inside
        self.write("src/pay.py", "import bank\n\ndef charge(total):\n    bank.take(1)\n")
        text = self.comment(folder=self.repo)
        self.assertIn("**1 box**", text)
        self.assertNotIn(".topo", text)
        self.commit("with the map")
        self.assertNotIn(".topo", self.comment(folder=self.repo, base="HEAD~1", head="HEAD"))
        # the map names every symbol, so it would count as using each one that goes
        self.write("src/pay.py", "import bank\n\ndef take(total):\n    bank.take(1)\n")
        self.assertIn("1 file still uses the name: `src/orders.py`.", self.comment(folder=self.repo, base="HEAD"))
        self.commit("renamed")
        self.assertIn("1 file still uses the name: `src/orders.py`.", self.comment(folder=self.repo, base="HEAD~1", head="HEAD"))

    def test_too_long_for_github(self):
        self.write("src/pay.py", "import bank\n\ndef charge(total):\n    bank.take(1)\n")
        old, pr_comment.LONGEST = pr_comment.LONGEST, 300
        try:
            text = self.comment()
        finally:
            pr_comment.LONGEST = old
        self.assertIn("**1 box**", text)
        self.assertIn("too long for a comment", text)
        self.assertNotIn("<details>", text)


# the shop's own tests ran in test_changes.py
for name in [n for n in dir(test_changes.Changes) if n.startswith("test_")]:
    setattr(Comment, name, None)


class Posting(unittest.TestCase):
    def setUp(self):
        self.comments, self.calls, self.refuse = [], [], None
        test = self

        class GitHub(http.server.BaseHTTPRequestHandler):
            def answer(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "null")
                test.calls.append((self.command, self.path.split("?")[0], self.headers.get("Authorization")))
                code, out = 200, {"html_url": "https://github.example/c"}
                if test.refuse and self.command != "GET":
                    code, out = test.refuse, {"message": "no"}
                elif self.command == "GET":
                    page = int(re.search(r"[?&]page=(\d+)", self.path).group(1))
                    out = test.comments[(page - 1) * 100:page * 100]
                elif self.command == "POST":
                    test.comments.append({"id": 900, "user": {"login": pr_comment.BOT}, **body})
                else:
                    test.comments[[c["id"] for c in test.comments].index(int(self.path.rsplit("/", 1)[1]))].update(body)
                data = json.dumps(out).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            do_GET = do_POST = do_PATCH = answer

            def log_message(self, *a):
                pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GitHub)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.tmp = test_changes.tempfile.TemporaryDirectory()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def post(self, text, *args, repo="acme/shop"):
        path = os.path.join(self.tmp.name, "comment.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        env = dict(os.environ, GITHUB_TOKEN="t0", GITHUB_API_URL=f"http://127.0.0.1:{self.server.server_port}", no_proxy="*")
        return subprocess.run([sys.executable, "-I", os.path.join(PIPELINE, "pr_comment.py"), path, f"--repo={repo}", "--pr=7", *args],
                              capture_output=True, text=True, encoding="utf-8", env=env, timeout=60)

    def writes(self):
        return [c[:2] for c in self.calls if c[0] != "GET"]

    def test_one_comment_kept_up_to_date(self):
        # someone else wrote our mark, and the thread is longer than a page
        self.comments = [{"id": 1, "user": {"login": "someone"}, "body": pr_comment.MARK + "\nfake"}] + [
            {"id": i, "user": {"login": "someone"}, "body": "hi"} for i in range(2, 130)]
        r = self.post(pr_comment.MARK + "\none\n", "--link=https://github.example/a/1")
        self.assertIn("comment posted", r.stdout, r.stderr)
        self.assertIn("[See it on the map](https://github.example/a/1)", self.comments[-1]["body"])
        self.assertIn("comment updated", self.post(pr_comment.MARK + "\ntwo\n").stdout)
        self.assertIn("already up to date", self.post(pr_comment.MARK + "\ntwo\n").stdout)
        self.assertEqual(self.writes(), [("POST", "/repos/acme/shop/issues/7/comments"), ("PATCH", "/repos/acme/shop/issues/comments/900")])
        self.assertEqual(self.comments[0]["body"], pr_comment.MARK + "\nfake")
        self.assertEqual({c[2] for c in self.calls}, {"Bearer t0"})

    def test_nothing_touched_posts_nothing_but_updates(self):
        nothing = f"{pr_comment.MARK}\n{pr_comment.NOTHING}\nNothing\n"
        self.assertIn("none was posted", self.post(nothing).stdout)
        self.assertEqual(self.writes(), [])
        self.post(pr_comment.MARK + "\none\n")
        self.assertIn("comment updated", self.post(nothing).stdout)

    def test_a_token_that_only_reads(self):
        self.refuse = 403
        r = self.post(pr_comment.MARK + "\none\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("::notice::", r.stdout)
        self.refuse = 500
        self.assertNotEqual(self.post(pr_comment.MARK + "\none\n").returncode, 0)

    def test_a_repository_name_is_only_a_name(self):
        self.assertIn("isn't OWNER/NAME", self.post("x", repo="acme/shop/../../user").stderr)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
