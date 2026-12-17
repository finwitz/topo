"""How deep a map goes: the depth check every map has to pass, whichever model drew it.

usage: python3 -I pipeline/depthcheck.py MAP_DIR [--repo CHECKOUT] [--limit 20]

A map's depth is chosen when it starts ("depth" in its topo.config.json: overview, standard, deep, a
depth this machine defines, or one kept in full; standard when unset). The depths are data: depths.json
holds the built-in ones and depths.py describes every field. The floors below are standard's. An
overview needs no symbol boxes and 3 excerpts an area, and its file boxes (or a box inside each) must be
connected; deep needs a symbol box for 65% of every area's public definitions, with no cap, and 15
excerpts an area. The precision rules (every symbol box cites its line) hold at every depth.

Four measures, each with a floor:

  public definitions  the classes, functions and types the code exports, and the public methods of its
                      public classes, that have a box (an f:<path>#<name> or f:<path>#<Class>.<method>
                      id). When they fit in the map (no more than half the boxes its code areas can hold,
                      at 150 boxes an area), at least 65% must have one. A larger map is mapped at the
                      depth of its core, so then the report only lists the files with the most left out.
  connections         symbol boxes (f:<path>#<name>) with at least one connection: 80% or more. A box with
                      none says what a function is but not what it does in the system. The file box of a
                      file with one or two public names stands in for its symbol boxes, so it counts here
                      too, as it does towards an area's symbol boxes.
  symbol boxes        per area: at least 65% of its public definitions, counting at most 75 of them, so
                      an area of a large codebase still goes to symbol level. Every symbol box cites a
                      line (path:line), or the line can't be checked.
  code excerpts       verbatim excerpts: at least 10 an area (the briefs ask for 10 to 15), or one per
                      symbol box when there are fewer.

A map split into more areas than its depth suggests (init.py's suggestion for its size) is held to the
floors of the suggested number: whether it can hold every public definition, the excerpts, and each
area's cap divided among its areas. More, smaller areas make a map finish sooner, not deeper.

Tests (test folders, Kotlin and Android test source sets such as jvmTest, and test files), docs,
examples, vendored folders (Unity's Assets/Standard Assets and Assets/Plugins among them, and the path
prefixes a map's topo.config.json lists under "vendored", for a library copied into a folder of the
project's own naming) and generated code (by its name, a generated/ folder, or a "generated" or
"do not edit" marker in its first lines) are left out, and so are TypeScript types. A
file that defines only one or two public names (a component per file, say) counts as mapped at symbol
level when it has its own file box. Languages read: Python (parsed, with methods),
Go (exported names, and the exported methods of exported types), JavaScript and TypeScript (exports,
and the public methods of exported classes), Java, Kotlin and C# (public types, and the public methods
of public classes and interfaces, not constructors, nor in Unity scripts the methods the engine calls by
name such as Update and OnTriggerEnter2D), Rust (pub items), Swift and Ruby (top-level
types), and PHP (named types, functions and public methods). Other languages are not counted.
"""
import argparse
import ast
import json
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from init import VENDORED, vendored  # noqa: E402
import depths  # noqa: E402

FLOOR = 0.65
CONNECTED_FLOOR = 0.80
EXCERPTS_PER_AREA = 10
BOXES_PER_AREA = 150
SMALL_FILE = 2   # a file defining this many public names or fewer: its file box is its symbol box
# How deep a map goes is chosen when it starts: the depths are data (depths.json, plus any a machine or
# a map defines; see depths.py), and every function below takes a depth's name or its full level.
DEFAULT_LEVEL = "standard"
SKIP_DIRS = VENDORED | {"test", "tests", "__tests__", "spec", "specs", "testdata", "fixtures", "docs", "doc",
                        "examples", "example", "migrations", "e2e"}
