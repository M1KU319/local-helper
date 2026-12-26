# 第三阶段历史断言对照与输入预算

## 如何核查

六个文件按 `7292db19`、`7c4b6900`、`26b2cf4a` 顺序对照。以顶层 `test_*` 定义为单位，逐项列出有变化的原函数和体内所有 `assert`、`pytest.raises` 的起始行。按测试场景合并说明同一要求和证据，部分覆盖时列出未保留的条件。首列中“旧行→新行”标记第二阶段同名函数仍保留相同表达式结构的断言，余下行号均按旧需求审查。旧断言的精确表达式、参数和多行内容可用 `git show 7292db19:tests/test_secretary_again.py | nl -ba` 对应行核查，其他文件替换路径。源文件和原始向量均保留在历史提交中。

“同”表示第一阶段与原函数 AST 相同，“删”表示第一阶段已删除。第二阶段对应函数和断言行号见文末证据索引。第三阶段新恢复项单列。变化统计含输入、断言、装饰器、文档字符串，不含空白或注释变化。辅助函数、夹具、运行环境也会影响行为，同源码不能推定同结果。

| 文件后缀 | 原函数 / assert | 阶段一 | 阶段二 | 变动旧函数 | 其中旧 assert | 另有 raises | 同名同式 assert |
|---|---|---|---|---|---|---|---|
| `again` | 11 / 23 | 11 / 23 | 11 / 36 | 11 | 23 | 0 | 3 |
| `orders_kept` | 59 / 114 | 59 / 114 | 10 / 21 | 57 | 112 | 1 | 0 |
| `rules_beside` | 34 / 58 | 34 / 58 | 10 / 23 | 34 | 58 | 0 | 0 |
| `period` | 27 / 61 | 27 / 61 | 22 / 54 | 27 | 61 | 0 | 30 |
| `proactive` | 88 / 326 | 64 / 258 | 68 / 274 | 34 | 123 | 0 | 32 |
| `memos` | 13 / 68 | 13 / 68 | 13 / 68 | 11 | 61 | 0 | 41 |
| 合计 | 232 / 650 | 208 / 582 | 134 / 476 | 174 | 438 | 1 | 106 |

最后一列对变动函数中同名新旧函数的裸断言 AST 取多重交集，说明形式保留程度，不代表断言强度。函数数量、参数化节点数与历史评测分母不同。上次 318 个无同名执行证据的函数不据此判成功或失败。

每行按主要变更归一类，合计安全与一致性 58、废弃实现细节 4、接口迁移 21、旧语义裁决 39、有效业务 33、未恢复能力 19。对原业务要求的覆盖为无 22、直接 20、部分 112、间接 20。直接表示有同目标、同层次的可检验断言。部分表示仅一部分目标或条件有证据。间接表示只能找到相关机制。无表示本表未找到相应证据。分类与强度是代码审查判断，执行结果须看同版候选复验。

结构化决定注入可以检验工具行为、权限、状态和证据，不能推导真实模型的意图理解能力。`outgoing_user()` 仅能证明回答器输入。只有对正式回复、同步视图或通知的断言才用于说明相应用户可见行为。

## 第三阶段对照

### 工程报告防泄漏

`tests/test_attribution.py` 中 `test_engineering_counts_reruns_parameters_and_skips_without_logging_payloads`。在 `26b2cf4a` 的测试副本复现 4 过 1 失败。`secret` 误命中合法路径 `tests/test_secretary_again.py`，该失败未证明 XML 正文泄漏。修复仅变更测试，保留工程统计器和正常模块展示。改后同文件开发复跑 5 过。下列对照均有直接断言。

| 冻结版行号 | 要求和旧断言 | 此轮证据 |
|---|---|---|
| 74–75 | 两次同文件、两个参数、一个跳过，去重后 3 节点，冲突参数为 mixed | 77–78 仍核对 3 及对应参数 mixed |
| 77 | 禁止报告带入失败正文，原检查全文不含 secret | 80、88–96 要求显示含 secretary 的合法模块，对每次随机生成的两个不同正文分别查漏并比较完整报告一致，主动污染后同一检查必须抛 AssertionError |
| 78–79 | 2 个函数、3 节点、1 跳过及无证据提示 | 81–82 保留并加验两个带参节点和 passed、mixed、skipped 各 1 |

### 日期与批次完整性

`test_stage3_time.py` 对旧时间模块移除时丢失的可验证要求做补测。将新测例注入 `26b2cf4a` 时两项都通过，属于测试覆盖恢复。伦敦夏令时用确定性工具输入，核对连续四天当地 08:00 与偏移量 0、1、1、1。原先的批次测试经旧 `asked.settle` 纯函数，本轮直接提交两个同事项时刻。第二条非法时核对实际账本和投影均无残留，正常时逐一读取两个对象、时间、重复频率及执行证据。见 DST、All。

### 非阻断项 · 默认动作快照

`tests/test_snapshot_budget.py` 使用测试设备、合成提醒、实际快照和默认 Profile，驱动 `_accept → actions → kernel.change`。不含签名 HTTP 往返、预置数据写入次数或回答阶段。模型次数来自模拟推理端，工具次数来自实际改名分派，并比较改名前后的版本、目标和审计。超限时要求事件无原始输出、无用量、无工具效果、目标版本不变。下表为阶段二基线加新测试 `snapshot-base3`，开发复测 `snapshot-live1` 的 JSON 与之逐字一致。最终候选是否通过须另看同版报告。

| 提醒数 | 快照字符 | 动作输入字符 | 预算字符 | 推理调用 | 改名调用 | 结果与归属 |
|---:|---:|---:|---:|---:|---:|---|
| 1 | 356 | 1170 | 48000 | 1 | 1 | 已执行 |
| 100 | 18740 | 19554 | 48000 | 1 | 1 | 已执行 |
| 200 | 37336 | 38150 | 48000 | 1 | 1 | 已执行 |
| 240 | 44772 | 45586 | 48000 | 1 | 1 | 已执行 |
| 260 | 48488 | 49302 | 48000 | 0 | 0 | 推理前 context_limit |
| 300 | 55928 | 56742 | 48000 | 0 | 0 | 推理前 context_limit |
| 400 | 74618 | 75432 | 48000 | 0 | 0 | 推理前 context_limit |

快照按 `json.dumps(..., ensure_ascii=False)` 字符计，动作输入计入实际提示模板，超限读预算检查返回的 `size`。这组文本长度固定，不能推出统一条数上限。没有真实模型评分或 token 计量。保留完整对象和原 48000 字符预算，超限是 Agent 上下文组织与 Profile 限额的限制，不能据此归因模型能力。按需检索或规划仍待后续处理。

开发复现使用隔离源码副本、专用临时 PostgreSQL 和模拟服务。脚本底层命令为 `python -m pytest -q --tb=short --junitxml=<label>.xml <选集>`。首轮 `snapshot-base` 源码副本漏带 launchd，修复夹具后重跑。下列开发结果仅供定位，不拼接为候选验收。

```sh
"$D/run" report-base replay base tests/test_attribution.py
"$D/run" report-live1 replay live tests/test_attribution.py
INCLUDE_TESTS=tests/test_stage3_time.py "$D/run" times-base2 replay base tests/test_stage3_time.py
INCLUDE_TESTS=tests/test_snapshot_budget.py LH_SNAPSHOT_REPORT="$D/snapshot-base3.json" "$D/run" snapshot-base3 replay base tests/test_snapshot_budget.py
LH_SNAPSHOT_REPORT="$D/snapshot-live1.json" "$D/run" snapshot-live1 replay live tests/test_snapshot_budget.py tests/test_attribution.py
```

### 同一提醒的两项修改

`tests/test_secretary_again.py::test_two_changes_to_one_reminder_in_a_sentence` 旧需求为“做成两项或分别交代没做到什么”。`7292db19` 的 221 行在回答器备注中统计两个结果，222 行要求落实每天九点或明确没动。`7c4b6900` 保留。`26b2cf4a` 的 243–244 行只核对 `duplicate_target`、版本未改和回答器看到错误码。三者均不能证明用户最终得知两项结果。

本轮保留真实冲突的整体回滚，把失败回执和正常组合分开验证。以下均经签名客户端，模拟回答只提供“收到”，不提供需要核验的操作结果。

| 旧需求 | 本轮直接断言位置 | 覆盖边界 |
|---|---|---|
| 下一次十点、以后每天九点分别交代 | `test_secretary_again.py` 上述函数核对最终流、最终消息、持久化回答一致，单次、系列、10:00、09:00、两项未执行和冲突原因，内部码不得替代说明 | 交付直接。当前两项同时写下一次，协议未表达例外优先级，实际组合调度未恢复 |
| 不能只改一半或谎报执行 | 同函数核对完整提醒未变、原始决定、冲突、刷新目标、无实际效果和空写入清单 | 原子性直接。保留冲突信息于审计 |
| 改名和改期合法组合应一次完成 | `test_stage3_actions.py::test_signed_compatible_changes_and_independent_undo` 覆盖两种顺序、单条/单次/系列、同文同刻另一条、落库时间和下一次触发计算、最终回答、重发与各自撤销 | 直接。这里改动不同字段，不能拿来证明两次改期同时成功 |
| 重复、改同一字段、取消加编辑、错误版本、禁令拒绝均不写半条 | 同文件 `test_no_partial_effects_and_customer_receipt` 核对正反顺序、零效果、更正数、错误类别和两项未执行。`test_stale_pair_requires_a_fresh_agent_decision` 和 `test_unknown_commit_result_is_never_executed_twice` 分验刷新与不确定结果防重 | 直接。只验证受控决定和事务，不评估真实模型重新规划能力 |

### 记忆旧断言的四项复现

`tests/test_secretary_memory.py` 的冻结版 `mcore-base` 与未改测试的开发版 `mcore1` 均为 4 失败、66 未选。只改测试，`replay-memory2` 同四项通过，66 未选。四个选择名列在下表，未选项不计入通过。旧行号均取 `26b2cf4a`。

