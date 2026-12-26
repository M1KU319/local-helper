# 第四阶段回放断言

旧代码与原始评测记录保持冻结。校正的是协议迁移后的五个失败，未删用例或缩小分母。

- `test_agent_replay` 原有改期回放把新增的可空 `first_at=None` 判成一次覆盖。保留原始模型决策逐项比对，只在工具入参的期望副本中为未指定首次例外填入协议定义的空值。工具若真的增加、移除或更改例外，比较仍会失败。基线 1/7 到正确比对后的 0/7。
- `test_attribution_entry` 对照依赖一个没有完成回答的内部建档轮次。默认预载会排除该来源，导致在注入遗漏之前就拿不到对照目标。在仅含合成数据的四次故障对照中固定同一个 `full` 视图，原始决策、派发和实际落库均保留断言。故障注入仍检出一次错误拦截、一次错误覆盖，漏召回与恢复的因果对照通过。默认视图的限制由 `test_stage4_boundary_private_reminders` 与 `test_stage4_answer_selection` 单独验证。
- `test_gateway` 三处历史用量断言要求新记录与旧字典逐项相同。保留模型名、输入、输出、请求次数和全部原有外部用量比对，并要求新预算字段存在、计量口径正确、输入与输出预留都满足本次限额。

在 `286fba6d` 的临时导出叠加三份测试，`attr-repair` 10/10。普通注入回放 16 条，包含故意错误的模型决定。决策对照 7/16，召回 2/2，误拦 0/7，误放 0/9，覆盖 0/7，多余确认 0/14，工具成功 5/5，最终达成 5/6。最后一项未完成是故意选择了错误标题，内核照原请求写入。该回放不调用模型，不能估计真实决策正确率或消耗。故障注入不混入普通回放。

```sh
python -m pytest -q tests/test_agent_replay.py tests/test_attribution_entry.py tests/test_attribution.py tests/test_gateway.py::test_ask_end_to_end tests/test_gateway.py::test_names_that_are_also_words_are_judged_place_by_place tests/test_gateway.py::test_without_a_cloud_key_every_turn_is_answered_here
```

## 旧账删除与回执

扩大到整份 `tests/test_erase_memory.py` 后，`6408bf62` 与 `25e54ba4` 各有 18/92 通过。第一次受阻多在旧测试建档阶段，不能把 74 项全归因于删除实现。`ff6e340a` 已校正建档、时间源和跨会话重述的处理，增加了 7 项对照。随后逐个修复仍调用已废弃的撤销提取、提醒补时、记忆替换等夹具。

- 现行写入使用签名请求、明确目标、版本和工具动作，核对提交前后、丢失回执的同消息重放、实际发出的历史、逐项回执及删除后的剩余内容。没有改回从措辞判断撤销或重述。
- 旧记录保留早期形状单独回放，包括含正文的备注、只有更正记录而没有 `memory_ids` 的旧审计、习惯定时决定、办事重述后再手动改写。核实应删的正文、版本、引用及本机回执消失，无关历史、后续独立修改、时窗和配额继续有效。没有访问真实数据库。
- 回放暴露了两个产品问题。旧更正缺少 `memory_ids` 会让下一轮读取解释时抛异常，纯记忆删除后解释误称删了提醒。现按实际存在的标识读取，能证明只涉及提醒时才显示提醒文案，未知对象保持中性。

在 `ff6e340a` 导出上叠加本组代码与测试，`legacy2` 组合通过 99 + 71 项。另一个子智能体复核过 99 项，使用的是最后一次细分纯提醒文案之前的版本，未累加。复跑用 `python -m pytest -q tests/test_erase_memory.py tests/test_secretary_erase.py tests/test_stage4_interruption.py tests/test_stage4_receipts.py tests/test_secretary_why.py::test_a_habit_that_was_not_used_says_so tests/test_every_pattern.py::test_execution_boundaries`。

## 解释页和投影的额外验证

`b68e3630` 的 `test_stage4_why.py` 与 `test_stage4_output_reserve.py` 共 41 项，均已包括在第四阶段主选集。读页前的预算拒绝首次按 `stage / dispatched / size / limit / input_tokens / reserve / token_limit` 留证。派发后仿真服务返回错误，即使错误文本恰好是 `context_limit`，也不能重发。详见[整改记录](../docs/秘书四阶段整改.md)。

额外运行 `test_errand_check.py`、`test_errand_expert.py`、`test_projection_replay.py`、`test_projection_rounds.py`，首次 195 通过、3 失败、37 跳过。旧 `test_errand_expert.py` 在 `c92b911f` 就标有整组跳过，本轮没有新增、删除或启用这个标记。授权和外部咨询的现行路径由主选集的 `test_authority_expert.py` 和 `test_errand_ledger.py` 验证，旧工具协议没有据此算通过。主选集部分文件与额外运行重叠，分母分开。

独立复核在两个临时导出中使用相同观察代码，比较随机回放第 2、3、6 组。`c92b911f` 和 `b68e3630` 的 14 段描述请求在相同阶段逐项一致。增量与从头重建时，同一窗口前一小时的帧会因晚到或删除而不同。原测试的 `Same.get` 已指明，描述不随前段重做，输入可以不同。第 2 组 f5 从 727 到 733 字，第 3 组 f1 从 731 到 737，第 6 组 f1 从 733 到 727，均只差去重后的正文与无新字占位。其余 11 段不变，两版的 19 行汇总、6 份日记全部相同。`e5736e73` 引入的预算记录增加了对实际消耗的可见性，`screen_descriptions.usage.budget` 的 `size` 和 `input_tokens` 成为唯一跨回放差异，估算相差 18 个单位。

保留描述正文、版本、实际用量、模型、计量方式、预留、所有原有业务字段和其他表、日记的等值断言。仅把上述两个新增动态值改成每次分别按真实模拟 HTTP 请求校验。按实际请求核对 JSON Schema、输出预留和 UTF-8 估算，并验证输入加预留不超限。没有删整列、改生产记录或调整预算。投影补测与主选集独立计数。

在同一生产版本的隔离副本中，`python -m pytest -q tests/test_projection_replay.py::test_random_summaries` 8/8，`python -m pytest -q tests/test_projection_replay.py` 30/30。前者已包括在后者之内。
