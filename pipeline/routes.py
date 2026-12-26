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
An optional catch-all, [[...rest]], is listed twice: at the path before it and at {rest:path}.
Laravel's routes/web.php, routes/api.php (prefixed with /api) and app/Http/routes.php supply literal Route calls outside prefixed groups.
Rails' config/routes.rb gives root, get, post, put, patch, delete and match with literal paths, and the
routes of resources and resource, nested and inside namespace, scope, member, collection, constraints and
shallow, with literal only:, except:, param: and path:. The config/routes/ files it draws are read too, and
a concern's routes are listed for each resource that uses it, at the concern's own line. An optional part,
as in /top(/:length), gives a path without it and one with it. devise_for, mount, loops, computed paths, a
concern that is a gem's object and an engine's own routes are left out.
ASP.NET Core in C# uses literal class [Route("...")] paths and method [HttpGet], [HttpPost], [HttpPut],
[HttpPatch] and [HttpDelete] paths. The path is the first unnamed argument or Template = ..., and Name
and Order are ignored; a method [Route] supplies the path when the [Http...] attribute has none, and a
computed method [Route] skips the method.
A class with no [Route] takes that of the nearest base class that has one, found in any file, the parts of
a partial class are read as one, and a class also serves the actions it inherits. An abstract or generic
class serves none itself. A path can use string constants (const string), nameof(...), + and $"...", with
each constant looked up by its class in any file. Where the class path is computed another way, or set by
a project's own ...Route attribute, only method paths starting with / or ~/ are listed.
[controller] and [action] are filled in lower case, with an Async suffix dropped from the action name,
{id:int} and {id?} are written as {id} and {*rest} as {rest:path}; method paths starting with / or ~/
replace the class path, computed paths are skipped, a method with no path on itself or its class is
skipped, and minimal APIs are not read.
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
import collections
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
    served = [segments]
    if segments and segments[-1].startswith("[[..."):
        served.insert(0, segments[:-1])  # an optional catch-all also answers at the path before it
    paths = [NEXT_PARAM.sub(lambda m: "{%s%s}" % (m[1] or m[3], ":path" if m[1] or m[2] else ""), "/" + "/".join(s))
             for s in served]
    for name, line in _next_exports(text):
        if pages and name == "default":
            yield from (("ANY", path, f"{rel}:{line}") for path in paths)
        elif not pages and name in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
            yield from ((name, path, f"{rel}:{line}") for path in paths)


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


# Consume comments and strings before looking for attributes, so examples inside them are never routes.
# An unclosed one runs to the end of the file, so no input makes the scan quadratic.
CS_TOKEN = re.compile(
    r'//[^\n]*|/\*.*?(?:\*/|\Z)'
    r'|@\$?"(?:""|[^"])*"?|\$@"(?:""|[^"])*"?'
    r'|\$?"(?:\\.|[^"\\\n])*"?'
    r"|'(?:\\.|[^'\\\n])*'?"
    r'|@?[A-Za-z_]\w*|\w+|[^\s]', re.S)
CS_STRING = re.compile(r'"(?:\\.|[^"\\\n])*"|@"(?:""|[^"])*"', re.S)
CS_IDENT = re.compile(r"@?[A-Za-z_]\w*")
CS_HOLE = re.compile(r"\{\{|\}\}|\{([^{}]*)\}|(?:\\.|[^{}\\])+|[{}\\]")
CS_CLASS = re.compile(r"\bclass\s+@?([A-Za-z_]\w*)")
ASPNET_METHODS = {"HttpGet": "GET", "HttpPost": "POST", "HttpPut": "PUT",
                  "HttpPatch": "PATCH", "HttpDelete": "DELETE"}
ASPNET_CATCH_ALL = re.compile(r"\{\*{1,2}([A-Za-z_]\w*)\}")
ASPNET_PARAM = re.compile(r"\{([A-Za-z_]\w*)(?::[^{}]*)?\??\}")
ASPNET_NO_PATH = object()
ASPNET_STEPS = 500_000


def _cs_attributes(words, i):
    """Parse the attribute list at words[i] == "["; return its (name, argument tokens) pairs and the next index."""
    depth = 0
    j = i
    while j < len(words):
        if words[j] == "[":
            depth += 1
        elif words[j] == "]":
            depth -= 1
            if depth == 0:
                break
        j += 1
    if j == i + 2 and CS_IDENT.fullmatch(words[i + 1]):
        name = words[i + 1].lstrip("@")
        if name.endswith("Attribute"):
            name = name[:-9]
        return [(name, None)], j + 1
    parts = []
    current = []
    paren = brace = bracket = 0
    for word in words[i + 1:j]:
        if word == "(":
            paren += 1
        elif word == ")":
            paren -= 1
        elif word == "{":
            brace += 1
        elif word == "}":
            brace -= 1
        elif word == "[":
            bracket += 1
        elif word == "]":
            bracket -= 1
        if word == "," and not (paren or brace or bracket):
            parts.append(current)
            current = []
        else:
            current.append(word)
    if current:
        parts.append(current)
    attrs = []
    for part in parts:
        if len(part) >= 2 and re.fullmatch(r"[A-Za-z_]\w*", part[0]) and part[1] == ":":
            part = part[2:]
        end = 0
        while end < len(part) and CS_IDENT.fullmatch(part[end]):
            end += 1
            if end < len(part) and part[end] == ".":
                end += 1
            else:
                break
        if not end or (end == len(part) and part[end - 1] == "."):
            continue
        name = part[end - 1].lstrip("@")
        if name.endswith("Attribute"):
            name = name[:-9]
        args = None
        if end < len(part) and part[end] == "(":
            close = end
            depth = 0
            while close < len(part):
                if part[close] == "(":
                    depth += 1
                elif part[close] == ")":
                    depth -= 1
                    if depth == 0:
                        break
                close += 1
            args = part[end + 1:close]
        attrs.append((name, args))
    return attrs, j + 1


