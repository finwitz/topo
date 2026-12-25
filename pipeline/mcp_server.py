"""Topo's maps for coding agents: a Model Context Protocol (MCP) server, read only, standard library only.

usage: python3 -I pipeline/mcp_server.py            (an MCP client starts it and talks over stdin and stdout)

Any MCP client (Claude Code, Codex, Cursor, Gemini CLI and others) can ask a finished map what owns a
file, what a box does, what calls it and what it calls, how a request flows through the system, and
what the analysis found. topo_changes reads a change in git (the work in progress, or a branch) and
says which boxes it touches and what depends on them (changes.py). When the map has a Features view (features.json), every box answer also names
the features it builds, and topo_features reads the feature tree and the reference list's score. It
never makes or changes a map (the map skill does that), never writes anything in a repository and runs
nothing there but git, to read it.

Maps it serves: every folder holding a topo.config.json in ~/topo-maps/, in Topo's own maps/ (the
example), and in each folder of $TOPO_MAPS (a list separated like PATH, of maps or of folders of maps).
A map without topo-data.json, or with one older than its sources, is built first (build.py, with the
page written to a temporary file, so its dist/ is left as it is).

When the agent names no map and there are several, the server picks the one whose clone holds one of
the client's workspace roots (asked for with roots/list when the client offers them, and again when
they change), else the one whose clone holds the folder the client started it in.

Every answer gives the commit the map was read at. A box describes the code at that commit, so the
answers say so when a clone on this machine has moved on since, and agents read the cited lines before
relying on a box.
"""
import glob
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)   # -I leaves the script's folder off the path
import changes  # noqa: E402

TOPO = os.path.dirname(HERE)
VERSION = "0.5.1"
SOURCES = ("topo.config.json", "skeleton.json", "flows.json", "features.json")

INSTRUCTIONS = """Topo maps are zoomable maps of software systems read from their code: applications, subsystems,
modules and files, down to functions, with the connections between them (calls, requests, reads, writes),
guided flows and an analysis. Every box cites files and lines at the commit the map was read at.

Use topo_owner first when you are working on a file: it says which box owns it and what that part of the
system is. topo_box explains a box and lists its connections; topo_connections follows them further
(what depends on this, what it depends on); topo_changes reads the change you're making from git and says
which boxes it touches and what depends on them, other applications included: ask it before you commit or
open a pull request, and when you review one; topo_find searches by name; topo_flow walks a request through
the system. A map with a Features view also says what the product does: topo_owner and topo_box name the
features a box builds, and topo_features lists the features (built, partial or documents only) and how
a roadmap or feature list scores against the code. A box describes the code at the map's commit: when an
answer says the clone has moved on, read the cited lines before relying on it."""


# ---------------------------------------------------------------------------------------------- maps

def map_folders():
    roots = [os.path.expanduser("~/topo-maps"), os.path.join(TOPO, "maps")]
    roots += [os.path.expanduser(p) for p in os.environ.get("TOPO_MAPS", "").split(os.pathsep) if p]
    found = {}
    for r in roots:
        candidates = [r] if os.path.exists(os.path.join(r, "topo.config.json")) else sorted(glob.glob(os.path.join(r, "*")))
        for c in candidates:
            if os.path.exists(os.path.join(c, "topo.config.json")):
                found.setdefault(os.path.realpath(c), None)
    return list(found)


def stale(folder):
    data = os.path.join(folder, "topo-data.json")
    if not os.path.exists(data):
        return True
    newest = max([os.path.getmtime(f) for f in glob.glob(os.path.join(folder, "parts", "*.json"))]
                 + [os.path.getmtime(os.path.join(folder, s)) for s in SOURCES if os.path.exists(os.path.join(folder, s))]
                 or [0])
    return newest > os.path.getmtime(data)


