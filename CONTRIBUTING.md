# 用 GitHub Issue 协作

[5.5 里程碑](https://github.com/shabi640/local-helper/milestone/1) · [任务入口](docs/待办.md) · [新建 Issue](https://github.com/shabi640/local-helper/issues/new/choose) · [职责边界](docs/adr/0001-memory-boundary.md) · [审查规范](docs/代码审查规范.md) · [验收方法](docs/5.5-验收.md)

## 从哪里开始

所有正式开发任务从 GitHub Issue 开始。领取前先查已有实现、测试和开放 PR。所有贡献者遵守同一套规则。公开内容只用合成样例或脱敏统计。真实对话、截图、日记、个人路径、凭据和未公开的审查材料留在受信环境。

| 层级 | 在哪里维护 | 需要回答的问题 |
|---|---|---|
| 版本 | Milestone | 本轮要交付什么，哪些风险尚未解决？ |
| 方向 | 标为 `epic` 的父 Issue | 谁负责共享设计，复用哪些能力，如何验证上下游？ |
| 需求 | 标为 `story` 的原生子 Issue | 在什么边界内，哪些输入应产生什么可观察结果？ |
| 步骤 | Story 内的清单 | 为完成需求还要做什么？能独立验收时再拆单。 |

Epic 和 Story 分别选里程碑，用 GitHub 原生父子关系确定归属。改变长期职责或架构取舍时补充 [ADR](docs/adr/)。实际验证结果在交付 PR 记录一次，Story 链接到对应证据，Epic 只补跨项结论。无 PR 的调研或后续实机验证把结果记在原 Issue，其他地方引用即可。

## 排期和领取

- **优先级**。每项只选一个优先级。`P0` 是版本必达项或必须处理的关键风险，`P1` 是高价值计划项，`P2` 是候选。`backlog` 尚未排入本版。调整范围要说明取舍，保留原有重要性。
- **批次**。每条已排期 Story 在本里程碑内使用一个 `batch-N` 标签。批次表达建议顺序，可按依赖和审查容量调整。跨批次可以并行。建单、打标签、解除阻塞都不自动授权开工。
- **责任**。按功能领域安排连续任务。每项公共能力由一名设计负责人协调，可由多人实现。负责设计的 Epic 用 Assignee 或正文指明负责人，其他 Epic 链接该设计。Story 用 Assignee 或正文记录领取人，在正文注明基线和工作范围。
- **归属与类型**。按职责选择 `kernel`、`collector`、`intelligence`、`agent`、`host`、`app`、`ops` 或 `evaluation`，跨层时分别说明责任。主类型选 `feature`、`bug`、`research`、`refactor`、`test` 或 `docs`。

| 关系 | 维护位置 | 何时可以继续 |
|---|---|---|
| 开发依赖 | Story 的 `Blocked by` 指向必需的上游成果 | 缺少该成果就无法正确实施。上游已提供可复现、经验证的版本时，记录基线后可在独立分支试做 |
| 验收依赖 | Story 正文列出验收条件和证据来源。整组交付条件用 Epic 的 `Blocked by` | 可以提前实现和自测。验收前核实条件，父项依赖不自动阻塞每个子项 |
| 推荐顺序 | 批次或任务清单 | 根据风险和可用人力调整，避免添加纯排序依赖 |

例如 [#39](https://github.com/shabi640/local-helper/issues/39) 需要 [#38](https://github.com/shabi640/local-helper/issues/38) 的对照工具。可基于自测通过的上游提交开草稿 PR，只展示增量。上游合入后对齐 `main`、复查差异并重跑受影响的对照，再申请最终验收。

## 从实施到合并

1. **确认复用和分工**。读父项、关联 ADR 和同领域在途改动。共享接口、表、迁移、样本或文档入口有重叠时，先约定归属、兼容范围和合入顺序。调研先验证假设，公共能力按[职责与维护成本](docs/adr/0002-maintenance-cost.md)归类。
2. **独立交付**。每条 Story 默认使用独立分支和 PR，并行时隔离工作区。同一 Epic 下高度耦合、无法独立验收或回退的小项可共用 PR，说明原因并逐项关联。可独立发布、验证或回退的改动保持分开。
3. **验证改动**。先审逻辑，再按[离线验证](README.zh-CN.md#离线验证)在隔离环境测试。测试会清空指定测试库。按风险覆盖正常、失败、中断、乱序、重试、权限、删除和恢复。改内核时验证无推理依赖。调研列依据和未知项，修复保留原失败样例、同类反例和正例。
4. **提交证据**。PR 用 `Refs #编号` 关联需求，写明实际结果、未测项、长期成本和回退方法。只有目标为默认分支且合入即满足该项全部验收条件时，才可对该项写 `Closes #编号`。依赖其他 PR、真机或人工确认的项保持开放。
5. **独立审查**。由未参与实现的审查者复核。合入前对照关联 PR 检查接口、重复实现和组合行为。只有仓库所有者可以通过 PR 合入 `main`。出现冲突或验证失败时先修复并复核，保留原分支及证据。
6. **交付复核**。在原 Issue 留下决策、反证、结果链接和遗留条件。代码合并、离线验证、实机验收和部署分别确认。合并不授权采集真实数据或上线。

[GitHub 子 Issue](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/adding-sub-issues) · [依赖关系](https://docs.github.com/en/issues/tracking-your-work-with-issues/creating-issue-dependencies) · [PR 关联规则](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/linking-a-pull-request-to-an-issue)
