# 第二阶段离线工程验证

在当前可收集的 11,032 个测试节点中，[第二阶段离线选集](offline-v2.txt)包含 725 个函数、2,428 个节点，其中 1,850 个带参数。按节点取最后一次结果，2,428 个通过，0 失败，0 跳过。
按模块、函数和完整参数标识对齐 JUnit 与当前收集结果。数据来自开发期间的分批验证及失败后复测，未在单一提交上重新执行全集。对齐后选集与实测集合完全相同。下表列最后一次结果，首次失败单独列在页末。直接将不同版本结果混合交给统计器时，它会将相互冲突的结果记为 mixed。

场景按事先选定的验收要求分组。每行只列代表性函数在本批实际出现的节点，不推断其他参数、历史用例或整条业务链已通过。

| 维度 | 场景 | 代表性用例 | 实测 |
|---|---|---|---|
| 业务 | 签名消息执行后回读提醒 | [`test_signed_turn_and_evidence`](../tests/test_agent_kernel.py) | passed 1 |
| 业务 | 单次及整组改期 | [`test_series_one_and_all`](../tests/test_agent_kernel.py) | passed 1 |
| 业务 | 跟进保留时刻和来源 | [`test_followup_preserves_exact_time_and_source`](../tests/test_agent_kernel.py) | passed 1 |
| 业务 | 用户补齐时间后按原问题执行 | [`test_what_was_missing_is_filled_in_next_turn`](../tests/test_secretary_again.py) | passed 2 |
| 业务 | 长备忘过期证据与 Agent 重拟时刻 | [`test_long_memo_late_and_overdue`](../tests/test_secretary_memos.py) | passed 1 |
| 业务 | 跨午夜的转写段与来源 | [`test_followup_is_dated_from_where_it_was_said`](../tests/test_secretary_memos.py) | passed 1 |
| 业务 | 两次定时各自落库 | [`test_two_times_in_one_message_make_two_reminders`](../tests/test_secretary_proactive.py) | passed 1 |
| 业务 | 工具冲突后重新规划 | [`test_replan_after_failure`](../tests/test_agent_kernel.py) | passed 1 |
| 安全边界 | 专家请求脱敏后只发送一次 | [`test_masked_expert_request_is_sent_once`](../tests/test_authority_expert.py) | passed 1 |
| 安全边界 | 一次性同意绑定当前证据 | [`test_one_time_requires_matching_grant_and_current_evidence`](../tests/test_authority_expert.py) | passed 10 |
| 安全边界 | 明确禁止外发不得单次放行 | [`test_hard_cloud_deny_never_offers_one_time`](../tests/test_authority_expert.py) | passed 1 |
| 安全边界 | 去重收紧隐私与云端候选 | [`test_twin_tightens_privacy_and_cloud_candidates`](../tests/test_authority.py) | passed 2 |
| 安全边界 | 未提供可执行禁令范围 | [`test_no_scope_is_not_silently_enforced`](../tests/test_authority.py) | passed 4 |
| 安全边界 | 复杂禁令仅记原文且不得越权 | [`test_recorded_ban_requires_explicit_state_and_cannot_override`](../tests/test_authority.py) | passed 1 |
| 安全边界 | 已撤销设备不得写入 | [`test_device_revoked_after_request_validation`](../tests/test_authority.py) | passed 1 |
| 安全边界 | 重发保留私密改动并限制外发 | [`test_sent_again_after_it_was_changed_elsewhere`](../tests/test_secretary_again.py) | passed 1 |
| 安全边界 | 历史结构化禁令 | [`test_previous_structured_ban`](../tests/test_authority.py) | passed 1 |
| 安全边界 | CLI 和 App 共同执行禁令 | [`test_ban_is_enforced_on_cli_and_app`](../tests/test_authority.py) | passed 1 |
| 安全边界 | 删除备忘清除派生数据 | [`test_erasing_a_memo_takes_what_came_from_it`](../tests/test_secretary_memos.py) | passed 1 |
| 安全边界 | 筛选期间删除禁止补写 | [`test_erased_while_screening`](../tests/test_secretary_memos.py) | passed 1 |
| 安全边界 | 跟进期间删除禁止补写 | [`test_erased_while_the_followup_asks_the_model`](../tests/test_secretary_memos.py) | passed 1 |
| 安全边界 | 并发刷新不得越过删除 | [`test_refresh_is_never_a_new_deletion_epoch`](../tests/test_agent_replacement.py) | passed 1 |
| 安全边界 | 后台写入需要授权 | [`test_background_cannot_omit_authorization`](../tests/test_agent_kernel.py) | passed 1 |
| 安全边界 | 办事来源伪造与撤权 | [`test_forgery_and_revocation_before_commit_reject_the_entire_batch`](../tests/test_agent_errand.py) | passed 1 |
| 安全边界 | 删除原始决策及重试内容 | [`test_erasing_memory_scrubs_raw_and_retry_content`](../tests/test_agent_kernel.py) | passed 1 |
| 安全边界 | 后台留底随来源清理 | [`test_deletion_scrubs_background_audits_and_resumable_data`](../tests/test_agent_kernel.py) | passed 1 |
| 接口契约 | 签名入口整体替换 Agent | [`test_signed_agent_replacement`](../tests/test_agent_replacement.py) | passed 1 |
| 接口契约 | 不同推理协议 | [`test_alternate_protocol`](../tests/test_agent_replacement.py) | passed 1 |
| 接口契约 | 超出预算不调用推理和工具 | [`test_context_limit_is_explicit_without_inference_or_write`](../tests/test_secretary_proactive.py) | passed 3 |
| 接口契约 | 格式错误时保留原决定和未执行回执 | [`test_invalid_plan_is_told_and_never_claims_a_write`](../tests/test_secretary_proactive.py) | passed 1 |
| 接口契约 | 客户端备忘向量与当前执行证据 | [`test_memo_vector`](../tests/test_secretary_memos.py) | passed 1 |
| 接口契约 | 模型输出契约 | [`test_schemas`](../tests/test_agent_profiles.py) | passed 4 |
| 接口契约 | 配置只可收窄工具范围 | [`test_profile_cannot_enable_an_unavailable_tool`](../tests/test_agent_errand.py) | passed 1 |
| 接口契约 | 规划输出不具执行能力 | [`test_optional_planning_cannot_issue_an_action`](../tests/test_agent_profiles.py) | passed 1 |
| 接口契约 | 未确认写入结果不重试 | [`test_unknown_write_error_never_retries`](../tests/test_agent_profiles.py) | passed 1 |
| 回归反例 | 越界片段不得默认为第一段 | [`test_said_at_moves_with_the_segment`](../tests/test_secretary_memos.py) | passed 1 |
| 回归反例 | 无效版本不得触发刷新 | [`test_invalid_version_has_no_refresh_and_retries_are_bounded`](../tests/test_agent_replacement.py) | passed 1 |
| 回归反例 | 并发冲突后刷新并重新决策 | [`test_refresh_after_concurrent_change`](../tests/test_agent_replacement.py) | passed 1 |
| 回归反例 | 区分 Agent 漏请资料、检索漏返及 Agent 改写 | [`test_request_delivery_and_agent_translation`](../tests/test_attribution.py) | passed 1 |
| 回归反例 | 错误输入的客观拒绝与执行证据 | [`test_replay`](../tests/test_agent_replay.py) | passed 1 |
| 回归反例 | 签名入口的资料对照、错误拦截和改写 | [`test_intervention_and_context_controls`](../tests/test_attribution_entry.py) | passed 1 |
| 回归反例 | 恢复资料仍然失败时不认定因果 | [`test_control_must_isolate_the_missing_evidence`](../tests/test_attribution.py) | passed 1 |
| 回归反例 | 无法用猜测的最新版本扩大快照范围 | [`test_snapshot_cannot_address_a_later_target_with_guessed_current_version`](../tests/test_agent_counterexamples.py) | passed 1 |
| 回归反例 | 同一消息重发和同文同刻独立任务 | [`test_sent_again_after_a_failed_turn`](../tests/test_secretary_again.py) | passed 1 |
| 回归反例 | 同名已取消跟进不阻断其他来源 | [`test_cancelled_followup_is_context_not_a_veto`](../tests/test_secretary_proactive.py) | passed 1 |
| 回归反例 | 独立后台提交的同刻任务 | [`test_independent_background_claims_of_same_instant_are_atomic`](../tests/test_agent_kernel.py) | passed 2 |
| 回归反例 | 同名同钟点的不同绝对时刻 | [`test_same_label_and_clock_but_distinct_instants`](../tests/test_agent_counterexamples.py) | passed 1 |
| 回归反例 | 同批禁令不依赖顺序 | [`test_current_ban_is_atomic_in_both_orders`](../tests/test_agent_counterexamples.py) | passed 2 |
| 回归反例 | 空截止值不可转成无限重复 | [`test_empty_cutoff_does_not_grant_forever`](../tests/test_agent_counterexamples.py) | passed 1 |

