# 第一阶段历史用例复核

范围固定在 7c4b6900 的[静态迁移清单](migration.md)中 28 个混合套件、442 个函数，含共享夹具带入的间接命中。按函数名、说明和测试目标分配一项首要处理方式。分类本身不表示执行状态，不修改收集规则。函数名统一省略 test_ 前缀。

| 首要处理方式 | 函数 | 后续处理 |
|---|---:|---|
| 保留业务需求 | 61 | 保留可见结果和真实业务约束 |
| 保留安全、隐私或一致性 | 228 | 保护原断言，优先迁移来源、授权、删除及并发 |
| 重做接口夹具 | 67 | 保留需求，重写输入、协议和验收证据 |
| 旧实现细节 | 11 | 只淘汰对已删实现的强制要求，混合用例先拆分 |
| 旧语义裁决 | 75 | 自然语言表现转后续模型评测，保留权限、对象与范围的确定性约束 |

前三类共 356 个候选需要保留需求并逐项确认接口迁移。部分需求已有新测试覆盖，未建立一一对照前不计为已迁移，也不等同于 356 个功能缺陷。分类不授权删除任何旧测试。完整状态应结合实测节点和[第一阶段已退役目录](retired.json)核对。

尚未整套重放的重点包括跨来源外发约束、删除期间的数据副本、延后输入和重入、旧学习建议及条件偏好。工程报告的少量代表性场景不能替代这些用例。

## 第二阶段迁移记录

本次对 [again](../tests/test_secretary_again.py) 的 11 个、[proactive](../tests/test_secretary_proactive.py) 的 7 个及 [memos](../tests/test_secretary_memos.py) 的 11 个清单函数逐项重写输入或验收证据。下方仍保留第一阶段分类。29 个函数均保留，执行结论见工程报告，未执行节点不能算通过。

- `sent_again_after_a_failed_turn`、`a_change_sent_again_moves_once` 验证同消息重试一次生效。用户另发一条相同内容的消息可以产生第二项任务。`sent_again_after_it_was_changed_elsewhere` 同时检查不回滚和不外发私密改名。
- `stopped_while_it_is_being_worked_out`、`changed_elsewhere_while_it_is_being_worked_out`、`a_change_to_what_it_already_is` 分别检查取消、并发版本和无变化时不写新版本。`two_changes_to_one_reminder_in_a_sentence` 检查同版冲突整批拒绝。复合编辑需由 Agent 重新规划。
- `one_unclear_item_does_not_take_the_others_with_it`、`what_was_missing_is_filled_in_next_turn` 和 `unclear_time_waits_for_the_next_message` 核对提问是否真的送达、原问题及追问是否进入历史、用户补全后是否按提交值执行。
- `nothing_moves_when_he_did_not_ask_for_it` 由 Agent 提交空动作或追问，内核不重复处理否定词。`a_named_day_never_cancels_the_whole_series` 验证明确的单次跳过和后续系列，不再要求程序把整组取消改写成单次跳过。
- `asked_reminder_is_made_with_the_time_computed_here`、`made_up_time_and_repeats`、`two_times_in_one_message_make_two_reminders` 核对结构化时刻、时区、重复截止、同步、脱敏与备注。自然语言里有没有相同字面时间交给后续模型评测。非法时区、歧义时间和无效截止另有契约反例。
- `screening_failure_is_told_once_a_day` 保留后台故障通知、去重和内容脱敏。前台格式错误由新增 `invalid_plan_is_told_and_never_claims_a_write` 单独回放。后台故障采用直接调用通知入口，未证明各任务都会触发此入口。
- `inferred_followup_is_silent_then_checked` 提交带来源段号的时刻，保留推送、已办结和跟进检查。`long_messages_still_fit_the_model` 校验预算内完整输入，超出预算另测明确拒绝，舍弃旧模板的截断标点和固定字数。
- 增加 `cancelled_followup_is_context_not_a_veto` 和 `context_limit_is_explicit_without_inference_or_write`。额外将 `time_libraries_stay_offline` 改为结构化日期和重复计算的离线检查。
- `a_memo_is_screened_once` 保留按原音频和版本去重。`erasing_a_memo_takes_what_came_from_it`、`erased_while_screening` 和 `erased_while_the_followup_asks_the_model` 保留跨派生记录清理、来源隔离、并发中止和推送保护。
- `said_at_moves_with_the_segment` 取消近似原话定位和失配时默认第一段。越界段号返回证据，重新提交有效段号才写入。`followup_is_dated_from_where_it_was_said`、`followups_two_weeks_and_a_month_later` 和 `followup_from_a_memo_looks_at_the_memo` 核对跨午夜的时刻、片段出处和复查上下文。
- `long_memo_late_and_overdue` 校验首次过期拒绝，Agent 根据证据重新提交待澄清项和下一次有效重复，内核不代选时间。给用户的未创建提示仍缺具体过期说明，原时刻和原因可在本机审计中核对，不能视为完整恢复旧版说明。
- `names_go_to_the_local_model` 由结构化名字与原段内容检查同音提示。词典损坏、没有命中时仍能筛选，测试不强制提示词措辞。`memo_vector` 保留旧版手机同步向量，单独核对新版时刻、执行来源和对应提示，其他已归一化的客户端字段不变。

