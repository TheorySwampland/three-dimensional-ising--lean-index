# Repository Guide

本仓维护三维 Ising 的本地 Lean 声明索引。

## Task

* 查询已有声明，见 [Usage](README.md#usage) 和 `./lean-find --help`。只查本地工程，不检索文献、旧会话或交接。实际证明遵守 [Lean 仓库的约定](https://github.com/TheorySwampland/three-dimensional-ising--lean/blob/main/AGENTS.md)。
* 调整索引范围，改 [library.txt](config/library.txt)。修改查询或增量更新逻辑，改 [lean-find.py](script/lean-find.py)，保留仓根 `./lean-find` 入口。
* 检查并发或失效行为时使用临时样例，覆盖首次建库、写入期间读取和工作树隔离。保留使用中的 `tmp/`，不提交数据库与锁文件。

## Maintenance

* 调整导航或流程，读 [Principle](metaflow/seed/principle.md) 和 [Workflow Design](metaflow/seed/workflow-design.md)。
* 修改文档，读 [Document Writing](metaflow/seed/document-writing.md)。修改脚本或配置，读 [Script Design](metaflow/seed/script-design.md)。Python 用 `uv run`。
* [Seed](metaflow/seed/README.md) 由 RepositorySeed 分发。保留原文，仓库特有的元流程写在 `metaflow/`。
* 只提交自己的改动，按可核查的阶段分批提交。私有账号、调度信息和本机绝对路径留在本地，推送与发布须经 Owner 授权。