class Map:
    def __init__(self, folder):
        self.folder = folder
        self.name = os.path.basename(folder)
        if stale(folder) and glob.glob(os.path.join(folder, "parts", "*.json")):
            with tempfile.TemporaryDirectory() as t:
                r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "build.py"), folder,
                                    "--out", os.path.join(t, "index.html")], capture_output=True, text=True, encoding="utf-8")
            if r.returncode:
                raise ToolError(f"map {self.name} doesn't build: {(r.stderr or r.stdout).strip()[-400:]}")
        data_path = os.path.join(folder, "topo-data.json")
        if not os.path.exists(data_path):
            raise ToolError(f"map {self.name} has no slices yet (no parts/*.json)")
        self.mtime = os.path.getmtime(data_path)
        with open(data_path, encoding="utf-8") as f:
            data = json.load(f)
        self.meta = data["meta"]
        self.nodes = {n["id"]: n for n in data["nodes"]}
        self.edges = data["edges"]
        self.flows = data.get("flows", [])
        self.children = {}
        for n in data["nodes"]:
            self.children.setdefault(n.get("parent"), []).append(n["id"])
        self.out, self.into = {}, {}
        for e in self.edges:
            self.out.setdefault(e["from"], []).append(e)
            self.into.setdefault(e["to"], []).append(e)
        # the Features view, when the map has one: build.py embeds features.json with each feature's status
        self.features = {f["id"]: f for f in data.get("features", [])}
        self.reference = data.get("reference")
        self.fkids, self.cited_by = {}, {}   # feature -> its sub-features; box -> the features citing it
        for f in data.get("features", []):
            self.fkids.setdefault(f.get("parent"), []).append(f["id"])
            for i in dict.fromkeys((f.get("entry") or []) + (f.get("boxes") or [])):
                self.cited_by.setdefault(i, []).append(f["id"])
        try:
            with open(os.path.join(folder, "clones.json"), encoding="utf-8") as f:
                self.clones = {k: os.path.expanduser(v) for k, v in json.load(f).items()}
        except (OSError, ValueError):
            self.clones = {}
        self.repos = self.meta.get("repos", [])

    # where a path lives: its repository, its file in that repository, a link and the local clone
    def repo_for(self, path):
        with_prefix = [r for r in self.repos if r.get("prefix") and path.startswith(r["prefix"])]
        if with_prefix:
            return max(with_prefix, key=lambda r: len(r["prefix"]))
        plain = [r for r in self.repos if not r.get("prefix")]
        return plain[0] if len(plain) == 1 else None

    def locate(self, cited):
        m = re.match(r"^(.*?)(?::(\d+)(?:-(\d+))?)?$", cited)
        path, a, b = m.group(1), m.group(2), m.group(3)
        out = {"path": cited}
        repo = self.repo_for(path)
        if not repo:
            return out
        file = path[len(repo.get("prefix") or ""):]
        clone = self.clones.get(repo.get("key"))
        if clone:
            out["local"] = os.path.join(clone, file) + (f":{a}" + (f"-{b}" if b else "") if a else "")
        url, commit = repo.get("url"), repo.get("commit")
        if url and commit:
            host = repo.get("host") or ("bitbucket" if "bitbucket.org" in url else "gitlab" if "//gitlab." in url else "github")
            if host == "bitbucket":
                out["url"] = f"{url}/src/{commit}/{file}" + (f"#lines-{a}" + (f":{b}" if b else "") if a else "")
            else:
                lines = f"#L{a}" + ((("-" if host == "gitlab" else "-L") + b) if b else "") if a else ""
                out["url"] = f"{url}{'/-' if host == 'gitlab' else ''}/blob/{commit}/{file}{lines}"
        return out

    def drift(self):
        """Per repository: the commit the map read, and how far a clone on this machine has moved since."""
        out = []
        for r in self.repos:
            item = {"repository": r.get("name") or r.get("key"), "mapped_at": (r.get("commit") or "")[:12] or None}
            clone = self.clones.get(r.get("key"))
            if clone and r.get("commit") and os.path.isdir(clone):
                try:
                    n = subprocess.run(["git", "-C", clone, "rev-list", "--count", f"{r['commit']}..HEAD"],
                                       capture_output=True, text=True, timeout=10, encoding="utf-8")
                    if n.returncode == 0:
                        item["clone_commits_since"] = int(n.stdout.strip())
                except (OSError, subprocess.TimeoutExpired, ValueError):
                    pass
            out.append(item)
        return out

    def brief(self, nid):
        n = self.nodes.get(nid)
        if not n:
            return {"id": nid}
        out = {"id": nid, "name": n.get("name"), "kind": n.get("kind")}
        if n.get("paths"):
            out["at"] = n["paths"][0]
        return out

    def trail(self, nid):
        names, n = [], self.nodes.get(nid)
        while n and n.get("parent") in self.nodes:
            n = self.nodes[n["parent"]]
            names.append(n.get("name") or n["id"])
        return " > ".join(reversed(names))

    def above(self, nid):
        """The boxes a box sits in, nearest first"""
        out, x = [], self.nodes.get(nid, {}).get("parent")
        while x in self.nodes and x != nid and x not in out:
            out.append(x)
            x = self.nodes[x].get("parent")
        return out

    def subtree(self, nid):
        seen, stack = set(), [nid]
        while stack:
            x = stack.pop()
            if x not in seen:
                seen.add(x)
                stack += self.children.get(x, [])
        return seen

    # ---------- features
    def feature_trail(self, fid):
        names, f = [], self.features.get(fid)
        while f and f.get("parent") in self.features:
            f = self.features[f["parent"]]
            names.append(f.get("name") or f["id"])
        return " > ".join(reversed(names))

    def feature_brief(self, fid):
        f = self.features[fid]
        out = {"id": fid, "name": f.get("name"), "status": f.get("status")}
        if self.feature_trail(fid):
            out["in"] = self.feature_trail(fid)
        return out

    def features_of(self, nid):
        """The features a box builds: those citing it, then those citing a box it sits in (nearest first),
        then those citing boxes inside it (most boxes first). A feature owns the boxes it cites and
        everything inside them, as its status does (features.py)."""
        out, seen, x, up = [], set(), nid, set()
        while x in self.nodes and x not in up:
            up.add(x)
            for fid in self.cited_by.get(x, []):
                if fid not in seen:
                    seen.add(fid)
                    out.append(self.feature_brief(fid) | ({"cites": "this box"} if x == nid else
                                                          {"cites": "a box it sits in", "via": self.brief(x)}))
            x = self.nodes[x].get("parent")
        inside = {}
        for y in self.subtree(nid) - {nid}:
            for fid in self.cited_by.get(y, []):
                if fid not in seen:
                    inside[fid] = inside.get(fid, 0) + 1
        for fid, k in sorted(inside.items(), key=lambda kv: -kv[1]):
            out.append(self.feature_brief(fid) | {"cites": f"{k} box{'es' if k > 1 else ''} inside it"})
        return out


