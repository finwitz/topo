"""What a pull request touches on the map, as a comment for it.

`pipeline/changes.py ... --comment FILE` writes the comment; this posts it, once per pull request: a
later run updates the comment it finds. The GitHub Action in action.yml runs both.

usage: GITHUB_TOKEN=... python3 -I pipeline/pr_comment.py FILE --repo OWNER/NAME --pr NUMBER [--link URL]

  --link adds a link to the page that changes.py --page wrote

Every name in a comment comes from the code or the map, so a pull request can choose it: names are
written as code or with their markup escaped, and can't mention anyone, add an image or fake the mark
that says which comment is ours. A change that touches nothing on the map posts nothing, but still
updates a comment that is already there. With a token that may not write (a pull request from a fork),
it says so and leaves the pull request as it is.
"""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections import Counter

MARK = "<!-- topo-changes -->"
NOTHING = "<!-- topo-changes: nothing -->"
BOT = "github-actions[bot]"   # who a comment posted with a workflow's own token is from
LONGEST = 60000               # GitHub takes 65,536 characters
ROWS, NAMES = 10, 12          # rows of a table or a list, names of an area


def code(s, cell=False):
    """A name as code: nothing in it is read as Markdown, HTML, a mention or a reference"""
    s = re.sub(r"\s+", " ", "".join(c if c.isprintable() else " " for c in str(s or "?"))).strip() or "?"
    s = s if len(s) <= 120 else s[:119] + "…"
    if cell:
        s = s.replace("|", "\\|")   # a table splits its cells before it reads code
    tick = "`" * (max([0, *map(len, re.findall("`+", s))]) + 1)
    pad = " " if "`" in s else ""
    return f"{tick}{pad}{s}{pad}{tick}"


def words(s):
    """A name or a label as plain words"""
    s = re.sub(r"\s+", " ", "".join(c if c.isprintable() else " " for c in str(s or ""))).strip()[:160]
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    s = re.sub(r"([\\`*_\[\]|~$])", r"\\\1", s)
    return re.sub(r"(@|#|:(?=//)|www(?=\.))", "\\1\u200b", s)   # no mention, issue link or web link


def n_of(n, one, many=None):
    return f"{n:,} {one if n == 1 else many or one + 's'}"


def listed(items, limit):
    return ", ".join(items[:limit]) + (f" and {len(items) - limit:,} more" if len(items) > limit else "")


def area_of(m, nid):
    """The application and the part of it that a box is in: the first two levels, as the map shows them"""
    return (list(reversed(m.above(nid))) + [nid])[:2][-1]


def picture(m, found):
    """Which parts of the system the change is in and which reach it, as a small Mermaid chart"""
    touched, affected = found["touched"], found["affected"]
    inside, lines = {}, Counter()
    for nid in touched:
        inside.setdefault(area_of(m, nid), [0, 0])[0] += 1
    for nid, a in affected.items():
        inside.setdefault(area_of(m, nid), [0, 0])[1] += 1
        if area_of(m, nid) != area_of(m, a["through"]):
            lines[(area_of(m, nid), area_of(m, a["through"]))] += 1
    shown = sorted(inside, key=lambda i: (-bool(inside[i][0]), -sum(inside[i]), i))[:8]
    # only the lines that lead into a changed part: with every step between the others it is a tangle
    lines = {k: n for k, n in lines.items() if k[0] in shown and k[1] in shown and inside[k[1]][0]}
    if not lines:
        return ""
    apps = [i for i in {(m.above(x) or [x])[-1] for x in shown} if m.nodes[i].get("kind") == "app"]

    def label(i):
        app = (m.above(i) or [i])[-1]
        name = str(m.nodes[i].get("name") or i) + (f" ({m.nodes[app].get('name') or app})" if len(apps) > 1 and app != i and app in apps else "")
        # letters, digits and plain punctuation only: a chart that doesn't parse shows as an error
        name = re.sub(r"\s+", " ", re.sub(r"[^\w\s.,:/()&+'-]", " ", name)).strip()[:60].replace("&", "and")
        t, d = inside[i]
        return f"{name}<br>" + ", ".join([f"{t} changed"] * bool(t) + [f"{d} {'depends' if d == 1 else 'depend'} on it"] * bool(d))

    at = {i: f"a{k}" for k, i in enumerate(shown)}
    used = {i for k in lines for i in k}   # a part that nothing else reaches is in the table
    out = ["```mermaid", "flowchart LR"]
    out += [f'  {at[i]}["{label(i)}"]{":::changed" if inside[i][0] else ""}' for i in shown if i in used]
    out += [f"  {at[a]} -->|{n}| {at[b]}" for (a, b), n in sorted(lines.items(), key=lambda kv: (-kv[1], kv[0]))]
    return "\n".join([*out, "  classDef changed stroke:#de4227,stroke-width:3px", "```"])


