#!/usr/bin/env -S uv run --offline --no-project --script
"""Search Ising declarations by qualified name, module or source header.

Try ./lean-find ward smeared calibration
    ./lean-find StressTensor.IsingIII.TTT.weight
    ./lean-find --batch 'ward smeared' 'weight IsingIII TTT'
Set ISING_LEAN to select a source checkout, or run inside that checkout.
Results include local edits. Verify types and proofs in Lean.
"""

import argparse
import fcntl
import hashlib
import os
import re
import sqlite3
import sys
from functools import lru_cache
from glob import iglob
from pathlib import Path

HOME = Path(__file__).resolve().parents[1]
DECL = re.compile(
    r"^(?:@\[.*?\]\s+)*(?:(?:noncomputable|protected|public)\s+)*"
    r"(?:theorem|lemma|def|abbrev|structure|class|inductive)\s+([^\s:([{]+)"
)
CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
SCOPE = re.compile(
    r"(?:@\[.*?\]\s+)*(?:(?:noncomputable|public|private|meta)\s+)*"
    r"(namespace|section|end)(?:\s+([\w'.«»]+))?"
)


def scan(folder, files, roots=None):
    for entry in os.scandir(folder):
        if roots is not None and entry.name.removesuffix(".lean") not in roots:
            continue
        try:
            if entry.is_dir(follow_symlinks=False):
                scan(entry.path, files)
            elif entry.name.endswith(".lean") and entry.is_file(follow_symlinks=False):
                files[entry.path] = entry.stat().st_mtime_ns
        except FileNotFoundError:
            continue


def source_lines(path):
    text = Path(path).read_text(encoding="utf-8")
    return re.sub(r"/-.*?-/|--[^\n]*", lambda m: "\n" * m[0].count("\n"),
                  text, flags=re.S).splitlines()


def declarations(path, module):
    lines = source_lines(path)
    for i, line in enumerate(lines):
        match = DECL.match(line)
        if not match:
            continue
        j = i
        while ":=" not in lines[j] and not lines[j].endswith("where"):
            if j + 1 == len(lines) or not lines[j + 1].startswith(" "):
                break
            j += 1
        header = " ".join(" ".join(lines[i:j + 1]).partition(":=")[0].split())
        yield match[1], header, module, CAMEL.sub(" ", module + " " + header), path, i + 1


@lru_cache(maxsize=128)
def qualified_names(path, stamp):
    # Resolve only candidate files, using the revision recorded in this snapshot.
    try:
        lines = source_lines(path)
        if os.stat(path).st_mtime_ns != stamp:
            return {}
    except (FileNotFoundError, UnicodeDecodeError):
        return {}
    names = {}
    scopes = []
    for line, text in enumerate(lines, 1):
        if match := DECL.match(text):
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
                count = label.count(".") + 1 if label and scopes[-1] else 1
                del scopes[-count:]
    return names


def search(db, text, limit):
    dotted = re.fullmatch(r"(?:[\w'«»]+\.)+[\w'«»]+[!?]?", text)
    if dotted:
        goal = text.removeprefix("_root_.")
        leaf = goal.rsplit(".", 1)[-1]
        rows = []
        # Apply the result limit after resolving all competing scopes.
        for path, line, header, name, stamp in db.execute("""
            SELECT d.path, d.line, d.header, d.name, f.stamp
            FROM decl d JOIN file f ON d.path = f.path
            WHERE decl MATCH ? ORDER BY d.path, d.line
        """, (f'name : "{leaf}"',)):
            if name.rsplit(".", 1)[-1] != leaf:
                continue
            if qualified_names(path, stamp).get(line) == goal:
                rows.append((path, line, header))
                if len(rows) == limit:
                    break
        if rows:
            return rows
    terms = [word for word in re.findall(r"\w+", text) if word.strip("_")]
    query = " ".join(f'"{word}"*' for word in terms)
    rows = db.execute("""
        SELECT path, line, header FROM decl WHERE decl MATCH ?
        ORDER BY name = ? COLLATE NOCASE DESC, bm25(decl, 10, 3, 0.3, 0.5), path, line LIMIT ?
    """, (query, "_".join(text.split()), limit)).fetchall()
    if dotted and rows:
        print(f"No exact declaration for {text}. Showing keyword matches.", file=sys.stderr)
    return rows


def refresh(db, guard, roots):
    # One process scans the checkout. Other workers can search the last
    # complete snapshot. Only a cold start needs to wait for the first scan.
    try:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        ready = "SELECT 1 FROM sqlite_master WHERE name='decl'"
        if db.execute(ready).fetchone():
            return
        fcntl.flock(guard, fcntl.LOCK_EX)
        if db.execute(ready).fetchone():
            return
    current = {}
    for root in iglob("research/*/output"):
        scan(root, current, roots)
    if not current:
        raise SystemExit("No configured Lean sources found. Check ISING_LEAN and config/library.txt.")
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("BEGIN IMMEDIATE")
    db.execute("CREATE TABLE IF NOT EXISTS file(path PRIMARY KEY, stamp INTEGER)")
    db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS decl USING fts5(
        name, header, module, words, path UNINDEXED, line UNINDEXED)""")
    old = dict(db.execute("SELECT * FROM file"))
    if old == current:
        db.commit()
        return
    for path in old.keys() | current.keys():
        if old.get(path) == current.get(path):
            continue
        module = path.split("/output/")[1][:-5].replace("/", ".")
        if path in current:
            try:
                rows = list(declarations(path, module))
                if os.stat(path).st_mtime_ns != current[path]:
                    continue  # The next query will pick up this concurrent edit.
            except (FileNotFoundError, UnicodeDecodeError):
                continue
        if path in old:
            phrase = '"' + module.replace('"', '""') + '"'
            db.execute("DELETE FROM decl WHERE module MATCH ? AND path = ?", (phrase, path))
            db.execute("DELETE FROM file WHERE path = ?", (path,))
        if path in current:
            db.executemany("INSERT INTO decl VALUES (?,?,?,?,?,?)", rows)
            db.execute("INSERT INTO file VALUES (?,?)", (path, current[path]))
    db.commit()


parser = argparse.ArgumentParser(prog="lean-find", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("terms", nargs="+", help="a qualified name or word prefixes to match together")
parser.add_argument("--batch", action="store_true", help="run each quoted argument as a separate query")
parser.add_argument("-n", type=int, default=6, help="maximum hits per query (default 6)")
args = parser.parse_args()
queries = args.terms if args.batch else [" ".join(args.terms)]
if args.n < 1 or any(not re.search(r"[^\W_]", q) for q in queries):
    parser.error("use a word in each query and a positive result count")

cwd = Path.cwd()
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
cache.mkdir(exist_ok=True)
key = hashlib.sha256(os.fsencode(source)).hexdigest()[:16]
db = sqlite3.connect(cache / f"{key}.sqlite3", timeout=30)
with (cache / f"{key}.lock").open("a") as guard:
    refresh(db, guard, roots)
with db:
    db.execute("BEGIN")
    for text in queries:
        if args.batch:
            print(f"==> {text}")
        for path, line, header in search(db, text.strip(), args.n):
            print(f"{os.path.relpath(path, cwd)}:{line}  {header}")
