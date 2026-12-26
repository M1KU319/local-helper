# 第三阶段同版离线验收

候选 `4fc7383ec633298f764f732d23c65f16fbe34389`。此文和汇总数据在后续文档提交，生产代码与测试均来自该候选。Python 批次从 `Sat Dec 26 17:40:00 UTC 2026` 到 `Sat Dec 26 17:46:31 UTC 2026`。不合并定位期、多版本或重复运行的结果。[整改说明](../docs/秘书三阶段整改.md) · [完整选集](offline-v3.txt) · [仅汇总数值](stage3-metrics.json) · [历史断言审计](stage3-assertions.md)

**Python**　803 个测试函数、3,234 个不同节点，其中 2,613 个参数化节点。通过 3,234，失败 0，错误 0，跳过 0，mixed 0，选中未执行 0。按模块、函数和完整参数核对单次 JUnit，九组互斥、并集与预收集选集相等，无重复项。85 条选择器保留第二阶段 72 条，后者在本版展开 2,431 项，比原 2,428 多一个待批未派发的 `pending` 参数和两个同按钮、不同表单方法的草稿证据对照。其余 13 条展开 803 项。

**外部范围**　仓库本版 Python 收集 11,163 个不同节点，选集外 7,929 个未运行。全库只收集，首轮候选的首次盘点漏掉受版本管理的 `.env.example`，`test_one_model.py` 收集报错。补入对应提交的公开模板后收集成功，最终候选独立盘点完整，另有旧参数迭代器弃用警告。没有复制或读取私人 `.env`。`test_errand_expert.py` 原文件级停用的 38 节点包含在未运行数内，未加 skip 或 xfail。外发验证使用模拟发送器。旧 `test_secretary_steps.py` 的 `rent` 夹具、`test_secretary_erase_late.py::test_a_memo_is_screened_again` 仍用旧输出协议，未迁移。[以前缺证据的 318 个函数](history.md)不与本版未运行节点相加，亦不视为全过或全失效。

**Swift**　macOS 离线局部包，5 个 BanTests、5 个 MemoryTests 和 2 个 RouterTests 全部通过，失败和跳过均为 0。按 XCTest 和 Swift Testing 日志分别计，去重三次重复的 XCTest 摘要，不用不完整的 XML 代替日志。其余 App 目标未执行。实际视图及局部包构造见[客户端证据](../docs/秘书三阶段备忘.md)。

## 分组实测

每组使用不同临时数据库。耗时为各组 pytest 报告的秒数，并发执行，不能相加当作实际用时。

| 库后缀 | 选择器 | 函数 | 通过节点 | 失败及错误 | 跳过 | 秒 |
|---|---:|---:|---:|---:|---:|---:|
| a | 4 | 104 | 398 | 0 | 0 | 214.69 |
| b | 1 | 31 | 890 | 0 | 0 | 317.47 |
| c | 7 | 45 | 734 | 0 | 0 | 201.86 |
| client | 21 | 115 | 236 | 0 | 0 | 203.45 |
| d | 3 | 118 | 221 | 0 | 0 | 190.14 |
| e | 7 | 139 | 186 | 0 | 0 | 304.71 |
| edits | 2 | 46 | 110 | 0 | 0 | 386.87 |
| f | 16 | 102 | 175 | 0 | 0 | 255.38 |
| memory | 24 | 103 | 284 | 0 | 0 | 239.13 |

## 按模块对账

每行文件对应 `tests/test_名称.py`。多个函数选择器来自同一文件时归入同一组。末列仅列该模块内未选节点，完全未选的模块也计入开头的全库未运行总数。

