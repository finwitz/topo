"""What a code change touches on a map, and what depends on that: from git and the finished map, no agent.

usage: python3 -I pipeline/changes.py MAP_DIR [--base REF] [--head REF] [--folder DIR] [--depth N]
                                      [--out changes.json] [--page [PAGE.html]] [--comment COMMENT.md]

With no options it reads the work in progress: the commits on the current branch since it left the
default branch, plus what isn't committed yet, new files included. --base names another branch, tag or
commit to compare with (from where the two parted, as a pull request does); --head compares a commit
instead of the files on disk; --folder is the checkout to read when it isn't the clone in clones.json
(a git worktree, or your own clone of a repository the map was made from by URL).

--page writes a copy of the map's page with the change on it, for the viewer's Changes view: the touched
boxes filled, what depends on them outlined, the rest dimmed, and a list that flies to each. It goes to
dist/changes.html in the map's folder, beside the map's own page, unless you name another file.

--comment writes the change as Markdown for a pull request (pr_comment.py, and action.yml, which posts it).

It reports:

- touched: the innermost boxes whose cited lines the change touches. A symbol whose name is gone from
  the file is "removed or renamed", with the files that still use the name. Lines outside every box count for the file's own box.
- affected: what depends on the touched boxes, up to --depth connections away (default 2). Code that
  was only added outside the boxes of a file isn't followed: nothing on the map uses it yet
- crosses_apps: the connections on that way that go from one application to another
- connections_to_check: connections whose cited evidence is in the changed lines, so they may not hold now
- features, features_downstream, flows, tests: what the touched and the affected boxes build and are part of
- new_files and not_on_map: what the map doesn't show yet

A map is read at one commit, and a branch starts at another. The changed lines are carried back to the
map's commit through the diff between the two. Where those lines had already changed since the map was
made, the box is the best match and is marked "sure": false. A box that cites only its first line is
taken to run until the next box in the file.

It knows the connections the map has. A caller the mapping agents missed is missing here too, so for a
symbol that others use, search the code as well.

Nothing is written in the repository, not even git's index.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.M)
CITE = re.compile(r"^(.*?)(?::(\d+)(?:-(\d+))?)?$")
END = 10 ** 9
# a person's own git settings (colors, an external diff tool, merged hunks) must not change what we parse
DIFF = ["diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-relative", "--submodule=short",
        "--inter-hunk-context=0", "--diff-filter=ACDMRT", "-M"]
RANK = {"removed or renamed": 0, "file deleted": 1, "changed": 2, "file moved": 3, "changed outside its boxes": 4,
        "code added outside its boxes": 5}
ADDED = "code added outside its boxes"   # new code that nothing on the map can depend on yet


class ChangeError(Exception):
    pass


def git(folder, *args, check=True):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_LITERAL_PATHSPECS="1")
    try:
        r = subprocess.run(["git", "-C", folder, "-c", "core.fsmonitor=false", *args], capture_output=True, env=env, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ChangeError(f"git {args[0]} in {folder}: {e}") from e
    if r.returncode:
        if check:
            raise ChangeError(f"git {args[0]} in {folder}: {r.stderr.decode('utf-8', 'replace').strip()[:300]}")
        return None
    return r.stdout.decode("utf-8", "replace")


def commit_of(folder, ref):
    """The commit a ref names, or None. --end-of-options: a ref never reads as an option."""
    out = git(folder, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}", check=False)
    return out.strip() if out else None


def toplevel(folder):
    folder = os.path.expanduser(folder)
    if not os.path.isdir(folder):
        return None
    out = git(folder, "rev-parse", "--show-toplevel", check=False)
    return os.path.realpath(out.rstrip("\r\n")) if out else None


def plain_url(url):
    """github.com/acme/shop from any form of its address (https, ssh, with or without .git)"""
    url = re.sub(r"^[a-z+]+://", "", (url or "").strip())
    url = re.sub(r"^[^@/]+@", "", url).replace(":", "/", 1)
    return re.sub(r"(\.git)?/*$", "", url).lower()


def is_checkout_of(top, repo, clone=None):
    """Whether a checkout holds a mapped repository: it is the map's clone, has the mapped commit, or
    has the same origin."""
    if clone and os.path.isdir(clone) and toplevel(clone) == top:
        return True
    if repo.get("commit") and commit_of(top, repo["commit"]):
        return True
    origin = git(top, "remote", "get-url", "origin", check=False)
    return bool(origin and repo.get("url") and plain_url(origin) == plain_url(repo["url"]))


def default_base(top):
    """Where the current branch left the default branch, else its own last commit."""
    for ref in ("origin/HEAD", "origin/main", "origin/master", "main", "master"):
        if commit_of(top, ref):
            mb = git(top, "merge-base", "HEAD", commit_of(top, ref), check=False)
            if mb:
                return mb.strip(), ref
    head = commit_of(top, "HEAD")
    if not head:
        raise ChangeError(f"{top} has no commit yet")
    return head, "HEAD"


def hunks_of(patch):
    """(old start, old count, new start, new count) of each hunk in one file's -U0 patch"""
    return [(int(a), int(b) if b else 1, int(c), int(d) if d else 1) for a, b, c, d in HUNK.findall(patch)]