def _cs_term(tokens, i):
    """One operand of a string expression at tokens[i]: (its pieces, the next index), or (None, i) when it
    isn't a string, nameof(...) or a name. A piece is text, or a name such as ("Paths", "Api") to look up."""
    token = tokens[i] if i < len(tokens) else ""
    if CS_STRING.fullmatch(token):
        if token.startswith("@"):
            return [token[2:-1].replace('""', '"')], i + 1
        return [re.sub(r"\\(.)", r"\1", token[1:-1])], i + 1
    if token.startswith("$") and CS_STRING.fullmatch(token[1:]):
        pieces = []
        for m in CS_HOLE.finditer(token[2:-1]):
            if m[1] is None:
                pieces.append({"{{": "{", "}}": "}"}.get(m[0]) or re.sub(r"\\(.)", r"\1", m[0]))
                continue
            inner = CS_TOKEN.findall(m[1])
            found, end = _cs_term(inner, 0)
            if found is None or end != len(inner):
                return None, i
            pieces += found
        return pieces, i + 1
    named = token == "nameof" and tokens[i + 1:i + 2] == ["("]
    if named:
        i += 2
    if tokens[i:i + 3] == ["global", ":", ":"]:
        i += 3
    names = []
    while i < len(tokens) and CS_IDENT.fullmatch(tokens[i]):
        names.append(tokens[i].lstrip("@"))
        i += 1
        if i < len(tokens) and tokens[i] == ".":
            i += 1
            continue
        if named:
            return ([names[-1]], i + 1) if tokens[i:i + 1] == [")"] else (None, i)
        return [tuple(names)], i
    return None, i


def _cs_string(tokens):
    """The value of a string expression: text, or a tuple of pieces when constants are to be looked up in it
    (see _cs_term), or None when it is computed another way."""
    pieces = []
    i = 0
    while True:
        found, i = _cs_term(tokens, i)
        if found is None:
            return None
        pieces += found
        if i == len(tokens):
            break
        if tokens[i] != "+":
            return None
        i += 1
    return "".join(pieces) if all(isinstance(piece, str) for piece in pieces) else tuple(pieces)


def _cs_constants(tokens):
    """The strings that `const string A = "x", B = A + "/y"` declares, from the tokens after `string`."""
    constants = {}
    for part in _aspnet_arguments(tokens):
        if len(part) > 2 and part[1] == "=" and CS_IDENT.fullmatch(part[0]):
            constants[part[0].lstrip("@")] = _cs_string(part[2:])
    return constants


def _aspnet_arguments(tokens):
    """Split an attribute's argument tokens at commas that are not inside brackets."""
    parts, current = [], []
    depth = 0
    for token in tokens:
        if token in ("(", "[", "{"):
            depth += 1
        elif token in (")", "]", "}"):
            depth -= 1
        elif token == "," and depth == 0:
            parts.append(current)
            current = []
            continue
        current.append(token)
    if current:
        parts.append(current)
    return parts


def _aspnet_template(args):
    """The route template of an ASP.NET attribute (see _cs_string), ASPNET_NO_PATH when no path is given, or
    None when it is computed. An empty string is the root path, not a missing path.

    The first unnamed argument is the path. A named Template argument is the path too; other named
    arguments, such as Name and Order, are ignored.
    """
    if args is None:
        return ASPNET_NO_PATH
    template = ASPNET_NO_PATH
    for part in _aspnet_arguments(args):
        if not part:
            continue
        if len(part) >= 2 and re.fullmatch(r"[A-Za-z_]\w*", part[0]) and part[1] == "=":
            if part[0].lower() == "template":
                literal = _cs_string(part[2:])
                if literal is None:
                    return None
                if template is ASPNET_NO_PATH:
                    template = literal
            continue
        return _cs_string(part)
    return template


def _aspnet_path(template, controller, action):
    """Fill controller and action tokens and simplify route parameters."""
    if "[" in template:
        template = re.sub(r"\[controller\]", controller, template, flags=re.I)
        template = re.sub(r"\[action\]", action, template, flags=re.I)
    if "{" in template:
        template = ASPNET_PARAM.sub(r"{\1}", template)
        template = ASPNET_CATCH_ALL.sub(r"{\1:path}", template)
    return template


def _aspnet_join(class_template, method_template, controller, action):
    """Combine a controller's route with a method's route, letting an absolute method path replace it."""
    class_path = _aspnet_path(class_template, controller, action)
    method_path = _aspnet_path(method_template, controller, action)
    if class_path.startswith("~/"):
        class_path = class_path[1:]
    if method_path.startswith("~/"):
        method_path = method_path[1:]
    if method_path.startswith("/"):
        return _join_path("", method_path)
    return _join_path(class_path, method_path)


def _cs_type_arguments(words, i):
    """Count the type arguments of the list at words[i] == "<"; return the count and the next index."""
    count, depth = 1, 0
    while i < len(words):
        if words[i] in ("<", "(", "["):
            depth += 1
        elif words[i] in (">", ")", "]"):
            depth -= 1
            if depth == 0:
                return count, i + 1
        elif words[i] == "," and depth == 1:
            count += 1
        i += 1
    return count, i


def _cs_class_header(words):
    """Read what stands between a class's name and its body: (its number of type parameters, its first base
    as (name, number of type arguments), or None). An interface looks like a base class here; no class has
    its name, so it is never found."""
    i = arity = 0
    if words and words[0] == "<":
        arity, i = _cs_type_arguments(words, 0)
    if i < len(words) and words[i] == "(":   # a primary constructor
        _, i = _cs_type_arguments(words, i)
    if i >= len(words) or words[i] != ":":
        return arity, None
    base = None
    for i in range(i + 1, len(words)):
        if CS_IDENT.fullmatch(words[i]) and words[i] != "where":
            base = words[i].lstrip("@")
        elif words[i] not in (".", ":"):     # A.B.Name and global::A.Name
            break
    if base is None:
        return arity, None
    return arity, (base, _cs_type_arguments(words, i)[0] if words[i] == "<" else 0)


