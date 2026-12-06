"""Decompile an Android app package (.apk or .aab) into a git repository Topo can map, and describe what
the code alone doesn't show: the manifest's components, permissions and deep links, the HTTP endpoints its
Retrofit interfaces call, the hosts it names, and the libraries and native code it bundles.

usage: python3 -I pipeline/apk.py APP.apk --out DIR [--jadx PATH]   decompile into DIR, a git repository
       python3 -I pipeline/apk.py --describe CHECKOUT [--out FILE]   android.md for a checkout

init.py does the first itself when it is given an .apk or .aab, into the map's clones/ folder, and writes
android.md; brief.py gives each mapping agent the part for its own files. Decompiling needs jadx
(https://github.com/skylot/jadx, which needs Java), on the PATH or given with --jadx.

DIR becomes a git repository holding one commit of the decompiled files. Given a DIR this made before, a
newer version of the package replaces its files as a new commit, so drift.py and the refresh skill show
which boxes the new version changed. DIR holds:

  sources/        the app's own classes as Java (jadx writes Kotlin as Java too)
  vendor/         the libraries the package bundles (androidx, Kotlin's, OkHttp...), by package, and in
                  vendor/renamed/ the packages an obfuscating build renamed (g1/, xl/) that aren't the app's;
                  Topo counts vendor/ as third-party code, so none of it is mapped as the app's own
  resources/      AndroidManifest.xml, res/ and assets/: text files only (images and native code left out)
  TOPO_APK.json   the package's file name, sha256, package name and version, the libraries moved to vendor/,
                  the renamed packages, Retrofit's renamed annotations, the native libraries and how many
                  binary files were left out

The app's own code is its packages that share their first two parts with the manifest's package
(com.example for com.example.app), and any other package whose code uses the app's classes: a library
can't, so that holds class by class for the classes an obfuscating build (R8, ProGuard) renamed, in the
packages it renamed and in library packages it moved them into, followed through the renamed classes
that import two or more of those (one that names a single app class may be one R8 merged with a
library's, which the library's own classes import). Everything else is a library's. Decompiled code is not the source:
names the build obfuscated stay short (a.b.c), some methods don't decompile, and every line
number is jadx's. Topo doesn't check that you may decompile a package: that is yours to know (TERMS.md).
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

A = "{http://schemas.android.com/apk/res/android}"
MARK = "TOPO_APK.json"
PACKAGES = (".apk", ".aab")
# package paths of libraries apps bundle: moved to vendor/ unless they share the app's own prefix
LIBRARIES = tuple(p + "/" for p in """
android androidx kotlin kotlinx java javax dalvik j$ _COROUTINE org/jetbrains org/intellij com/google com/android
com/squareup okhttp3 okio retrofit2 io/reactivex rx dagger hilt_aggregated_deps javax/inject com/facebook
com/bumptech com/airbnb coil io/coil_kt org/apache org/json org/slf4j org/reactivestreams com/fasterxml
io/grpc io/sentry com/crashlytics io/fabric com/jakewharton timber org/greenrobot com/journeyapps com/github
io/ktor net/sqlcipher org/bouncycastle org/conscrypt org/chromium com/amplitude com/appsflyer com/adjust
com/onesignal com/stripe com/mixpanel io/branch com/braze com/appboy io/realm org/koin com/microsoft
com/amazon com/amazonaws io/flutter com/unity3d com/applovin com/ironsource com/mopub com/tencent com/huawei
org/joda org/threeten com/caverock com/yalantis de/greenrobot io/opentelemetry org/checkerframework
""".split())
NOT_HOSTS = {"schemas.android.com", "www.w3.org", "xmlpull.org", "ns.adobe.com", "xml.org", "www.apache.org",
             "apache.org", "json-schema.org", "www.example.com", "example.com", "localhost"}
VERBS = "GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS"
# Retrofit's annotation classes and the HTTP method each declares; "HTTP" is @HTTP(method=, path=)
RETROFIT = {**{f"retrofit2.http.{v}": v for v in VERBS.split("|")}, "retrofit2.http.HTTP": "HTTP"}
ANNOTATION = re.compile(r'@([\w.$]+)(\(((?:[^()"]|"[^"]*")*)\))?')
RENAMED = re.compile(r"^[a-z][a-z0-9]{0,2}$")   # a top-level package the build renamed: g1, ck, xl
RENAMED_CLASS = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,2}$")   # a class name the build shortened: b, c1, Ab
# an import names a class exactly, where `c.a(...)` may as well be a local variable
IMPORT = re.compile(r"^import\s+([\w.$]+);", re.M)
URL = re.compile(r'(?<![\w.])(https?://[^\s"\'<>\\]+)')


class ApkError(Exception):
    pass


# ---------------------------------------------------------------- decompiling

def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def is_text(path):
    with open(path, "rb") as f:
        return b"\0" not in f.read(8192)


def own_prefixes(package, application=None):
    """The package paths that are the app's own: the manifest package's first two parts, and the application
    class's package's when it isn't a library's."""
    out = []
    if package:
        out.append("/".join(package.split(".")[:2]) + "/")
    if application and "." in application:
        prefix = "/".join(application.split(".")[:-1][:2]) + "/"
        if prefix not in out and not any(prefix.startswith(lib) for lib in LIBRARIES):
            out.append(prefix)
    return out


def kind(folder, own):
    """"own", "library" or "renamed" for a package folder of jadx's sources, as "a/b/c/" ("" is the default package)."""
    if not folder or any(folder.startswith(o) for o in own):
        return "own"
    parts = folder.strip("/").split("/")
    if len(parts) == 1 and RENAMED.match(parts[0]) and not any(folder.startswith(lib) for lib in LIBRARIES):
        return "renamed"
    return "library"