def diff(top, base, head=None, paths=()):
    """[{status, old, new, hunks}] between a commit and another, or the files on disk."""
    ends = [base] + ([head] if head else [])
    tail = ["--", *paths] if paths else ["--"]
    fields = git(top, *DIFF, "--name-status", "-z", *ends, *tail).split("\0")
    files, i = [], 0
    while i < len(fields) - 1:
        status, two = fields[i][:1], fields[i][:1] in "RC"
        files.append({"status": status, "old": fields[i + 1], "new": fields[i + 2] if two else fields[i + 1], "hunks": []})
        i += 3 if two else 2
    # the patch lists the same files in the same order; a content line never starts with "diff --git"
    parts = re.split(r"^diff --git .*$", git(top, *DIFF, "-U0", *ends, *tail), flags=re.M)[1:]
    if len(parts) == len(files):
        for f, part in zip(files, parts):
            f["hunks"] = hunks_of(part)
    else:   # a file that became a link, say, is listed once and shown twice
        for f in files:
            f["hunks"] = hunks_of(git(top, *DIFF, "-U0", *ends, "--", *dict.fromkeys((f["old"], f["new"]))))
    return files


class Lines:
    """Carries a line of one commit's file back to the line it was in an older commit."""

    def __init__(self, hunks):
        self.hunks = hunks

    def back(self, line):
        """(line in the older commit, whether it is exact)"""
        shift = 0
        for a, ac, b, bc in self.hunks:
            if bc and b <= line < b + bc:
                return (a + min(line - b, max(ac, 1) - 1) if ac else a), False
            if line < b or (not bc and line <= b):
                break
            shift += ac - bc
        return line + shift, True

    def touched(self, start, count):
        """A hunk's old side as (first, last, whether lines were only added after first, exact)"""
        if not count:
            at, sure = self.back(start) if start else (0, True)
            return at, at, True, sure
        lo, sure_lo = self.back(start)
        hi, sure_hi = self.back(start + count - 1)
        inside = any((b < start + count and b + bc > start) if bc else start <= b < start + count - 1
                     for _, _, b, bc in self.hunks)
        return lo, max(lo, hi), False, sure_lo and sure_hi and not inside


def hits(span, change):
    lo, hi = span
    first, last, added, _ = change
    return lo <= first < hi if added else lo <= last and hi >= first


class Cites:
    """Which boxes cite which files, folders and lines."""

    def __init__(self, m):
        self.m, self.spans, self.whole, self.folders = m, {}, {}, {}
        for nid, n in m.nodes.items():
            for i, p in enumerate(n.get("paths") or []):
                f, a, b = CITE.match(p).groups()
                if a:
                    self.spans.setdefault(f, []).append([int(a), int(b) if b else None, nid])
                elif f.endswith("/"):
                    self.folders.setdefault(f, []).append(nid)
                else:
                    self.whole.setdefault(f, []).append((i > 0, nid))
        for spans in self.spans.values():
            starts = sorted({s[0] for s in spans})
            for s in spans:
                if s[1] is None:
                    s[1] = next((x - 1 for x in starts if x > s[0]), END)

    def innermost(self, ids):
        ids = list(dict.fromkeys(ids))
        above = {a for i in ids for a in self.m.above(i)}
        return [i for i in ids if i not in above]

    def at(self, path, change):
        return self.innermost([nid for lo, hi, nid in self.spans.get(path, []) if hits((lo, hi), change)])

    def file(self, path):
        """The file's own boxes: those it is the first citation of, when there are any"""
        boxes = self.whole.get(path, [])
        return self.innermost([nid for later, nid in boxes if not later] or [nid for _, nid in boxes])

    def folder(self, path):
        best = max((f for f in self.folders if path.startswith(f)), key=len, default=None)
        return self.innermost(self.folders[best]) if best else []

    def everything(self, path):
        return self.innermost([nid for _, _, nid in self.spans.get(path, [])] + self.file(path))

    def home(self, path):
        """Where a new file would sit: its folder's box, else the one that holds most of its neighbours"""
        if self.folder(path):
            return self.folder(path)[0]
        here = os.path.dirname(path)
        near = Counter(self.m.nodes[nid].get("parent") for f in self.whole if os.path.dirname(f) == here for nid in self.file(f))
        near.pop(None, None)
        return near.most_common(1)[0][0] if near else None