class ToolError(Exception):
    pass


CACHE = {}
# The client's workspace roots, when it offers them: None until it answers roots/list. Codex starts
# plugin servers in the plugin's own folder, so there its roots are the only sign of the project.
CLIENT = {"roots": None, "offers_roots": False, "asked": 0}
OUTGOING = []   # requests to the client, written after the reply to the message being handled


def root_paths(roots):
    """Local folders from roots/list's answer: file: URIs only."""
    out = []
    for r in roots or []:
        uri = urllib.parse.urlparse(r.get("uri") or "") if isinstance(r, dict) else None
        if uri and uri.scheme == "file":
            out.append(urllib.request.url2pathname(uri.path))   # it decodes %20 and the like
    return out


def ask_roots():
    if CLIENT["offers_roots"]:
        CLIENT["asked"] += 1
        OUTGOING.append({"jsonrpc": "2.0", "id": f"topo-roots-{CLIENT['asked']}", "method": "roots/list"})


def places():
    """Where the client works: its workspace roots, then the folder it started this server in"""
    return root_paths(CLIENT["roots"]) + [os.getcwd()]


def here_map(folders, at=None):
    """The map whose clone holds one of these folders (the client's, unless told), if one does."""
    clones = {}
    for f in folders:
        try:
            with open(os.path.join(f, "clones.json"), encoding="utf-8") as fh:
                clones[f] = [os.path.realpath(os.path.expanduser(v)) + os.sep for v in json.load(fh).values()]
        except (OSError, ValueError):
            continue
    for place in at or places():
        place = os.path.realpath(os.path.expanduser(place)) + os.sep
        for f, cs in clones.items():
            if any(place.startswith(c) for c in cs):
                return f
    return None


def load(name=None, box=None):
    """The map called name (its folder's name, or a path to it). With no name: the map holding the box
    (or flow, or feature) asked about when only one does, else the map whose clone holds a workspace root
    of the client's or the folder it started the server in, else the only map."""
    folders = map_folders()
    if not name and len(folders) > 1:
        if box:
            having = [f for f in folders if box in load(f).nodes or box in load(f).features
                      or any(x["id"] == box for x in load(f).flows)]
            if len(having) == 1:
                return load(having[0])
        here = here_map(folders)
        if here:
            return load(here)
    if name:
        path = os.path.realpath(os.path.expanduser(name))
        pick = [f for f in folders if os.path.basename(f) == name or f == path]
        if not pick and os.path.exists(os.path.join(path, "topo.config.json")):
            pick = [path]
        if not pick:
            raise ToolError(f"no map called {name!r}; topo_maps lists them")
        folder = pick[0]
    elif len(folders) == 1:
        folder = folders[0]
    else:
        raise ToolError("several maps: name one (topo_maps lists them)" if folders else
                        "no maps found in ~/topo-maps, Topo's maps/ or $TOPO_MAPS; make one with Topo's map skill")
    m = CACHE.get(folder)
    data = os.path.join(folder, "topo-data.json")
    if not m or stale(folder) or not os.path.exists(data) or os.path.getmtime(data) != m.mtime:
        m = CACHE[folder] = Map(folder)
    return m


# --------------------------------------------------------------------------------------------- tools

