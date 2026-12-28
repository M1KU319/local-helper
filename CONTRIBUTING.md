# 用 GitHub Issue 协作

[5.5 里程碑](https://github.com/shabi640/local-helper/milestone/1) · [任务索引](docs/待办.md) · [新建 Issue](https://github.com/shabi640/local-helper/issues/new/choose) · [架构边界](docs/adr/0001-memory-boundary.md) · [验收方法](docs/5.5-验收.md)

## 先确认范围

所有正式开发任务从 Issue 开始。创建、标记优先级和解除依赖只说明计划。是否启动以负责人安排为准。公开 Issue、PR、提交和验证材料只用合成数据或脱敏统计。不要上传真实对话、屏幕、日记、路径中的个人信息、凭据或尚未公开的审查材料。私人配置和授权决定留在受信环境。

| 层级 | GitHub 载体 | 完成依据 |
|---|---|---|
| 版本 | Milestone | 复核交付条件，写明未测项和移出理由 |
| 方向 | 带 `epic` 的父 Issue | 汇总子项证据，复核跨项验收 |
| 独立需求 | 带 `story` 的原生子 Issue | 可复现的行为和验收结果 |
| 步骤 | Story 正文的 Markdown 清单 | 在同一条 Issue 勾选，能独立交付时再拆分 |

为 Epic 和 Story 分别选择里程碑。编号前缀便于阅读，真实归属使用 GitHub 的父子关系。`Blocked by` 指向必须先完成的项，`Blocking` 表示反向影响。父项依赖描述整组交付条件，子项标记自身实际前置。开工前复核两处，避免循环和纯排序依赖。可独立完成的调研可以提前安排。

## 标签

- 层级二选一，`epic` 或 `story`。
- 优先级选一个。`P0` 为版本必达或关键风险，`P1` 为高价值工作，`P2` 为候选。`backlog` 表示尚未排入当前版本，即使优先级高也不能自动加入。
- 至少一个职责标签。`kernel` 内核，`collector` 采集，`intelligence` 可替换记忆加工，`agent` 判断与行动，`host` 受信宿主，`app` 界面，`ops` 运维，`evaluation` 评测。跨层改动说明每层责任，能分开验收时拆单。
- 主类型选 `feature`、`bug`、`research`、`refactor`、`test` 或 `docs`。调研交付对照、未知项和结论。修复要有根因、原失败样例、同类反例与正例。

## 从领取到关闭

1. 确认范围、依赖、已有代码和验收标准。先读父项和关联 ADR。遇到已交付的旧待办，先复核证据，避免重复实现。
2. 领取时记录负责人和基线。原则上一条 Story 一个独立分支或 worktree、一个 PR，例如 `fix/24-message-history`。多人或多个 Agent 并行前检查共享文件、数据库及任务边界。
3. 先审修改逻辑，再在隔离环境验证。按需覆盖正常、异常、中断、重试、乱序、权限、删除和重建。涉及内核时验证纯工具进程不依赖推理。参照[离线验证](README.zh-CN.md#离线验证)，测试会清空指定测试库。
4. PR 关联 Story，列明验收项、实测结果、未测项、影响范围和恢复方法。交由独立审查者复核。只有合并即满足全部验收条件时，才在指向默认分支的 PR 正文写 `Closes #编号`。
5. 还需真机、部署、人工确认或其他 PR 时，使用普通引用 `Refs #编号`，在最终证据齐备后关闭。代码合并、测试通过和实际部署分别登记。合并不自动授权上线。
6. 在 Issue 中保留决策、反证和结论。在仓库维护长期设计、接口、使用与验收方法。改变职责时补 ADR。无需在本地待办、日志和父项再复制一份实时进度。

[GitHub 子 Issue](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/adding-sub-issues) · [依赖关系](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/creating-issue-dependencies) · [PR 关联规则](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/linking-a-pull-request-to-an-issue)