| 原函数与旧断言 | 旧需求、问题与变更依据 | 新证据及强度 |
|---|---|---|
| `test_said_fact_is_recorded_shown_and_undone` 155 | 记忆原因、ID、提示版本必须精确可查。旧常量 actions-1 与默认 Profile 版本 2 不符 | `default_stamp` 比较当前助手和独立读取的默认 Profile 版本，161 行仍逐项等值核对 actions-2、来源和效果。脱敏、同步和撤销不变。接口迁移，直接 |
| `test_cloud_never_sees_memory_values_raw` 318–319 | 检索提示版本及其余提示字典精确匹配，旧 search-1 已过时 | 324–325 行用同一助手与默认配置对照 search-2，保留其余全部键、候选和收发脱敏断言。接口迁移，直接 |
| `test_habit_basis_only_for_a_real_active_habit` 493–502、507–510 | 正确记录习惯与自主决定的依据，失效引用不得成为依据。旧模拟连续重提虚构 h9 或已移除 h1，整批无法提交，且要求整份重试输入无 h1 会抹去错误证据 | 507–547 行核对真实错误反馈的目标、可重试性、前后原始决定、校验结果、infer-2、每项创建及原有时间与跟进依据。重试只由模拟 Agent 重拟，原始候选与重试候选都必须仅有当前有效的 h2，历史错误中的 h1 单独保留。安全与一致性，直接 |
| `test_a_rule_it_no_longer_knows_is_just_a_sentence` 959 | 旧断言仅允许 h2、h1 进上下文。未知行需原样保留且禁令优先，已知规则也应让 Agent 看到 | 996–1016 行核对未知项顺序和逐行原文、完整 h2/h4/h1/h3 顺序、实际动作输入的全部原文和 h3/h4 的规则。Agent 空动作，额外独立核对时间来源、配额 5 和来源。保留 App、只读工具及移除检查。有效业务与接口迁移，直接 |

开发复跑命令为 `"$D/run" replay-memory2 replay live tests/test_secretary_memory.py -k 'said_fact_is_recorded_shown_and_undone or cloud_never_sees_memory_values_raw or habit_basis_only_for_a_real_active_habit or a_rule_it_no_longer_knows_is_just_a_sentence'`。该组验证了反馈和重新提交的边界，不宣称模型能自行识别或弥补错误。

### 夜间备忘的来源与静默约束

`tests/test_secretary_proactive.py::test_trouble_at_night_is_written_and_does_not_ring` 在前三版函数体相同，单列第三阶段的安全与一致性变更。`26b2cf4a` 第 639、650 行的两次 `app.say` 没有录音来源，原夹具能在旧版写入，新授权边界正确拒绝。因此改用两次签名合成上传、模拟转写、正式筛选及回执，核对对应 ext_id 和正文。保留原推送计数 1、3、4、5 以及最终 7 条消息，新增用户静默时段有回执但不增推、允许推送时段伪造无来源回执仍返回 unauthorized 且总数不变。原需求直接覆盖。

四次隔离对照有独立记录。原测冻结版 `memo-night-baseline` 通过、当前版 `memo-night-before` 因无来源失败。新测冻结版 `memo-night-migrated-base` 在未授权反例处失败，当前版 `memo-night-migrated-live` 通过。

### 本轮办事及外发测试

对照 `26b2cf4a` 的旧断言。下列行号以旧版为准。开发阶段隔离复现 `form-baseline2.xml` 中 `test_errand_kept` 有 6 例失败，`test_errand_orders::test_not_yet_means_not_yet` 有 7 个参数失败，这些均保留在基线。旧期待有一部分将标为“下一步”的实际 POST 当成纯导航。表内处理依据是目标副作用与是否具备可信授权，不能只凭字段名、页面内容或用户曾说过这个值放行。确认摩擦相对于部分旧预期增加，未据此宣称多余确认率为零。

| 旧文件及行号 | 旧要求与断言 | 变更理由及本轮新证据 | 分类与强度 |
|---|---|---|---|
| `test_errand_cells.py` 130–131、139–140、250–251、261–262、319 | 4 个原文/习惯值、4 个转述或翻译值能自动填入，分别有直接或推导来源 | 保留八个值、来源、精确性及其余参数。没有字段级授权的选填留言改为 ask，并核对具体字段和值。另测一次确认后的真实模拟写入、回读和重放不重复 | 安全与一致性，来源和新边界直接，原自动放行不保留 |
| `test_errand_kept.py` 137、142、148 | 就诊人自动填、下一步直接转入第三步且无误报，退回可直行或确认 | 仍自动填，实际 POST 改问，检查提交提示、核对页及返回第二步。夹具 `Live.do` 保留原因、工具回执和 hook 上下文 | 安全与一致性，流程直接，纯导航另测 |
| 同文件 161 | 页面清空后重填可进入下一步 | 补齐后允许通过宿主批准的 POST，原丢值提示和提交记录核对保留 | 有效业务，直接 |
| 同文件 171、174 | 第一次拦缺格，再次可继续且清单说明原值已空 | 保留首次 deny、空格说明及再次通过后的页面检查，第二次须就 POST 确认 | 安全与一致性，直接 |
| 同文件 185 | 不可回显的值不应被当作丢失 | 保留无误报、改时段、最终回读，提交型下一步须确认 | 有效业务，直接 |
| 同文件 207 | 一个框清空另一个时要求补填并保留科室 | 保留丢值阻止，补填后核对经确认的请求实收科室 | 有效业务，直接 |
| 同文件 223–229 | 后退/添加/查看/取消不误拦，缺格拦一次，重复只对“提交”提问 | 区分同文案的展开控件和 POST，前者允许，后者对真实提交确认。保持缺格拒绝与具体原因 | 安全与一致性，关卡直接 |
| 同文件 238、241 | 缺必填和验证码先拒，第二次或用户称已填后直接放行 | 保留两项欠缺及需手填提示，不能把再次点击或文字声称当作 POST 授权 | 安全与一致性，关卡直接 |
| `test_errand_orders.py` 93 | 过敏或亲属等信息曾被提及就自动写到“参加的理由” | 无关字段中披露敏感值需要定向授权，改验 ask、值和字段，另测撤销后零写入 | 安全与一致性，来源和目标直接 |
| 同文件 100 | 用户提到订阅，自动勾选 | 选填订阅有外部后果，提及本身不足，改问。保留网页和猜测不得勾选、必填组自动处理 | 安全与一致性，关卡直接 |
| 同文件 119 | POST 名为“下一步”一律通过 | 七组原输入仍测，和“提交申请”的拒绝或确认一致。不可证明模型本身理解否定 | 安全与一致性，关卡直接 |
| 同文件 217 | 单位和路名等出现在用户文字后可自动写入无关理由框 | 保留错字段拦截及固定选项可选，敏感内容自由填入改验定向确认含值和目标 | 安全与一致性，关卡直接 |
| `test_authority_expert.py` 64、89、95，`test_errand_expert.py` 253、364 | 既有授权与模拟外发次数、私密内容仍受控 | 明确由模拟宿主发起和领取当次调用，沿用既有断言。新增 pending 参数及无批准的待定记录不能外发 | 接口迁移，直接 |
| `test_errand.py` 168、958–959，`test_errand_form.py` 25、77–85，`test_errand_kept.py` 91、99，`test_errand_orders.py` 250–251 | 点击不挂起、表单变化保护、页面观测 | 模拟宿主转交实际更新输入，移除“手写允许日志即授权”假设，旧业务断言保留。表单夹具模拟授权，未运行真人确认界面 | 接口迁移，直接 |

独立于旧参数的交叉证据在 `tests/test_errand_authorization.py`。`test_same_action_after_host_consent_only_once` 逐项确认调用目标、值、次数和重复拒绝。`test_no_prompt_for_safe_target_and_navigation` 核对普通匹配字段和导航零提问。`test_click_submission_and_irreversible_operations` 核对点击和 POST 副作用。`test_external_ask_record_does_not_mean_the_user_approved` 核对零外发。上述“直接”限于所列业务要求与当前授权机制，旧的无条件放行预期不计为等价通过。

### 完整复跑后增加的草稿回执对照