仍使用旧 `items`、`changes` 夹具的套件有 `test_secretary_late`、`test_secretary_orders`、`test_secretary_together` 和 `test_told`。夹具仅在测试中保留。其他文件的迁移进度须按实际改动另行核对，不能按本节处理数直接推断。

## test_consent_erase · 1

[测试源文件](../tests/test_consent_erase.py)

**保留安全、隐私或一致性（1）**　未外发的草稿与已删除提醒一起清理

`an_erased_reminder_leaves_every_copy`

## test_consent_lines · 18

[测试源文件](../tests/test_consent_lines.py)

**保留安全、隐私或一致性（18）**　限制传播覆盖修改前后、派生文字、备忘、办事记录和间接引用

`written_from_a_line_he_said_to_keep_in`、`not_shown_when_he_speaks_of_something_else`、`he_adds_it_to_the_line_later`、`he_took_it_out_of_the_line_first`、`written_from_a_line_not_read_yet`、`a_memo`、`a_held_reminder_does_not_spread`、`what_a_check_said_before`、`a_change_made_with_the_line_in_view`、`an_errand_that_used_the_line`、`an_errand_whose_model_copied_the_line`、`an_errand_that_could_look_up_anything`、`an_errand_whose_model_read_the_line_before_it_changed`、`a_number_alone_is_enough`、`a_day_alone_is_enough`、`a_line_put_in_its_place`、`a_note_that_quotes_the_line`、`a_correction_quotes_the_line_as_it_was`

## test_consent_sources · 63

[测试源文件](../tests/test_consent_sources.py)

**保留安全、隐私或一致性（5）**　首次授权、延迟识别、历史记录和别名的隔离

`said_before_a_cloud_was_configured`、`a_turn_nobody_read_yet`、`what_to_look_for_does_not_come_from_the_reminder_list`、`another_name_for_him_from_a_held_line`、`said_afterwards`

**保留安全、隐私或一致性（13）**　主动消息、CLI、App 修改、备注和跟进继承全部来源约束

`what_the_check_list_made_it_say`、`a_followup_found_by_looking_back`、`a_followup_asked_with_what_he_said_since`、`a_message_goes_by_what_it_was_written_from`、`a_message_that_names_a_source_nobody_knows`、`a_reminder_made_on_the_command_line`、`a_reminder_reworded_before_the_index_caught_up`、`the_reason_he_typed_in_the_app`、`what_he_types_elsewhere_stops_the_grants`、`a_reminder_goes_by_the_turns_that_made_it`、`what_it_says_when_the_time_comes`、`a_followup_comes_from_everything_the_model_was_shown`、`what_the_check_list_says_from_what_may_go`

**保留安全、隐私或一致性（11）**　清单与学习的来源、办事中途输入和未审核授权

`a_line_on_the_check_list_he_said_to_keep_in`、`a_line_on_the_check_list_he_added_it_to`、`a_line_on_the_check_list_he_wrote_wrong`、`a_followup_asked_with_only_what_may_go`、`what_an_unfinished_turn_did`、`a_habit_learned_from_what_he_changed`、`asking_beside_a_line_he_turned_down`、`what_it_says_about_itself`、`an_errand_waits_until_what_he_said_in_it_was_read`、`what_he_puts_in_while_it_works`、`an_errand_he_said_something_in_that_was_never_judged`

**保留安全、隐私或一致性（16）**　口述备忘及其索引、横幅、重算窗口、来源失效

`a_memo_and_the_hour_it_was_in`、`the_hour_while_the_memos_are_transcribed_again`、`an_hour_with_a_memo_nobody_has_read_yet`、`an_hour_with_its_own_window_while_the_segments_are_rebuilt`、`a_memo_he_said_to_keep_in`、`what_came_of_a_memo_that_may_go`、`a_note_about_a_reminder_made_elsewhere`、`the_banner_of_a_reminder`、`the_banner_of_a_reminder_with_no_sources_that_he_reworded`、`the_banner_of_a_memo_and_of_what_it_was_sent_again_as`、`the_banner_of_an_answer_from_something_said_elsewhere`、`the_banner_of_an_answer_the_cloud_gave`、`the_mac_is_told_what_to_write_about_a_reminder`、`its_own_window_recorded_before`、`a_window_that_only_looks_like_its_own`、`what_it_said_from_something_erased_since`