TEST_DIR = re.compile(r"[a-z]Tests?$")   # Kotlin Multiplatform and Android test source sets: jvmTest, androidTest
TEST_FILE = re.compile(r"(^test_.*\.py$|_test\.\w+$|\.(test|spec)\.\w+$|Tests?\.\w+$|_spec\.rb$)")
# generated code is not what a map explains: by its name, its folder, or the marker in its first lines
GENERATED_DIRS = {"generated", "__generated__"}
GENERATED_FILE = re.compile(r"([._-]generated\.\w+$|\.d\.ts$|\.pb\.go$|_pb2(_grpc)?\.py$|\.g\.dart$|\.freezed\.dart$)")
# methods the Unity engine or its event system calls by name, not other code: not a project's public API
UNITY_MESSAGES = set("""Awake Start Update FixedUpdate LateUpdate OnEnable OnDisable OnDestroy OnValidate OnGUI
    OnDrawGizmos OnDrawGizmosSelected OnApplicationQuit OnApplicationPause OnApplicationFocus OnBecameVisible
    OnBecameInvisible OnAnimatorMove OnAnimatorIK OnRenderObject OnPreRender OnPostRender OnRenderImage
    OnMouseDown OnMouseUp OnMouseEnter OnMouseExit OnMouseOver OnMouseDrag OnTransformParentChanged
    OnTriggerEnter OnTriggerExit OnTriggerStay OnCollisionEnter OnCollisionExit OnCollisionStay
    OnTriggerEnter2D OnTriggerExit2D OnTriggerStay2D OnCollisionEnter2D OnCollisionExit2D OnCollisionStay2D
    OnPointerDown OnPointerUp OnPointerClick OnPointerEnter OnPointerExit OnDrag OnBeginDrag OnEndDrag OnDrop
    OnScroll OnSelect OnDeselect OnSubmit OnCancel OnMove OnUpdateSelected OnInitializePotentialDrag""".split())
# Unity's Input System writes "GENERATED AUTOMATICALLY FROM '...inputactions'" at the top of the class it makes
GENERATED_MARK = re.compile(r"@generated|do not edit|auto-?generated|generated automatically|code generated by|"
                            r"this file (is|was) generated", re.I)

EXPORTS = {
    ("js", "jsx", "ts", "tsx", "mjs", "cjs"): re.compile(
        r"^export\s+(?:default\s+)?(?:declare\s+)?(?:async\s+)?(?:abstract\s+)?"
        r"(?:function\*?|class|const|let|var|enum)\s+([A-Za-z_$][\w$]*)", re.M),   # not types: they shape data
    # top-level functions and types, and Type.Method for the exported methods of exported types
    ("go",): re.compile(r"^(?:func|type)\s+([A-Z]\w*)|^func\s+\(\s*\w*\s*\*?\s*([A-Z]\w*)[^)]*\)\s*([A-Z]\w*)", re.M),
    ("rs",): re.compile(r"^pub\s+(?:async\s+)?(?:fn|struct|enum|trait|type)\s+(\w+)", re.M),
    ("java",): re.compile(
        r"^public\s+(?:(?:static|final|abstract|sealed|partial)\s+)*(?:class|interface|enum|record|struct)\s+(\w+)", re.M),
    # C#: indented too, since most files put their types inside a namespace { } block
    ("cs",): re.compile(
        r"^[ \t]*public\s+(?:(?:static|abstract|sealed|partial|readonly)\s+)*(?:class|interface|enum|record|struct)\s+(\w+)", re.M),
    ("kt", "kts"): re.compile(
        r"^(?!private|internal)(?:(?:public|data|sealed|abstract|open|enum)\s+)*(?:class|interface|object|fun)\s+(\w+)", re.M),
    ("swift",): re.compile(r"^(?:public|open)\s+(?:final\s+)?(?:class|struct|enum|protocol|func)\s+(\w+)", re.M),
    ("rb",): re.compile(r"^(?:class|module)\s+([A-Z]\w*)", re.M),
    ("php",): re.compile(
        r"^[ \t]*(?:(?:abstract|final|readonly)\s+)*(?:class|interface|trait|enum|function)\s+&?\s*(\w+)", re.M),
}


def python_defs(text):
    try:
        body = ast.parse(text).body
    except (SyntaxError, ValueError):
        return []
    out = []
    for n in body:
        if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("_"):
            out.append(n.name)
            if isinstance(n, ast.ClassDef):
                out += [f"{n.name}.{m.name}" for m in n.body
                        if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and not m.name.startswith("_")]
    return out


