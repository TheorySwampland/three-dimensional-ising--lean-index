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

The [library selection](config/on.toml) includes the phase diagram, spin field, staged maximal correlation estimate, Ising proof and statement packages, Mathlib, SchwartzNuclear and exact names from the pinned Lean release's `Init` library.

To check a name that triggers a deprecation warning, search for both spellings. In releases that deprecate `if_pos`, `lean-find --on --cached --batch if_pos ite_eq_left` shows the old source header with its replacement and the new theorem's location. The index writer must run once after this update.

For a busy checkout, let one caller refresh the index with the command above. Other callers can search the last committed snapshot without scanning the tree or taking the refresh lock.

```sh
../../Data/three-dimensional-ising--lean-index/lean-find --on --cached --batch \
  'Equator.Rigid.Special.Axis.support' 'Reheat.Axis.line_action'
```

`--cached` also works with `--project`. It opens the existing database read-only, checks the files behind the top hits and omits changed or deleted hits with a warning. The limit applies to the remaining valid hits. A stale result at the top of the list cannot hide a valid result below it. New declarations, renames and new references need a refresh. On a miss, check the current source with `rg` or ask the writer to refresh. Other callers should keep using `--cached`. An empty checkout cache gives an explicit error.

For frequent updates, the writer can add `--changed-only` to `--on` or `--project`. For example, run `lean-find --on --changed-only --batch Continuous.comp List.sum_replicate`. The first refresh sets up the cache. Later runs scan all selected sources for changes, check pending builds and revisit build directories modified since the previous scan began. This detects atomic installation of rebuilt files even when the source is unchanged.

Use a regular refresh after dependency changes or if the compiler rewrites existing build files in place. An in-place rewrite can leave the directory timestamp unchanged. In that case `--changed-only` may miss new uses until a regular refresh. The reader checks evidence against the current files in either mode. `--changed-only` and `--cached` are mutually exclusive.

## Lake project

To search another local project, pass `--project CONFIG` from its root or a subdirectory. This mode uses Python 3.11+ and the nearest `lake-manifest.json`. The TOML file can live outside the checkout. A relative path is resolved from the directory where you run the command.

The key `project` selects the current package. Other keys name packages in the manifest or select the optional toolchain sources below. Each array lists root modules to index, including their submodules. A project with a library named `Example` and a Mathlib dependency could use the following `libraries.toml`.

```toml
project = ["Example"]
mathlib = ["Mathlib"]
```

With `INDEX` set to the path of this index checkout, run the query from the project.

```sh
"$INDEX/lean-find" --project libraries.toml --batch -n 3 Example.myLemma Continuous.comp
```

Both `--project` and `--on` resolve local paths, package overrides and library `srcDir` entries in `lakefile.toml`. They report missing libraries and never fetch packages or build Lean files. Omit both options for the Ising development search.

Add `lean-toolchain = ["Init"]` to include exact names from a locally installed release. A Lake package named `lean-toolchain` takes precedence. The checkout must pin a release such as `leanprover/lean4:v4.37.0-rc1`. The search looks under `$ELAN_HOME/toolchains` or `~/.elan/toolchains` without invoking Elan. A missing installation or a moving channel such as `stable` leaves the Lake search available.

Toolchain hits carry the `source` label. The index checks the public name and source line against the release's `.ilean` file. Keyword searches still use the selected Lake libraries. Readers skip toolchain entries after a change to the release, source or metadata until the writer refreshes them.

## Evidence

Results from `--project` and `--on` include the qualified name, module and an evidence label.

| Label | Evidence |
| --- | --- |
| `source` | A source header was found. Its build is missing, older or unconfirmed. |
| `built` | The module has an existing `.olean` and a matching `.ilean` declaration at this line. |
| `used MODULE:LINE` | A built module in the current project contains a recorded reference to the declaration from its defining module. |
| `reference` | A live project module records this name in its Lean references. The printed path and line locate the **use**. The index has no matching declaration header. |
| `axiom` | In `--project` mode, the declaration is an explicit axiom. |
| `statement` | In `--project` mode, the module's final component is `Challenge`. Explicit axioms retain the `axiom` label. |

A qualified name first looks for an exact declaration. In Lake projects, a shorter name such as `Reheat.Axis.line_action` can also match a longer namespace ending in that exact sequence of components. The CLI labels these matches on stderr. A leading `_root_.` disables this suffix search. Keyword matches are a separate fallback. For short names, references in more project modules help break ties. Keyword results favor declarations used by the project. The labels describe local files and recorded uses. They do not certify proofs or verify Git revisions. Check availability with `#check @Qualified.name` in your own imports.

Project searches include single-name aliases such as `protected alias short := full`. The result shows the target. Newly indexed headers also include a deprecation attribute written on the preceding line. The first refresh of an older project index scans the existing sources once to add these aliases. Concurrent readers can still use the previous snapshot.

For a dotted name, a namespace suffix match locates a declaration. If the name only returns keyword matches, a cached search prints the scan start time on stderr when available. Check newer sources with `rg` or ask the writer to refresh.

When a search phrase returns no matches, try a declaration name or two distinctive terms. A long description requires every term to occur in one indexed declaration or its module.

Lean may generate a declaration from another one, for example with `@[to_additive]`. When no source name matches, a project query checks recorded uses before falling back to keyword matches. A search for `List.sum_replicate` can therefore lead to a line using that name even when only `List.prod_replicate` has a source header. A reference supplies neither a declaration signature nor a proof check. A reader of an older snapshot gains this lookup on the next refresh by the writer.

Each project mode uses a separate local cache for each checkout and resolved library layout. The first search indexes the selected sources. Later searches also detect newly built project references. No query history is collected.

Project searches read at most 8 MiB per `.ilean` file plus one byte to detect growth. Larger or incomplete files contribute no build evidence. Lake source headers remain searchable.

## Local data

The first query builds a SQLite index under `tmp/` for each checkout. Keep it on local storage. Subsequent scans detect additions, edits, renames and deletions, including uncommitted changes. The scanner compares modification time, status change time and inode, so replacing a file can invalidate its entries even when the editor preserves the modification time. On macOS it reads these attributes in batches where supported. Other filesystems use the standard directory scan.

One process refreshes the index. Other queries can immediately reuse unchanged hits from the last complete snapshot. A miss or a changed hit waits up to 400 ms for the refresh lock, then rechecks the batch. A reader that acquires the lock may also scan if an earlier pass missed the edit. While a write is still in progress, results can lag. Repeat the query after the file settles.

For Lake projects, SQLite has a 64 MiB heap limit where supported. On macOS a supervisor samples the search process's physical footprint every 25 ms and stops it if it exceeds 192 MiB. A short spike can exceed this threshold between samples. Linux limits the address space to 384 MiB or the existing soft limit if lower. An interrupted write leaves the previous committed snapshot available. Keep the database and its WAL files together.

The [library list](config/library.txt) selects the root modules under each `research/<unit>/output/`. Changes apply on the next refresh. The scanner skips explicitly private declarations. Source headers can omit section variables and generated declarations. Check the actual type, imports and proof status in Lean before relying on a result.

## Verification

Run `uv run --offline --no-project python -B -m unittest discover -s test` in this repository. The tests create temporary projects, build artifacts and caches. They cover concurrent creation, reads during writes, incremental changes, delayed and replaced builds, alias migration, namespace suffixes, pinned release changes, generated names, stale references, worktree isolation and recovery after a macOS memory stop.
