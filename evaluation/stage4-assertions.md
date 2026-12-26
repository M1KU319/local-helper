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
