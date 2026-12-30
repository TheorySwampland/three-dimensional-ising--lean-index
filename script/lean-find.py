#!/usr/bin/env -S uv run --offline --no-project --script
"""Search local Lean declarations by qualified name, module or source header.

Try ./lean-find ward smeared calibration
    ./lean-find --on IsingI.Gibbs.unique
    ./lean-find --project libraries.toml Continuous.comp
    ./lean-find StressTensor.IsingIII.TTT.weight
    ./lean-find --batch 'ward smeared' 'weight IsingIII TTT'
Use --on in the O(N) checkout or --project with a library selection in a Lake project.
Otherwise ISING_LEAN selects the Ising source.
Results include local edits. Verify types and proofs in Lean.
"""

import argparse
import fcntl
import hashlib
import os
import re
import sqlite3
import sys
import time
from functools import lru_cache
from glob import iglob
from itertools import chain
from pathlib import Path

HOME = Path(__file__).resolve().parents[1]
project = None
DECL = re.compile(
    r"^(?:@\[.*?\]\s+)*(?:(?:noncomputable|protected|public|nonrec)\s+)*"
    r"(?:theorem|lemma|def|abbrev|structure|class|inductive)\s+([^\s:([{]+)"
)
AXIOM = re.compile(r"^(?:@\[.*?\]\s+)*(?:(?:protected|public)\s+)*axiom\s+([^\s:([{]+)")
ALIAS = re.compile(
    r"^(?:@\[.*?\]\s+)*(?:(?:protected|public|noncomputable)\s+)*alias\s+"
    r"([\w'.«»]+[!?]?)\s*:="
)
CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
SCOPE = re.compile(
    r"(?:@\[.*?\]\s+)*(?:(?:noncomputable|public|private|meta)\s+)*"
    r"(namespace|section|end)(?:\s+([\w'.«»]+))?"
)


def version(info):
    # Atomic saves can preserve mtime while replacing the file.
    return info.st_mtime_ns, info.st_ctime_ns, info.st_ino


def entries(folder):
    if sys.platform == "darwin":
        try:
            return mac_entries(folder)
        except (ImportError, AttributeError, OSError, ValueError):
            pass  # Fall back on volumes without bulk attributes.
    rows = []
    with os.scandir(folder) as children:
        for child in children:
            try:
                if child.is_dir(follow_symlinks=False):
                    rows.append((child.name, None))
                elif child.name.endswith(".lean") and child.is_file(follow_symlinks=False):
                    rows.append((child.name, version(child.stat(follow_symlinks=False))))
            except FileNotFoundError:
                continue
    return rows


@lru_cache(maxsize=1)
def mac_reader():
    # Darwin sys/attr.h packs fields in attribute order on 4-byte boundaries.
    # Read a whole directory before recursing so one buffer serves the scan.
    import ctypes
    import struct

    mask = 0x82000C09  # RETURNED_ATTRS | NAME | OBJTYPE | MODTIME | CHGTIME | FILEID
    attrs = struct.pack("=H2x5I", 5, mask, 0, 0, 0, 0)
    row = struct.Struct("=II16xiIIqqqqQ")
    buf = ctypes.create_string_buffer(65536)
    bulk = ctypes.CDLL(None).getattrlistbulk
    bulk.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint64)
    bulk.restype = ctypes.c_int
    return bulk, attrs, mask, row, buf


def mac_entries(folder):
    bulk, attrs, mask, row, buf = mac_reader()
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    rows = []
    try:
        while True:
            n = bulk(fd, attrs, buf, len(buf), 0)
            if not n:
                return rows
            if n < 0:
                raise OSError
            pos = 0
            for _ in range(n):
                if pos + row.size > len(buf):
                    raise ValueError
                size, returned, offset, length, kind, sec, ns, csec, cns, ino = row.unpack_from(buf, pos)
                start = pos + 24 + offset  # Offset is relative to the attrreference.
                if returned != mask or not pos + row.size <= start < start + length <= pos + size <= len(buf):
                    raise ValueError
                name = buf[start:start + length - 1].decode("utf-8", "surrogateescape")
                if kind == 2:  # VDIR
                    rows.append((name, None))
                elif kind == 1 and name.endswith(".lean"):  # VREG
                    rows.append((name, (sec * 10**9 + ns, csec * 10**9 + cns, ino)))
                pos += size
    finally:
        os.close(fd)