def text_at(top, path, commit):
    """A file's text at a commit, or on disk (never through a symbolic link); None when it can't be read"""
    if commit:
        return git(top, "show", f"{commit}:{path}", check=False)
    full = os.path.join(top, path)
    if os.path.islink(full) or not os.path.isfile(full) or os.path.getsize(full) > 5_000_000:
        return None
    with open(full, encoding="utf-8", errors="replace") as f:
        return f.read()


def symbol(nid):
    name = re.split(r"[.:]", nid.split("#", 1)[1])[-1] if "#" in nid else ""
    return name if re.fullmatch(r"[A-Za-z_$][\w$]*", name) else None


def has_word(text, word):
    return re.search(r"(?<![\w$])" + re.escape(word) + r"(?![\w$])", text) is not None


def still_named(top, word, commit):
    """Files that still use a name the change took away: the map may not know every caller"""
    if len(word) < 4:
        return []   # too short to tell one thing from another
    out = git(top, "grep", "-l", "-z", "-I", "-w", "-F", *([] if commit else ["--untracked"]), "-e", word,
              *([commit] if commit else []), check=False)
    return [p.split(":", 1)[1] if commit else p for p in (out or "").split("\0") if p]


def read_repo(m, cites, repo, top, base=None, head=None):
    """One repository's change, as the map's boxes: what each file's diff touches."""
    prefix = repo.get("prefix") or ""
    to = commit_of(top, head) if head else None
    if head and not to:
        raise ChangeError(f"no commit {head!r} in {top}")
    if base:
        named = commit_of(top, base)
        if not named:
            raise ChangeError(f"no commit {base!r} in {top}")
        start, against = (git(top, "merge-base", named, to or "HEAD", check=False) or named).strip(), base
    elif to:
        raise ChangeError("a head needs a base to compare it with")
    else:
        start, against = default_base(top)
    out = {"repository": repo.get("name") or repo.get("key"), "checkout": top, "compared_with": against,
           "from": start[:12], "to": to[:12] if to else "the files on disk"}
    files = diff(top, start, to)
    # a map kept in the repository it describes (for the pull request comment) isn't part of the change
    folder, inside = os.path.realpath(m.folder), os.path.join(top, "")
    map_dir = folder[len(inside):].replace(os.sep, "/") + "/" if folder.startswith(inside) else "\0"
    files = [f for f in files if not f["new"].startswith(map_dir)]
    if not to:
        known = {f["new"] for f in files}
        for path in git(top, "ls-files", "--others", "--exclude-standard", "-z").split("\0"):
            if path and path not in known and not path.startswith(map_dir):
                files.append({"status": "A", "old": path, "new": path, "hunks": []})

    # the same files between the map's commit and the one the change starts from
    mapped = commit_of(top, repo["commit"]) if repo.get("commit") else None
    earlier, names, born, gone_before = {}, {}, set(), False
    if not mapped:
        out["note"] = ("the map's commit isn't in this checkout (git fetch may bring it), so lines are matched as they "
                       "are now and boxes may be off") if repo.get("commit") else "the map doesn't say which commit it was read at, so boxes may be off"
    elif mapped != start and files:
        want = sorted({f["old"] for f in files if f["status"] != "A"})
        listed = git(top, *DIFF, "--name-status", "-z", mapped, start, "--").split("\0")
        i = 0
        while i < len(listed) - 1:
            two = listed[i][:1] in "RC"
            if two:
                names[listed[i + 2]] = listed[i + 1]
            elif listed[i][:1] == "A":
                born.add(listed[i + 1])
            i += 3 if two else 2
        both = sorted(set(want) | {names[w] for w in want if w in names})
        if both:
            # a long list of paths may not fit on a command line: then read the whole diff
            earlier = {f["new"]: f["hunks"] for f in diff(top, mapped, start, both if len(both) <= 200 else ())}
        ahead = git(top, "rev-list", "--count", f"{mapped}..{start}", check=False)
        out["commits_since_the_map"] = int(ahead) if ahead else None

    touched, changed_at, new_files, unknown, listing = {}, {}, [], [], []

    def touch(nid, why, sure, path):
        t = touched.setdefault(nid, {"why": why, "sure": sure, "files": []})
        if RANK[why] < RANK[t["why"]]:
            t["why"] = why
        t["sure"] = t["sure"] and sure
        if path not in t["files"]:
            t["files"].append(path)

    for f in files:
        status, old, new = f["status"], f["old"], f["new"]
        listing.append({"path": prefix + new, "status": {"A": "added", "C": "added", "D": "deleted", "R": "moved"}.get(status, "changed"),
                        "added": sum(h[3] for h in f["hunks"]), "removed": sum(h[1] for h in f["hunks"])})
        if status in "AC":
            new_files.append(prefix + new)
            continue
        then = prefix + names.get(old, old)          # the file's name at the map's commit
        if old in born:                              # added after the map was made
            boxes = cites.folder(then)
            for nid in boxes:
                touch(nid, "changed outside its boxes", False, prefix + new)
            if not boxes:
                unknown.append(prefix + new)
            continue
        lines = Lines(earlier.get(old, []))
        if status == "D":
            own = cites.everything(then)
            for nid in own or cites.folder(then):
                touch(nid, "file deleted" if own else "changed outside its boxes", bool(mapped), prefix + old)
            changed_at[then] = [(1, END, False, True)]
            if not own and not cites.folder(then):
                unknown.append(prefix + new)
            continue
        found, changes = False, []
        length = None
        for a, ac, _, _ in f["hunks"]:
            change = lines.touched(a, ac)
            changes.append(change)
            boxes = cites.at(then, change)
            if boxes and change[2] and any(hi == END for lo, hi, nid in cites.spans.get(then, []) if nid in boxes):
                # lines added at the very end of the file are new code, not more of its last box
                if length is None:
                    length = len((text_at(top, old, start) or "").splitlines())
                if a >= length:
                    boxes = []
            why = "changed" if boxes else ADDED if change[2] and cites.spans.get(then) else "changed outside its boxes"
            for nid in boxes or cites.file(then) or cites.folder(then):
                touch(nid, why, change[3] and bool(mapped), prefix + new)
                found = True
        changed_at[then] = changes
        if status == "R" and not f["hunks"]:
            for nid in cites.everything(then) or cites.folder(then):
                touch(nid, "file moved", bool(mapped), prefix + new)
                found = True
        if not found and not cites.everything(then) and not cites.folder(then):
            unknown.append(prefix + new)
        # a symbol whose name is gone from the file: the change its callers notice
        mine = [nid for nid, t in touched.items() if t["why"] == "changed" and prefix + new in t["files"] and symbol(nid)]
        if mine:
            before, now = text_at(top, old, start), text_at(top, new, to)
            for nid in mine:
                if before is not None and now is not None and has_word(before, symbol(nid)) and not has_word(now, symbol(nid)):
                    touched[nid]["why"] = "removed or renamed"
                    touched[nid]["still"] = [prefix + p for p in still_named(top, symbol(nid), to) if not p.startswith(map_dir)]
    out["files"] = listing
    return out, touched, changed_at, new_files, unknown