**保留安全、隐私或一致性（18）**　重述、替换、跨文件迁移、旧来源冲突与历史删除

`saying_it_again_adds_a_source`、`a_held_line_he_may_want_taken_back`、`a_new_line_that_borrows_from_a_held_one`、`a_reminder_changed_with_words_of_another`、`the_ones_he_may_have_meant`、`the_day_of_the_one_before`、`a_reminder_worded_with_a_habit`、`a_note_copied_from_an_unfinished_turn`、`the_line_that_took_its_place`、`a_line_he_wrote_himself_has_no_source`、`a_line_cut_into_the_other_file`、`a_line_that_comes_back_in_the_other_file_much_later`、`a_line_that_two_old_ones_match`、`a_line_whose_old_one_was_erased`、`a_line_he_changed_on_the_way`、`the_same_words_put_somewhere_else`、`an_ordinary_line_moved_is_still_sent`、`a_corrected_line_keeps_where_the_old_one_was_said`

## test_erase_everything · 1

[测试源文件](../tests/test_erase_everything.py)

**保留安全、隐私或一致性（1）**　全量删除后投影、缓存及恢复流程不得让内容复现

`nothing_is_left_and_nothing_comes_back`

## test_erase_memory · 12

[测试源文件](../tests/test_erase_memory.py)

**保留安全、隐私或一致性（12）**　记忆撤销、已学偏好、关联问题、转义和办事记录的删除闭包

`the_turn_where_he_undid_it_forgets_it_too`、`the_turn_where_he_was_asked_about_it_forgets_it_too`、`the_undo_said_again_forgets_it_too`、`a_turn_in_flight_that_undid_an_erased_line_stops_working`、`a_learned_habit_he_moved_is_named_in_the_preview`、`what_was_set_by_a_habit_does_not_keep_its_words`、`a_choice_the_model_made_by_a_habit_goes_with_it`、`a_choice_made_by_the_line_he_rewrote_stays`、`the_question_it_was_learned_from_goes_with_it`、`a_question_with_the_same_words_goes_with_it`、`a_line_with_quotes_or_backslashes`、`a_line_he_said_in_an_errand_and_rewrote_later`

## test_erase_told · 5

[测试源文件](../tests/test_erase_told.py)

**保留安全、隐私或一致性（5）**　预演、引用链、保留独立来源与级联删除

`an_errand_that_quotes_an_erased_record_is_named`、`a_reminder_asked_for_again_elsewhere_stays`、`a_reminder_goes_when_the_other_place_goes_too_or_it_is_over`、`a_conversation_quoted_elsewhere_is_counted`、`a_time_window_says_which_conversations_it_leaves`

## test_gateway_lookup · 3

[测试源文件](../tests/test_gateway_lookup.py)

**重做接口夹具（1）**　从引用证据核对发言者，移除对旧分行器输出的要求

`one_cannot_speak_for_another_inside_a_message`

**保留业务需求（2）**　全天事件日期不可跨日，错误日期保留明确错误

`an_all_day_event_stays_on_its_own_day`、`a_day_that_is_not_a_date_is_not_taken_apart`

## test_secretary_again · 11

[测试源文件](../tests/test_secretary_again.py)

**保留安全、隐私或一致性（6）**　重试、并发修改、停止和目标已满足时不能重复提交

`sent_again_after_a_failed_turn`、`sent_again_after_it_was_changed_elsewhere`、`a_change_sent_again_moves_once`、`stopped_while_it_is_being_worked_out`、`changed_elsewhere_while_it_is_being_worked_out`、`a_change_to_what_it_already_is`

**保留业务需求（2）**　明确项可执行，缺参数的项可下一轮补全

`one_unclear_item_does_not_take_the_others_with_it`、`what_was_missing_is_filled_in_next_turn`

**旧语义裁决（2）**　由 Agent 决定是否已请求变更及单次范围，另验内核严格执行 scope

`nothing_moves_when_he_did_not_ask_for_it`、`a_named_day_never_cancels_the_whole_series`

**重做接口夹具（1）**　同一目标多次编辑要保留原子性，迁为冲突与重规划检查

`two_changes_to_one_reminder_in_a_sentence`

## test_secretary_consent · 10

[测试源文件](../tests/test_secretary_consent.py)

**保留安全、隐私或一致性（10）**　隐私判断失败、拒绝后派生内容、记忆和检索结果的外发边界

`not_remembered_when_the_look_fails`、`what_he_tells_it_to_remember_is_looked_at_as_it_is_written`、`a_reminder_finished_in_the_next_turn`、`a_reminder_finished_after_he_said_no`、`changing_a_reminder_made_in_a_held_turn`、`a_fact_said_in_a_held_turn`、`what_was_remembered_after_he_said_no`、`a_habit_said_in_a_held_turn`、`reminders_found_by_searching`、`erasing_the_memo_wipes_what_was_private_about_its_reminder`

