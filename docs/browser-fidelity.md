# 主力浏览器选型与 Chronicle 保真度验证（Chrome）

[5.5 设计](5.5.md) · [Chronicle 基线与对照](chronicle-baseline.md) · [上传协议](protocol.md) · [Epic #6](https://github.com/shabi640/local-helper/issues/6) · [Story #39](https://github.com/shabi640/local-helper/issues/39)

本文在 [#38 固定基线](chronicle-baseline.md)（Chronicle `6caefe2734d561217a746235a9d395fad7429a33`；仓库基线提交 `55f23871c0baf4e29d7df04e698dcaf7057825a1`，对应 PR #103 修订版）基础上，完成主力浏览器选型，并使用 `#38` 共享的**原库（Raw SQLite）→ Extractor → Transformer**三层对照方法与共享辅助函数（`resolve_action_key`、`find_action_key_collisions`、`group_action_key_collisions`、`strip_volatile_extraction_fields`）对拟先接入的 **Google Chrome（`@chronicle.app/chrome`）** 进行全面合成库验证，覆盖同秒访问、重定向、旧标题前后变更对照、多配置结构化身份与全动作主键碰撞区分、全量限制、边界时刻、增量代价、跨设备与补采策略。

> **明确未验证范围**：本 Story 仅对 **Chrome** 执行了合成库与三层实测验证。**Safari（`@chronicle.app/safari`）未在本轮执行任何合成库、WAL、`Bookmarks.plist` 或三层实测验证**，下节对 Safari 的对照仅源自 `#38` 对 `6caefe2` 源码的静态核查，作为选型依据；若后续需要接入 Safari，必须另行按 `#38` 方法补齐独立实测。真实用户浏览器配置、登录状态、云端同步历史及生产采集器实现（[#49](https://github.com/shabi640/local-helper/issues/49)–[#51](https://github.com/shabi640/local-helper/issues/51)）亦不在本轮实测范围内。

---

## 1. 主力浏览器选型结论

**结论：首批拟先接入的主力浏览器选定为 Google Chrome（`Safari` 留作未验证项，暂不接入）。**

选型依据（Chrome 经本轮实测；Safari 仅基于 `#38` 静态源码核查，未实测）：

| 维度 | Chrome（本轮已实测） | Safari（静态源码核查，**未实测**） | 对 5.5 归档的影响 |
|---|---|---|---|
| 原库时间单位与提取精度 | 原库为 1601 纪元整数微秒；Extractor 截断至**毫秒（`unix_ms`）** | 原库为 2001 纪元浮点秒；`SafariExtractor` `cast(... as integer)` 截断至**整秒** | Safari 提取层直接抹平亚秒时序；Chrome 保留毫秒且原库具备微秒 |
| Transformer 主键碰撞风险 | `['@type', 'source', 'object.url', 'timestamp']`（含 URL + 毫秒，仍会在同 URL 同毫秒或跨配置碰撞） | `['@type', 'source', 'timestamp']`（整秒且**不含 URL 与 `visit_id`**） | Safari 转换层会把同秒访问的**不同网页**合并为同一主键 |
| 配置分离与权限 | 显式按配置目录（`Default`、`Profile 1`…）分离；跨平台；macOS 默认目录不强依赖 Full Disk Access | 仅 macOS；强依赖 Full Disk Access；`6caefe2` 未发现 `~/Library/Safari/Profiles/<UUID>/History.db` | Chrome 更契合 `#49`“单配置隔离、不读无关配置”与跨设备规划 |
| 与后续 Story 契合度 | `urls.title` 只保存当前标题，直接对应 `#51`“只保留当前标题时不冒充历史标题”的验收语义 | `history_visits.title` 按次保存，但受限于整秒截断与 TCC 权限 | 先落地 Chrome 可直接检验可变标题、同步来源与配置隔离 |

---

## 2. 19 条主合成库逐条三层对照（Raw DB → Extractor → Transformer）

合成库与实测脚本位于 [`evaluation/chronicle/browser_fidelity.py`](../evaluation/chronicle/browser_fidelity.py)，实测脱敏产物保存于 [`evaluation/chronicle/chrome_fidelity_6caefe2.json`](../evaluation/chronicle/chrome_fidelity_6caefe2.json)（在真实编译的 `6caefe2` 上运行获得）。

- **汇总计数**：原库 **19 条** → `ChromeExtractor` 输出 **11 条**（`determineCount = 11`，跳过 **8 条**）→ `ChromeTransformer` 输出 **16 条 Action**（`11 ViewAction` + `5 NavigateAction`，0 条 Transformer 过滤，**1 组真实 `@key` 主键碰撞**）。

| `visit_id` | 合成场景（原库） | Extractor | Transformer | 逐条跳过原因与信息损失 |
|---|---|---|---|---|
| `v1` | 正常本地点击（`T+1.000s + 123µs`，`visit_source=NULL`） | 保留（`unix_ms=T+1000`） | `ViewAction` | `123µs` 截断；Extractor 丢 `visit_source`、`visit_duration`；Transformer 丢 `visit_id`、`transition` 并注入当前账号 |
| `v2` | 同秒访问（`T+2.100s`，`page-a`，`from_visit=1`） | 保留（读出当前 `urls.title`） | `ViewAction` + `NavigateAction` | 仅返回 `urls.title` 当前值（前后改写实测见第 2.1 节）；同上字段损失 |
| `v3` | 同秒且**同毫秒**不同 URL（`T+2.100s + 400µs`，`page-b`，`from_visit=1`） | 保留（`unix_ms=T+2100`） | `ViewAction` + `NavigateAction` | `400µs` 截断；因 `@key` 含 `object.url`，与 `v2` 不碰撞 |
| `v4` | 同秒同 URL 不同毫秒（`T+2.650s + 100µs`，`page-b`，`visit_source=1`） | 保留（`unix_ms=T+2650`） | `ViewAction` | `100µs` 截断；`visit_source=1` 丢失；**与 `v5` 在 Transformer `@key` 碰撞** |
| `v5` | **同 URL 且同毫秒**（`T+2.650s + 750µs`，`page-b`，`visit_source=1`） | 保留（独立 `visit_id=5`） | `ViewAction`（**主键碰撞**） | **`key_collision_at_transformer`**：`v4` 与 `v5` 在原库相差 `650µs` 且 `visit_id` 不同，但截断为同一毫秒后产生完全相同的 `@key = ["ViewAction","chrome","https://example.test/page-b","2025-03-01T12:00:02.650Z"]` |
| `v6` | 3 跳重定向第 1 跳（`/go`，`CHAIN_START` 无 `CHAIN_END`） | **跳过** | 0 | `filtered_at_extractor:redirect_hop_without_chain_end`（URL 保留为 `v8` 的 `followed_url`） |
| `v7` | 3 跳重定向第 2 跳（`/hop2`，无 `CHAIN_START`/`CHAIN_END`） | **跳过** | 0 | `filtered_at_extractor:redirect_hop_without_chain_end`（**中间跳 `/hop2` 在 Extractor 与 Transformer 两层彻底丢失**） |
| `v8` | 3 跳重定向落点（`/final`，`T+3.120s + 333µs`，`CHAIN_END \| SERVER_REDIRECT`） | 保留（含 `navigation: /home → /go → /final`） | `ViewAction` + `NavigateAction`（含 `references: [/go]`） | `333µs` 截断；中间跳 `/hop2` 丢失；`visit_id`/`transition` 在 Transformer 丢失 |
| `v9` | 表单提交（`CORE_FORM_SUBMIT`，`from_visit=8`） | 保留（`form_submit=true`） | `ViewAction` + `NavigateAction`（无 `references`） | Transformer 通过省略 `references` 间接表示表单提交，原始 `transition` 丢失 |
| `v10` | 新标签打开（`from_visit=0`，`opener_visit=8`） | 保留（回退 `opener_visit` 得 `from_url=/final`） | `ViewAction` + `NavigateAction` | 区分 `from_visit` 与 `opener_visit` 的原始边类型在 Extractor 折叠 |
| `v11` | 后退/前进（`QUAL_FORWARD_BACK`，`from_visit=10`） | 保留（`navigation=null`） | `ViewAction` | `from_visit=10` 被 `NOT_FOLLOWED` 忽略，原始来源边未输出 |
| `v12` | **跨设备同步访问**（`visit_source=0`，无标题 `""`） | 保留（`title=null`，无 `visit_source`） | `ViewAction`（无 `object.name`） | **严重归因失真**：Extractor 丢弃 `visit_source=0` 使同步来源与本机无法区分；Transformer 仍把本机 `Preferences` 账号标为 `agent` |
| `v13` | 自动子帧（`core_type=3`） | **跳过** | 0 | `filtered_at_extractor:skipped_core_type_3` |
| `v14` | 手动子帧（`core_type=4`） | **跳过** | 0 | `filtered_at_extractor:skipped_core_type_4` |
| `v15` | 地址栏关键字生成访问（`core_type=10`） | **跳过** | 0 | `filtered_at_extractor:skipped_core_type_10` |
| `v16` | 稍后再次访问 `page-a`（`T+7.000s`） | 保留（`"Page A (Current Title)"`） | `ViewAction` | 与 `v2` 共用同一 `urls` 行（真实前后变更对照见第 2.1 节） |
| `v17` | 本地文件页 `file:///synthetic/local-note.html` | **跳过** | 0 | `filtered_at_extractor:non_http_scheme_file` |
| `v18` | 扩展写入历史（`visit_source=2`） | **跳过** | 0 | `filtered_at_extractor:non_browsed_visit_source_2` |
| `v19` | 从 Safari 导入的历史（`visit_source=5`） | **跳过** | 0 | `filtered_at_extractor:non_browsed_visit_source_5` |

### 2.1 旧标题前后变更实测与未变更对照组

为避免“只看到最终标题”的静态样本局限，对同一合成 `History` 库执行两阶段实时提取：

1. **变更前（Before）**：插入 `url 1`（`https://example.test/mutable-article`，标题 `"Original Title v1"`）与 `v1`，以及对照组 `url 2`（`https://example.test/stable-control`，标题 `"Stable Control Title"`）与 `v2`，执行真实 `6caefe2` `ChromeExtractor` + `ChromeTransformer`：
   - `v1` 提取与转换结果均为 `"Original Title v1"`；
   - 对照组 `v2` 提取与转换结果均为 `"Stable Control Title"`。
2. **变更后（After）**：在同一 SQLite 库上将 `url 1` 的 `urls.title` 更新为 `"Renamed Title v2"` 并追加新访问 `v3`（同时向未修改标题的 `url 2` 追加新访问 `v4`），再次运行真实 `6caefe2` 提取与转换：
   - **历史访问 `v1` 被回溯覆写**：同一条历史记录 `v1` 的提取与 `ViewAction.object.name` 从 `"Original Title v1"` 变为 `"Renamed Title v2"`（与新访问 `v3` 相同）；
   - **未变更对照组保持不变**：`v2` 与 `v4` 均稳定返回 `"Stable Control Title"`，证实改写仅由 `urls.title` 可变存储造成，而非对照脚本副作用。

### 2.2 重定向深度上限与旧表结构实测

- **重定向超过 20 跳（`MAX_REDIRECTS = 20`）**：构造 1 条起点 + 22 跳重定向链（`v2..v23`，从落点 `v23` 回溯 21 跳）。实测 Extractor 跳过全部 21 个中间跳，输出 `[23, 1]`，但 `v23` 的 `navigation` 变为 **`null`**（Transformer 仅发 `ViewAction`，`from_url` 和 `followed_url` 全部丢失）。
- **2022 年前旧版结构（缺少 `visits.opener_visit` 列）**：`ChromeExtractor.setup()` 通过 `PRAGMA table_info(visits)` 检测缺列并回退为 `0 AS opener_visit`，实测可正常读取 `[1]`（但因未声明 `static databases`，若其他必选列变化要到查询阶段才失败）。

---

## 3. 多配置分离与全动作声明 `@key` 碰撞实测

构造合成 `User Data` 目录，内含 `Local State`、`Default`（当前已登录，3 条访问、4 个 Action）、`Profile 1`（已登出，仅留 `google.services.last_gaia_id`，且 `account_info` 中另混有网页登录账号，3 条访问、4 个 Action）、`Profile 2`（从未登录，无 `Preferences`，1 条访问、1 个 Action）和未在 `Local State` 注册的 `System Profile`。

其中 `Default` 与 `Profile 1` 按最新优先提取顺序为 `[3, 2, 1]`：**首条提取记录 `v3` 在两配置中为不同 URL（互不碰撞）**，而**第二条提取记录 `v2`（首行之后）**在两配置中均从 `v1` 点击跳转至同一 URL 且落在同一毫秒（`2025-03-01T13:00:20.000Z`），各产生 `ViewAction` 与 `NavigateAction`。本节为每个 Action 保留结构化身份（`profile`、`visit_id`、`action_index`、`label`），并复用 `#38` 共享解析器 `resolve_action_key()` 与 `group_action_key_collisions(..., scope_field="profile")` 对全部 3 个配置的**全部 9 个 Action** 按各自声明的 `@key` 逐一分组：**仅当同一主键组包含至少 2 个不同 `profile` 时才计入 `cross_profile_transformer_collisions`**，纯同配置内重复独立记入 `same_profile_transformer_collisions`，混合组（如 Profile A 内 2 条 + Profile B 内 1 条共享同一主键）同时以结构化 `counts_by_profile` 与 `within_profile_duplicate_groups` 清晰呈现：

| 检查项 | 实测结果 | 工程结论 |
|---|---|---|
| `ChromeLocator` 配置发现 | 仅发现 `Default`、`Profile 1`、`Profile 2`，自动排除 `System Profile` | 依赖上级 `Local State` 的 `profile.info_cache`；若 Local Helper 按 `#49` 由用户显式指定单个配置路径，无需扫描其他配置 |
| 已登出配置账号归因（`Profile 1`） | `sync.gaia_id=""` 时回退 `google.services.last_gaia_id`，将全部访问标为 `old.synced@example.test`（正确忽略仅网页登录的 `guest.web@example.test`） | **账号归因不可证明历史访问者**：登出后或换号后的本地访问仍会被归给 `last_gaia_id`；不能把 `Preferences` 当作每条历史访问的权威账号证据 |
| 未登录配置（`Profile 2`） | `account = null`，Transformer 省略 `agent` | 符合“未知即不猜”原则 |
| **首行之后的全动作跨配置主键碰撞** | 首行 `v3` 键互不冲突；第 2 条记录 `v2` 处，`Default` 与 `Profile 1` 均不含 `profile` 字段，产生 **`ViewAction` 与 `NavigateAction` 共 2 组跨配置主键碰撞**（`distinct_profiles = ["Default", "Profile 1"]`、`counts_by_profile = {"Default": 1, "Profile 1": 1}`，纯同配置重复 `same_profile_transformer_collisions = 0`） | 回归测试同时验证：(1) 仅单配置内重复（A 含 `x,x`、B 含 `y,z`）报 `0` 组跨配置碰撞与 `1` 组同配置碰撞；(2) 混合组（A 含 2 条 + B 含 1 条同键）报 `1` 组跨配置碰撞且 `counts_by_profile = {"Profile A": 2, "Profile B": 1}`、`has_within_profile_duplicates = true`；(3) 在声明 `@key` 加入 `profile` 后碰撞归零。Local Helper 必须按用户选定配置隔离 `source`（如 `mac:chrome:<profile_id>`） |
| 凭据与无关文件隔离 | 仅读取 `History`、`Preferences`（及定位器读 `Local State`），未触碰 `Cookies`、`Login Data`、`Web Data` | Local Helper 采集器应默认**不读取 `Preferences` 或 `Local State`**（除非用户显式在配置选择阶段授权），更严禁读取密码或登录态 |

---

## 4. 全量限制、边界时刻与增量代价实测

### 4.1 全量限制与数据保留上限

1. **CLI 默认截断 vs 直调 Extractor**：`apps/cli` 的 `chronicle extract` 默认 `--limit 100`；直调 `ChromeExtractor({ limit: 0 })` 或不设 `limit` 读取全量（合成 5 条库实测：`limit: 2` 返回最新 2 条 `[5, 4]`，`limit: 0` 返回全量 `[5, 4, 3, 2, 1]`）。
2. **Chromium 本机 `History` 保留上限**：Chromium 默认本地 `History` 仅保留约 **90 天** 的本地浏览记录（超过 90 天会被浏览器自动过期清理），且**不会保存网页正文**；原库历史到期清理绝不等同于用户主动擦除 Local Helper 归档（对应 `#50`）。
3. **WAL 模式盲区（承接 `#38` 实测）**：`ChromeExtractor.copyHistory()` 仅检查 `-journal` 回滚日志而不复制 `-wal`，若目标库为 WAL 模式会静默遗漏未 checkpoint 的写入。

### 4.2 边界时刻实测（`since = 12:00:10.000Z`，`until = 12:00:20.000Z`）

合成 5 条记录：`b1`（`since + 0µs`）、`b2`（`since + 500µs`）、`b3`（中点）、`b4`（`until - 1ms + 900µs`）、`b5`（`until + 0µs`）：

- `ChromeExtractor` 返回 **`[4, 3, 2]`**：
  - `b1`（精确等于 `since`）被严格 `>` **排除**；
  - `b5`（精确等于 `until`）被严格 `<` **排除**；
  - **`b2`（`since + 500µs`）出现亚毫秒不对称**：SQL 按微秒 `>` 将其纳入，但输出 `unix_ms` 向下截断为 `12:00:10.000Z`（与 `since` 相等）！若采集端以“上一批最大 `unix_ms`”作为下一批的 `since`，同毫秒内偏移 `0µs` 的记录必丢，偏移 `>0µs` 的记录又可能被反复重读。

### 4.3 增量代价实测（10,000 条、90 天合成库）

在 `6caefe2` 中，`ChromeExtractor.newestFirst = true` 与 `keyOf()` 仅作声明，**尚无停止分页游标**；每次运行都先执行全文件复制（`copyHistory()` 使用 `COPYFILE_FICLONE`），再按 `WHERE ... ORDER BY visits.visit_time DESC` 扫描。

本机（APFS，Node `v26.14.0`，基于修正后的 `#103` 基线 `55f23871` 复跑）对 10,000 条合成库实测结果（单次合成基准，随磁盘与真实库体积变化）：

| 模式 | 数据库大小 | 扫描行数 | `setup`（含复制） | `extract` 查询 | 总耗时 |
|---|---:|---:|---:|---:|---:|
| 有 `visits_time_index` 全量（`limit: 0`） | 700 KB | 10,000 | 1.37 ms | 29.39 ms | 31.16 ms |
| 有 `visits_time_index` 近 1 天增量（`since`） | 700 KB | 112 | 1.88 ms | 0.35 ms | 2.42 ms |
| 无 `visits_time_index` 全量（`limit: 0`） | 401 KB | 10,000 | 1.58 ms | 22.16 ms | 24.00 ms |
| 无 `visits_time_index` 近 1 天增量（`since`） | 401 KB | 112 | 1.13 ms | 1.30 ms | 2.65 ms |

结论：
- 在 APFS 上 `COPYFILE_FICLONE` 为写时复制几乎零拷贝代价，配合 Chrome 原生 `visits_time_index` 时 1 天增量查询耗时 `< 1 ms`（较全量快约 84 倍）；
- 但在非 CoW 文件系统上每次复制整份 `History` 随文件体积线性增长（例如 50 MB 历史库每次全量复制约数十毫秒至百毫秒级），因此轮询间隔应保持合理（如分钟级）而非秒级，且每次仅对用户显式授权的单个配置执行。

---

## 5. 跨设备、时间精度、稳定身份与补采策略（对接 `docs/protocol.md`）

针对 `#41`、`#49`、`#50`、`#51` 提出明确的字段与同步契约：

| 维度 | 实测限制 | Local Helper 归档策略 |
|---|---|---|
| **跨设备与同步来源** | `visit_source.source` 仅区分 `0`（跨设备同步）、`1`/`NULL`（本机）、`2`（扩展）、`3`–`6`（导入），无法识别远端具体哪台设备或当时登录账号 | 原始 `visit_source` 必须原样保留在 `payload.visit_source` 并映射可读语义（`local` / `synced` / `extension` / `imported` / `unknown`）；**无法确定远端设备或历史账号时明确记 `null`/未知**，绝不拿 `Preferences` 假装每条访问的账号 |
| **时间精度** | 原库为 1601 纪元整数微秒；`docs/protocol.md` 顶层 `t_event_ms` 为毫秒 | 顶层 `t_event_ms = visit_time_chrome_us // 1000 - 11_644_473_600_000`；同时在 `payload` 原样保存 `visit_time_chrome_us`（精确整数微秒）和 `sub_ms_us`（`0..999`），确保亚毫秒顺序不丢失 |
| **稳定身份与库代次** | `visits.id` 为单库 `AUTOINCREMENT`，但删除重建 `History` 或换配置后编号会从 1 重排 | `source` 按设备+用户选定配置隔离（如 `mac:chrome:<profile_slug>`）；为目标 `History` 库记录不可变 `db_generation`（如建库指纹 / 首个观测 `min(visits.id)+visit_time` 锚点，记录在 `sources.cursor`）；`ext_id = "<db_generation>:<visit_id>"`，彻底消除同秒不同页、同毫秒同页、跨配置和库重建后的编号冲突 |
| **标题与网页正文边界** | `urls.title` 仅保存该 URL 当前标题；`History` 不含网页正文 | `payload` 明确记录 `title` 与 `title_scope: "url_current_mutable"`，且不声明正文已保存；重扫同一访问时，若只更新不可变字段则 `t_captured_ms` 固定为 `t_event_ms`（重传不生新版本），只有当策略显式追踪标题变更时才在标题变化时按规则记录版本并标注非历史当时标题 |
| **重定向与跳转边** | ChromeExtractor 丢弃中间跳并受限于 20 跳 | 采集层保留完整重定向链节点（或至少原始 `from_visit`、`opener_visit`、跳数与链条 URL 列表及是否超上限标记），过滤规则显式可审计而非静默丢弃 |
| **回填、重叠窗口与迟到同步** | `Chrome Sync` 可延迟送达较早时间戳的 `visit_source=0` 记录；原库 `visits.id` 与 `visit_time` 不严格单调同步 | 在 `sources.cursor` 中同时维护两套水位：(1) `last_visit_id`（捕捉所有新写入的本地与迟到同步行，因为 Chrome 写入迟到同步行时会分配新的更大 `visits.id`！）；(2) `last_visit_time_us` 配合时间回看重叠窗（如 24 小时，兼容库合并或乱序场景）。两路查询结果均以 `ext_id = "<db_generation>:<visit_id>"` 幂等去重；检测 `max(visits.id) < cursor.last_visit_id` 或锚点变更时识别为**库重建**并切换新 `db_generation` 从头回填，同时保留已归档旧记录（上游清理不触发本地擦除） |

---

## 6. 复用结论（直接复用 vs 补采 vs 独立实现）

基于 `#38` 与本轮全部合成实测，对 Chronicle `6caefe2` 的 `@chronicle.app/chrome` 给出明确裁决：

1. **不复用 `ChromeTransformer`**：丢弃 `visit_id`、`transition`、`visit_source`、`profile`、`visit_duration`，并在同 URL 同毫秒与跨配置场景下发生真实主键碰撞，且强行把当前/最后同步账号套用于全部历史记录。
2. **不原样黑盒复用 `ChromeExtractor`**：其 6 处实测缺口与 Local Helper 的高保真归档要求冲突——(a) 丢弃 `visit_source` 导致同步/本地不可分；(b) 丢弃亚毫秒微秒与 `visit_duration`；(c) 丢弃重定向中间跳且 20 跳封顶；(d) 自定义 `copyHistory()` 忽略 `-wal` 且跳过 `assertDatabaseSchema()`；(e) 默认读取 `Preferences` 归因账号；(f) 无断点续传游标且默认严格 `>`/`<` 边界。同时直接调用它会在 Python 主工程引入 Node.js 运行时依赖。
3. **推荐做法（参考逻辑 + 轻量独立 Python 只读采集器）**：
   - **直接复用其已验证的领域规则**：1601 微秒换算常量、`ui::PageTransition` 核心类型与修饰位定义、`from_visit`/`opener_visit` 重定向链遍历算法，以及 `SqliteExtractor.snapshot()` 同时复制主库 + `-wal`（并兼容 `-journal` 检查）的只读快照模式；
   - **独立实现薄采集器（在 `#41` 最小交付验证与 `#49`/`#50` 正式落地）**：使用 Python 标准库 `sqlite3` 以只读快照方式直接读取用户指定的单个 Chrome `History`（连同 `-wal` 若存在），零 Node.js 生产依赖、零上游存储耦合、完整保留原库身份与精度并直接按 [上传协议](protocol.md) 交付。

---

## 7. 可复现命令与未覆盖项

### 7.1 可复现命令

```bash
# 1. 纯离线验证（未设置 CHRONICLE_DIR 时实时用例显式报 SKIPPED）
PYTHONPATH=. .venv/bin/python -m pytest --noconftest -v tests/test_chronicle_baseline.py tests/test_browser_fidelity.py

# 2. 连接已构建的 Chronicle 6caefe2 检出实时复现全部 #38 与 #39 用例
CHRONICLE_DIR=/path/to/chronicle-6caefe2 PYTHONPATH=. \
  .venv/bin/python -m pytest --noconftest -v tests/test_chronicle_baseline.py tests/test_browser_fidelity.py

# 3. 单独生成/更新完整实测报告（含 10,000 条规模基准）
PYTHONPATH=. .venv/bin/python -m evaluation.chronicle.browser_fidelity \
  --chronicle-dir /path/to/chronicle-6caefe2

# 4. 仓库边界检查
.venv/bin/python scripts/check_boundaries.py --review --guards
```

### 7.2 明确未覆盖项

- **Safari（`@chronicle.app/safari`）**：本轮**未验证**（未构造 Safari 合成库，未实测 Safari `History.db` / `Bookmarks.plist` / `Accounts4.sqlite` / Full Disk Access）；
- **真实用户浏览器配置与真实历史数据库**：按公开脱敏边界未触碰任何真实 Chrome/Safari 目录、真实访问记录或登录凭据；
- **Chrome 云端同步历史（超出本机 90 天保留期的 Google 账号云端记录）**：不在本地 SQLite 读取范围内；
- **实际采集器接入与总账查询验证**：按计划留待 `#41`、`#49`、`#50`、`#51`。