def impact(m, checkouts, base=None, head=None, depth=2):
    """The report. checkouts: [(repository of the map, folder to read it in)]"""
    cites = Cites(m)
    repos, touched, changed_at, new_files, unknown, problems = [], {}, {}, [], [], []
    for repo, top in checkouts:
        try:
            one, t, at, new, un = read_repo(m, cites, repo, top, base, head)
        except ChangeError as e:
            problems.append(str(e))
            continue
        repos.append(one)
        touched.update(t)
        changed_at.update(at)
        new_files += new
        unknown += un
    if not repos:
        raise ChangeError("; ".join(problems) or "no checkout to read")

    def app(nid):
        return (m.above(nid) or [nid])[-1]

    # what depends on the touched boxes; at the first step also what names only the file around one
    near, via_file = [nid for nid, t in touched.items() if t["why"] != ADDED], {}
    for nid in near:
        own = {CITE.match(p).group(1) for p in m.nodes[nid].get("paths") or []}
        for a in m.above(nid):
            if a not in touched and a not in via_file and any(p in own for p in m.nodes[a].get("paths") or []):
                via_file[a] = nid
    affected, tests, crossing, seen = {}, {}, {}, set(touched) | set(via_file)
    frontier = near + list(via_file)
    for hop in range(1, depth + 1):
        nxt = []
        for x in frontier:
            for e in m.into.get(x, []):
                y = e["from"]
                if y in touched or y in via_file:
                    continue
                if e.get("kind") == "tests":
                    tests.setdefault(y, via_file.get(x, x))
                    continue
                if app(y) != app(x):
                    crossing.setdefault((y, e["to"], e.get("kind")), (e, "used by", hop))
                if y not in seen:
                    seen.add(y)
                    affected[y] = {"hop": hop, "through": via_file.get(x, x), "kind": e.get("kind"), "label": e.get("label"),
                                   "evidence": e.get("evidence"), "names_only_the_file": x in via_file}
                    nxt.append(y)
        frontier = nxt
    for x in near:
        for e in m.out.get(x, []):
            if app(e["to"]) != app(x):
                crossing.setdefault((x, e["to"], e.get("kind")), (e, "uses", 1))

    check = []
    for e in m.edges:
        for cite in (e.get("evidence") or "").split(", "):
            f, a, b = CITE.match(cite).groups()
            if a and any(hits((int(a), int(b or a)), c) for c in changed_at.get(f, [])):
                check.append(e)
                break

    def features(ids):
        n = Counter()
        for nid in ids:
            for fid in {f for x in [nid, *m.above(nid)] for f in m.cited_by.get(x, [])}:
                n[fid] += 1
        return n

    direct = features(touched)
    further = features(affected)
    return {"repositories": repos, "problems": problems, "touched": touched, "affected": affected, "tests": tests,
            "crossing": list(crossing.values()), "check": check, "features": direct,
            "features_downstream": Counter({f: n for f, n in further.items() if f not in direct}),
            "flows": [f for f in m.flows if any(s["node"] in touched for s in f.get("steps", []))],
            "new_files": [(p, cites.home(p)) for p in new_files], "not_on_map": unknown}


