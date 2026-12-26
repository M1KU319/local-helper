# 第四阶段回放断言

旧代码与原始评测记录保持冻结。校正的是协议迁移后的五个失败，未删用例或缩小分母。

- `test_agent_replay` 原有改期回放把新增的可空 `first_at=None` 判成一次覆盖。保留原始模型决策逐项比对，只在工具入参的期望副本中为未指定首次例外填入协议定义的空值。工具若真的增加、移除或更改例外，比较仍会失败。基线 1/7 到正确比对后的 0/7。
- `test_attribution_entry` 对照依赖一个没有完成回答的内部建档轮次。默认预载会排除该来源，导致在注入遗漏之前就拿不到对照目标。在仅含合成数据的四次故障对照中固定同一个 `full` 视图，原始决策、派发和实际落库均保留断言。故障注入仍检出一次错误拦截、一次错误覆盖，漏召回与恢复的因果对照通过。默认视图的限制由 `test_stage4_boundary_private_reminders` 与 `test_stage4_answer_selection` 单独验证。
- `test_gateway` 三处历史用量断言要求新记录与旧字典逐项相同。保留模型名、输入、输出、请求次数和全部原有外部用量比对，并要求新预算字段存在、计量口径正确、输入与输出预留都满足本次限额。

在 `286fba6d` 的临时导出叠加三份测试，`attr-repair` 10/10。普通注入回放 16 条，包含故意错误的模型决定。决策对照 7/16，召回 2/2，误拦 0/7，误放 0/9，覆盖 0/7，多余确认 0/14，工具成功 5/5，最终达成 5/6。最后一项未完成是故意选择了错误标题，内核照原请求写入。该回放不调用模型，不能估计真实决策正确率或消耗。故障注入不混入普通回放。

```sh
python -m pytest -q tests/test_agent_replay.py tests/test_attribution_entry.py tests/test_attribution.py tests/test_gateway.py::test_ask_end_to_end tests/test_gateway.py::test_names_that_are_also_words_are_judged_place_by_place tests/test_gateway.py::test_without_a_cloud_key_every_turn_is_answered_here
```