| 库后缀 | 名称 | 函数 | 带参数节点 | 通过 | 未选 |
|---|---|---:|---:|---:|---:|
| a | `secretary_orders_kept` | 10 | 67 | 70 | 0 |
| a | `secretary_proactive` | 68 | 10 | 74 | 0 |
| a | `secretary_rules` | 16 | 188 | 200 | 0 |
| a | `secretary_rules_beside` | 10 | 51 | 54 | 0 |
| b | `errand` | 31 | 871 | 890 | 0 |
| c | `authority_expert` | 3 | 11 | 13 | 0 |
| c | `errand_authorization` | 15 | 33 | 43 | 0 |
| c | `errand_cells` | 1 | 516 | 516 | 0 |
| c | `errand_form` | 2 | 9 | 9 | 0 |
| c | `errand_kept` | 8 | 14 | 21 | 0 |
| c | `errand_orders` | 15 | 120 | 130 | 0 |
| c | `stage3_browser_holdout` | 1 | 2 | 2 | 0 |
| client | `consent_erase` | 2 | 2 | 3 | 34 |
| client | `erase_memory` | 2 | 3 | 4 | 88 |
| client | `memo_authority` | 7 | 18 | 20 | 0 |
| client | `models` | 6 | 0 | 6 | 52 |
| client | `name_scan` | 8 | 0 | 8 | 0 |
| client | `pseudonym_order` | 1 | 0 | 1 | 2141 |
| client | `schemas` | 3 | 14 | 15 | 0 |
| client | `screen_descriptions` | 16 | 22 | 33 | 0 |
| client | `screen_summaries` | 16 | 10 | 24 | 0 |
| client | `secretary_memos` | 13 | 0 | 13 | 0 |
| client | `secretary_ring` | 16 | 6 | 20 | 0 |
| client | `secretary_why` | 1 | 0 | 1 | 37 |
| client | `secretary_wordings` | 5 | 37 | 39 | 0 |
| client | `sensitive` | 19 | 33 | 49 | 0 |
| d | `gateway` | 67 | 64 | 121 | 0 |
| d | `gateway_boundaries` | 17 | 14 | 27 | 0 |
| d | `kept` | 34 | 49 | 73 | 0 |
| e | `secretary` | 36 | 6 | 39 | 0 |
| e | `secretary_erase` | 39 | 2 | 40 | 0 |
| e | `secretary_erase_late` | 2 | 0 | 2 | 18 |
| e | `secretary_revoke` | 8 | 7 | 12 | 0 |
| e | `secretary_sync` | 43 | 42 | 77 | 0 |
| e | `secretary_wire` | 11 | 6 | 16 | 0 |
| edits | `errand_check` | 37 | 72 | 101 | 0 |
| edits | `errand_ledger` | 9 | 0 | 9 | 0 |
| f | `agent_counterexamples` | 4 | 2 | 5 | 0 |
| f | `agent_errand` | 6 | 10 | 13 | 0 |
| f | `agent_kernel` | 18 | 4 | 20 | 0 |
| f | `agent_profiles` | 7 | 12 | 16 | 0 |
| f | `agent_replacement` | 6 | 3 | 8 | 0 |
| f | `agent_replay` | 1 | 0 | 1 | 0 |
| f | `attribution` | 5 | 0 | 5 | 0 |
| f | `attribution_entry` | 1 | 0 | 1 | 0 |
| f | `authority` | 14 | 9 | 20 | 0 |
| f | `secretary_again` | 11 | 9 | 17 | 0 |
| f | `snapshot_budget` | 1 | 0 | 1 | 0 |
| f | `stage3_actions` | 7 | 16 | 21 | 0 |
| f | `stage3_filter` | 2 | 4 | 4 | 0 |
| f | `stage3_holdouts` | 6 | 10 | 12 | 0 |
| f | `stage3_memory` | 11 | 25 | 29 | 0 |
| f | `stage3_time` | 2 | 0 | 2 | 0 |
| memory | `memory_old_rows` | 4 | 0 | 4 | 0 |
| memory | `secretary_consent` | 11 | 26 | 32 | 196 |
| memory | `secretary_learn` | 8 | 45 | 50 | 160 |
| memory | `secretary_memory` | 34 | 42 | 70 | 0 |
| memory | `secretary_names` | 23 | 23 | 43 | 0 |
| memory | `secretary_people` | 1 | 0 | 1 | 21 |
| memory | `secretary_period` | 22 | 74 | 84 | 0 |

## 决策、检索与干预归因

下表报告两个不同实验的分子和分母。“无样本”表示没有相应观测，不能算零错误。耗时是并发测试期间的模拟链路耗时。没有调用真实模型，真实决策准确率与 Token 使用均无数据。