def some(rows, limit):
    return rows[:limit] + ([{"more": len(rows) - limit}] if len(rows) > limit else [])


def report(m, found, limit=25):
    """The same, as the JSON that the map server answers with and --out writes"""
    touched, affected = found["touched"], found["affected"]
    few = END if limit == END else 12   # shorter lists, unless the whole report is asked for
    uses = Counter(a["through"] for a in affected.values() if a["hop"] == 1)
    top = {nid: (m.above(nid) or [nid])[-1] for nid in [*touched, *affected]}
    home = {top[nid] for nid in touched}
    files = [f for r in found["repositories"] for f in r["files"]]
    other = [nid for nid in affected if top[nid] not in home]

    def count(n, one, many=None):
        return f"{n} {one if n == 1 else many or one + 's'}"

    said = f"{count(len(files), 'file')} changed, touching {count(len(touched), 'box', 'boxes')}. "
    if touched:
        said += f"{count(len(affected), 'box depends', 'boxes depend')} on {'it' if len(touched) == 1 else 'them'}"
        said += f", {len(other)} in other applications. " if other else ". "
    gone = [nid for nid, t in touched.items() if t["why"] in ("removed or renamed", "file deleted") and (uses[nid] or t.get("still"))]
    if gone:
        said += f"{count(len(gone), 'removed or renamed box is', 'removed or renamed boxes are')} still in use. "
    if found["features"]:
        names = [m.features[f].get("name") or f for f, _ in found["features"].most_common(4)]
        said += f"Features: {', '.join(names)}" + (", and more. " if len(found["features"]) > 4 else ". ")
    if any(not t["sure"] for t in touched.values()):
        said += "Boxes marked sure: false may be off: their lines had already changed since the map was made. "

    out = {"map": m.name, "summary": said.strip(),
           "repositories": [{k: v for k, v in r.items() if k != "files"} for r in found["repositories"]]}
    if found["problems"]:
        out["problems"] = found["problems"]
    out["files"] = some(files, limit)
    order = sorted(touched, key=lambda i: (RANK[touched[i]["why"]], -uses[i], i))
    out["touched"] = some([m.brief(i) | {"in": m.trail(i), "change": touched[i]["why"], "used_by": uses[i]}
                           | ({} if touched[i]["sure"] else {"sure": False}) | {"files": touched[i]["files"][:5]}
                           | ({"still_named_in": some(touched[i]["still"], few)} if touched[i].get("still") else {}) for i in order], limit)
    # the riskiest first: next to a removed box, then next to a changed one, then further away
    order = sorted(affected, key=lambda i: (affected[i]["hop"], RANK[touched[affected[i]["through"]]["why"]]
                                            if affected[i]["through"] in touched else 0, top[i] in home, i))
    areas = Counter(" > ".join((m.trail(i) or m.nodes[i].get("name") or i).split(" > ")[:2]) for i in affected)
    if areas:
        out["affected_areas"] = some([{"area": a, "boxes": n} for a, n in areas.most_common()], few)
    out["affected"] = some([m.brief(i) | {"in": m.trail(i)} | {k: v for k, v in affected[i].items() if v} for i in order], limit)
    rows = []
    for e, way, hop in sorted(found["crossing"], key=lambda c: (c[2], c[1] != "used by")):
        ends = {k: {"id": e[k], "name": m.nodes[e[k]].get("name"), "app": (m.trail(e[k]) or m.nodes[e[k]].get("name") or "").split(" > ")[0]}
                for k in ("from", "to")}
        rows.append({**ends,
                     "kind": e.get("kind"), "label": e.get("label"), "evidence": e.get("evidence"),
                     "change_is_on": "the side used" if way == "used by" else "the side that uses it", "hop": hop})
    if rows:
        out["crosses_apps"] = some(rows, limit)
    if found["check"]:
        out["connections_to_check"] = some([{"from": m.brief(e["from"]), "to": m.brief(e["to"]), "kind": e.get("kind"),
                                             "label": e.get("label"), "evidence": e["evidence"]} for e in found["check"]], limit)
    for k in ("features", "features_downstream"):
        if found[k]:
            rows = sorted(found[k].items(), key=lambda kv: (-kv[1], kv[0]))
            out[k] = some([m.feature_brief(f) | {"boxes": n} for f, n in rows], few)
    if found["flows"]:
        out["flows"] = some([{"id": f["id"], "name": f.get("name"),
                              "steps": [i for i, s in enumerate(f["steps"], 1) if s["node"] in touched]} for f in found["flows"]], few)
    if found["tests"]:
        out["tests"] = some([m.brief(i) | {"covers": x} for i, x in found["tests"].items()], few)
    if found["new_files"]:
        out["new_files"] = some([{"path": p} | ({"would_sit_in": m.brief(h)} if h else {}) for p, h in found["new_files"]], limit)
    if found["not_on_map"]:
        out["not_on_map"] = some(found["not_on_map"], limit)
    return out


