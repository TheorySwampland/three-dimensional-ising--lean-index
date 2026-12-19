#!/usr/bin/env -S uv run --offline --no-project --script
"""Search Ising declaration names, modules and multiline source headers.

Try ./lean-find ward smeared calibration
Set ISING_LEAN to select a source checkout, or run inside that checkout.
Results include local edits. Verify types and proofs in Lean.
"""

import argparse
import fcntl
import hashlib
import os
import re
import sqlite3
from glob import iglob
from pathlib import Path

HOME = Path(__file__).resolve().parents[1]
DECL = re.compile(
    r"^(?:@\[.*?\]\s+)*(?:(?:noncomputable|protected|public)\s+)*"
    r"(?:theorem|lemma|def|abbrev|structure|class|inductive)\s+([^\s:([{]+)"
)
CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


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


def declarations(path, module):
    text = Path(path).read_text(encoding="utf-8")
    lines = re.sub(r"/-.*?-/|--[^\n]*", lambda m: "\n" * m[0].count("\n"),
                   text, flags=re.S).splitlines()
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
parser.add_argument("terms", nargs="+", help="all word prefixes must match")
parser.add_argument("-n", type=int, default=6, help="maximum hits (default 6)")
args = parser.parse_args()
terms = [w for w in re.findall(r"\w+", " ".join(args.terms)) if w.strip("_")]
if not terms or args.n < 1:
    parser.error("use a word and a positive result count")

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
query = " ".join(f'"{word}"*' for word in terms)
for path, line, header in db.execute("""
    SELECT path, line, header FROM decl WHERE decl MATCH ?
    ORDER BY name = ? COLLATE NOCASE DESC, bm25(decl, 10, 3, 0.3, 0.5), path, line LIMIT ?
""", (query, "_".join(args.terms), args.n)):
    print(f"{os.path.relpath(path, cwd)}:{line}  {header}")
