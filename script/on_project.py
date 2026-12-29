"""Resolve local Lake libraries and show cross-module uses recorded by Lean."""

import json
import os
import sys
from itertools import groupby
from pathlib import Path


def packages_at(root, manifest):
    packages = {}
    for entry in manifest["packages"]:
        if entry["type"] == "path":
            base = root / entry["dir"]
        else:
            base = root / manifest.get("packagesDir", ".lake/packages") / entry["name"]
        packages[entry["name"]] = base
    overrides = root / ".lake/package-overrides.json"
    if overrides.is_file():
        for entry in json.loads(overrides.read_bytes())["packages"]:
            if entry.get("type") == "path":
                packages[entry["name"]] = root / entry["dir"]
    packages["project"] = root
    return packages


def references(data, libraries):
    # The reference table alternates identifier keys and their use positions.
    refs = data.get("references", [])
    if not isinstance(refs, list):
        return
    items = iter(refs)
    for key, info in zip(items, items):
        if not isinstance(key, list) or len(key) != 3 or key[0] != 0:
            continue
        module, name = key[1:]
        if not isinstance(module, str) or not isinstance(name, str) or module == data["module"]:
            continue
        if module.partition(".")[0] not in libraries or not isinstance(info, dict):
            continue
        uses = info.get("usages")
        if (isinstance(uses, list) and uses and isinstance(uses[0], list)
                and uses[0] and isinstance(uses[0][0], int)):
            yield module, name, uses[0][0] + 1


class Project:
    def __init__(self, root, config):
        import tomllib

        manifest = json.loads((root / "lake-manifest.json").read_bytes())
        packages = packages_at(root, manifest)
        self.folders = {}
        self.build = {}
        self.project_libs = set()
        for package, libraries in tomllib.loads(config.read_text()).items():
            if not isinstance(libraries, list) or not all(
                isinstance(lib, str) and lib and "/" not in lib and "." not in lib for lib in libraries
            ):
                raise ValueError(f"{package} must list Lean root modules, e.g. [\"MyLib\"]")
            base = packages.get(package)
            if not base or not base.is_dir():
                print(f"Missing local Lake package: {package}", file=sys.stderr)
                continue
            spec = base / "lakefile.toml"
            targets = tomllib.loads(spec.read_text()).get("lean_lib", []) if spec.is_file() else []
            dirs = {target["name"]: target.get("srcDir", ".") for target in targets}
            for lib in libraries:
                folder = base / dirs.get(lib, ".")
                if not (folder / lib).is_dir() and not (folder / f"{lib}.lean").is_file():
                    print(f"Missing local Lean library: {lib}", file=sys.stderr)
                    continue
                self.folders.setdefault(os.path.relpath(folder, root), set()).add(lib)
                self.build[lib] = base / ".lake/build/lib/lean"
                if package == "project":
                    self.project_libs.add(lib)
        self.prefixes = sorted((s + "/" for s in self.folders), key=len, reverse=True)
        layout = {k: sorted(v) for k, v in self.folders.items()}
        self.identity = json.dumps([manifest, layout], sort_keys=True).encode()

    def module(self, path):
        prefix = next(s for s in self.prefixes if path.startswith(s))
        return path[len(prefix):-5].replace("/", ".")

    def artifact(self, module):
        return self.build[module.partition(".")[0]] / (module.replace(".", "/") + ".ilean")

    def record(self, module, source):
        """Require both Lean artifacts and reject ones older than their source."""
        index = self.artifact(module)
        try:
            src = os.stat(source)
            obj = index.with_suffix(".olean").stat()
            info = index.stat()
            if (not obj.st_size or min(info.st_mtime_ns, obj.st_mtime_ns) < src.st_mtime_ns
                    or min(info.st_ctime_ns, obj.st_ctime_ns) < src.st_ctime_ns):
                return None
            # Evidence is optional. Never read an unbounded or growing build file.
            if not 0 < info.st_size <= 8 * 1024 * 1024:
                return None
            with index.open("rb") as stream:
                raw = stream.read(info.st_size + 1)
            if len(raw) != info.st_size:
                return None
            data = json.loads(raw)
            if isinstance(data, dict) and data.get("module") == module:
                return data, obj.st_mtime_ns
        except (OSError, ValueError, RecursionError):
            pass
        return None

    @staticmethod
    def consumer_stamp(index, stamp, directory=None):
        try:
            return repr((stamp, os.stat(index, dir_fd=directory).st_ctime_ns,
                         os.stat(index.with_suffix(".olean"), dir_fd=directory).st_ctime_ns))
        except OSError:
            return None

    def consumers(self, current):
        """Read each run of adjacent build files relative to one directory handle."""
        candidates = ((self.artifact(module), source, stamp)
                      for source, stamp in current.items()
                      if (module := self.module(source)).partition(".")[0] in self.project_libs)
        for folder, group in groupby(candidates, key=lambda row: row[0].parent):
            try:
                directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            except OSError:
                continue
            try:
                for index, source, stamp in group:
                    state = self.consumer_stamp(Path(index.name), stamp, directory)
                    if state:
                        yield source, stamp, state
            finally:
                os.close(directory)

    def sync_examples(self, db, current):
        """Update examples when a consumer changes or its build finishes later."""
        db.execute("CREATE TABLE IF NOT EXISTS consumer(path PRIMARY KEY, stamp)")
        db.execute("""CREATE TABLE IF NOT EXISTS example(module, name, path, line,
            PRIMARY KEY(module,name,path)) WITHOUT ROWID""")
        db.execute("CREATE INDEX IF NOT EXISTS example_path ON example(path)")
        old = dict(db.execute("SELECT * FROM consumer"))
        for source, stamp, state in self.consumers(current):
            if old.get(source) == state:
                del old[source]
                continue
            module = self.module(source)
            record = self.record(module, source)
            if not record or self.consumer_stamp(self.artifact(module), stamp) != state:
                continue
            data, _ = record
            db.execute("DELETE FROM example WHERE path=?", (source,))
            uses = ((module, name, source, line) for module, name, line in references(data, self.build))
            db.executemany("INSERT OR IGNORE INTO example VALUES (?,?,?,?)", uses)
            del record, data
            db.execute("INSERT OR REPLACE INTO consumer VALUES (?,?)", (source, state))
            old.pop(source, None)
        for source in old:
            db.execute("DELETE FROM example WHERE path=?", (source,))
            db.execute("DELETE FROM consumer WHERE path=?", (source,))

    def evidence(self, db, module, name, source, line):
        record = self.record(module, source)
        if not record:
            return "source"
        data, compiled = record
        decls = data.get("decls")
        pos = decls.get(name) if isinstance(decls, dict) else None
        if not isinstance(pos, list) or len(pos) < 5 or pos[4] != line - 1:
            return "source"
        for path, at, state in db.execute("""
                SELECT path, line, stamp FROM example JOIN consumer USING(path)
                WHERE module=? AND name=?""", (module, name)):
            try:
                info = os.stat(path)
                if self.artifact(self.module(path)).stat().st_mtime_ns < compiled:
                    continue
            except OSError:
                continue
            stamp = info.st_mtime_ns, info.st_ctime_ns, info.st_ino
            if self.consumer_stamp(self.artifact(self.module(path)), stamp) == state:
                return f"used {self.module(path)}:{at}"
        return "built"

    def describe(self, db, source, line, header, name, module):
        status = self.evidence(db, module, name, source, line)
        return f"[{status}] {name} (import {module})  {header}"