def edge_view(m, e, side):
    other = e["to"] if side == "out" else e["from"]
    item = {"kind": e.get("kind"), "label": e.get("label"), side == "out" and "to" or "from": m.brief(other)}
    if e.get("evidence"):
        item["evidence"] = e["evidence"]
    return item


def tool_maps(args):
    out = []
    for f in map_folders():
        try:
            with open(os.path.join(f, "topo.config.json"), encoding="utf-8") as fh:
                cfg = json.load(fh)
        except (OSError, ValueError):
            continue
        item = {"map": os.path.basename(f), "title": cfg.get("title"), "folder": f,
                "repositories": [{k: r.get(k) for k in ("name", "url", "prefix") if r.get(k)}
                                 | {"mapped_at": (r.get("commit") or "")[:12] or None} for r in cfg.get("repos", [])],
                "page": os.path.join(f, "dist", "index.html")}
        try:
            with open(os.path.join(f, "clones.json"), encoding="utf-8") as fh:
                item["clones"] = sorted(os.path.expanduser(v) for v in json.load(fh).values())
        except (OSError, ValueError):
            pass
        try:
            with open(os.path.join(f, "features.json"), encoding="utf-8") as fh:
                doc = json.load(fh)
            feats = doc.get("features") or []
            parents = {x.get("parent") for x in feats}
            item["features_view"] = {"areas": sum(1 for x in feats if not x.get("parent")),
                                     "features": sum(1 for x in feats if x["id"] not in parents)}   # as the viewer counts them
            if (doc.get("reference") or {}).get("items"):
                item["features_view"]["reference"] = doc["reference"].get("name", "Reference list")
        except (OSError, ValueError, AttributeError, KeyError):
            pass
        out.append(item)
    return {"maps": out}


def score(n, words):
    hay = {"name": (n.get("name") or "").lower(), "id": n["id"].lower(), "summary": (n.get("summary") or "").lower(),
           "paths": " ".join(n.get("paths") or []).lower(), "detail": (n.get("detail") or "").lower()}
    s = 0
    for w in words:
        if w == hay["name"] or hay["id"].endswith("#" + w) or hay["id"].endswith("." + w):
            s += 12
        elif w in hay["name"]:
            s += 6
        elif w in hay["id"]:
            s += 4
        elif w in hay["summary"] or w in hay["paths"]:
            s += 2
        elif w in hay["detail"]:
            s += 1
        else:
            return 0
    return s


def tool_find(args):
    m = load(args.get("map"))
    words = [w for w in re.split(r"\s+", (args.get("query") or "").lower().strip()) if w]
    if not words:
        raise ToolError("query is empty")
    kind = args.get("kind")
    hits = sorted(((score(n, words), n) for n in m.nodes.values() if not kind or n.get("kind") == kind),
                  key=lambda x: -x[0])
    limit = int(args.get("limit") or 15)
    return {"map": m.name, "results": [m.brief(n["id"]) | {"summary": n.get("summary"), "in": m.trail(n["id"])}
                                       for s, n in hits if s > 0][:limit]}


def tool_box(args):
    m = load(args.get("map"), args.get("id"))
    nid = args.get("id") or ""
    n = m.nodes.get(nid)
    if not n:
        close = [x for x in m.nodes if x.endswith(nid) or nid in x][:8]
        raise ToolError(f"no box {nid!r} in {m.name}" + (f"; close: {', '.join(close)}" if close else "; try topo_find"))
    out = {"map": m.name, "id": nid, "in": m.trail(nid)}
    for k in ("name", "kind", "summary", "detail", "signature", "status", "source", "tech", "facts", "code"):
        if n.get(k):
            out[k] = n[k]
    out["paths"] = [m.locate(p) for p in n.get("paths", [])]
    kids = m.children.get(nid, [])
    if kids:
        out["children"] = [m.brief(c) for c in kids[:60]] + ([{"more": len(kids) - 60}] if len(kids) > 60 else [])
    limit = int(args.get("limit") or 25)
    out["calls_out"] = [edge_view(m, e, "out") for e in m.out.get(nid, [])][:limit]
    out["calls_in"] = [edge_view(m, e, "in") for e in m.into.get(nid, [])][:limit]
    flows = [f for f in m.flows if any(s["node"] == nid for s in f.get("steps", []))]
    if flows:
        out["flows"] = [{"id": f["id"], "name": f.get("name")} for f in flows]
    feats = m.features_of(nid)
    if feats:
        out["features"] = feats[:20] + ([{"more": len(feats) - 20}] if len(feats) > 20 else [])
    out["mapped_at"] = m.drift()
    return out


