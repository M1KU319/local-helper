# 秘书测试迁移清单

当前工作树按 AST 扫描 tests 下的 Python 文件，共 2425 个模块级测试函数。按函数计一次，参数化未展开。按名称追踪直接调用及跨文件导入的助手函数，未运行测试。

共 442 个函数需要复核，分布在 28 个文件中。188 个直接命中，254 个只经助手调用命中。90 个涉及缺失接口，49 个同时使用新旧夹具。以上计数存在交集。动态分发、隐式 fixture、类方法与故意提交畸形输出的反例需要人工判断。

## 已接入新协议

以下范围使用结构化动作、内核回放或新模型配置，已排除同时命中旧接口的函数。其余未命中项不自动算作已迁移。

| 文件 | 函数数 | 定义行 |
|---|---:|---|
| [test_agent_counterexamples.py](../tests/test_agent_counterexamples.py) | 4 | 11, 17, 37, 49 |
| [test_agent_errand.py](../tests/test_agent_errand.py) | 5 | 27, 52, 76, 88, 105 |
| [test_agent_kernel.py](../tests/test_agent_kernel.py) | 18 | 46, 65, 89, 104, 118, 134, 152, 165, 182, 195, 212, 231, 249, 265, 277, 286, 315, 323 |
| [test_agent_profiles.py](../tests/test_agent_profiles.py) | 7 | 15, 20, 26, 61, 75, 81, 97 |
| [test_agent_replay.py](../tests/test_agent_replay.py) | 2 | 28, 57 |
| [test_consent_erase.py](../tests/test_consent_erase.py) | 3 | 175, 193, 454 |
| [test_dictionary.py](../tests/test_dictionary.py) | 1 | 183 |
| [test_erase_memory.py](../tests/test_erase_memory.py) | 24 | 62, 84, 150, 163, 242, 258, 275, 293, 310, 324, 340, 363, 390, 405, 422, 435, 447, 477, 507, 534, 552, 639, 685, 737 |
| [test_memory_old_rows.py](../tests/test_memory_old_rows.py) | 4 | 70, 93, 113, 138 |
| [test_secretary_consent.py](../tests/test_secretary_consent.py) | 1 | 545 |
| [test_secretary_erase.py](../tests/test_secretary_erase.py) | 11 | 63, 96, 114, 226, 896, 946, 966, 1002, 1012, 1041, 1061 |
| [test_secretary_learn.py](../tests/test_secretary_learn.py) | 3 | 360, 387, 1580 |
| [test_secretary_memory.py](../tests/test_secretary_memory.py) | 21 | 125, 171, 212, 232, 284, 328, 363, 411, 440, 516, 536, 573, 611, 636, 675, 713, 826, 837, 898, 915, 1016 |
| [test_secretary_names.py](../tests/test_secretary_names.py) | 1 | 412 |
| [test_secretary_orders_kept.py](../tests/test_secretary_orders_kept.py) | 46 | 108, 126, 144, 157, 171, 179, 204, 218, 234, 246, 262, 280, 297, 310, 320, 361, 371, 387, 397, 412, 427, 445, 455, 466, 478, 491, 497, 503, 513, 523, 540, 551, 557, 575, 608, 621, 635, 642, 657, 668, 681, 691, 703, 714, 722, 770 |
| [test_secretary_people.py](../tests/test_secretary_people.py) | 5 | 70, 81, 87, 97, 111 |
| [test_secretary_period.py](../tests/test_secretary_period.py) | 5 | 317, 326, 334, 347, 365 |
| [test_secretary_rules.py](../tests/test_secretary_rules.py) | 5 | 221, 230, 236, 243, 289 |
| [test_secretary_rules_beside.py](../tests/test_secretary_rules_beside.py) | 18 | 52, 62, 134, 146, 161, 224, 242, 250, 257, 265, 272, 285, 309, 323, 335, 349, 355, 366 |
| [test_secretary_why.py](../tests/test_secretary_why.py) | 2 | 89, 786 |
| [test_secretary_wordings.py](../tests/test_secretary_wordings.py) | 3 | 35, 65, 90 |

## 仍需复核

优先处理缺失接口和仍写入旧指令的共享夹具。旧的 local.remind、local.remember、local.correct 或 ASKED、CORRECT、REMEMBER 等注入无法决定 Plan.actions。Followup 表示缺少 segment 的旧跟进结构，Memo/Asked 表示仍输出旧提醒字段。表内列出测试定义行，括号内为仅经助手命中的个数。