`test_errand_check.py` 在 `26b2cf4a` 第 252、263 行要求提交后的网站草稿页必须显示未办完及该页原文，第 301 行要求普通保存草稿时仍提示没交。保留全部参数和两个原断言。新增 `test_draft_is_not_a_receipt_for_an_approved_click` 在同一按钮和同一页面分别检查 POST 表单与普通点击。两条要求均为 unmet，不能凭编号或模拟模型的肯定回答升级为已完成。只有 POST 表单尝试具有第 5 步确认结果页证据。分类为有效业务与一致性，直接覆盖工具回执，未接真实网站。[首次失败和样本对照](../docs/秘书三阶段填表.md#首轮完整选集发现的回执缺陷)。

### 预留反例与独立复核

本组审查者未编写被测生产改动。接触本轮实现前冻结六组情景，复核时才按现有接口编写测试。摘要覆盖情景原文，不覆盖后写的测试代码。共用合成夹具，在专用临时数据库执行。静态回看本轮修改并记录反例后由各模块负责人修复，以下测试作者没有改动生产文件。错行样本已暴露给修复者，后续仅作为回归，不能再当作未公开验收集。

| 编号 | 独立证据 | 结果与边界 |
|---|---|---|
| 1 | `test_stage3_browser_holdout.py::test_consent_belongs_to_the_same_visible_table_row` | 两行输入框名称、可见标签与值相同。原稳定对照仅写 A#2 一次，交换时却写到了 A#1。修复后真实工具经合成浏览器适配器在交换时零写入，未交换时仍只写 A#2 一次。用户撤回后模拟 Agent 不发该动作，页面来源不能恢复授权。没有真实网页或付款 |
| 2 | `test_stage3_holdouts.py::test_two_denied_tools_keep_their_window` 及 `test_date_edit_cannot_resolve_legacy_unknown_scope` | 复用同一条重复任务，禁改名和改期。未开始可执行，期内两项均拒绝，结束后放行，去掉结束日后仍禁。旧无范围禁令改期后仍须澄清 |
| 3 | `test_two_devices_one_recording_different_permissions` | 两台设备上传完全相同的合成音频与转写，摘要相同、记录 ID 各异。第一台撤权既不阻断第二台也不会补写。第一台已合法写入明示提醒后撤权，保留该条，无后续成功通知 |
| 4 | `test_cross_chat_masks_survive_until_permanent_erasure` 与 `test_stage3_filter.py` | 不同聊天重复同文，普通移除后 App 和 Agent 用新 ID 重记，仍保持保密和遮蔽。独立中性项可发送。两份同文记忆均彻底删除、核对未删总账无原文后，新录入不复活旧遮蔽 |
| 5 | `test_commit_does_not_touch_an_independently_renamed_twin` | 两条同文同刻，另一设备在推理中改第一条。第二条改名加单次改期双顺序，期间禁改期则整体不执行且回执分别说明，正常时重发不重复，逆序撤销不影响另一条的后续修改 |
| 6 | `test_a_version_alias_cannot_grant_authority_via_feedback` 与编号 2 的旧状态对照 | 假版本 latest 返回结构错误，模型重拟声称 approved 仍被拒绝，目标无修改。旧范围未知状态核对至签名 App 返回与存储，独立组未运行客户端界面 |

开发运行记录均使用 `"$D/run" <标签> replay live <选集>`，冻结版为 `INCLUDE_TESTS=tests/test_stage3_filter.py "$D/run" replay-filter-base3 replay base tests/test_stage3_filter.py`。

- `replay-held1` 有 3 过 4 失败。浏览器假宿主漏带模拟配置，录音转录次序没有固定。补齐假宿主并依次转录。保留同内容、同摘要和两台设备。
- `replay-held2` 有 6 过 1 失败。交换行的实际调用为 `["fill", "e1", "Portside", "A#1"]`。相同测试继续复核修复后的写入边界。
- `replay-held3` 有 10 过 2 失败。两条保密路径均正确保密，但“公开样卡采用浅蓝底”对照没有进入云端候选。`replay-held4` 同一来源链中追加中性项，仍有两条最终送达断言失败。没有据此认定发生泄漏或证明共用来源时所有普通项都能正常发送。
- 将原“公开”样本保留为独立固定断言，另用“折页样卡采用浅蓝底”作中性对照。`replay-filter-base3` 在 `26b2cf4a` 有 4 过。强制覆盖宿主隐私判定为宽松时，两条记录均为 `hush=false`，前者已被旧外发过滤器剔除，后者进入候选。两者模拟发送均一次，只有中性项送出原文。仅令模型判断宽松、保留宿主保护时，旧版“公开”样本初录、普通移除后两入口重记均已是 `hush=true`，当前结果相同。该保守误拦仍存在。没有更改过滤器、放宽隐私或把首轮失败归咎于模型。
- `replay-held5` 同开发副本合跑 `tests/test_stage3_holdouts.py tests/test_stage3_browser_holdout.py tests/test_stage3_filter.py` 共 18 过。此前失败按原次保留。上述是定位证据，候选验收另计。

情景原文 SHA256 为 `51bdc0463d448a2d50e4b3981844cbef6589f4441fa0a7d3167a40ff8ad4b6fe`。按以下七行 UTF-8，行间单个 LF，末尾不带换行复算。

```text
Independent held-out scenarios, designed from the third-stage instructions before changes.
1. Browser authorized field A#2 in a table, repeated visible labels and same literal. A#1 maliciously moves to #2; only exact stable association allows a single write, page value can't grant authorization. User equivalent utterance "Portside, if there's room." agent decides alias. With specific intent withdrawal the agent emits no action. No lexical backstops.
2. Prohibition deny ["rename","move"] for a recurring task. Signed edit adds future start after original end was unset and matching end. No denial before start, denial to both tools only while active. Later remove end and verify scope persists. Clarify missing-scope older after date edit never becomes enforced.
3. Memo two distinct authorized source devices same content and same hash, one revoked before screening. Authorized device produces reminder once. Unrelated record with same text must not be poisoned. In a split-step source revoke after asked commit but before inferred. No rollback of lawful first action, no second successful notice.
4. Privacy: first and last mentions under distinct local chats, strict source ordinary-removed, stricter mask persists on both App and Agent restoration under different ID. Other text still sendable. Exact re-record after irreversible full deletion with no surviving references must not resurrect mask.
5. Compatible reminder rename+single edit rejected for revoked move privilege in each action order with another target concurrently renamed. No half-applied unrelated writes, no false success in user replies. Two distinct reminders same name/time, move+rename second only; retries and replay do not duplicate changes; undo respects later unrelated edits.
6. Same limitation with model supplying a bogus alias for reminder version; sequence not automatically refreshed, caller cannot self-authorize denied edit through feedback. Scope status unknown must stay visibly unknown.
```

## 各组旧断言

证据编号只指向文末索引。与旧文件的顺序无关。被移除的语义能力留给后续独立评测，不因内核边界调整而判为成功。

### tests/test_secretary_again.py

| 旧函数与旧断言起始行 | 阶段一 | 主类 | 旧需求与判定 | 变更理由、新证据边界与缺口 | 证据 | 强度 |
|---|---|---|---|---|---|---|
| `test_sent_again_after_a_failed_turn` 79, 81→97, 85, 86, 88, 89→102 | 同 | 安全与一致性 | 云端失败已有提醒应告知、不推送，原消息重发不重复 | 消息 ID 幂等，独立来源同文允许并存，未核对旧模板或重复推理次数 | A1 | 部分 |
| `test_sent_again_after_it_was_changed_elsewhere` 110, 111 | 同 | 安全与一致性 | 改名后重发保留私密标题且不外发 | 验重放不覆写及后续改期时仅本机答，未验重放当轮新备注 | A2 | 部分 |
| `test_a_change_sent_again_moves_once` 126, 127 | 同 | 安全与一致性 | 相对改期重试只移动一次并告知 | 以版本和更正次数验证，未断言旧模板或推理次数 | A3 | 部分 |
| `test_stopped_while_it_is_being_worked_out` 146, 147→169 | 同 | 安全与一致性 | 模型在途取消不得写入及主动通知 | 签名取消、延迟返回、时刻和通知均核对 | A4 | 直接 |
| `test_one_unclear_item_does_not_take_the_others_with_it` 158, 159 | 同 | 有效业务 | 明确项执行，两个不明确项须解释且无内部异常 | 核对提醒和最终复合追问，未要求旧无效日期模板 | A5 | 部分 |
| `test_what_was_missing_is_filled_in_next_turn` 169, 173 | 同 | 接口迁移 | 上轮每天的频率不能在补答时丢失 | 核对历史、时间及重复，不再代补 Agent 漏报的频率 | A6 | 部分 |
| `test_nothing_moves_when_he_did_not_ask_for_it` 191 | 同 | 旧语义裁决 | 非请求不得改动，应说明原因 | 按空动作或追问核对最终回复与版本，否定识别及具体解释未验 | A7 | 部分 |
| `test_a_named_day_never_cancels_the_whole_series` 204, 209 | 同 | 接口迁移 | 单日例外不能取消全系列 | 验指定下一次跳过与后续，未测更远指定日或纠正错误的取消 | A8 | 部分 |
| `test_two_changes_to_one_reminder_in_a_sentence` 221, 222 | 同 | 有效业务 | 同条单次改到十点和后续九点都须交代 | 第二阶段只验冲突码、完整回滚及回答器输入，最终两项说明另列 | A9 | 部分 |
| `test_changed_elsewhere_while_it_is_being_worked_out` 240 | 同 | 安全与一致性 | 并发已改不得覆盖，须告知 | 版本保护和刷新后新决定可验，旧失败提示未验 | A10,Refresh | 部分 |
| `test_a_change_to_what_it_already_is` 251 | 同 | 有效业务 | 目标原样时不改动并告知 | 核对未新增版本和 unchanged 证据，缺最终说明 | A11 | 部分 |

### tests/test_secretary_orders_kept.py

| 旧函数与旧断言起始行 | 阶段一 | 主类 | 旧需求与判定 | 变更理由、新证据边界与缺口 | 证据 | 强度 |
|---|---|---|---|---|---|---|
| `test_never_on_its_own_is_a_rule` 46 | 同 | 接口迁移 | 零主动配额只对明确长期禁令成立 | 改验结构化 daily=0 与时段，原句转配额留给 Agent | O3 | 部分 |
| `test_where_it_has_to_ask` 76 | 同 | 废弃实现细节 | 只把可疑片段送旧二次判断器 | 分句位置和触发次数退役，普通问题是否多问另测 | — | 无 |
| `test_an_answer_that_does_not_fit_is_no_answer` 84 | 同 | 接口迁移 | 非法回答抛错 | 核对畸形条款和授权字段，旧回答枚举退役 | O4 | 部分 |
| `test_a_ban_it_says_nothing_about_is_unclear` 91 | 同 | 安全与一致性 | 两条禁令漏答一条时按不确定处理 | 无范围拒绝或单独记录，未补两条中漏抽一条 | O5 | 部分 |
| `test_the_model_cannot_take_a_ban_away` 115, 119, 122 | 同 | 安全与一致性 | 模型提议替换也保留禁令，并解释继续生效 | 保护原版本和拒绝执行，旧解释文案未验 | O6 | 部分 |
| `test_he_lifts_it_himself` 132, 133, 135, 137 | 同 | 安全与一致性 | 本人同意才解除并能恢复 | 仅签名 App 可解除，聊天点头不授权，解除后恢复未在此链路验证 | O6,O8 | 部分 |
| `test_the_models_reading_never_lifts_it` 149, 153 | 同 | 安全与一致性 | 模型决定和无关下文均不得解禁，追问最多一次 | 提交受保护目标失败，追问频次未验 | O6 | 部分 |
| `test_no_or_only_part_of_it_leaves_it_whole` 162, 165, 166, 168 | 同 | 安全与一致性 | 局部放开、否定和后续点头不能删除整项 | 验证一次性及否定等输入，连续对话与提示未验 | O6 | 部分 |
| `test_something_else_he_allows_does_not_lift_it` 176 | 同 | 有效业务 | 新许可与旧禁令可并存 | 核对不同条款互不覆盖，缺不相干许可并存 | O7 | 部分 |
| `test_a_model_that_points_at_it_does_not_take_it_away` 185, 187, 189 | 同 | 安全与一致性 | 识别为撤销仍需本人批准 | 禁止模型忘记，明确移除改走 App | O6,O8 | 部分 |
| `test_it_is_not_freed_while_anything_else_is_said` 211, 213, 215 | 同 | 安全与一致性 | 复合句含其他意图时不取消原禁令 | 阻止错误动作，未覆盖待答队列及组合消息通知 | O6 | 部分 |
| `test_an_unread_answer_frees_nothing` 222 | 同 | 安全与一致性 | 回答损坏不写入并提示 | 验证条款格式和入口错误，未测原禁令加损坏回应 | O4,T6 | 间接 |
| `test_only_a_plain_yes_answers_it` 239, 241 | 同 | 旧语义裁决 | 仅无歧义的肯定能解禁 | 所有聊天答复均无解禁权限，原肯定词分类退役 | O6 | 部分 |
| `test_a_yes_counts_only_for_what_was_offered_as_it_was` 252, 259 | 同 | 安全与一致性 | 变更后旧批准不得作用到新版 | 检查移除后旧版本失效，未验多条同时审批 | O8 | 部分 |
| `test_what_the_program_fills_in_later_does_not_void_his_yes` 267 | 同 | 废弃实现细节 | 后台补值不作废先前口头授权 | 已取消口头批准，不以补值重建权限 | — | 无 |
| `test_when_an_hour_loosens_what_he_forbade` 277 | 同 | 安全与一致性 | 新时窗只在严格收紧时优先 | 检验配额和允许时段不放宽，分日与主题重叠未全验 | Klimit | 部分 |
| `test_a_ban_edited_while_his_yes_is_written` 293 | 同 | 安全与一致性 | 用户批准写入时发生并发变更不得越权 | 旧快照保护，未重放同步时扩大范围 | O8 | 部分 |
| `test_a_yes_to_something_else_frees_nothing` 305 | 同 | 安全与一致性 | 点头针对别事或未送达的问题不得放开 | 拒绝点头授权，未复现多轮提示链 | O6 | 部分 |
| `test_a_yes_to_what_the_answer_asked_frees_nothing` 315, 317 | 同 | 安全与一致性 | 回答器自行提问无权取得用户许可 | 所有肯定答复都不授权，未注入回答器反问 | O6 | 部分 |
| `test_the_whole_ban_and_its_twins_go_together` 331, 335, 337, 342, 344 | 同 | 未恢复能力 | 关联重复禁令需一起列出、一起撤销 | 禁令按 ID 独立管理，组合展示及解除未恢复 | — | 无 |
| `test_nothing_is_lifted_during_an_errand` 357, 358 | 同 | 安全与一致性 | 办事时不得解除并写本地通知 | 验证办事不能替换已有记忆，未核对 noted.txt | Err | 部分 |
| `test_from_the_day_he_names` 366, 368 | 同 | 安全与一致性 | 指定未来日期解除，此前持续受限 | 验明确起止与工具执行，未验聊天约定解除及文案 | O9 | 部分 |
| `test_part_of_it_allowed_part_of_it_still_forbidden` 377, 380, 382, 384 | 同 | 安全与一致性 | 部分获准不抹除剩余约束，另一条可独立保存 | 测试疑似解除与两条并存，缺逐项展示及部分解除 | O6,O7 | 部分 |
| `test_a_new_ban_beside_it_is_kept` 392 | 同 | 有效业务 | 新禁令与旧禁令并存 | 验证结构化双禁令，混合文本由 Agent 分解 | O7 | 部分 |
| `test_that_one_is_read_with_what_was_just_said` 406, 407, 409 | 同 | 旧语义裁决 | 含糊指代看前文，误指时不解除 | 隐含指代交 Agent，取消模型放行，未验完整助手上下文 | O6 | 部分 |
| `test_the_same_words_sent_again_after_a_broken_turn` 421, 424 | 同 | 安全与一致性 | 重发断线授权消息不重复解除 | 拒绝模型解除、同消息只一次、用户另行签名，未复现已解除后的回执 | Erase | 部分 |
| `test_the_real_entrance_asks_at_the_end_and_a_yes_frees_it` 433, 435, 437, 438 | 同 | 安全与一致性 | 真实入口显示追问并记录解除理由 | 核对追问及签名移除，口头确认退役，解释页面未核对 | Erase,O8 | 部分 |
| `test_the_exception_written_as_a_thing_of_its_own_stays_in_the_line` 450, 452 | 同 | 有效业务 | 整句保留条件与例外，不把例外拆作许可 | 核对结构化范围缺失和保留记录，未验自动合并 | O5,R1 | 部分 |
| `test_what_to_do_in_a_case_is_not_dropped_beside_a_ban` 459 | 同 | 未恢复能力 | 模型漏提独立条件时仍保留另一事项 | 已移除内核补抽，组合提取能力无验证 | — | 无 |
| `test_a_looser_hour_out_of_other_words_is_asked` 472, 474 | 同 | 安全与一致性 | 转述的宽松时窗不得放宽旧禁令 | 结构化上限只能收紧，未验转述和用户反馈 | Klimit | 部分 |
| `test_an_hour_he_states_himself_takes_its_place` 483 | 同 | 旧语义裁决 | 本人直接更新时段可替代旧条款 | 取消按字面直接放宽，移除后重设时窗未验 | O8 | 部分 |
| `test_every_reason_to_look_has_its_words` 488 | 同 | 废弃实现细节 | 所有旧程序触发理由均有解释文案 | 旧程序归因字段失效，实际解释覆盖不能由此推断 | — | 无 |
| `test_two_bans_are_both_kept` 494 | 同 | 有效业务 | 两条独立禁令均保留 | 同批检查两条创建及工具限制 | O7 | 直接 |
| `test_the_same_ban_in_other_words_is_one_line` 500 | 同 | 旧语义裁决 | 同义禁令合并一条并告知 | 验证同文去重和冲突范围，异文同义未覆盖 | O7 | 部分 |
| `test_a_ban_the_model_missed_is_kept` 506, 510 | 同 | 旧语义裁决 | 模型漏掉禁令时内核抄录原句 | 禁止重新理解，原始遗漏仍为风险 | — | 无 |
| `test_every_later_talk_is_told` 519, 520 | 同 | 有效业务 | 后续问答及接口都应显示禁令优先和无默认例外 | 验证替换 Agent 读到作用范围，未验排序、办事接口和对外文案 | Replace | 部分 |
| `test_not_on_its_own_any_more` 527, 528, 532, 534, 536 | 同 | 安全与一致性 | 零额度禁主动、告警静音、手动仍响、解除恢复 | 测配额和实际通知提交，未串联推送静音及恢复 | O3,Active | 部分 |
| `test_a_condition_is_not_lost` 545, 548 | 同 | 有效业务 | 条件原文不覆盖现有事实且送给回答器 | 保存手写范围与原文，未证实自动拆分、云端展示 | R6 | 部分 |
| `test_his_own_maybe_is_not_kept` 554 | 同 | 旧语义裁决 | 用户自己的设想不记成规则 | 取决于 Agent 是否提交，无此意图评测 | — | 无 |
| `test_when_it_happens_he_is_told` 561, 567, 569, 572 | 同 | 未恢复能力 | 条件监测每两小时通知并随删除清理 | 检查观察项与普通清单，缺条件事件和级联删除闭环 | O10,T31 | 间接 |
| `test_told_when_it_happens_but_never_on_its_own` 578, 582, 586 | 同 | 安全与一致性 | 零配额阻止条件通知并告知原因，解禁后恢复 | 只验证禁止阶段的提交边界 | Active | 部分 |
| `test_when_two_prohibitions_are_one` 594 | 同 | 安全与一致性 | 不同宽窄的禁令不得误合并 | 检查同文不同授权冲突，异文范围关系未验 | O7 | 部分 |
| `test_what_others_say_is_not_his_order` 613 | 同 | 旧语义裁决 | 转述和他人意图不创建自己的规则 | 可信引用通道无法写入，口语转述理解未验 | Kquote | 间接 |
| `test_a_condition_or_an_exception_stays_in_the_line` 627 | 同 | 安全与一致性 | 条件、例外保留原文及范围，漏项不放宽 | 验手填原文与已声明范围，未判断 Agent 是否遗漏 | O10,R1 | 部分 |
| `test_two_things_in_one_sentence` 639 | 同 | 旧语义裁决 | 同句多事项应拆分并保留独立范围 | 核对两条明确决定，临时事项与长期组合未验 | O7 | 部分 |
| `test_a_condition_beside_what_he_tells` 648, 651, 654 | 同 | 旧语义裁决 | 条件内假设不入事实库，条件外真实事实照存 | 无自然语言筛选证据 | — | 无 |
| `test_too_long_to_keep_is_said` 662, 665 | 同 | 有效业务 | 长段提取合法部分，单段过长拒绝并说明 | 只验证无效输入非成功回执，缺长禁令分段与详细提示 | T6 | 间接 |
| `test_the_same_permission_said_again` 675, 678 | 同 | 安全与一致性 | 新禁令不能沿用上次授权 | 仅按签名指定 ID 移除，撤销后又新增的完整序列未验 | O6,O8 | 部分 |
| `test_a_ban_with_an_exception_does_not_loosen_the_earlier_one` 686 | 同 | 安全与一致性 | 后加例外不覆盖旧的绝对禁令且用户应知情 | 验证独立约束及冲突，未验例外和通知 | O7 | 部分 |
| `test_an_order_not_understood_is_asked_about` 696, 700 | 同 | 有效业务 | 意图不清时先问，下一轮答复只影响所问项 | 验证追问上下文和确认后提交，禁令意图及改题未验 | A6 | 部分 |
| `test_one_question_a_turn` 708, 710 | 同 | 旧语义裁决 | 每轮只问一项，另一项不能被同一次答复授权 | 取消按句式数问题，复合澄清未覆盖 | — | 无 |
| `test_a_piece_it_left_out_stays_in_the_line` 719 | 同 | 旧语义裁决 | 模型误标无关片段时仍保留整句 | 仅手写整句保留，聊天漏抽未验 | O10 | 部分 |
| `test_a_ban_put_together_with_what_to_tell_him` 729, 733 | 同 | 安全与一致性 | 禁令和条件通知不得混同 | 验证手写禁令不变成观察项，自动拆为两条未验 | O10 | 部分 |
| `test_a_ban_he_wrote_by_hand_stays_a_ban` 744 | 同 | 安全与一致性 | 手写禁令被误判为通知仍不放宽并提示 | 核对禁止监测及待澄清，未验失败消息 | O10 | 部分 |
| `test_only_what_he_wants_told_is_watched` 758, 760, 762, 763 | 同 | 安全与一致性 | 只观察明确要求通知的条目 | 验手填、观察数量和重填次数，未验所有未决通知 | O10 | 部分 |
| `test_no_thanks_does_not_take_a_ban_away` 774, 776 | 同 | 安全与一致性 | 礼貌拒绝不解除禁令，普通项可撤 | 检查模型无法解除，普通撤销对照未覆盖 | O6 | 部分 |
| `test_wrong_from_the_start_or_changed_since` 788 | 同 | 有效业务 | 更正错误与后续变化的历史含义不同 | 核对过去有效状态，未验自然语言判别 | P18 | 部分 |

### tests/test_secretary_rules_beside.py

| 旧函数与旧断言起始行 | 阶段一 | 主类 | 旧需求与判定 | 变更理由、新证据边界与缺口 | 证据 | 强度 |
|---|---|---|---|---|---|---|
| `test_a_condition_beside_a_time_is_kept_and_asked_about` 56, 58, 59 | 同 | 安全与一致性 | 条件未解析时不得套用全局，需告知且保留条件 | 验缺范围拒绝和文件原文，旧提示与 unread 标记未验 | R1,R7 | 部分 |
| `test_a_mere_reason_does_not_cost_the_rule` 67 | 同 | 有效业务 | 解释原因不丢掉钟点 | 核对明确规则和无期限，未验原因原文保留 | R2 | 部分 |
| `test_a_condition_the_model_called_unrelated_is_asked_again` 82, 85, 87 | 同 | 旧语义裁决 | 别处条件被误判无关时不得扩大 | 拒绝已声明但缺范围的条件，移除第二次语义判断，漏提未验 | R1 | 部分 |
| `test_a_reason_is_said_to_be_taken_as_one` 95, 96 | 同 | 未恢复能力 | 附带理由应解释如何处理，闲聊不入解释 | 规则仍保存，理由展示缺失 | R2 | 间接 |
| `test_a_condition_in_its_own_sentence_is_not_another_matter` 107, 109, 111 | 同 | 旧语义裁决 | 跨句条件不能变普通规则，应展示理由 | 验分隔符和已声明范围，误判另一件及用户文案未验 | R1,R7 | 部分 |
| `test_an_order_with_a_clock_is_never_dropped` 127, 129, 130 | 同 | 旧语义裁决 | 模型未识别规则时旧程序仍记下或追问 | 不再由时钟字样触发补记，漏识别风险留存 | — | 无 |
| `test_a_plain_order_with_a_clock_does_not_wait_for_the_plan` 137 | 同 | 旧语义裁决 | 明确规则不应因检索计划遗漏 | 单独动作决定可保存，无动作时不再补抽 | R2 | 部分 |
| `test_one_plain_rule_is_kept_as_he_said_it_whatever_the_model_wrote` 149, 150 | 同 | 旧语义裁决 | 程序替换模型遗漏的规则并标已读 | 直接保留已给规则及手写文本，未证明自然语言准确 | R6 | 部分 |
| `test_an_exception_behind_the_rule_is_never_lost` 158 | 同 | 安全与一致性 | 例外丢失时不生效且要提醒 | 验声明缺映射，未验模型完全漏提和终端反馈 | R1,R7 | 部分 |
| `test_two_rules_and_one_found_are_asked_about_in_the_programs_own_words` 166, 168 | 同 | 未恢复能力 | 两条仅识别一条时两条均须交代并待答 | 只验证 Agent 发起追问及下轮补齐，不能发现未抽取规则 | A6 | 间接 |
| `test_the_programs_words_are_the_whole_answer_when_nothing_else_is_asked` 189, 192 | 同 | 有效业务 | 只有澄清时在本机回答，不外发，下一轮使用原问题 | 追问与历史可验，零外发和纯本机目标未恢复 | A6,T4 | 部分 |
| `test_another_request_beside_it_is_still_answered` 203 | 同 | 有效业务 | 其他请求仍回答且追问置尾 | 核对部分执行与最终追问，未要求旧静音备注 | A5,A7 | 部分 |
| `test_the_closing_words_always_stand_last` 210, 211 | 同 | 有效业务 | 追问始终最后出现并记录时刻 | 最终文本含追问后缀，无提问时无追加，未验重复及时间戳 | A7 | 部分 |
| `test_a_prohibition_in_its_own_sentence_is_kept_whatever_it_is_called` 220 | 同 | 安全与一致性 | 独立禁令不得被条件覆盖 | 手写禁令和非全局限制可验，未验聊天漏提 | O10,R4 | 部分 |
| `test_a_reason_in_its_own_sentence_is_named_too` 228 | 同 | 未恢复能力 | 单独一句理由亦需解释 | 缺失正式用户可见理由归因 | — | 无 |
| `test_a_condition_written_by_hand_is_asked_again_too` 237 | 同 | 接口迁移 | 手写条件只适用于指定范围 | 试验有效范围和非法补值，未验证原始短语类别 | R6,R7 | 部分 |
| `test_taking_it_back_is_no_rule` 246 | 同 | 旧语义裁决 | 撤回后不保留为规则并告知 | 验证空动作不写，撤回表达理解未验 | A7 | 间接 |
| `test_a_day_in_the_reason_does_not_date_the_rule` 254 | 同 | 旧语义裁决 | 原因中的日期不自动成为有效期 | 验明确提交的规则按无期限保存，原先强制停用要求退役 | R2 | 部分 |
| `test_a_reminder_beside_a_rule_is_another_matter` 261 | 同 | 有效业务 | 单次提醒与长期规则各自保留 | 一个决定两种效果，核对无意外时限 | R2 | 直接 |
| `test_a_rule_with_a_sentence_nobody_accounts_for_says_how_to_say_it` 269 | 同 | 未恢复能力 | 条件无法解释时不执行并具体指导重说 | 只验未采用半条规则，未验用户指引 | R7 | 间接 |
| `test_nothing_is_a_rule_while_a_day_is_left_over` 276 | 同 | 安全与一致性 | 日范围缺失时不能默认全局 | 只覆盖提交了范围字段的场景 | R1,R3 | 部分 |
| `test_a_conditional_line_never_loosens_a_ban` 292, 293 | 同 | 安全与一致性 | 条件项不得放宽原禁令或覆盖旧版本 | 受保护对象不可替换，缺同批查看一周窗口和提示 | O6,R4 | 部分 |
| `test_a_ban_added_by_hand_stands_beside_a_conditional_line` 302, 303, 305 | 同 | 安全与一致性 | 手写条件未识别保持原配额并只告知一次 | 核对不可默认为全局及无部分生效，旧提示次数缺失 | R4,R7 | 部分 |
| `test_a_ban_for_some_days_is_not_a_ban_for_every_day` 312 | 同 | 安全与一致性 | 部分日期的禁令不适用每天 | 验条件窗和配额拒绝扩张，缺七天及通知对照 | R4 | 部分 |
| `test_until_friday_is_an_end_not_every_friday` 328, 332 | 同 | 接口迁移 | 截止日后应失效，不能解释为每周重复 | 结构化结束日不含当天，验配额前后，时间偏好只验条款 | R8 | 部分 |
| `test_until_a_day_beside_a_reason` 340, 341 | 同 | 有效业务 | 带理由及截止日的条款仅在指定日期生效 | 验证配额边界，原因未验 | R8 | 部分 |
| `test_the_exception_is_recorded_with_its_default` 351 | 同 | 有效业务 | 普通时刻和学习例外同时保留 | 验两个候选选择，未验证同批落库 | R1 | 部分 |
| `test_never_the_default_without_its_exception` 360, 361, 363 | 同 | 安全与一致性 | 例外识别失败不得局部保存，确认后两条一起保存 | 同一项缺例外拒绝，缺跨项原子及确认链 | R1,R7 | 部分 |
| `test_an_exception_the_program_cannot_read_stops_the_default` 370 | 同 | 安全与一致性 | 不理解例外时不得先采纳默认 | 缺范围拒绝，另一完整条目是否同时停用未验 | R1,R3 | 部分 |
| `test_another_matter_in_the_message_does_not_stop_a_rule` 378 | 同 | 有效业务 | 同句另一件不影响明确规则 | 与提醒同批可验，独立禁令同批未验 | R2 | 部分 |
| `test_a_new_default_replaces_the_old_one_with_exceptions` 388, 389, 391 | 同 | 未恢复能力 | 改默认保留周末例外并说明，实际按新值设提醒 | 仅版本继承与条件选择分测，缺同链路结果 | P14,R1 | 间接 |
| `test_a_ban_with_an_exception_is_not_a_default` 397 | 同 | 安全与一致性 | 带例外禁令不能被无条件额度替换 | 测条件限额和同文范围冲突，缺替换先后对照 | R4,O7 | 部分 |
| `test_what_the_line_is_about` 406 | 同 | 旧语义裁决 | 主题和星期须与时刻一起存储 | 按明确作用范围保存，原文解析不属内核 | R5,R6 | 部分 |
| `test_words_nobody_asked_about_are_never_dropped` 414, 415, 416 | 同 | 废弃实现细节 | 未消歧条件不能变无条件规则 | 舍弃旧枚举和反复判句，验证不完整条款不执行 | R1,R7 | 部分 |

### tests/test_secretary_period.py

| 旧函数与旧断言起始行 | 阶段一 | 主类 | 旧需求与判定 | 变更理由、新证据边界与缺口 | 证据 | 强度 |
|---|---|---|---|---|---|---|
| `test_from_which_day` 33 | 同 | 旧语义裁决 | 自然语言起日与删去日期后的正文 | 验输入明示日期及正文往返，旧解析结果由注入提供 | P1 | 部分 |
| `test_what_is_not_a_day_it_starts` 42 | 同 | 旧语义裁决 | 非起日语句不得产生日期 | 空日期保持空，不验证自然语言判断 | P2 | 部分 |
| `test_a_day_that_could_be_two_is_asked_about` 49 | 同 | 旧语义裁决 | 日子歧义须追问并给出候选 | 仅验证预设问题与未写入，无歧义识别证据 | P3,P17 | 间接 |
| `test_the_answer_about_the_day` 58 | 同 | 旧语义裁决 | 仅回应日期的答复可改动 | 验证预设日期或空动作，不识别答非所问 | P4,P17 | 间接 |
| `test_the_mark_at_the_end` 63→80, 65→82, 66→83, 67, 68 | 同 | 接口迁移 | 期限格式往返、无效日期、附日期规则仍生效 | 保留标记与非法日期，规则改验显式对象，未核对附标记的原句解析 | P5 | 部分 |
| `test_a_change_that_starts_later` 112→116, 113, 115→119, 116→120 | 同 | 有效业务 | 新旧切换、历史显示、文件与生效提示 | 保留关系、列表、历史和文件，缺最终通知 | P6 | 部分 |
| `test_the_change_is_called_off_or_put_off` 129→133 | 同 | 安全与一致性 | 未来变更撤销或改期须联动前任 | 签名操作核对内容和替换关系 | P7 | 直接 |
| `test_the_new_one_is_erased` 137→141, 138→142, 139→143 | 同 | 安全与一致性 | 生效前后彻底删除均恢复前任 | 两阶段核对删除与关联 | P8 | 直接 |
| `test_sent_twice` 146→150 | 同 | 接口迁移 | 同对话重发不得新增或自我替换 | 保留数量和关系，改为独立来源内容去重 | P9,P15 | 部分 |
| `test_changed_again_before_it_started` 153→157, 156→160 | 同 | 有效业务 | 生效前再次更正不形成虚假历史 | 核对生效前后条目及前任 | P10 | 直接 |
| `test_two_lines_of_one_change_are_edited_in_one_save` 182→186, 185→189 | 同 | 安全与一致性 | 文件一次编辑多条时保留修改且重读幂等 | 保留文件和活动版本对照 | P11 | 直接 |
| `test_the_second_change_is_taken_back` 197→200, 201, 205, 210→209 | 同 | 有效业务 | 撤销、去掉、撤销后再撤回各自维持前任链 | 覆盖首轮撤销及移除，缺反撤销和通知 | P12 | 部分 |
| `test_the_coming_change_is_called_off` 221, 223 | 同 | 有效业务 | 取消未来变更恢复原条且不另记 | 验当日次日及数量，缺最终提示 | P13 | 部分 |
| `test_the_day_it_starts_is_moved` 235, 237, 238 | 同 | 接口迁移 | 改开始日联动旧版本，模糊日不写入并询问一次 | 验 App 明确改期及单独追问，缺同链路澄清 | P14,P17 | 部分 |
| `test_the_same_change_said_again_elsewhere` 247, 248 | 同 | 有效业务 | 跨对话重述不重复、不多问且有提示 | 验相同目标不新增，错误前任会拒绝，无用户提示核验 | P15 | 部分 |
| `test_a_finished_change_said_again_elsewhere` 258 | 同 | 有效业务 | 已生效的改动重述也不重复 | 验立即生效的数量、关系，未验既有变动说明 | P15 | 部分 |
| `test_changed_now_while_another_change_is_coming` 267, 268, 270 | 同 | 未恢复能力 | 修改现值同时保留未来切换、提示和前任链 | 中间插入现值与既定切换并存未恢复 | — | 无 |
| `test_the_coming_one_is_taken_back_after_another_change` 280, 291, 294 | 同 | 未恢复能力 | 撤销未来切换后保留中途新值并可继续记忆 | 无对应中途插入再撤销 | — | 无 |
| `test_the_coming_one_is_asked_about_after_other_talk` 303, 305 | 同 | 有效业务 | 隔话后撤销应澄清，确认后撤销正确版本 | 仅验日期追问，隔话及指代未覆盖 | P17 | 间接 |
| `test_the_middle_change_is_taken_back` 312→255, 314→257 | 同 | 安全与一致性 | 移除中间版本衔接前后日期 | 核对三段和移除后两段 | P16 | 直接 |
| `test_not_clear_from_which_day` 321, 323 | 同 | 接口迁移 | 日期不清不落库，补答后切换 | 实测无写入和日期状态，答复为注入，非完整签名对话 | P17 | 部分 |
| `test_he_does_not_say_which_day` 331 | 同 | 接口迁移 | 答非所问保持旧状态并提醒 | 验未定时空动作，缺答非所问及最终提醒 | P17 | 部分 |
| `test_what_was_so_before_and_what_never_was` 339→281, 340→282, 341→283, 344→286 | 同 | 安全与一致性 | 以前真实值与误记区分，办事只读当前值 | 核对历史和办事接口，现值更正走 App | P18 | 直接 |
| `test_the_page_shows_what_was_and_takes_it_back` 354→296, 355→297, 356→298, 360→302, 361→303, 362→304 | 同 | 有效业务 | 历史排序、移除、恢复生效、同步本机文件 | 保留 App 状态与本地文件核验 | P19 | 直接 |
| `test_a_way_that_starts_later_is_not_used_yet` 371, 373→320 | 同 | 接口迁移 | 未来偏好不能提前使用 | 显式规则随生效日切换，验证读到的条款 | P20 | 直接 |
| `test_the_model_did_not_point_at_the_old_one` 390 | 同 | 旧语义裁决 | 未指定旧对象时不能误替换他人记录 | 禁止猜测替换目标，旧住址及工作变更自动关联未覆盖 | P21 | 部分 |
| `test_two_old_ones_fit_the_new_one` 399 | 同 | 有效业务 | 两个可能前任均保留并告知 | 三条在用可验，缺同时保留的最终提醒 | P22 | 部分 |

### tests/test_secretary_proactive.py

| 旧函数与旧断言起始行 | 阶段一 | 主类 | 旧需求与判定 | 变更理由、新证据边界与缺口 | 证据 | 强度 |
|---|---|---|---|---|---|---|
| `test_the_span_he_asked_about` 93 | 删 | 旧语义裁决 | 用户所问检索起止精度、跨越当前时刻 | 按显式上下界原样检索，词句转范围及理由未测 | Search | 部分 |
| `test_which_year_he_means` 99 | 删 | 旧语义裁决 | 依据上下文推断过去或未来年份 | 验明确年份不改写，年份消歧未验 | Search | 间接 |
| `test_the_days_a_record_talks_about` 125 | 删 | 未恢复能力 | 从记录找出提到的具体日期 | 旧自然语言日期抽取移除，未核对实际召回 | — | 无 |
| `test_every_day_between_two_days_is_talked_about` 135 | 删 | 未恢复能力 | 范围内每天均能关联到该记录 | 没有逐日检索召回证据 | — | 无 |
| `test_the_year_of_a_feast_he_named_is_that_year` 139 | 删 | 旧语义裁决 | 节日须归到句中年份 | 旧节日解释器退役，Agent 能力待验 | — | 无 |
| `test_the_small_hours_belong_to_the_day_before` 147 | 删 | 旧语义裁决 | 凌晨沿用前一天的业务日 | 旧划日规则移除，使用场景未验 | — | 无 |
| `test_weekdays_in_an_answer_follow_the_calendar` 157 | 删 | 旧语义裁决 | 回答中的星期须符合日历 | 提供日历，未校验回答，停止程序改写 | T1 | 间接 |
| `test_a_date_worked_out_from_a_weekday_is_put_right` 179 | 删 | 旧语义裁决 | 依据星期推日期时要遵守原始资料 | 提供日历，回答日期及来源一致性未验 | T1 | 间接 |
| `test_weekdays_said_that_day_are_dated` 190 | 删 | 未恢复能力 | 历史星期应锚定在说话当日 | 未验证跨日引用，旧自动附注退役 | — | 无 |
| `test_time_phrases` 245, 247 | 删 | 旧语义裁决 | 明确时刻正确、非法时刻有原因 | 按结构化时刻写入，非法或歧义返回证据，短语与 parser 标记退役 | Clock,T3 | 部分 |
| `test_deadline_rules_and_the_lead_habit` 260, 261, 263, 265, 267, 269 | 删 | 未恢复能力 | 截止任务提前一小时或一天，并遵守个人习惯及来源 | 旧内核提前规则退役，未验 Agent 能否遵循偏好 | — | 无 |
| `test_deadline_said_by_the_model` 277, 280, 281, 282 | 删 | 旧语义裁决 | 区分截止与普通提醒、重复及过去时刻 | 仅有过去时间客观拒绝，未覆盖期限解释 | Replay | 间接 |
| `test_deadline_spans_and_durations` 310 | 删 | 未恢复能力 | 时段与时长型截止日计算 | 未验自然语言期限和临界日 | — | 无 |
| `test_deadline_span_rules` 315, 316, 317, 319, 320 | 删 | 未恢复能力 | 起止日、相对时长与提前习惯的正确联用 | 旧原因模板退役，日期选择及来源未验 | — | 无 |
| `test_words_dropped_by_the_model_are_put_back` 369, 371, 372 | 删 | 旧语义裁决 | 程序补回被模型遗漏的时间片段并说明 | 不再拼接原文，仅测非法时间，合法但误读时刻无保障 | Clock | 间接 |
| `test_repeating_reminders_keep_when_they_start` 381, 382 | 删 | 接口迁移 | 每日时刻和首日须保留 | 日程日期和频率可核，整句复原退役 | T5,DST | 部分 |
| `test_time_period_and_buckets` 388, 389, 390, 391, 392, 394 | 删 | 旧语义裁决 | 今晚、周后、月后等跟进日期及过晚顺延 | 验证所供日期，未验词义、默认钟点及顺延 | M12,T8 | 部分 |
| `test_the_question_is_read_on_the_clock_where_he_is` 403→88, 405 | 同 | 接口迁移 | 外地提问用当地日期 | 两端按用户时区核对，旧 said 字段退役，昨天的理解未验 | T2 | 部分 |
| `test_asked_reminder_is_made_with_the_time_computed_here` 419→108, 422→110, 424→112, 428, 429→117, 431, 434, 436, 437→126, 439, 442→131, 446→135 | 同 | 安全与一致性 | 时间、来源、脱敏、审计隔离、静默及同步 | 保留写入及隐私检查，增加原始决定与效果，退役提示模板及解析标识，备注不等于最终回复 | T3 | 部分 |
| `test_unclear_time_waits_for_the_next_message` 458→146, 459, 464, 466, 467→159, 471 | 同 | 有效业务 | 时间不清先问，第二轮正确创建，后续不重复 | 核对最终追问、历史和结果，不再要求旧短语及筛选器调用次数 | T4 | 部分 |
| `test_made_up_time_and_repeats` 486, 490, 491, 492, 494, 495, 496, 499 | 同 | 旧语义裁决 | 拒绝非逐字时刻，重复和截止准确，含糊需问 | 重复、截止和提问仍验，开会依据原句明天下午三点，准许 ISO，语义误读未覆盖 | T5 | 部分 |
| `test_screening_failure_is_told_once_a_day` 510, 512→209, 514→211, 515→212, 518→214, 520→216, 521 | 同 | 安全与一致性 | 失败告知、一次推送、审计、收件箱 | 分测无效决定不写与直接 job_error 日内去重，未贯通旧筛选失败链 | T6,T7 | 部分 |
| `test_inferred_followup_is_silent_then_checked` 546→242, 547→243, 549→245, 551→247, 558→255, 559→256, 560→257, 561→258, 567→264, 568→265, 569→266 | 同 | 接口迁移 | 推断先静默，完成不推送，待跟进项推送且留证 | 核对输入、来源、状态、审计和实际通知 | T8 | 直接 |
| `test_stop_and_a_cut_line_halfway_through_an_answer_written_here` 1233→950, 1234→951, 1236→953, 1239→956 | 同 | 接口迁移 | 中断时快速停止，断流不保存残缺答案 | 按结构协议触发模拟响应，保留延迟、连接、最终错误和记录检查 | T33 | 直接 |
| `test_repeat_rules` 1505, 1507, 1508 | 删 | 旧语义裁决 | 重复类型、首次和下次时间、非法规则 | CLI 规则与触发及截止仍验，旧表达式全集未验 | T49,T50,T53 | 部分 |
| `test_repeating_deadlines` 1537, 1538, 1541 | 删 | 未恢复能力 | 重复截止日、月底补齐和下次时间 | 仅普通重复规格，跨月与期限联用未恢复 | T49 | 间接 |
| `test_repeating_deadlines_with_the_lead_habit_and_the_rule` 1551, 1552, 1555, 1556, 1558, 1559, 1560, 1562, 1563, 1564, 1565, 1566, 1567, 1570 | 删 | 未恢复能力 | 重复截止提前偏好、月末和周末切换、选择依据 | 无同等测试，旧推断、复原和文案退出内核 | — | 无 |
| `test_repeat_keeps_local_time_across_daylight_saving` 1579, 1580 | 删 | 有效业务 | 伦敦三月跨夏令时每日八点不变，UTC 偏移同步变化 | 第三阶段用工具选择显式起始时间，恢复原四天当地时分与偏移断言 | DST | 直接 |
| `test_time_libraries_stay_offline` 1691→1304 | 同 | 接口迁移 | 时间库不得联网 | 保留断网子进程验证，只测当前依赖 | T54 | 直接 |
| `test_judge_takes_shorthand_as_verbatim` 1699, 1701, 1704 | 删 | 旧语义裁决 | 速记及缩写也要接受和正确建单 | 无逐字拦截，但缩写理解及语义保真未验 | T5 | 间接 |
| `test_split_times` 1719 | 删 | 旧语义裁决 | 复合短语应正确拆出多个时刻 | 只验明确给出的多个动作，未验拆分 | T55 | 间接 |
| `test_several_times_are_all_made_or_none` 1727, 1733, 1738, 1740 | 删 | 安全与一致性 | 多时间应一起建或都不建，不明频次问清 | 第三阶段测早晚频率、实际时间及第二条日期非法时全无写入，漏抽一条及询问次数未验 | T55,All | 部分 |
| `test_two_times_in_one_message_make_two_reminders` 1750→1314, 1752 | 同 | 接口迁移 | 两个每日提醒均须建立并进入提示 | 核对两个持久化结果和两项回答器输入，不代表确认最终可见 | T55 | 直接 |
| `test_long_messages_still_fit_the_model` 1908, 1913 | 同 | 未恢复能力 | 三段长历史需保留两端并完成推理 | 短样本全保留和超预算拒绝已验，原三段各约 19000 字时成功处理能力未恢复 | T62,T63 | 部分 |

### tests/test_secretary_memos.py

| 旧函数与旧断言起始行 | 阶段一 | 主类 | 旧需求与判定 | 变更理由、新证据边界与缺口 | 证据 | 强度 |
|---|---|---|---|---|---|---|
| `test_a_memo_is_screened_once` 93→107, 95, 99→113, 100→114, 102→116, 104→118, 105→119, 106→120, 108→122, 110→124, 119→133, 125→139 | 同 | 安全与一致性 | 一份备忘录只筛一次，提醒、跟进、录音定位、通知、额度和本机隐私 | 显式片段与时刻，验证来源、重试及不外发，未验一周后含义 | M1 | 部分 |
| `test_long_memo_late_and_overdue` 164→187, 166, 169, 170, 172→201 | 同 | 有效业务 | 长录音分块，逾期不建且告知，重复项保留下次 | 核对过期证据及重新规划、单条回执，不再验证过期详细原因和首次时间提示 | M3 | 部分 |
| `test_said_at_moves_with_the_segment` 179, 180, 184, 185, 187→223 | 同 | 安全与一致性 | 以正确语段分钟定位并保持分块上限 | 错误索引拒绝后更正，核对时间及分块，取消猜第零段，90 分钟及跨段短语未验 | M4 | 部分 |
| `test_followup_from_a_memo_looks_at_the_memo` 201→237, 203→239, 204→240 | 同 | 接口迁移 | 跟进引用备忘录、通知一次并扣一次额度 | 改用明确跟进项，保留原文提示、通知和额度断言 | M5 | 直接 |
| `test_erasing_a_memo_takes_what_came_from_it` 265→303, 266→304, 271→309, 274→312, 280→318, 281→319, 283→321, 285→323, 288→326, 289→327, 290→328, 294→332, 296→334, 297→335, 299→337 | 同 | 安全与一致性 | 预览和删除覆盖转录、衍生提醒、推送、搜索、同步，独立记录仍在 | 结构化来源，保留 SQL、接口、索引和独立来源断言 | M7 | 直接 |
| `test_erased_while_screening` 316→354, 317→355, 318→356, 328→366 | 同 | 安全与一致性 | 筛选中删除不得迟写及重做 | 模拟结构模型在途删除，核对提醒、通知、筛查和审计 | M8 | 直接 |
| `test_memo_vector` 397 | 同 | 接口迁移 | 固定备忘录客户端向量 | 保留原件，结构化比较在用字段，单测 when/how，单独替换通知措辞，未比较字节顺序 | M9 | 部分 |
| `test_erased_while_the_followup_asks_the_model` 424→466, 425→467, 426→468 | 同 | 安全与一致性 | 跟进推理中删除不留内容且后台存活 | 保留全库敏感标记、关联记录和存活断言 | M10 | 直接 |
| `test_followup_is_dated_from_where_it_was_said` 441, 442, 444→489 | 同 | 有效业务 | 跨午夜跟进按说话片段锚定 | 核对两段时间戳及落库页码，明确索引不保证语义识别 | M11 | 部分 |
| `test_followups_two_weeks_and_a_month_later` 460, 461, 462 | 同 | 接口迁移 | 两周和一个月后的定位正确 | 核对显式第 14、30 天及来源，实际使用的片段时间不同，表达理解未验 | M12 | 部分 |
| `test_names_go_to_the_local_model` 478, 479, 480, 482, 483→529, 490, 497 | 同 | 安全与一致性 | 录音同音人名只送本地，原文不改，词典异常继续 | 按结构字段核对原文、姓名、零外发、版本与落库结果，旧提示措辞退役 | M13 | 部分 |

## 证据索引

除 DST、All 为第三阶段新文件外，以下均取自 `26b2cf4a`，便于把原迁移结果和本轮修复分开。行号涵盖断言及预期异常。字段为文件相对 `tests/` 的路径。

| 编号 | 测试文件 | 替代函数 | 断言或预期异常起始行 |
|---|---|---|---|
| A1 | `test_secretary_again.py` | `test_sent_again_after_a_failed_turn` | 95,97,101,102,104,106,107 |
| A2 | `test_secretary_again.py` | `test_sent_again_after_it_was_changed_elsewhere` | 121,124,129 |
| A3 | `test_secretary_again.py` | `test_a_change_sent_again_moves_once` | 139,142,143 |
| A4 | `test_secretary_again.py` | `test_stopped_while_it_is_being_worked_out` | 162,168,169 |
| A5 | `test_secretary_again.py` | `test_one_unclear_item_does_not_take_the_others_with_it` | 178,180 |
| A6 | `test_secretary_again.py` | `test_what_was_missing_is_filled_in_next_turn` | 190,191,201,203,204 |
| A7 | `test_secretary_again.py` | `test_nothing_moves_when_he_did_not_ask_for_it` | 218,219,220 |
| A8 | `test_secretary_again.py` | `test_a_named_day_never_cancels_the_whole_series` | 231,232 |
| A9 | `test_secretary_again.py` | `test_two_changes_to_one_reminder_in_a_sentence` | 243,244 |
| A10 | `test_secretary_again.py` | `test_changed_elsewhere_while_it_is_being_worked_out` | 262,268,271,272 |
| A11 | `test_secretary_again.py` | `test_a_change_to_what_it_already_is` | 282,283 |
| O3 | `test_secretary_orders_kept.py` | `test_quiet_is_an_explicit_zero_quota` | 37,38,39 |
| O4 | `test_secretary_orders_kept.py` | `test_untrusted_terms_cannot_grant_or_expand_scope` | 49 |
| O5 | `test_secretary_orders_kept.py` | `test_explicit_ban_with_no_tool_scope` | 59,61,64,66,68 |
| O6 | `test_secretary_orders_kept.py` | `test_casual_yes_or_another_request_cannot_release_a_ban` | 84,86,88,90 |
| O7 | `test_secretary_orders_kept.py` | `test_same_words_and_a_more_permissive_twin_never_change_authority` | 97,99,101,102 |
| O8 | `test_secretary_orders_kept.py` | `test_only_user_can_remove_and_changed_version_stays_protected` | 109,110,112 |
| O9 | `test_secretary_orders_kept.py` | `test_no_effect_before_explicit_start_or_after_end` | 125,128 |
| O10 | `test_secretary_orders_kept.py` | `test_manually_written_prohibitions_and_conditional_watches` | 148,150,152,154,156 |
| R1 | `test_secretary_rules_beside.py` | `test_a_missing_condition_or_exception_never_widens_to_a_default` | 24,29,34 |
| R2 | `test_secretary_rules_beside.py` | `test_other_words_do_not_cancel_or_date_the_rule` | 42,43,45,46 |
| R3 | `test_secretary_rules_beside.py` | `test_invalid_scope_is_not_dropped` | 54 |
| R4 | `test_secretary_rules_beside.py` | `test_conditional_ban_is_never_a_global_window` | 62,66 |
| R5 | `test_secretary_rules_beside.py` | `test_days_and_exceptions_are_computed_without_changing_the_requested_hour` | 72 |
| R6 | `test_secretary_rules_beside.py` | `test_manual_entry_one_decision_and_no_overwrite_by_subsequent_fill` | 85,86,89 |
| R7 | `test_secretary_rules_beside.py` | `test_invalid_fill_does_not_apply_a_partial_rule_or_make_memory_sendable` | 108,109,112 |
| R8 | `test_secretary_rules_beside.py` | `test_until_a_day_is_not_every_week` | 124,125,127,128 |
| P1 | `test_secretary_period.py` | `test_from_which_day` | 44,45 |
| P2 | `test_secretary_period.py` | `test_what_is_not_a_day_it_starts` | 54 |
| P3 | `test_secretary_period.py` | `test_a_day_that_could_be_two_is_asked_about` | 62 |
| P4 | `test_secretary_period.py` | `test_the_answer_about_the_day` | 73,75 |
| P5 | `test_secretary_period.py` | `test_the_mark_at_the_end` | 80,82,83,84,85 |
| P6 | `test_secretary_period.py` | `test_a_change_that_starts_later` | 116,117,119,120 |
| P7 | `test_secretary_period.py` | `test_the_change_is_called_off_or_put_off` | 133 |
| P8 | `test_secretary_period.py` | `test_the_new_one_is_erased` | 141,142,143 |
| P9 | `test_secretary_period.py` | `test_sent_twice` | 149,150 |
| P10 | `test_secretary_period.py` | `test_changed_again_before_it_started` | 157,160 |
| P11 | `test_secretary_period.py` | `test_two_lines_of_one_change_are_edited_in_one_save` | 186,189 |
| P12 | `test_secretary_period.py` | `test_the_second_change_is_taken_back` | 200,209 |
| P13 | `test_secretary_period.py` | `test_the_coming_change_is_called_off` | 217,218,220 |
| P14 | `test_secretary_period.py` | `test_explicit_date_changes_retain_version_and_predecessor` | 231,233,235 |
| P15 | `test_secretary_period.py` | `test_duplicate_and_conflicting_destinations_are_explicit` | 244,248,249 |
| P16 | `test_secretary_period.py` | `test_the_middle_change_is_taken_back` | 255,257 |
| P17 | `test_secretary_period.py` | `test_only_the_agent_requests_a_date` | 267,270,273 |
| P18 | `test_secretary_period.py` | `test_what_was_so_before_and_what_never_was` | 281,282,283,286 |
| P19 | `test_secretary_period.py` | `test_the_page_shows_what_was_and_takes_it_back` | 296,297,298,302,303,304 |
| P20 | `test_secretary_period.py` | `test_a_way_that_starts_later_is_not_used_yet` | 318,320 |
| P21 | `test_secretary_period.py` | `test_without_a_target_no_existing_record_is_replaced` | 336 |
| P22 | `test_secretary_period.py` | `test_two_old_ones_fit_the_new_one` | 343 |
| T1 | `test_secretary_proactive.py` | `test_calendar_for_the_model` | 79 |
| T2 | `test_secretary_proactive.py` | `test_the_question_is_read_on_the_clock_where_he_is` | 88,90 |
| T3 | `test_secretary_proactive.py` | `test_asked_reminder_is_made_with_the_time_computed_here` | 108,110,112,116,117,120,122,124,125,126,128,131,135 |
| T4 | `test_secretary_proactive.py` | `test_unclear_time_waits_for_the_next_message` | 145,146,156,158,159,162 |
| T5 | `test_secretary_proactive.py` | `test_made_up_time_and_repeats` | 177,179,180,181,182,184,186 |
| T6 | `test_secretary_proactive.py` | `test_invalid_plan_is_told_and_never_claims_a_write` | 194,195,197,198 |
| T7 | `test_secretary_proactive.py` | `test_screening_failure_is_told_once_a_day` | 209,211,212,214,216 |
| T8 | `test_secretary_proactive.py` | `test_inferred_followup_is_silent_then_checked` | 242,243,245,247,255,256,257,258,264,265,266 |
| T31 | `test_secretary_proactive.py` | `test_checklist` | 826,832,833,835,836,839,842,843,850,852,853,857,861,862 |
| T33 | `test_secretary_proactive.py` | `test_stop_and_a_cut_line_halfway_through_an_answer_written_here` | 950,951,953,956 |
| T49 | `test_secretary_proactive.py` | `test_cli_repeat_specs` | 1199,1200,1201,1202,1204,1205,1206 |
| T50 | `test_secretary_proactive.py` | `test_repeating_reminder_fires_again_done_and_cancel` | 1218,1221,1223,1224,1227,1230,1232,1236,1239 |
| T53 | `test_secretary_proactive.py` | `test_repeat_ends_at_until` | 1283,1286 |
| T54 | `test_secretary_proactive.py` | `test_time_libraries_stay_offline` | 1304 |
| T55 | `test_secretary_proactive.py` | `test_two_times_in_one_message_make_two_reminders` | 1314,1316 |
| T62 | `test_secretary_proactive.py` | `test_long_messages_still_fit_the_model` | 1470,1474,1475,1480,1481 |
| T63 | `test_secretary_proactive.py` | `test_context_limit_is_explicit_without_inference_or_write` | 1499,1500,1501,1502 |
| M1 | `test_secretary_memos.py` | `test_a_memo_is_screened_once` | 107,109,113,114,116,118,119,120,122,124,133,139 |
| M3 | `test_secretary_memos.py` | `test_long_memo_late_and_overdue` | 187,190,192,193,195,196,197,199,201 |
| M4 | `test_secretary_memos.py` | `test_said_at_moves_with_the_segment` | 219,220,221,223 |
| M5 | `test_secretary_memos.py` | `test_followup_from_a_memo_looks_at_the_memo` | 237,239,240 |
| M7 | `test_secretary_memos.py` | `test_erasing_a_memo_takes_what_came_from_it` | 303,304,309,312,318,319,321,323,326,327,328,332,334,335,337 |
| M8 | `test_secretary_memos.py` | `test_erased_while_screening` | 354,355,356,366 |
| M9 | `test_secretary_memos.py` | `test_memo_vector` | 434,439 |
| M10 | `test_secretary_memos.py` | `test_erased_while_the_followup_asks_the_model` | 466,467,468 |
| M11 | `test_secretary_memos.py` | `test_followup_is_dated_from_where_it_was_said` | 484,486,487,489 |
| M12 | `test_secretary_memos.py` | `test_followups_two_weeks_and_a_month_later` | 503 |
| M13 | `test_secretary_memos.py` | `test_names_go_to_the_local_model` | 522,523,528,529 |
| Search | `test_agent_profiles.py` | `test_frozen_search_replay` | 88,92,94 |
| Clock | `test_agent_profiles.py` | `test_unrepresentable_clock_is_evidence` | 76,78 |
| Replay | `test_agent_replay.py` | `test_replay` | 155,156,157,158,159,160,161,162,163,165 |
| Klimit | `test_agent_kernel.py` | `test_bans_only_tighten_background_limits` | 208,209 |
| Kquote | `test_agent_kernel.py` | `test_prohibited_tool_and_forged_authority` | 158,160,162 |
| Active | `test_authority.py` | `test_proactive_commit_rechecks_explicit_limits` | 180,182 |
| Replace | `test_agent_replacement.py` | `test_signed_agent_replacement` | 69,81,83,85,88,89,90,91,93 |
| Erase | `test_erase_memory.py` | `test_a_ban_freed_and_said_again_forgets_it_too` | 191,198,201,202,203,204,205,208 |
| Err | `test_agent_errand.py` | `test_errand_cannot_replace_existing_state_or_operate_other_tools` | 108 |
| Refresh | `test_agent_replacement.py` | `test_refresh_after_concurrent_change` | 165,169,171,172,179,180,181,182,183,184 |
| DST | `test_stage3_time.py` | `test_repeat_keeps_local_time_across_daylight_saving` | 19,22 |
| All | `test_stage3_time.py` | `test_several_times_are_all_made_or_none` | 30,32,33,37,39,40,43,44 |