def checkouts(m, folder=None, places=()):
    """Each of the map's repositories with the folder to read it in: the one asked for, else those the
    client works in, else the map's clones."""
    if folder:
        top = toplevel(folder)
        if not top:
            raise ChangeError(f"{folder} isn't in a git checkout")
        mine = [(r, top) for r in m.repos if is_checkout_of(top, r, m.clones.get(r.get("key")))]
        if not mine:
            raise ChangeError(f"{top} isn't a checkout of a repository on the map {m.name}")
        return mine
    tops = list(dict.fromkeys(t for t in map(toplevel, places) if t))
    mine = [(r, t) for r in m.repos for t in tops if is_checkout_of(t, r, m.clones.get(r.get("key")))]
    if mine:
        return mine
    mine = [(r, toplevel(m.clones[r["key"]])) for r in m.repos if r.get("key") in m.clones]
    mine = [(r, t) for r, t in mine if t]
    if not mine:
        raise ChangeError(f"{m.name} has no clone on this machine: name the checkout to read with folder")
    return mine


def show(rep):
    print(rep["summary"])
    for r in rep["repositories"]:
        print(f"\n== {r['repository']}: {r['from']} ({r['compared_with']}) to {r['to']}, in {r['checkout']}")
        if r.get("note"):
            print(f"   {r['note']}")
    for title, key, line in (
            ("touched", "touched", lambda x: f"{x['change']}: {x['id']} ({x['used_by']} use it)" + ("" if x.get("sure", True) else "  [not sure]")
             + (f"\n      the old name is still in {', '.join(str(p) for p in x['still_named_in'][:5])}" if x.get("still_named_in") else "")),
            ("affected, by area", "affected_areas", lambda x: f"{x['area']}: {x['boxes']}"),
            ("affected", "affected", lambda x: f"{x['hop']} away: {x['id']}  in {x['in']}"),
            ("between applications", "crosses_apps", lambda x: f"{x['from']['id']} -> {x['to']['id']}  {x.get('label') or x['kind']}"),
            ("connections to check", "connections_to_check", lambda x: f"{x['from']['id']} -> {x['to']['id']}  {x['evidence']}"),
            ("features", "features", lambda x: f"{x['name']} ({x['boxes']})"),
            ("features further on", "features_downstream", lambda x: f"{x['name']} ({x['boxes']})"),
            ("flows", "flows", lambda x: f"{x['name']}, step {', '.join(map(str, x['steps']))}"),
            ("tests", "tests", lambda x: f"{x['id']} covers {x['covers']}"),
            ("new files", "new_files", lambda x: x["path"] + (f"  (in {x['would_sit_in']['name']})" if x.get("would_sit_in") else "")),
            ("not on the map", "not_on_map", str)):
        if rep.get(key):
            print(f"\n== {title}")
            for x in rep[key]:
                print("   " + (f"... and {x['more']} more" if isinstance(x, dict) and "more" in x else line(x)))


