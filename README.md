<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="brand/logo/svg/topo-logo-dark.svg">
    <img alt="Topo" src="brand/logo/svg/topo-logo-light.svg" width="600">
  </picture>
</h1>

A zoomable map of a software system, read from its code. Topo shows a set of applications from the
whole system down to single functions, with every connection between them, and checks every claim on
the map against the code it cites.

![Topo in 16 seconds: from the whole system down to one function, the code it cites, what calls what, and the one command that starts a map](docs/topo-16s.gif)

The full tour, 48 seconds with sound:

https://github.com/user-attachments/assets/f2e601e3-e675-4e6e-b285-9ace4b36fec0

**What it costs.** Topo is free and open source. A map runs on your own Claude Code or Codex plan and
uses its tokens: about 4.4 million for a small repository, and 26 to 70 million for werkzeug (about 180
code files), 93 to 98% of them re-read from the prompt cache. The numbers for each run are below.

Codebases grow until nobody can draw the whole system, and the documents drift from what the code
does. Topo is a way to get the real picture back: agents read the code in parallel and write
structured claims with evidence, scripts check every claim they can, and a person decides what is
shared.

## See an example

**Open the example in your browser** from the website link under *About* on this repository's page
(GitHub Pages hosts it), or clone the repository and open `maps/saleor/dist/index.html`: Saleor, the
open-source commerce platform (its API, its Dashboard and four of its apps), mapped from source in
about 30 minutes by eleven agents. 2,120 boxes, 2,763 connections and four guided flows that cross all
three applications, with every one of its 835 function-level boxes citing a line that matches. Its
analysis is in [`maps/saleor/ANALYSIS.md`](maps/saleor/ANALYSIS.md).

