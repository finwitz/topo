"""Tests for pipeline/edits.py: which lines are only comments, and which names an edit changes.
usage (from the repository root): python3 -I -m unittest discover -s test -p 'test_*.py'
"""
import difflib
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "pipeline"), HERE]
import edits  # noqa: E402
from timing import within  # noqa: E402


def hunks(old, new):
    """What git diff -U0 gives for two texts"""
    a, b, out = old.split("\n"), new.split("\n"), []
    for tag, i, j, k, l in difflib.SequenceMatcher(None, a, b, False).get_opcodes():
        if tag != "equal":
            out.append(({n + 1: a[n] for n in range(i, j)}, {n + 1: b[n] for n in range(k, l)}))
    return out


def names(lang, old, new):
    got = edits.changed_names(hunks(old, new), lang, old, new)
    return got if got is None else sorted(got)


STORE = """import { a } from "./a";
import { db } from "./db";

const LIMIT = 10;

export class Store {
  constructor(private url: string) {
    this.open();
  }

  @Get({
    summary: "one",
  })
  async find(id: number): Promise<Row> {
    if (id > LIMIT) {
      return a(id);
    }
  }

  remove(
    ids: number[],
  ): void {
    wipe(ids);
  }

  rename = async (id: number) => {
    db.set(id);
  };
}

function wipe(ids: number[]) {
  db.drop(ids);
}

app.use(wipe);
"""


class CommentLines(unittest.TestCase):
    def lines(self, lang, text):
        return sorted(edits.comment_lines(text, lang))

    def test_comments_and_blank_lines_outside_strings(self):
        self.assertEqual(self.lines("js", "// a\nx(); // b\n/* c\n   d */\n\n`\n// text\n\n`;\n{/* e */}\n/* f */ y();"), [1, 3, 4, 5, 10])
        self.assertEqual(self.lines("py", "# a\nx = 1  # b\n\ny = '''\n# text\n\n'''\n"), [1, 3, 8])
        self.assertEqual(self.lines("rb", "# a\nx = <<~SQL\n  # text\n\nSQL\n# b"), [1, 6])
        self.assertEqual(self.lines("php", "# a\n#[Route('/x')]\n// b\n$x = 'it\n# text\n';\n/** @Column(type=1) */"), [1, 3])
        self.assertEqual(self.lines("rs", "// a\nlet c = '\"'; // b\n// c\nlet s = r#\"\n// text\"\n\"#;"), [1, 3])
        self.assertEqual(self.lines("cs", "// a\nvar s = @\"c:\\\n// text\n\";\n// b"), [1, 5])

    def test_a_slash_in_a_regular_expression_hides_no_code(self):
        self.assertEqual(self.lines("js", "s.replace(/\\/*$/, '');\nrun();\ngo();"), [])

    def test_comments_that_something_acts_on_are_code(self):
        for lang, line in (("go", "//go:embed x.txt"), ("go", "// +build linux"), ("py", "#!/usr/bin/env python3"),
                           ("py", "# -*- coding: latin-1 -*-"), ("rb", "# frozen_string_literal: true"), ("js", "/** @jsx h */")):
            with self.subTest(line=line):
                self.assertEqual(self.lines(lang, line), [])
        self.assertEqual(self.lines("go", "// #include <x.h>\nimport \"C\""), [])

    def test_only_comments_reads_the_files_only_when_a_hunk_looks_like_it(self):
        def never():
            self.fail("read")
        self.assertEqual(edits.only_comments([({1: "x"}, {1: "// x"})], "js", never, never), [False])
        old, new = "// a\nx();\n", "// b\n// c\nx();\n"
        self.assertEqual(edits.only_comments(hunks(old, new), "js", lambda: old, lambda: new), [True])
        self.assertEqual(edits.only_comments(hunks(old, new), None, never, never), [False])
        old, new = "`\n// a\n`", "`\n// b\n`"
        self.assertEqual(edits.only_comments(hunks(old, new), "js", lambda: old, lambda: new), [False])