def tool_owner(args):
    raw = (args.get("path") or "").strip()
    if not raw:
        raise ToolError("path is empty")
    line = args.get("line")
    m_line = re.match(r"^(.*?):(\d+)$", raw)
    if m_line and line is None:
        raw, line = m_line.group(1), int(m_line.group(2))
    candidates = []   # (map, path as the map cites it)
    maps = [load(args["map"])] if args.get("map") else [load(f) for f in map_folders()]
    absolute = os.path.isabs(os.path.expanduser(raw))
    for m in maps:
        if absolute:
            real = os.path.realpath(os.path.expanduser(raw))
            for r in m.repos:
                clone = m.clones.get(r.get("key"))
                if clone and (real + os.sep).startswith(os.path.realpath(clone) + os.sep):
                    candidates.append((m, (r.get("prefix") or "") + os.path.relpath(real, os.path.realpath(clone)).replace(os.sep, "/")))
        else:
            rel = raw.lstrip("./")
            candidates.append((m, rel))
            for r in m.repos:
                if r.get("prefix") and not rel.startswith(r["prefix"]):
                    candidates.append((m, r["prefix"] + rel))
    results = []
    for m, path in candidates:
        best, spans = [], []
        for n in m.nodes.values():
            for p in n.get("paths", []):
                mm = re.match(r"^(.*?)(?::(\d+)(?:-(\d+))?)?$", p)
                f, a, b = mm.group(1), mm.group(2), mm.group(3)
                if f.endswith("/") and path.startswith(f):
                    best.append((1, len(f), n["id"]))
                elif f == path:
                    if a:
                        spans.append((int(a), int(b) if b else None, n["id"]))
                    else:
                        best.append((3, 0, n["id"]))
        # a box citing only its first line runs until the next box that starts in the file
        starts = sorted({lo for lo, _, _ in spans})
        for lo, hi, nid in spans:
            if hi is None:
                later = [x for x in starts if x > lo]
                hi = later[0] - 1 if later else 10 ** 9
            if line is None:
                best.append((2, 0, nid))
            elif lo <= int(line) <= hi:
                best.append((4, -(hi - lo), nid))
            else:
                best.append((2, -1, nid))
        if not best:
            continue
        best.sort(reverse=True)
        top = best[0]
        owners = [b[2] for b in best if b[:2] == top[:2]]
        file_boxes = sorted({b[2] for b in best if b[0] in (3, 2)})
        nid = owners[0]
        n = m.nodes[nid]
        result = {"map": m.name, "path": path, "box": m.brief(nid) | {"summary": n.get("summary"), "in": m.trail(nid)},
                  "also": [m.brief(o) for o in owners[1:5]],
                  "symbols_in_file": [m.brief(x) for x in sorted({b[2] for b in best if b[0] == 2})][:30]
                  if line is None or top[0] != 4 else [],
                  "file_boxes": [m.brief(x) for x in file_boxes if x != nid][:5]}
        feats = m.features_of(nid)
        if feats:   # the features this code builds, from the map's Features view
            result["features"] = [{k: f[k] for k in ("id", "name", "status", "in") if k in f} for f in feats[:6]]
        result["mapped_at"] = m.drift()
        results.append(result)
    if not results:
        raise ToolError(f"no box cites {raw}" + (" in a map whose clones hold it" if absolute else "")
                        + "; it may be folded into a parent folder's box, or newer than the map")
    return {"owners": results}


def tool_connections(args):
    m = load(args.get("map"), args.get("id"))
    nid = args.get("id") or ""
    if nid not in m.nodes:
        raise ToolError(f"no box {nid!r} in {m.name}; try topo_find")
    direction = args.get("direction") or "both"
    depth = max(1, min(int(args.get("depth") or 1), 4))
    inside = m.subtree(nid) if args.get("include_children", True) else {nid}
    kinds = set(args.get("kinds") or [])
    limit = int(args.get("limit") or 60)
    out = {"map": m.name, "id": nid, "name": m.nodes[nid].get("name"), "boxes_included": len(inside)}
    for side in (["out", "in"] if direction == "both" else [direction]):
        index = m.out if side == "out" else m.into
        frontier, seen, rows = set(inside), set(inside), []
        for hop in range(1, depth + 1):
            nxt = set()
            for x in frontier:
                for e in index.get(x, []):
                    if kinds and e.get("kind") not in kinds:
                        continue
                    other = e["to"] if side == "out" else e["from"]
                    if other in inside:
                        continue
                    rows.append(edge_view(m, e, side) | {"hop": hop, "via": x if x != nid else None})
                    if other not in seen:
                        seen.add(other)
                        nxt.add(other)
            frontier = nxt
        out["depends_on" if side == "out" else "depended_on_by"] = rows[:limit]
        if len(rows) > limit:
            out[("depends_on" if side == "out" else "depended_on_by") + "_more"] = len(rows) - limit
    out["mapped_at"] = m.drift()
    return out