def write_page(m, found, places, out):
    """The map's page with the change in it, for the viewer's Changes view. A page gets shared, so it says
    nothing about where the checkouts are on this machine."""
    import build
    rep = report(m, found, END)
    for r in rep["repositories"]:
        del r["checkout"]
    for repo, top in places:
        rep["problems"] = [p.replace(top, repo.get("name") or "the checkout") for p in rep.get("problems", [])]
    with open(os.path.join(m.folder, "topo-data.json"), encoding="utf-8") as f:
        data = json.load(f)
    data["changes"] = rep
    data["meta"].pop("views", None)   # its links are relative to the map's own page
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(build.page_of(data))


def main():
    sys.stdout.reconfigure(encoding="utf-8")   # a Windows pipe's default encoding can't write every name
    ap = argparse.ArgumentParser(usage=__doc__)
    ap.add_argument("map_dir")
    ap.add_argument("--base")
    ap.add_argument("--head")
    ap.add_argument("--folder")
    ap.add_argument("--depth", type=int, default=2)
    ap.add_argument("--out")
    ap.add_argument("--page", nargs="?", const="")
    ap.add_argument("--comment")
    a = ap.parse_args()
    sys.path.insert(0, HERE)   # -I leaves the script's folder off the path
    import mcp_server
    try:
        m = mcp_server.Map(os.path.realpath(a.map_dir))
        places = checkouts(m, a.folder)
        found = impact(m, places, a.base, a.head, max(1, min(a.depth, 4)))
    except (ChangeError, mcp_server.ToolError) as e:
        sys.exit(f"changes: {e}")
    show(report(m, found, 20))
    if not any(r["files"] for r in found["repositories"]):
        # most often the map's own clone, which nobody works in
        print("\nNothing has changed there" + (", so no page was written" if a.page is not None else "") + ". Name the checkout "
              "you work in with --folder, or two commits with --base and --head.")
        a.page = None
    if a.comment:
        import pr_comment
        with open(a.comment, "w", encoding="utf-8") as f:
            f.write(pr_comment.markdown(m, found, report(m, found, END)))
        print(f"\ncomment: {a.comment}")
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(report(m, found, END), f, indent=1, ensure_ascii=False)
        print(f"\nreport: {a.out}")
    if a.page is not None:
        page = a.page or os.path.join(m.folder, "dist", "changes.html")
        write_page(m, found, places, page)
        print(f"\npage: {page}")


if __name__ == "__main__":
    main()