# libraries whose next package part names the library (androidx.room, com.google.firebase)
NAMESPACES = {"android/", "androidx/", "kotlinx/", "com/google/", "com/android/", "org/apache/", "com/facebook/",
              "com/microsoft/", "com/amazon/", "com/github/", "org/jetbrains/", "com/squareup/", "io/reactivex/"}


def library_name(folder):
    """The library a vendored package folder belongs to, as a dotted package: androidx.room, okhttp3, com.canhub."""
    parts = folder.strip("/").split("/")
    lib = max((x for x in LIBRARIES if folder.startswith(x)), key=len, default=None)
    if lib is None:   # not a known library: a reversed domain names it by two parts, anything else by one
        return ".".join(parts[:2] if len(parts) > 1 and len(parts[0]) <= 3 else parts[:1])
    return ".".join(parts[:lib.count("/") + (1 if lib in NAMESPACES else 0)])


def run_jadx(jadx, package, out):
    r = subprocess.run([jadx, "-d", out, package], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if not os.path.isdir(os.path.join(out, "sources")):
        tail = (r.stderr or r.stdout).strip().splitlines()[-5:]
        raise ApkError(f"jadx wrote no sources for {package}: " + (" / ".join(tail) or f"exit {r.returncode}"))
    m = re.search(r"errors?,?\s*count:?\s*(\d+)", r.stdout + r.stderr, re.I)   # "finished with errors, count: 170"
    return int(m.group(1)) if m else (-1 if r.returncode else 0)   # -1: errors, not counted


def find_jadx(jadx=None):
    found = jadx or shutil.which("jadx")
    if not found or not os.path.exists(found):
        raise ApkError("decompiling an app package needs jadx (https://github.com/skylot/jadx), which needs Java; "
                       "install it (on a Mac: brew install jadx) or pass its path with --jadx")
    return found


def decompile(package, dest, jadx=None):
    """Decompile package into dest, a git repository (new, or one this made before), and commit it.
    Returns TOPO_APK.json's contents."""
    package = os.path.abspath(package)
    if not package.lower().endswith(PACKAGES) or not os.path.isfile(package):
        raise ApkError(f"{package} is not an .apk or .aab file")
    if os.path.isdir(dest) and os.listdir(dest) and not os.path.exists(os.path.join(dest, MARK)):
        raise ApkError(f"{dest} exists, is not empty and wasn't made by apk.py; pass a new folder")
    jadx = find_jadx(jadx)
    with tempfile.TemporaryDirectory(prefix="topo-apk-") as tmp:
        raw, staged = os.path.join(tmp, "jadx"), os.path.join(tmp, "staged")
        print(f"  decompiling {os.path.basename(package)} with jadx")
        errors = run_jadx(jadx, package, raw)
        info = arrange(raw, staged)
        info["retrofit_annotations"] = retrofit_annotations(staged)
        info.update({"file": os.path.basename(package), "sha256": sha256(package), "jadx_errors": errors})
        with open(os.path.join(staged, MARK), "w", encoding="utf-8") as f:
            json.dump(info, f, indent=1, sort_keys=True)
        replace(staged, dest)
    commit(dest, info)
    return info


def read_text(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def arrange(raw, staged):
    """Sort jadx's output into sources/, vendor/ and resources/; return what TOPO_APK.json records of it.

    A library can't use the app's classes, so outside the app's own packages a class that names one of them is
    the app's, and so is one that imports two or more classes that each name two or more (a class R8 merged from
    a library's and the app's names only one, and the library's classes import it). Only classes an obfuscating build
    renamed (a short name, or any class in a renamed package) are candidates: R8 moves the app's renamed classes
    into library packages too, while a library class that kept its name is its kept API. The other classes are
    the libraries': renamed packages go to vendor/renamed/, named ones to vendor/."""
    manifest_path = os.path.join(raw, "resources", "AndroidManifest.xml")
    m = read_manifest(manifest_path) if os.path.exists(manifest_path) else {}
    own = own_prefixes(m.get("package"), m.get("application"))
    dotted = [o.replace("/", ".") for o in own]
    src = os.path.join(raw, "sources")
    files = {}
    for d, dirs, fs in os.walk(src):
        folder = os.path.relpath(d, src).replace(os.sep, "/")
        files["" if folder == "." else folder + "/"] = sorted(fs)
    kinds = {folder: kind(folder, own) for folder in files}
    candidates = {}   # dotted class name: its file, for each class that may be the app's
    for folder, k in kinds.items():
        for f in files[folder]:
            if k != "own" and f.endswith(".java") and (k == "renamed" or RENAMED_CLASS.match(f[:-5])):
                candidates[folder.replace("/", ".") + f[:-5]] = folder + f
    named, uses = {}, {}
    for cls, rel in candidates.items():
        text = read_text(os.path.join(src, rel))
        named[cls] = {n for o in dotted for n in re.findall(re.escape(o) + r"[\w.$]+", text)}
        uses[cls] = {i for i in IMPORT.findall(text) if i in candidates and i != cls}
    # R8 merges classes, a library's Kotlin lambdas with the app's among them, so a class naming one app class
    # can be a library's too, and the library's other classes import it. Only a class naming two or more is
    # followed, and only through classes that import two or more of those.
    trusted = {c for c in candidates if len(named[c]) >= 2}
    grew = True
    while grew:
        grew = False
        for cls in candidates:
            if cls not in trusted and len(uses[cls] & trusted) >= 2:
                trusted.add(cls)
                grew = True
    app = trusted | {c for c in candidates if named[c]}
    app_files = {candidates[c] for c in app}
    libraries, natives, binary = {}, [], 0
    left, mine, in_libraries = set(), set(), 0   # renamed packages with library classes, with the app's
    for folder, names in sorted(files.items()):
        k = kinds[folder]
        for f in names:
            if k == "own" or folder + f in app_files:
                top = "sources"
                in_libraries += k == "library"
            else:
                top = "vendor/renamed" if k == "renamed" else "vendor"
                if k == "library":
                    name = library_name(folder)
                    libraries[name] = libraries.get(name, 0) + 1
            if k == "renamed":
                (mine if top == "sources" else left).add(folder)
            target = os.path.join(staged, top, folder, f)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.move(os.path.join(src, folder, f), target)
    res = os.path.join(raw, "resources")
    for d, dirs, fs in os.walk(res):
        dirs.sort()
        rel = os.path.relpath(d, res).replace(os.sep, "/")
        rel = "" if rel == "." else rel + "/"
        for f in sorted(fs):
            p = os.path.join(d, f)
            if f.endswith(".so"):
                natives.append(rel + f)
            if not is_text(p):
                binary += 1
                continue
            target = os.path.join(staged, "resources", rel, f)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.move(p, target)
    os.makedirs(staged, exist_ok=True)
    return {"package": m.get("package"), "version": m.get("version"), "version_code": m.get("version_code"),
            "own": own, "libraries": dict(sorted(libraries.items())), "native": natives, "binary_left_out": binary,
            "renamed": {"packages": len(mine | left), "app_packages": len(mine),
                        "app_files": len(app_files) - in_libraries, "in_libraries": in_libraries,
                        "other_files": sum(len(files[f]) for f in files if kinds[f] == "renamed")
                        - (len(app_files) - in_libraries)}}


def replace(staged, dest):
    """dest's files (all but .git) become staged's."""
    os.makedirs(dest, exist_ok=True)
    for name in os.listdir(dest):
        if name == ".git":
            continue
        p = os.path.join(dest, name)
        shutil.rmtree(p) if os.path.isdir(p) and not os.path.islink(p) else os.remove(p)
    for name in os.listdir(staged):
        shutil.move(os.path.join(staged, name), os.path.join(dest, name))


def commit(dest, info):
    # a fixed identity and no hooks: the files are jadx's, and this machine's commit hooks aren't for them
    g = ["git", "-C", dest, "-c", "user.name=Topo", "-c", "user.email=topo@example.invalid",
         "-c", "core.hooksPath=" + os.devnull, "-c", "commit.gpgsign=false"]
    if not os.path.isdir(os.path.join(dest, ".git")):
        subprocess.run(g + ["init", "-q"], check=True, capture_output=True)
    subprocess.run(g + ["add", "-A"], check=True, capture_output=True)
    what = " ".join(x for x in (info.get("package"), info.get("version")) if x)
    msg = f"Decompiled {info['file']}" + (f" ({what})" if what else "") + f", sha256 {info['sha256'][:12]}"
    r = subprocess.run(g + ["commit", "-q", "--allow-empty", "-m", msg], capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        raise ApkError(f"could not commit in {dest}: {r.stderr.strip()}")


# ---------------------------------------------------------------- reading the manifest

def read_manifest(path):
    """The decoded AndroidManifest.xml jadx writes: package, version, SDKs, application flags, permissions and
    components, each with the line it is declared on."""
    text = read_text(path)
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ApkError(f"{path}: a manifest with a DTD is not read")
    root = ET.fromstring(text)
    lines = text.splitlines()
    pkg = root.get("package") or ""
    strings = string_resources(os.path.join(os.path.dirname(path), "res", "values", "strings.xml"))

    def value(v):
        return strings.get(v[len("@string/"):], v) if v and v.startswith("@string/") else v

    where, cursor = {}, 0
    for el in root.iter():   # document order: each android:name is found after the one before it
        name = el.get(A + "name")
        if name is None:
            continue
        for i in range(cursor, len(lines)):
            if f'name="{name}"' in lines[i]:
                where[id(el)] = i + 1
                cursor = i
                break

    def full(name):
        if not name:
            return name
        return pkg + name if name.startswith(".") else name if "." in name else f"{pkg}.{name}"

    sdk = root.find("uses-sdk")
    app = root.find("application")
    out = {"package": pkg, "version": root.get(A + "versionName"), "version_code": root.get(A + "versionCode"),
           "min_sdk": sdk.get(A + "minSdkVersion") if sdk is not None else None,
           "target_sdk": sdk.get(A + "targetSdkVersion") if sdk is not None else None,
           "application": full(app.get(A + "name")) if app is not None else None,
           "flags": {}, "permissions": [], "components": []}
    for el in root.findall("uses-permission") + root.findall("uses-permission-sdk-23"):
        if el.get(A + "name"):
            out["permissions"].append((el.get(A + "name"), where.get(id(el))))
    if app is None:
        return out
    for flag in ("debuggable", "usesCleartextTraffic", "allowBackup", "networkSecurityConfig"):
        if app.get(A + flag) is not None:
            out["flags"][flag] = app.get(A + flag)
    for el in app:
        if el.tag not in ("activity", "activity-alias", "service", "receiver", "provider"):
            continue
        filters = []
        for f in el.findall("intent-filter"):
            data = []
            for d in f.findall("data"):
                scheme, host = value(d.get(A + "scheme")), value(d.get(A + "host"))
                path = value(d.get(A + "path") or d.get(A + "pathPrefix") or d.get(A + "pathPattern")) or ""
                if scheme or host:
                    data.append(f"{scheme or '*'}://{host or '*'}{path}")
            filters.append({"actions": [a.get(A + "name") for a in f.findall("action")],
                            "categories": [c.get(A + "name") for c in f.findall("category")], "data": data})
        exported = el.get(A + "exported")
        out["components"].append({
            "kind": el.tag, "name": full(el.get(A + "name")), "line": where.get(id(el)),
            "target": full(el.get(A + "targetActivity")),
            "exported": exported == "true" if exported is not None else bool(filters),
            "exported_implied": exported is None and bool(filters),
            "permission": el.get(A + "permission"), "authorities": el.get(A + "authorities"),
            "enabled": el.get(A + "enabled") != "false", "filters": filters})
    return out


def string_resources(path):
    """{name: text} from a decoded res/values/strings.xml, for the @string/ references a manifest makes."""
    if not os.path.exists(path):
        return {}
    text = read_text(path)
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        return {}
    try:
        return {el.get("name"): (el.text or "") for el in ET.fromstring(text).iter("string") if el.get("name")}
    except ET.ParseError:
        return {}


# ---------------------------------------------------------------- reading the code

def java_files(root, top):
    base = os.path.join(root, top)
    for d, dirs, fs in os.walk(base):
        dirs.sort()
        for f in sorted(fs):
            if f.endswith((".java", ".kt")):
                yield os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/")


def class_file(root, name):
    """The file a class is decompiled into, relative to root, or None."""
    outer = name.split("$")[0]
    for top in ("sources", "vendor"):
        p = f"{top}/{outer.replace('.', '/')}.java"
        if os.path.exists(os.path.join(root, p)):
            return p
    return None


def header(text):
    """(package, {simple name: imported class}) of a Java file."""
    pkg = re.search(r"^package\s+([\w.]+);", text, re.M)
    imports = {n.rsplit(".", 1)[-1]: n for n in re.findall(r"^import\s+([\w.$]+);", text, re.M)}
    return (pkg.group(1) if pkg else ""), imports


def resolve(name, pkg, imports):
    if "." in name:
        return name
    return imports.get(name) or (f"{pkg}.{name}" if pkg else name)


def retrofit_annotations(root):
    """Retrofit's annotation classes and their HTTP methods, as RETROFIT; in a build that renamed Retrofit, read
    from its request parser (its "instanceof <annotation>" checks, each followed by the method's name). Only the
    renamed ones are returned."""
    for top in ("vendor", "sources"):
        for rel in java_files(root, top):
            text = read_text(os.path.join(root, rel))
            if "HTTP method annotation is required" not in text:
                continue
            pkg, imports = header(text)
            lines, found = text.splitlines(), {}
            for i, line in enumerate(lines):
                m = re.search(r"instanceof\s+([\w.$]+)\)", line)
                if not m:
                    continue
                after = " ".join(lines[i + 1:i + 3])
                verb = re.search(r'\("(' + VERBS + r')",\s*\(\(' + re.escape(m.group(1)) + r'\)', after)
                if verb:
                    found[resolve(m.group(1), pkg, imports)] = verb.group(1)
                elif re.search(r"\.method\(\),\s*\w+\.path\(\)", after):
                    found[resolve(m.group(1), pkg, imports)] = "HTTP"
            return {k: v for k, v in found.items() if k not in RETROFIT}
    return {}


def retrofit(root, renamed=None):
    """[(method, path, Interface.method, "file:line")] for every Retrofit annotation in the app's own code;
    renamed adds the annotation classes of a build that renamed Retrofit."""
    names = {**RETROFIT, **(renamed or {})}
    simple = {n.rsplit(".", 1)[-1] for n in names} | set(names)   # @GET after an import, @zl.f written out
    found = []
    for rel in java_files(root, "sources"):
        text = read_text(os.path.join(root, rel))
        if not any("@" + n in text for n in simple):
            continue
        pkg, imports = header(text)
        lines, owner = text.splitlines(), None
        for i, line in enumerate(lines):
            m = re.search(r"\binterface\s+(\w+)", line)
            if m:
                owner = m.group(1)
            for a in ANNOTATION.finditer(line):
                verb = names.get(resolve(a.group(1), pkg, imports))
                if not verb:
                    continue
                args = a.group(3)
                if verb == "HTTP":
                    method = re.search(r'method\s*=\s*"(\w+)"', args or "")
                    path = re.search(r'path\s*=\s*"([^"]*)"', args or "")
                    verb, path = (method.group(1) if method else "?"), (path.group(1) if path else None)
                else:
                    literal = re.match(r'\s*(?:value\s*=\s*)?"([^"]*)"\s*$', args or "")
                    path = literal.group(1) if literal else None
                where = "(@Url: set by the caller)" if args is None else f"(from {args.strip()})"
                found.append((verb, path if path is not None else where,
                              f"{owner or os.path.basename(rel)[:-5]}.{method_name(lines, i)}", f"{rel}:{i + 1}"))
    return found


def method_name(lines, i):
    for line in lines[i:i + 4]:
        bare = re.sub(r'@[\w.]+(\((?:[^()"]|"[^"]*")*\))?', " ", line)
        m = re.search(r"\b(\w+)\s*\(", bare)
        if m:
            return m.group(1)
    return "?"


def hosts(root):
    """{host: [count, "file:line" of the first]} for the http(s) addresses in the app's own code and resources."""
    out = {}
    files = list(java_files(root, "sources"))
    res = os.path.join(root, "resources")
    for d, dirs, fs in os.walk(res):
        dirs.sort()
        files += [os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/") for f in sorted(fs)
                  if f.endswith((".xml", ".json", ".txt", ".properties", ".html", ".js"))]
    for rel in files:
        with open(os.path.join(root, rel), encoding="utf-8", errors="replace") as f:
            for n, line in enumerate(f, 1):
                for m in URL.finditer(line):
                    host = re.sub(r"^https?://", "", m.group(1)).split("/")[0].split("?")[0].split(":")[0].lower()
                    host = host.rstrip(".,;)]}'")
                    if not host or host in NOT_HOSTS or "." not in host or host.endswith(".dtd"):
                        continue
                    seen = out.setdefault(host, [0, f"{rel}:{n}"])
                    seen[0] += 1
    return out


def obfuscated(root):
    """(app classes with one- or two-letter names, all app classes)."""
    files = [f for f in java_files(root, "sources") if f.endswith(".java")]
    short = [f for f in files if len(os.path.basename(f)[:-5]) <= 2]
    return len(short), len(files)


# ---------------------------------------------------------------- android.md

def apps(root):
    """The folders under root (root itself, or one level down for a map of several repositories) that apk.py made."""
    found = [""] if os.path.exists(os.path.join(root, MARK)) else []
    if os.path.isdir(root):
        found += [d + "/" for d in sorted(os.listdir(root)) if os.path.exists(os.path.join(root, d, MARK))]
    return found


KINDS = (("activity", "Activities"), ("activity-alias", "Activity aliases"), ("service", "Services"),
         ("receiver", "Broadcast receivers"), ("provider", "Content providers"))


def component_line(c, prefix, file):
    notes = []
    if any("android.intent.action.MAIN" in f["actions"] and "android.intent.category.LAUNCHER" in f["categories"]
           for f in c["filters"]):
        notes.append("launcher")
    if c["exported"]:
        notes.append("exported" + (" (implied by its intent filter)" if c["exported_implied"] else ""))
    if c["permission"]:
        notes.append(f"needs {c['permission']}")
    if not c["enabled"]:
        notes.append("disabled")
    if c["authorities"]:
        notes.append(f"authorities {c['authorities']}")
    if c["target"]:
        notes.append(f"opens {c['target']}")
    links = sorted({d for f in c["filters"] for d in f["data"]})
    actions = sorted({a for f in c["filters"] for a in f["actions"] if a != "android.intent.action.MAIN"})
    if links:
        notes.append("links " + ", ".join(links[:6]) + (f" and {len(links) - 6} more" if len(links) > 6 else ""))
    if actions:
        notes.append("actions " + ", ".join(actions[:4]) + (f" and {len(actions) - 4} more" if len(actions) > 4 else ""))
    at = f"`{prefix}{file}`" if file else "no decompiled class"
    line = f", manifest line {c['line']}" if c["line"] else ""
    return f"- `{c['name']}`" + (f" ({'; '.join(notes)})" if notes else "") + f": {at}{line}"


def markdown(root, wanted=None, heading="#"):
    """android.md for every app apk.py made in a checkout; wanted, a set of checkout-relative paths, keeps only
    the components and endpoints in those files (a mapping agent's part). Empty when there is nothing."""
    L = []
    for prefix in apps(root):
        base = os.path.join(root, prefix)
        info = json.load(open(os.path.join(base, MARK), encoding="utf-8"))
        mpath = os.path.join(base, "resources", "AndroidManifest.xml")
        m = read_manifest(mpath) if os.path.exists(mpath) else {"components": [], "permissions": [], "flags": {}}
        comps = [(c, class_file(base, c["target"] or c["name"])) for c in m["components"]]
        calls = retrofit(base, info.get("retrofit_annotations"))
        own_comps = [(c, f) for c, f in comps if f and f.startswith("sources/")]
        lib_comps = [(c, f) for c, f in comps if not (f and f.startswith("sources/"))]
        if wanted is not None:
            own_comps = [(c, f) for c, f in own_comps if prefix + f in wanted]
            calls = [c for c in calls if prefix + c[3].rsplit(":", 1)[0] in wanted]
            lib_comps = []
            if not own_comps and not calls:
                continue
        title = m.get("package") or info.get("package") or info["file"]
        version = m.get("version") or info.get("version")
        L.append(f"{heading} Android app `{title}`" + (f" {version}" if version else "") + f" (`{prefix or './'}`)\n")
        if wanted is None:
            L += overview(base, prefix, info, m)
        if own_comps or lib_comps:
            L.append(f"{heading}# Components ({len(own_comps)} in the app's code)\n")
            L.append("Android starts these by name from `resources/AndroidManifest.xml`, not from other code: draw "
                     "each as a call from the Android system's outside box, and cite the manifest line in the box's "
                     "detail. An exported component can be started by other apps, so it is an entry point from "
                     "outside too.\n")
            for kind, label in KINDS:
                group = [(c, f) for c, f in own_comps if c["kind"] == kind]
                if group:
                    L.append(f"{label} ({len(group)}):\n")
                    L += [component_line(c, prefix, f) for c, f in group]
                    L.append("")
            if lib_comps:
                by = {}
                for c, _ in lib_comps:
                    key = library_name("/".join(c["name"].split(".")[:-1]) + "/")
                    by[key] = by.get(key, 0) + 1
                L.append(f"From libraries ({len(lib_comps)}, merged into the manifest when the app was built): "
                         + ", ".join(f"{k} {v}" for k, v in sorted(by.items(), key=lambda kv: (-kv[1], kv[0]))) + ".\n")
        if calls:
            first, lines = {}, []
            for meth, path, who, loc in calls:
                route = (meth, path.lstrip("/")) if not path.startswith("(") else None
                again = first.get(route) if route else None
                if route and not again:
                    first[route] = who
                lines.append(f"- `{meth} {path}` {who}: `{prefix}{loc}`"
                             + (f" (the same route as `{again}`: one endpoint)" if again else ""))
            same = len(calls) - len(first) - sum(1 for _, p, _, _ in calls if p.startswith("("))
            count = f"{len(calls)}, {len(calls) - same} distinct" if same else f"{len(calls)}"
            L.append(f"{heading}# HTTP endpoints the app calls ({count}, from Retrofit annotations)\n")
            L.append("Paths are relative to the base URL the Retrofit client is built with (find `baseUrl(`). "
                     "Use `ep:<api> <METHOD> /<path>` ids with a leading slash, <api> named after that host, and "
                     "the outside box for that API.\n")
            L += lines
            L.append("")
    return "\n".join(L)


def overview(base, prefix, info, m):
    L = [f"Decompiled with jadx from `{info['file']}` (sha256 `{info['sha256'][:16]}`): the code in `{prefix}sources/` "
         "is jadx's Java, not the original source, and every line number is jadx's. Map `sources/` and "
         f"`resources/`; `{prefix}vendor/` holds the libraries the package bundles.\n"]
    facts = []
    if m.get("min_sdk") or m.get("target_sdk"):
        facts.append(f"Android SDK: min {m.get('min_sdk') or '?'}, target {m.get('target_sdk') or '?'}.")
    if m.get("application"):
        facts.append(f"Application class `{m['application']}` (Android creates it before any component).")
    short, total = obfuscated(base)
    if total and short / total >= 0.3:
        facts.append(f"Obfuscated: {short:,} of {total:,} app classes have one- or two-letter names (R8 or ProGuard). "
                     "Box them by what the code does, and say in the summary that the names are the build's.")
    r = info.get("renamed") or {}
    if r.get("packages"):
        moved = (f" {r['in_libraries']:,} more of the app's renamed classes were moved into library packages, and "
                 "are in `sources/` under those packages' names." if r.get("in_libraries") else "")
        facts.append(f"The build renamed {r['packages']:,} packages. {r['app_files']:,} of their classes, in "
                     f"{r['app_packages']:,} packages, use the app's classes, so they are its own and are in "
                     f"`{prefix}sources/`; the other {r['other_files']:,} are in `{prefix}vendor/renamed/`, mostly "
                     f"bundled libraries.{moved} A renamed class of the app's that uses none of its other classes can't be "
                     "told from a library's, so a few may be there: read one when the app's code calls into it.")
    if info.get("jadx_errors"):
        count = f"{info['jadx_errors']:,} " if info["jadx_errors"] > 0 else ""
        facts.append(f"jadx reported {count}errors: some methods hold a `/* Code decompiled "
                     "incorrectly */` comment instead of code. Say so where a box rests on one.")
    if info.get("libraries"):
        libs = sorted(info["libraries"].items(), key=lambda kv: (-kv[1], kv[0]))
        facts.append(f"Libraries in `{prefix}vendor/` ({len(libs)}): "
                     + ", ".join(f"{k} ({v:,} file{'s' if v != 1 else ''})" for k, v in libs[:25])
                     + (f" and {len(libs) - 25} more" if len(libs) > 25 else "")
                     + ". Draw the ones the app's code calls as outside boxes; don't map their code.")
    if info.get("native"):
        names = sorted({os.path.basename(n) for n in info["native"]})
        facts.append(f"Native code jadx can't read ({len(names)}): " + ", ".join(f"`{n}`" for n in names[:20])
                     + (f" and {len(names) - 20} more" if len(names) > 20 else "")
                     + ". Draw each the app loads (`System.loadLibrary`) as one box marked not read.")
    if info.get("binary_left_out"):
        facts.append(f"{info['binary_left_out']:,} binary resource files (images, fonts, native code) were left out.")
    flags = m.get("flags", {})
    risky = [f"{k}={v}" for k, v in flags.items() if (k, v) in (("debuggable", "true"), ("usesCleartextTraffic", "true"),
                                                                 ("allowBackup", "true"))]
    if risky:
        facts.append("Manifest flags worth a finding: " + ", ".join(f"`{x}`" for x in risky) + ".")
    if flags.get("networkSecurityConfig"):
        facts.append(f"Network security config: `{flags['networkSecurityConfig']}` (in `{prefix}resources/res/xml/`).")
    L += [f"- {x}" for x in facts]
    L.append("")
    if m.get("permissions"):
        L.append(f"Permissions ({len(m['permissions'])}): "
                 + ", ".join(f"`{p.replace('android.permission.', '')}`" for p, _ in m["permissions"]) + ".\n")
    found = hosts(base)
    if found:
        top = sorted(found.items(), key=lambda kv: (-kv[1][0], kv[0]))
        L.append(f"Hosts named in the app's code and resources ({len(top)}; candidates for outside boxes):\n")
        L += [f"- `{h}` ({n}), first at `{prefix}{loc}`" for h, (n, loc) in top[:40]]
        if len(top) > 40:
            L.append(f"- and {len(top) - 40} more")
        L.append("")
    return L


def main():
    ap = argparse.ArgumentParser(usage=__doc__)
    ap.add_argument("package", nargs="?", help="the .apk or .aab to decompile")
    ap.add_argument("--out", help="the folder to decompile into, or with --describe the file to write")
    ap.add_argument("--jadx", help="jadx's path, when it isn't on the PATH")
    ap.add_argument("--describe", metavar="CHECKOUT", help="write android.md for a checkout instead")
    a = ap.parse_args()
    try:
        if a.describe:
            text = markdown(a.describe)
            if not text:
                sys.exit(f"apk: no folder apk.py made ({MARK}) in {a.describe}")
            if a.out:
                open(a.out, "w", encoding="utf-8").write(text)
                print(f"wrote {a.out}")
            else:
                print(text)
            return
        if not a.package or not a.out:
            ap.error("give a package and --out, or --describe CHECKOUT")
        info = decompile(a.package, os.path.abspath(os.path.expanduser(a.out)), a.jadx)
    except (ApkError, ET.ParseError) as e:
        sys.exit(f"apk: {e}")
    own = sum(1 for _ in java_files(a.out, "sources"))
    print(f"  {info.get('package') or info['file']} {info.get('version') or ''}: {own:,} app source files, "
          f"{sum(info['libraries'].values()):,} library files in vendor/ -> {a.out}")


if __name__ == "__main__":
    main()