The same website link opens the **gallery**: FastAPI, the MCP Python SDK, Hono, Chop Chop (Unity's
open-source game, read from its C# and its scenes and prefabs), Miniflux (a feed reader in Go) and
PocketBase (a backend in one Go executable, with its JavaScript dashboard), each mapped with Topo at
standard depth, the first three with 36 to 61 million tokens each, Chop Chop's three mapping agents with
49 million, Miniflux's four with 88 million and PocketBase's seven with 115 million,
with their sources in [`gallery/`](gallery/). `pipeline/tokens.py` sums a run's tokens from its Claude
Code transcripts, or its mapping agents' alone with `--scope agents`.

![The Saleor example map at its top level: three applications, the outside services they use, and the connections between them](docs/saleor-overview.jpg)

## Map your own repository

You need git, Python 3.10 or later (the standard library only) and a coding agent:
[Claude Code](https://docs.claude.com/en/docs/claude-code/overview) or Codex as a plugin, or any agent
that can read files and run commands (see [Other agents](#other-agents)), on macOS or Linux. On Windows, run
it inside [WSL](https://learn.microsoft.com/windows/wsl/install). The mapping scripts use only Python
and git, and their unit tests pass on Windows itself in CI, but mapping there is untried, and the checks
(`test/run.sh`) and the leak-guard hook are shell scripts.
Topo installs as a Claude Code plugin. Clone this repository once, then add it as a plugin
marketplace and install the plugin from it:

```bash
git clone https://github.com/finwitz/topo.git
```

```bash
claude plugin marketplace add ./topo
```

```bash
claude plugin install topo@topo
```

Then, in any project, start Claude Code and map the code you're in:

```
/topo:map
```

or name a local path or a git URL: `/topo:map ~/code/your-app`. Several repositories that make up one
system go on one map, side by side: `/topo:map ~/code/api ~/code/web ~/code/worker`. An Android app
package maps too: `/topo:map ~/Downloads/app.apk` (see [Android app packages](#android-app-packages)). To update the
plugin later, `git -C topo pull`, then `claude plugin marketplace update topo` and
`claude plugin update topo@topo`.

**How deep.** Choose how far down a map goes, in plain words or with `--depth`:

| Depth | What it maps | For |
|---|---|---|
| `overview` | applications, subsystems, modules and files; only the entry points at function level | a first look, a large codebase, a quick share |
| `standard` (default) | down to the functions and classes that carry the logic | most maps |
| `deep` | every public class, function and method | the code you own and work in every day |

`/topo:map --depth deep`, or "map this, just an overview". The first time you map without naming a
depth, Topo asks which you want and whether to keep it as your default; change it later with
`python3 -I topo/pipeline/settings.py --set-depth deep` (it lives in `~/.config/topo/config.json`).
Anything in between is a depth of your own, defined once in that file from one of the three:

```json
{"depths": {"review": {"based_on": "standard", "symbols": 0.4, "excerpts": 6,
                       "about": "the main functions only, for a quick review"}}}
```

Then "map this at review depth", or make it your default. `python3 -I topo/pipeline/depths.py` lists the
depths your machine knows with their floors, and its `--help` names every field. A map keeps its depth in
its own config, so its floors travel with it. Whatever the depth, every box cites real lines, and the
depth check holds the map to that depth's floors before you get it: no depth can turn the precision
checks off.

The `map` skill runs the whole method:

1. `pipeline/init.py` takes a snapshot of each repository's last commit, sets up the map folder at
   `~/topo-maps/<name>/` and writes an orientation: languages, the largest folders, manifests, entry
   points and how many mapping agents the code needs. Vendored folders (`vendor/`, `node_modules/`,
   Unity's `Assets/Standard Assets/` and `Assets/Plugins/`) don't count as the project's code, and
   neither do the methods Unity calls by name, such as `Update`, when the depth check counts public
   definitions. A library copied into a folder of the project's own naming (`lib/`, `Assets/Addons/`)
   is left out too once `topo.config.json` lists it under `"vendored"`.
2. Claude reads the docs and entry points, draws the top levels (applications, subsystems and outside
   services) and splits the code into areas.
3. One mapping agent per area reads its code and writes its slice of the map, citing files and lines.
4. Scripts check every citation against the snapshot, merge the slices, write guided flows and an
   analysis, and Claude opens the finished page for you.

Before it starts, Claude asks once whether you have a roadmap, a PRD or a feature list for the product.
With one, the map also shows what was planned and is not in the code yet (the Features view, below);
without one you can still have the feature tree from the code alone, or leave the view out.

The map is one HTML file, `~/topo-maps/<name>/dist/index.html`. Open it locally, send it, or host it
anywhere static. `ANALYSIS.md` (coupling, the most depended-on parts, duplication, unfinished work) and
`BUILDOUT.md` (a draft plan) sit next to it.

**How long, and how much.** At standard depth, a small repository (up to about a hundred code files) is
one agent and takes minutes. Larger code gets one agent per area of about 100 to 300 boxes, all running
in parallel, so the time stays about the same while usage grows: the Saleor example took eleven agents.
A map takes as long as its largest area, so splitting into more, smaller areas makes it finish sooner,
and the depth check still holds it to the floors of the suggested number, so it goes no deeper; the
briefs flag an area far larger than the rest. In a test on werkzeug at standard, 24 small areas mapped
in 6 minutes where 3 large ones took 19, with fewer tokens, and left more references between areas to
fix after merging.
Each agent works through a full context of reading, so the skill tells you the plan and waits for your
yes before it launches more than four. In Claude Code the mapping agents run on Sonnet, which in our
tests mapped as deep as Opus at a lower price per token, since the depth check holds every map to the
same floors; ask for another model when you start the map if you want one.

Measured on 28 November 2026 in Claude Code (Opus 5.5 planning, Sonnet 5.5 mapping), counting every
token the session and its agents read or wrote:

| Repository | Depth | Agents | Tokens | From cache | Written | Minutes | Boxes |
|---|---|---|---|---|---|---|---|
| itsdangerous (15 Python files) | standard | 1 | 4.4 million | 93% | 48 thousand | 7 | 123 |
| werkzeug (about 180 code files) | overview | 1 | 26 million | 98% | 150 thousand | 21 | 263 |
| werkzeug | standard | 3 | 70 million | 98% | 420 thousand | 24 | 650 |
| werkzeug | deep | 7 | 54 million | 96% | 550 thousand | 17 | 1,067 |

Almost every token is an agent re-reading its own context from the prompt cache, so how the work is
split moves the total more than depth does: werkzeug at deep, in seven small areas, used fewer tokens
than at standard in three large ones, while the tokens written grow with depth. Deep boxed 617 of
werkzeug's 623 public definitions.

**What it touches.** Your repositories are read only: Topo maps committed files from `git archive`, so
uncommitted work never reaches the map and nothing in your clone changes. The snapshot leaves out
symbolic links, so no tool reads a file outside a repository through one. Topo runs no service of its
own; the agents read your code through Claude Code, and the map stays on your machine.

**Keeping it current.** `/topo:refresh` lists the boxes whose cited lines changed since the mapped
commit and re-runs only the agents for those areas. On a map with a Features view it also names the
features those changes touch, and brings `features.json` in line with the refreshed boxes.

Not using Claude Code? The method is plain: [`MAPPING_PLAYBOOK.md`](MAPPING_PLAYBOOK.md) describes it
for any agent that can read files and run commands, and the skills in `.claude/skills/` are the same
steps.

### Other agents

**Codex.** The same clone is a Codex plugin marketplace too:

```bash
codex plugin marketplace add ./topo
```

```bash
codex plugin add topo@topo
```

Then ask Codex to map the code you're in with Topo's map skill. Codex's sandbox can't start the
browser that the smoke test uses, so it ends by giving you that command to run yourself.

**Any other agent** that can read files and run shell commands (Gemini CLI, Cursor, opencode and
others): tell it to read `topo/.claude/skills/map/SKILL.md` and follow it. The skills say where Topo's
tools are relative to themselves, and every step is a Python command. These agents are untested.

The model doesn't change what a map has to pass. The checks that end every map, on whichever model
draws it, are the same: every citation exists in the snapshot, cited lines match their symbols, the
code's public definitions have boxes, and the page renders. A run that misses them is sent back, not
handed over. Each finding an agent reports is checked again in the code before it reaches you.

### Ask a map while you code

The plugin also starts Topo's map server (Model Context Protocol, MCP), so the agent you code with can
ask a finished map about the code in front of it, in Claude Code and in Codex alike:

- `topo_owner`: which box owns this file and line, where it sits in the system, and the features it builds
- `topo_box`: what a box is and does, its files and lines, what it calls and what calls it, its features
- `topo_changes`: what the change you're making touches and what depends on that, in other applications
  too: from your branch and uncommitted work, or any two commits
- `topo_connections`: what depends on this and what it depends on, up to four hops
- `topo_features`: what the product does, from the Features view: the feature tree (built, partial or
  documents only), one feature's boxes and entry points, and how a roadmap or feature list scores
- `topo_find`, `topo_flow`, `topo_analysis`: search, walk a guided flow, read the analysis

Ask in plain words ("what does this branch touch?") and the agent picks the tools. The
server reads the maps in `~/topo-maps/` (and the folders listed in `$TOPO_MAPS`), never changes them,
and says when a clone has moved on since its map was made. With several maps, it answers from the one
whose clone holds the project you're in: the workspace your client shares with it (its MCP roots, which
is how it knows under Codex), else the folder the client started it in. It needs only Python and git. Any other
MCP client (Cursor, Gemini CLI and others) starts it with this in its MCP settings:

```json
{"mcpServers": {"topo": {"command": "python3", "args": ["-I", "/path/to/topo/pipeline/mcp_server.py"]}}}
```

#### What a change touches

`topo_changes` reads a change from git and places it on the map, with a script and no agent run, so it costs no
mapping tokens. It names the boxes whose cited lines changed, the symbols removed or renamed and the files that
still use them, everything that depends on those boxes, the connections between applications on the way, the
connections whose evidence changed, and the features and flows involved. It also lists the new files the
map doesn't show yet.

An edit to comments or blank lines counts as no change. In a big shared file, what counts as depending on the
change is what uses a function or type that changed; the rest is listed apart, as using the same file. Topo reads
that from the text of the code, in the languages it knows best (Python, JavaScript, TypeScript, Go, Java, Kotlin,
C#, Swift, Rust, PHP, Ruby, C and C++), and where it can't tell, everything that uses the file counts.

Without Claude Code or Codex, run it yourself:

```bash
python3 -I pipeline/changes.py ~/topo-maps/<name> --base main --folder <your checkout> --page
```

`--page` also draws it: a copy of the map's page (`dist/changes.html`, beside the map's own) that opens on the
**Changes** view. The changed boxes are filled, the boxes that depend on them outlined and the rest dimmed, at
every zoom, with only the connections that lead to the change. A list beside the map flies to each box, says
where an old name is still used, and can narrow to direct dependents. Ask your agent to draw the change and
it runs the same command. The page is one file you can send to a reviewer: like any map page it
describes the code it was made from, so share it as you would the code.

The map can be older than your branch: the changed lines are carried back to the commit the map was read
at, and a box whose lines had already changed since is marked as not sure. It works in a git worktree or
another clone of the repository, and writes nothing there. It knows the connections the map has, so a
caller the map missed is missing here too; only for a removed or renamed symbol does it also search your code.

#### On every pull request

The same summary can be a comment on each pull request: how many boxes it touches and how many depend on them,
old names still in use, a small chart of the parts it reaches, the changed boxes in a table, and the features,
flows and tests involved. It is one comment, updated on every push, and a pull request that touches nothing on the
map, or changes only comments, gets none. It needs no agent, model or API key.

Commit the map to the repository it describes (its `topo.config.json`, `skeleton.json` and `parts/`, and
`flows.json` and `features.json` if it has them), in `.topo/` for example, and add `.github/workflows/topo.yml`:

```yaml
name: topo
on: pull_request
permissions:
  contents: read
  pull-requests: write
jobs:
  changes:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0   # the change is read from the history
      - uses: finwitz/topo@v0.8.1
        with:
          map: .topo
```

The page with the change drawn on it is attached to the run and linked from the comment, for people signed in to
GitHub who can see the repository. Each page takes a few megabytes of the account's storage for 14 days
(`page-days: "30"` changes that, `page: "false"` leaves pages out); when one can't be attached, the comment goes
out without the link. The map and the comments are as public as the repository they are in. A pull request from a
fork gets no comment, because GitHub gives its workflow a token that can only read: the same text is in the run's
summary. Anywhere else, `changes.py --comment FILE` writes the comment as Markdown.

## What the map does

- **Semantic zoom.** As many levels as the code has: from the whole ecosystem through applications,
  subsystems and modules down to classes and their methods (a deep map of werkzeug has eight). The level
  rail names each level on the path you're on. A box opens into its children once it is big enough on
  screen; at the deepest level a card shows what the code does, how it works and a verbatim excerpt, and
  the rail moves to that level (Function, Method) once the view closes in on the card.
- **Connections that roll up.** Calls, network requests, reads and writes, triggers and tests are
  drawn between whatever boxes are visible, bundled and counted as you zoom out.
- **Evidence.** Every box cites the files and lines it came from, linked into the code at the mapped
  commit when the repository is on GitHub, GitLab or Bitbucket. Boxes known only from documents are drawn dashed, inferred ones
  dotted.
- **Details.** Click a box for how it works, its files, what it uses and what uses it.
- **Guided flows.** Narrated walkthroughs that fly the camera along a real path through the system,
  step by step, with replay.
- **Features.** What the product does for its users, as a tree of areas and features, each
  one citing the boxes that build it and marked built, partial or documents only. Give it a roadmap,
  a PRD or a competitor's feature list and it scores the list against the code: matched, not found
  (with the terms searched for, run again by a script), or to check by hand. One agent writes it from
  the finished map, with about 3.5 million tokens on the Saleor example (`pipeline/features.py`); click
  a feature to light it up on the map. The `map` skill asks for the list before it starts, and the view
  can be added to a finished map later without mapping again. Once a map has it, the feature tree goes
  wherever the map is read: the map server's answers name the features a box builds, and a refresh
  says which features a change touches and keeps the tree in step with the code.
- **Insights.** The strongest coupling between subsystems, the most depended-on parts, unfinished work
  with the most dependents, and build status by subsystem.
- **Stack, search, boundaries and export.** Every outside service and technology, search with `/`,
  what the map covers and where its risk is, and export of any view: a PNG image, or an SVG drawing of
  its boxes, labels and connections (`export svg` in the search field) that stays sharp in slides and
  can be edited.
- **One file.** Each map is a single HTML page: d3 comes from cdnjs and fonts from Google Fonts,
  everything else is inline. Light and dark themes and a phone layout.

## How a map is made

[`MAPPING_PLAYBOOK.md`](MAPPING_PLAYBOOK.md) is the method, and the Claude Code skills in
`.claude/skills/` run it the same way every time:

1. **Check out** every repository from `git archive` at the commit you map, so uncommitted work never
   reaches the map and the clones are never touched (`pipeline/init.py` for a new map,
   `pipeline/checkout.py` after that). Only files and folders are written: a symbolic link is left out,
   as it could point anywhere on your machine.
2. **Draw the skeleton**: one box per application, its subsystems and the outside services.
3. **Split the code into areas** and write one brief per mapping agent (`pipeline/brief.py`), which
   catches files owned twice. A route declared in two areas' files (a root router that forwards to a
   handler elsewhere) is boxed by the first area only; the other's brief says to reference its id. In a Unity project, `pipeline/unity.py` lists which scripts each scene,
   prefab and ScriptableObject asset holds (`init.py` writes it to `unity.md`), and each brief carries
   the part for its own files; many assets of one script, or prefabs in one folder holding the same
   scripts, share a line. A scene names the prefabs it places by folder and only counts scenery, the
   prefabs with no scripts in them or in what they place, which the list leaves out.
   Binary-serialized projects give the scripts but not their field values.
4. **Map in parallel**: one agent per area writes a slice of the map in the format
   [`pipeline/SCHEMA.md`](pipeline/SCHEMA.md) defines, and validates it against the code
   (`pipeline/validate.py --repo`). Each agent writes its findings to a file in the map's `work/` folder
   as it finds them, so a long run keeps the early ones. An agent that stops partway (a usage limit) is resumed rather than
   started again, since a new one reads its whole area again.
5. **Merge and check**: `finish.py` copies the slices into the map, names every area whose slice is
   missing, cut off or empty, and runs every check in one step:
   `validate.py` on the slices together, `refs.py` (references with no exact box), `build.py` (the
   page), `symcheck.py`, which checks that every symbol cites the line where it is defined, and
   `depthcheck.py`, which checks that the code's public definitions have boxes. Their floors are what
   keep a map's depth and precision the same whichever model draws it.
6. **Analyze**: `analyze.py` writes the connections between applications, coupling, the most
   depended-on parts, duplication, unfinished work and a draft build-out plan. Calls into the code from
   an engine, the hosting platform or a person (Unity running `Update`, a user's click) don't count as
   coupling; the analysis says how many it left out.

`routes.py` reads Spring controllers in Java and Kotlin. It combines literal class and method
paths, keeps variables such as `{id}` and cites the method name. It skips computed paths.

`routes.py` also reads ASP.NET Core controllers in C#: class `[Route]` paths and method
`[HttpGet]`, `[HttpPost]`, `[HttpPut]`, `[HttpPatch]`, `[HttpDelete]` and `[AcceptVerbs]` paths. The
path is the first unnamed argument or `Template = ...`, so named arguments such as `Name` and `Order` are
ignored, and a method `[Route]` supplies the path when its `[Http...]` attribute has none. A
computed method `[Route]` skips the method. An empty method path is the class path, or `/` when the
class has none.
`[controller]` and `[action]` are filled in lower case, with an `Async` ending dropped from the
action name, method paths starting with `/` or `~/` replace the class path, `{id:int}` and `{id?}`
are written as `{id}`, and `{*rest}` or `{**rest}` are written as `{rest:path}`. It cites the
method's line, skips computed paths (string constants, below, are read) and methods with no path on
themselves or their class, and does not read conventional routes or prefixes added when the server starts.

A controller without a `[Route]` takes the one of its nearest base class, which can be in another file or
outside the folder you read, and it also lists the methods it inherits, under its own name. A partial
class is read as one, whichever file holds its `[Route]`. An abstract or generic class lists nothing
itself. A path can be built from string constants, as in `[Route(Paths.Api + "/users")]` or
`[HttpGet($"{Paths.Users}/{{id}}")]`; the constants (`const` or `static readonly`, also through
`using static`) can be in any C# file of the repository. When the class path is computed another way, or
comes from a project's own attribute such as `[ApiRoute]`, only method paths starting with `/` or `~/` are
listed.

It reads ASP.NET Core minimal APIs too: `MapGet`, `MapPost`, `MapPut`, `MapPatch`, `MapDelete` and
`MapMethods`, on the app or on a `MapGroup`. It follows a group through variables and into the methods it
is passed to, in any file of the repository: extension methods such as `api.MapUsers()`, modules called
through an interface, and Carter modules. A method that nothing in the repository calls is listed as if it
were called with the app itself. When a path or the group it is mapped on isn't certain, the route is left
out: a path passed second to the project's own `MapGet(handler, path)`, a prefix made from a type's name,
or an endpoint class that only a package calls, as the package may add a prefix. `Map`, `MapFallback` and
what libraries map, such as health checks and SignalR hubs, are not listed.

`routes.py` reads NestJS controllers in `.ts` files. It combines the `@Controller` path, given as a
string, a list of strings or `{ path }`, with the path of each method's `@Get`, `@Post`, `@Put`,
`@Patch`, `@Delete` or `@All` (as `ANY`), keeps variables such as `:id` and cites the method's line.
A list of paths gives a route for each path. It adds `app.setGlobalPrefix('api')` to every path only
when the folder has exactly one such call with a literal prefix and no options. It skips computed
paths and decorators inside comments; versioning is not read.

For Next.js, `routes.py` cites exported handlers in `app/` (`route.ts` or `route.js`) and default
exports in `pages/api/` (`ANY`). It drops route groups such as `(shop)`, reads `[id]` as `{id}` and
`[...rest]` as `{rest:path}`. `[[...rest]]` also answers at the path before it, so it gives two
routes: `app/api/[[...rest]]` is `/api` and `/api/{rest:path}`. An `app/` folder containing
`package.json` is a project root, not the router folder. It does not apply `basePath` or rewrites.

`skim.py` reads Go package comments and documented exported functions, methods and types.
It follows imports within the same Go module using the nearest `go.mod`, skipping `vendor/`
and `_test.go` files.

For Laravel applications using `routes/web.php`, `routes/api.php` (prefixed with `/api`) or
`app/Http/routes.php`, `routes.py` reads literal paths on direct `Route` calls inside and outside
middleware groups. It skips computed paths and prefixed groups.

For Rails, `routes.py` reads `config/routes.rb` and the `config/routes/` files it draws: `root`, `get`,
`post`, `put`, `patch`, `delete` and `match` with literal paths, and every route of `resources` and
`resource`, nested and inside `namespace`, `scope`, `member`, `collection` and `shallow`. It follows
`only:`, `except:`, `param:` and `path:`, and leaves out the form pages of an API-only app. Parameters
stay as Rails writes them (`:id`, `:post_id`), an update is both `PATCH` and `PUT`, and an optional part
such as `/top(/:length)` gives two paths. Each route cites its line, so the routes of one `resources`
call share it. A `concern` gives its routes to each resource that uses it, and they cite the lines inside
the `concern` block. It leaves out `devise_for`, `mount`, loops, computed paths, concerns that a gem
supplies as an object, and the routes of engines.

To keep a map current, `drift.py` lists the boxes whose cited lines changed since the mapped commit,
grouped by area, so only those agents run again, and the features they build when the map has a
Features view. `contracts.py` checks every route a caller uses
against the routes its target serves; for an ASP.NET server it ignores case in paths, as ASP.NET does.

### Android app packages

Give `init.py` (or `/topo:map`) an `.apk` or `.aab` and `pipeline/apk.py` decompiles it with
[jadx](https://github.com/skylot/jadx), which you install once (on a Mac, `brew install jadx`; it needs
Java). The decompiled files become a git repository of one commit in the map's `clones/` folder, laid
out as `sources/` (the app's own classes), `vendor/` (the libraries it bundles, such as androidx and
OkHttp, and the renamed classes that aren't the app's; none of it is mapped as the app's code) and `resources/` (the manifest, `res/` and `assets/`,
text files only). `init.py` also writes `android.md`: the manifest's activities, services, receivers
and providers (which Android starts by name, so the map draws them as calls from the system), which are
exported, deep links, permissions and risky flags, the HTTP endpoints its Retrofit interfaces call, the
hosts its code names, and its libraries and native code. Each mapping agent's brief carries the part for
its own files. To refresh the map for a newer version, run
`python3 -I pipeline/apk.py new.apk --out <map>/clones/<name>`: it commits the new version over the
old one, so `drift.py` shows what changed between them.

A release build is usually obfuscated: R8 or ProGuard renames most classes and moves them, the
libraries' and many of the app's own, into short packages such as `g1/` and `xl/`. A library can't use
the app's classes, so `apk.py` sorts the renamed classes one by one, wherever R8 put them (it moves
some of the app's into library packages too): one that names an app class stays in `sources/`, and the
rest go to `vendor/`. R8 also merges classes, a library's with the app's, so a class naming only one
app class isn't followed further; one naming two or more is, through the classes that import two or
more of those. A library class that kept its name is its kept API, never the app's. Retrofit's
annotations are renamed too; `apk.py` reads which is which from Retrofit's own code, so the endpoints
are still listed. On Tusky, a Mastodon client, that left 735 of its 7,154 decompiled classes as the
app's and listed its 115 Retrofit declarations, 112 distinct endpoints (`android.md` marks a route
declared twice). Some of the app's renamed classes can't be told apart and stay in `vendor/renamed/`,
still readable. `symcheck.py` checks a renamed one-letter or two-letter symbol by finding its declaration
at the cited line.

A map of decompiled code is less precise than a map of source. Renamed classes and methods keep the
build's short names, some methods don't decompile, Kotlin comes out as Java, every cited line is in
jadx's output, and there are no links to the code. jadx makes most members public, so a decompiled app
has many public definitions for its size: `overview` or `standard` depth suits it better than `deep`.
Topo doesn't check that you may decompile a package: that's your responsibility, as
[`TERMS.md`](TERMS.md) says.

**Maps of code you can't publish.** A map of a client's systems keeps its named sources in a private
folder outside this repository, set per machine with `$TOPO_PRIVATE` or `~/.config/topo/config.json`
(`~/.topo/private` by default; `python3 -I pipeline/settings.py` prints it). `anonymize.py` applies a private file of name rules and fails on any
name it misses, `generalize.py` turns business figures into qualitative statements through a reviewed
overlay, and `leakscan.py` blocks private files and names from every commit (install the hook with
`sh hooks/install.sh`). The `share` skill (`/topo:share`) runs the three in order.

## Build and check

```
python3 -I pipeline/validate.py maps/saleor
python3 -I pipeline/build.py maps/saleor
python3 -I pipeline/analyze.py maps/saleor
sh test/run.sh
```

`test/run.sh` runs the unit tests, the leak scan, a rebuild of the example map that must match what is
committed, and the browser smoke test. The smoke test needs Node and Playwright, installed once outside
the repository: `npm install --prefix ~/.topo-tools playwright` and
`~/.topo-tools/node_modules/.bin/playwright install chromium-headless-shell`, or point `NODE_PATH` at
another install. Without Playwright's own browser it uses the Chrome or Edge installed on the machine;
without Playwright or any of those, the smoke test is skipped.

## Layout

```
MAPPING_PLAYBOOK.md          how to map a set of codebases with parallel agents
TERMS.md                     terms of use: what you map is yours to answer for
viewer/topo.template.html    the viewer; map data is injected at build time
viewer/shell.html            the shell every Topo page shares: theme, top bar and view switch
pipeline/SCHEMA.md           the slice format mapping agents write
pipeline/*.py                init, apk (decompiles an Android app package and lists its components), checkout, routes, brief, validate, build, refs, symcheck, depthcheck, finish,
                             analyze, stack_report, drift, changes and edits (what a code change touches), pr_comment (the same as a pull request comment), contracts, skim, anonymize, generalize, leakscan,
                             settings, depths (depths.json: overview, standard, deep), features (the
                             Features view), mcp_server (the map server for coding agents), unity
                             (which scripts each Unity scene and prefab holds), tokens (a run's token
                             use, from its transcripts)
action.yml                   the GitHub Action that comments on a pull request with what it touches
hooks/                       the leak guard as a pre-commit hook
test/                        unit tests, the browser smoke test and run.sh
maps/saleor/                 the example map: config, skeleton, slices, flows, page and analysis
.claude/skills/              map, refresh and share: the skills, for Claude Code, Codex or any agent
.claude-plugin/              the Claude Code plugin, and this repository as its own plugin marketplace
.codex-plugin/, .agents/     the same plugin, its map server and marketplace for Codex
.github/                     the checks on every pull request, and the readme check
```

## Contributing

Issues and pull requests are welcome; [`CONTRIBUTING.md`](CONTRIBUTING.md) says how to run the checks
and what a change needs; a change to what Topo does updates this README in the same pull request.
Report security problems privately, as [`SECURITY.md`](SECURITY.md) describes.

## License

Apache License 2.0; see `LICENSE` and `NOTICE`. Using Topo means accepting [`TERMS.md`](TERMS.md): you're
responsible for having the right to read, decompile and map what you give it. The example map describes Saleor's BSD-licensed repositories
(saleor/saleor, saleor/saleor-dashboard and saleor/apps); Saleor is a trademark of its owners.