def markdown(m, found, report):
    """The comment for what impact() found. report is its full report()."""
    touched, affected = report["touched"], report.get("affected", [])
    files, new = report["files"], report.get("new_files", [])
    if not touched:
        return (f"{MARK}\n{NOTHING}\n### What this change touches\n\nNothing on the map of {words(m.meta.get('title') or m.name)}: "
                f"no box cites a line of the {n_of(len(files), 'changed file')}"
                + (f", and {n_of(len(new), 'new file')} {'is' if len(new) == 1 else 'are'} not on it yet" if new else "") + ".\n")

    def app(nid):
        return (m.above(nid) or [nid])[-1]

    home = {app(x["id"]) for x in touched}
    away = [x for x in affected if app(x["id"]) not in home]
    it = "it" if len(touched) == 1 else "them"
    out = [MARK, "### What this change touches", ""]
    outside = f"outside {words(m.nodes[next(iter(home))].get('name'))}" if len(home) == 1 else "in other applications"
    out += [f"**{n_of(len(touched), 'box', 'boxes')}** on the map of {words(m.meta.get('title') or m.name)}"
            + (f", and **{len(affected):,} more** that {'depends' if len(affected) == 1 else 'depend'} on {it}" if affected else f". Nothing else on the map depends on {it}")
            + (f", {'' if len(affected) == 1 else f'{len(away):,} of them '}{outside}" if away else "") + ".", ""]
    for x in [x for x in touched if x["change"] in ("removed or renamed", "file deleted")][:3]:
        still = x.get("still_named_in", [])
        if still:
            out += [f"**Still in use:** {code(x['name'])} was removed or renamed, and {n_of(len(still), 'file still uses', 'files still use')} "
                    f"the name: {listed([code(s) for s in still], 5)}.", ""]
        elif x["used_by"]:
            out += [f"**Still in use:** {code(x['name'])} is gone, and {n_of(x['used_by'], 'box uses', 'boxes use')} it on the map.", ""]
    chart = picture(m, found)
    if chart:
        out += [chart, ""]

    # with one application on the map, its name says nothing
    several = sum(n.get("kind") == "app" for n in m.nodes.values() if n.get("parent") not in m.nodes) > 1
    out += ["| Changed | What | Where | Used by |", "|---|---|---|--:|"]
    for x in touched[:ROWS]:
        where = [str(m.nodes[i].get("name") or i) for i in reversed(m.above(x["id"]))][0 if several else 1:][-3:]
        out.append(f"| {code(x['name'], True)} | {x['change']}{', not sure' if x.get('sure') is False else ''} | {words(' › '.join(where))} | {x['used_by']:,} |")
    out += ["", f"and {len(touched) - ROWS:,} more boxes"] if len(touched) > ROWS else []

    def fold(title, rows):
        return ["", f"<details><summary>{title}</summary>", "", *rows, "", "</details>"]

    if affected:
        areas = {}
        for x in affected:
            areas.setdefault(area_of(m, x["id"]), []).append(x)
        rows = [f"- **{words(m.nodes[a].get('name') or a)}** ({len(xs):,}): {listed([code(x['name']) for x in xs], NAMES)}"
                for a, xs in sorted(areas.items(), key=lambda kv: (-len(kv[1]), kv[0]))]
        direct = sum(x["hop"] == 1 for x in affected)
        out += fold(f"<b>{n_of(len(affected), 'box depends', 'boxes depend')} on {it}</b>, {direct:,} directly",
                    rows[:ROWS] + ([f"- and {len(rows) - ROWS:,} more parts"] if len(rows) > ROWS else []))
    for key, title in (("crosses_apps", "between applications"), ("connections_to_check", "with its evidence in the changed lines")):
        found_rows = report.get(key, [])
        if found_rows:
            rows = [f"- {code(x['from']['name'])} → {code(x['to']['name'])}: {words(x.get('label') or x['kind'])}"
                    + (f" ({code(x['evidence'])})" if x.get("evidence") else "") for x in found_rows[:2 * ROWS]]
            out += fold(f"<b>{n_of(len(found_rows), 'connection')}</b> {title}",
                        rows + ([f"- and {len(found_rows) - 2 * ROWS:,} more"] if len(found_rows) > 2 * ROWS else []))
    out.append("")
    for key, title in (("features", "Features"), ("features_downstream", "Features further on")):
        if report.get(key):
            out += [f"**{title}:** {listed([words(f['name']) for f in report[key]], NAMES)}", ""]
    if report.get("flows"):
        out += ["**Flows:** " + listed([f"{words(f['name'])} (step{'s' if len(f['steps']) > 1 else ''} {', '.join(map(str, f['steps']))})" for f in report["flows"]], NAMES), ""]
    if report.get("tests"):
        out += [f"**Tests that cover {it}:** {listed([code(t['name']) for t in report['tests']], NAMES)}", ""]
    if new:
        out += [f"**New, not on the map yet:** {listed([code(f['path']) for f in new], NAMES)}", ""]

    notes = ["Worked out from git and the map, with no agent. It knows the connections the map has, so search the code too."]
    late = max((r.get("commits_since_the_map") or 0 for r in report["repositories"]), default=0)
    if late:
        notes.append(f"The map is {n_of(late, 'commit')} older than where this branch starts.")
    if any(r.get("note") for r in report["repositories"]):
        notes.append("The commit the map was read at isn't in this checkout, so boxes may be off: fetch the whole history, or refresh the map.")
    elif any(x.get("sure") is False for x in touched):
        notes.append("<b>Not sure</b>: those lines had already changed since the map was made.")
    tail = [f"<sub>{' '.join(notes)}</sub>", ""]
    if len("\n".join(out + tail)) > LONGEST:   # names can be long: then the first lines have to do
        out = out[:4] + ["The rest is too long for a comment.", ""]
    return "\n".join(out + tail)


