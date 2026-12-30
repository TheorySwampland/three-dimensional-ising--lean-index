# Repository Guide

本仓维护三维 Ising 的本地 Lean 声明索引，支持检索 O(N) 等 Lake 工程及其本地依赖。

## Task

* 查询已有声明，见 [Usage](README.md#usage) 和 `./lean-find --help`。实际证明遵守 [Lean 仓库的约定](https://github.com/TheorySwampland/three-dimensional-ising--lean/blob/main/AGENTS.md)。
* 调整 Ising 开发树范围，改 [library.txt](config/library.txt)。调整 [O(N) 检索](README.md#on) 范围，改 [on.toml](config/on.toml)。其他工程的库选择见 [Lake project](README.md#lake-project)。
* 查询和增量更新见 [lean-find.py](script/lean-find.py)，本地依赖解析和引用证据见 [on_project.py](script/on_project.py)。保留仓根 `./lean-find` 入口。
* 检查并发或失效行为时使用临时样例，覆盖首次建库、写入期间读取和工作树隔离。保留使用中的 `tmp/`，不提交数据库与锁文件。

## Maintenance

* 调整导航或流程，读 [Principle](metaflow/seed/principle.md) 和 [Workflow Design](metaflow/seed/workflow-design.md)。
* 修改文档，读 [Document Writing](metaflow/seed/document-writing.md)。修改脚本或配置，读 [Script Design](metaflow/seed/script-design.md)。
* [Seed](metaflow/seed/README.md) 由 RepositorySeed 分发。保留原文，仓库特有的元流程写在 `metaflow/`。
* 只提交自己的改动，按可核查的阶段分批提交。私有账号、调度信息和本机绝对路径留在本地，发布须经 Owner 授权。

## Convention

* Python
    * Use `uv` for dependencies and `uv run <command>` for execution.
