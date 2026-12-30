# Repository Guide

Local index of the Lean declarations of the three-dimensional Ising model, with search over O(N) and other Lake projects and their local dependencies.

## Workflow

* Writing or changing any document: [Document Writing](metaflow/seed/document-writing.md).

* Designing or evolving any workflow: [Meta Workflow](metaflow/README.md).

* Querying existing declarations: [Usage](README.md#usage) and `./lean-find --help`. Actual proofs follow the [conventions of the Lean repository](https://github.com/TheorySwampland/three-dimensional-ising--lean/blob/main/AGENTS.md).
* Changing the scope of the Ising development tree: [library.txt](config/library.txt). Changing the scope of [O(N) search](README.md#on): [on.toml](config/on.toml). Choosing libraries of other projects: [Lake project](README.md#lake-project).
* Querying and incremental updates: [lean-find.py](script/lean-find.py). Resolving local dependencies and reference evidence: [on_project.py](script/on_project.py). Keep the `./lean-find` entry at the repository root.
* Checking concurrency or staleness: use temporary samples that cover the first build, reads during writes and worktree isolation. Keep `tmp/` while in use, and do not commit the database or lock files.

## Maintenance

* [Seed](metaflow/seed/README.md) is distributed by RepositorySeed. Keep it verbatim, and write repository-specific metaflow in `metaflow/`.
* Commit only the changes of the task, in batches at verifiable stages. Keep private accounts, scheduling information and absolute local paths local. Publishing requires authorization from Owner.

## Convention

* Python
    * Use `uv` for dependencies and `uv run <command>` for execution.