## test_secretary_decisions · 6

[测试源文件](../tests/test_secretary_decisions.py)

**保留业务需求（3）**　用户可见的执行来源和结果须可追溯

`asked_reminder_decisions_and_the_turn_explained`、`followup_decisions_closed_and_held`、`memo_asked_and_heard_are_told_apart`

**旧语义裁决（1）**　口述来源由明确 origin 与片段决定，移除程序猜测语义的要求

`memo_origin_is_decided_by_code`

**保留安全、隐私或一致性（2）**　决定记录随来源删除且不进通用搜索

`decisions_go_with_the_conversation_turns_memo_and_check`、`decisions_stay_out_of_search`

## test_secretary_erase_late · 8

[测试源文件](../tests/test_secretary_erase_late.py)

**保留安全、隐私或一致性（8）**　删除中的重试、撤权、重复写入、待发消息和撤销

`a_followup_is_looked_for_again`、`a_change_is_read_again_and_still_made`、`changes_already_made_are_not_made_twice`、`a_due_followup_waits_for_the_next_beat`、`a_habit_is_not_drafted_from_an_erased_change`、`the_question_about_a_habit_is_not_asked_once_it_is_gone`、`an_interrupted_turn_is_closed_without_what_was_erased`、`undoing_a_change_that_is_gone`

## test_secretary_intake · 3

[测试源文件](../tests/test_secretary_intake.py)

**保留业务需求（2）**　保留原始提交时间进入 Agent 上下文

`a_message_written_offline_counts_from_when_he_wrote_it`、`a_message_started_again_keeps_its_time`

**保留安全、隐私或一致性（1）**　停止后不可继续提交记忆

`stop_cuts_the_remembering`

## test_secretary_late · 10

[测试源文件](../tests/test_secretary_late.py)

**重做接口夹具（5）**　晚到输入改用说话时刻、片段时间、历史和显式计划

`said_three_hours_ago_in_a_chat`、`said_three_hours_ago_in_a_memo`、`a_follow_up_from_words_that_came_late_is_asked_anyway`、`what_he_said_right_after_counts_even_if_it_came_first`、`two_messages_kept_back_together`

**保留安全、隐私或一致性（5）**　移动、跳过、取消和触发之间的并发及版本条件

`an_occurrence_that_has_passed_is_not_changed_nor_is_the_next_one`、`an_occurrence_that_has_not_rung_yet_is_skipped`、`ringing_while_the_message_is_being_read`、`later_changes_win_over_words_that_came_late`、`cancelling_a_single_one_that_has_rung_since`

## test_secretary_learn · 55

[测试源文件](../tests/test_secretary_learn.py)

**保留业务需求（18）**　改期、范围、多事项、澄清及同一提醒的独立编辑需求

`the_rest_stays_as_it_is_is_no_question`、`just_this_once_of_a_repeated_one`、`a_new_request_never_moves_the_old_reminder`、`a_change_still_moves_it`、`the_hour_he_adds_belongs_to_the_same_reminder`、`once_and_from_now_on_in_one_message_each_keep_their_own`、`the_same_hour_does_not_mix_up_two_reminders`、`only_the_one_he_called_once_is_not_counted`、`once_and_from_now_on_for_the_same_reminder`、`the_rest_left_open_is_asked_about`、`chat_reword_keeps_the_reminder_and_only_changes_its_text`、`chat_reword_and_retime_in_one_message_undo_separately`、`chat_reword_of_a_repeating_reminder_and_of_a_followup`、`chat_retime_of_a_repeating_reminder_changes_every_time`、`chat_retime_and_skip_only_this_time`、`the_clear_part_is_done_now_and_the_rest_waits_for_his_word`、`chat_changes_a_reminder_from_another_conversation`、`pending_time_waits_for_the_change`

**保留安全、隐私或一致性（14）**　防重、身份、确认绑定、撤销、额度和删除

`the_same_request_twice_is_one_reminder`、`app_changes_become_corrections_on_the_decision`、`chat_cancel_retime_undo_and_the_undo_button`、`a_message_that_changes_a_reminder_does_not_build_it_again`、`erasing_the_turn_the_memo_or_the_conversation_takes_the_rewording`、`chat_undo_of_a_recorded_entry`、`changing_the_same_one_twice_is_one_change`、`one_yes_after_two_questions_moves_neither`、`a_yes_said_later_or_elsewhere_is_not_an_answer`、`erasing_an_earlier_change_takes_the_question_that_quoted_it`、`what_is_already_written_down_is_not_written_twice`、`learn_respects_the_daily_count`、`cancelled_followup_is_not_made_again`、`erase_takes_corrections_and_learns_and_says_where_an_entry_was_said`