| 文件 | 总数（间接） | 测试定义行 | 检出信号 |
|---|---:|---|---|
| [test_consent_erase.py](../tests/test_consent_erase.py) | 1（1） | 83 | CORRECT, local.correct |
| [test_consent_lines.py](../tests/test_consent_lines.py) | 18（12） | 94, 105, 122, 142, 153, 191, 209, 227, 268, 301, 336, 361, 381, 400, 419, 448, 472, 494 | ASKED, CORRECT, Followup, Memo/Asked, REMEMBER, local.correct, local.remember, local.remind |
| [test_consent_sources.py](../tests/test_consent_sources.py) | 63（38） | 98, 121, 306, 338, 356, 475, 490, 500, 523, 536, 569, 586, 609, 631, 667, 688, 717, 743, 769, 788, 930, 944, 963, 980, 1015, 1037, 1064, 1084, 1100, 1147, 1171, 1193, 1210, 1221, 1241, 1258, 1289, 1327, 1347, 1375, 1393, 1424, 1507, 1520, 1530, 1559, 1581, 1598, 1620, 1640, 1674, 1693, 1707, 1734, 1748, 1945, 1958, 1973, 1990, 2000, 2013, 2029, 2046 | ASKED, CORRECT, Followup, Memo/Asked, REMEMBER, local.correct, local.remember, local.remind, remember.QUIET |
| [test_erase_everything.py](../tests/test_erase_everything.py) | 1（0） | 177 | ASKED, Followup, Memo/Asked, REMEMBER, local.remember, local.remind |
| [test_erase_memory.py](../tests/test_erase_memory.py) | 12（5） | 96, 124, 137, 177, 487, 574, 610, 624, 650, 669, 698, 752 | ASKED, CORRECT, Followup, Memo/Asked, REMEMBER, local.correct, local.remind |
| [test_erase_told.py](../tests/test_erase_told.py) | 5（5） | 57, 112, 140, 158, 182 | ASKED, CORRECT, Memo/Asked, local.correct, local.remind |
| [test_gateway_lookup.py](../tests/test_gateway_lookup.py) | 3（0） | 535, 617, 649 | gateway.OUTSIDE, gateway.chat_lines |
| [test_secretary_again.py](../tests/test_secretary_again.py) | 11（0） | 73, 92, 114, 131, 152, 163, 183, 194, 212, 225, 243 | ASKED, CORRECT, Memo/Asked, local.correct, local.remind, when.repeating |
| [test_secretary_consent.py](../tests/test_secretary_consent.py) | 10（6） | 459, 485, 1164, 1182, 1197, 1229, 1252, 1265, 1279, 1995 | ASKED, CORRECT, Memo/Asked, REMEMBER, local.correct, local.remember, local.remind |
| [test_secretary_decisions.py](../tests/test_secretary_decisions.py) | 6（0） | 52, 154, 243, 288, 302, 356 | ASKED, Followup, Memo/Asked, local.remind, memos.PROMPT_VERSION, memos.origin_of |
| [test_secretary_erase_late.py](../tests/test_secretary_erase_late.py) | 8（3） | 123, 149, 164, 215, 261, 275, 361, 389 | ASKED, CORRECT, Followup, Memo/Asked, correct.Fix, correct.NOT_CHECKED, local.correct, local.remind |
| [test_secretary_intake.py](../tests/test_secretary_intake.py) | 3（0） | 244, 293, 445 | ASKED, Memo/Asked, REMEMBER, local.remember |
| [test_secretary_late.py](../tests/test_secretary_late.py) | 10（4） | 47, 65, 81, 92, 130, 142, 152, 173, 184, 195 | ASKED, CORRECT, Followup, Memo/Asked, correct.as_of, correct.targets, local.correct, local.remind, when.repeating |
| [test_secretary_learn.py](../tests/test_secretary_learn.py) | 55（38） | 105, 120, 148, 159, 167, 176, 183, 207, 225, 236, 246, 257, 268, 318, 408, 462, 501, 526, 543, 572, 604, 630, 660, 682, 686, 738, 753, 772, 789, 843, 869, 934, 965, 986, 998, 1007, 1031, 1052, 1097, 1128, 1145, 1158, 1250, 1285, 1307, 1340, 1357, 1391, 1485, 1524, 1564, 1615, 1750, 1795, 1855 | ASKED, CORRECT, Followup, Memo/Asked, REMEMBER, correct.NOTHING_DONE, correct.Near, correct.WORDS, correct.check, correct.mentions, correct.prompt, correct.rivals, correct.waiting, followups.INFER, followups.INFER_H, followups.INFER_VERSION, followups.check_same, local.correct, local.remind, memos.MEMO_INFER, memos.MEMO_INFER_H, memos.MEMO_INFER_VERSION, memos.PROMPT_VERSION, memos.infer_prompt, remember.PROMPT_VERSION, rules.clocks, when.BUCKETS, when.bucket, when.parse |
| [test_secretary_learn_scope.py](../tests/test_secretary_learn_scope.py) | 39（38） | 67, 91, 103, 116, 134, 148, 168, 189, 213, 232, 252, 270, 282, 297, 309, 333, 369, 385, 403, 423, 430, 455, 471, 489, 508, 521, 545, 558, 571, 578, 594, 605, 625, 639, 773, 796, 810, 824, 845 | ASKED, CORRECT, Followup, Memo/Asked, REMEMBER, local.correct, local.remember, local.remind |
| [test_secretary_memos.py](../tests/test_secretary_memos.py) | 11（1） | 79, 146, 175, 190, 251, 302, 349, 400, 429, 447, 465 | Followup, Memo/Asked, memos.PROMPT_VERSION, memos._said_at, when.bucket |
| [test_secretary_orders.py](../tests/test_secretary_orders.py) | 62（34） | 74, 84, 101, 111, 145, 157, 173, 184, 197, 206, 211, 228, 245, 266, 275, 291, 307, 330, 350, 361, 373, 384, 415, 430, 443, 458, 499, 525, 553, 579, 606, 636, 656, 674, 692, 704, 742, 769, 786, 812, 828, 844, 865, 891, 911, 931, 954, 979, 989, 1011, 1041, 1059, 1085, 1129, 1165, 1180, 1204, 1243, 1255, 1270, 1283, 1294 | ASKED, CORRECT, Memo/Asked, correct.NO, correct.OTHER, correct.PROMPT, correct.PROMPT_VERSION, correct.THESE, correct.YES, correct.day_time, correct.prompt, local.correct, local.remind, when.repeating |
| [test_secretary_orders_kept.py](../tests/test_secretary_orders_kept.py) | 5（0） | 74, 274, 348, 592, 780 | LASTING, REMEMBER, rules.loosens, rules.same_ban, standing.find |
| [test_secretary_people.py](../tests/test_secretary_people.py) | 1（0） | 51 | remember.apart, remember.renamed, remember.same_said |
| [test_secretary_period.py](../tests/test_secretary_period.py) | 18（9） | 56, 108, 120, 132, 142, 149, 172, 189, 216, 228, 242, 252, 261, 274, 297, 308, 386, 393 | SWAP, period.answered, remember.undated |
| [test_secretary_proactive.py](../tests/test_secretary_proactive.py) | 7（0） | 98, 139, 162, 190, 226, 1278, 1434 | ASKED, Followup, Memo/Asked, followups.INFER, local.remind |
| [test_secretary_rules_beside.py](../tests/test_secretary_rules_beside.py) | 11（10） | 77, 90, 101, 121, 153, 183, 196, 214, 231, 373, 383 | ASIDE, ASKED, Memo/Asked, REMEMBER, local.remember, local.remind, remember.QUIET |
| [test_secretary_scope.py](../tests/test_secretary_scope.py) | 23（18） | 86, 96, 112, 130, 142, 152, 166, 178, 222, 232, 247, 276, 294, 306, 318, 329, 346, 359, 373, 387, 408, 431, 502 | ASKED, CORRECT, Followup, Memo/Asked, followups.INFER_VERSION, local.correct, local.remind, memory.TOPICS_VERSION, memory.fitted, memory.topics_block, memos.MEMO_INFER_VERSION, memos.PROMPT_VERSION, rules.ASKED |
| [test_secretary_steps.py](../tests/test_secretary_steps.py) | 15（9） | 52, 74, 87, 112, 133, 153, 170, 184, 196, 208, 232, 282, 329, 396, 456 | Followup, Memo/Asked, REMEMBER |
| [test_secretary_together.py](../tests/test_secretary_together.py) | 12（5） | 58, 85, 96, 116, 149, 184, 211, 228, 265, 276, 287, 376 | ASKED, CORRECT, Followup, Memo/Asked, REMEMBER, local.correct, local.remember, local.remind |
| [test_secretary_why.py](../tests/test_secretary_why.py) | 24（14） | 148, 175, 216, 237, 266, 285, 318, 336, 382, 406, 450, 486, 516, 531, 546, 594, 615, 664, 706, 727, 742, 758, 768, 840 | ASIDE, ASKED, CORRECT, Memo/Asked, REMEMBER, correct.ASKED_VERSION, correct.NO, correct.NOTHING_DONE, correct.OTHER, correct.PROMPT_VERSION, correct.WHY_VERSION, correct.YES, correct.targets, local.correct, local.remember, local.remind, plain.dated, rules.clocks, when.parse, when.repeating |
| [test_secretary_wordings.py](../tests/test_secretary_wordings.py) | 3（1） | 49, 77, 86 | ASKED, Memo/Asked, local.remind, rules.added, rules.unfound |
| [test_told.py](../tests/test_told.py) | 5（3） | 253, 281, 296, 313, 327 | ASKED, CORRECT, Memo/Asked, REMEMBER, local.correct, local.remember, local.remind, when.repeating |

