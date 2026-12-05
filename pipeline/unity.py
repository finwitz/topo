"""List which scripts each Unity scene, prefab and ScriptableObject asset holds.

usage: python3 -I pipeline/unity.py CHECKOUT [--out FILE.md]

In a Unity project, scenes and prefabs decide what runs: a script does nothing until a scene or a
prefab holds it, and a ScriptableObject asset is an instance of one script. Those files aren't code,
so a mapping agent would otherwise grep them by hand. Every script has a GUID in its .cs.meta file,
and every scene, prefab or asset names the GUIDs of the scripts it holds:

- text-serialized projects (Unity's default) are YAML: each MonoBehaviour names its script
  (m_Script) and its GameObject (m_GameObject), and a scene names the prefabs it places
  (m_SourcePrefab). This lists the GameObjects that hold each script and the prefabs a scene places.
  Paths are relative to the checkout.
- binary-serialized projects ("Force Binary"): only the GUIDs can be found, as bytes, so this lists
  the scripts and prefabs each file names, and field values can't be read.

init.py writes the list next to ORIENT.md as unity.md when a checkout holds a Unity project, and
brief.py gives each agent the part for the files it owns.
Many ScriptableObject assets of one script, or prefabs in one folder holding the same scripts, share a
line, and the prefabs a scene places are named by folder, so a large project's list stays short enough for
a brief. A prefab with no scripts, in it or in the prefabs it places, is scenery: it isn't listed, and a
scene only counts it.
"""
import argparse
import functools
import os
import re
import sys

ASSETS = (".unity", ".prefab", ".asset")
GUID = re.compile(r"^guid: ([0-9a-f]{32})", re.M)
DOC = re.compile(r"^--- !u!(\d+) &(-?\d+)", re.M)
FIELD = lambda name: re.compile(r"^  " + name + r": \{fileID: (-?\d+)(?:, guid: ([0-9a-f]{32}))?", re.M)
M_SCRIPT, M_GAMEOBJECT, M_SOURCE = FIELD("m_Script"), FIELD("m_GameObject"), FIELD("m_SourcePrefab")
M_NAME = re.compile(r"^  m_Name: (.*)$", re.M)


def projects(root, depth=3):
    """The Unity projects in a checkout: folders (relative, "" for the root) holding Assets/ and
    ProjectSettings/ProjectVersion.txt."""
    out = []
    for d, dirs, _ in os.walk(root):
        rel = os.path.relpath(d, root)
        level = 0 if rel == "." else rel.count(os.sep) + 1
        if os.path.isdir(os.path.join(d, "Assets")) and os.path.isfile(os.path.join(d, "ProjectSettings", "ProjectVersion.txt")):
            out.append("" if rel == "." else rel.replace(os.sep, "/") + "/")
            dirs[:] = []
            continue
        dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x != "node_modules") if level < depth else []
    return out