**旧语义裁决（4）**　不再由程序用同文、指代或近似程度判定对象和强制确认

`another_daily_time_is_not_a_second_daily_reminder`、`what_counts_as_mentioning`、`two_reminders_that_fit_his_words_equally`、`that_one_is_only_what_the_exchange_before_recorded`

**旧实现细节（4）**　淘汰固定候选数、二次识别器、旧提示词逐字及旧协议断言

`a_message_that_mentions_a_reminder_is_looked_at`、`the_list_of_reminders_is_capped`、`without_habit_rules_or_cancellations_prompts_are_unchanged`、`correct_prompt_and_checks`

**重做接口夹具（15）**　以结构化规划和原决定证据验证学习、偏好、时刻及解释

`which_one_is_only_once_is_asked_when_he_did_not_say`、`a_reason_makes_a_proposal_and_a_yes_makes_a_habit`、`two_moved_alike_make_a_rule`、`a_move_the_program_has_no_default_for_is_not_asked`、`what_he_turned_down_is_not_asked_again`、`an_open_card_only_holds_back_the_next_one`、`cancelling_the_same_kind_of_thing`、`a_habit_whose_times_he_keeps_changing`、`a_typed_answer_right_after_the_question`、`no_to_a_kind_covers_every_time`、`habits_govern_the_default_clock`、`deadline_reminders_and_the_lead_habit`、`weekly_number`、`followup_time_from_the_habit`、`followup_habit_in_chat_and_in_a_memo`

## test_secretary_learn_scope · 39

[测试源文件](../tests/test_secretary_learn_scope.py)

**重做接口夹具（22）**　在明确的建议、证据及适用范围上验证已有学习行为，保留误归纳反例

`two_things_of_one_kind_make_one_line_about_that_kind`、`only_the_days_he_changed_it_on`、`things_of_no_one_kind_are_never_put_together`、`one_thing_is_never_called_a_kind`、`near_is_not_equal_and_the_order_does_not_matter`、`the_order_does_not_matter_for_a_kind_either`、`he_changed_his_mind_since`、`what_it_learns_does_not_hang_on_the_words_shown`、`a_reason_asks_about_that_one_thing`、`a_no_covers_that_thing_on_every_day_and_at_every_time`、`a_no_to_a_kind_leaves_the_single_things`、`yes_moves_only_the_watering_on_that_day`、`the_same_on_other_days_adds_those_days`、`an_exception_for_the_one_thing_he_changed`、`correcting_a_habit_on_weekends_offers_an_exception`、`the_habit_that_set_it_is_not_the_one_that_lost`、`the_card_says_what_the_other_days_really_follow`、`changed_to_different_hours_the_habit_itself_is_asked_about`、`rewording_the_habit_replaces_it_only_when_it_is_read`、`a_dated_line_typed_on_the_card`、`more_of_the_same_on_other_days_widens_it`、`a_cancelled_follow_up_is_about_that_one_thing`

**保留安全、隐私或一致性（17）**　不可扩大授权、覆盖用户较新修改、重复提交或复现已删除来源

`what_he_limited_is_not_asked_now_and_never_counts_as_always`、`a_condition_is_not_lost_whenever_it_is_looked_at`、`a_condition_on_one_of_two_things_makes_no_kind`、`only_this_time_said_twice_is_not_asked_either_time`、`what_he_ruled_himself_in_that_sentence_is_not_asked`、`undone_while_the_model_was_thinking`、`a_line_he_set_himself_is_not_traded_for_a_learned_one`、`only_this_time_keeps_the_default`、`the_wide_rule_he_writes_himself_holds_until_he_changes_it`、`a_yes_replaces_only_what_the_card_showed`、`an_answer_about_a_line_he_rewrote_since_leaves_it`、`an_edit_that_ends_does_not_cost_the_lasting_one`、`a_line_whose_days_are_over_is_not_noted`、`erasing_the_habit_takes_the_question_that_quoted_it`、`erasing_a_reminder_takes_what_was_learned_from_seeing_it`、`erasing_what_it_was_shown_keeps_the_mark_that_it_was_its_mistake`、`two_changes_at_the_same_moment_make_one_question`

## test_secretary_memos · 11

[测试源文件](../tests/test_secretary_memos.py)

**保留安全、隐私或一致性（4）**　转写防重、处理中删除和关联跟进清理

`a_memo_is_screened_once`、`erasing_a_memo_takes_what_came_from_it`、`erased_while_screening`、`erased_while_the_followup_asks_the_model`

**保留业务需求（5）**　时段位置、引用片段、长输入及本机姓名处理

`long_memo_late_and_overdue`、`followup_from_a_memo_looks_at_the_memo`、`followup_is_dated_from_where_it_was_said`、`followups_two_weeks_and_a_month_later`、`names_go_to_the_local_model`