def scan(folder, files, roots=None):
    for name, stamp in entries(folder):
        if roots is not None and name.removesuffix(".lean") not in roots:
            continue
        path = folder + "/" + name
        if stamp is None:
            try:
                scan(path, files)
            except FileNotFoundError:
                continue
        else:
            files[path] = stamp


def source_lines(path, *, aliases_only=False):
    text = Path(path).read_text(encoding="utf-8")
    if aliases_only and "alias" not in text:
        return []
    return re.sub(r"/-.*?-/|--[^\n]*", lambda m: "\n" * m[0].count("\n"),
                  text, flags=re.S).splitlines()


def declarations(path, module, *, aliases_only=False):
    lines = source_lines(path, aliases_only=aliases_only)
    names = names_in(lines) if project else {
        n: m[1] for n, text in enumerate(lines, 1) if (m := DECL.match(text))
    }
    for line, name in names.items():
        i = j = line - 1
        alias = ALIAS.match(lines[i])
        if aliases_only and not alias:
            continue
        while ":=" not in lines[j] and not lines[j].endswith("where"):
            if j + 1 == len(lines) or not lines[j + 1].startswith(" "):
                break
            j += 1
        statement = lines[i] if alias else " ".join(lines[i:j + 1]).partition(":=")[0]
        header = " ".join(statement.split())
        if project and i and re.fullmatch(r"@\[deprecated\s+.*\]", lines[i - 1].strip()):
            header = lines[i - 1].strip() + " " + header
        yield name, header, module, CAMEL.sub(" ", module + " " + header), path, i + 1


@lru_cache(maxsize=128)
def qualified_names(path, stamp):
    # Resolve only candidate files, using the revision recorded in this snapshot.
    try:
        lines = source_lines(path)
        if version(os.stat(path, follow_symlinks=False)) != stamp:
            return {}
    except (FileNotFoundError, UnicodeDecodeError):
        return {}
    return names_in(lines)


def names_in(lines):
    names = {}
    scopes = []
    for line, text in enumerate(lines, 1):
        if match := DECL.match(text) or (project and ALIAS.match(text)) or (args.selection and AXIOM.match(text)):
            name = match[1]
            if name.startswith("_root_."):
                names[line] = name.removeprefix("_root_.")
            else:
                names[line] = ".".join(filter(None, [*scopes, name]))
        elif match := SCOPE.fullmatch(text.strip()):
            kind, label = match.groups()
            if kind == "namespace" and label:
                scopes.extend(label.split("."))
            elif kind == "section":
                scopes.append(None)
            elif kind == "end" and scopes:
                count = label.count(".") + 1 if label else 1
                del scopes[-count:]
    return names


def search(db, text, limit, previous=False):
    dotted = re.fullmatch(r"(?:[\w'«»]+\.)+[\w'«»]+[!?]?", text)
    if project:
        return project_search(db, text, limit, previous, dotted)
    if dotted:
        goal = text.removeprefix("_root_.")
        leaf = goal.rsplit(".", 1)[-1]
        rows = []
        # Apply the result limit after resolving all competing scopes.
        for path, line, header, name, *stamp in db.execute("""
            SELECT d.path, d.line, d.header, d.name, f.stamp, r.changed, r.inode
            FROM decl d JOIN file f ON d.path = f.path JOIN revision r ON r.id = f.rowid
            WHERE decl MATCH ? ORDER BY d.path, d.line
        """, (f'name : "{leaf}"',)):
            if name.rsplit(".", 1)[-1] != leaf:
                continue
            if qualified_names(path, tuple(stamp)).get(line) == goal:
                rows.append((path, line, header))
                if len(rows) == limit:
                    break
        if rows or previous:
            return rows
    terms = [word for word in re.findall(r"\w+", text) if word.strip("_")]
    query = " ".join(f'"{word}"*' for word in terms)
    rows = db.execute("""
        SELECT path, line, header FROM decl WHERE decl MATCH ?
        ORDER BY name = ? COLLATE NOCASE DESC, bm25(decl, 10, 3, 0.3, 0.5), path, line LIMIT ?
    """, (query, "_".join(text.split()), limit)).fetchall()
    if previous and text.isidentifier() and rows:
        first = DECL.match(rows[0][2])
        if not first or first[1].casefold() != text.casefold():
            return []
    if dotted and rows:
        print(f"No exact declaration for {text}. Showing keyword matches.", file=sys.stderr)
    return rows