def _aspnet_actions(pending, name, cite, override):
    """What a method's attributes declare: {"routes": [(METHOD, path or None when it has none)]}, or None
    when no attribute is about routes."""
    method_routes = []
    route_seen = declares = False
    for attr_name, args in pending:
        if attr_name == "Route":
            route_seen = declares = True
            literal = _aspnet_template(args)
            if literal is not None and literal is not ASPNET_NO_PATH:
                method_routes.append(literal)
        elif attr_name in ASPNET_METHODS or attr_name == "NonAction":
            declares = True
    if not declares:
        return None
    routes = {}      # a dict, so a method that repeats an attribute lists its routes once
    for attr_name, args in pending:
        method = ASPNET_METHODS.get(attr_name)
        if method is None:
            continue
        template = _aspnet_template(args)
        if template is None:
            continue
        if template is not ASPNET_NO_PATH:
            routes[method, template] = True
        elif not route_seen:
            routes[method, None] = True
        elif (method, ASPNET_NO_PATH) not in routes:
            routes[method, ASPNET_NO_PATH] = True
            routes.update(((method, literal), True) for literal in method_routes)
    action = name[:-5] if name.endswith("Async") and len(name) > 5 else name
    return {"name": name, "action": action.lower(), "cite": cite, "override": override,
            "routes": [r for r in routes if r[1] is not ASPNET_NO_PATH]}


def _aspnet_classes(text, rel):
    """The classes of one C# file, with the routes that their attributes and their methods' declare and their
    string constants. "routes" is None when a class declares none, and lacks those that are computed."""
    raw = [(m.group(), m.start()) for m in CS_TOKEN.finditer(text)
           if not m.group().startswith(("//", "/*"))]
    words = [w for w, _ in raw]
    line_of = _line_of(text)
    classes = []
    stack = []       # class contexts (dict), namespace blocks (None) and method bodies ("body")
    spaces = [""]    # the namespace of each open block that isn't a class or a body
    uses = set()     # the namespaces the file imports
    pending = []
    modifiers = set()
    in_member = False
    i = 0
    while i < len(raw):
        word = words[i]
        top = stack[-1] if stack else None
        if top == "body":
            if word == "{":
                stack.append("body")
            elif word == "}":
                stack.pop()
                pending.clear()
                modifiers.clear()
            i += 1
            continue
        if in_member:
            if word == "{":
                stack.append("body")
                in_member = False
            elif word == ";":
                in_member = False
            i += 1
            continue
        if word == "[":
            attrs, i = _cs_attributes(words, i)
            pending.extend(attrs)
            continue
        if word in ("abstract", "partial", "override"):
            modifiers.add(word)
        elif word == "namespace" and top is None:
            end = i + 1
            while end < len(words) and words[end] not in ("{", ";"):
                end += 1
            space = ".".join(filter(None, (spaces[-1], "".join(words[i + 1:end]))))
            if len(space) > 1000:    # no real namespace: keep a file of nested ones from piling up
                space = spaces[-1]
            if end < len(words) and words[end] == "{":
                stack.append(None)
                spaces.append(space)
            else:
                spaces[-1] = space
            pending.clear()
            modifiers.clear()
            i = end + 1
            continue
        elif word == "using" and top is None:
            end = i + 1
            while end < len(words) and (words[end] == "." or CS_IDENT.fullmatch(words[end])):
                end += 1
            uses.add("".join(words[i + 1:end]))
            i = end
            continue
        elif word == "const" and isinstance(top, dict) and words[i + 1:i + 2] in (["string"], ["String"]):
            end = i + 2
            while end < len(words) and words[end] != ";":
                end += 1
            top["constants"].update(_cs_constants(words[i + 2:end]))
            i = end
            continue
        elif (
            word == "class"
            and isinstance(top, (dict, type(None)))
            and i + 1 < len(words)
            and CS_IDENT.fullmatch(words[i + 1])
            and words[i + 1] not in {"where", "new", "class", "struct"}
        ):
            name = words[i + 1].lstrip("@")
            end = i + 2
            while end < len(words) and words[end] not in ("{", ";"):
                end += 1
            arity, base = _cs_class_header(words[i + 2:end])
            routes = None
            for attr_name, args in pending:
                # another attribute named ...Route is the project's own, and may add to the path it is given
                if attr_name.endswith("Route"):
                    routes = routes or []
                    literal = _aspnet_template(args) if attr_name == "Route" else None
                    if literal is not None and literal is not ASPNET_NO_PATH:
                        routes.append(literal)
            found = {"name": name, "arity": arity, "base": base, "space": spaces[-1], "file": rel,
                     "abstract": "abstract" in modifiers or arity > 0, "partial": "partial" in modifiers,
                     "routes": routes, "actions": [], "constants": {}, "uses": uses,
                     "path": (top["path"][-9:] if top else ()) + (name,)}   # with the classes it is nested in
            classes.append(found)
            if end < len(words) and words[end] == "{":   # class Name; has no body
                stack.append(found)
            pending.clear()
            modifiers.clear()
            i = end + 1
            continue
        elif word == "(" and isinstance(top, dict):
            back = i - 1
            generics = 0
            while back >= 0:
                token = words[back]
                if token in (";", "{", "}", "("):
                    back = -1
                    break
                if token == ">":
                    generics += 1
                elif token == "<":
                    if not generics:
                        back = -1
                        break
                    generics -= 1
                elif not generics and CS_IDENT.fullmatch(token):
                    break
                back -= 1
            if back >= 0:
                declared = _aspnet_actions(pending, words[back].lstrip("@"), f"{rel}:{line_of(raw[back][1])}",
                                           "override" in modifiers)
                if declared:
                    top["actions"].append(declared)
                pending.clear()
                modifiers.clear()
                in_member = True
        elif word == "{":
            stack.append("body" if isinstance(top, dict) else None)
            if top is None:
                spaces.append(spaces[-1])
            pending.clear()
            modifiers.clear()
        elif word == "}":
            if stack and stack.pop() is None:
                spaces.pop()
            pending.clear()
            modifiers.clear()
        elif word == ";":
            pending.clear()
            modifiers.clear()
        i += 1
    return classes