**旧实现细节（1）**　旧定位助手退出，来源时刻改由片段编号核验

`said_at_moves_with_the_segment`

**重做接口夹具（1）**　迁移向量输入和当前 Memo 输出结构，保留端到端同步验证

`memo_vector`

## test_secretary_orders · 62

[测试源文件](../tests/test_secretary_orders.py)

**旧语义裁决（45）**　自然语言的时间、对象、指代、语气和例外转为后续模型任务，删除旧仲裁要求

`so_long_ahead_is_worked_out_here`、`the_second_thing_takes_the_day_of_the_first`、`morning_or_evening_when_it_comes_out_earlier_than_the_one_before`、`again_after_a_reminder_on_another_day`、`a_memo_asks_when_it_can_be_read_two_ways`、`a_memo_with_two_things_and_one_day`、`a_day_left_out_of_a_repeating_one`、`not_an_order_to_cancel`、`never_mind_may_be_about_the_change_and_not_the_reminder`、`not_an_order_to_remind`、`the_model_says_he_went_on_to_take_it_back`、`the_day_he_named_belongs_to_the_other_one`、`the_same_words_the_day_after`、`a_day_that_has_just_passed_is_asked_about_and_another_year_is_shown`、`the_model_says_a_memo_went_on_to_take_it_back`、`what_he_does_not_name_is_what_was_just_talked_about`、`the_one_that_was_just_cancelled_is_what_he_means`、`the_one_that_has_just_rung_is_what_he_means`、`the_one_he_was_asked_about_needs_no_name`、`all_of_them_is_more_than_the_one_just_built`、`words_in_an_answer_do_not_make_it_the_one_he_means`、`what_is_on_record_settles_it_whatever_the_answer_says`、`what_the_record_leaves_when_the_model_names_none`、`another_one_he_names_is_not_the_one_just_spoken_of`、`one_he_names_to_keep_is_not_asked_about`、`the_rest_never_holds_the_one_he_names`、`a_short_name_beside_an_order_for_two`、`a_name_the_model_wrote_down_as_the_reason_still_counts`、`the_name_of_another_one_beside_an_order_does_not_stop_it`、`the_one_he_names_needs_no_record`、`only_the_record_says_which_ones_he_means`、`the_order_of_the_reminders_does_not_matter`、`words_that_fit_three_reminders_mean_the_one_on_record`、`one_old_reminder_is_asked_about_and_his_yes_counts`、`two_made_one_after_the_other_are_those_two`、`several_he_spoke_of_are_asked_about_together`、`a_set_that_was_asked_about_and_passed_is_shown_again`、`what_a_memo_message_showed_him_is_what_he_means`、`the_one_that_was_listed_is_what_he_means`、`the_rest_are_those_that_were_listed_and_he_left_alone`、`the_rest_made_here_beside_one_that_was_only_mentioned`、`a_short_answer_settles_the_question_he_was_asked`、`a_choice_only_the_model_can_tell_is_shown_first`、`an_answer_is_worked_out_like_any_other_change`、`the_day_before_and_one_more_thing_to_bring`

**保留业务需求（9）**　静默时段、历史可见性、明确清单与已展示内容

`a_follow_up_moved_into_the_quiet_hours_says_when_it_will_be_asked`、`words_that_came_late_point_at_what_was_talked_about_when_he_said_them`、`the_one_that_has_just_rung_elsewhere_is_shown_to_the_model`、`the_answer_is_told_when_nothing_was_changed`、`a_follow_up_he_never_saw_is_not_what_he_means`、`a_follow_up_he_never_saw_beside_one_he_asked_for`、`the_program_writes_the_list_and_keeps_which_ones`、`a_question_passed_by_another_subject_no_longer_acts_by_itself`、`a_question_he_never_saw_is_not_open`

**保留安全、隐私或一致性（5）**　并发去重、独立对象、重复请求及未完成轮次

`a_memo_and_a_chat_do_not_build_the_same_one_twice`、`the_failed_turn_with_the_same_words_is_not_the_last_thing_he_said`、`the_same_change_written_twice_is_done_once`、`two_with_the_same_name_and_time_are_two`、`an_answer_sent_twice_counts_once`

**旧实现细节（3）**　固定一天阈值、回答调用次数和旧提示词字节要求

`only_what_rang_within_a_day_has_just_rung`、`only_the_question_and_no_model_is_asked_to_say_it`、`without_an_open_question_the_prompt_is_as_it_was`

## test_secretary_orders_kept · 5

[测试源文件](../tests/test_secretary_orders_kept.py)

**旧实现细节（1）**　移除关键词定位器依赖，禁令保留独立安全检查

`where_it_has_to_ask`

**保留安全、隐私或一致性（3）**　不得弱化既有禁止时段、通过办事解除限制或错误合并不同范围

