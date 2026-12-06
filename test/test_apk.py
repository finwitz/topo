"""Tests for pipeline/apk.py, with a stand-in for jadx that writes a fixed decompiled tree.
usage (from the repository root): python3 -I -m unittest discover -s test -p 'test_*.py'
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pipeline"))
import apk  # noqa: E402
from test_init import tool  # noqa: E402

MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android" android:versionCode="7" android:versionName="1.2.3" package="com.acme.shop">
    <uses-sdk android:minSdkVersion="24" android:targetSdkVersion="34"/>
    <uses-permission android:name="android.permission.INTERNET"/>
    <uses-permission android:name="android.permission.CAMERA"/>
    <application android:name="com.acme.shop.ShopApp" android:label="@string/app_name" android:allowBackup="true" android:usesCleartextTraffic="true">
        <activity android:name=".MainActivity" android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.MAIN"/>
                <category android:name="android.intent.category.LAUNCHER"/>
            </intent-filter>
        </activity>
        <activity android:name="com.acme.shop.ItemActivity">
            <intent-filter>
                <action android:name="android.intent.action.VIEW"/>
                <data android:scheme="https" android:host="@string/link_host" android:pathPrefix="/item"/>
            </intent-filter>
        </activity>
        <service android:name="com.acme.shop.sync.SyncService" android:exported="false"/>
        <provider android:name="com.acme.shop.data.Files" android:authorities="com.acme.shop.files" android:exported="false"/>
        <service android:name="androidx.work.impl.background.systemjob.SystemJobService" android:exported="true" android:permission="android.permission.BIND_JOB_SERVICE"/>
    </application>
</manifest>
"""

API = """package com.acme.shop.net;

import retrofit2.http.GET;
import retrofit2.http.HTTP;
import retrofit2.http.POST;
import retrofit2.http.Path;
import retrofit2.http.Url;

/* loaded from: classes.dex */
public interface ShopApi {
    @GET("items/{id}")
    Object getItem(@Path("id") String str, Continuation<? super Item> continuation);

    @POST("/orders")
    Object placeOrder(@Body Order order, Continuation<? super Unit> continuation);

    @HTTP(hasBody = true, method = "DELETE", path = "cart")
    Object clearCart(@Body Cart cart);

    @GET
    Object fetch(@Url String str);
}
"""

# what R8 makes of an API interface and of Retrofit: renamed packages, renamed annotations
RENAMED_API = """package sg;

import com.acme.shop.Item;
import com.acme.shop.Order;

/* loaded from: classes.dex */
public interface c {
    @zl.f("api/v1/items")
    Object listItems(Continuation<? super Item> continuation);

    @zl.h(hasBody = true, method = "DELETE", path = "api/v1/cart")
    Object clearCart(@zl.a Cart cart);

    @zl.f("/api/v1/items")
    Object listItemsAgain(Continuation<? super Item> continuation);
}
"""

RETROFIT_PARSER = """package xl;

final class q {
    void parse(Annotation annotation2) {
        if (annotation2 == null) {
            throw u0.m(method, null, "HTTP method annotation is required (e.g., @GET, @POST, etc.).", new Object[0]);
        }
        if (annotation2 instanceof zl.b) {
            l0Var.b("DELETE", ((zl.b) annotation2).value(), false);
        } else if (annotation2 instanceof zl.f) {
            l0Var.b("GET", ((zl.f) annotation2).value(), false);
        } else if (annotation2 instanceof zl.o) {
            l0Var.b("POST", ((zl.o) annotation2).value(), true);
        } else if (annotation2 instanceof zl.h) {
            zl.h hVar2 = (zl.h) annotation2;
            l0Var.b(hVar2.method(), hVar2.path(), hVar2.hasBody());
        }
    }
}
"""