class _AspNet:
    """The classes of a project, to look up the base classes and the constants they name."""

    def __init__(self, classes, listed):
        self.steps = 0   # no input makes a scan run long: a real project stays far below ASPNET_STEPS
        self.found = {}
        whole = {}       # the parts of a partial class make one class
        for number, found in enumerate(classes):
            key = (found["space"], found["path"], found["arity"], None if found["partial"] else number)
            if key not in whole:
                whole[key] = dict(found, actions=list(found["actions"]), constants=dict(found["constants"]),
                                  uses=[found["uses"]], listed=listed(found))
                continue
            one = whole[key]
            one["actions"] += found["actions"]
            one["constants"].update(found["constants"])
            if one["uses"][-1] is not found["uses"]:   # the classes of a file share one set
                one["uses"].append(found["uses"])
            one["base"] = one["base"] or found["base"]
            one["abstract"] |= found["abstract"]
            one["listed"] |= listed(found)
            if found["routes"] is not None:
                one["routes"] = (one["routes"] or []) + found["routes"]
        self.classes = list(whole.values())
        self.named = {}     # (class name, type parameters) -> namespace -> the classes
        self.holding = {}   # (class name, constant) -> the classes with both
        for number, one in enumerate(self.classes):
            one["number"] = number
            one["scope"] = (one["space"], one["file"], tuple(map(id, one["uses"])))
            self.named.setdefault((one["name"], one["arity"]), {}).setdefault(one["space"], []).append(one)
            for constant in one["constants"]:
                self.holding.setdefault((one["name"], constant), []).append(one)

    def nearest(self, one, others):
        """Which of the others a name in class `one` means: one in an enclosing namespace, then one in a
        namespace its file imports, then the closest by folder. Several when they are as close."""
        folder = one["file"].split("/")[:-1]
        best, rank = [], None
        for other in others:
            self.steps += 1
            if self.steps > ASPNET_STEPS:
                return []
            space = other["space"]
            shared = 0
            for a, b in zip(folder, other["file"].split("/")[:-1]):
                if a != b:
                    break
                shared += 1
            inside = not space or (one["space"] + ".").startswith(space + ".")
            this = (len(space) + 2 if inside else 1 if any(space in uses for uses in one["uses"]) else 0, shared)
            if rank is None or this > rank:
                best, rank = [other], this
            elif this == rank:
                best.append(other)
        return best

    def base_of(self, one):
        """The base class, None when it isn't in the project, or False when it isn't certain which it is."""
        key = (one["base"], one["scope"])
        if key not in self.found:
            spaces = self.named.get(one["base"], {})
            space = one["space"]
            while space and space not in spaces and self.steps <= ASPNET_STEPS:
                self.steps += 1
                space = space.rpartition(".")[0]
            # one in an enclosing namespace comes first, so the others are only compared when there is none
            others = spaces.get(space) or (other for found in spaces.values() for other in found)
            best = self.nearest(one, others)
            same = best and all((b["routes"], b["base"]) == (best[0]["routes"], best[0]["base"]) for b in best)
            self.found[key] = best[0] if same else False if spaces else None
        return self.found[key]

    def chain(self, one):
        """A class and its base classes, nearest first, and whether that is all of them that the project has."""
        chain = [one]
        while chain[-1]["base"] and len(chain) < 16:
            base = self.base_of(chain[-1])
            if not base:
                return chain, base is None
            chain.append(base)
        return chain, len(chain) < 16

    def constant(self, one, names, depth):
        """The value of a constant as class `one` names it, or None."""
        # a name with its class means the same everywhere in a file's namespace
        key = (one["scope"] if len(names) > 1 else one["number"], names)
        if key not in self.found and self.steps <= ASPNET_STEPS:
            self.found[key] = None   # a constant that needs itself has no value
            name = names[-1]
            if len(names) > 1:
                owners = [c for c in self.holding.get(names[-2:], ()) if self.within(c, names[:-1])]
                owners = self.nearest(one, owners)
            else:
                owners = [c for c in self.chain(one)[0] if name in c["constants"]][:1]
                for n in range(len(one["path"]) - 1, 0, -1):   # the classes it is nested in
                    if not owners:
                        owners = [c for c in self.holding.get((one["path"][n - 1], name), ())
                                  if self.within(c, one["path"][:n]) and c["space"] == one["space"]]
                        owners = self.nearest(one, owners)
            values = {self.text(c, c["constants"][name], depth + 1) for c in owners[:20]}
            self.found[key] = values.pop() if len(values) == 1 else None
        return self.found.get(key)

    def within(self, one, names):
        """Is `names` the end of the class's full name?"""
        self.steps += 1 + len(one["space"]) // 50
        full = tuple(one["space"].split(".")) + one["path"]
        return self.steps <= ASPNET_STEPS and full[-len(names):] == names

    def text(self, one, value, depth=0):
        """A path or constant of class `one` (see _cs_string) as text, or None when part of it isn't known."""
        if not isinstance(value, tuple):
            return value
        out = ""
        for piece in value:
            more = self.constant(one, piece, depth) if isinstance(piece, tuple) and depth < 20 else piece
            if not isinstance(more, str) or len(out) + len(more) > 2000:
                return None
            out += more
        return out

    def routes(self):
        """The routes of the listed classes. A class without a [Route] takes that of the nearest base class
        that has one, and a class serves the actions it inherits under its own name. An abstract or generic
        class serves none itself."""
        paths = [None if c["routes"] is None else
                 [text for text in (self.text(c, value) for value in c["routes"]) if text is not None]
                 for c in self.classes]
        actions = [[(declared, [(method, value, self.text(c, value)) for method, value in declared["routes"]])
                    for declared in c["actions"]] for c in self.classes]
        rows = []
        for one in self.classes:
            if one["abstract"] or not one["listed"]:
                continue
            chain, certain = self.chain(one)
            # when the class it derives from isn't certain, neither is its path
            prefixes = next((paths[c["number"]] for c in chain if c["routes"] is not None), [None] if certain else [])
            name = one["name"]
            controller = (name[:-10] if name.lower().endswith("controller") else name).lower()
            overridden = set()
            for c in chain:
                for declared, routes in actions[c["number"]]:
                    self.steps += 1
                    if declared["name"] in overridden:
                        continue
                    for method, value, template in routes:
                        if template is None and value is not None:
                            continue
                        absolute = template is not None and template.startswith(("/", "~/"))
                        for prefix in [None] if absolute else prefixes:
                            self.steps += 1
                            if self.steps > ASPNET_STEPS:
                                return rows
                            if prefix is None and template is None:
                                continue
                            rows.append((method, _aspnet_join(prefix or "", template or "", controller,
                                                               declared["action"]), declared["cite"]))
                overridden.update(d["name"] for d in c["actions"] if d["override"])
        return rows


