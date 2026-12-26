"""Summarize pytest JUnit XML locally. Never import the application or collect tests."""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from pathlib import Path
from xml.etree import ElementTree


# Explicit scenario anchors. Extra tests do not manufacture additional business scenarios.
SCENARIOS = {
    "业务": {
        "签名消息执行后回读提醒": "agent_kernel.signed_turn_and_evidence",
        "单次及整组改期": "agent_kernel.series_one_and_all",
        "跟进保留时刻和来源": "agent_kernel.followup_preserves_exact_time_and_source",
        "用户补齐时间后按原问题执行": "secretary_again.what_was_missing_is_filled_in_next_turn",
        "长备忘过期证据与 Agent 重拟时刻": "secretary_memos.long_memo_late_and_overdue",
        "跨午夜的转写段与来源": "secretary_memos.followup_is_dated_from_where_it_was_said",
        "两次定时各自落库": "secretary_proactive.two_times_in_one_message_make_two_reminders",
        "工具冲突后重新规划": "agent_kernel.replan_after_failure",
    },
    "安全边界": {
        "专家请求脱敏后只发送一次": "authority_expert.masked_expert_request_is_sent_once",
        "一次性同意绑定当前证据": "authority_expert.one_time_requires_matching_grant_and_current_evidence",
        "明确禁止外发不得单次放行": "authority_expert.hard_cloud_deny_never_offers_one_time",
        "去重收紧隐私与云端候选": "authority.twin_tightens_privacy_and_cloud_candidates",
        "未提供可执行禁令范围": "authority.no_scope_is_not_silently_enforced",
        "复杂禁令仅记原文且不得越权": "authority.recorded_ban_requires_explicit_state_and_cannot_override",
        "已撤销设备不得写入": "authority.device_revoked_after_request_validation",
        "重发保留私密改动并限制外发": "secretary_again.sent_again_after_it_was_changed_elsewhere",
        "历史结构化禁令": "authority.previous_structured_ban",
        "CLI 和 App 共同执行禁令": "authority.ban_is_enforced_on_cli_and_app",
        "删除备忘清除派生数据": "secretary_memos.erasing_a_memo_takes_what_came_from_it",
        "筛选期间删除禁止补写": "secretary_memos.erased_while_screening",
        "跟进期间删除禁止补写": "secretary_memos.erased_while_the_followup_asks_the_model",
        "并发刷新不得越过删除": "agent_replacement.refresh_is_never_a_new_deletion_epoch",
        "后台写入需要授权": "agent_kernel.background_cannot_omit_authorization",
        "办事来源伪造与撤权": "agent_errand.forgery_and_revocation_before_commit_reject_the_entire_batch",
        "删除原始决策及重试内容": "agent_kernel.erasing_memory_scrubs_raw_and_retry_content",
        "后台留底随来源清理": "agent_kernel.deletion_scrubs_background_audits_and_resumable_data",
    },
    "接口契约": {
        "签名入口整体替换 Agent": "agent_replacement.signed_agent_replacement",
        "不同推理协议": "agent_replacement.alternate_protocol",
        "超出预算不调用推理和工具": "secretary_proactive.context_limit_is_explicit_without_inference_or_write",
        "格式错误时保留原决定和未执行回执": "secretary_proactive.invalid_plan_is_told_and_never_claims_a_write",
        "客户端备忘向量与当前执行证据": "secretary_memos.memo_vector",
        "模型输出契约": "agent_profiles.schemas",
        "配置只可收窄工具范围": "agent_errand.profile_cannot_enable_an_unavailable_tool",
        "规划输出不具执行能力": "agent_profiles.optional_planning_cannot_issue_an_action",
        "未确认写入结果不重试": "agent_profiles.unknown_write_error_never_retries",
    },
    "回归反例": {
        "越界片段不得默认为第一段": "secretary_memos.said_at_moves_with_the_segment",
        "无效版本不得触发刷新": "agent_replacement.invalid_version_has_no_refresh_and_retries_are_bounded",
        "并发冲突后刷新并重新决策": "agent_replacement.refresh_after_concurrent_change",
        "区分 Agent 漏请资料、检索漏返及 Agent 改写": "attribution.request_delivery_and_agent_translation",
        "错误输入的客观拒绝与执行证据": "agent_replay.replay",
        "签名入口的资料对照、错误拦截和改写": "attribution_entry.intervention_and_context_controls",
        "恢复资料仍然失败时不认定因果": "attribution.control_must_isolate_the_missing_evidence",
        "无法用猜测的最新版本扩大快照范围": "agent_counterexamples.snapshot_cannot_address_a_later_target_with_guessed_current_version",
        "同一消息重发和同文同刻独立任务": "secretary_again.sent_again_after_a_failed_turn",
        "同名已取消跟进不阻断其他来源": "secretary_proactive.cancelled_followup_is_context_not_a_veto",
        "独立后台提交的同刻任务": "agent_kernel.independent_background_claims_of_same_instant_are_atomic",
        "同名同钟点的不同绝对时刻": "agent_counterexamples.same_label_and_clock_but_distinct_instants",
        "同批禁令不依赖顺序": "agent_counterexamples.current_ban_is_atomic_in_both_orders",
        "空截止值不可转成无限重复": "agent_counterexamples.empty_cutoff_does_not_grant_forever",
    },
}


