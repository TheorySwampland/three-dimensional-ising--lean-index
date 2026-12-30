"""Exercise the CLI against disposable Lake layouts and independent SQLite caches."""

import fcntl
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class ProjectTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.index = self.root / "index"
        shutil.copytree(ROOT / "script", self.index / "script")
        write(self.index / "config/on.toml", 'project = ["ONModel3D"]\nmathlib = ["Mathlib"]')
        self.command = [sys.executable, "-B", str(self.index / "script/lean-find.py"), "--on"]
        self.work = self.root / "project"
        package = {"type": "path", "name": "mathlib", "dir": "lib"}
        write(self.work / "lake-manifest.json", json.dumps({"packages": [package]}))
        self.source = write(self.work / "ONModel3D/Definition.lean", "theorem first : True := trivial")
        write(self.work / "lib/Mathlib/Base.lean", "namespace Continuous\nlemma comp : True := trivial")
        self.build = self.work / ".lake/build/lib/lean/ONModel3D/Definition"

    def query(self, *args, cwd=None, success=True):
        p = subprocess.run(self.command + list(args), cwd=cwd or self.work, text=True,
                           capture_output=True, timeout=10)
        self.assertEqual(p.returncode == 0, success, p.stderr)
        return p

    def database(self):
        db, = (self.index / "tmp").glob("on-*.sqlite3")
        return db

    def test_initial_refresh_and_worktree(self):
        self.query("--cached", "first", success=False)
        self.assertFalse((self.index / "tmp").exists())
        processes = [subprocess.Popen(self.command + ["first"], cwd=self.work,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(4)]
        for p in processes:
            out, err = p.communicate(timeout=10)
            self.assertEqual(p.returncode, 0, err)
            self.assertIn(b"theorem first", out)
        other = self.root / "second"
        shutil.copytree(self.work, other)
        write(other / "ONModel3D/Definition.lean", "def second := 0")
        self.query("--cached", "first", cwd=other, success=False)
        self.assertIn("def second", self.query("second", cwd=other).stdout)
        self.assertIn("theorem first", self.query("--cached", "first").stdout)

    def test_edit_rename_and_remove(self):
        self.query("first")
        stamp = self.source.stat().st_mtime_ns
        new = write(self.source.with_suffix(".new"), "theorem next : True := trivial")
        os.utime(new, ns=(stamp, stamp))
        new.replace(self.source)
        stale = self.query("--cached", "first")
        self.assertFalse(stale.stdout)
        self.assertIn("stale", stale.stderr)
        fresh = self.query("--batch", "first", "next")
        self.assertIn("theorem next", fresh.stdout)
        self.assertNotIn("theorem first", fresh.stdout)
        a = write(self.work / "ONModel3D/Extra.lean", "def distinctName := 0")
        self.assertIn("Extra.lean", self.query("distinctName").stdout)
        b = a.rename(a.with_name("Moved.lean"))
        self.assertIn("Moved.lean", self.query("distinctName").stdout)
        b.unlink()
        self.assertFalse(self.query("distinctName").stdout)

    def test_qualified_suffix_before_keywords(self):
        write(self.work / "ONModel3D/Axis.lean",
              "namespace Long.Axis\nlemma support : True := trivial\n"
              "lemma support_aux : True := trivial\nend Long.Axis\n")
        for mode in ([], ["--cached"]):
            result = self.query(*mode, "-n", "1", "Axis.support")
            self.assertIn("Long.Axis.support (import", result.stdout)
            self.assertIn("suffix", result.stderr)
            self.assertNotIn("No exact", result.stderr)
        self.assertNotIn("suffix", self.query("_root_.Axis.support").stderr)
        write(self.work / "ONModel3D/Local.lean",
              "namespace Axis\nlemma support : True := trivial\nend Axis")
        exact = self.query("Axis.support")
        self.assertIn(" Axis.support (import", exact.stdout)
        self.assertNotIn("Long.Axis.support", exact.stdout)
        self.assertFalse(exact.stderr)

    def test_cached_keyword_fallback_reports_snapshot_start(self):
        self.source.write_text("theorem pressure (Axis : True) : True := Axis")
        self.query("pressure")
        with closing(sqlite3.connect(self.database())) as db:
            db.execute("UPDATE project_scan SET started=1000000000")
            db.commit()
        late = self.work / "ONModel3D/Late.lean"
        write(late, "namespace Full.Axis\ntheorem pressure : True := trivial\nend Full.Axis")
        old = self.query("--cached", "Axis.pressure")
        self.assertIn("keyword matches", old.stderr)
        self.assertIn("1970-01-01 00:00:01 UTC", old.stderr)
        self.assertNotIn("Late.lean", old.stdout)
        with closing(sqlite3.connect(self.database())) as db:
            db.execute("DROP TABLE project_scan")
            db.commit()
        self.assertIn("keyword matches", self.query("--cached", "Axis.pressure").stderr)
        updated = self.query("--changed-only", "Axis.pressure")
        self.assertIn("Full.Axis.pressure", updated.stdout)
        self.assertIn("namespace suffix", updated.stderr)
        self.assertFalse(self.query("--cached", "Axis.missing").stdout)

    def test_stale_top_hit_does_not_hide_valid_result(self):
        for tag in ["AA", "BB", "CC"]:
            write(self.work / f"ONModel3D/{tag}.lean",
                  f"namespace {tag}\nlemma valid : True := trivial\nend {tag}")
        ranked = self.query("valid").stdout.splitlines()
        self.assertEqual(len(ranked), 3)
        for line in ranked[:2]:
            (self.work / line.split(":")[0]).unlink()
        read = self.query("--cached", "-n", "1", "valid")
        self.assertEqual(read.stdout.strip(), ranked[-1])
        self.assertIn("stale", read.stderr)

    def test_alias_migration_and_refresh(self):
        write(self.source, 'namespace S\nlemma full : True := trivial\n'
              '@[deprecated (since := "2026-01-01")] protected alias short := full\n'
              'private alias internal := full\nend S')
        self.assertIn("alias short := full", self.query("S.short").stdout)
        self.assertNotIn(" S.internal ", self.query("S.internal").stdout)
        with closing(sqlite3.connect(self.database())) as db:
            db.execute("DELETE FROM decl WHERE name = 'S.short'")
            db.execute("PRAGMA user_version = 0")
            db.commit()
        self.assertFalse(self.query("--cached", "S.short").stdout)
        self.assertIn("alias short := full", self.query("S.short").stdout)
        self.assertEqual(self.query("S.full").stdout.count(" S.full (import"), 1)
        self.assertEqual(self.query("S.short").stdout.count(" S.short (import"), 1)
        self.source.write_text("namespace S\nlemma full : True := trivial\nend S")
        self.assertFalse(self.query("S.short").stdout)

    def test_build_and_revoke_evidence(self):
        def status():
            return self.query("Continuous.comp").stdout

        self.assertIn("[source]", status())
        base = self.work / "lib/.lake/build/lib/lean/Mathlib/Base"
        write(base.with_suffix(".olean"), "object")
        record = {"module": "Mathlib.Base", "decls": {"Continuous.comp": [0, 0, 0, 0, 1]}}
        write(base.with_suffix(".ilean"), json.dumps(record))
        self.assertIn("[built]", status())
        write(self.build.with_suffix(".olean"), "object")
        refs = [[0, "Mathlib.Base", "Continuous.comp"], {"usages": [[2, 0]]}]
        index = write(self.build.with_suffix(".ilean"),
                      json.dumps({"module": "ONModel3D.Definition", "references": refs}))
        self.assertIn("[used ONModel3D.Definition:3]", status())
        index.write_text("{")
        self.assertIn("[built]", status())
        with closing(sqlite3.connect(self.database())) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM example").fetchone(), (0,))
        with base.with_suffix(".ilean").open("r+b") as f:
            f.truncate(9 * 1024**2)
        self.assertIn("[source]", status())

    def test_generated_name_uses_a_live_reference(self):
        base = self.work / "lib/.lake/build/lib/lean/Mathlib/Base"
        write(base.with_suffix(".olean"), "object")
        write(base.with_suffix(".ilean"), json.dumps({"module": "Mathlib.Base"}))
        ref = [[0, "Mathlib.Base", "Long.List.generated"], {"usages": [[1, 0]]}]
        for module in ("Definition", "More"):
            write(self.work / f"ONModel3D/{module}.lean", "import Mathlib.Base\n#check Long.List.generated")
            leaf = self.build.with_name(module)
            write(leaf.with_suffix(".olean"), "object")
            write(leaf.with_suffix(".ilean"),
                  json.dumps({"module": "ONModel3D." + module, "references": ref}))
        result = self.query("List.generated")
        self.assertIn(".lean:2  [reference] Long.List.generated (import Mathlib.Base)", result.stdout)
        self.assertIn("use sites", result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1)
        self.assertNotIn("[reference]", self.query("--cached", "_root_.List.generated").stdout)
        self.assertEqual(self.query("--cached", "generated").stdout, result.stdout)
        # A read-only client can still use the old index while its owner updates it.
        with closing(sqlite3.connect(self.database())) as db:
            db.execute("DROP TABLE used_name")
            db.commit()
        self.assertFalse(self.query("--cached", "List.generated").stdout)
        self.assertEqual(self.query("List.generated").stdout, result.stdout)
        # The second use survives replacement of the first, including on a read-only snapshot.
        self.source.write_text("theorem newer : True := trivial")
        for mode in (["--cached"], []):
            self.assertIn("More.lean:2  [reference]", self.query(*mode, "List.generated").stdout)
        self.build.with_name("More.olean").unlink()
        self.assertNotIn("[reference]", self.query("--cached", "List.generated").stdout)
        self.assertNotIn("[reference]", self.query("List.generated").stdout)
        with closing(sqlite3.connect(self.database())) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM used_name").fetchone(), (0,))

    def test_reference_does_not_override_source_or_survive_stale_provider(self):
        base = self.work / "lib/.lake/build/lib/lean/Mathlib/Base"
        write(base.with_suffix(".olean"), "object")
        write(base.with_suffix(".ilean"), json.dumps({"module": "Mathlib.Base"}))
        write(self.build.with_suffix(".olean"), "object")
        ref = [[0, "Mathlib.Base", "Continuous.comp"], {"usages": [[1]]},
               [0, "Mathlib.Base", "Continuous.generated"], {"usages": [[2]]}]
        write(self.build.with_suffix(".ilean"),
              json.dumps({"module": "ONModel3D.Definition", "references": ref}))
        result = self.query("--batch", "Continuous.comp", "Continuous.generated")
        self.assertIn("Base.lean:2  [source] Continuous.comp", result.stdout)
        self.assertIn("[reference] Continuous.generated", result.stdout)
        (self.work / "lib/Mathlib/Base.lean").write_text("def replaced := 1")
        self.assertFalse(self.query("--cached", "Continuous.generated").stdout)

    def test_changed_only_updates_sources_without_dropping_unrelated_uses(self):
        base = self.work / "lib/.lake/build/lib/lean/Mathlib/Base"
        write(base.with_suffix(".olean"), "object")
        write(base.with_suffix(".ilean"), json.dumps({"module": "Mathlib.Base"}))

        def build(name, label):
            module = self.build.with_name(name)
            write(module.with_suffix(".olean"), "object")
            refs = [[0, "Mathlib.Base", label], {"usages": [[0]]}]
            write(module.with_suffix(".ilean"),
                  json.dumps({"module": "ONModel3D." + name, "references": refs}))

        build("Definition", "before")
        self.assertIn("[reference]", self.query("--changed-only", "before").stdout)
        self.query("--changed-only", "--cached", "first", success=False)
        other = write(self.work / "ONModel3D/Second.lean", "def added := 1")
        self.assertIn("def added", self.query("--changed-only", "added").stdout)
        self.assertFalse(self.query("--cached", "another").stdout)
        build("Second", "another")
        result = self.query("--changed-only", "--batch", "added", "before", "another")
        self.assertIn("def added", result.stdout)
        self.assertEqual(result.stdout.count("[reference]"), 2)
        self.source.write_text("theorem replaced : True := trivial")
        build("Definition", "after")
        other.unlink()
        result = self.query("--changed-only", "--batch", "before", "after", "another", "replaced")
        self.assertIn("theorem replaced", result.stdout)
        self.assertIn("[reference] after", result.stdout)
        self.assertEqual(result.stdout.count("[reference]"), 1)
        self.assertFalse(self.query("--cached", "added").stdout)
        # Rebuilding without an edit invalidates old evidence immediately.
        build("Definition", "latebuild")
        self.assertFalse(self.query("--changed-only", "after").stdout)
        self.assertIn("[reference] latebuild", self.query("latebuild").stdout)
        # A compiler can install new artifacts by rename after an upstream edit.
        refs = [[0, "Mathlib.Base", "newuse"], {"usages": [[0]]}]
        tmp = write(self.build.with_suffix(".tmp"),
                    json.dumps({"module": "ONModel3D.Definition", "references": refs}))
        tmp.replace(self.build.with_suffix(".ilean"))
        self.assertIn("[reference] newuse", self.query("--changed-only", "newuse").stdout)
        self.assertFalse(self.query("--cached", "latebuild").stdout)
        # Older caches have no scan time. The first changed-only pass must
        # also check in-place writes to previously indexed builds.
        with closing(sqlite3.connect(self.database())) as db:
            db.execute("DROP TABLE project_scan")
            db.commit()
        build("Definition", "migrated")
        self.assertIn("[reference] migrated", self.query("--changed-only", "migrated").stdout)

    def test_changed_only_project_layout(self):
        self.command[-1:] = ["--project", str(self.index / "config/on.toml")]
        self.assertIn("theorem first", self.query("--changed-only", "first").stdout)
        self.source.rename(self.work / "ONModel3D/Renamed.lean")
        self.assertIn("Renamed.lean", self.query("--changed-only", "first").stdout)
        self.assertNotIn("Definition.lean", self.query("--cached", "first").stdout)

    def test_pinned_release_names_and_deprecations(self):
        home = self.root / "elan"
        config = self.index / "config/on.toml"
        pin = self.work / "lean-toolchain"

        def install(version, name):
            folder = home / "toolchains" / ("leanprover--lean4---" + version)
            src = write(folder / "src/lean/Init/Core.lean",
                        f"@[deprecated {name}]\ntheorem old : True := trivial\n"
                        f"theorem {name} : True := trivial\ntheorem hidden : True := trivial\n")
            decls = {"old": [0, 0, 0, 0, 1], name: [0, 0, 0, 0, 2],
                     "_private.Init.Core.0.hidden": [0, 0, 0, 0, 3]}
            idx = write(folder / "lib/lean/Init/Core.ilean",
                        json.dumps({"module": "Init.Core", "decls": decls}))
            return src, idx

        with patch.dict(os.environ, ELAN_HOME=str(home)):
            self.query("first")
            before = self.database()
            write(config, config.read_text() + '\nlean-toolchain = ["Init"]')
            _, idx = install("v4.1.0-rc1", "correct")
            write(pin, "leanprover/lean4:v4.1.0-rc1\n")
            self.assertFalse(self.query("--cached", "old").stdout)
            result = self.query("--changed-only", "--batch", "old", "correct")
            self.assertEqual(self.database(), before)
            self.assertIn("Core.lean:2  [source] old (import Init.Core)  @[deprecated correct]", result.stdout)
            self.assertIn("Core.lean:3  [source] correct", result.stdout)
            self.assertFalse(self.query("--cached", "hidden").stdout)
            write(idx, "broken")
            self.assertFalse(self.query("--cached", "old").stdout)
            self.assertFalse(self.query("--changed-only", "correct").stdout)
            first, _ = install("v4.1.0-rc1", "correct")
            self.assertIn("correct", self.query("old").stdout)
            first.write_text("theorem changed : True := trivial")
            stale = self.query("--cached", "old")
            self.assertFalse(stale.stdout)
            self.assertIn("stale", stale.stderr)
            install("v4.1.0-rc1", "correct")
            self.assertIn("correct", self.query("old").stdout)
            install("v4.1.0", "updated")
            write(pin, "leanprover/lean4:v4.1.0")
            self.assertFalse(self.query("--cached", "old").stdout)
            self.assertIn("deprecated updated", self.query("--changed-only", "old").stdout)
            self.assertFalse(self.query("--cached", "correct").stdout)
            write(pin, "leanprover/lean4:stable")
            self.assertFalse(self.query("--cached", "old").stdout)
            self.assertIn("theorem first", self.query("first").stdout)

    def test_read_during_write(self):
        self.query("first")
        path = self.database()
        with closing(sqlite3.connect(path)) as db, path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM decl")
            for mode in (["--cached"], []):
                self.assertIn("theorem first", self.query(*mode, "first").stdout)
            db.rollback()

    @unittest.skipUnless(sys.platform == "darwin", "Darwin footprint guard")
    def test_guard_aborts_only_the_writer(self):
        self.query("first")
        path = self.database()
        program = """
import sqlite3, sys, time
from memory_guard import supervise
supervise(32)
db = sqlite3.connect(sys.argv[1])
db.execute('BEGIN IMMEDIATE')
db.execute('DELETE FROM decl')
pad = bytearray(36 * 1024**2)
time.sleep(1)
db.commit()
"""
        p = subprocess.run([sys.executable, "-B", "-c", program, str(path)], cwd=self.index / "script",
                           timeout=5, capture_output=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn(b"memory exceeded", p.stderr)
        self.assertIn("theorem first", self.query("--cached", "first").stdout)
        self.assertIn("theorem first", self.query("first").stdout)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone(), ("ok",))