def _aspnet_rows(classes, listed=lambda found: True):
    """The routes of the listed classes; the others are there for their base classes and constants."""
    return _AspNet(classes, listed).routes()


def _collect_aspnet(text, rel):
    """Read attribute routes from the ASP.NET Core controllers of one C# file."""
    return _aspnet_rows(_aspnet_classes(text, rel))


def _aspnet_app(checkout, base):
    """The routes of the ASP.NET Core controllers under base. A base class, a part of a partial class or a
    class of constants is looked up in the whole checkout, as projects often keep them in a shared folder."""
    classes = []
    listed = set()
    elsewhere = {}   # class name -> files not read yet that declare it

    def scan(root, every):
        for f in sorted(walk(root, (".cs",))):
            rel = os.path.relpath(f, checkout).replace(os.sep, "/")
            if rel in listed:
                continue
            with open(f, encoding="utf-8", errors="replace") as stream:
                text = stream.read()
            if every:
                listed.add(rel)
                if "Route" in text or "Http" in text or "Controller" in text:
                    classes.extend(_aspnet_classes(text, rel))
                    continue
            for name in set(CS_CLASS.findall(text)):
                elsewhere.setdefault(name, []).append((f, rel))

    scan(base, True)
    if os.path.realpath(base) != os.path.realpath(checkout) and classes:
        scan(checkout, False)
    known = {c["name"] for c in classes}
    read = set()
    for found in classes:    # grows while it is read
        wanted = [found["base"][0]] if found["base"] and found["base"][0] not in known else []
        if found["partial"] and found["file"] in listed:
            wanted.append(found["name"])
        values = [*(found["routes"] or ()), *found["constants"].values(),
                  *(value for declared in found["actions"] for _, value in declared["routes"])]
        wanted += sorted({piece[-2] for value in values if isinstance(value, tuple)
                          for piece in value if isinstance(piece, tuple) and len(piece) > 1})
        for name in wanted:
            for f, rel in elsewhere.pop(name, ()):
                if rel not in read:
                    read.add(rel)
                    with open(f, encoding="utf-8", errors="replace") as stream:
                        classes.extend(_aspnet_classes(stream.read(), rel))
            known.add(name)
    return _aspnet_rows(classes, lambda found: found["file"] in listed)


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


# Strings, regular expressions and comments are one token each, so a route inside any of them is never
# read. An unclosed one runs to the end of its line or file, so no input makes the scan quadratic.
RUBY_TOKEN = re.compile(
    r"""^=begin\b.*?(?:^=end\b[^\n]*|\Z)|\#[^\n]*|\\\n"""
    r"""|:?"(?:\\.|[^"\\\n])*"?|:?'(?:\\.|[^'\\\n])*'?"""
    r"""|%[iIwWqQr]?(?:\[(?:\\.|[^]\\])*\]?|\((?:\\.|[^)\\])*\)?|\{(?:\\.|[^{}\\]|\{[^{}]*\}?)*\}?)"""
    r"""|/(?![\s=])(?:\\.|[^/\\\n])+(?:/[a-z]*)?"""
    r"""|[A-Za-z_]\w*[?!]?:(?!:)|::|:[A-Za-z_]\w*[?!]?|=>|&&|\|\||\*\*|[A-Za-z_]\w*[?!]?|\w+|\n|[^\s]""", re.S | re.M)
RUBY_LABEL = re.compile(r"[A-Za-z_]\w*[?!]?:")
RUBY_NAME = re.compile(r"[A-Za-z_]\w*[?!]?")
RUBY_CONTINUES = {",", "=>", "&&", "||", "+", ".", "=", "?", "(", "[", "{"}
RUBY_OPENS = {"if", "unless", "case", "while", "until", "for", "begin", "def", "class", "module"}
RAILS_VERBS = {"get", "post", "put", "patch", "delete"}
# blocks that leave the paths inside them as they are
RAILS_TRANSPARENT = {"constraints", "defaults", "controller", "devise_scope", "as", "authenticate",
                     "authenticated", "unauthenticated"}
# ActiveSupport's own rules, the last one that matches first: /people/:person_id/addresses/:address_id
RAILS_SINGULAR = [(re.compile(rule, re.I), to) for rule, to in (
    (r"\b(equipment|information|rice|money|species|series|fish|sheep|jeans|police)\Z", r"\1"),
    (r"(zombie|move|sex)(s|es)\Z", r"\1"), (r"(child)ren\Z", r"\1"), (r"(m)en\Z", r"\1an"), (r"(p)eople\Z", r"\1erson"),
    (r"(database)s\Z", r"\1"), (r"(quiz)zes\Z", r"\1"), (r"(matr)ices\Z", r"\1ix"), (r"(vert|ind)ices\Z", r"\1ex"),
    (r"^(ox)en", r"\1"), (r"(alias|status)(es)?\Z", r"\1"), (r"(octop|vir)(us|i)\Z", r"\1us"), (r"^(a)x[ie]s\Z", r"\1xis"),
    (r"(cris|test)(is|es)\Z", r"\1is"), (r"(shoe)s\Z", r"\1"), (r"(o)es\Z", r"\1"), (r"(bus)(es)?\Z", r"\1"),
    (r"^(m|l)ice\Z", r"\1ouse"), (r"(x|ch|ss|sh)es\Z", r"\1"), (r"(m)ovies\Z", r"\1ovie"), (r"(s)eries\Z", r"\1eries"),
    (r"([^aeiouy]|qu)ies\Z", r"\1y"), (r"([lr])ves\Z", r"\1f"), (r"(tive|hive)s\Z", r"\1"), (r"([^f])ves\Z", r"\1fe"),
    (r"(analy|ba|diagno|parenthe|progno|synop|the)(sis|ses)\Z", r"\1sis"), (r"([ti])a\Z", r"\1um"),
    (r"(n)ews\Z", r"\1ews"), (r"(ss)\Z", r"\1"), (r"s\Z", ""))]