def version(root, project):
    try:
        with open(os.path.join(root, project, "ProjectSettings", "ProjectVersion.txt"), encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return None
    m = re.search(r"m_EditorVersion: (\S+)", text)
    return m.group(1) if m else None


def swapped(guid):
    """How a binary-serialized file stores a GUID: the two hex digits of every byte swapped."""
    return bytes.fromhex("".join(guid[i + 1] + guid[i] for i in range(0, 32, 2)))


@functools.lru_cache(maxsize=None)
def read(root, project):
    """{"scripts": {guid: path}, "prefabs": {guid: path}, "assets": {path: {...}}, "live": live(assets)} for one project; paths are
    relative to the checkout. Each asset: {"format": "text" | "binary", "scripts": [paths], "prefabs": [paths],
    "objects": {script path: [GameObject names]} (text only)}."""
    base = os.path.join(root, project, "Assets")
    scripts, prefabs, files = {}, {}, []
    for d, dirs, fs in os.walk(base):
        dirs[:] = sorted(x for x in dirs if not x.startswith("."))
        for f in sorted(fs):
            path = os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/")
            if f.endswith(".cs.meta") or f.endswith(".prefab.meta"):
                with open(os.path.join(d, f), encoding="utf-8", errors="replace") as fh:
                    m = GUID.search(fh.read())
                if m:
                    (scripts if f.endswith(".cs.meta") else prefabs)[m.group(1)] = path[:-5]
            elif f.endswith(ASSETS):
                files.append(path)
    assets = {}
    for path in files:
        with open(os.path.join(root, path), "rb") as fh:
            data = fh.read()
        if data.startswith(b"%YAML"):
            entry = text_asset(data.decode("utf-8", errors="replace"), scripts, prefabs)
        else:
            entry = {"format": "binary",
                     "scripts": sorted(p for g, p in scripts.items() if swapped(g) in data),
                     "prefabs": sorted(p for g, p in prefabs.items() if swapped(g) in data and p != path)}
        if entry["scripts"] or entry["prefabs"]:
            assets[path] = entry
    return {"scripts": scripts, "prefabs": prefabs, "assets": assets, "live": live(assets)}


def live(assets):
    """The files that hold a script, or place a prefab that does (at any depth). The rest, rocks, trees and
    houses, are scenery to whoever reads the code."""
    out = {p for p, a in assets.items() if a["scripts"]}
    grew = True
    while grew:
        more = {p for p, a in assets.items() if p not in out and any(x in out for x in a["prefabs"])}
        out |= more
        grew = bool(more)
    return out


def text_asset(text, scripts, prefabs):
    names, holders, placed = {}, {}, set()
    starts = list(DOC.finditer(text))
    for i, m in enumerate(starts):
        body = text[m.end(): starts[i + 1].start() if i + 1 < len(starts) else len(text)]
        if m.group(1) == "1":                       # GameObject
            n = M_NAME.search(body)
            if n:
                names[m.group(2)] = n.group(1).strip()
        elif m.group(1) == "114":                   # MonoBehaviour: a script on a GameObject, or a ScriptableObject
            s, g = M_SCRIPT.search(body), M_GAMEOBJECT.search(body)
            if s and s.group(2) in scripts:
                holders.setdefault(scripts[s.group(2)], []).append(g.group(1) if g else "0")
        for p in M_SOURCE.finditer(body):           # a prefab placed in a scene (PrefabInstance) or nested
            if p.group(2) in prefabs:
                placed.add(prefabs[p.group(2)])
    objects = {s: sorted({names[x] for x in ids if x in names}) for s, ids in holders.items()}
    return {"format": "text", "scripts": sorted(holders), "prefabs": sorted(placed),
            "objects": {s: v for s, v in sorted(objects.items()) if v}}


GROUP = 3   # this many assets of one script, or prefabs in one folder with the same scripts, share a line


def entry(p, a, project, ext, live=None):
    parts = []
    for s in a["scripts"]:
        on = a.get("objects", {}).get(s)
        parts.append(f"`{short(s, project)}`" + (f" on {', '.join(on[:6])}" + (" and more" if len(on) > 6 else "") if on else ""))
    line = f"- `{short(p, project)}`" + (" (binary)" if a["format"] == "binary" else "") + ": " + ("; ".join(parts) or "no scripts")
    if a["prefabs"]:
        # a text scene's PrefabInstance places the prefab; a binary file or an asset only names it
        # a prefab with no scripts, in it or in a prefab it places, is scenery: counted, not named
        verb = "Places" if a["format"] == "text" and ext != ".asset" else "Refers to"
        named = [x for x in a["prefabs"] if live is None or x in live]
        bare = len(a["prefabs"]) - len(named)
        line += f". {verb} " + "; ".join(([by_folder([short(x, project) for x in named])] if named else []) +
                                         ([f"{bare}{' more' if named else ''} prefab{'s' if bare != 1 else ''} with no scripts"] if bare else []))
    return line


FOLDERS, NAMES = 8, 8   # a scene's placed prefabs: this many folders, and names in each, before "and N more"


def by_folder(paths):
    """Prefab paths by folder: "A, B, C from `x/y/`" for a folder with two or more, the whole path for one.
    A scene places many prefabs from a few folders, and full paths would repeat each folder for every prefab."""
    folders = {}
    for p in paths:
        folders.setdefault(os.path.dirname(p), []).append(os.path.splitext(os.path.basename(p))[0])
    parts = []
    for d, names in sorted(folders.items())[:FOLDERS]:
        if len(names) == 1:
            parts.append(f"`{d + '/' if d else ''}{names[0]}.prefab`")
        else:
            shown = ", ".join(names[:NAMES]) + (f" and {len(names) - NAMES} more" if len(names) > NAMES else "")
            parts.append(f"{shown} from `{d}/`")
    if len(folders) > FOLDERS:
        rest = sum(len(v) for _, v in sorted(folders.items())[FOLDERS:])
        parts.append(f"{rest} more in {len(folders) - FOLDERS} other folders")
    return "; ".join(parts)


def grouped(paths, a, project, ext):
    scripts = "; ".join(f"`{short(s, project)}`" for s in a["scripts"]) or "no scripts"
    names = ", ".join(os.path.splitext(os.path.basename(p))[0] for p in paths[:5]) + (f" and {len(paths) - 5} more" if len(paths) > 5 else "")
    folders = sorted({os.path.dirname(short(p, project)) for p in paths})
    where = f"`{folders[0]}/`" if len(folders) == 1 else \
            f"{len(folders)} folders under `{os.path.commonpath(folders).replace(os.sep, '/')}/`"
    what = "assets" if ext == ".asset" else "prefabs"
    return f"- {len(paths)} {what} in {where} ({names}): {scripts}"


def short(path, project):
    return path[len(project):] if path.startswith(project) else path


def markdown(root, wanted=None, heading="#"):
    """The list for every Unity project in a checkout, as Markdown; wanted, a set of paths, keeps only those
    assets. Empty when there is no Unity project (or nothing wanted in one)."""
    L = []
    for project in projects(root):
        info = read(root, project)
        assets = {p: a for p, a in info["assets"].items() if wanted is None or p in wanted}
        if not assets:
            continue
        binary = [p for p, a in assets.items() if a["format"] == "binary"]
        v = version(root, project)
        L.append(f"{heading} Unity project `{project or './'}`" + (f" (Unity {v})" if v else "") + "\n")
        L.append("Which scripts each scene, prefab and ScriptableObject asset holds, matched by the GUID in each "
                 "script's `.cs.meta`. A MonoBehaviour that no scene or prefab holds, and no code adds with "
                 "AddComponent, never runs."
                 + (f" {len(binary)} of these files are binary-serialized: only the scripts and prefabs they name are "
                    "listed, and their field values can't be read." if binary else "") + "\n")
        for kind, ext in (("Scenes", ".unity"), ("Prefabs", ".prefab"), ("ScriptableObject assets", ".asset")):
            # a prefab or asset with no scripts, in it or in what it places, says nothing about the code; a scene always does
            group = [(p, a) for p, a in sorted(assets.items()) if p.endswith(ext) and (ext == ".unity" or p in info["live"])]
            if not group:
                continue
            L.append(f"{heading}# {kind} ({len(group)})\n")
            # many assets of one script, or many prefabs in one folder holding the same scripts, share a line:
            # a project's 40 dialogue assets or 60 rock prefabs say no more one by one
            key = (lambda p, a: tuple(a["scripts"])) if ext == ".asset" else \
                  (lambda p, a: (os.path.dirname(p), tuple(a["scripts"]))) if ext == ".prefab" else (lambda p, a: p)
            members = {}
            for p, a in group:
                members.setdefault(key(p, a), []).append(p)
            done = set()
            for p, a in group:
                k = key(p, a)
                if len(members[k]) < GROUP:
                    L.append(entry(p, a, project, ext, info["live"]))
                elif k not in done:
                    done.add(k)
                    L.append(grouped(members[k], a, project, ext))
            L.append("")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(usage=__doc__)
    ap.add_argument("checkout")
    ap.add_argument("--out")
    a = ap.parse_args()
    text = markdown(a.checkout)
    if not text:
        sys.exit("unity: no Unity project (Assets/ and ProjectSettings/ProjectVersion.txt) in " + a.checkout)
    if a.out:
        open(a.out, "w", encoding="utf-8").write(text)
        print(f"wrote {a.out}")
    else:
        print(text)


if __name__ == "__main__":
    main()