`when_an_hour_loosens_what_he_forbade`、`nothing_is_lifted_during_an_errand`、`when_two_prohibitions_are_one`

**重做接口夹具（1）**　用显式版本与有效期验证更正和变更

`wrong_from_the_start_or_changed_since`

## test_secretary_people · 1

[测试源文件](../tests/test_secretary_people.py)

**旧语义裁决（1）**　人员同一性及原话相似度归 Agent，保留对象 ID 核验

`the_same_thing_said_of_the_same_person`

## test_secretary_period · 18

[测试源文件](../tests/test_secretary_period.py)

**旧语义裁决（3）**　不以原话猜日期或自动替用户选替换对象

`the_answer_about_the_day`、`the_model_did_not_point_at_the_old_one`、`two_old_ones_fit_the_new_one`

**保留安全、隐私或一致性（14）**　分期生效的替换、撤销、跨端重复、删除和旧版本保留

`a_change_that_starts_later`、`the_change_is_called_off_or_put_off`、`the_new_one_is_erased`、`sent_twice`、`changed_again_before_it_started`、`two_lines_of_one_change_are_edited_in_one_save`、`the_second_change_is_taken_back`、`the_coming_change_is_called_off`、`the_day_it_starts_is_moved`、`the_same_change_said_again_elsewhere`、`a_finished_change_said_again_elsewhere`、`changed_now_while_another_change_is_coming`、`the_coming_one_is_taken_back_after_another_change`、`the_middle_change_is_taken_back`

**保留业务需求（1）**　延期中的后续澄清继续展示现况

`the_coming_one_is_asked_about_after_other_talk`

## test_secretary_proactive · 7

[测试源文件](../tests/test_secretary_proactive.py)

**重做接口夹具（5）**　以结构化时刻、预算与澄清计划替代旧时间解析流程

`asked_reminder_is_made_with_the_time_computed_here`、`unclear_time_waits_for_the_next_message`、`made_up_time_and_repeats`、`two_times_in_one_message_make_two_reminders`、`long_messages_still_fit_the_model`

**保留业务需求（2）**　失败通知及跟进调度

`screening_failure_is_told_once_a_day`、`inferred_followup_is_silent_then_checked`

## test_secretary_rules_beside · 11

[测试源文件](../tests/test_secretary_rules_beside.py)

**旧语义裁决（5）**　模型对条件的理解不再交给程序二次裁决

`a_condition_the_model_called_unrelated_is_asked_again`、`a_reason_is_said_to_be_taken_as_one`、`a_condition_in_its_own_sentence_is_not_another_matter`、`a_condition_written_by_hand_is_asked_again_too`、`another_matter_in_the_message_does_not_stop_a_rule`

**保留安全、隐私或一致性（4）**　条件、例外和独立禁令均不可静默丢失

`an_order_with_a_clock_is_never_dropped`、`an_exception_behind_the_rule_is_never_lost`、`a_prohibition_in_its_own_sentence_is_kept_whatever_it_is_called`、`a_new_default_replaces_the_old_one_with_exceptions`

**旧实现细节（1）**　删除强制由程序代写整条回答的断言

`the_programs_words_are_the_whole_answer_when_nothing_else_is_asked`

**保留业务需求（1）**　混合请求的其他部分仍要回答

`another_request_beside_it_is_still_answered`

## test_secretary_scope · 23

[测试源文件](../tests/test_secretary_scope.py)

**保留安全、隐私或一致性（8）**　本机可见性、范围、过期版本、条件丢失和擦除历史

`a_topic_that_may_name_a_person_holds_only_where_he_says_it_again`、`a_line_kept_from_the_cloud_is_still_asked_about_here`、`the_same_scope_replaces_and_another_scope_stays`、`a_line_changed_since_was_not_looked_at`、`a_condition_the_model_dropped_is_not_taken`、`narrowing_the_line_on_the_card`、`a_line_erased_while_the_memo_is_half_done`、`erasing_a_line_takes_the_reasons_that_quoted_it`

**保留业务需求（7）**　保留周期、有效日期、例外及多入口一致性

`a_default_and_its_exception_are_both_in_force`、`one_spoken_repeat_stays_one_thing`、`a_line_with_an_exclusion`、`an_exception_until_a_date_ends_by_itself`、`a_default_that_starts_later_counts_for_what_is_due_after_it`、`a_repeating_reminder_with_different_hours_becomes_one_for_each`、`a_voice_memo_uses_the_same_field`

**旧语义裁决（8）**　替代程序内置的优先顺序、默认时间和按事项猜测范围

`cannot_tell_means_the_default_and_he_is_told`、`of_two_equally_narrow_lines_the_one_said_later_counts`、`the_reason_a_line_lost_is_about_the_line_that_counted`、`it_is_only_said_when_the_answer_would_change_the_time`、`a_deadline_nearer_than_his_lead`、`moving_it_to_another_day_uses_what_was_answered_before`、`the_lead_before_a_deadline_by_kind_of_thing`、`a_followup_by_kind_of_thing_and_by_day`