# The public methods of exported classes, in the languages read with regular expressions: the class's
# header, then its body's own members (what is nested deeper, such as a method's body, is blanked first).
CLASSES = {
    ("js", "jsx", "ts", "tsx", "mjs", "cjs"): ("ts", re.compile(
        r"^export\s+(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)", re.M)),
    ("java",): ("java", re.compile(
        r"^public\s+(?:(?:static|final|abstract|sealed|non-sealed|strictfp)\s+)*(class|interface|enum|record)\s+(\w+)", re.M)),
    ("cs",): ("cs", re.compile(
        r"^[ \t]*public\s+(?:(?:static|abstract|sealed|partial|readonly|unsafe|new)\s+)*"
        r"(class|interface|struct|record(?:\s+class|\s+struct)?)\s+(\w+)", re.M)),
    ("php",): ("php", re.compile(
        r"^[ \t]*(?:(?:abstract|final|readonly)\s+)*(class|interface|trait|enum)\s+(\w+)", re.M)),
    ("kt", "kts"): ("kt", re.compile(
        r"^(?!private|internal)(?:(?:public|data|sealed|abstract|open|enum|inner|value|annotation)\s+)*"
        r"(class|interface|object)\s+(\w+)", re.M)),
}
MEMBER_START = r"(?:^|(?<=[{};]))[ \t]*"
MEMBERS = {
    # name(...) or name = (...) =>, after decorators and modifiers; # names are private
    "ts": re.compile(MEMBER_START + r"(?:@[\w.]+(?:\([^)\n]*\))?\s*)*"
          r"(?P<mods>(?:(?:public|private|protected|static|async|override|abstract|readonly|declare|accessor|get|set)\s+)*)"
          r"\*?\s*(?P<name>[A-Za-z_$][\w$]*)\??\s*(?:<[^>\n]*>)?\s*"
          r"(?:\(|=\s*(?:async\s+)?(?:\([^)\n]*\)|[A-Za-z_$][\w$]*)\s*(?::[^=\n]*)?=>)", re.M),
    # [modifiers] [<T>] ReturnType name[<T>](
    "java": re.compile(MEMBER_START + r"(?:\[[^\]\n]*\]\s*)*(?:@[\w.]+(?:\([^)\n]*\))?\s+)*"
            r"(?P<mods>(?:[a-z]+\s+)*)(?:<[^>\n]+>\s+)?"
            r"(?:[\w.$]+(?:<[^()\n]*>)?(?:\[\])*\??|\([^)\n]*\))\s+(?P<name>\w+)\s*(?:<[^>\n]*>)?\s*\(", re.M),
    "kt": re.compile(MEMBER_START + r"(?:@[\w.:]+(?:\([^)\n]*\))?\s+)*(?P<mods>(?:[a-z]+\s+)*)"
          r"fun\s+(?:<[^>\n]+>\s+)?(?:[\w.<>?]+\.)?(?P<name>\w+)\s*\(", re.M),
}
MEMBERS["php"] = re.compile(MEMBER_START +
    r"(?P<mods>(?:(?:public|private|protected|static|abstract|final)\s+)*)"
    r"function\s+&?\s*(?P<name>\w+)\s*\(", re.M)
MEMBERS["cs"] = MEMBERS["java"]
HIDDEN = {"ts": {"private", "protected"}, "kt": {"private", "protected", "internal"},
          "java": {"private", "protected", "internal", "delegate"}}
HIDDEN["cs"] = HIDDEN["java"]
HIDDEN["php"] = {"private", "protected"}
NOT_METHODS = {"constructor", "if", "for", "while", "switch", "catch", "return", "new", "throw", "else", "using",
               "lock", "foreach", "function", "super", "this"}
# comments and string literals, blanked so that a brace or a parenthesis inside one changes nothing.
# An unclosed comment or string runs to the end of its line or the file, as a compiler reads it, so
# no input makes these scans quadratic.
QUOTED = re.compile(r'//[^\n]*|/\*.*?(?:\*/|\Z)|"""[\s\S]*?(?:"""|\Z)|"(?:\\.|[^"\\\n])*"?|\'(?:\\.|[^\'\\\n])*\'?|`(?:\\.|[^`\\])*`?', re.S)


def blank(text):
    return QUOTED.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)