def map_of_checkout(folder):
    """The map to read a change on when none is named: the one whose clone holds the folder (or the place
    the client works in), else the one whose repository that place is another checkout of, such as a git
    worktree. Else load() chooses as it always does."""
    folders, at = map_folders(), [folder] if folder else places()
    here = here_map(folders, at)
    if here or len(folders) < 2:
        return load(here)
    tops, having = [t for t in map(changes.toplevel, at) if t], []
    for f in folders:
        try:
            with open(os.path.join(f, "topo.config.json"), encoding="utf-8") as fh:
                repos = json.load(fh).get("repos", [])
        except (OSError, ValueError):
            continue
        if any(changes.is_checkout_of(t, r) for t in tops for r in repos):
            having.append(f)
    if len(having) > 1:
        raise ToolError(f"several maps hold this repository: name one ({', '.join(os.path.basename(f) for f in having)})")
    return load(having[0] if having else None)


def tool_changes(args):
    folder = args.get("folder")
    try:
        m = load(args["map"]) if args.get("map") else map_of_checkout(folder)
        found = changes.impact(m, changes.checkouts(m, folder, places()), args.get("base"), args.get("head"),
                               max(1, min(int(args.get("depth") or 2), 4)))
    except changes.ChangeError as e:
        raise ToolError(str(e)) from e
    answer = changes.report(m, found, max(1, int(args.get("limit") or 25)))
    if found["touched"]:   # this server changes no file, so it says how to have the page written
        cmd = [sys.executable, "-I", os.path.join(HERE, "changes.py"), m.folder]
        for k in ("base", "head", "folder", "depth"):
            if args.get(k):
                cmd += [f"--{k}", str(args[k])]
        if not folder:
            cmd += ["--folder", found["repositories"][0]["checkout"]] if len(found["repositories"]) == 1 else []
        answer["draw_it_on_the_map"] = (subprocess.list2cmdline if os.name == "nt" else shlex.join)([*cmd, "--page"])
    return answer


def tool_flow(args):
    m = load(args.get("map"), args.get("id"))
    fid, query = args.get("id"), (args.get("query") or "").lower()
    if not fid:
        flows = [f for f in m.flows if not query or query in (f.get("name", "") + " " + f.get("summary", "")).lower()]
        flows.sort(key=lambda f: not f.get("featured"))
        return {"map": m.name, "flows": [{"id": f["id"], "name": f.get("name"), "summary": f.get("summary"),
                                          "steps": len(f.get("steps", [])), "featured": bool(f.get("featured"))}
                                         for f in flows]}
    f = next((x for x in m.flows if x["id"] == fid), None)
    if not f:
        raise ToolError(f"no flow {fid!r} in {m.name}; call topo_flow without an id to list them")
    return {"map": m.name, "id": fid, "name": f.get("name"), "summary": f.get("summary"),
            "steps": [{"step": i, "text": s.get("text")} | m.brief(s["node"]) for i, s in enumerate(f.get("steps", []), 1)]}