## 共享助手的修复入口

同一助手可影响多个套件。先按下列函数定位，再逐项保留权限、数据完整性和删除断言。

- [test_consent_erase.py](../tests/test_consent_erase.py) `moved` L55
- [test_consent_lines.py](../tests/test_consent_lines.py) `followup` L35、`told_it` L254
- [test_consent_sources.py](../tests/test_consent_sources.py) `asked` L42
- [test_secretary_again.py](../tests/test_secretary_again.py) `items` L35、`put` L44
- [test_secretary_consent.py](../tests/test_secretary_consent.py) `remind` L1159、`remembered` L1210
- [test_secretary_erase_late.py](../tests/test_secretary_erase_late.py) `cancelled_twice` L246
- [test_secretary_late.py](../tests/test_secretary_late.py) `fix` L114
- [test_secretary_learn.py](../tests/test_secretary_learn.py) `remind` L62、`talk` L82、`both` L130、`cancelled` L277
- [test_secretary_learn_scope.py](../tests/test_secretary_learn_scope.py) `told` L38
- [test_secretary_memos.py](../tests/test_secretary_memos.py) `screen_one` L240
- [test_secretary_orders.py](../tests/test_secretary_orders.py) `say` L42、`heard` L476、`keyed_as` L592
- [test_secretary_period.py](../tests/test_secretary_period.py) `moved` L97
- [test_secretary_rules_beside.py](../tests/test_secretary_rules_beside.py) `asides` L70、`told` L174
- [test_secretary_scope.py](../tests/test_secretary_scope.py) `remind` L49
- [test_secretary_steps.py](../tests/test_secretary_steps.py) `rent` L42
- [test_secretary_why.py](../tests/test_secretary_why.py) `replies` L440
- [test_told.py](../tests/test_told.py) `reminds` L42
- [e2e_entry.py](../tests/e2e_entry.py) 的 `decisions_demo` 仍导入已删除的 `secretary.asked.PROMPT_VERSION`。