def api(method, path, body=None):
    base = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    req = urllib.request.Request(f"{base}/{path}", method=method, data=json.dumps(body).encode() if body is not None else None, headers={
        "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "topo", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def ours(repo, pr):
    """The comment an earlier run left. Anyone can write our mark, so the author has to match too."""
    for page in range(1, 31):
        got = api("GET", f"repos/{repo}/issues/{pr}/comments?per_page=100&page={page}")
        for c in got:
            if (c.get("user") or {}).get("login") == BOT and (c.get("body") or "").startswith(MARK):
                return c
        if len(got) < 100:
            return None
    return None


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(usage=__doc__)
    ap.add_argument("file")
    ap.add_argument("--repo", required=True)
    ap.add_argument("--pr", required=True, type=int)
    ap.add_argument("--link")
    a = ap.parse_args()
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", a.repo):
        sys.exit(f"pr_comment: {a.repo!r} isn't OWNER/NAME")
    if not os.environ.get("GITHUB_TOKEN"):
        sys.exit("pr_comment: no GITHUB_TOKEN in the environment")
    with open(a.file, encoding="utf-8") as f:
        body = f.read()
    if a.link and NOTHING not in body and re.fullmatch(r"https://[^\s()<>\"]+", a.link):
        body += f"\n[See it on the map]({a.link})\n"
    try:
        old = ours(a.repo, a.pr)
        if old:
            if old["body"].strip() == body.strip():
                print("comment: already up to date")
                return
            c = api("PATCH", f"repos/{a.repo}/issues/comments/{old['id']}", {"body": body})
            print(f"comment updated: {c['html_url']}")
        elif NOTHING in body:
            print("comment: nothing on the map is touched, so none was posted")
        else:
            c = api("POST", f"repos/{a.repo}/issues/{a.pr}/comments", {"body": body})
            print(f"comment posted: {c['html_url']}")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 404):   # a fork's token only reads
            print(f"::notice::Topo couldn't comment on this pull request (GitHub said {e.code}). The workflow needs "
                  "'pull-requests: write', and a pull request from a fork never gets it; the summary of this run has the same text.")
            return
        sys.exit(f"pr_comment: GitHub said {e.code} {e.reason}")
    except OSError as e:
        sys.exit(f"pr_comment: {e}")


if __name__ == "__main__":
    main()