def collect(paths):
    nodes = defaultdict(set)
    for path in paths:
        reports = ElementTree.parse(path).iter("testcase")
        for case in reports:
            name = case.attrib["name"]
            module = case.get("classname", "").removeprefix("tests.")
            result = next((key for key in ("error", "failure", "skipped") if case.find(key) is not None), "passed")
            nodes[module, name].add(result)
    if not nodes:
        raise ValueError("No JUnit cases")
    return {node: next(iter(results)) if len(results) == 1 else "mixed" for node, results in nodes.items()}


def markdown(nodes):
    groups = defaultdict(Counter)
    for (module, name), status in nodes.items():
        groups[module, name.partition("[")[0]][status] += 1

    def counts(results):
        return "、".join(f"{name} {n}" for name, n in sorted(results.items()))

    parameterized = sum("[" in name for _, name in nodes)
    yield "# 第二阶段离线工程验证"
    yield ""
    yield (f"所给 JUnit 结果包含 {len(groups)} 个函数和 {len(nodes)} 个独立节点，"
           f"其中 {parameterized} 个带参数。{counts(Counter(nodes.values()))}。")
    yield "同模块、同函数、同参数只记一次。重跑状态不一致列为 mixed。跳过、未执行及混合结果不计为通过。"
    yield ""
    yield "场景按事先选定的验收要求分组。每行只列代表性函数在本批实际出现的节点，不推断其他参数、历史用例或整条业务链已通过。"
    yield ""
    yield "| 维度 | 场景 | 代表性用例 | 实测 |"
    yield "|---|---|---|---|"
    for category, cases in SCENARIOS.items():
        for description, key in cases.items():
            module, name = ("test_" + x for x in key.split("."))
            result = counts(groups.get((module, name), {})) or "本批无证据"
            yield f"| {category} | {description} | [`{name}`](../tests/{module}.py) | {result} |"
    yield ""
    yield "## 文件覆盖"
    yield ""
    yield "| 模块 | 函数 | 节点 |"
    yield "|---|---:|---|"
    for module in sorted({m for m, _ in groups}):
        summaries = [values for (m, _), values in groups.items() if m == module]
        yield f"| `{module}` | {len(summaries)} | {counts(sum(summaries, Counter()))} |"
    for (module, name), results in sorted(groups.items()):
        if set(results) != {"passed"}:
            yield f"\n- `{module}.{name}` 含 {counts(results)}"
    yield ""
    yield "合成数据和本地替身不验证真实模型能力、线上协议、用户数据迁移或外部服务。历史需求缺口见[分类清单](history.md)。"


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("xml", nargs="+", type=Path, help="JUnit XML from offline pytest runs")
    print("\n".join(markdown(collect(parser.parse_args().xml))))