<details><summary>按文件查找具体测试名</summary>

下列名称统一省略 test_ 前缀，星号标识直接命中。

**test_consent_erase.py**

`an_erased_reminder_leaves_every_copy`

**test_consent_lines.py**

`written_from_a_line_he_said_to_keep_in`、`not_shown_when_he_speaks_of_something_else`、`he_adds_it_to_the_line_later`＊、`he_took_it_out_of_the_line_first`、`written_from_a_line_not_read_yet`、`a_memo`＊、`a_held_reminder_does_not_spread`＊、`what_a_check_said_before`、`a_change_made_with_the_line_in_view`＊、`an_errand_that_used_the_line`、`an_errand_whose_model_copied_the_line`、`an_errand_that_could_look_up_anything`、`an_errand_whose_model_read_the_line_before_it_changed`、`a_number_alone_is_enough`、`a_day_alone_is_enough`、`a_line_put_in_its_place`＊、`a_note_that_quotes_the_line`＊、`a_correction_quotes_the_line_as_it_was`

**test_consent_sources.py**

`said_before_a_cloud_was_configured`＊、`a_turn_nobody_read_yet`、`what_to_look_for_does_not_come_from_the_reminder_list`、`another_name_for_him_from_a_held_line`＊、`said_afterwards`＊、`what_the_check_list_made_it_say`、`a_followup_found_by_looking_back`＊、`a_followup_asked_with_what_he_said_since`、`a_message_goes_by_what_it_was_written_from`、`a_message_that_names_a_source_nobody_knows`、`a_reminder_made_on_the_command_line`、`a_reminder_reworded_before_the_index_caught_up`＊、`the_reason_he_typed_in_the_app`＊、`what_he_types_elsewhere_stops_the_grants`、`a_reminder_goes_by_the_turns_that_made_it`＊、`what_it_says_when_the_time_comes`、`a_followup_comes_from_everything_the_model_was_shown`＊、`what_the_check_list_says_from_what_may_go`、`a_line_on_the_check_list_he_said_to_keep_in`、`a_line_on_the_check_list_he_added_it_to`、`a_line_on_the_check_list_he_wrote_wrong`、`a_followup_asked_with_only_what_may_go`、`what_an_unfinished_turn_did`、`a_habit_learned_from_what_he_changed`＊、`asking_beside_a_line_he_turned_down`＊、`what_it_says_about_itself`、`an_errand_waits_until_what_he_said_in_it_was_read`、`what_he_puts_in_while_it_works`、`an_errand_he_said_something_in_that_was_never_judged`＊、`a_memo_and_the_hour_it_was_in`、`the_hour_while_the_memos_are_transcribed_again`、`an_hour_with_a_memo_nobody_has_read_yet`、`an_hour_with_its_own_window_while_the_segments_are_rebuilt`、`a_memo_he_said_to_keep_in`＊、`what_came_of_a_memo_that_may_go`＊、`a_note_about_a_reminder_made_elsewhere`＊、`the_banner_of_a_reminder`、`the_banner_of_a_reminder_with_no_sources_that_he_reworded`＊、`the_banner_of_a_memo_and_of_what_it_was_sent_again_as`＊、`the_banner_of_an_answer_from_something_said_elsewhere`、`the_banner_of_an_answer_the_cloud_gave`、`the_mac_is_told_what_to_write_about_a_reminder`、`its_own_window_recorded_before`、`a_window_that_only_looks_like_its_own`、`what_it_said_from_something_erased_since`、`saying_it_again_adds_a_source`＊、`a_held_line_he_may_want_taken_back`＊、`a_new_line_that_borrows_from_a_held_one`＊、`a_reminder_changed_with_words_of_another`＊、`the_ones_he_may_have_meant`＊、`the_day_of_the_one_before`＊、`a_reminder_worded_with_a_habit`、`a_note_copied_from_an_unfinished_turn`＊、`the_line_that_took_its_place`＊、`a_line_he_wrote_himself_has_no_source`、`a_line_cut_into_the_other_file`、`a_line_that_comes_back_in_the_other_file_much_later`、`a_line_that_two_old_ones_match`、`a_line_whose_old_one_was_erased`、`a_line_he_changed_on_the_way`、`the_same_words_put_somewhere_else`、`an_ordinary_line_moved_is_still_sent`、`a_corrected_line_keeps_where_the_old_one_was_said`＊

**test_erase_everything.py**

`nothing_is_left_and_nothing_comes_back`＊

**test_erase_memory.py**