def toolchain_name(db, goal, limit):
    if not project.tool_root or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='tool_decl'").fetchone():
        return []
    rows = []
    for row in db.execute("""
            SELECT path, line, header, name, module FROM tool_decl
            WHERE name=? ORDER BY path, line""", (goal,)):
        path, _, _, _, module = row
        if module.partition(".")[0] not in project.tool_libs:
            continue
        if Path(path) != project.tool_root / (module.replace(".", "/") + ".lean"):
            continue
        if current_source(db, path):
            rows.append(row)
            if len(rows) == limit:
                break
        elif args.cached:
            print("Omitted stale toolchain hit. Have the index writer refresh without --cached.", file=sys.stderr)
    return rows


def project_search(db, text, limit, previous, dotted):
    # A frequent short name such as "comp" occurs in thousands of headers.
    # Restrict the first pass to names, then use recorded examples to rank ties.
    if dotted or re.fullmatch(r"[\w'«»]+[!?]?", text):
        goal = text.removeprefix("_root_.")
        suffix = not text.startswith("_root_.") and not (previous and dotted)
        rows = project_rows(db, """
            SELECT path, line, header, name, module FROM decl d
            WHERE decl MATCH ? AND (name = ? OR (? AND substr(name, -length(?) - 1) = '.' || ?))
            ORDER BY name = ? DESC,
                (SELECT count(*) FROM example e WHERE e.module = d.module AND e.name = d.name) DESC,
                bm25(decl, 10, 3, 0.3, 0.5), path, line, d.rowid
        """, (f'name : "{goal}"', goal, suffix, goal, goal, goal), limit)
        if not rows or rows[0][3] != goal:
            core = toolchain_name(db, goal, limit)
            if core:
                return core if dotted else (core + rows)[:limit]
        if dotted and rows:
            if rows[0][3] == goal:
                return [row for row in rows if row[3] == goal]
            print(f"Matched {text} by namespace suffix.", file=sys.stderr)
        if rows or previous:
            return rows
        sites = project.recorded_names(db, goal, suffix, limit)
        if sites:
            print(f"No indexed declaration for {text}. Showing recorded use sites.", file=sys.stderr)
            return sites
    terms = [word for word in re.findall(r"\w+", text) if word.strip("_")]
    query = " ".join(f'"{word}"*' for word in terms)
    rows = project_rows(db, """
        SELECT path, line, header, name, module FROM decl d WHERE decl MATCH ?
        ORDER BY EXISTS (SELECT 1 FROM example e WHERE e.module = d.module AND e.name = d.name) DESC,
            bm25(decl, 10, 3, 0.3, 0.5), path, line, d.rowid
    """, (query,), limit)
    if dotted and rows:
        snapshot_time = ""
        if args.cached and db.execute("SELECT 1 FROM sqlite_master WHERE name='project_scan'").fetchone():
            row = db.execute("""
                SELECT datetime(started / 1000000000, 'unixepoch') FROM project_scan WHERE id=1
            """).fetchone()
            if row and row[0]:
                snapshot_time = f" in the snapshot from {row[0]} UTC"
        print(f"No exact declaration for {text}{snapshot_time}. Showing keyword matches.", file=sys.stderr)
    return rows


def tool_stamp(path, source):
    # Elan may extract the sources last. Check release mtimes for ordering
    # and record both identities to detect subsequent moves and edits.
    try:
        info = project.tool_index(path).stat()
    except OSError:
        return None
    return repr((source, version(info))) if info.st_mtime_ns >= source[0] else None


def current_source(db, path):
    try:
        stamp = version(os.stat(path, follow_symlinks=False))
    except FileNotFoundError:
        return False
    if os.path.isabs(path):
        row = db.execute("SELECT stamp FROM tool_file WHERE path=?", (path,)).fetchone()
        return row == (tool_stamp(path, stamp),)
    return stamp == db.execute("""
        SELECT stamp, changed, inode FROM file JOIN revision ON revision.id = file.rowid
        WHERE path=?
    """, (path,)).fetchone()


def project_rows(db, sql, params, limit):
    if not args.cached:
        return db.execute(sql + " LIMIT ?", (*params, limit)).fetchall()
    # A stale high-ranking result must not hide a lower-ranked valid one.
    rows = []
    offset = 0
    size = limit
    fresh = {}
    while len(rows) < limit:
        batch = db.execute(sql + " LIMIT ? OFFSET ?", (*params, size, offset)).fetchall()
        for row in batch:
            path = row[0]
            if path not in fresh:
                fresh[path] = current_source(db, path)
            if fresh[path]:
                rows.append(row)
                if len(rows) == limit:
                    break
        if len(batch) < size:
            break
        offset += size
        size = min(size * 2, 512)
    if False in fresh.values():
        print("Omitted stale hits. Have the index writer refresh without --cached.", file=sys.stderr)
    return rows