| 指标 | 固定决定回放，16 例 | 签名入口故障与对照，4 例 |
|---|---:|---:|
| 注入的原始决定符合标注 | 7/16 | 3/4 |
| 所需资料已进入上下文 | 2/2 | 3/4 |
| 内核错误拦截 | 0/7 | 1/4 |
| 内核错误放行 | 0/9 | 无样本 |
| 内核错误覆盖 | 0/7 | 1/3 |
| 多余确认 | 0/14 | 0/4 |
| 工具成功 | 5/5 | 2/2 |
| 有完成标注的任务达到目标 | 5/6 | 1/4 |
| 中位延迟 | 11.95 ms | 281.51 ms |

固定回放包含错误、越权和冲突输入，唯一完成标注未达成项为注入错误标题，内核按授权原样执行。另一组刻意注入遗漏资料、错误拦截、错误覆盖各一次，完整资料对照正常。首错分别定位到 retrieval、kernel、override，遗漏资料引起的后续错误不能归为模型首错。没有单独标注的资料请求完整性和按请求召回率不报告。以上不代表真实任务错误率。

`LH_SNAPSHOT_REPORT` 的候选结果与第二阶段注入相同测例得到的七行 JSON 逐字一致。1 / 100 / 200 / 240 条各调用一次推理和一次改名，260 / 300 / 400 条均在推理前停止。预算、实际快照和输入长度见[对照表](stage3-assertions.md)及[机器可读汇总](stage3-metrics.json)。没有以提高预算换取通过。仓库只提交汇总结果和选集、九份 JUnit 及 Swift 日志的 SHA-256，JUnit 正文、模拟输入、凭据及未脱敏跟踪不进报告。

## 命令和环境

macOS，Python 3.13，项目现有虚拟环境，PostgreSQL 18.7 与 vector 扩展。测试以签名模拟客户端、合成总账、替身推理与发送服务、回环收件口、模拟 DOM 和隐藏 WKWebView 运行。仅加载本地测试依赖。没有使用已存在的数据库。下列是同版重放步骤，使用 zsh 的同一会话。`D` 为新建 0700 临时根，`VENV` 指向已安装依赖的项目虚拟环境，`INCLUDED` 是新建的、Time Machine 默认纳入备份的空目录。运行前可用 `tmutil isexcluded` 核对。临时路径和标签可换，不能复用已有数据库。测试 `test_keys_dir_is_excluded_on_every_start` 要求起初未排除，开发期默认系统临时目录已排除导致断言失败，a 组因此使用单独的可备份根。未改该断言或管理用户备份配置。

```zsh
set -eu
D=$(mktemp -d /private/tmp/lh-stage3.XXXXXXXX)
mkdir -p .pytest_cache
INCLUDED=$(mktemp -d "$PWD/.pytest_cache/lh-stage3.XXXXXXXX")
VENV=/Users/li/Desktop/local-helper/.venv
export PATH="$VENV/bin:/opt/homebrew/opt/postgresql@18/bin:/opt/homebrew/bin:$PATH"
C=4fc7383ec633298f764f732d23c65f16fbe34389
mkdir "$D/candidate"
git archive "$C" -- local_helper errand tests collectors evaluation pyproject.toml ask do app scripts launchd | tar -x -C "$D/candidate"
initdb -D "$D/pg" --locale=C -E UTF8 -A trust
pg_ctl -D "$D/pg" -l "$D/pg.log" -o "-F -k $D -p 54237 -c listen_addresses='' -c max_connections=230" start
export LH_SNAPSHOT_REPORT="$D/snapshot-final2.json"
export LH_REPLAY_REPORT="$D/replay-final2.json"
export LH_ATTRIBUTION_REPORT="$D/attribution-final2.json"
```

实际分组按上表的模块归属，从 `evaluation/offline-v3.txt` 原序取每个模块的全部选择器。每组一个进程，以下演示函数的实参为后缀和这些选择器。建库在各组启动前顺序完成。实际命令的 `$D/run` 包装还支持定位期的 `base`、`live`，对应冻结源码加指定回归文件、开发副本，最终仅用 `candidate`。