`the_turn_where_he_undid_it_forgets_it_too`、`the_turn_where_he_was_asked_about_it_forgets_it_too`＊、`the_undo_said_again_forgets_it_too`、`a_turn_in_flight_that_undid_an_erased_line_stops_working`＊、`a_learned_habit_he_moved_is_named_in_the_preview`、`what_was_set_by_a_habit_does_not_keep_its_words`＊、`a_choice_the_model_made_by_a_habit_goes_with_it`＊、`a_choice_made_by_the_line_he_rewrote_stays`＊、`the_question_it_was_learned_from_goes_with_it`、`a_question_with_the_same_words_goes_with_it`、`a_line_with_quotes_or_backslashes`＊、`a_line_he_said_in_an_errand_and_rewrote_later`＊

**test_erase_told.py**

`an_errand_that_quotes_an_erased_record_is_named`、`a_reminder_asked_for_again_elsewhere_stays`、`a_reminder_goes_when_the_other_place_goes_too_or_it_is_over`、`a_conversation_quoted_elsewhere_is_counted`、`a_time_window_says_which_conversations_it_leaves`

**test_gateway_lookup.py**

`one_cannot_speak_for_another_inside_a_message`＊、`an_all_day_event_stays_on_its_own_day`＊、`a_day_that_is_not_a_date_is_not_taken_apart`＊

**test_secretary_again.py**

`sent_again_after_a_failed_turn`＊、`sent_again_after_it_was_changed_elsewhere`＊、`a_change_sent_again_moves_once`＊、`stopped_while_it_is_being_worked_out`＊、`one_unclear_item_does_not_take_the_others_with_it`＊、`what_was_missing_is_filled_in_next_turn`＊、`nothing_moves_when_he_did_not_ask_for_it`＊、`a_named_day_never_cancels_the_whole_series`＊、`two_changes_to_one_reminder_in_a_sentence`＊、`changed_elsewhere_while_it_is_being_worked_out`＊、`a_change_to_what_it_already_is`＊

**test_secretary_consent.py**

`not_remembered_when_the_look_fails`＊、`what_he_tells_it_to_remember_is_looked_at_as_it_is_written`＊、`a_reminder_finished_in_the_next_turn`、`a_reminder_finished_after_he_said_no`、`changing_a_reminder_made_in_a_held_turn`＊、`a_fact_said_in_a_held_turn`、`what_was_remembered_after_he_said_no`、`a_habit_said_in_a_held_turn`、`reminders_found_by_searching`、`erasing_the_memo_wipes_what_was_private_about_its_reminder`＊

**test_secretary_decisions.py**

`asked_reminder_decisions_and_the_turn_explained`＊、`followup_decisions_closed_and_held`＊、`memo_asked_and_heard_are_told_apart`＊、`memo_origin_is_decided_by_code`＊、`decisions_go_with_the_conversation_turns_memo_and_check`＊、`decisions_stay_out_of_search`＊

**test_secretary_erase_late.py**

`a_followup_is_looked_for_again`＊、`a_change_is_read_again_and_still_made`、`changes_already_made_are_not_made_twice`＊、`a_due_followup_waits_for_the_next_beat`＊、`a_habit_is_not_drafted_from_an_erased_change`、`the_question_about_a_habit_is_not_asked_once_it_is_gone`、`an_interrupted_turn_is_closed_without_what_was_erased`＊、`undoing_a_change_that_is_gone`＊

**test_secretary_intake.py**

`a_message_written_offline_counts_from_when_he_wrote_it`＊、`a_message_started_again_keeps_its_time`＊、`stop_cuts_the_remembering`＊

**test_secretary_late.py**

`said_three_hours_ago_in_a_chat`＊、`said_three_hours_ago_in_a_memo`＊、`a_follow_up_from_words_that_came_late_is_asked_anyway`＊、`what_he_said_right_after_counts_even_if_it_came_first`＊、`an_occurrence_that_has_passed_is_not_changed_nor_is_the_next_one`、`an_occurrence_that_has_not_rung_yet_is_skipped`、`ringing_while_the_message_is_being_read`＊、`later_changes_win_over_words_that_came_late`、`cancelling_a_single_one_that_has_rung_since`、`two_messages_kept_back_together`＊

**test_secretary_learn.py**