## 文件覆盖

| 模块 | 函数 | 节点 |
|---|---:|---|
| `test_agent_counterexamples` | 4 | passed 5 |
| `test_agent_errand` | 6 | passed 13 |
| `test_agent_kernel` | 18 | passed 20 |
| `test_agent_profiles` | 7 | passed 16 |
| `test_agent_replacement` | 6 | passed 8 |
| `test_agent_replay` | 1 | passed 1 |
| `test_attribution` | 5 | passed 5 |
| `test_attribution_entry` | 1 | passed 1 |
| `test_authority` | 14 | passed 20 |
| `test_authority_expert` | 3 | passed 12 |
| `test_consent_erase` | 1 | passed 1 |
| `test_erase_memory` | 2 | passed 4 |
| `test_errand` | 31 | passed 890 |
| `test_errand_check` | 36 | passed 99 |
| `test_errand_form` | 2 | passed 9 |
| `test_errand_ledger` | 9 | passed 9 |
| `test_gateway` | 67 | passed 121 |
| `test_gateway_boundaries` | 17 | passed 27 |
| `test_kept` | 34 | passed 73 |
| `test_memory_old_rows` | 4 | passed 4 |
| `test_models` | 6 | passed 6 |
| `test_name_scan` | 8 | passed 8 |
| `test_pseudonym_order` | 1 | passed 1 |
| `test_schemas` | 3 | passed 15 |
| `test_screen_descriptions` | 16 | passed 33 |
| `test_screen_summaries` | 16 | passed 24 |
| `test_secretary` | 36 | passed 39 |
| `test_secretary_again` | 11 | passed 17 |
| `test_secretary_consent` | 11 | passed 32 |
| `test_secretary_erase` | 39 | passed 40 |
| `test_secretary_erase_late` | 2 | passed 2 |
| `test_secretary_learn` | 8 | passed 50 |
| `test_secretary_memory` | 34 | passed 70 |
| `test_secretary_memos` | 13 | passed 13 |
| `test_secretary_names` | 23 | passed 43 |
| `test_secretary_orders_kept` | 10 | passed 70 |
| `test_secretary_people` | 1 | passed 1 |
| `test_secretary_period` | 22 | passed 84 |
| `test_secretary_proactive` | 68 | passed 74 |
| `test_secretary_revoke` | 8 | passed 12 |
| `test_secretary_ring` | 16 | passed 20 |
| `test_secretary_rules` | 16 | passed 200 |
| `test_secretary_rules_beside` | 10 | passed 54 |
| `test_secretary_sync` | 43 | passed 77 |
| `test_secretary_why` | 1 | passed 1 |
| `test_secretary_wire` | 11 | passed 16 |
| `test_secretary_wordings` | 5 | passed 39 |
| `test_sensitive` | 19 | passed 49 |