class ChangedNames(unittest.TestCase):
    def change(self, a, b):
        self.assertIn(a, STORE)
        return names("js", STORE, STORE.replace(a, b))

    def test_a_member_or_a_function_and_what_uses_it_in_the_file(self):
        self.assertEqual(self.change("db.set(id)", "db.set(id, 1)"), ["rename"])
        self.assertEqual(self.change("return a(id)", "return a(id + 1)"), ["find"])
        self.assertEqual(self.change('summary: "one"', 'summary: "two"'), ["find"])     # its decorator
        self.assertEqual(self.change("ids: number[],\n", "ids: string[],\n"), ["remove"])
        self.assertEqual(self.change("db.drop(ids)", "db.clear(ids)"), ["__main__", "remove", "wipe"])   # app.use(wipe) runs with the file
        self.assertEqual(self.change("LIMIT = 10", "LIMIT = 20"), ["LIMIT", "find"])
        self.assertEqual(self.change("  rename =", "  move ="), ["move", "rename"])

    def test_a_constructor_is_its_type(self):
        self.assertEqual(self.change("this.open();", "this.close();"), ["Store", "find", "remove", "rename"])
        self.assertEqual(names("py", "class A:\n    def __init__(self):\n        self.x = 1\n\n    def go(self):\n        pass\n",
                               "class A:\n    def __init__(self):\n        self.x = 2\n\n    def go(self):\n        pass\n"), ["A", "go"])

    def test_an_import_is_what_uses_it(self):
        self.assertEqual(self.change("import { a }", "import { a, c }"), [])   # its own, until something uses it
        self.assertEqual(self.change('"./a"', '"./b"'), ["find"])
        self.assertEqual(names("js", "export { a } from './a';\n", "export { a } from './b';\n"), ["a"])
        self.assertEqual(names("js", "import { a } from './a';\nexport { a };\n", "import { a } from './b';\nexport { a };\n"), ["a"])
        old = "from .a import a\n\ndef find():\n    return a()\n"
        self.assertEqual(names("py", old, old.replace(".a", ".b")), ["a", "b", "find"])   # Python lets others take it from here
        self.assertEqual(names("py", old, old.replace("import a", "import a, c")), ["c"])
        old = "import x.y.Foo;\nclass A {\n    void go() {\n        Foo.run();\n    }\n}\n"
        self.assertIn("go", names("java", old, old.replace("x.y", "x.z")))
        self.assertIsNone(names("cs", "using A;\nclass B {}\n", "using C;\nclass B {}\n"))

    def test_what_cannot_be_told_is_the_whole_file(self):
        self.assertIsNone(self.change("app.use(wipe);", "app.use(wipe, 1);"))
        old = "export default function Page() {\n  return 1;\n}\n"
        self.assertIsNone(names("js", old, old.replace("1", "2")))
        old = "function Page() {\n  return 1;\n}\nexport default Page;\n"
        self.assertIsNone(names("js", old, old.replace("1", "2")))
        old = "cli.command('x', () => {\n  go();\n});\n"
        self.assertIsNone(names("js", old, old.replace("  go();\n", "  go();\n  stop();\n")))   # added inside it

    def test_names_used_inside_a_string(self):
        text = "function a() {\n  return 1;\n}\nfunction b() {\n  return `x\nfunction no() {\n${c ? `${a()}` : '}'} a`;\n}\nfunction d() {\n  return 'a';\n}\n"
        self.assertEqual(names("js", text, text.replace("1", "2")), ["a", "b"])
        self.assertEqual(names("js", text, text.replace("no()", "nope()")), ["b"])
        text = "def a():\n    return 1\n\ndef b():\n    return f'{a()}'\n\ndef c():\n    return 'a'\n"
        self.assertEqual(names("py", text, text.replace("1", "2")), ["a", "b"])
        text = "func a() -> Int {\n    1\n}\nfunc b() -> String {\n    \"\\(a())\"\n}\n"
        self.assertEqual(names("swift", text, text.replace("1", "2")), ["a", "b"])

    def test_new_code_changes_no_old_name(self):
        self.assertEqual(names("js", STORE, STORE + "\napp.listen(1);\n"), ["__main__"])   # for who runs the file
        self.assertEqual(names("js", STORE, STORE + "\nfunction fresh() {\n  wipe();\n}\n"), ["fresh"])

    def test_who_runs_the_file(self):
        self.assertTrue(edits.runs('spawn("node", ["bin/cli.js"])', "app/bin/cli.js"))
        self.assertTrue(edits.runs("import './setup';", "src/setup.ts"))
        self.assertFalse(edits.runs("import { a } from './cli.js';", "app/bin/cli.js"))
        self.assertFalse(edits.runs('const { a } = require("./cli.js");', "app/bin/cli.js"))

    def test_a_name_passed_on_as_another(self):
        old = "function a() {\n  return 1;\n}\nexport { a as b };\n"
        self.assertEqual(names("js", old, old.replace("1", "2")), ["a", "b"])
        self.assertTrue(edits.mentions("b(1)", {"a"}, "import { a as b } from './x';"))
        self.assertFalse(edits.mentions("b(1)", {"a"}, "import { b } from './x';"))

    def test_other_languages(self):
        for lang, text, a, b, want in (
                ("go", "package x\n\nconst (\n\tLimit int = 5\n)\n\nfunc (s *Srv) Run() {\n\tstop(Limit)\n}\n", "= 5", "= 6", ["Limit", "Run"]),
                ("java", "public class A {\n    @Override\n    public int go(int a) {\n        return a;\n    }\n}\n", "return a", "return 1", ["go"]),
                ("java", "class A {\n    public static int go(int a) {\n        return a;\n    }\n}\n", "return a", "return 1", ["go"]),
                ("js", "class A {\n  static async go() {\n    return 1;\n  }\n}\n", "1;", "2;", ["go"]),
                ("c", "class A {\n  public:\n    int go() {\n        return 1;\n    }\n};\n", "1;", "2;", ["go"]),
                ("rs", "pub static LIMIT: i32 = 1;\n", "1;", "2;", ["LIMIT"]),
                ("cs", "namespace N\n{\n    public class A\n    {\n        [HttpGet] public int Go()\n        {\n            return 1;\n        }\n    }\n}\n", "1;", "2;", ["Go"]),
                ("kt", "class A {\n    private suspend fun go(): Int {\n        return 1\n    }\n}\n", "1\n", "2\n", ["go"]),
                ("rs", "impl Shape for Box {\n    pub fn area(&self) -> i32 {\n        1\n    }\n}\n", "1\n", "2\n", ["area"]),
                ("php", "<?php\nclass A {\n    public function go() {\n        return 1;\n    }\n}\n", "1;", "2;", ["go"]),
                ("rb", "class A\n  def self.go\n    1\n  end\nend\n", "1\n", "2\n", ["go"]),
                ("swift", "extension A {\n    func go() -> Int {\n        1\n    }\n}\n", "1\n", "2\n", ["go"]),
                ("c", "static int go(int a)\n{\n    return 1;\n}\n", "1;", "2;", ["go"]),
                ("py", "@app.get('/x')\nasync def go(\n    a,\n):\n    return 1\n", "return 1", "return 2", ["go"])):
            with self.subTest(lang=lang):
                self.assertEqual(names(lang, text, text.replace(a, b)), want)

    def test_hostile_text_stays_linear(self):
        for lang, piece in (("js", "`"), ("js", "`${"), ("js", "`${{"), ("js", "}"), ("swift", '"\\('), ("py", "'{a"), ("js", "/*"), ("js", "a as "), ("js", "@a("), ("js", "a<"), ("py", '"""'), ("rb", "<<A "), ("php", "<<<A\n"),
                            ("rs", 'r#"'), ("c", 'R"('), ("java", "a "), ("rs", "impl<"), ("cs", "[a"), ("js", "f() {\n")):
            for text in (piece * 60000, (piece + "\n") * 30000):
                with self.subTest(lang=lang, piece=piece):
                    with within(self, 3):
                        edits.comment_lines(text, lang)
                        edits.changed_names([({1: "x"}, {1: "y"})], lang, text, text)


class PatchLines(unittest.TestCase):
    def test_lines_that_look_like_headers(self):
        patch = "\nindex 1..2\n--- a/x\n+++ b/x\n@@ -3 +3,2 @@ f\n--- gone\n+++ come\n+more\n\\ No newline at end of file\n@@ -9,0 +11 @@\n+last\n"
        self.assertEqual(edits.patch_lines(patch), [({3: "-- gone"}, {3: "++ come", 4: "more"}), ({}, {11: "last"})])
        self.assertTrue(re.match(edits.WORD, "$x"))


if __name__ == "__main__":
    unittest.main()