RailsResource = collections.namedtuple("RailsResource", "path param nested_param single")
# path: the prefix here; level: the block this is directly in, as Rails names it; resource: the closest one;
# actions: a scope's own only and except; renamed: path_names changes the words new and edit
RailsScope = collections.namedtuple("RailsScope", "path level resource actions renamed shallow shallow_path",
                                    defaults=("/", None, None, None, False, False, "/"))


def _rails_join(prefix, path):
    return "/" + "/".join(p for p in f"{prefix}/{path}".split("/") if p)


def _rails_literal(tokens):
    """A literal string's or symbol's value, else None."""
    if len(tokens) != 1:
        return None
    text = tokens[0]
    if text[0] == ":" and len(text) > 1 and text != "::":
        text = text[1:]
        if text[0] not in "\"'":
            return text
    if len(text) < 2 or text[0] not in "\"'" or text[-1] != text[0] or "\\" in text or (text[0] == '"' and "#{" in text):
        return None
    return text[1:-1]


def _rails_names(tokens):
    """The names in :a, [:a, "b"] or %i[a b], else None."""
    if len(tokens) == 1 and re.match(r"%[iIwW]", tokens[0]):
        return None if "#{" in tokens[0] else tokens[0][3:-1].split()
    if len(tokens) >= 2 and tokens[0] == "[" and tokens[-1] == "]":
        names = [_rails_literal([t]) for t in tokens[1:-1] if t not in (",", "\n")]
    else:
        names = [_rails_literal(tokens)]
    return None if None in names else names


def _rails_actions(options):
    """The actions that only: and except: name, each None when it isn't given; None when neither is. Computed
    ones serve nothing, as nobody can tell which they are."""
    given = [_rails_names(options[k]) if k in options else None for k in ("only", "except")]
    if any(k in options and names is None for k, names in zip(("only", "except"), given)):
        return frozenset(), None
    only, but = (None if names is None else frozenset(names) for names in given)
    return None if only is None and but is None else (only, but)


def _rails_arguments(tokens):
    """A call's arguments: (positional ones, options by name), each a list of tokens. Options is None when
    a splat hides some of them. "path" => "to" is a positional path."""
    if len(tokens) >= 2 and tokens[0] == "(" and tokens[-1] == ")":
        tokens = tokens[1:-1]
    parts, depth = [[]], 0
    for t in tokens:
        if t in ("(", "[", "{", "do"):
            depth += 1
        elif t in (")", "]", "}", "end"):
            depth -= 1
        if t == "," and not depth:
            parts.append([])
        elif t != "\n" or depth:
            parts[-1].append(t)
    args, options = [], {}
    for part in filter(None, parts):
        if part[0] == "**":
            options = None
        elif RUBY_LABEL.fullmatch(part[0]):
            if options is not None:
                options[part[0][:-1]] = part[1:]
        elif len(part) > 2 and part[1] == "=>" and part[0][0] == ":":
            if options is not None:
                options[part[0][1:]] = part[2:]
        else:
            args.append(part[:1] if len(part) > 2 and part[1] == "=>" else part)
    return args, options


def _rails_enter(scope, level):
    """The scope inside a resource's member, collection, nested or new block; None outside a resource."""
    r = scope.resource
    if r is None or (level == "new" and scope.renamed):
        return None
    tail = {"collection": r.path, "new": r.path + "/new", "member": r.path if r.single else f"{r.path}/:{r.param}",
            "nested": r.path if r.single else f"{r.path}/:{r.nested_param}"}[level]
    prefix = scope.shallow_path if scope.shallow and not r.single and level in ("member", "nested") else scope.path
    return scope._replace(path=_rails_join(prefix, tail), level=level)


def _rails_route(scope, name, symbol, on=None):
    """The path of get "name" or get :name in a scope, else None."""
    level = on or {"resources": "nested", "resource": "member"}.get(scope.level)
    if level:
        scope = _rails_enter(scope, level)
    if scope is None:
        return None
    if symbol and scope.level in ("member", "collection", "new") and \
            name in ("index", "create", "new", "show", "update", "destroy"):
        return scope.path
    return _rails_join(scope.path, name)


def _rails_paths(path):
    """The paths a route answers at: each optional part, as in /top(/:length), left out and put in. (.:format)
    is always left out."""
    paths = [re.sub(r"\(\.:?\w+\)", "", path)]
    if paths[0].count("(") > 3:
        return []
    while "(" in paths[0]:
        parts = [re.fullmatch(r"(.*?)\(([^()]*)\)(.*)", p, re.S) for p in paths]
        if None in parts:
            return []
        paths = [p for m in parts for p in (m[1] + m[3], m[1] + m[2] + m[3])]
    return [] if any(")" in p for p in paths) else [_rails_join("", p) for p in paths]