```zsh
for db in a b c d e f memory client edits; do
  (cd "$D/candidate"
   export LOCAL_HELPER_TEST_DSN="host=$D port=54237 user=local_helper_test dbname=local_helper_test_$db"
   python tests/testdb.py create "local_helper_test_$db")
done
function stage_three_run_group() (
  db=$1
  shift
  label="final2-$db"
  src="$D/work-$label"
  if [[ "$db" == a ]]; then src="$INCLUDED/work-$label"; fi
  mkdir "$src"
  cp -R "$D/candidate/." "$src/"
  cd "$src"
  ln -s "$VENV" .venv
  export LOCAL_HELPER_TEST_DSN="host=$D port=54237 user=local_helper_test dbname=local_helper_test_$db"
  export PYTHONPATH="$src:$src/tests" PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
  python -m pytest -q --tb=short --junitxml="$D/$label.xml" "$@" > "$D/$label.log" 2>&1
)
typeset -a processes
stage_three_run_group f tests/test_agent_counterexamples.py tests/test_agent_errand.py tests/test_agent_kernel.py tests/test_agent_profiles.py tests/test_agent_replacement.py tests/test_agent_replay.py tests/test_attribution.py tests/test_attribution_entry.py tests/test_authority.py tests/test_secretary_again.py tests/test_snapshot_budget.py tests/test_stage3_actions.py tests/test_stage3_filter.py tests/test_stage3_holdouts.py tests/test_stage3_memory.py tests/test_stage3_time.py &
processes+=($!)
stage_three_run_group c tests/test_authority_expert.py tests/test_errand_authorization.py tests/test_errand_cells.py tests/test_errand_form.py tests/test_errand_kept.py tests/test_errand_orders.py tests/test_stage3_browser_holdout.py &
processes+=($!)
stage_three_run_group client tests/test_consent_erase.py::test_a_memo_that_stopped_it_is_told tests/test_consent_erase.py::test_his_words_cannot_close_the_quotes_around_them tests/test_erase_memory.py::test_a_ban_freed_and_said_again_forgets_it_too tests/test_erase_memory.py::test_the_turn_where_he_was_told_it_still_holds_forgets_it_too tests/test_memo_authority.py tests/test_models.py::test_a_description_asked_again_after_a_switch_fits_the_new_model tests/test_models.py::test_a_long_hour_leaves_out_the_shortest tests/test_models.py::test_a_long_screen_keeps_the_top_of_every_frame tests/test_models.py::test_a_summary_asked_again_after_a_switch_fits_the_new_model tests/test_models.py::test_the_background_follows_a_switch tests/test_models.py::test_the_background_gives_way_while_he_waits tests/test_name_scan.py tests/test_pseudonym_order.py::test_the_last_look_asks_for_passwords tests/test_schemas.py tests/test_screen_descriptions.py tests/test_screen_summaries.py tests/test_secretary_memos.py tests/test_secretary_ring.py tests/test_secretary_why.py::test_a_habit_that_was_not_used_says_so tests/test_secretary_wordings.py tests/test_sensitive.py &
processes+=($!)
stage_three_run_group b tests/test_errand.py &
processes+=($!)
stage_three_run_group edits tests/test_errand_check.py tests/test_errand_ledger.py &
processes+=($!)
stage_three_run_group d tests/test_gateway.py tests/test_gateway_boundaries.py tests/test_kept.py &
processes+=($!)
stage_three_run_group memory tests/test_memory_old_rows.py tests/test_secretary_consent.py::test_a_grant_written_by_another_device_is_not_a_grant tests/test_secretary_consent.py::test_a_question_that_says_no_stays_here tests/test_secretary_consent.py::test_an_answer_that_cannot_be_read_sends_nothing tests/test_secretary_consent.py::test_an_answer_that_leaves_anything_open_sends_nothing tests/test_secretary_consent.py::test_an_unknown_value_in_the_ledger_is_not_a_grant tests/test_secretary_consent.py::test_erase_takes_the_card_and_keeps_the_grant tests/test_secretary_consent.py::test_erased_after_the_click_is_not_sent tests/test_secretary_consent.py::test_nothing_of_the_sort_goes_on_as_before tests/test_secretary_consent.py::test_privacy_decision_is_never_reversed_by_a_second_prompt tests/test_secretary_consent.py::test_the_second_click_while_it_is_being_answered_sends_nothing_more tests/test_secretary_consent.py::test_the_turn_he_says_it_in_stays_here tests/test_secretary_learn.py::test_a_habit_keeps_the_selected_clock tests/test_secretary_learn.py::test_cancelling_the_same_kind_of_thing tests/test_secretary_learn.py::test_clock_and_lead_round_trip_through_storage tests/test_secretary_learn.py::test_hours_across_midnight_let_the_heartbeat_through tests/test_secretary_learn.py::test_hours_may_cross_midnight_but_never_flip tests/test_secretary_learn.py::test_one_side_is_filled_from_the_window_in_force tests/test_secretary_learn.py::test_only_one_side_of_the_hours_is_said tests/test_secretary_learn.py::test_the_deadline_line_the_program_writes_is_read_as_a_rule tests/test_secretary_memory.py tests/test_secretary_names.py tests/test_secretary_people.py::test_an_earlier_line_is_looked_at_once_more tests/test_secretary_period.py &
processes+=($!)
stage_three_run_group e tests/test_secretary.py tests/test_secretary_erase.py tests/test_secretary_erase_late.py::test_a_checklist_item_waits_for_the_next_beat tests/test_secretary_erase_late.py::test_a_due_followup_waits_for_the_next_beat tests/test_secretary_revoke.py tests/test_secretary_sync.py tests/test_secretary_wire.py &
processes+=($!)
stage_three_run_group a tests/test_secretary_orders_kept.py tests/test_secretary_proactive.py tests/test_secretary_rules.py tests/test_secretary_rules_beside.py &
processes+=($!)
rc=0
for pid in $processes; do wait "$pid" || rc=1; done
pg_ctl -D "$D/pg" stop -m fast
test "$rc" = 0
```

