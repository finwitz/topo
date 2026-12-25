"""List a server's HTTP routes (method, full path, file:line) before mapping it.

usage: python3 -I pipeline/routes.py CHECKOUT FOLDER [--prefix PATH_PREFIX] [--out routes.json]

Hand the list to every mapping agent: the area that owns a route creates its endpoint box, and
every other area, or another application, that calls it uses the same `ep:<service> <METHOD> <path>`
id. It also makes the routes that callers use but no server declares stand out at merge.

Reads FastAPI (APIRouter prefixes, include_router prefixes, and @router.api_route), Flask (@app.route with methods),
Express-style JavaScript or TypeScript (literal .use prefixes for same-file routers and default
imports or CommonJS requires of local router modules; dynamic mounts are not followed), Go (net/http Handle and
HandleFunc with Go 1.22 "METHOD /path" patterns, gorilla/mux .Methods(...) on the same line, Gin/Echo
groups, and chi Route blocks and same-package Mount function calls (`r.Mount("/api", apiRouter())`;
qualified calls like `admin.NewRouter()`, method calls like `h.Routes()`, and router variables
are not followed); a Handle with no method on a path ending in / mounts another handler
and isn't a route, Go Group variables passed by name to a same-package function are
followed by argument position for simple single-line calls and signatures. Qualified calls,
nested argument expressions and multiline parameter lists are not followed. Empty method paths
register the group's own route. In addition,
Go test-helper packages, folders ending in "test", are skipped) and Django (path(), re_path() and
url() in urlpatterns, following include() prefixes from the URLconfs that no other one includes).
Spring in Java and Kotlin uses literal class and method mappings and cites the method name.
NestJS in TypeScript reads @Controller classes and their @Get, @Post, @Put, @Patch, @Delete and @All
methods, prefixed by app.setGlobalPrefix when the folder has exactly one such call.
Next.js paths come from App Router handler files and Pages Router API files, without rewrites or basePath.
Laravel's routes/web.php, routes/api.php (prefixed with /api) and app/Http/routes.php supply literal Route calls outside prefixed groups.
Paths come out as declared, with the router prefix; tests and vendor/ folders are skipped. Read the
result: a route registered dynamically will not appear.

A Django route points at the def or class of its view, else at its path() line. Its parameters come
out as {name} ({name:path} for a path converter), and as {} for a regex group without a name or a
segment that is still a pattern. Its method comes from the class's get(), post() and other handlers
or from require_GET, require_POST, require_http_methods([...]) or api_view([...]); a view that names
none is served for ANY method.
"""
import argparse
import ast
import bisect
import json
import os
import re

PY_DECO = re.compile(r'@(\w+)\.(get|post|put|patch|delete)\(\s*[rf]?["\']([^"\']*)["\']')
PY_ROUTE = re.compile(r'@(\w+)\.(?:route|api_route)\(\s*[rf]?["\']([^"\']*)["\'](?:[^)]*methods\s*=\s*\[([^\]]*)\])?', re.S)
PY_ROUTER = re.compile(r'(\w+)\s*=\s*(?:APIRouter|Blueprint)\(([^)]*)\)', re.S)
PY_PREFIX = re.compile(r'(?:prefix|url_prefix)\s*=\s*["\']([^"\']*)["\']')
PY_INCLUDE = re.compile(r'include_router\(\s*([\w.]+)(?:\s*,[^)]*?prefix\s*=\s*["\']([^"\']*)["\'])?')
JS_ROUTE = re.compile(r'\b([A-Za-z_$][\w$]*)\.(get|post|put|patch|delete)\(\s*([\x60"\'])(/[^\x60"\']*)\3')
JS_MOUNT_HEAD = re.compile(r'\b([A-Za-z_$][\w$]*)\.use\(\s*([\x60"\'])(/[^\x60"\'\n]*)\2')
JS_IDENT = re.compile(r'[A-Za-z_$][\w$]*')
JS_REGEX_PREV = set('(,[{:;=!?&|^~+-*%<>')
JS_REGEX_KEYWORDS = {"return", "typeof", "void", "delete", "in", "instanceof", "new", "case", "of", "throw", "yield", "await"}
JS_ROUTER = re.compile(r'\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:require\(\s*["\']express["\']\s*\)\.|\w+\.)?Router\([^)]*\)')
JS_IMPORT = re.compile(r'\bimport\s+([A-Za-z_$][\w$]*)\s+from\s+["\'](\.[^"\']+)["\']')
JS_REQUIRE = re.compile(r'\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*require\(\s*["\'](\.[^"\']+)["\']\s*\)')
JS_EXPORT = re.compile(r'\b(?:export\s+default|module\.exports\s*=)\s+([A-Za-z_$][\w$]*)\b')
GO_GROUP = re.compile(r'\b(\w+)\s*:?=\s*(\w+)\.Group\(\s*["`]([^"`]*)["`]')
GO_CHI_ROUTE = re.compile(r'\b(\w+)\.Route\(\s*["`]([^"`]*)["`]\s*,\s*func\(\s*(\w+)\b')
GO_CHI_MOUNT = re.compile(r'\b(\w+)\.Mount\(\s*["`]([^"`]*)["`]\s*,\s*([A-Za-z_]\w*)\b(?!\.)(?:\(\))?')
GO_CALL = re.compile(r'^\s*(\w+)\(([^()]*)\)')
GO_FUNC = re.compile(r'^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*\(')
GO_HANDLE = re.compile(r'\b\w+\.(HandleFunc|Handle)\(\s*["`]([^"`]+)["`]')
GO_WILDCARD = re.compile(r'\{(\w+)\.\.\.\}')
GO_MUX_METHODS = re.compile(r'\.Methods\(([^)]*)\)')
GO_MUX_METHOD = re.compile(r'"(\w+)"|\bhttp\.Method(\w+)')
GO_METHOD = re.compile(r'\b(\w+)\.(GET|POST|PUT|PATCH|DELETE|Get|Post|Put|Patch|Delete)\(\s*["`]([^"`]*)["`]')
SKIP_DIRS = {"node_modules", ".git", "__pycache__", "dist", "build", ".venv", "venv", "vendor"}
DJ_ROUTE_CALLS = {"path": False, "re_path": True, "url": True}  # the call's name -> its route is a regular expression
DJ_METHODS = ("get", "post", "put", "patch", "delete")
DJ_DECORATORS = {"require_GET": ["GET"], "require_safe": ["GET"], "require_POST": ["POST"]}
DJ_CONVERTER = re.compile(r"<(?:(\w+):)?(\w+)>")
DJ_GROUP = re.compile(r"\(\?P<(\w+)>(?:[^()]|\([^()]*\))*\)")
DJ_PLACEHOLDER = re.compile(r"\{\w*\}")
DJ_REGEX_SYNTAX = re.compile(r"[][*+?|(){}]|\\[^./-]")   # left once groups are placeholders: still a pattern


