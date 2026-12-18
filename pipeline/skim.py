"""Skim a Python, Go, TypeScript or JavaScript source tree into Topo boxes: folders as groups, each module
with what its docstring (or leading doc comment) says, its documented public classes and functions, and
the imports between modules.

usage: python3 -I pipeline/skim.py ROOT DIR [DIR ...] --prefix P --parent ID --id-prefix S --out slice.json

A skim is not a mapping run. It reads what the code says about itself (docstrings, signatures,
imports), not how it works, so maps label a skimmed application as such. Use it to give a system
real structure until it is mapped with the map skill.

TypeScript and JavaScript (.ts, .tsx, .js, .jsx, .mjs, .cjs): a module's doc comment is its first
comment that isn't a license or a directive for a tool (eslint, @ts-, prettier), unless it sits right on
top of a declaration (then it documents that) and has no @file, @fileoverview, @module or
@packageDocumentation tag. A folder's comes from its index file.
Its symbols are the exported functions, classes and arrow functions with a /** */ comment of their own.
Imports between modules are followed for relative paths ('./x', '../x/index.js'), not for packages or
tsconfig path aliases. Declaration files (.d.ts), tests, mocks and node_modules are left out.
"""
import argparse
import ast
import bisect
import glob
import json
import os
import re

MAX_SYMBOLS = 15
SCRIPT_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
SKIP_DIRS = {"__pycache__", "tests", "node_modules", "__tests__", "__mocks__"}
SCRIPT_TEST = re.compile(r"\.(test|spec|stories)\.\w+$|\.d\.[cm]?ts$|\.min\.js$")
# comments, blanked when imports are read; strings are matched only so that a // inside one stays.
# An unclosed comment or string runs to the end of its line or the file, as a compiler reads it, so
# no input makes these scans quadratic.
COMMENT_OR_STRING = re.compile(r'//[^\n]*|/\*.*?(?:\*/|\Z)|"(?:\\.|[^"\\\n])*"?|\'(?:\\.|[^\'\\\n])*\'?|`(?:\\.|[^`\\])*`?', re.S)
LEADING = re.compile(r'\s*(?:#![^\n]*\n)?(?:\s*(?:"use [a-z]+"|\'use [a-z]+\');?)*')
DIRECTIVE = re.compile(r"^/[/*]+!?\s*(?:eslint|@ts-|prettier|istanbul|c8\b|jshint|global\b|tslint|biome-|#region|"
                       r"<reference|@jsx|@flow|webpack)", re.I)   # comments for tools, not readers
DECORATOR_NAME = re.compile(r"[\w.]")
MODULE_TAG = re.compile(r"@(?:file|fileoverview|overview|module|packageDocumentation)\b")
SCRIPT_EXPORT = re.compile(
    r"^export\s+(?:default\s+)?(?:declare\s+)?(?:async\s+)?"
    r"(?:(?P<fn>function)\b\*?\s*(?P<fname>[A-Za-z_$][\w$]*)"
    r"|(?:abstract\s+)?(?P<cls>class)\s+(?P<cname>[A-Za-z_$][\w$]*)"
    r"|(?:const|let|var)\s+(?P<aname>[A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=\s*(?:async\b|function\b|\(|[A-Za-z_$][\w$]*\s*=>))",
    re.M)
# A statement's search for its `from` stops where the next import or export could start a match, so a file
# of export statements with no quotes or semicolons is read once, not once from each of them.
SCRIPT_IMPORT = re.compile(
    r"""(?:^|[;\s])(?:import|export)\b(?:(?!\s(?:import|export)\b)[^'"`;])*?\bfrom\s*(['"])(?P<a>[^'"\n]+)\1"""
    r"""|(?:^|[;\s])import\s*(['"])(?P<b>[^'"\n]+)\3"""
    r"""|\b(?:require|import)\s*\(\s*(['"])(?P<c>[^'"\n]+)\5\s*\)""", re.M)


def line_index(text):
    """A function from an offset in text to (its 1-based line, the offset its line starts at). It searches
    the newline offsets, so no reader counts from the top of a file for each match."""
    breaks = [m.start() for m in re.finditer("\n", text)]

    def at(pos):
        i = bisect.bisect_left(breaks, pos)
        return i + 1, (breaks[i - 1] + 1 if i else 0)
    return at


