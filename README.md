# Ising Lean index

`lean-find` searches declaration names, module paths and multiline source headers in the [three-dimensional Ising Lean project](https://github.com/TheorySwampland/three-dimensional-ising--lean). It prints the source location and header for up to six matches.

## Usage

On macOS or Linux, use `uv` with an installed Python 3.9+ and SQLite FTS5. To select a specific checkout, run `export ISING_LEAN="<absolute-path-to-source-checkout>"`.

```sh
./lean-find --help
./lean-find ward smeared calibration
./lean-find -n 1 lattice_realization
```

Without `ISING_LEAN`, the command looks for the Ising checkout containing the working directory, then tries `../../Lean/three-dimensional-ising--lean` relative to this repository. Leave the variable unset when switching between worktrees.

All search terms must match the same declaration or its module. Terms support prefixes, and camel case is searchable as separate words. The query `ward smeared calibration` finds `ward_of_two_scale` even though the terms occur on different lines.

## Local data

The first query builds a SQLite index under `tmp/` for each checkout. Later queries pick up added, changed and deleted source files, including uncommitted edits. Keep the index on local storage. One process refreshes it while concurrent queries read the last complete snapshot. Repeat a query after a concurrent edit to see the latest version.

The [library list](config/library.txt) selects the root modules under each `research/<unit>/output/`. Changes apply on the next refresh. The scanner skips explicitly private declarations. Source headers can omit section variables and generated declarations. Check the actual type, imports and proof status in Lean before relying on a result.