`the_rest_stays_as_it_is_is_no_question`、`just_this_once_of_a_repeated_one`、`a_new_request_never_moves_the_old_reminder`、`a_change_still_moves_it`、`the_hour_he_adds_belongs_to_the_same_reminder`、`the_same_request_twice_is_one_reminder`、`another_daily_time_is_not_a_second_daily_reminder`、`once_and_from_now_on_in_one_message_each_keep_their_own`、`the_same_hour_does_not_mix_up_two_reminders`、`which_one_is_only_once_is_asked_when_he_did_not_say`、`only_the_one_he_called_once_is_not_counted`、`once_and_from_now_on_for_the_same_reminder`、`the_rest_left_open_is_asked_about`、`app_changes_become_corrections_on_the_decision`＊、`chat_cancel_retime_undo_and_the_undo_button`、`chat_reword_keeps_the_reminder_and_only_changes_its_text`、`chat_reword_and_retime_in_one_message_undo_separately`、`a_message_that_changes_a_reminder_does_not_build_it_again`＊、`chat_reword_of_a_repeating_reminder_and_of_a_followup`＊、`chat_retime_of_a_repeating_reminder_changes_every_time`、`chat_retime_and_skip_only_this_time`、`the_clear_part_is_done_now_and_the_rest_waits_for_his_word`＊、`a_message_that_mentions_a_reminder_is_looked_at`、`what_counts_as_mentioning`＊、`chat_changes_a_reminder_from_another_conversation`、`two_reminders_that_fit_his_words_equally`＊、`the_list_of_reminders_is_capped`＊、`pending_time_waits_for_the_change`＊、`erasing_the_turn_the_memo_or_the_conversation_takes_the_rewording`＊、`chat_undo_of_a_recorded_entry`＊、`that_one_is_only_what_the_exchange_before_recorded`＊、`a_reason_makes_a_proposal_and_a_yes_makes_a_habit`、`two_moved_alike_make_a_rule`、`a_move_the_program_has_no_default_for_is_not_asked`、`changing_the_same_one_twice_is_one_change`、`what_he_turned_down_is_not_asked_again`、`an_open_card_only_holds_back_the_next_one`、`cancelling_the_same_kind_of_thing`、`a_habit_whose_times_he_keeps_changing`、`a_typed_answer_right_after_the_question`、`one_yes_after_two_questions_moves_neither`、`a_yes_said_later_or_elsewhere_is_not_an_answer`、`no_to_a_kind_covers_every_time`、`erasing_an_earlier_change_takes_the_question_that_quoted_it`、`what_is_already_written_down_is_not_written_twice`、`learn_respects_the_daily_count`、`habits_govern_the_default_clock`、`deadline_reminders_and_the_lead_habit`、`weekly_number`、`cancelled_followup_is_not_made_again`＊、`without_habit_rules_or_cancellations_prompts_are_unchanged`＊、`erase_takes_corrections_and_learns_and_says_where_an_entry_was_said`＊、`followup_time_from_the_habit`＊、`followup_habit_in_chat_and_in_a_memo`＊、`correct_prompt_and_checks`＊

**test_secretary_learn_scope.py**

`two_things_of_one_kind_make_one_line_about_that_kind`、`only_the_days_he_changed_it_on`、`things_of_no_one_kind_are_never_put_together`、`one_thing_is_never_called_a_kind`、`near_is_not_equal_and_the_order_does_not_matter`、`the_order_does_not_matter_for_a_kind_either`、`he_changed_his_mind_since`、`what_it_learns_does_not_hang_on_the_words_shown`、`a_reason_asks_about_that_one_thing`、`what_he_limited_is_not_asked_now_and_never_counts_as_always`、`a_condition_is_not_lost_whenever_it_is_looked_at`、`a_condition_on_one_of_two_things_makes_no_kind`、`only_this_time_said_twice_is_not_asked_either_time`、`what_he_ruled_himself_in_that_sentence_is_not_asked`＊、`undone_while_the_model_was_thinking`、`a_line_he_set_himself_is_not_traded_for_a_learned_one`、`a_no_covers_that_thing_on_every_day_and_at_every_time`、`a_no_to_a_kind_leaves_the_single_things`、`only_this_time_keeps_the_default`、`yes_moves_only_the_watering_on_that_day`、`the_same_on_other_days_adds_those_days`、`the_wide_rule_he_writes_himself_holds_until_he_changes_it`、`an_exception_for_the_one_thing_he_changed`、`correcting_a_habit_on_weekends_offers_an_exception`、`the_habit_that_set_it_is_not_the_one_that_lost`、`the_card_says_what_the_other_days_really_follow`、`a_yes_replaces_only_what_the_card_showed`、`an_answer_about_a_line_he_rewrote_since_leaves_it`、`an_edit_that_ends_does_not_cost_the_lasting_one`、`changed_to_different_hours_the_habit_itself_is_asked_about`、`rewording_the_habit_replaces_it_only_when_it_is_read`、`a_line_whose_days_are_over_is_not_noted`、`a_dated_line_typed_on_the_card`、`more_of_the_same_on_other_days_widens_it`、`a_cancelled_follow_up_is_about_that_one_thing`、`erasing_the_habit_takes_the_question_that_quoted_it`、`erasing_a_reminder_takes_what_was_learned_from_seeing_it`、`erasing_what_it_was_shown_keeps_the_mark_that_it_was_its_mistake`、`two_changes_at_the_same_moment_make_one_question`

**test_secretary_memos.py**

`a_memo_is_screened_once`＊、`long_memo_late_and_overdue`＊、`said_at_moves_with_the_segment`＊、`followup_from_a_memo_looks_at_the_memo`＊、`erasing_a_memo_takes_what_came_from_it`、`erased_while_screening`＊、`memo_vector`＊、`erased_while_the_followup_asks_the_model`＊、`followup_is_dated_from_where_it_was_said`＊、`followups_two_weeks_and_a_month_later`＊、`names_go_to_the_local_model`＊

**test_secretary_orders.py**