def tool_features(args):
    m = load(args.get("map"), args.get("id"))
    if not m.features:
        raise ToolError(f"{m.name} has no Features view; the map skill adds one to a finished map "
                        "(features.py brief, one agent writes features.json, then finish.py)")
    fid = args.get("id")
    if fid:
        f = m.features.get(fid)
        if not f:
            stem = fid.rsplit(".", 1)[0]   # feat.orders.nope -> the features under feat.orders
            close = [x for x in m.features if fid in x or ("." in stem and (x + ".").startswith(stem + "."))][:8]
            raise ToolError(f"no feature {fid!r} in {m.name}" + (f"; close: {', '.join(close)}" if close else
                                                                 "; call topo_features without an id to list them"))
        out = {"map": m.name, "id": fid, "name": f.get("name"), "summary": f.get("summary"), "status": f.get("status"),
               "boxes_inside": f.get("count", 0)}
        if m.feature_trail(fid):
            out["in"] = m.feature_trail(fid)
        kids = m.fkids.get(fid, [])
        if kids:
            out["sub_features"] = [m.feature_brief(k) | {"summary": m.features[k].get("summary")} for k in kids]
        for k in ("entry", "boxes"):
            if f.get(k):
                out[k] = [m.brief(i) | {"in": m.trail(i)} for i in f[k][:40]] + ([{"more": len(f[k]) - 40}] if len(f[k]) > 40 else [])
        names = {x["id"]: x.get("name") for x in m.flows}
        if f.get("flows"):
            out["flows"] = [{"id": i, "name": names.get(i)} for i in f["flows"]]
        items = [it for it in (m.reference or {}).get("items", []) if it.get("feature") == fid]
        if items:
            out["reference_items"] = [{"text": it["text"], "state": it["state"]} for it in items]
        out["mapped_at"] = m.drift()
        return out
    words = [w for w in re.split(r"\s+", (args.get("query") or "").lower().strip()) if w]
    status = args.get("status")
    out = {"map": m.name}
    leaves = [x for x in m.features.values() if x["id"] not in m.fkids]
    out["counts"] = {"areas": len(m.fkids.get(None, [])), "features": len(leaves)} | {
        s: sum(1 for x in leaves if x.get("status") == s) for s in ("built", "partial", "docs")}
    if words or status:
        hits = [x for x in m.features.values() if (not status or x.get("status") == status)
                and all(w in f"{x.get('name', '')} {x.get('summary', '')} {x['id']}".lower() for w in words)]
        out["features"] = [m.feature_brief(x["id"]) | {"summary": x.get("summary"), "boxes_inside": x.get("count", 0)}
                           for x in hits]
    else:
        def node(fid):
            x = m.features[fid]
            item = {"id": fid, "name": x.get("name"), "status": x.get("status"), "boxes_inside": x.get("count", 0),
                    "summary": x.get("summary")}
            if m.fkids.get(fid):
                item["features"] = [node(k) for k in m.fkids[fid]]
            return item
        out["areas"] = [node(a) for a in m.fkids.get(None, [])]
    ref = m.reference
    if ref and ref.get("items") and not (words or status):
        states = ("matched", "not found", "check", "out of scope")
        out["reference"] = {"name": ref.get("name"), "score": {s: sum(1 for it in ref["items"] if it["state"] == s) for s in states},
                            "items": [{k: it[k] for k in ("text", "state", "feature", "searched", "found", "note") if it.get(k)}
                                      for it in ref["items"]]}
    return out


def tool_analysis(args):
    m = load(args.get("map"))
    path = os.path.join(m.folder, "ANALYSIS.md")
    if not os.path.exists(path):
        raise ToolError(f"{m.name} has no ANALYSIS.md yet (analyze.py writes it)")
    with open(path, encoding="utf-8") as f:
        text = f.read()
    heads = re.findall(r"^## (.+)$", text, re.M)
    section = (args.get("section") or "").lower()
    if not section:
        intro = text.split("\n## ", 1)[0].strip()
        return {"map": m.name, "sections": heads, "intro": intro[:1500]}
    for part in text.split("\n## ")[1:]:
        if part.lower().startswith(section) or section in part.split("\n", 1)[0].lower():
            return {"map": m.name, "section": "## " + part[:12000]}
    raise ToolError(f"no section {section!r}; sections: {', '.join(heads)}")