收集使用 `python -m pytest -p no:cacheprovider -q --collect-only $(cat evaluation/offline-v3.txt)`。全库盘点使用单独同版导出并额外包含受版本管理的 `.env.example`，运行 `python -m pytest -p no:cacheprovider -q --collect-only tests`。在临时副本、临时 HOME、测试 DSN 和上述 Python 环境内执行。使用 `evaluation.engineering.collect` 读取九份 XML，并核对每个完整参数节点恰好出现一次。Swift 复现实参为 `swift-final2` 和同版导出目录，见[构建脚本](../docs/秘书三阶段备忘.md)。

## 冻结版定位记录

以下记录用于区分技术或业务原因。与候选结果分开，任何开发期成功都未补进候选。

| 临时标签 | 冻结或开发对照 |
|---|---|
| `stage3-memory-complete-base` | `26b2cf4a` 只加入 `test_stage3_memory.py`。四种截止日路径仅直接创建通过。29 项合计 4 过、25 失败。旧式弱记录的后补判断、候选与实际发送均在回归内 |
| `actions-base2` | `26b2cf4a` 加首批 18 个 `test_stage3_actions.py` 节点和恢复的 `test_two_changes_to_one_reminder_in_a_sentence`，19 个失败。新增三项回执与删除反例在开发版 `receipts1` 失败后修复 |
| `memo-base4`、`form-base5` | 原始采集设备 20 项和填表 43 项分别 15、32 失败。具体时序、权限及旧测试变化见[备忘](../docs/秘书三阶段备忘.md)和[填表](../docs/秘书三阶段填表.md) |
| `swift-base2` | 旧 Swift 实现叠加 5 个新测试方法全部失败，原测试 7 项通过。按方法计数，单个方法内可能有多处失败 |
| `report-base`、`mcore-base`、`times-base2` | 统计用例 1 失败、4 过。四个旧记忆断言复现失败。补回的夏令时及批量原子性 2 过，属于恢复覆盖。详见[断言审计](stage3-assertions.md) |
| `final1`、`draft-base`、`draft-candidate`、`draft-distinct-base` | 首个候选 `c1712ab7` 八组 3,231 过、1 失败，Swift 12 过。失败参数“存成草稿”在 `26b2cf4a` 与该候选各 7 过、1 失败。新增两项同按钮证据对照在旧版 1 过、1 失败。详见[同类根因](../docs/秘书三阶段填表.md#首轮完整选集发现的回执缺陷)。最终批次不计入前述任何运行 |