def is_test(path):
    path = path.replace(os.sep, "/")
    base = os.path.basename(path)
    return (
        "/tests/" in path
        or "/test/" in path
        or base.startswith("test_")
        or base.endswith("_test.go")
        or (base.endswith(".go") and os.path.basename(os.path.dirname(path)).endswith("test"))  # servertest, httptest
        or ".test." in base
        or ".spec." in base
    )


def _line_of(text):
    """A function from an offset in text to its 1-based line. It finds the line by binary search over
    the newline offsets, so a file with many routes is not re-counted from the top for each one."""
    breaks = [m.start() for m in re.finditer("\n", text)]
    return lambda pos: bisect.bisect_left(breaks, pos) + 1


def _join_path(prefix, path):
    joined = (prefix.rstrip("/") + "/" + path.lstrip("/")) if (prefix and path) else (prefix or path or "/")
    return joined if joined.startswith("/") else "/" + joined


def _collect_go_parts(text, rel):
    folder = rel.rpartition("/")[0]
    func_rows = {}
    mounts = []
    groups = {}
    origins = {}  # receiver name -> (folder, function, parameter position)
    route_stack = []  # [(brace_depth_after_open, inner_var, prefix)]
    depth = 0
    current_func = ""
    for lineno, line in enumerate(text.splitlines(), 1):
        code = line.split("//", 1)[0]
        if depth == 0:
            fm = GO_FUNC.match(code)
            if fm:
                current_func = fm.group(1)
                groups = {}
                origins = {}
                params, close, _ = code[fm.end():].partition(")")
                if close and "(" not in params:
                    for index, param in enumerate(params.split(",")):
                        parts = param.split()
                        if len(parts) >= 2:
                            origins[parts[0]] = (folder, current_func, index)
        rows = func_rows.setdefault((folder, current_func), [])
        gm = GO_GROUP.search(code)
        if gm:
            var, parent, prefix = gm.groups()
            groups[var] = _join_path(groups.get(parent, ""), prefix)
            if parent in origins:
                origins[var] = origins[parent]
            else:
                origins.pop(var, None)
        call = GO_CALL.match(code)
        if call:
            for index, arg in enumerate(call.group(2).split(",")):
                name = arg.strip()
                if name in groups:
                    src = origins.get(name, (folder, current_func))
                    mounts.append((src, (folder, call.group(1), index), groups[name]))
        rm = GO_CHI_ROUTE.search(code)
        if rm:
            parent, prefix, inner_var = rm.groups()
            base_prefix = next((p for _, v, p in reversed(route_stack) if v == parent), groups.get(parent, ""))
            route_stack.append((depth + code.count("{") - code.count("}"), inner_var, _join_path(base_prefix, prefix)))
        cm = GO_CHI_MOUNT.search(code)
        if cm:
            parent, prefix, target = cm.groups()
            base_prefix = next((p for _, v, p in reversed(route_stack) if v == parent), groups.get(parent, ""))
            mounts.append(((folder, current_func), (folder, target), _join_path(base_prefix, prefix)))
        handles = list(GO_HANDLE.finditer(code))
        for i, hm in enumerate(handles):
            raw = hm.group(2).strip()
            parts = raw.split(None, 1)
            if len(parts) == 2 and parts[0].upper() in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
                methods, path = [parts[0].upper()], parts[1]
            elif hm.group(1) == "Handle" and raw.endswith("/"):
                continue   # mux.Handle("/v1/", apiHandler) mounts another handler, whose own routes are read
            else:
                methods, path = ["GET"], raw
                # gorilla/mux: r.HandleFunc("/orders", h).Methods("POST", http.MethodPut), one row per method
                tail = code[hm.end():handles[i + 1].start() if i + 1 < len(handles) else len(code)]
                xm = GO_MUX_METHODS.search(tail)
                if xm:
                    named = [(a or b).upper() for a, b in GO_MUX_METHOD.findall(xm.group(1))]
                    methods = list(dict.fromkeys(named)) or methods
            if path.startswith("/"):
                # Go 1.22 patterns: {$} only anchors the end, {rest...} is one parameter
                path = GO_WILDCARD.sub(r"{\1}", path.replace("{$}", "")) or "/"
                rows.extend((method, path, f"{rel}:{lineno}") for method in methods)
        for mm in GO_METHOD.finditer(code):
            var, method, path = mm.groups()
            if path and not path.startswith("/"):
                continue
            prefix = next((p for _, v, p in reversed(route_stack) if v == var), groups.get(var, ""))
            key = origins.get(var, (folder, current_func))
            if not path and not prefix and var not in origins:
                continue
            target_rows = func_rows.setdefault(key, [])
            target_rows.append((method.upper(), _join_path(prefix, path) if prefix or path else "", f"{rel}:{lineno}"))
        depth += code.count("{") - code.count("}")
        while route_stack and depth < route_stack[-1][0]:
            route_stack.pop()
    return func_rows, mounts


def _resolve_go_mounts(func_rows, mounts):
    incoming = {}
    for src, dst, prefix in mounts:
        incoming.setdefault(dst, []).append((src, prefix))

    memo = {}

    def prefixes_for(key, visiting=frozenset()):
        if key in memo:
            return memo[key]
        # Parameters without a group argument inherit ordinary chi mounts.
        if len(key) == 3 and key not in incoming:
            return prefixes_for(key[:2], visiting)
        parents = incoming.get(key)
        if not parents:
            return [""]
        res = []
        for src, edge_prefix in parents:
            if src in visiting:
                continue
            for p in prefixes_for(src, visiting | {key}):
                joined = _join_path(p, edge_prefix)
                if joined not in res:
                    res.append(joined)
        if not res:
            res = [""]
        if not visiting:
            memo[key] = res
        return res

    rows = []
    for func_key, frows in func_rows.items():
        if len(func_key) == 3 and func_key not in incoming:
            frows = [row for row in frows if row[1]]
        for prefix in prefixes_for(func_key):
            rows.extend((m, _join_path(prefix, path), loc) for m, path, loc in frows)
    return rows


