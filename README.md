# Ising Lean index

`lean-find` searches declaration names, module paths and multiline source headers in the [three-dimensional Ising Lean project](https://github.com/TheorySwampland/three-dimensional-ising--lean). It prints the source location and header for up to six matches.

## Usage

On macOS or Linux, use `uv` with an installed Python 3.9+ and SQLite FTS5. To select a specific checkout, run `export ISING_LEAN="<absolute-path-to-source-checkout>"`.

```sh
./lean-find --help
./lean-find ward smeared calibration
./lean-find -n 1 lattice_realization
./lean-find StressTensor.IsingIII.TTT.weight
./lean-find --batch -n 1 'weight IsingIII TTT' 'ward smeared calibration'
```

Without `ISING_LEAN`, the command looks for the Ising checkout containing the working directory, then tries `../../Lean/three-dimensional-ising--lean` relative to this repository. Leave the variable unset when switching between worktrees.

* A single dotted name first looks up the declaration in its source namespace. The result limit applies after disambiguation. If only keyword matches are available, the command labels them on stderr.
* Keywords must match the same declaration or its module. They support prefixes and camel case. The query `ward smeared calibration` finds `ward_of_two_scale` even though the terms occur on different lines.
* With `--batch`, quote each query separately. One refresh and one index snapshot serve the whole batch. Each query gets a heading even if it has no hits. The limit `-n` applies to each query.

## O(N)

From the root of the O(N) Lean checkout, use `--on` to search the project and its locally resolved dependencies. This mode requires Python 3.11+.

```sh
../../Data/three-dimensional-ising--lean-index/lean-find --on --batch -n 3 \
  IsingI.Gibbs.unique 'phaseDiagram classification' Continuous.comp
```

The [library selection](config/on.toml) includes the phase diagram, spin field, staged maximal correlation estimate, Ising proof and statement packages, Mathlib and SchwartzNuclear. The command reads the local Lake manifest, path overrides and TOML source directories. It reports missing libraries and never fetches packages or builds Lean files. Without `--on` the original Ising development search still applies.

Results include the qualified name, suggested import and the strongest available evidence.

| Label | Evidence |
| --- | --- |
| `source` | A source header was found. Its build is missing, older or unconfirmed. |
| `built` | The module has an existing `.olean` and a matching `.ilean` declaration at this line. |
| `used MODULE:LINE` | Lean also recorded a reference to that name from this defining module in a built O(N) file. |

A single name looks for exact matches before falling back to keywords. For short names, references in more O(N) modules help break ties. Keyword results favor declarations used by the project. The index describes the files installed locally and does not check their Git revisions. Neither an artifact nor a prior reference guarantees availability in your own imports. Run `#check @Qualified.name` in that context.

This mode uses a separate local cache for each checkout and dependency layout. The first search indexes the selected sources. Later searches also detect newly built O(N) references. No query history is collected.

## Local data

The first query builds a SQLite index under `tmp/` for each checkout. Keep it on local storage. Subsequent scans detect additions, edits, renames and deletions, including uncommitted changes. The scanner compares modification time, status change time and inode, so replacing a file can invalidate its entries even when the editor preserves the modification time. On macOS it reads these attributes in batches where supported. Other filesystems use the standard directory scan.

One process refreshes the index. Other queries can immediately reuse unchanged hits from the last complete snapshot. A miss or a changed hit waits up to 400 ms for the refresh lock, then rechecks the batch. A reader that acquires the lock may also scan if an earlier pass missed the edit. While a write is still in progress, results can lag. Repeat the query after the file settles.

The [library list](config/library.txt) selects the root modules under each `research/<unit>/output/`. Changes apply on the next refresh. The scanner skips explicitly private declarations. Source headers can omit section variables and generated declarations. Check the actual type, imports and proof status in Lean before relying on a result.
