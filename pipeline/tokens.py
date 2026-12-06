"""Sum the tokens a mapping run used, from its Claude Code transcripts.

usage: python3 -I pipeline/tokens.py PATH [PATH ...] [--match TEXT] [--since TIME] [--until TIME]
                                     [--scope run|agents] [--gallery gallery/<map>/gallery.json]

Each PATH is a transcript (.jsonl) or a folder searched for them: Claude Code keeps a session's
transcript in ~/.claude/projects/<project>/<session>.jsonl and its agents' in the folder of the same
name, under subagents/. Every model reply is counted once (a reply written over several lines repeats
its usage), as everything it read or wrote: input, cache writes, cache reads and output.

--match keeps only the transcripts that mention TEXT, such as the map's folder: a session that also did
other work is then left out, and its mapping agents are kept. --since and --until keep the replies in a
time window (ISO 8601, as the transcripts write them, e.g. 2026-12-05T10:20). --scope says what the
figure covers: "run" (the default) for the session and its agents, "agents" for its agents alone, which
keeps only the transcripts in a subagents/ folder: the session that led the run mentions the map's folder
too, and would otherwise be counted. It prints the result as JSON; --gallery writes it as the "tokens" field of a
gallery map's gallery.json, which the gallery's card shows.
"""
import argparse
import glob
import json
import os
import sys


def transcripts(paths):
    out = []
    for p in paths:
        p = os.path.expanduser(p)
        if os.path.isdir(p):
            out += sorted(glob.glob(os.path.join(p, "**", "*.jsonl"), recursive=True))
        elif os.path.isfile(p):
            out.append(p)
        else:
            sys.exit(f"tokens: no transcript or folder at {p}")
    return out


def count(files, match=None, since=None, until=None):
    """{"total", "cache_read", "output", "transcripts", "replies"} over the files that mention match (all,
    without it), counting the replies timestamped in [since, until]."""
    seen, used = set(), 0
    total = cache_read = output = 0
    for f in files:
        with open(f, encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
        if match and not any(match in line for line in lines):
            continue
        used += 1
        for line in lines:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            msg = d.get("message") if isinstance(d, dict) else None
            usage = msg.get("usage") if isinstance(msg, dict) else None
            if not isinstance(usage, dict):
                continue
            ts = d.get("timestamp") or ""
            if (since and ts < since) or (until and ts > until):
                continue
            key = msg.get("id") or (f, d.get("uuid"))
            if key in seen:
                continue
            seen.add(key)
            read = usage.get("cache_read_input_tokens") or 0
            out = usage.get("output_tokens") or 0
            total += (usage.get("input_tokens") or 0) + (usage.get("cache_creation_input_tokens") or 0) + read + out
            cache_read += read
            output += out
    return {"total": total, "cache_read": cache_read, "output": output, "transcripts": used, "replies": len(seen)}


def main():
    ap = argparse.ArgumentParser(usage=__doc__)
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--match")
    ap.add_argument("--since")
    ap.add_argument("--until")
    ap.add_argument("--scope", choices=("run", "agents"), default="run")
    ap.add_argument("--gallery")
    a = ap.parse_args()
    files = transcripts(a.paths)
    if a.scope == "agents":
        files = [f for f in files if "subagents" in os.path.normpath(f).split(os.sep)]
        if not files:
            sys.exit("tokens: --scope agents found no agent transcripts (in a subagents/ folder) under those paths")
    c = count(files, a.match, a.since, a.until)
    if not c["replies"]:
        sys.exit("tokens: no model replies in those transcripts" + (f" that mention {a.match!r}" if a.match else ""))
    tokens = {"total": c["total"], "cache_read": c["cache_read"], "output": c["output"]}
    if a.scope != "run":
        tokens["scope"] = a.scope
    print(json.dumps(tokens))
    print(f"tokens: {c['replies']} replies in {c['transcripts']} transcript(s); "
          f"{c['cache_read'] / c['total']:.0%} read from the cache", file=sys.stderr)
    if a.gallery:
        with open(a.gallery, encoding="utf-8") as f:
            entry = json.load(f)
        entry["tokens"] = tokens
        with open(a.gallery, "w", encoding="utf-8") as f:
            f.write(json.dumps(entry, indent=1, ensure_ascii=False))
        print(f"wrote the tokens of {a.gallery}", file=sys.stderr)


if __name__ == "__main__":
    main()