`so_long_ahead_is_worked_out_here`、`the_second_thing_takes_the_day_of_the_first`、`morning_or_evening_when_it_comes_out_earlier_than_the_one_before`、`again_after_a_reminder_on_another_day`、`a_memo_asks_when_it_can_be_read_two_ways`＊、`a_memo_with_two_things_and_one_day`＊、`a_day_left_out_of_a_repeating_one`、`not_an_order_to_cancel`、`never_mind_may_be_about_the_change_and_not_the_reminder`、`not_an_order_to_remind`、`the_model_says_he_went_on_to_take_it_back`、`the_day_he_named_belongs_to_the_other_one`、`the_same_words_the_day_after`＊、`a_day_that_has_just_passed_is_asked_about_and_another_year_is_shown`、`a_follow_up_moved_into_the_quiet_hours_says_when_it_will_be_asked`、`a_memo_and_a_chat_do_not_build_the_same_one_twice`＊、`the_model_says_a_memo_went_on_to_take_it_back`＊、`what_he_does_not_name_is_what_was_just_talked_about`、`the_one_that_was_just_cancelled_is_what_he_means`、`the_one_that_has_just_rung_is_what_he_means`、`the_failed_turn_with_the_same_words_is_not_the_last_thing_he_said`＊、`words_that_came_late_point_at_what_was_talked_about_when_he_said_them`＊、`the_one_he_was_asked_about_needs_no_name`、`the_one_that_has_just_rung_elsewhere_is_shown_to_the_model`、`only_what_rang_within_a_day_has_just_rung`＊、`all_of_them_is_more_than_the_one_just_built`、`words_in_an_answer_do_not_make_it_the_one_he_means`、`what_is_on_record_settles_it_whatever_the_answer_says`＊、`what_the_record_leaves_when_the_model_names_none`、`another_one_he_names_is_not_the_one_just_spoken_of`＊、`one_he_names_to_keep_is_not_asked_about`＊、`the_rest_never_holds_the_one_he_names`＊、`a_short_name_beside_an_order_for_two`、`a_name_the_model_wrote_down_as_the_reason_still_counts`＊、`the_name_of_another_one_beside_an_order_does_not_stop_it`、`the_one_he_names_needs_no_record`、`only_the_record_says_which_ones_he_means`、`the_order_of_the_reminders_does_not_matter`、`words_that_fit_three_reminders_mean_the_one_on_record`、`one_old_reminder_is_asked_about_and_his_yes_counts`、`two_made_one_after_the_other_are_those_two`、`the_same_change_written_twice_is_done_once`、`several_he_spoke_of_are_asked_about_together`＊、`a_set_that_was_asked_about_and_passed_is_shown_again`＊、`the_answer_is_told_when_nothing_was_changed`＊、`a_follow_up_he_never_saw_is_not_what_he_means`、`what_a_memo_message_showed_him_is_what_he_means`＊、`a_follow_up_he_never_saw_beside_one_he_asked_for`、`the_one_that_was_listed_is_what_he_means`＊、`the_program_writes_the_list_and_keeps_which_ones`＊、`two_with_the_same_name_and_time_are_two`＊、`the_rest_are_those_that_were_listed_and_he_left_alone`、`the_rest_made_here_beside_one_that_was_only_mentioned`＊、`a_short_answer_settles_the_question_he_was_asked`＊、`a_choice_only_the_model_can_tell_is_shown_first`＊、`an_answer_is_worked_out_like_any_other_change`＊、`a_question_passed_by_another_subject_no_longer_acts_by_itself`＊、`a_question_he_never_saw_is_not_open`＊、`an_answer_sent_twice_counts_once`＊、`only_the_question_and_no_model_is_asked_to_say_it`、`without_an_open_question_the_prompt_is_as_it_was`＊、`the_day_before_and_one_more_thing_to_bring`

**test_secretary_orders_kept.py**

`where_it_has_to_ask`＊、`when_an_hour_loosens_what_he_forbade`＊、`nothing_is_lifted_during_an_errand`＊、`when_two_prohibitions_are_one`＊、`wrong_from_the_start_or_changed_since`＊

**test_secretary_people.py**

`the_same_thing_said_of_the_same_person`＊

**test_secretary_period.py**

`the_answer_about_the_day`＊、`a_change_that_starts_later`、`the_change_is_called_off_or_put_off`、`the_new_one_is_erased`、`sent_twice`、`changed_again_before_it_started`、`two_lines_of_one_change_are_edited_in_one_save`、`the_second_change_is_taken_back`、`the_coming_change_is_called_off`＊、`the_day_it_starts_is_moved`＊、`the_same_change_said_again_elsewhere`＊、`a_finished_change_said_again_elsewhere`＊、`changed_now_while_another_change_is_coming`＊、`the_coming_one_is_taken_back_after_another_change`＊、`the_coming_one_is_asked_about_after_other_talk`、`the_middle_change_is_taken_back`、`the_model_did_not_point_at_the_old_one`＊、`two_old_ones_fit_the_new_one`＊

**test_secretary_proactive.py**

`asked_reminder_is_made_with_the_time_computed_here`＊、`unclear_time_waits_for_the_next_message`＊、`made_up_time_and_repeats`＊、`screening_failure_is_told_once_a_day`＊、`inferred_followup_is_silent_then_checked`＊、`two_times_in_one_message_make_two_reminders`＊、`long_messages_still_fit_the_model`＊

**test_secretary_rules_beside.py**