def _collect_go(text, rel):
    func_rows, mounts = _collect_go_parts(text, rel)
    return _resolve_go_mounts(func_rows, mounts)


def _call_name(node):
    fn = node.func if isinstance(node, ast.Call) else None
    return fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else None


def _django_route(route, regex):
    """'<int:pk>/' -> '{pk}/', '<path:rest>' -> '{rest:path}', '^(?P<slug>[-\\w]+)/$' -> '{slug}/', '^(\\d+)/$' -> '{}/',
    '^[a-z-]+/team/$' -> '{}/team/'."""
    if not regex:
        return DJ_CONVERTER.sub(lambda m: "{%s%s}" % (m.group(2), ":path" if m.group(1) == "path" else ""), route)
    route = re.sub(r"^\^|(?:\$|\\Z)$", "", route)
    route = DJ_GROUP.sub(lambda m: "{%s}" % m.group(1), route)
    return re.sub(r"\\([./-])", r"\1", _regex_segments(_unnamed_groups(route)))


def _regex_segments(route):
    """'[a-z-]+/[\\w.-]+/team/' -> '{}/{}/team/': a segment that is still a pattern once its groups are
    placeholders matches any one segment, so it becomes one. A / inside [...] doesn't end a segment."""
    segments, cur, i = [], [], 0
    while i < len(route):
        c = route[i]
        if c == "\\":
            cur.append(route[i:i + 2])
            i += 2
        elif c == "[":
            j = i + 2 if route.startswith("[^", i) else i + 1
            if route[j:j + 1] == "]":   # a ] first in a class is literal
                j += 1
            while j < len(route) and route[j] != "]":
                j += 2 if route[j] == "\\" else 1
            cur.append(route[i:j + 1])
            i = j + 1
        elif c == "/":
            segments.append("".join(cur))
            cur, i = [], i + 1
        else:
            cur.append(c)
            i += 1
    segments.append("".join(cur))
    return "/".join("{}" if DJ_REGEX_SYNTAX.search(DJ_PLACEHOLDER.sub("", s)) else s for s in segments)


def _unnamed_groups(route):
    """'legacy/(\\d+)/' -> 'legacy/{}/': each capturing group without a name, nested ones included, is one placeholder."""
    out, i = [], 0
    while i < len(route):
        c = route[i]
        if c == "\\":
            out.append(route[i:i + 2])
            i += 2
        elif c == "(" and not route.startswith("(?", i):
            depth, j = 0, i
            while j < len(route):
                if route[j] == "\\":
                    j += 1
                elif route[j] == "(":
                    depth += 1
                elif route[j] == ")":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            out.append("{}")
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