def refresh_toolchain(db):
    # Keep exact names from the pinned compiler separate from Lake files and
    # references, so enabling them leaves the existing project cache usable.
    if not project.tool_root or not project.tool_libs:
        return
    current = {}
    try:
        scan(str(project.tool_root), current, project.tool_libs)
    except OSError:
        print("Cannot read the pinned toolchain sources. Skipping their refresh.", file=sys.stderr)
        return
    current = {p: stamp for p, s in current.items() if (stamp := tool_stamp(p, s))}
    db.execute("CREATE TABLE IF NOT EXISTS tool_file(path PRIMARY KEY, stamp)")
    db.execute("""CREATE TABLE IF NOT EXISTS tool_decl(name, header, module, path, line,
        PRIMARY KEY(path,line)) WITHOUT ROWID""")
    db.execute("CREATE INDEX IF NOT EXISTS tool_name ON tool_decl(name)")
    for path, stamp in list(db.execute("SELECT path, stamp FROM tool_file")):
        if current.get(path) == stamp:
            del current[path]
            continue
        db.execute("DELETE FROM tool_decl WHERE path=?", (path,))
        db.execute("DELETE FROM tool_file WHERE path=?", (path,))
    for path, stamp in current.items():
        module = os.path.relpath(path, project.tool_root)[:-5].replace("/", ".")
        try:
            names = project.tool_names(path, module)
            rows = [(name, h, m, p, i) for n, h, m, _, p, i in declarations(path, module)
                    if (name := names.get((i, n.rstrip(".").rsplit(".", 1)[-1])))]
            if tool_stamp(path, version(os.stat(path, follow_symlinks=False))) != stamp:
                continue
        except (OSError, UnicodeDecodeError):
            continue
        db.executemany("INSERT INTO tool_decl VALUES (?,?,?,?,?)", rows)
        db.execute("INSERT INTO tool_file VALUES (?,?)", (path, stamp))


