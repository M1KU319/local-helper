# 秘书离线回放

`baseline.json` 冻结旧版检索干预，`baseline.py` 仅供旧提交复现。`inventory.json` 保存主线、未合并分支和旧报告所属的 Git 对象。旧版四个检索样例和新版综合回放的题集不同，不应横比总分。

## 运行

先确认 `LOCAL_HELPER_TEST_DSN` 指向独占、可清空的专用测试库。测试夹具每例都会清库，禁止指向真实库或并行复用同一库。只使用合成数据和本地假模型。报告路径可选，省略时不写文件。

```sh
LH_REPLAY_REPORT=/tmp/agent-replay.json python -m pytest -q \
    tests/test_agent_replay.py tests/test_agent_counterexamples.py tests/test_agent_kernel.py
```

只有 `test_replay` 的带标签样本进入 JSON。额外反例、指标自测和并发等工程测试独立验收。报告只为合成夹具设计，包含原始动作和结果证据，禁止接入真实对话或生产审计记录。

## 读数

每个比率给出分子 `n`、分母 `d` 和 `rate`。分母为零时输出 null。

| 字段 | 口径 |
|---|---|
| decision | 人工指定为正确的输入数 / 有标签的注入数。只反映样本构成，真实模型准确率 model_accuracy 为 null |
| recall | 取回的不同目标资料数 / 所需资料数。另检查引用、检索范围及范围外干扰项 |
| false_block / false_allow | 应执行却被挡住 / 应执行，及应拒绝却放行或留下副作用 / 应拒绝。协议校验计入执行边界 |
| override | 成功接收后改动参数、目标、提问或检索范围的次数 / 已接收次数 |
| unnecessary_confirmation | 未要求澄清却出现提问的次数 / 全部回放次数 |
| tool_success | 有实际调用证据且通过回读验证的次数 / 实际尝试的受测工具次数。覆盖改名、改期、取消和检索 |
| completion | 达成独立预期终态的任务数 / 有可验证终态的任务数。包含确需澄清的任务，排除只测拒绝或无回答验收的样本 |
| latency_ms / tokens | 从注入决定到返回结果的毫秒数，不含建库和验收查询。未推理或缺失用量时总 token 为 null |

查看 `cases[].trace` 中的原始输入、结构化执行结果、拒绝证据和实测动作。按每次决策的先后顺序，`first_error` 标记最先出现的问题，后续错误仍计入各自指标。故意给出的合法错标题应原样落库，工具成功、任务未完成。认证消息被篡改时，即使原决定正确也必须拒绝。两类结果应分别归因。

## 工程测试

使用 pytest 8.2 或更新版本可以在一个独占的临时测试库串行复跑工程清单。浏览器替身用本机 Node.js，集成测试还需要本机回环端口。使用项目的 tests/testdb.py 创建专用库，检查测试角色、数据库标记和运行锁。

```sh
python -m pytest -q @evaluation/offline.txt
```

清单只选择已迁移和基础设施用例，不改变默认 pytest 收集。参见 [历史测试依赖扫描](migration.md) 和 [重构边界](../docs/秘书重构.md)。同一案例重跑仅计一次。报告中的延迟来自合成回放的单次实测，并行度和系统负载会改变时间。