class _Django:
    """The Django URLconfs among a folder's Python files, read with ast: what each module binds at
    module level, the routes in its urlpatterns, and the def or class each view name leads to."""

    def __init__(self, checkout, files):
        self.checkout = checkout
        self.files = set(files)
        self.trees, self.scopes, self.index = {}, {}, {}
        for f in sorted(files):  # every dotted name a file can be imported by: polls.urls, mysite.polls.urls, ...
            parts = re.split(r"[\\/]", os.path.splitext(os.path.relpath(f, checkout))[0])
            if parts[-1] == "__init__":
                parts = parts[:-1]
            for i in range(len(parts)):
                self.index.setdefault(".".join(parts[i:]), []).append(f)

    def rel(self, f):
        return os.path.relpath(f, self.checkout).replace(os.sep, "/")

    def tree(self, f):
        if f not in self.trees:
            try:
                self.trees[f] = ast.parse(open(f, encoding="utf-8", errors="replace").read())
            except (SyntaxError, ValueError):
                self.trees[f] = ast.Module(body=[], type_ignores=[])
        return self.trees[f]

    def module(self, dotted, near, level=0):
        """The file of module `dotted` imported from file `near` (level > 0: a relative import), or None.
        Of several files with that name, the one nearest `near` wins."""
        if level:
            d = os.path.dirname(near)
            for _ in range(level - 1):
                d = os.path.dirname(d)
            p = os.path.join(d, *dotted.split(".")) if dotted else d
            return next((c for c in (p + ".py", os.path.join(p, "__init__.py")) if c in self.files), None)
        cands = self.index.get(dotted)
        return min(cands, key=lambda c: (-len(os.path.commonpath([c, near])), c)) if cands else None

    def statements(self, body):
        for s in body:
            yield s
            if isinstance(s, (ast.If, ast.Try, ast.With)):  # if settings.DEBUG: urlpatterns += [...]
                for part in (s.body, getattr(s, "orelse", []), getattr(s, "finalbody", []),
                             *(h.body for h in getattr(s, "handlers", []))):
                    yield from self.statements(part)

    def scope(self, f):
        """({name: binding}, {name: [list expressions]}) for what file f binds at module level."""
        if f in self.scopes:
            return self.scopes[f]
        names, lists = {}, {}
        for s in self.statements(self.tree(f).body):
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names[s.name] = ("def", s)
            elif isinstance(s, ast.Import):
                for a in s.names:
                    names[a.asname or a.name.split(".")[0]] = ("import", a.name if a.asname else a.name.split(".")[0])
            elif isinstance(s, ast.ImportFrom):
                for a in s.names:
                    names[a.asname or a.name] = ("from", s.level, s.module or "", a.name)
            elif isinstance(s, (ast.Assign, ast.AnnAssign)) and s.value is not None:
                for t in (s.targets if isinstance(s, ast.Assign) else [s.target]):
                    if isinstance(t, ast.Name):
                        names[t.id] = ("def", s)
                        grows = any(isinstance(n, ast.Name) and n.id == t.id for n in ast.walk(s.value))
                        lists[t.id] = (lists.get(t.id, []) if grows else []) + [s.value]
            elif isinstance(s, ast.AugAssign) and isinstance(s.target, ast.Name):
                lists.setdefault(s.target.id, []).append(s.value)
            elif isinstance(s, ast.Expr) and isinstance(s.value, ast.Call):
                fn = s.value.func  # urlpatterns.append(path(...)) and urlpatterns.extend([...])
                if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) and fn.attr in ("append", "extend"):
                    lists.setdefault(fn.value.id, []).extend(
                        [ast.List(elts=s.value.args)] if fn.attr == "append" else s.value.args)
        self.scopes[f] = (names, lists)
        return self.scopes[f]

    def resolve(self, f, expr, depth=0):
        """('module', file) or ('def', file, node) for an expression in file f, or None."""
        if depth > 8 or f is None:
            return None
        if isinstance(expr, ast.Call):
            fn = expr.func
            if isinstance(fn, ast.Attribute) and fn.attr == "as_view":  # OrderView.as_view()
                return self.resolve(f, fn.value, depth + 1)
            return self.resolve(f, expr.args[0], depth + 1) if expr.args else None  # csrf_exempt(view)
        if isinstance(expr, ast.Name):
            return self.lookup(f, expr.id, depth + 1)
        if isinstance(expr, ast.Attribute):
            base = self.resolve(f, expr.value, depth + 1)
            if base and base[0] == "module":
                return self.member(base[1], expr.attr, depth + 1)
        return None

    def member(self, f, name, depth):
        """`name` in module file f: what f binds by that name, else a submodule of its package."""
        found = self.lookup(f, name, depth)
        if found is None and os.path.basename(f) == "__init__.py":
            sub = self.module(name, f, 1)
            return ("module", sub) if sub else None
        return found

    def lookup(self, f, name, depth):
        b = self.scope(f)[0].get(name) if depth <= 8 else None
        if b is None:
            return None
        if b[0] == "def":
            return ("def", f, b[1])
        if b[0] == "import":
            m = self.module(b[1], f)
            return ("module", m) if m else None
        _, level, mod, attr = b
        sub = self.module(".".join(x for x in (mod, attr) if x), f, level)  # from . import views
        if sub:
            return ("module", sub)
        m = self.module(mod, f, level)
        return self.member(m, attr, depth + 1) if m else None

    def methods(self, target):
        if not target or target[0] != "def":
            return ["ANY"]
        node = target[2]
        if isinstance(node, ast.ClassDef):
            found = [n.name.upper() for n in node.body
                     if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in DJ_METHODS]
            return found or ["ANY"]
        for d in getattr(node, "decorator_list", []):
            name = d.id if isinstance(d, ast.Name) else d.attr if isinstance(d, ast.Attribute) else _call_name(d)
            if name in DJ_DECORATORS:
                return DJ_DECORATORS[name]
            if isinstance(d, ast.Call) and name in ("require_http_methods", "api_view"):
                if not d.args:
                    return ["GET"] if name == "api_view" else ["ANY"]  # Django REST framework's default
                if isinstance(d.args[0], (ast.List, ast.Tuple)):
                    named = [e.value.upper() for e in d.args[0].elts
                             if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                    return named or ["ANY"]
        return ["ANY"]

    def entries(self, f, expr, seen=()):
        """The route calls in a urlpatterns expression of file f."""
        if isinstance(expr, (ast.List, ast.Tuple)):
            for e in expr.elts:
                yield from self.entries(f, e, seen)
        elif isinstance(expr, ast.Starred):
            yield from self.entries(f, expr.value, seen)
        elif isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
            yield from self.entries(f, expr.left, seen)
            yield from self.entries(f, expr.right, seen)
        elif isinstance(expr, ast.Name) and expr.id not in seen:
            for e in self.scope(f)[1].get(expr.id, []):
                yield from self.entries(f, e, seen + (expr.id,))
        elif isinstance(expr, ast.Call) and _call_name(expr) in DJ_ROUTE_CALLS:
            yield expr

    def routes(self, f, exprs, prefix, stack, rows, included):
        """Add the routes of urlpatterns expressions in file f, under `prefix`, to rows."""
        for call in (c for e in exprs for c in self.entries(f, e)):
            kw = {k.arg: k.value for k in call.keywords}
            route = call.args[0] if call.args else kw.get("route", kw.get("regex"))
            if not (isinstance(route, ast.Constant) and isinstance(route.value, str)):
                continue
            full = prefix + _django_route(route.value, DJ_ROUTE_CALLS[_call_name(call)])
            view = call.args[1] if len(call.args) > 1 else kw.get("view")
            if isinstance(view, ast.Call) and _call_name(view) == "include":
                self.include(f, view, full, stack, rows, included)
            elif view is not None:
                target = self.resolve(f, view)
                vf, line = (target[1], target[2].lineno) if target and target[0] == "def" else (f, call.lineno)
                rows.extend((m, "/" + full.lstrip("/"), f"{self.rel(vf)}:{line}") for m in self.methods(target))

    def include(self, f, call, prefix, stack, rows, included):
        arg = call.args[0] if call.args else None
        if isinstance(arg, ast.Tuple) and arg.elts:  # include(('polls.urls', 'polls'), namespace='polls')
            arg = arg.elts[0]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            target = self.module(arg.value, f)
        elif isinstance(arg, (ast.List, ast.BinOp)) or (isinstance(arg, ast.Name) and arg.id in self.scope(f)[1]):
            return self.routes(f, [arg], prefix, stack, rows, included)  # include([path(...), ...])
        else:
            found = self.resolve(f, arg) if arg is not None else None
            target = found[1] if found and found[0] == "module" else None
        if target and target not in stack:
            included.add(target)
            self.routes(target, self.scope(target)[1].get("urlpatterns", []), prefix, stack + (target,), rows, included)


def _collect_django(checkout, files):
    """Routes of the Django URLconfs that no other URLconf includes, with their includes' prefixes."""
    dj = _Django(checkout, files)
    confs = [f for f in sorted(files)
             if "urlpatterns" in open(f, encoding="utf-8", errors="replace").read() and dj.scope(f)[1].get("urlpatterns")]
    included, found = set(), {}
    for f in confs:
        found[f] = []
        dj.routes(f, dj.scope(f)[1]["urlpatterns"], "", (f,), found[f], included)
    return [r for f in confs if f not in included for r in found[f]]


def walk(root, exts):
    """Source files under root. Linked files are skipped, as one can point outside the repository;
    os.walk does not enter linked folders."""
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
        for f in files:
            p = os.path.join(d, f)
            if f.endswith(exts) and not os.path.islink(p) and not is_test(p):
                yield p


def _js_skip_string(text, i):
    """Advance past a JS string or template literal starting at i."""
    quote = text[i]
    n = len(text)
    i += 1
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == quote:
            return i + 1
        if quote != "`" and c in "\r\n":
            return i
        i += 1
    return n


def _js_skip_regex(text, i):
    """Advance past a JS regex literal starting at '/', stopping at newline or EOF."""
    n = len(text)
    i += 1
    in_class = False
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c in "\r\n":
            return i
        if c == "[":
            in_class = True
        elif c == "]":
            in_class = False
        elif c == "/" and not in_class:
            return i + 1
        i += 1
    return n


def _js_advance(text, i, prev_kind):
    """Advance one JS token at i, skipping strings and regex literals (when prev_kind == 'punct').

    Returns (next_index, new_prev_kind, unclosed).
    """
    n = len(text)
    c = text[i]
    if c in "'\"`":
        end = _js_skip_string(text, i)
        unclosed = end >= n and (c == "`" or (n > 0 and text[-1] != c))
        return end, "value", unclosed
    if c == "/":
        if prev_kind == "punct":
            return _js_skip_regex(text, i), "value", False
        return i + 1, "punct", False
    if c.isalpha() or c in "_$":
        j = i + 1
        while j < n and (text[j].isalnum() or text[j] in "_$"):
            j += 1
        word = text[i:j]
        return j, ("punct" if word in JS_REGEX_KEYWORDS else "value"), False
    if c.isdigit():
        j = i + 1
        while j < n and (text[j].isalnum() or text[j] in "._"):
            j += 1
        return j, "value", False
    return i + 1, ("punct" if c in JS_REGEX_PREV else "value"), False


def _js_mounts(text):
    """Yield (parent, prefix, router_name) for Express-style .use('/prefix', ..., router) calls.

    Scans arguments with balanced (), [], {} while skipping comments, strings, template literals,
    and regex literals. Keeps total work linear even on unclosed calls, strings, or comments.
    """
    if ".use(" not in text:
        return
    n = len(text)
    pos = 0
    prev_kind = "punct"
    while pos < n:
        c = text[pos]
        if c.isspace():
            pos += 1
            continue
        if text.startswith("//", pos):
            nl = text.find("\n", pos + 2)
            pos = n if nl == -1 else nl + 1
            continue
        if text.startswith("/*", pos):
            end = text.find("*/", pos + 2)
            if end == -1:
                return
            pos = end + 2
            continue
        if c.isalpha() or c in "_$":
            m = JS_MOUNT_HEAD.match(text, pos)
            if not m:
                pos, prev_kind, _ = _js_advance(text, pos, prev_kind)
                continue
        else:
            pos, prev_kind, unclosed = _js_advance(text, pos, prev_kind)
            if unclosed:
                return
            continue
        parent, _, prefix = m.groups()
        i = m.end()
        while i < n:
            c = text[i]
            if c.isspace():
                i += 1
            elif text.startswith("//", i):
                nl = text.find("\n", i + 2)
                i = n if nl == -1 else nl + 1
            elif text.startswith("/*", i):
                end = text.find("*/", i + 2)
                if end == -1:
                    return
                i = end + 2
            else:
                break
        if i >= n:
            return
        if text[i] != ",":
            pos = i
            prev_kind = "value"
            continue
        i += 1
        depth_stack = []
        last_arg = ""
        arg_token = ""
        arg_count = 0
        arg_prev_kind = "punct"
        closed = False
        while i < n:
            c = text[i]
            if c.isspace():
                i += 1
                continue
            if text.startswith("//", i):
                nl = text.find("\n", i + 2)
                i = n if nl == -1 else nl + 1
                continue
            if text.startswith("/*", i):
                end = text.find("*/", i + 2)
                if end == -1:
                    return
                i = end + 2
                continue
            if c in "([{":
                depth_stack.append(c)
                if len(depth_stack) == 1:
                    arg_count += 1
                    if arg_count == 1:
                        arg_token = c
                i += 1
                arg_prev_kind = "punct"
                continue
            if c in ")]}":
                if not depth_stack:
                    if c == ")":
                        closed = True
                        if arg_count:
                            last_arg = arg_token if arg_count == 1 else ""
                        i += 1
                        break
                    i += 1
                    break
                expected = {"(": ")", "[": "]", "{": "}"}[depth_stack[-1]]
                if c == expected:
                    depth_stack.pop()
                i += 1
                arg_prev_kind = "value"
                continue
            if c == "," and not depth_stack:
                if arg_count:
                    last_arg = arg_token if arg_count == 1 else ""
                    arg_token = ""
                    arg_count = 0
                i += 1
                arg_prev_kind = "punct"
                continue
            if c == ";" and not depth_stack:
                i += 1
                break
            end, arg_prev_kind, unclosed = _js_advance(text, i, arg_prev_kind)
            if unclosed:
                return
            if not depth_stack:
                arg_count += 1
                if arg_count == 1:
                    arg_token = text[i:end]
            i = end
        if closed:
            if JS_IDENT.fullmatch(last_arg):
                yield parent, prefix, last_arg
            pos = i
            prev_kind = "value"
        else:
            if i >= n:
                return
            pos = i
            prev_kind = "punct"


NEXT_EXPORT = re.compile(
    r'\bexport\b\s*(?:(?:(?:async\s+)?function|const|let|var)\s+([\w$]+)|(default)\b|(?:const\s*)?\{([^{}]*)\})')
NEXT_PARAM = re.compile(r'\[\[\.\.\.([^][/\n]+)\]\]|\[(\.\.\.)?([^][/\n]+)\]')


def _next_exports(text):
    """Exported names and their export lines, not examples in comments or strings."""
    code = list(text)
    i, prev = 0, "punct"
    while i < len(text):
        if text[i].isspace():
            i += 1
            continue
        if text.startswith("//", i):
            end = text.find("\n", i + 2)
            end = len(text) if end < 0 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = len(text) if end < 0 else end + 2
        else:
            end, prev, _ = _js_advance(text, i, prev)
            if text[i] not in "'\"`/":
                i = end
                continue
        code[i:end] = " " * (end - i)
        i = end
    line_of = _line_of(text)
    for m in NEXT_EXPORT.finditer("".join(code)):
        line = line_of(m.start())
        if m[3] is None:
            yield m[1] or m[2], line
        else:
            for spec in m[3].split(","):
                name = re.fullmatch(r'\s*(?:[\w$]+\s+as\s+)?([\w$]+)\s*', spec)
                if name:
                    yield name[1], line


def _collect_next(checkout, text, rel):
    """Next.js paths are relative to the router folder, not the repository root."""
    parts = rel.split("/")
    if ".next" in parts or rel.endswith(".d.ts"):
        return
    _, pages, tail = ("/" + rel).partition("/pages/api/")
    if pages:
        segments = ["api", *os.path.splitext(tail)[0].split("/")]
        if segments[-1] == "index":
            segments.pop()
    elif parts[-1] in ("route.ts", "route.js") and "app" in parts:
        # A project itself can be named app. The router starts at the first app folder
        # that is not a package root, even when the URL contains a later app segment.
        router = next((i for i, part in enumerate(parts[:-1]) if part == "app"
                       and not os.path.isfile(os.path.join(checkout, *parts[:i + 1], "package.json"))), None)
        if router is None:
            return
        segments = parts[router + 1:-1]
        if any(s.startswith("_") for s in segments):
            return
        segments = [s for s in segments if not (s.startswith("(") and s.endswith(")"))]
    else:
        return
    path = NEXT_PARAM.sub(lambda m: "{%s%s}" % (m[1] or m[3], ":path" if m[1] or m[2] else ""), "/" + "/".join(segments))
    for name, line in _next_exports(text):
        if pages and name == "default":
            yield "ANY", path, f"{rel}:{line}"
        elif not pages and name in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
            yield name, path, f"{rel}:{line}"


def _collect_express(checkout, texts):
    routers = {f: set(JS_ROUTER.findall(text)) for f, text in texts.items()}
    imports = {}
    for f, text in texts.items():
        for name, spec in JS_IMPORT.findall(text) + JS_REQUIRE.findall(text):
            path = os.path.normpath(os.path.join(os.path.dirname(f), spec))
            candidates = [path] + [path + ext for ext in (".js", ".mjs", ".ts")]
            candidates += [os.path.join(path, "index" + ext) for ext in (".js", ".mjs", ".ts")]
            target = next((p for p in candidates if p in texts), None)
            if target:
                exported = JS_EXPORT.search(texts[target])
                if exported and exported.group(1) in routers[target]:
                    imports[(f, name)] = (target, exported.group(1))
    incoming = {}
    for f, text in texts.items():
        for parent, prefix, name in _js_mounts(text):
            target = imports.get((f, name))
            if target is None and name in routers[f]:
                target = (f, name)
            if target and target != (f, parent):
                incoming.setdefault(target, []).append(((f, parent), prefix))

    def prefixes(key, visiting=frozenset()):
        if key in visiting:
            return []
        if key not in incoming:
            return [""]
        return [_join_path(p, mount) for parent, mount in incoming[key]
                for p in prefixes(parent, visiting | {key})]

    rows = []
    for f, text in texts.items():
        rel = os.path.relpath(f, checkout).replace(os.sep, "/")
        line_of = _line_of(text)
        for m in JS_ROUTE.finditer(text):
            var, method, _, path = m.groups()
            if var not in {"router", "app", "server", "api"} and var not in routers[f]:
                continue
            for prefix in prefixes((f, var)):
                rows.append((method.upper(), _join_path(prefix, path),
                             f"{rel}:{line_of(m.start())}"))
    return rows


# An unclosed comment or string runs to the end of its line or the file, as a compiler reads it, so
# no input makes these scans quadratic.
SPRING_TOKEN = re.compile(
    r'//[^\n]*|/\*.*?(?:\*/|\Z)|""".*?(?:"""|\Z)|"(?:\\.|[^"\\\n])*"?|\'(?:\\.|[^\'\\\n])*\'?'
    r'|@[\w.]+|\w+|[^\s]', re.S)
SPRING_METHODS = {"GetMapping": "GET", "PostMapping": "POST", "PutMapping": "PUT",
                  "DeleteMapping": "DELETE", "PatchMapping": "PATCH"}


def _spring_arguments(tokens):
    """Split arguments at top-level commas, keeping Java and Kotlin arrays together."""
    start = depth = 0
    for i, token in enumerate(tokens + [","]):
        if token in ("(", "[", "{"):
            depth += 1
        elif token in (")", "]", "}"):
            depth -= 1
        elif token == "," and not depth:
            if i > start:
                yield tokens[start:i]
            start = i + 1


def _spring_mapping(name, args):
    paths = [""]
    methods = [SPRING_METHODS.get(name, "ANY")]
    for arg in _spring_arguments(args):
        key = "value"
        if arg[1:2] == ["="]:
            key, arg = arg[0], arg[2:]
        if arg[:1] in (["{"], ["["]):
            arg = arg[1:-1]
        values = ["".join(item) for item in _spring_arguments(arg)]
        if key in ("path", "value"):
            paths = [v[1:-1] for v in values if re.fullmatch(r'"[^"]*"', v) and "$" not in v]
        elif key == "method":
            methods = [v.split(".")[-1] for v in values
                       if v.split(".")[-1] in {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE"}]
    return paths, methods


def _collect_spring(text, rel):
    """Track class bodies so a prefix cannot reach a sibling controller or a method body."""
    if "Mapping" not in text:
        return
    tokens = [m for m in SPRING_TOKEN.finditer(text) if not m[0].startswith(("//", "/*"))]
    line_of = _line_of(text)
    scopes = []
    mapping = controller = None
    i = 0
    while i < len(tokens):
        token = tokens[i][0]
        if token.startswith("@"):
            name = token[1:].split(".")[-1]
            i += 1
            args = []
            if i < len(tokens) and tokens[i][0] == "(":
                i += 1
                depth = 1
                while i < len(tokens) and depth:
                    part = tokens[i][0]
                    depth += (part == "(") - (part == ")")
                    if depth:
                        args.append(part)
                    i += 1
            if name == "RequestMapping" or name in SPRING_METHODS:
                mapping = _spring_mapping(name, args)
            continue
        if token in ("class", "interface", "object") and (not i or tokens[i - 1][0] != "."):
            controller = mapping or ([""], ["ANY"])
            mapping = None
        elif token == "{":
            scopes.append(controller)
            controller = mapping = None
        elif token in ("}", ";", "="):
            if token == "}" and scopes:
                scopes.pop()
            mapping = None
        elif token == "(" and mapping and scopes and scopes[-1]:
            prefixes, allowed = scopes[-1]
            paths, methods = mapping
            line = line_of(tokens[i - 1].start())
            for prefix in prefixes:
                for path in paths:
                    for method in allowed if methods == ["ANY"] else methods:
                        yield method, _join_path(prefix, path), f"{rel}:{line}"
            mapping = None
        i += 1


# NestJS declares routes with decorators on a @Controller class. Strings and comments are one token
# each, so a decorator inside either is never read; an unclosed one runs to the end of its line or file.
NEST_TOKEN = re.compile(
    r"//[^\n]*|/\*.*?(?:\*/|\Z)|`(?:\\.|[^`\\])*`?|\"(?:\\.|[^\"\\\n])*\"?|'(?:\\.|[^'\\\n])*'?"
    r"|@\w+|\w+|[^\s]", re.S)
NEST_METHODS = {"Get": "GET", "Post": "POST", "Put": "PUT", "Patch": "PATCH", "Delete": "DELETE", "All": "ANY"}
NEST_LITERAL = re.compile(r"'[^'\\\n]*'|\"[^\"\\\n]*\"|`[^`\\$\n]*`")
NEST_MODIFIERS = {"public", "private", "protected", "static", "async", "override", "readonly"}


def _nest_tokens(text):
    return [m for m in NEST_TOKEN.finditer(text) if not m[0].startswith(("//", "/*"))]


def _nest_literal(token):
    """The text of a plain string literal, or None when the token is anything else (a template with ${})."""
    return token[1:-1] if NEST_LITERAL.fullmatch(token) else None


def _nest_args(values, i):
    """The tokens between the parentheses at values[i] and the index after them. None when values[i]
    is not an opening parenthesis, as in a bare @Injectable: the decorator has no call."""
    if i >= len(values) or values[i] != "(":
        return None, i
    args, depth = [], 0
    while i < len(values):
        token = values[i]
        i += 1
        if token == "(":
            depth += 1
            if depth == 1:
                continue
        elif token == ")":
            depth -= 1
            if depth == 0:
                return args, i
        args.append(token)
    return args, i


def _nest_strip_comma(args):
    """The arguments without one trailing comma, as Prettier leaves on a path that wraps onto its own line."""
    return args[:-1] if args and args[-1] == "," else args


def _nest_paths(args):
    """The literal paths of one argument: a string, or a list of strings such as ['/a', '/b'], as a list of
    paths. [""] with no argument, None when it is computed, empty or not a path."""
    args = _nest_strip_comma(args)
    if not args:
        return [""]
    if args[0] == "[":
        depth, close = 0, None
        for j, token in enumerate(args):
            if token in ("(", "[", "{"):
                depth += 1
            elif token in (")", "]", "}"):
                depth -= 1
                if depth == 0:
                    close = j
                    break
        if close != len(args) - 1:
            return None
        items, current = [], []
        depth = 0
        for token in args[1:close]:
            if token in ("(", "[", "{"):
                depth += 1
            elif token in (")", "]", "}"):
                depth -= 1
            if depth == 0 and token == ",":
                items.append(current)
                current = []
            else:
                current.append(token)
        if current:
            items.append(current)
        paths = [_nest_literal(item[0]) if len(item) == 1 else None for item in items]
        return paths if paths and None not in paths else None
    if len(args) == 1 and _nest_literal(args[0]) is not None:
        return [_nest_literal(args[0])]
    return None


def _nest_path(args):
    """A route decorator's literal path or paths: None when it is computed or not called."""
    if args is None:
        return None
    return _nest_paths(args)


def _nest_controller(args):
    """A @Controller's path or paths, from @Controller('users'), @Controller(['a', 'b']),
    @Controller({ path: 'users' }) or @Controller(). None when the path is computed or not a literal."""
    args = _nest_strip_comma(args)
    if args and args[0] == "{":
        depth = 0
        for j, token in enumerate(args):
            if token in ("(", "[", "{"):
                depth += 1
            elif token in (")", "]", "}"):
                depth -= 1
            elif depth == 1 and token == "path":
                if args[j + 1:j + 2] != [":"]:
                    return None  # shorthand `path` or a spread: the value is not a literal
                value = []
                depth2 = 0
                for token2 in args[j + 2:]:
                    if depth2 == 0 and token2 in (",", "}"):
                        break
                    if token2 in ("(", "[", "{"):
                        depth2 += 1
                    elif token2 in (")", "]", "}"):
                        depth2 -= 1
                    value.append(token2)
                return _nest_paths(value)
        return [""]
    return _nest_path(args)


def _nest_join(*parts):
    joined = "/".join(p.strip("/") for p in parts if p.strip("/"))
    return "/" + joined


def _nest_global_prefix(texts):
    """The path of app.setGlobalPrefix('api') when the folder has exactly one such call with a literal
    prefix and no options; otherwise ''."""
    calls = []
    for text in texts:
        if "setGlobalPrefix" not in text:
            continue
        values = [m[0] for m in _nest_tokens(text)]
        for i, token in enumerate(values):
            if token == "setGlobalPrefix" and values[i + 1:i + 2] == ["("]:
                calls.append(_nest_args(values, i + 1)[0])
                if len(calls) > 1:
                    return ""  # two calls already mean no prefix; stop before reading any further
    if len(calls) == 1:
        args = _nest_strip_comma(calls[0])
        if len(args) == 1:
            return _nest_literal(args[0]) or ""
    return ""


def _collect_nest(text, rel, global_prefix=""):
    """Routes of NestJS controllers: @Controller on a class, then each method's @Get, @Post, @Put,
    @Patch, @Delete or @All, cited at the method's line. Other decorators may sit between them."""
    if "@Controller" not in text:
        return []
    tokens = _nest_tokens(text)
    values = [m[0] for m in tokens]
    line_of = _line_of(text)
    rows = []
    scopes = []        # per open brace: ("class", controller path or None) for a class body, else None
    controller = None  # the @Controller path, waiting for its class keyword
    klass = None       # the class body's scope, waiting for its opening brace
    routes = []        # (method, path) decorators waiting for the method they sit on
    i = 0
    while i < len(tokens):
        token = values[i]
        if token.startswith("@"):
            name = token[1:]
            args, i = _nest_args(values, i + 1)
            if name == "Controller":
                controller = _nest_controller(args)
            elif name in NEST_METHODS:
                path = _nest_path(args)
                active = scopes[-1][1] if scopes and scopes[-1] else None
                if path is not None and active is not None:
                    routes.extend((NEST_METHODS[name], _nest_join(base, sub)) for base in active for sub in path)
            continue
        if token == "class" and (i == 0 or values[i - 1] != "."):
            klass = ("class", controller)
            controller = None
        elif token == "{":
            scopes.append(klass)
            klass = None
            routes = []
        elif token == "}":
            if scopes:
                scopes.pop()
            routes = []
        elif token in NEST_MODIFIERS and routes:
            pass
        elif routes and re.fullmatch(r"\w+", token) and values[i + 1:i + 2] == ["("]:
            line = line_of(tokens[i].start())
            rows.extend((method, _nest_join(global_prefix, path), f"{rel}:{line}") for method, path in routes)
            routes = []
        else:
            routes = []
        i += 1
    return rows


# Consume strings and comments before looking for calls, so examples inside them are never routes.
# An unclosed one runs to the end of the file, so no input makes the scan quadratic.
PHP_TOKEN = re.compile(
    r"""//[^\n]*|\#[^\n]*|/\*.*?(?:\*/|\Z)|"(?:\\.|[^"\\])*"?|'(?:\\.|[^'\\])*'?"""
    r"""|[\w$\\]+|::|->|[^\s]""", re.S)
LARAVEL_VERBS = {"get", "post", "put", "patch", "delete", "options", "any"}


def _collect_laravel(text, rel, prefix=""):
    """Literal Route calls in a Laravel routes file outside prefixed groups, optionally prefixed."""
    tokens = [m for m in PHP_TOKEN.finditer(text) if not m[0].startswith(("//", "#", "/*"))]
    parts = [m[0] for m in tokens]
    line_of = _line_of(text)
    groups = []
    skipped = False
    pending = False
    for i, token in enumerate(parts):
        if token == "{":
            groups.append(skipped)
            skipped = skipped or pending
            pending = False
        elif token == "}" and groups:
            skipped = groups.pop()
        elif token == ";":
            pending = False
        elif token == "prefix" and i and parts[i - 1] in ("::", "->"):
            pending = True
        elif token in ("'prefix'", '"prefix"') and parts[i + 1:i + 3] == ["=", ">"]:
            pending = True
        if skipped or token not in ("Route", "\\Route", "Illuminate\\Support\\Facades\\Route"):
            continue
        if i + 5 >= len(parts) or parts[i + 1] != "::" or parts[i + 3] != "(" or parts[i + 5] != ",":
            continue
        method, path = parts[i + 2].lower(), parts[i + 4]
        if method not in LARAVEL_VERBS or path[0] not in "'\"" or "\\" in path or "$" in path:
            continue
        line = line_of(tokens[i].start())
        joined = _join_path(prefix, path[1:-1])
        if joined != "/":
            joined = joined.rstrip("/") or "/"
        yield method.upper(), joined, f"{rel}:{line}"


def collect(checkout, folder="."):
    """[(METHOD, path, "file:line")] for every route declared under checkout/folder, sorted by path."""
    base = os.path.join(checkout, folder)
    py = list(walk(base, (".py",)))
    included = {}
    for f in py:
        for m in PY_INCLUDE.finditer(open(f, encoding="utf-8", errors="replace").read()):
            if m.group(2):
                included[m.group(1).split(".")[0]] = m.group(2)
    rows = []
    for f in sorted(py):
        text = open(f, encoding="utf-8", errors="replace").read()
        prefixes = {}
        for m in PY_ROUTER.finditer(text):
            pm = PY_PREFIX.search(m.group(2))
            prefixes[m.group(1)] = pm.group(1) if pm else ""
        module = os.path.splitext(os.path.basename(f))[0]
        rel = os.path.relpath(f, checkout).replace(os.sep, "/")
        line_of = _line_of(text)
        for m in PY_DECO.finditer(text):
            var, method, path = m.groups()
            if var not in prefixes and var != "app":
                continue
            line = line_of(m.start())
            rows.append((method.upper(), (included.get(module, "") + prefixes.get(var, "") + path) or "/", f"{rel}:{line}"))
        for m in PY_ROUTE.finditer(text):
            var, path, methods = m.groups()
            line = line_of(m.start())
            for method in re.findall(r'["\'](\w+)["\']', methods or "'GET'"):
                rows.append((method.upper(), (included.get(module, "") + prefixes.get(var, "") + path) or "/", f"{rel}:{line}"))
    rows.extend(_collect_django(checkout, py))
    for f in sorted(walk(base, (".php",))):
        rel = os.path.relpath(f, checkout).replace(os.sep, "/")
        tail = "/" + rel
        if tail.endswith(("/app/Http/routes.php", "/routes/web.php", "/routes/api.php")):
            prefix = "/api" if tail.endswith("/routes/api.php") else ""
            with open(f, encoding="utf-8", errors="replace") as stream:
                rows.extend(_collect_laravel(stream.read(), rel, prefix))
    scripts = {}
    for f in sorted(walk(base, (".js", ".mjs", ".ts", ".jsx", ".tsx"))):
        rel = os.path.relpath(f, checkout).replace(os.sep, "/")
        express = f.endswith((".js", ".mjs", ".ts"))
        if not express and "/pages/api/" not in "/" + rel:
            continue
        with open(f, encoding="utf-8", errors="replace") as stream:
            text = stream.read()
        if express:
            scripts[os.path.normpath(f)] = text
        rows.extend(_collect_next(checkout, text, rel))
    rows.extend(_collect_express(checkout, scripts))
    for f in sorted(walk(base, (".java", ".kt"))):
        with open(f, encoding="utf-8", errors="replace") as stream:
            rows.extend(_collect_spring(stream.read(), os.path.relpath(f, checkout).replace(os.sep, "/")))
    ts_texts = {}
    for f in sorted(walk(base, (".ts",))):
        with open(f, encoding="utf-8", errors="replace") as stream:
            ts_texts[f] = stream.read()
    global_prefix = _nest_global_prefix(ts_texts.values())
    for f, text in ts_texts.items():
        rows.extend(_collect_nest(text, os.path.relpath(f, checkout).replace(os.sep, "/"), global_prefix))
    go_func_rows = {}
    go_mounts = []
    for f in sorted(walk(base, (".go",))):
        text = open(f, encoding="utf-8", errors="replace").read()
        frows, mounts = _collect_go_parts(text, os.path.relpath(f, checkout).replace(os.sep, "/"))
        for fname, rlist in frows.items():
            go_func_rows.setdefault(fname, []).extend(rlist)
        go_mounts.extend(mounts)
    rows.extend(_resolve_go_mounts(go_func_rows, go_mounts))
    return sorted(set(rows), key=lambda r: (r[1], r[0]))


def main():
    ap = argparse.ArgumentParser(usage=__doc__)
    ap.add_argument("checkout")
    ap.add_argument("folder")
    ap.add_argument("--prefix", default="", help="the repository's folder in the checkout, prepended to paths")
    ap.add_argument("--out")
    a = ap.parse_args()
    rows = collect(a.checkout, a.folder)
    if a.prefix:
        rows = [(m, p, a.prefix + loc if not loc.startswith(a.prefix) else loc) for m, p, loc in rows]
    print(f"{len(rows)} routes in {len({r[2].split(':')[0] for r in rows})} files")
    if a.out:
        json.dump(rows, open(a.out, "w", encoding="utf-8"), indent=0)
    else:
        for m, p, loc in rows:
            print(f"  {m:6} {p:50} {loc}")


if __name__ == "__main__":
    main()