def refresh(db, roots):
    # An old index has no inode data. Recheck files whose status changed
    # after that database was written, even when a save preserved their mtime.
    last_write = os.stat(db.execute("PRAGMA database_list").fetchone()[2]).st_mtime_ns
    started = time.time_ns()
    current = {}
    if project:
        for folder, libs in project.folders.items():
            scan(folder, current, libs)
    else:
        for root in iglob("research/*/output"):
            scan(root, current, roots)
    if not current:
        if project:
            raise SystemExit("No local Lean sources found for the selected libraries.")
        raise SystemExit("No configured Lean sources found. Check ISING_LEAN and config/library.txt.")
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("BEGIN IMMEDIATE")
    db.execute("CREATE TABLE IF NOT EXISTS file(path PRIMARY KEY, stamp INTEGER)")
    db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS decl USING fts5(
        name, header, module, words, path UNINDEXED, line UNINDEXED)""")
    # Keep the original file and FTS tables usable during a rolling update.
    db.execute("CREATE TABLE IF NOT EXISTS revision(id INTEGER PRIMARY KEY, changed INTEGER, inode INTEGER)")
    pending = None
    if project:
        db.execute("CREATE TABLE IF NOT EXISTS project_scan(id INTEGER PRIMARY KEY, started INTEGER)")
        last = db.execute("SELECT started FROM project_scan WHERE id=1").fetchone()
        if args.changed_only and last is not None and last[0] < started:
            pending = project.changed_builds(db, current, last[0])
        else:
            project.sync_examples(db, current)
    add_aliases = project and db.execute("PRAGMA user_version").fetchone()[0] == 0
    # Keep one source inventory. Only edits and removals need the old stamps.
    old = {}
    for path, m, c, i in db.execute("""
        SELECT path, stamp, changed, inode FROM file LEFT JOIN revision ON file.rowid = revision.id
    """):
        if current.get(path) == (m, c, i):
            if add_aliases:
                # Version zero already contains all ordinary declarations.
                # Append only the missing aliases, in the same WAL transaction.
                try:
                    rows = list(declarations(path, project.module(path), aliases_only=True))
                    if rows and version(os.stat(path, follow_symlinks=False)) == current[path]:
                        db.executemany("INSERT INTO decl VALUES (?,?,?,?,?,?)", rows)
                except (FileNotFoundError, UnicodeDecodeError):
                    pass
            del current[path]
        else:
            old[path] = (m, c, i)
    if pending is not None:
        # At this point current contains only new and edited sources, and
        # old contains the previous stamps of edits and deletions.
        pending.update(current)
        project.sync_examples(db, pending, previous_paths=old.keys() | pending.keys())
    for path in chain(current, (p for p in old if p not in current)):
        if (not add_aliases and path in current and old.get(path) == (current[path][0], None, None)
                and current[path][1] < last_write):
            # Seed identity for unchanged legacy rows without re-indexing declarations.
            db.execute("INSERT INTO revision SELECT rowid, ?, ? FROM file WHERE path=?",
                       (*current[path][1:], path))
            continue
        module = project.module(path) if project else path.split("/output/")[1][:-5].replace("/", ".")
        if path in current:
            try:
                rows = list(declarations(path, module))
                if version(os.stat(path, follow_symlinks=False)) != current[path]:
                    continue  # The next query will pick up this concurrent edit.
            except (FileNotFoundError, UnicodeDecodeError):
                continue
        if path in old:
            phrase = '"' + module.replace('"', '""') + '"'
            db.execute("DELETE FROM decl WHERE module MATCH ? AND path = ?", (phrase, path))
            db.execute("DELETE FROM revision WHERE id = (SELECT rowid FROM file WHERE path=?)", (path,))
            db.execute("DELETE FROM file WHERE path = ?", (path,))
        if path in current:
            db.executemany("INSERT INTO decl VALUES (?,?,?,?,?,?)", rows)
            stamp, changed, inode = current[path]
            row = db.execute("INSERT INTO file VALUES (?,?)", (path, stamp))
            db.execute("INSERT INTO revision VALUES (?,?,?)", (row.lastrowid, changed, inode))
    if add_aliases:
        db.execute("PRAGMA user_version = 1")
    if project:
        refresh_toolchain(db)
        # Remember the start so changes during this scan are checked again.
        db.execute("INSERT OR REPLACE INTO project_scan VALUES (1, ?)", (started,))
    db.commit()


def describe(db, path, line, header, name, module):
    # A matching artifact or example never turns a statement or axiom into a proof.
    if header is None:
        return f"[reference] {name} (import {module})  Recorded use in {project.module(path)}"
    if args.selection:
        if AXIOM.match(header):
            return f"[axiom] {name} (module {module})  {header}"
        if module.split(".")[-1] == "Challenge":
            return f"[statement] {name} (module {module})  {header}"
    if os.path.isabs(path):
        return f"[source] {name} (import {module})  {header}"
    return project.describe(db, path, line, header, name, module)


def snapshot(db, queries, limit, previous=False):
    with db:
        db.execute("BEGIN")
        answers = []
        for text in queries:
            rows = search(db, text.strip(), limit, previous)
            if previous and (not rows or any(not current_source(db, p) for p in {r[0] for r in rows})):
                return None
            if project:
                rows = [(path, line, describe(db, path, line, header, name, module))
                        for path, line, header, name, module in rows]
            answers.append(rows)
        return answers


def wait_for_scan(guard, requested):
    # A completed scan that started after this request also covers a genuine
    # miss. Wait for that result or take over if the scan started too early.
    deadline = time.monotonic() + 0.4
    while time.monotonic() < deadline:
        if requested <= os.fstat(guard.fileno()).st_mtime_ns <= time.time_ns():
            return False
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            time.sleep(0.005)
    return False


def lookup(db, guard, roots, queries, limit):
    requested = time.time_ns()
    try:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        ready = "SELECT 1 FROM sqlite_master WHERE name='revision'"
        if not db.execute(ready).fetchone():
            fcntl.flock(guard, fcntl.LOCK_EX)
            if db.execute(ready).fetchone():
                return None
        else:
            # Serve unchanged hits immediately. A miss may be in the active scan.
            answers = snapshot(db, queries, limit, previous=True)
            if answers is not None:
                return answers
            if not wait_for_scan(guard, requested):
                return None
            # The writer may have passed the edited file before this request.
            answers = snapshot(db, queries, limit, previous=True)
            if answers is not None:
                return answers
    started = time.time_ns()
    refresh(db, roots)
    # Publish the scan start on the existing lock only after SQLite commits.
    os.utime(guard.fileno(), ns=(started, started))
    return None


parser = argparse.ArgumentParser(prog="lean-find", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
scopes = parser.add_mutually_exclusive_group()
scopes.add_argument("--on", action="store_true", help="search the current O(N) checkout and its local Lake dependencies")
scopes.add_argument("--project", dest="selection", type=Path, metavar="CONFIG",
                    help="search libraries listed in a TOML file using the nearest Lake manifest")
parser.add_argument("terms", nargs="+", help="a qualified name or word prefixes to match together")
parser.add_argument("--batch", action="store_true", help="run each quoted argument as a separate query")
updates = parser.add_mutually_exclusive_group()
updates.add_argument("--cached", action="store_true",
                     help="read a committed project index without refreshing it, omitting changed hits")
updates.add_argument("--changed-only", action="store_true",
                     help="scan sources and check edited, pending and atomically installed project builds")
parser.add_argument("-n", type=int, default=6, help="maximum hits per query (default 6)")
args = parser.parse_args()
queries = args.terms if args.batch else [" ".join(args.terms)]
if args.n < 1 or any(not re.search(r"[^\W_]", q) for q in queries):
    parser.error("use a word in each query and a positive result count")
if args.cached and not (args.on or args.selection):
    parser.error("--cached needs --on or --project")
if args.changed_only and not (args.on or args.selection):
    parser.error("--changed-only needs --on or --project")

cwd = Path.cwd()
if args.on or args.selection:
    scope = "on" if args.on else "project"
    if sys.version_info < (3, 11):
        parser.error(f"--{scope} needs Python 3.11 or later")
    sys.dont_write_bytecode = True
    from memory_guard import guard_project

    guard_project()
    from on_project import Project

    if args.on:
        source = next((p for p in (cwd, *cwd.parents) if (p / "ONModel3D/Definition.lean").is_file()), None)
        if not source:
            parser.error("run --on from the O(N) Lean checkout, using the path to lean-find")
        config = HOME / "config/on.toml"
    else:
        source = next((p for p in (cwd, *cwd.parents) if (p / "lake-manifest.json").is_file()), None)
        if not source:
            parser.error("run --project inside a Lake project with lake-manifest.json")
        config = args.selection.expanduser()
    try:
        project = Project(source, config)
    except (OSError, ValueError, KeyError) as error:
        parser.error(f"cannot read the Lake project or library selection: {error}")
    roots = None
else:
    marker = "research/stress-tensor-lean/output/StressTensor.lean"
    default = HOME.parent.parent / "Lean/three-dimensional-ising--lean"
    local = next((p for p in (cwd, *cwd.parents) if (p / marker).is_file()), default)
    source = Path(os.environ.get("ISING_LEAN", local)).expanduser().resolve()
    if not (source / marker).is_file():
        parser.error("set ISING_LEAN to your three-dimensional-ising--lean checkout")
    config = HOME / "config/library.txt"
    roots = {line.partition("#")[0].strip() for line in config.read_text(encoding="utf-8").splitlines()}
    roots.discard("")
    if not roots or not all(name.isidentifier() for name in roots):
        parser.error("config/library.txt must list one Lean root module per line")
os.chdir(source)
cache = HOME / "tmp"
if not args.cached:
    cache.mkdir(exist_ok=True)
if project:
    key = scope + "-" + hashlib.sha256(os.fsencode(source) + project.identity).hexdigest()[:16]
else:
    key = hashlib.sha256(os.fsencode(source)).hexdigest()[:16]
database = cache / f"{key}.sqlite3"
if args.cached and not database.is_file():
    parser.error("no project index yet; the index writer must run without --cached first")
try:
    db = (sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=30)
          if args.cached else sqlite3.connect(database, timeout=30))
    if project:
        db.execute("PRAGMA hard_heap_limit=67108864")
    answers = None
    if args.cached:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='revision'").fetchone():
            parser.error("no committed project index yet; the index writer must run without --cached first")
    else:
        with (cache / f"{key}.lock").open("a") as guard:
            answers = lookup(db, guard, roots, queries, args.n)
    if answers is None:
        answers = snapshot(db, queries, args.n)
except MemoryError:
    raise SystemExit("lean-find: memory budget exhausted. Narrow the search or try --cached.") from None
except sqlite3.Error as error:
    raise SystemExit(f"lean-find: {error}") from None
for text, rows in zip(queries, answers):
    if args.batch:
        print(f"==> {text}")
    for path, line, header in rows:
        print(f"{os.path.relpath(path, cwd)}:{line}  {header}")