def class_body(code, start):
    """(open, close) of the braces of the class whose header ends at `start`, or None when it has no body
    (a Kotlin data class, say). The header may run over lines: inside parentheses, after a line that ends
    in , or :, or before one that starts with {, :, extends, implements or where."""
    depth, i = 0, start
    while i < len(code):
        c = code[i]
        if c in "([":
            depth += 1
        elif c in ")]":
            depth -= 1
        elif depth <= 0:
            if c == "{":
                level = 0
                for j in range(i, len(code)):
                    level += {"{": 1, "}": -1}.get(code[j], 0)
                    if level == 0:
                        return i, j
                return None
            if c == ";":
                return None
            if c == "\n" and not (code[start:i].rstrip()[-1:] in (",", ":")
                                  or re.match(r"\s*(?:[{:,]|extends\b|implements\b|where\b)", code[i:])):
                return None
        i += 1
    return None


def own_members(body):
    """A class body with what is nested in it blanked: its braces stay, so members still start after one."""
    out, level = [], 0
    for c in body:
        if c == "}":
            level -= 1
        out.append(c if level == 0 or c in "\n{}" else " ")
        if c == "{":
            level += 1
    return "".join(out)


def class_methods(ext, text):
    """{Class: [Class.method, ...]} for the exported classes of a TypeScript, JavaScript, Java, C# or
    Kotlin or PHP file: the public methods each declares itself (not constructors, not inherited ones)."""
    lang, header = next((v for exts, v in CLASSES.items() if ext in exts), (None, None))
    if not lang:
        return {}
    code, out = blank(text), {}
    for m in header.finditer(code):
        kind, cls = (None, m.group(1)) if lang == "ts" else m.groups()
        span = class_body(code, m.end())
        if not span:
            continue
        interface = kind == "interface"   # its members are public unless they say otherwise
        names = []
        for mm in MEMBERS[lang].finditer(own_members(code[span[0] + 1:span[1]])):
            mods, name = set(mm.group("mods").split()), mm.group("name")
            if (name == cls or name in NOT_METHODS or mods & HIDDEN[lang]
                    or (lang == "php" and name.lower() in {"__construct", "__destruct"})
                    or (lang != "php" and name.startswith("_"))):
                continue
            if lang in ("java", "cs") and "public" not in mods and not interface:
                continue
            names.append(f"{cls}.{name}")
        if names:
            out[cls] = list(dict.fromkeys(names))
    return out


def php_code(text):
    """Blank comments, strings and class bodies before counting top-level PHP declarations.

    Keep namespace blocks transparent; named functions inside methods are not top-level exports.
    This is a source scan, not a PHP parser.
    """
    code = blank(re.sub(r"(?m)^[ \t]*#(?!\[)[^\n]*", "", text))
    header = CLASSES[("php",)][1]
    chars = list(code)
    for match in header.finditer(code):
        span = class_body(code, match.end())
        if span:
            for i in range(span[0] + 1, span[1]):
                if chars[i] != "\n":
                    chars[i] = " "
    return "".join(chars)


def regex_defs(rx, text):
    out = []
    for m in rx.finditer(text):
        groups = [g for g in m.groups() if g]
        out.append(".".join(groups) if len(groups) == 2 else groups[0])
    return out


def parts_of(root, d):
    rel = os.path.relpath(d, root)
    return [] if rel == "." else rel.split(os.sep)


def map_vendored(map_dir):
    """The path prefixes a map's topo.config.json names under "vendored": third-party code in folders
    no built-in rule recognises (a library copied into Assets/Addons/, lib/ or deps/)."""
    try:
        with open(os.path.join(map_dir, "topo.config.json"), encoding="utf-8") as f:
            value = json.load(f).get("vendored", [])
    except (OSError, ValueError):
        return ()
    if not isinstance(value, list) or not all(isinstance(x, str) and x.strip("./") for x in value):
        sys.exit(f'depthcheck: {map_dir}/topo.config.json: "vendored" must be a list of path prefixes')
    return tuple(x.replace("\\", "/").removeprefix("./") for x in value)


def skipped(rel, skip):
    """Whether a path relative to the checkout (a folder's ending in "/") starts with a prefix in skip."""
    return rel.startswith(skip) if skip else False