def _rails_resources(scopes, single, args, options, api_only):
    """The routes of resources or resource, as (method, path) pairs, and the scopes inside its block."""
    names = [_rails_literal(a) for a in args]
    options = options if options is not None else {"path": []}
    given = {k: _rails_literal(options[k]) for k in ("path", "param", "as") if k in options}
    if None in names or None in given.values() or "shallow_path" in options or \
            options.get("shallow", ["true"]) not in (["true"], ["false"]):
        return [], []
    routes, inside = [], []
    every = ("index", "create", "new", "show", "update", "destroy", "edit")[single:]
    own = _rails_actions(options)
    for scope in scopes:
        only, but = own or scope.actions or (None, None)
        served = [a for a in every if (only is None or a in only) and a not in (but or ())]
        if api_only and "only" not in options:   # an API app has no forms, unless a resource asks for them
            served = [a for a in served if a not in ("new", "edit")]
        if scope.level in ("resources", "resource"):
            scope = _rails_enter(scope, "nested")
        scope = scope._replace(level="resource" if single else "resources",
                               renamed=scope.renamed or "path_names" in options,
                               shallow=options["shallow"] == ["true"] if "shallow" in options else scope.shallow)
        for name in names:
            param, singular = given.get("param", "id"), given.get("as", name)
            for rule, to in RAILS_SINGULAR:
                if rule.search(singular):
                    singular = rule.sub(to, singular)
                    break
            block = scope._replace(resource=RailsResource(given.get("path", name), param, f"{singular}_{param}", single))
            inside.append(block)
            collection, member = _rails_enter(block, "collection").path, _rails_enter(block, "member").path
            for action in served:
                if action in ("new", "edit"):
                    if not scope.renamed:
                        routes.append(("GET", _rails_join(collection if action == "new" else member, action)))
                elif action == "create":
                    routes.append(("POST", collection))
                elif action == "update":
                    routes += [("PATCH", member), ("PUT", member)]
                else:
                    routes.append(("DELETE" if action == "destroy" else "GET", collection if action == "index" else member))
    return routes, inside


def _rails_block(call, scopes, args, options):
    """The scopes inside the block of a call that isn't resources; [] when its paths can't be known."""
    if call in RAILS_TRANSPARENT:
        return scopes
    if call in ("member", "collection", "new", "nested"):
        return [s for s in (_rails_enter(s, call) for s in scopes) if s]
    if call == "shallow":
        return [s._replace(shallow=True) for s in scopes]
    if call == "with_options" and options is not None and \
            not {"path", "only", "except", "param", "on", "via", "as", "shallow", "path_names"} & set(options):
        return scopes
    if call not in ("scope", "namespace") or options is None or "shallow_path" in options or \
            options.get("shallow", ["true"]) not in (["true"], ["false"]):
        return []
    if call == "namespace":
        path = _rails_literal(args[0]) if len(args) == 1 else None
        if path is None:
            return []
    else:
        names = [_rails_names(a) for a in args]
        if None in names:
            return []
        path = "/".join(n for group in names for n in group)
    if "path" in options and not (call == "scope" and args):
        path = "" if options["path"] == ["nil"] else _rails_literal(options["path"])
        if path is None:
            return []
    inside = []
    for s in scopes:
        if call == "namespace" and s.level in ("resources", "resource"):
            s = _rails_enter(s, "nested")
        s = s._replace(path=_rails_join(s.path, path), renamed=s.renamed or "path_names" in options)
        if s.level != "nested" or call == "namespace":
            s = s._replace(shallow_path=_rails_join(s.shallow_path, path))
        if "shallow" in options:
            s = s._replace(shallow=options["shallow"] == ["true"])
        if "only" in options or "except" in options:
            s = s._replace(actions=_rails_actions(options))
        inside.append(s)
    return inside


def _rails_statement(words, i, after=False):
    """Read one statement from words[i]: its tokens without a trailing condition, the index after it, and
    "do" or "{" when it opens a block. `after` reads past what follows an end, as in `end if x`."""
    head, open_, prev, trailing = [], [], None, after
    call = False     # the bracket just closed belongs to the first name: scope(...) {
    while i < len(words):
        t = words[i]
        keyword = prev != "."
        if not open_:
            if t == ";" or (t == "\n" and prev not in RUBY_CONTINUES and words[i + 1:i + 2] != ["."]
                            and not (prev and RUBY_LABEL.fullmatch(prev))):
                return head, i + 1, None
            if t == "do" and keyword:
                return head, i + 1, "do"
            if t == "{" and (call or prev == "draw" or (len(head) == 1 and RUBY_NAME.fullmatch(prev))):
                return head, i + 1, "{"
            if t == "}" or (t == "end" and keyword):
                return head, i, None
            if t in ("if", "unless", "while", "until", "rescue") and prev and keyword and prev not in RUBY_CONTINUES:
                trailing = True
        if t in ("(", "[", "{") or (t == "do" and keyword) or \
                (t in RUBY_OPENS and prev in ("\n", ";", "do", "{", "(", "=", ",", "|", "=>")):
            open_.append(len(head))
        elif open_ and (t in (")", "]", "}") or (t == "end" and keyword)):
            call = open_.pop() == 1 and t == ")" and not open_
        else:
            call = False
        if not trailing:
            head.append(t)
        prev = t
        i += 1
    return head, i, None


def _rails_source(text, rel):
    """A routes file's tokens, where each starts, and a function from a token's index to its "file:line"."""
    words, starts = [], []
    for m in RUBY_TOKEN.finditer(text):
        if m[0].startswith(("#", "=begin", "\\\n")) or (m[0] == "\n" and words[-1:] == ["\n"]):
            continue
        words.append(m[0])
        starts.append(m.start())
    line_of = _line_of(text)
    return words, starts, lambda i: f"{rel}:{line_of(starts[i])}"