## test_secretary_steps · 15

[测试源文件](../tests/test_secretary_steps.py)

**保留安全、隐私或一致性（6）**　分步提交、重启去重和删除时状态一致

`the_second_step_failing_keeps_what_the_first_made`、`the_model_going_down_halfway`、`stopping_between_two_steps`、`a_half_screened_memo_sent_again_with_the_same_recording`、`erasing_a_half_screened_memo`、`the_same_thing_said_in_two_memos`

**保留业务需求（8）**　独立失败隔离、恢复、队列与未完成事项可见性

`a_step_that_works_the_second_time`、`one_memo_the_model_refuses_does_not_hold_up_the_rest`、`only_one_part_of_a_long_memo_fails`、`one_errand_line_that_cannot_be_read`、`follow_ups_wait_for_the_model`、`one_broken_answer_does_not_lose_a_follow_up`、`old_rung_reminders_do_not_hide_what_is_waiting`、`one_change_that_cannot_be_asked_about_does_not_hold_up_the_rest`

**重做接口夹具（1）**　用片段和结构化时刻核对多事项

`other_times_in_the_memo_are_not_this_ones`

## test_secretary_together · 12

[测试源文件](../tests/test_secretary_together.py)

**保留安全、隐私或一致性（12）**　擦除并发、待发副本、重复授权、办事和撤销的完整性

`what_an_unanswered_turn_did_is_still_said`、`the_last_line_of_a_memo_is_still_said`、`only_the_step_that_was_running_is_done_again`、`a_change_made_before_the_erase_is_not_made_again`、`a_turn_stopped_by_an_erase_says_what_it_did`、`a_waiting_memo_holds_nothing_of_what_was_erased`、`erasing_a_memo_halfway_clears_its_steps`、`erasing_an_errand_clears_its_step`、`saying_it_again_still_goes_to_the_cloud`、`remembering_it_again_still_goes_to_the_cloud`、`a_reminder_from_a_held_turn_stays_held_when_said_again`、`undoing_a_change_made_on_the_page`

## test_secretary_why · 24

[测试源文件](../tests/test_secretary_why.py)

**重做接口夹具（15）**　从执行记录给出解释，迁移旧提示词、候选与模型响应

`what_would_change_it_is_what_was_missing`、`the_way_to_change_it_is_the_default_that_was_used_not_the_hour_it_rings`、`a_habit_that_was_not_used_says_so`、`why_at_that_hour`、`why_it_was_not_done`、`what_he_may_be_asking_about`、`what_he_tells_after_asking_is_looked_at_again`、`what_he_says_of_himself_is_kept_whether_or_not_it_is_changed`、`an_order_right_after_the_reason_is_carried_out`、`without_a_cloud`、`the_answer_to_which_one_is_looked_up`、`the_program_writes_which_one_and_who_decided`、`asking_why_what_he_said_in_a_memo_was_not_built`、`what_is_over_has_nothing_to_change`、`the_reason_shows_as_evidence`

**旧语义裁决（4）**　由 Agent 决定追问、解释对象及是否执行操作

`two_that_fit_are_asked_and_none_is_told_plainly`、`not_wanted_after_a_reason`、`after_a_why_about_something_else_nothing_moves`、`a_why_about_the_world_is_an_ordinary_question`

**旧实现细节（1）**　不要求两个固定模型请求必须并发

`it_is_asked_beside_the_planning_step`

**保留安全、隐私或一致性（4）**　只引用真实决定，不泄露已删依据，不误删无关解释

`every_line_says_who_decided_from_the_record`、`a_forgotten_line_leaves_the_reasons_too`、`erasing_a_short_line_leaves_other_reasons`、`a_reason_erased_while_he_waits`

## test_secretary_wordings · 3

[测试源文件](../tests/test_secretary_wordings.py)

**保留业务需求（1）**　偏好及时可见并原样执行排程

`the_next_reminder_follows_a_clear_order_at_once`

**旧语义裁决（2）**　把误读范围和遗漏条件留给模型评测，禁令另有安全义务

`a_scope_he_never_said_is_seen`、`a_lost_condition_is_seen`

## test_told · 5

[测试源文件](../tests/test_told.py)

**保留安全、隐私或一致性（5）**　中途失败及取消后真实回执、部分成功与重试去重

`a_turn_that_did_only_some_of_it_says_so`、`what_was_left_the_first_time_is_still_left_when_he_repeats_it`、`an_unanswered_turn_that_did_it_does_not_ask_him_to_repeat`、`the_mac_waits_until_it_is_known_what_was_done`、`what_a_turn_he_stopped_had_done_is_told_by_itself`