def sentence(text, limit):
    """The first sentence of a docstring, at most `limit` characters, cut at a word."""
    first = re.split(r"(?<=[.!?])\s|\n\s*\n", " ".join((text or "").strip().split("\n\n")[0].split()), maxsplit=1)[0]
    first = first.strip().rstrip(":")
    if len(first) <= limit:
        return first
    return first[:limit - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def paragraph(text, limit):
    para = " ".join((text or "").strip().split("\n\n")[0].split())
    return para if len(para) <= limit else para[:limit - 1].rsplit(" ", 1)[0] + "…"


def role_name(doc, stem):
    """A role name of at most 48 characters: the docstring's first sentence, or the part of it before a
    colon or dash ("Agent caller" from "Agent caller: orchestrates..."), else the file name in words."""
    first = sentence(doc, 200).rstrip(".")
    heads = [first.split(sep)[0] for sep in (" — ", ": ", " - ") if sep in first]
    for cand in heads + [first] + [first.split(sep)[0] for sep in (" (", ", ")]:
        cand = cand.strip().rstrip(".").strip("`")
        if 3 <= len(cand) <= 48:
            return cand[0].upper() + cand[1:]
    return stem.replace("_", " ").capitalize()


def signature(node):
    try:
        args = ast.unparse(node.args)
    except Exception:  # noqa: BLE001 - an odd signature is no reason to drop the box
        args = "..."
    if isinstance(node, ast.ClassDef):
        bases = ", ".join(ast.unparse(b) for b in node.bases)
        return f"class {node.name}({bases})" if bases else f"class {node.name}"
    ret = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    return f"{'async ' if isinstance(node, ast.AsyncFunctionDef) else ''}def {node.name}({args}){ret}"


def comment_text(block):
    """The words of a comment: a /** */ block's lines without their stars, up to its first tag (whose
    @file, @fileoverview or @description text is kept), or a run of // lines."""
    if block.startswith("//"):
        return "\n".join(re.sub(r"^\s*//+ ?", "", x) for x in block.splitlines()).strip()
    out = []
    for line in block[2:-2].lstrip("*!").splitlines():
        line = re.sub(r"^\s*\*+ ?", "", line).rstrip()
        tag = re.match(r"@(\w+)\s*(.*)", line.strip())
        if tag and tag.group(1) in ("file", "fileoverview", "overview", "description"):
            line = tag.group(2)
        elif tag and tag.group(1) in ("module", "packageDocumentation"):
            continue
        elif tag:
            break
        out.append(line)
    return "\n".join(out).strip()


def script_doc(text):
    """A TypeScript or JavaScript module's doc comment: its first leading comment that isn't a license
    and doesn't document the declaration right below it."""
    i = LEADING.match(text).end()
    while True:
        m = re.compile(r"\s*(/\*.*?\*/|(?://[^\n]*(?:\n[ \t]*//[^\n]*)*))", re.S).match(text, i)
        if not m:
            return ""
        block, i = m.group(1), m.end()
        rest = text[i:]
        if block.startswith("/*!") or re.search(r"copyright|license|spdx", block, re.I) or DIRECTIVE.match(block):
            continue
        if MODULE_TAG.search(block):
            return comment_text(block)
        declares = re.match(r"[ \t]*\n?[ \t]*(?:@|export\b|function\b|class\b|const\b|let\b|var\b|async\b|abstract\b)", rest)
        return "" if declares else comment_text(block)


def symbol_doc(text, start):
    """The /** */ comment right above a declaration (decorators may come between), or "". It reads back
    from the declaration only as far as it needs, so a file of many exports is read once."""
    end = space_back(text, start)
    while (at := decorator_back(text, end)) is not None:
        end = space_back(text, at)
    if end < 2 or not text.startswith("*/", end - 2):
        return ""
    begin = text.rfind("/*", 0, end)
    return comment_text(text[begin:end]) if begin >= 0 and text.startswith("/**", begin) else ""


def space_back(text, i):
    """The offset after the last character before i that isn't whitespace."""
    while i and text[i - 1].isspace():
        i -= 1
    return i


def decorator_back(text, end):
    """Where a decorator ending at `end` starts (@name, or @name(arguments) with no parentheses inside
    them), or None."""
    i = end
    if i and text[i - 1] == ")":
        i -= 2
        while i >= 0 and text[i] not in "()":
            i -= 1
        if i < 0 or text[i] != "(":
            return None
    k = i
    while k and DECORATOR_NAME.match(text[k - 1]):
        k -= 1
    return k - 1 if k < i and k and text[k - 1] == "@" else None


def script_signature(text, start):
    """A declaration's header: up to its body's { (or an arrow's =>), on one line, without export."""
    depth, i = 0, start
    while i < len(text) and i < start + 2000:
        c = text[i]
        if c in "(<[":
            depth += 1
        elif c in ")]" or (c == ">" and text[i - 1] != "="):
            depth -= 1
        elif depth <= 0 and (c in "{;" or text.startswith("=>", i)):
            end = i + 2 if text.startswith("=>", i) else i
            break
        i += 1
    else:
        end = i
    head = " ".join(text[start:end].split())
    return re.sub(r"^export\s+(?:default\s+)?(?:declare\s+)?", "", head)


def script_module(path, files):
    """(doc, [(name, kind, summary, signature, line)], [(line, imported file)]) for a TypeScript or
    JavaScript file; imports only to files in `files`."""
    files = {os.path.normpath(f): f for f in files}   # normpath gives backslashes on Windows: compare like with like
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    at = line_index(text)
    symbols = []
    for m in SCRIPT_EXPORT.finditer(text):
        name = m.group("fname") or m.group("cname") or m.group("aname")
        doc = symbol_doc(text, m.start())
        if not doc or name.startswith("_"):
            continue
        symbols.append((name, "class" if m.group("cls") else "function", sentence(doc, 200),
                        script_signature(text, m.start()), at(m.start())[0]))
    code = COMMENT_OR_STRING.sub(lambda m: m.group(0) if m.group(0)[0] in "\"'`" else re.sub(r"[^\n]", " ", m.group(0)), text)
    imports = []
    for m in SCRIPT_IMPORT.finditer(code):
        spec = m.group("a") or m.group("b") or m.group("c")
        if not spec.startswith("."):
            continue
        base = os.path.normpath(os.path.join(os.path.dirname(path), spec))
        stem = re.sub(r"\.[cm]?jsx?$", "", base)   # TypeScript's ESM imports name the .js it compiles to
        cands = [base] + [stem + e for e in SCRIPT_EXTS] + [os.path.join(base, "index" + e) for e in SCRIPT_EXTS]
        hit = next((files[c] for c in map(os.path.normpath, cands) if c in files), None)
        if hit and hit != path:
            line = at(m.start(next(g for g in ("a", "b", "c") if m.group(g))))[0]
            imports.append((line, hit))
    return script_doc(text), symbols, imports


# An unclosed comment or string runs to the end of its line or the file, as a compiler reads it, so
# no input makes these scans quadratic.
GO_TOKEN = re.compile(r'//[^\n]*|/\*.*?(?:\*/|\Z)|`[^`]*`?'
                      r'|"(?:\\.|[^"\\\n])*"?|\'(?:\\.|[^\'\\\n])*\'?', re.S)
GO_DECL = re.compile(r"^(package|type|func)\s+(?:\(([^()]*)\)\s*)?(\w+)", re.M)


def go_file(path):
    """Read top-level declarations and literal imports. Keep newlines inside comments and raw strings."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    docs, literals = {}, {}
    at = line_index(text)
    indent = {}   # line start -> where the line's code starts, worked out once a line

    def mask(m):
        token = m[0]
        begin = at(m.start())[1] if token.startswith("/") else 0
        if token.startswith("/") and begin not in indent:
            indent[begin] = re.compile(r"[^\S\n]*").match(text, begin).end()
        if token.startswith("/") and indent[begin] == m.start():
            doc = comment_text(token)
            if token.startswith("//go:") or token.startswith("//line "):
                doc = ""
            docs[m.end()] = (begin, doc)
        elif token[0] in ('"', '`') and len(token) > 1 and token[-1] == token[0]:
            literals[m.start()] = token[1:-1]
        return re.sub(r"[^\n]", " ", token)

    code = GO_TOKEN.sub(mask, text)
    package, symbols, imports = "", [], []
    depth = offset = 0
    grouped = False
    for line, raw in enumerate(code.splitlines(keepends=True), 1):
        start = offset
        offset += len(raw)
        inside = depth
        depth += raw.count("{") - raw.count("}")
        if inside:
            continue
        header = raw.strip()
        if re.fullmatch(r"type\s*\(", header):
            grouped = True
            continue
        if grouped and header.startswith(")"):
            grouped = False
            continue
        m = GO_DECL.match("type " + header if grouped else header)
        if not m:
            continue
        pos, lines = start, []
        while pos and pos - 1 in docs:
            pos, words = docs[pos - 1]
            lines.append(words)
        doc = "\n".join(reversed(lines)).strip()
        kind, receiver, name = m.groups()
        if kind == "package":
            package = doc
        elif doc and name[0].isupper():
            if receiver:
                parts = receiver.split("[")[0].split()
                if not parts:
                    continue
                name = parts[-1].lstrip("*") + "." + name
            if kind == "type":
                sig = ("type " if grouped else "") + header.split("{")[0].rstrip()
            else:
                sig = script_signature(code, start)
            symbols.append((name, "class" if kind == "type" else "function", sentence(doc, 200), sig, line))
    starts = list(literals)   # in order: the masking pass met them left to right
    for m in re.finditer(r"^import\b[ \t]*(?:\([^)]*\)|[^\n]*)", code, re.M):
        i = bisect.bisect_right(starts, m.start())
        while i < len(starts) and starts[i] < m.end():
            imports.append((at(starts[i])[0], literals[starts[i]]))
            i += 1
    return package, symbols, imports


def go_packages(root, paths):
    """Resolve imports within the nearest go.mod. Cite the package doc file or the first file by path."""
    files, owners, targets, modules = {}, {}, {}, {}

    def module(folder):
        if folder not in modules:
            manifest = os.path.join(root, folder, "go.mod")
            if os.path.isfile(manifest):
                with open(manifest, encoding="utf-8", errors="replace") as fh:
                    m = re.search(r'^\s*module\s+"?([^"\s]+)', fh.read(), re.M)
                modules[folder] = (folder, m[1]) if m else None
            else:
                modules[folder] = module(os.path.dirname(folder)) if folder else None
        return modules[folder]

    for path in paths:
        if not path.endswith(".go"):
            continue
        files[path] = go_file(path)
        folder = os.path.dirname(os.path.relpath(path, root))
        owner = owners[path] = module(folder)
        if owner:
            base, name = owner
            suffix = os.path.relpath(folder or ".", base or ".").replace(os.sep, "/")
            key = (owner, name if suffix == "." else name + "/" + suffix)
            if key not in targets or (files[path][0] and not files[targets[key]][0]):
                targets[key] = path
    for path, (doc, symbols, imports) in files.items():
        resolved = []
        for line, spec in imports:
            target = targets.get((owners[path], spec))
            if target and os.path.dirname(target) != os.path.dirname(path):
                resolved.append((line, target))
        files[path] = doc, symbols, resolved
    return files


def code_files(root, top):
    """The Python, Go, TypeScript and JavaScript files under root/top, in path order, without tests."""
    out = []
    for d, dirs, fs in os.walk(os.path.join(root, top)):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS and not x.startswith(".")]
        for f in fs:
            if f.endswith(".py") and not f.startswith("test_") and f != "__init__.py":
                out.append(os.path.join(d, f))
            elif f.endswith(".go") and not f.endswith("_test.go") and "vendor" not in os.path.relpath(d, root).split(os.sep):
                out.append(os.path.join(d, f))
            elif f.endswith(SCRIPT_EXTS) and not SCRIPT_TEST.search(f):
                out.append(os.path.join(d, f))
    return sorted(out)


def skim(root, dirs, *, prefix, parent, id_prefix, repo_key=None, extras=()):
    """(nodes, edges) for the source files under `dirs` (relative to `root`), cited as prefix + path.

    `extras` are (glob, kind, group name) for non-Python files worth a box each (workflows, configs).
    """
    nodes, edges, groups, modules = [], [], {}, {}

    def group_for(rel_dir, top):
        if not rel_dir:
            return parent
        if rel_dir in groups:
            return groups[rel_dir]
        up = os.path.dirname(rel_dir)
        par = group_for(up, top) if rel_dir != top and up else parent
        gid = f"{id_prefix}." + re.sub(r"[^a-z0-9]+", "-", rel_dir.lower()).strip("-")
        init = os.path.join(root, rel_dir, "__init__.py")
        index = next((os.path.join(root, rel_dir, "index" + e) for e in SCRIPT_EXTS
                      if os.path.exists(os.path.join(root, rel_dir, "index" + e))), None)
        doc = ""
        if os.path.exists(init):
            try:
                with open(init, encoding="utf-8") as fh:
                    doc = ast.get_docstring(ast.parse(fh.read())) or ""
            except SyntaxError:
                doc = ""
        elif index:
            with open(index, encoding="utf-8", errors="replace") as fh:
                doc = script_doc(fh.read())
        python_here = any(f.endswith(".py") for _, _, fs in os.walk(os.path.join(root, rel_dir)) for f in fs)
        word = "package" if python_here else "folder"
        node = {"id": gid, "parent": par, "name": os.path.basename(rel_dir)[:48], "kind": "group",
                "summary": sentence(doc, 200) or f"The {os.path.basename(rel_dir)} {word}.", "paths": [prefix + rel_dir + "/"]}
        if doc:
            node["detail"] = paragraph(doc, 1200)
        if repo_key and par == parent:
            node["repo_key"] = repo_key
        nodes.append(node)
        groups[rel_dir] = gid
        return gid

    scripts = {}   # path: (module id, [(line, imported path)])
    trees = [(top, code_files(root, top)) for top in dirs]
    go = go_packages(root, sorted({p for _, paths in trees for p in paths}))
    for top, paths in trees:
        for path in paths:
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            base = os.path.basename(rel)
            if path in go or path.endswith(SCRIPT_EXTS):
                doc, symbols, imports = (go[path] if path in go else script_module(path, set(paths)))
                gid = group_for(os.path.dirname(rel), top)
                mid = f"f:{prefix}{rel}"
                stem = os.path.splitext(base)[0]
                mod = {"id": mid, "parent": gid, "name": role_name(doc, stem), "kind": "module",
                       "summary": sentence(doc, 200) or f"{base} (no doc comment).", "paths": [prefix + rel]}
                if doc and len(paragraph(doc, 1200)) > len(mod["summary"]) + 20:
                    mod["detail"] = paragraph(doc, 1200)
                nodes.append(mod)
                for name, kind, summary, sig, line in symbols[:MAX_SYMBOLS]:
                    nodes.append({"id": f"{mid}#{name}", "parent": mid, "name": (name if kind == "class" else name + "()")[:48],
                                  "kind": kind, "summary": summary, "signature": sig[:400], "paths": [f"{prefix}{rel}:{line}"]})
                scripts[path] = (mid, imports)
                continue
            try:
                with open(path, encoding="utf-8") as fh:
                    tree = ast.parse(fh.read())
            except SyntaxError:
                continue
            doc = ast.get_docstring(tree) or ""
            gid = group_for(os.path.dirname(rel), top)
            mid = f"f:{prefix}{rel}"
            mod = {"id": mid, "parent": gid, "name": role_name(doc, base[:-3]), "kind": "module",
                   "summary": sentence(doc, 200) or f"{base} (no module docstring).", "paths": [prefix + rel]}
            if doc and len(paragraph(doc, 1200)) > len(mod["summary"]) + 20:
                mod["detail"] = paragraph(doc, 1200)
            nodes.append(mod)
            dotted = rel[:-3].replace(os.sep, ".")
            modules[dotted] = mid
            count = 0
            for item in tree.body:
                if count >= MAX_SYMBOLS:
                    break
                if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) or item.name.startswith("_"):
                    continue
                sdoc = ast.get_docstring(item)
                if not sdoc:
                    continue
                count += 1
                is_class = isinstance(item, ast.ClassDef)
                nodes.append({"id": f"{mid}#{item.name}", "parent": mid, "name": (item.name if is_class else item.name + "()")[:48],
                              "kind": "class" if is_class else "function", "summary": sentence(sdoc, 200),
                              "signature": signature(item)[:400], "paths": [f"{prefix}{rel}:{item.lineno}"]})
            mod["_imports"] = [(n.lineno, n) for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))]
            mod["_dotted"] = dotted

    seen = set()
    for mod in [n for n in nodes if "_imports" in n]:
        pkg = mod["_dotted"].rsplit(".", 1)[0]
        for lineno, imp in mod.pop("_imports"):
            targets = []
            if isinstance(imp, ast.ImportFrom):
                if imp.level:
                    base = pkg.split(".")
                    base = base[:len(base) - (imp.level - 1)] if imp.level > 1 else base
                    stem = ".".join(base + ([imp.module] if imp.module else []))
                else:
                    stem = imp.module or ""
                targets += [stem] + [f"{stem}.{a.name}" for a in imp.names]
            else:
                targets += [a.name for a in imp.names]
            for t in targets:
                for cand in (t, *[k for k in modules if k.endswith("." + t)]):
                    if cand in modules and modules[cand] != mod["id"] and (mod["id"], modules[cand]) not in seen:
                        seen.add((mod["id"], modules[cand]))
                        edges.append({"from": mod["id"], "to": modules[cand], "kind": "calls", "label": "imports",
                                      "evidence": f"{mod['paths'][0]}:{lineno}"})
                        break
        mod.pop("_dotted", None)
    for mid, imports in scripts.values():
        for line, target in imports:
            to = scripts.get(target, (None,))[0]
            if to and (mid, to) not in seen:
                seen.add((mid, to))
                edges.append({"from": mid, "to": to, "kind": "calls", "label": "imports",
                              "evidence": f"{mid[2:]}:{line}"})

    for pattern, kind, gname in extras:
        files = sorted(glob.glob(os.path.join(root, pattern)))
        if not files:
            continue
        gid = f"{id_prefix}." + re.sub(r"[^a-z0-9]+", "-", gname.lower()).strip("-")
        gnode = {"id": gid, "parent": parent, "name": gname[:48], "kind": "group",
                 "summary": f"{len(files)} {gname.lower()}.", "paths": [prefix + os.path.dirname(os.path.relpath(files[0], root)).replace(os.sep, "/") + "/"]}
        if repo_key:
            gnode["repo_key"] = repo_key
        nodes.append(gnode)
        for f in files:
            rel = os.path.relpath(f, root).replace(os.sep, "/")
            with open(f, encoding="utf-8", errors="replace") as fh:
                text = fh.read(4000)
            m = re.search(r"^(?:description|summary):\s*[\"']?(.+?)[\"']?\s*$", text, re.M)
            nodes.append({"id": f"f:{prefix}{rel}", "parent": gid, "name": os.path.splitext(os.path.basename(rel))[0][:48],
                          "kind": kind, "summary": sentence(m.group(1), 200) if m else f"{os.path.basename(rel)}.", "paths": [prefix + rel]})
    return nodes, edges


def main():
    ap = argparse.ArgumentParser(usage=__doc__)
    ap.add_argument("root")
    ap.add_argument("dirs", nargs="+")
    ap.add_argument("--prefix", default="")
    ap.add_argument("--parent", required=True)
    ap.add_argument("--id-prefix", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    nodes, edges = skim(os.path.expanduser(a.root), a.dirs, prefix=a.prefix, parent=a.parent, id_prefix=a.id_prefix)
    json.dump({"area": a.id_prefix, "nodes": nodes, "edges": edges}, open(a.out, "w", encoding="utf-8"), indent=1)
    print(f"skim: {len(nodes)} boxes, {len(edges)} imports")


if __name__ == "__main__":
    main()