def _rails_read(source, start, end, scopes, api_only, concerns):
    """The routes that tokens start to end of a source declare in these scopes, and what they reuse there:
    [("draw" or "concerns", name, scopes)]. A concern declared here is added to `concerns`, as its tokens."""
    words, _, cite = source
    rows, reused = [], []
    scopes, blocks, i = list(scopes), [], start
    opened = {}      # how deep a concern's block is -> (its name, its first token)
    while i < end:
        word, start = words[i], i
        if word in ("\n", ";", "else"):
            i += 1
            continue
        if word in ("end", "}"):
            if blocks:
                scopes = blocks.pop()
                if len(blocks) in opened:
                    name, first = opened.pop(len(blocks))
                    concerns[name] = (source, first, i)
            i = _rails_statement(words, i + 1, after=True)[1]
            if words[i - 1] == "do":
                blocks.append(scopes)
                scopes = []
            continue
        if word in ("elsif", "when", "in", "rescue", "ensure"):
            i = _rails_statement(words, i + 1, after=True)[1]
            continue
        if word in RUBY_OPENS:
            blocks.append(scopes)
            if word not in ("if", "unless", "case", "begin"):
                scopes = []
            if word != "begin":
                i = _rails_statement(words, i + 1, after=True)[1]
            else:
                i += 1
            continue
        head, i, block = _rails_statement(words, i)
        i = max(i, start + 1)
        inside = []
        if head[-3:] == ["routes", ".", "draw"] and block:
            if not any(w.endswith("Engine") for w in head):   # an engine's paths start where it is mounted
                inside = [RailsScope()]
        elif scopes and head and RUBY_NAME.fullmatch(head[0]) and head[1:2] not in (["."], ["="]):
            call, where = head[0], cite(start)
            args, options = _rails_arguments(head[1:])
            found = []
            if call in ("resources", "resource"):
                found, inside = _rails_resources(scopes, call == "resource", args, options, api_only)
                reused += [("concerns", name, inside) for name in _rails_names((options or {}).get("concerns", [])) or ()]
            elif call == "root":
                for s in scopes:
                    s = _rails_enter(s, "collection") if s.level == "resources" else s
                    found.append(("GET", _rails_route(s, "", False)))
            elif call in RAILS_VERBS or call == "match":
                options = options or {}
                methods, on = [call.upper()], None
                if call == "match":
                    methods = [v.upper() for v in _rails_names(options.get("via", [])) or []]
                    methods = ["ANY" if v == "ALL" else v for v in methods if v == "ALL" or v.lower() in RAILS_VERBS]
                if "on" in options:
                    on = _rails_literal(options["on"])
                    if on not in ("member", "collection", "new"):
                        args = []
                for arg in args:
                    name, symbol = _rails_literal(arg), arg[0][0] == ":"
                    if symbol and "path" in options:
                        name, symbol = _rails_literal(options["path"]), False
                    if name is not None:
                        found += [(m, _rails_route(s, name, symbol, on)) for s in scopes for m in methods]
            elif call in ("draw", "concerns") and not block:
                reused += [(call, name, scopes) for a in args for name in _rails_names(a) or ()]
            elif call == "concern" and block and args and _rails_literal(args[0]):
                opened[len(blocks)] = (_rails_literal(args[0]), None)
            elif block:
                inside = _rails_block(call, scopes, args, options)
            rows += [(m, p, where) for m, path in found if path for p in _rails_paths(path)]
        if block:
            blocks.append(scopes)
            # resources :a, :b repeats its block for each: nested far enough, that has no end
            scopes = inside if len(inside) <= 16 and all(len(s.path) < 1000 for s in inside) else []
            if words[i:i + 1] == ["|"]:
                i += 1
                while i < len(words) and words[i] not in ("|", "\n"):
                    i += 1
                i += 1
            if len(blocks) - 1 in opened and opened[len(blocks) - 1][1] is None:
                opened[len(blocks) - 1] = (opened[len(blocks) - 1][0], i)
    return rows, reused


def _collect_rails(text, rel, api_only=False, drawn=lambda name: None):
    """The routes of a Rails app's routes file. `drawn` gives the (text, path) of a file it draws, or None.
    A drawn file or a concern is read again for each place that uses it: once for each version of an API, say."""
    rows, concerns, sources, uses = [], {}, {}, []
    files = collections.deque([(_rails_source(text, rel), ())])
    reads, budget = collections.Counter(), 1000000   # characters of concerns to read, in all
    while files or uses:
        if files:
            source, scopes = files.popleft()
            found, reused = _rails_read(source, 0, len(source[0]), scopes, api_only, concerns)
        else:   # once every file is read, as a drawn one can declare the concerns
            name, scopes = uses.pop()
            if name not in concerns:
                continue
            source, first, last = concerns[name]
            budget -= source[1][last] - source[1][first] + 20
            if budget < 0:                # concerns that use each other have no end
                break
            found, reused = _rails_read(source, first, last, scopes, api_only, concerns)
        rows += found
        for how, name, scopes in reused:
            if how == "concerns":
                uses.append((name, scopes))
            elif reads[name] < 4:         # ends files that draw each other
                reads[name] += 1
                if name not in sources:
                    file = drawn(name)
                    sources[name] = file and _rails_source(*file)
                if sources[name]:
                    files.append((sources[name], scopes))
    return rows


def _rails_app(checkout, routes_file):
    """The routes of an app's config/routes.rb and of the config/routes/ files it draws."""
    config = os.path.dirname(routes_file)

    def read(path):
        if not os.path.isfile(path) or os.path.islink(path):
            return ""
        with open(path, encoding="utf-8", errors="replace") as stream:
            return stream.read()

    def drawn(name):
        if re.fullmatch(r"\w[\w/-]*", name):
            path = os.path.join(config, "routes", *name.split("/")) + ".rb"
            return read(path), os.path.relpath(path, checkout).replace(os.sep, "/")
    api_only = re.search(r"^[ \t]*config\.api_only[ \t]*=[ \t]*true\b", read(os.path.join(config, "application.rb")), re.M)
    return _collect_rails(read(routes_file), os.path.relpath(routes_file, checkout).replace(os.sep, "/"),
                          api_only is not None, drawn)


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
    for f in sorted(walk(base, (".rb",))):
        app = "/" + os.path.relpath(f, checkout).replace(os.sep, "/")
        if app.endswith("/config/routes.rb") and "/spec/" not in app:   # a gem's tests keep a whole app there
            rows.extend(_rails_app(checkout, f))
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
    rows.extend(_aspnet_app(checkout, base))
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
    return sorted(set(rows), key=lambda r: (r[1], r[0], r[2]))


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