TREE = {
    "resources/AndroidManifest.xml": MANIFEST,
    "resources/res/values/strings.xml": '<resources><string name="api">https://api.acme.test/v1/</string>\n'
                                        '<string name="link_host">shop.acme.test</string>\n'
                                        '<string name="about">See https://acme.test, or mail us.</string></resources>\n',
    "resources/res/drawable/logo.png": b"\x89PNG\r\n\x1a\n\0\0\0binary",
    "resources/lib/arm64-v8a/libscanner.so": b"\x7fELF\0\0binary",
    "sources/com/acme/shop/MainActivity.java": "package com.acme.shop;\n\npublic class MainActivity {\n}\n",
    "sources/com/acme/shop/ItemActivity.java": "package com.acme.shop;\n\npublic class ItemActivity {\n}\n",
    "sources/com/acme/shop/ShopApp.java": "package com.acme.shop;\n\npublic class ShopApp {\n"
                                           "    String u = \"https://api.acme.test/v1/\";\n}\n",
    "sources/com/acme/shop/sync/SyncService.java": "package com.acme.shop.sync;\n\npublic class SyncService {\n}\n",
    "sources/com/acme/shop/data/Files.java": "package com.acme.shop.data;\n\npublic class Files {\n}\n",
    "sources/com/acme/shop/net/ShopApi.java": API,
    "sources/a/b.java": "package a;\n\npublic class b {\n}\n",   # a renamed library class
    "sources/sg/c.java": RENAMED_API,                                # renamed, but uses the app's classes
    "sources/sg/z.java": "package sg;\n\nfinal class z {\n    int c;\n}\n",   # a library class R8 put beside it
    "sources/sg/e.java": "package sg;\n\nimport com.acme.shop.ItemActivity;\nimport com.acme.shop.MainActivity;\n\n"
                         "final class e {\n}\n",
    "sources/ab/d.java": "package ab;\n\nimport sg.c;\nimport sg.e;\n\npublic final class d {\n    c api;\n}\n",   # uses two
    # a class R8 merged from a library's lambdas and one of the app's names one app class; the library imports it
    "sources/zl/m.java": "package zl;\n\nimport com.acme.shop.MainActivity;\n\nfinal class m {\n}\n",
    "sources/zl/n.java": "package zl;\n\nimport zl.m;\nimport sg.c;\n\nfinal class n {\n}\n",
    "sources/zl/f.java": "package zl;\n\npublic @interface f {\n    String value() default \"\";\n}\n",
    "sources/xl/q.java": RETROFIT_PARSER,
    "sources/androidx/lifecycle/e0.java": "package androidx.lifecycle;\n\nimport com.acme.shop.MainActivity;\n\n"
                                          "final class e0 {\n}\n",   # an app class R8 moved into a library package
    "sources/androidx/lifecycle/ViewModel.java": "package androidx.lifecycle;\n\npublic abstract class ViewModel {\n}\n",
    "sources/com/canhub/cropper/Cropper.java": "package com.canhub.cropper;\n\npublic class Cropper {\n}\n",
    "sources/androidx/work/impl/background/systemjob/SystemJobService.java": "package androidx.work;\n",
    "sources/androidx/core/app/Core.java": "package androidx.core.app;\n",
    "sources/okhttp3/OkHttpClient.java": "package okhttp3;\n",
    "sources/kotlin/Unit.java": "package kotlin;\n",
}

# a stand-in for jadx, in Python so it runs on Windows too: jadx -d OUT PACKAGE copies the fixed tree to OUT
FAKE_JADX = """import os, shutil, sys
if os.environ.get("FAKE_JADX_FAIL"):
    sys.stderr.write("ERROR - something broke\\n")
    sys.exit(1)
shutil.copytree(sys.argv[3], sys.argv[2], dirs_exist_ok=True)
print("INFO  - done, errors count: 3")
"""


def fake_jadx(folder, tree):
    """Install the stand-in in folder as jadx (jadx.bat on Windows, as jadx itself installs); return its path."""
    script = os.path.join(folder, "fake_jadx.py")
    Path(script).write_text(FAKE_JADX, encoding="utf-8")
    if os.name == "nt":
        launcher = os.path.join(folder, "jadx.bat")
        Path(launcher).write_text(f'@"{sys.executable}" "{script}" %1 %2 "{tree}"\n', encoding="utf-8")
    else:
        launcher = os.path.join(folder, "jadx")
        Path(launcher).write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$1" "$2" "{tree}"\n',
                                  encoding="utf-8")
        os.chmod(launcher, 0o755)
    return launcher


def write(root, files):
    for path, data in files.items():
        p = Path(root, path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data) if isinstance(data, bytes) else p.write_text(data, encoding="utf-8")


class ApkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        tree = os.path.join(self.tmp, "tree")
        write(tree, TREE)
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        self.jadx = fake_jadx(self.bin, tree)
        self.package = os.path.join(self.tmp, "acme-shop.apk")
        Path(self.package).write_bytes(b"PK\3\4 not really a zip")

    def git(self, repo, *args):
        return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True,
                              encoding="utf-8").stdout

    def test_decompile_sorts_the_code_and_commits_it(self):
        dest = os.path.join(self.tmp, "out")
        info = apk.decompile(self.package, dest, self.jadx)
        self.assertEqual((info["package"], info["version"], info["own"]), ("com.acme.shop", "1.2.3", ["com/acme/"]))
        self.assertEqual(info["libraries"], {"androidx.core": 1, "androidx.lifecycle": 1, "androidx.work": 1,
                                             "com.canhub": 1, "kotlin": 1, "okhttp3": 1})
        self.assertEqual(info["renamed"], {"packages": 5, "app_packages": 3, "app_files": 4, "in_libraries": 1,
                                           "other_files": 5})
        self.assertEqual(info["retrofit_annotations"], {"zl.b": "DELETE", "zl.f": "GET", "zl.o": "POST", "zl.h": "HTTP"})
        self.assertEqual(info["native"], ["lib/arm64-v8a/libscanner.so"])
        self.assertEqual((info["binary_left_out"], info["jadx_errors"]), (2, 3))
        for kept in ("sources/com/acme/shop/MainActivity.java", "sources/sg/c.java", "sources/ab/d.java",
                     "vendor/renamed/a/b.java", "vendor/renamed/zl/f.java", "vendor/renamed/sg/z.java",
                     "sources/zl/m.java", "vendor/renamed/zl/n.java", "vendor/com/canhub/cropper/Cropper.java",
                     "vendor/okhttp3/OkHttpClient.java", "sources/androidx/lifecycle/e0.java",
                     "vendor/androidx/lifecycle/ViewModel.java",
                     "resources/AndroidManifest.xml", "resources/res/values/strings.xml", apk.MARK):
            self.assertTrue(os.path.exists(os.path.join(dest, kept)), kept)
        for gone in ("sources/okhttp3", "resources/res/drawable/logo.png", "resources/lib"):
            self.assertFalse(os.path.exists(os.path.join(dest, gone)), gone)
        self.assertEqual(self.git(dest, "status", "--porcelain"), "")
        self.assertIn("Decompiled acme-shop.apk (com.acme.shop 1.2.3)", self.git(dest, "log", "-1", "--format=%s"))

        # a newer version of the package is a new commit in the same repository, so drift.py can compare them
        Path(self.package).write_bytes(b"PK\3\4 version two")
        apk.decompile(self.package, dest, self.jadx)
        self.assertEqual(self.git(dest, "rev-list", "--count", "HEAD").strip(), "2")

    def test_it_refuses_a_folder_it_did_not_make_and_says_when_jadx_is_missing(self):
        other = os.path.join(self.tmp, "other")
        write(other, {"README.md": "mine\n"})
        with self.assertRaisesRegex(apk.ApkError, "wasn't made by apk.py"):
            apk.decompile(self.package, other, self.jadx)
        with self.assertRaisesRegex(apk.ApkError, "needs jadx"):
            apk.decompile(self.package, os.path.join(self.tmp, "x"), os.path.join(self.tmp, "no-jadx"))
        os.environ["FAKE_JADX_FAIL"] = "1"
        try:
            with self.assertRaisesRegex(apk.ApkError, "something broke"):
                apk.decompile(self.package, os.path.join(self.tmp, "y"), self.jadx)
        finally:
            del os.environ["FAKE_JADX_FAIL"]

    def test_android_md_lists_components_endpoints_and_hosts(self):
        dest = os.path.join(self.tmp, "out")
        apk.decompile(self.package, dest, self.jadx)
        text = apk.markdown(dest)
        for want in (
                "# Android app `com.acme.shop` 1.2.3",
                "Android SDK: min 24, target 34.",
                "- `com.acme.shop.MainActivity` (launcher; exported): `sources/com/acme/shop/MainActivity.java`, manifest line 7",
                "- `com.acme.shop.ItemActivity` (exported (implied by its intent filter); links https://shop.acme.test/item; "
                "actions android.intent.action.VIEW)",
                "(authorities com.acme.shop.files)",
                "From libraries (1, merged into the manifest when the app was built): androidx.work 1.",
                "Components (4 in the app's code)",
                "Permissions (2): `INTERNET`, `CAMERA`.",
                "- `GET items/{id}` ShopApi.getItem: `sources/com/acme/shop/net/ShopApi.java:11`",
                "- `POST /orders` ShopApi.placeOrder",
                "- `DELETE cart` ShopApi.clearCart",
                "- `GET (@Url: set by the caller)` ShopApi.fetch",
                "- `GET api/v1/items` c.listItems: `sources/sg/c.java:8`",
                "- `DELETE api/v1/cart` c.clearCart",
                "# HTTP endpoints the app calls (7, 6 distinct, from Retrofit annotations)",
                "- `GET /api/v1/items` c.listItemsAgain: `sources/sg/c.java:14` (the same route as `c.listItems`: one endpoint)",
                "The build renamed 5 packages. 4 of their classes, in 3 packages, use the app's classes, so they are its own "
                "and are in `sources/`; the other 5 are in `vendor/renamed/`",
                "- `acme.test` (1)",
                "- `api.acme.test` (2), first at `sources/com/acme/shop/ShopApp.java:4`",
                "Libraries in `vendor/` (6): androidx.core (1 file), androidx.lifecycle (1 file), androidx.work (1 file)",
                "1 more of the app's renamed classes were moved into library packages",
                "`libscanner.so`",
                "`usesCleartextTraffic=true`, `allowBackup=true`",
                "jadx reported 3 errors"):
            self.assertIn(want, text)
        self.assertNotIn("schemas.android.com", text)
        self.assertIn("Obfuscated: 5 of 11 app classes have one- or two-letter names", text)   # sg.c, sg.e, ab.d, zl.m, e0

        # a mapping agent's part: only what is in its own files, paths from the checkout's root
        part = apk.markdown(dest, wanted={"sources/com/acme/shop/net/ShopApi.java"}, heading="##")
        self.assertIn("`POST /orders`", part)
        self.assertNotIn("MainActivity", part)
        self.assertNotIn("Permissions", part)
        self.assertEqual(apk.markdown(dest, wanted={"sources/ab/d.java"}), "")
        self.assertNotIn("acme.test,", text)   # punctuation after an address isn't part of the host

    def test_init_maps_an_app_package(self):
        out = os.path.join(self.tmp, "map")
        r = tool("init.py", self.package, "--out", out, PATH=self.bin + os.pathsep + os.environ.get("PATH", ""))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cfg = json.loads(Path(out, "topo.config.json").read_text(encoding="utf-8"))
        (rp,) = cfg["repos"]
        self.assertEqual(rp["key"], "app:acme-shop")
        self.assertIsNone(rp["url"])
        self.assertIn("mapped from its app package, decompiled from acme-shop.apk (com.acme.shop 1.2.3)", rp["note"])
        clone = json.loads(Path(out, "clones.json").read_text(encoding="utf-8"))["app:acme-shop"]
        self.assertEqual(clone, os.path.join(out, "clones", "acme-shop"))
        self.assertTrue(os.path.exists(os.path.join(out, "checkout", "sources", "com", "acme", "shop", "MainActivity.java")))
        self.assertIn("launcher", Path(out, "android.md").read_text(encoding="utf-8"))
        orient = Path(out, "ORIENT.md").read_text(encoding="utf-8")
        self.assertIn("## Android app package", orient)
        self.assertNotIn("okhttp3", orient.split("## Android")[0])   # vendor/ is not counted as the app's code

        # each brief carries the components and endpoints in its own files; vendor/ is counted, not listed
        areas = {"map": out, "checkout": out + "/checkout", "out": out + "/briefs", "slices": out + "/slices",
                 "areas": {"net": {"app": "", "parents": ["app:acme-shop"], "prefixes": ["net"], "budget": 50,
                                   "own": ["sources/com/acme/shop/net/"]},
                           "rest": {"app": "", "parents": ["app:acme-shop"], "prefixes": ["rest"], "budget": 50,
                                    "own": ["sources/com/acme/shop/MainActivity.java", "sources/com/acme/shop/ItemActivity.java",
                                            "sources/com/acme/shop/ShopApp.java", "sources/com/acme/shop/sync/",
                                            "sources/com/acme/shop/data/", "sources/sg/", "sources/ab/", "sources/zl/", "sources/androidx/",
                                            "resources/",
                                            apk.MARK]}}}
        Path(out, "areas.json").write_text(json.dumps(areas), encoding="utf-8")
        b = tool("brief.py", os.path.join(out, "areas.json"))
        self.assertEqual(b.returncode, 0, b.stdout + b.stderr)
        self.assertIn("11 file(s) in vendored folders, left unowned", b.stdout)
        self.assertNotIn("vendor/okhttp3", b.stdout)
        net = Path(out, "briefs", "net.md").read_text(encoding="utf-8").split("## Android app")[1]
        self.assertIn("`POST /orders` ShopApi.placeOrder", net)
        self.assertNotIn("MainActivity", net)
        self.assertIn("(launcher; exported)", Path(out, "briefs", "rest.md").read_text(encoding="utf-8"))

    def test_init_says_what_is_missing_without_jadx(self):
        r = tool("init.py", self.package, "--out", os.path.join(self.tmp, "map"), PATH="/usr/bin:/bin")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("needs jadx", r.stderr)


if __name__ == "__main__":
    unittest.main()