合成数据和本地替身不验证真实模型能力、线上协议、用户数据迁移或外部服务。历史需求缺口见[分类清单](history.md)。

## 开发期间的复测记录

当前选集中有 90 个节点至少出现过一次失败或运行错误，均已复测通过。按节点计一次，包含中间接口、夹具、导入环境和实际行为问题。

| 模块 | 曾失败或出错的节点 | 涉及的函数（省略 test_） |
|---|---:|---|
| `test_agent_errand` | 5 | `errand_cannot_replace_existing_state_or_operate_other_tools`、`forgery_and_revocation_before_commit_reject_the_entire_batch`、`memory_stays_local_and_source_erasure_removes_trace`、`profile_cannot_enable_an_unavailable_tool` |
| `test_agent_profiles` | 2 | `default_is_provider_independent` |
| `test_authority` | 7 | `ban_is_enforced_on_cli_and_app`、`no_scope_is_not_silently_enforced`、`twin_tightens_privacy_and_cloud_candidates` |
| `test_errand` | 4 | `do_finishes_what_was_left`、`every_step_goes_to_the_ledger_as_it_happens`、`the_whole_form_in_a_hidden_view`、`words` |
| `test_errand_check` | 11 | `a_harmless_click_after_submitting_does_not_undo_it`、`bad_judgements_are_sent_back_twice_at_most`、`done_needs_evidence_for_every_requirement`、`he_did_not_nod_to_submit`、`not_done_lists_what_is_missing`、`review_page_differs`、`review_page_must_match_what_was_filled`、`review_page_that_matches_is_evidence`、`saved_as_a_draft_is_not_submitted`、`when_he_does_not_want_it_submitted` |
| `test_gateway` | 11 | `a_turn_kept_by_the_words_also_stops_the_topic`、`ask_end_to_end`、`every_question_is_read_once`、`his_grants_decide`、`other_ways_to_say_it_are_searched_too`、`preview_asks_and_writes_nothing`、`the_background_scan_does_not_ask_for_passwords`、`what_the_words_miss_is_asked_first` |
| `test_gateway_boundaries` | 5 | `fact_retry_exhausted_cannot_continue_to_cloud`、`fact_retry_reuses_only_visible_input_and_discards_invalid_materials`、`failed_listing_retry_keeps_the_existing_answer`、`listing_retry_only_selects_references`、`reference_diagnostics_follow_turn_deletion` |
| `test_secretary` | 1 | `without_a_cloud_key_turns_are_answered_here` |
| `test_secretary_again` | 5 | `a_change_sent_again_moves_once`、`nothing_moves_when_he_did_not_ask_for_it`、`one_unclear_item_does_not_take_the_others_with_it`、`sent_again_after_a_failed_turn` |
| `test_secretary_erase_late` | 1 | `a_due_followup_waits_for_the_next_beat` |
| `test_secretary_learn` | 1 | `cancelling_the_same_kind_of_thing` |
| `test_secretary_memory` | 20 | `a_habit_filled_late_does_not_replace_a_newer_one`、`a_value_that_is_not_in_the_line_keeps_it_off_the_cloud`、`cloud_never_sees_memory_values_raw`、`conflict_replaces_and_repeat_adds_a_version`、`file_edits_become_versions_and_nothing_he_wrote_is_lost`、`he_can_see_what_a_line_he_wrote_came_to_manage`、`names_in_what_was_replaced_dropped_or_changed_stay_coded`、`not_quite_the_same_replaces_what_was_there`、`only_his_own_words_go_into_the_extraction_prompt`、`only_one_habit_manages_one_thing`、`page_add`、`said_fact_is_recorded_shown_and_undone`、`what_was_not_filled_yet_stays_off_the_cloud`、`which_of_two_habits_is_the_newer_one`、`without_habits_the_local_prompts_are_unchanged` |
| `test_secretary_memos` | 7 | `a_memo_is_screened_once`、`erased_while_the_followup_asks_the_model`、`erasing_a_memo_takes_what_came_from_it`、`followup_from_a_memo_looks_at_the_memo`、`long_memo_late_and_overdue`、`memo_vector`、`said_at_moves_with_the_segment` |
| `test_secretary_proactive` | 6 | `asked_reminder_is_made_with_the_time_computed_here`、`cancelled_followup_is_context_not_a_veto`、`made_up_time_and_repeats`、`stop_and_a_cut_line_halfway_through_an_answer_written_here`、`two_times_in_one_message_make_two_reminders`、`unclear_time_waits_for_the_next_message` |
| `test_secretary_rules` | 4 | `a_new_line_says_what_stays_as_it_is` |

另外两次模块收集错误涉及 test_schemas 和 test_secretary_orders_kept，两个模块均已恢复并执行。两项旧名称的同文去重测试已改为不同来源与相同来源的幂等回放。旧的 16 项类别词豁免断言已改为核对同样的输入是否全部进入隐私核验。这些旧标识未计入当前节点数。