def public_defs(checkout, skip=()):
    """{path: [names]} for every code file outside tests, docs, examples and vendored folders, and outside
    the path prefixes in skip (a map's "vendored" list); a method is "Class.method"."""
    out = {}
    for d, dirs, fs in os.walk(checkout):
        here = parts_of(checkout, d)
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in SKIP_DIRS | GENERATED_DIRS
                         and not TEST_DIR.search(x) and not vendored(here + [x])
                         and not skipped("/".join(here + [x]) + "/", skip))
        for f in sorted(fs):
            ext = f.rsplit(".", 1)[-1].lower() if "." in f else ""
            if TEST_FILE.search(f) or GENERATED_FILE.search(f) or skipped("/".join(here + [f]), skip):
                continue
            rx = next((r for exts, r in EXPORTS.items() if ext in exts), None)
            if ext != "py" and not rx:
                continue
            with open(os.path.join(d, f), encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            if GENERATED_MARK.search(text[:1500]):
                continue
            if ext == "py":
                names = python_defs(text)
            else:
                names = regex_defs(rx, php_code(text) if ext == "php" else text)
                methods = class_methods(ext, text)
                names = [x for n in names for x in [n] + methods.pop(n, [])] + [x for v in methods.values() for x in v]
                if ext == "cs" and "UnityEngine" in text:
                    names = [n for n in names if "." not in n or n.rsplit(".", 1)[-1] not in UNITY_MESSAGES]
            names = list(dict.fromkeys(names))
            if names:
                out[os.path.relpath(os.path.join(d, f), checkout).replace(os.sep, "/")] = names
    return out


def boxed(ids):
    """{path: set of symbol names} from the map's f:<path>#<symbol> ids: each symbol as written, and the
    first part of it, so a box for Class.method also counts for Class."""
    out = {}
    for i in ids:
        if i.startswith("f:") and "#" in i:
            path, sym = i[2:].split("#", 1)
            have = out.setdefault(path, set())
            have.add(sym)
            have.add(re.split(r"[.#:(\s/]", sym)[0])
    return out


def has_box(name, have):
    if "." not in name:
        return name in have
    cls, member = name.split(".", 1)
    return name in have or member in have   # a method's box may leave its class out of the id


def code_areas(map_dir):
    try:
        areas = json.load(open(os.path.join(map_dir, "areas.json"), encoding="utf-8"))["areas"].values()
        return max(1, sum(1 for a in areas if a.get("kind", "code") == "code"))
    except (OSError, ValueError, KeyError):
        return 1


def as_level(level):
    return level if isinstance(level, dict) else depths.resolve(level)


def map_level(map_dir):
    """The map's depth as a full level: "depth" in its topo.config.json (a name, or a depth of its own),
    else standard."""
    try:
        with open(os.path.join(map_dir, "topo.config.json"), encoding="utf-8") as f:
            value = json.load(f).get("depth")
    except (OSError, ValueError):
        value = None
    try:
        return depths.resolve(value)
    except depths.DepthError as e:
        sys.exit(f"depthcheck: {map_dir}/topo.config.json: {e}")


def code_file_count(checkout, skip=()):
    """The code files in a checkout, as init.py counts them to size a map: files in a language it
    recognises, outside vendored folders and the prefixes in skip, CSS left out."""
    import init
    n = 0
    for d, dirs, fs in os.walk(checkout):
        here = parts_of(checkout, d)
        dirs[:] = [x for x in dirs if not vendored(here + [x]) and not skipped("/".join(here + [x]) + "/", skip)]
        n += sum(1 for f in fs if "." in f and init.LANGS.get(f.rsplit(".", 1)[-1].lower()) not in (None, *init.NOT_CODE)
                 and not skipped("/".join(here + [f]), skip))
    return n


def sized_areas(checkout, level, defs_total, skip=()):
    """The most mapping areas the depth suggests for this checkout (the top of init.py's suggestion)."""
    import init
    suggested = init.agents_at(as_level(level), code_file_count(checkout, skip), defs_total)
    return max(int(x) for x in re.findall(r"\d+", suggested))


def floor_areas(areas, sized):
    """How many areas the floors are set for: the areas the map is split into, but never more than its
    depth suggests, so splitting a map into more, smaller areas (to finish sooner) asks no more of it."""
    return max(1, min(areas, sized))


def full_depth(total, areas, level=DEFAULT_LEVEL):
    """Whether the map as a whole must box most of every public definition: by the depth's
    every_definition, where when_it_fits means they fit in half the boxes the map's areas hold."""
    rule = as_level(level)["every_definition"]
    return rule == "always" or (rule == "when_it_fits" and total <= areas * BOXES_PER_AREA // 2)


def area_owners(map_dir):
    """[(area, [owned path prefixes], [excluded prefixes])] for the code areas in areas.json; one area
    owning everything when there is no areas file."""
    try:
        areas = json.load(open(os.path.join(map_dir, "areas.json"), encoding="utf-8"))["areas"]
    except (OSError, ValueError, KeyError):
        return [("(map)", [""], [])]
    return [(name, a.get("own", []), a.get("exclude", [])) for name, a in areas.items()
            if a.get("kind", "code") == "code"]


def owned(path, own, exclude):
    return any(path == o or path.startswith(o) for o in own) and not any(path.startswith(x) for x in exclude)


def symbols_needed(defs, level=DEFAULT_LEVEL, share=1.0):
    """The symbol boxes an area needs at a depth: its share of the area's public definitions, counting
    at most its cap of them (standard: 65%, at most 75; deep: 65% of all; overview: none). `share` is
    floor_areas / areas: a map split into more areas than its depth suggests has its cap divided among
    them, so the whole map's floor stays the same."""
    rule = as_level(level)
    counted = defs if rule["cap"] is None else min(defs, math.ceil(rule["cap"] * share))
    return math.ceil(rule["symbols"] * counted)


def excerpts_per_area(level=DEFAULT_LEVEL, share=1.0):
    """The excerpts one area's brief asks for: the depth's number, divided as the cap is (at least 2)."""
    n = as_level(level)["excerpts"]
    return max(2, math.ceil(n * share)) if n else 0


def check(map_dir, checkout, level=None):
    level = as_level(level) if level else map_level(map_dir)
    with open(os.path.join(map_dir, "topo-data.json"), encoding="utf-8") as f:
        data = json.load(f)
    ids = [n["id"] for n in data["nodes"]]
    have = boxed(ids)
    skip = map_vendored(map_dir)
    defs = public_defs(checkout, skip)
    left_out = sum(len(v) for v in public_defs(checkout).values()) - sum(len(v) for v in defs.values()) if skip else 0
    # a file that defines one or two public names (a component per file, say) is mapped at symbol level
    # by its own file box
    file_boxes = {i[2:] for i in ids if i.startswith("f:") and "#" not in i}
    small = {p for p, names in defs.items() if len(names) <= SMALL_FILE and p in file_boxes}
    missing = {p: [n for n in names if not has_box(n, have.get(p, set()))] for p, names in defs.items()
               if p not in small}
    missing = {p: m for p, m in missing.items() if m}
    total = sum(len(v) for v in defs.values())
    split = code_areas(map_dir)
    areas = floor_areas(split, sized_areas(checkout, level, total, skip))
    share = areas / split
    ends = set()
    for e in data["edges"]:
        ends.add(e.get("from") or e.get("source"))
        ends.add(e.get("to") or e.get("target"))
    symbols = [i for i in ids if i.startswith("f:") and "#" in i]
    # the file boxes standing in for symbol boxes: a small file's own box, when it has no symbol box inside
    standins = sorted("f:" + p for p in small if p not in have)
    per_area = []
    for name, own, exclude in area_owners(map_dir):
        d = sum(len(v) for p, v in defs.items() if owned(p, own, exclude))
        stand = sum(1 for i in standins if owned(i[2:], own, exclude))
        got = sum(1 for i in symbols if owned(i[2:].split("#", 1)[0], own, exclude)) + stand
        per_area.append((name, got, symbols_needed(d, level, share), d, stand))
    unlined = [n["id"] for n in data["nodes"] if n["id"].startswith("f:") and "#" in n["id"]
               and not re.search(r":\d+", (n.get("paths") or [""])[0])]
    # at overview a map may stop at files, so its file boxes count toward the connection floor too
    # an overview may stop at files, so there the file boxes are what must be connected
    by_file = level["connect"] == "files"
    measured = [i for i in ids if i.startswith("f:") and "#" not in i] if by_file else symbols + standins
    if by_file:
        # a file box counts as connected when it, or a box inside it, has a connection
        kids = {}
        for nd in data["nodes"]:
            kids.setdefault(nd.get("parent"), []).append(nd["id"])
        def reaches(i, seen=()):
            return i in ends or any(reaches(k, seen + (i,)) for k in kids.get(i, []) if k not in seen)
        symbol_ends = {e.split("#", 1)[0] for e in ends if e and e.startswith("f:") and "#" in e}
        ends |= {i for i in measured if i in symbol_ends or reaches(i)}   # f:<path> owns f:<path>#<symbol>
    return {"level": level, "per_area": per_area, "unlined": unlined,
            "covered": total - sum(len(v) for v in missing.values()), "total": total, "vendored": (skip, left_out),
            "full": full_depth(total, areas, level), "missing": missing,
            "symbols": len(symbols), "standins": 0 if by_file else len(standins), "measured": len(measured), "lone": [s for s in measured if s not in ends],
            "excerpts": sum(1 for n in data["nodes"] if n.get("code")),
            "excerpts_needed": min(level["excerpts"] * areas, len(symbols))}


def report(map_dir, checkout, limit=20):
    """Print the report; return (passed, the check's numbers)."""
    c = check(map_dir, checkout)
    ok = True
    lv = c["level"]
    print(f"depth: {lv['name']} ({depths.floors(lv)})")
    if c["total"]:
        share = c["covered"] / c["total"]
        print(f"public definitions with a box: {c['covered']}/{c['total']} ({share:.0%}); "
              + (f"at least {lv['symbols']:.0%} must have one"
                 + (" (the map can hold them all)" if lv["every_definition"] == "when_it_fits" else "")
                 if c["full"] else "map the ones that carry the logic" if lv["symbols"]
                 else "this depth boxes the entry points and the main mechanisms only"))
        skip, left_out = c["vendored"]
        if skip:
            print(f"  left out: {left_out} in the {len(skip)} vendored "
                  f"{'prefix' if len(skip) == 1 else 'prefixes'} topo.config.json names ({', '.join(skip)})")
        for path, names in sorted(c["missing"].items(), key=lambda kv: -len(kv[1]))[:limit]:
            print(f"  {path}: {', '.join(names[:10])}{' ...' if len(names) > 10 else ''}")
        ok = not c["full"] or share >= lv["symbols"]
    else:
        print("public definitions: none found in a language this check reads")
    for name, got, need, d, stand in c["per_area"]:
        if d and need:
            split = f"{got - stand} symbol boxes and {stand} file {'box' if stand == 1 else 'boxes'} of files with one or two public names; " if stand else ""
            print(f"symbol boxes in {name}: {got} ({split}at least {need}, for {d} public definitions)")
            ok = ok and got >= need
    if c["unlined"]:
        print(f"symbol boxes that cite no line: {len(c['unlined'])} (every one must, as path:line)")
        for s in c["unlined"][:limit]:
            print(f"  no line: {s}")
        ok = False
    if c["measured"]:
        connected = 1 - len(c["lone"]) / c["measured"]
        what = ("file boxes (or a box inside them)" if lv["connect"] == "files" else
                "symbol boxes and the file boxes standing in for them" if c["standins"] else "symbol boxes")
        print(f"{what} with a connection: {c['measured'] - len(c['lone'])}/{c['measured']} ({connected:.0%}; "
              f"at least {CONNECTED_FLOOR:.0%})")
        for s in c["lone"][:limit]:
            print(f"  no connection: {s}")
        ok = ok and connected >= CONNECTED_FLOOR
    print(f"code excerpts: {c['excerpts']} (at least {c['excerpts_needed']})")
    ok = ok and c["excerpts"] >= c["excerpts_needed"]
    return ok, c


def main():
    ap = argparse.ArgumentParser(usage=__doc__.replace("%", "%%"))
    ap.add_argument("map_dir")
    ap.add_argument("--repo", help="the checkout (default MAP_DIR/checkout)")
    ap.add_argument("--limit", type=int, default=20)
    a = ap.parse_args()
    repo = a.repo or os.path.join(a.map_dir, "checkout")
    if not os.path.isdir(repo):
        sys.exit(f"depthcheck: no checkout at {repo}; pass --repo")
    ok, _ = report(a.map_dir, repo, a.limit)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