MAP = {"map": {"type": "string", "description": "The map's name, from topo_maps (optional when there is only one map)"}}
TOOLS = [
    ("topo_maps", tool_maps, "List the Topo maps on this machine: their repositories, the commit each was read at, "
     "the local clones and the page.", {}, []),
    ("topo_owner", tool_owner, "Which box of a map owns a file (and line): what that part of the system is, where "
     "it sits, and the features it builds when the map has a Features view. Give an absolute path in a clone the "
     "map knows, or a path as the repository has it.",
     {"path": {"type": "string", "description": "A file path, absolute or relative to its repository; path:line also works"},
      "line": {"type": "integer", "description": "A line in the file, for the box of the symbol around it"}, **MAP}, ["path"]),
    ("topo_box", tool_box, "Everything a map says about one box: what it is, how it works, its files and lines (with "
     "links and local paths), its children, what it calls and what calls it, the flows it is part of, and the "
     "features it builds (when the map has a Features view).",
     {"id": {"type": "string", "description": "The box's id, such as f:src/app.py#main"},
      "limit": {"type": "integer", "description": "Connections to list each way (default 25)"}, **MAP}, ["id"]),
    ("topo_connections", tool_connections, "What a box (and everything inside it) depends on and what depends on it, "
     "following connections up to 4 hops: for the impact of a change, or how a part reaches the rest.",
     {"id": {"type": "string"}, "direction": {"type": "string", "enum": ["out", "in", "both"]},
      "depth": {"type": "integer", "description": "Hops to follow, 1 to 4 (default 1)"},
      "kinds": {"type": "array", "items": {"type": "string"},
                "description": "Only these kinds: calls, http, reads, writes, generates, triggers, deploys, configures, tests, documents"},
      "include_children": {"type": "boolean", "description": "Count connections from the boxes inside it too (default true)"},
      "limit": {"type": "integer"}, **MAP}, ["id"]),
    ("topo_changes", tool_changes, "What a code change touches on the map and what depends on that, read from git with no "
     "agent: the boxes whose cited lines changed (and symbols removed or renamed), the boxes that depend on them "
     "(same_file lists those that only use a changed file, not by a name that changed), the "
     "connections between applications that could break, the connections whose evidence changed, the features and flows "
     "involved, and new files the map doesn't show. Without arguments: the work in progress, so the current branch since "
     "it left the default branch plus uncommitted and new files. Use it before a commit or a pull request, or to review "
     "one. Boxes marked sure: false may be off, because their lines had already changed since the map was made. "
     "It knows only the connections the map has, so search the code too before you rely on a short list. "
     "To let the user see it, run the command in draw_it_on_the_map: it writes a page with the change lit on the map.",
     {"base": {"type": "string", "description": "A branch, tag or commit to compare with, from where the two parted (default: the default branch)"},
      "head": {"type": "string", "description": "A branch, tag or commit to read instead of the files on disk; needs base"},
      "folder": {"type": "string", "description": "The checkout to read, such as a git worktree (default: where you work, else the map's clone)"},
      "depth": {"type": "integer", "description": "Connections to follow from the touched boxes, 1 to 4 (default 2)"},
      "limit": {"type": "integer", "description": "Rows to list of each kind (default 25)"}, **MAP}, []),
    ("topo_find", tool_find, "Search a map's boxes by name, id, summary or path (every word must match somewhere).",
     {"query": {"type": "string"}, "kind": {"type": "string", "description": "Only boxes of this kind (function, class, module, endpoint, ...)"},
      "limit": {"type": "integer"}, **MAP}, ["query"]),
    ("topo_flow", tool_flow, "The guided flows of a map: without an id, list them (featured first, optionally matching a "
     "query); with an id, walk its steps, each on a real box.",
     {"id": {"type": "string"}, "query": {"type": "string"}, **MAP}, []),
    ("topo_features", tool_features, "What the product does, from the map's Features view: areas and features, each "
     "built, partial or docs (known only from documents), with the reference list (a roadmap, PRD or feature list) "
     "scored against the code: matched, not found, check (by hand) or out of scope. Without an id, the whole tree "
     "and the score, or the features matching a query or status; with an id, one feature's boxes, entry points, "
     "flows and reference items.",
     {"id": {"type": "string", "description": "A feature's id, such as feat.checkout.gift-cards"},
      "query": {"type": "string", "description": "Words that must all appear in a feature's name, summary or id"},
      "status": {"type": "string", "enum": ["built", "partial", "docs"]}, **MAP}, []),
    ("topo_analysis", tool_analysis, "The map's analysis (ANALYSIS.md): the strongest coupling, the most depended-on "
     "parts, duplication and unfinished work. Without a section, list the sections.",
     {"section": {"type": "string", "description": "A section heading, or a word from it"}, **MAP}, []),
]


# ------------------------------------------------------------------------------------------ protocol

def handle(msg):
    method, mid = msg.get("method"), msg.get("id")
    if method is None:   # the client's answer to a request of ours: only roots/list asks
        if mid == f"topo-roots-{CLIENT['asked']}":
            CLIENT["roots"] = (msg.get("result") or {}).get("roots") or [] if "result" in msg else []
        return None
    if method in ("notifications/initialized", "notifications/roots/list_changed"):
        ask_roots()
    if mid is None:
        return None   # a notification
    if method == "initialize":
        params = msg.get("params") or {}
        CLIENT["offers_roots"] = "roots" in (params.get("capabilities") or {})
        version = params.get("protocolVersion") or "2025-06-18"
        result = {"protocolVersion": version, "capabilities": {"tools": {}},
                  "serverInfo": {"name": "topo", "version": VERSION}, "instructions": INSTRUCTIONS}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [{"name": n, "description": d, "annotations": {"readOnlyHint": True},
                             "inputSchema": {"type": "object", "properties": p, "required": r}}
                            for n, _, d, p, r in TOOLS]}
    elif method == "tools/call":
        params = msg.get("params") or {}
        fn = next((f for n, f, *_ in TOOLS if n == params.get("name")), None)
        if not fn:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"unknown tool {params.get('name')}"}}
        try:
            text, err = json.dumps(fn(params.get("arguments") or {}), ensure_ascii=False, indent=1), False
        except ToolError as e:
            text, err = str(e), True
        except Exception as e:  # noqa: BLE001  a tool's failure is reported to the agent, not fatal
            text, err = f"topo: {type(e).__name__}: {e}", True
        result = {"content": [{"type": "text", "text": text}], "isError": err}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"no method {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main():
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            reply = [r for r in map(handle, msg) if r] if isinstance(msg, list) else handle(msg)
        for out in ([reply] if reply else []) + OUTGOING:
            sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
        OUTGOING.clear()
        sys.stdout.flush()


if __name__ == "__main__":
    main()