`a_condition_the_model_called_unrelated_is_asked_again`、`a_reason_is_said_to_be_taken_as_one`、`a_condition_in_its_own_sentence_is_not_another_matter`、`an_order_with_a_clock_is_never_dropped`、`an_exception_behind_the_rule_is_never_lost`、`the_programs_words_are_the_whole_answer_when_nothing_else_is_asked`、`another_request_beside_it_is_still_answered`＊、`a_prohibition_in_its_own_sentence_is_kept_whatever_it_is_called`、`a_condition_written_by_hand_is_asked_again_too`、`another_matter_in_the_message_does_not_stop_a_rule`、`a_new_default_replaces_the_old_one_with_exceptions`

**test_secretary_scope.py**

`a_topic_that_may_name_a_person_holds_only_where_he_says_it_again`、`a_default_and_its_exception_are_both_in_force`、`cannot_tell_means_the_default_and_he_is_told`＊、`of_two_equally_narrow_lines_the_one_said_later_counts`、`the_reason_a_line_lost_is_about_the_line_that_counted`、`it_is_only_said_when_the_answer_would_change_the_time`、`a_line_kept_from_the_cloud_is_still_asked_about_here`、`one_spoken_repeat_stays_one_thing`＊、`a_deadline_nearer_than_his_lead`、`a_line_with_an_exclusion`、`the_same_scope_replaces_and_another_scope_stays`、`an_exception_until_a_date_ends_by_itself`、`a_default_that_starts_later_counts_for_what_is_due_after_it`、`a_line_changed_since_was_not_looked_at`、`a_condition_the_model_dropped_is_not_taken`、`narrowing_the_line_on_the_card`、`a_repeating_reminder_with_different_hours_becomes_one_for_each`、`moving_it_to_another_day_uses_what_was_answered_before`、`the_lead_before_a_deadline_by_kind_of_thing`、`a_followup_by_kind_of_thing_and_by_day`＊、`a_voice_memo_uses_the_same_field`＊、`a_line_erased_while_the_memo_is_half_done`＊、`erasing_a_line_takes_the_reasons_that_quoted_it`

**test_secretary_steps.py**

`the_second_step_failing_keeps_what_the_first_made`、`a_step_that_works_the_second_time`、`one_memo_the_model_refuses_does_not_hold_up_the_rest`、`the_model_going_down_halfway`、`stopping_between_two_steps`、`a_half_screened_memo_sent_again_with_the_same_recording`、`erasing_a_half_screened_memo`、`only_one_part_of_a_long_memo_fails`、`the_same_thing_said_in_two_memos`、`other_times_in_the_memo_are_not_this_ones`＊、`one_errand_line_that_cannot_be_read`＊、`follow_ups_wait_for_the_model`＊、`one_broken_answer_does_not_lose_a_follow_up`＊、`old_rung_reminders_do_not_hide_what_is_waiting`＊、`one_change_that_cannot_be_asked_about_does_not_hold_up_the_rest`＊

**test_secretary_together.py**

`what_an_unanswered_turn_did_is_still_said`＊、`the_last_line_of_a_memo_is_still_said`、`only_the_step_that_was_running_is_done_again`＊、`a_change_made_before_the_erase_is_not_made_again`＊、`a_turn_stopped_by_an_erase_says_what_it_did`＊、`a_waiting_memo_holds_nothing_of_what_was_erased`＊、`erasing_a_memo_halfway_clears_its_steps`、`erasing_an_errand_clears_its_step`＊、`saying_it_again_still_goes_to_the_cloud`、`remembering_it_again_still_goes_to_the_cloud`＊、`a_reminder_from_a_held_turn_stays_held_when_said_again`、`undoing_a_change_made_on_the_page`

**test_secretary_why.py**

`what_would_change_it_is_what_was_missing`＊、`the_way_to_change_it_is_the_default_that_was_used_not_the_hour_it_rings`＊、`a_habit_that_was_not_used_says_so`＊、`why_at_that_hour`、`why_it_was_not_done`＊、`what_he_may_be_asking_about`、`two_that_fit_are_asked_and_none_is_told_plainly`、`what_he_tells_after_asking_is_looked_at_again`＊、`what_he_says_of_himself_is_kept_whether_or_not_it_is_changed`＊、`an_order_right_after_the_reason_is_carried_out`＊、`not_wanted_after_a_reason`＊、`after_a_why_about_something_else_nothing_moves`＊、`without_a_cloud`、`the_answer_to_which_one_is_looked_up`、`it_is_asked_beside_the_planning_step`、`every_line_says_who_decided_from_the_record`、`the_program_writes_which_one_and_who_decided`、`asking_why_what_he_said_in_a_memo_was_not_built`＊、`a_forgotten_line_leaves_the_reasons_too`、`erasing_a_short_line_leaves_other_reasons`、`what_is_over_has_nothing_to_change`、`a_why_about_the_world_is_an_ordinary_question`、`a_reason_erased_while_he_waits`、`the_reason_shows_as_evidence`

**test_secretary_wordings.py**

`the_next_reminder_follows_a_clear_order_at_once`、`a_scope_he_never_said_is_seen`＊、`a_lost_condition_is_seen`＊

**test_told.py**

`a_turn_that_did_only_some_of_it_says_so`＊、`what_was_left_the_first_time_is_still_left_when_he_repeats_it`＊、`an_unanswered_turn_that_did_it_does_not_ask_him_to_repeat`、`the_mac_waits_until_it_is_known_what_was_done`、`what_a_turn_he_stopped_had_done_is_told_by_itself`

</details>
