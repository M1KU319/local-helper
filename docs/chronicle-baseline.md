# Chronicle 上游基线固定与三层对照方法

[5.5 设计](5.5.md) · [上传协议](protocol.md) · [Epic #6](https://github.com/shabi640/local-helper/issues/6) · [Story #38](https://github.com/shabi640/local-helper/issues/38)

本文固定 Chronicle 上游审查基线、记录运行依赖与许可、建立可重复的**原库（Raw SQLite）→ Extractor → Transformer**三层对照方法，并给出合成库实测证据、只读快照/WAL/结构变化边界、额外读取范围清单，以及上游升级对照检查与停止条件。

> **范围边界（仅覆盖 #38）**：本轮仅做离线对照研究与可复用验证框架（位于 `evaluation/chronicle/`），**不向 `local_helper/` 引入任何生产集成、外部依赖、上游存储或同步服务**。主力浏览器完整保真度评测归 [#39](https://github.com/shabi640/local-helper/issues/39)；Apple Notes 评测归 [#40](https://github.com/shabi640/local-helper/issues/40)；最小适配器交付验证归 [#41](https://github.com/shabi640/local-helper/issues/41)。

---

## 1. 上游版本固定、许可与运行依赖

| 项目 | 固定值 / 结论 | 核实依据 |
|---|---|---|
| 官方仓库 | `https://github.com/chronicle-app/chronicle` | 仓库根目录 `package.json` |
| 固定提交 | `6caefe2734d561217a746235a9d395fad7429a33`（短码 `6caefe2`，2026-12-23） | 核对上游 `main` HEAD 即 `6caefe2`（其后 0 个提交），无需替代版本 |
| 上游包版本 | `0.5.0`（含 `v0.5.0` 之后合并至 `6caefe2` 的未发版 changesets） | 根 `package.json`、`git tag` |
| 开源许可 | **MIT License**（根目录及各子包均附 `LICENSE`） | 允许研究、复用与按需重写，无强传染性条款 |
| 运行时要求 | Node.js `>=22.16.0`（`.nvmrc` 为 `22.16.0`；`core/etl-sqlite` 要求 `>=22.13.0` 内置 `node:sqlite`，`file:?immutable=1` 需 `>=22.15` / `>=23.11`） | 根 `package.json`、`core/etl/src/archive/databases.ts` |
| 最小工作区依赖 | `@chronicle.app/logging`、`@chronicle.app/schema`（`zod`、`@noble/hashes`）、`@chronicle.app/etl`、`@chronicle.app/etl-sqlite`（`zod` + 内置 `node:sqlite`），按来源附带 `@chronicle.app/apple` 或 `@chronicle.app/google` | 隔离工作区 `--ignore-scripts` 安装共 72 个包，`tsc -b` 与 20 项上游单测全通过（验证环境 Node `v26.14.0`） |

### 1.1 上游定位与明确不接入的组件

Chronicle 采用 `Extractor → Transformer → Loader` 三段 ETL 架构，并自带本地存储、折叠归并、CLI 和服务层。对照 [ADR 0001](adr/0001-memory-boundary.md) 与 [5.5 设计](5.5.md)：

- **仅允许评估参考或局部复用的层**：只读来源读取逻辑（`Extractor` 查询、解码与快照思路）及其公开结构定义。
- **严禁接入的层**：
  - `core/persistence`（Chronicle 自有的长期 SQLite 存储与实体折叠库——Local Helper 严禁引入第二套长期存储）；
  - `apps/cli`（`chronicle import` / `store` / `serve` 与默认 `--limit 100` 截断）；
  - `core/server`、`core/client`、`core/auth`（上游服务、同步与 OAuth 凭据管理）；
  - `Transformer` 的归并语义（如丢弃原始 `visit_id`、按压缩键折叠记录、把当前登录账号套用到全部历史记录）。
- **关键能力缺口（`6caefe2` 源码核实）**：`Extractor.newestFirst` 与 `keyOf()` 在 `core/etl/src/extractor.ts` 中目前仅作声明（注释明确写着 *"Declared only; nothing reads it yet"*），`performExtract()` 无内置断点续传游标；续传与库代次必须由 Local Helper 采集协议（`sources.cursor`）独立管理。

---

## 2. 可重复的三层对照方法

对照工具位于 `evaluation/chronicle/`：

- [`evaluation/chronicle/harness.py`](../evaluation/chronicle/harness.py)：合成库构造器、独立原库 SQLite 直读（先从 `visits` 表独立核算总数与 ID 集合，再 `LEFT JOIN urls` 保留缺失外键行）、逐条与逐字段三层比对器 `compare_three_layers()`（含重复/意外提取 ID 检测、将匹配原库行的转换动作 `transformed_actions_matched` 与意外 ID 转换动作 `transformed_actions_unexpected` 分项汇总并核平至全部产出 `transformed_actions_total`、实际时间字段精度留存与截断比对）、共享辅助函数 `resolve_action_key()` / `find_action_key_collisions()` / `group_action_key_collisions()` / `strip_volatile_extraction_fields()`，以及统一信息损失分类表 `LOSS_REASONS`。
- [`evaluation/chronicle/run_chronicle.mjs`](../evaluation/chronicle/run_chronicle.mjs)：Node.js ESM 桥接脚本，强制校验目标 Chronicle 检出的 `git rev-parse HEAD == 6caefe2734d561217a746235a9d395fad7429a33`（未传 `--allow-unpinned` 时失配直接以退出码 3 中止），运行真实编译的 `6caefe2` 插件与核心 SQLite 模块；遇到重复提取 ID 时对 `transformed_by_id[id]` 追加保留全部产出并额外记录逐次转换序列 `transformed_occurrences`，绝不覆写丢弃前次转换结果。
- [`evaluation/chronicle/baseline.py`](../evaluation/chronicle/baseline.py) 与实测基线产物 [`evaluation/chronicle/baseline_6caefe2.json`](../evaluation/chronicle/baseline_6caefe2.json)：产出完全脱敏、确定性的 JSON 证据。

### 2.1 三层定义与损失原因分类

| 层次 | 数据来源 | 对照关注点 |
|---|---|---|
| **L0 原库（Raw DB）** | 直接只读打开合成 SQLite 库（`?mode=ro`） | 全量原始行、原生自增编号、原生时间戳单位（如微秒或浮点秒）、关联元数据（如 `visit_source`、`visit_duration`） |
| **L1 Extractor** | 运行真实 `6caefe2` `Extractor.setup()` + `extract()` | `WHERE` 过滤掉哪些行、字段裁剪与时间截断、快照/WAL 漏读、读取了哪些库外文件 |
| **L2 Transformer** | 运行真实 `6caefe2` `Transformer.performTransform()` | 1 条输入变为 0/1/N 条 Action 的拆分或过滤、原始编号/标志位丢失、`@key` 去重碰撞、强加当前账号作为 `agent` |

标准化的信息损失分类标签（定义于 `harness.py:LOSS_REASONS`）：

- `filtered_at_extractor` / `filtered_at_transformer`：行被过滤或转换返回空列表
- `field_dropped_at_extractor` / `field_dropped_at_transformer`：原始列或提取字段被丢弃
- `precision_truncated`：时间戳亚毫秒/亚秒精度被向下截断
- `mutable_field_overwrites_history`：原库仅保留可变当前值（如 `urls.title`），覆盖历史快照
- `key_collision_at_transformer`：不同原始记录映射到完全相同的 Transformer `@key`
- `boundary_excluded_strict_range`：默认严格 `>` / `<` 排除边界时刻
- `wal_not_copied_by_custom_snapshot`：自定义拷贝逻辑忽略 `-wal` 导致未 checkpoint 行丢失
- `hardcoded_or_inferred_metadata`：把当前登录账号或硬编码设备类型套用到每条历史记录
- `schema_rejected`：结构变化缺必选表/列触发拒绝
- `duplicate_or_unexpected_extracted_id`：Extractor 或 Transformer 产出重复 `visit_id` 或原库不存在的意外 ID（正常单条访问拆出多条 Action 如 `ViewAction + NavigateAction` 不判为重复）

**原始编号按值核对**。每个主 Action 都携带与原库编号相等的值，才算保留编号，否则该原始行记一次 `field_dropped_at_transformer:<编号字段>`：

- **编号类型**：原库、Extractor 和 Action 三层用同一规则，只接受非空字符串和整数。整数 `7` 与字符串 `"7"` 相同，`"07"` 不等于 `7`。`null`、空串、布尔、浮点、列表和对象都不是编号，不转成文本比较，因此 `true` 不等于 `"True"`，`[7]` 不等于 `"[7]"`。Extractor 给出这类值时计入 `missing_extracted_ids`。
- **原库编号无效**：该行无法与任何提取记录对应，`id` 为 `null`，`status` 为 `unverified`，不列 Action，也不计入 `dropped_at_extractor`。文本相同的有效编号行照常核对。
- **Action 归属**：`transformed_by_id` 按文本分组，提取编号 `7` 和 `[7]` 的 Action 都在 `"7"` 下。调用方要传入 runner 的 `transformed_occurrences`，其 `index` 对应 `extracted_records` 的下标。比对器据此把无效编号提取的 Action 移入 `unexpected_extracted_ids`，该条目的 `id` 为 `null`，附 `extraction_index`。
- **没有逐次记录**：只要有一次提取的编号无效，就无法确定它的 Action 落在哪个分组，所有含 Action 的分组都标为未核实。Action 仍在原处列出并计数一次，不表示它属于该行。提取编号全部有效时照常核对。
- **逐次记录矛盾**：每条记录都要有整数 `index`、字符串 `id` 和 Action 列表，下标与提取记录一一对应，有效编号与 `id` 相同，合并后与分组完全一致。比较时区分类型，`true`、`1` 和 `1.0` 互不相同。有一处不符就不采用逐次记录，Action 留在原分组，所有分组都标为未核实。
- **跨配置分析**：`analyze_cross_profile_actions()` 使用同一规则。能确定归属时，`visit_id` 保留提取到的值和类型，`"07"` 不会变成 `7`。不能确定时 `visit_id` 为 `null`，由 `identity_gap` 说明原因，由 `extraction_index` 或 `transformed_group` 指明位置。
- **声明的位置**：调用方用 `transformed_id_paths` 写明的位置，未写明时取 Action 自身 `@key` 中的编号位置。声明的每个位置都必须等于原库编号，有一处为 `null` 或空串就算不完整，其他位置的值不参与判断。Apple Notes 的 `UpdateAction` 声明了 `object.sourceId`。
- **候选位置**：没有任何声明时，查看同名字段、`sourceId`、`object.sourceId` 和 `result.sourceId`。空值视为未使用，非空值至少要有一个，并且全部等于原库编号。Chrome 的 `ViewAction` 不含编号，以 URL 与时间为 `@key`，因此记为丢失。
- **主 Action**：由 `primary_action_type` 指定，有几个就核对几个，与先后顺序无关。其他类型的 Action 编号相符不能代为证明，编号不符也不影响结果。
- **重复提取**：同一编号被提取 N 次时，主 Action 必须恰好 N 个。传入 `transformed_occurrences` 时还要求每次恰好一个，否则只核对总数，不能排除其中一次产出两个、另一次没有产出。该行始终带有 `duplicate_count_N`。
- **原库编号重复**：多个原始行共用一个编号时，无法判断 Action 属于哪一行，这些行都按未保留处理。Action 只在其中第一行列出并计数一次，这不表示它属于第一行。这些行的 `status` 和 `extracted_count` 描述的是该编号，不能证明每一行都被提取。

未通过核对的行按需附加两个字段，没有对应情况时不输出，已有报告格式不变：

- `transformer_identity_mismatches`：读到但不符的值，以及声明位置上的 `null`，附 Action 序号。
- `transformer_identity_gaps`：证据不足的原因，取值如下。后两种也可能出现在 `unexpected_extracted_ids` 的条目和跨配置分析的 `identity_gap` 中。
  - `primary_actions_<M>_for_extractions_<N>`：主 Action 总数与提取次数不符，或没有主 Action。
  - `primary_actions_split_<a>_<b>_across_extractions`：总数相符，但各次提取的主 Action 数不是都为 1。
  - `raw_id_shared_by_<N>_rows`：多个原始行共用该编号。
  - `raw_id_invalid_<类型>`：原库编号无效。
  - `actions_may_belong_to_<N>_invalid_id_extractions`：没有逐次记录，且有 N 次提取的编号无效，Action 可能来自其中一次。
  - `transformed_occurrences_inconsistent`：逐次记录与其他输入矛盾，未采用。

跨配置分析的 `identity_gap` 另有两种取值：`extracted_id_invalid` 表示提取编号无效，`transformed_without_extracted` 表示该分组没有对应的提取记录。

---

## 3. 合成库实测证据（固定提交 `6caefe2`）

以下数据均由 `run_chronicle.mjs` 在隔离合成库上直接运行真实编译的 `6caefe2` 产出，保存在 [`evaluation/chronicle/baseline_6caefe2.json`](../evaluation/chronicle/baseline_6caefe2.json)。

### 3.1 三层对照冒烟样本（8 条合成记录，验证对照方法与独立原库基准）

为避免提前替代 `#39` 的完整主力浏览器评测，本基线构造 8 条合成 Chromium `History` + `Preferences` 记录验证三层对照流水线（其中 **`visit_id=99` 刻意引用不存在的 `url_id=999`**，用于验证独立原库基线不会与 `ChromeExtractor` 的 `INNER JOIN urls` 一同静默漏行；完整浏览器保真度、同秒碰撞、标题改写、多配置与回填评测留在 `#39`）：

- **条数汇总**：原库 `visits` 表独立计数 **8 条**（`[1, 2, 3, 4, 5, 6, 7, 99]`）→ Extractor 输出 **3 条**（`determineCount = 3`，跳过 **5 条**，0 重复 ID，0 意外 ID）→ Transformer 共输出 **4 条 Action**（`transformed_actions_matched = 4`、`transformed_actions_unexpected = 0`、`transformed_actions_total = 4`，含 3 条 `ViewAction` + 1 条 `NavigateAction`，0 条 Transformer 过滤，0 次键碰撞）。

| 原库 `visit_id` | 原库场景 | Extractor 结果 | Transformer 结果 | 实测信息损失与原因 |
|---|---|---|---|---|
| `1` | 本地点击访问，`+789µs` 亚毫秒、`visit_source=NULL` | 保留（`unix_ms=1738404001000`） | 1 `ViewAction` | 实测未保留亚毫秒字段（`789µs` 截断）；Extractor 丢弃 `visit_source`、`visit_duration`；Transformer 丢弃 `visit_id`、`transition` 并注入当前 `Preferences` 账号 |
| `2` | 重定向中间跳（无 `CHAIN_END`） | **跳过** | 0 | `filtered_at_extractor:redirect_hop_without_chain_end`（仅在内部追踪 `from_visit` 生成下一跳 `followed_url`） |
| `3` | 重定向落点，`+450µs`，`visit_source=0`（同步来源） | 保留（含 `navigation`） | 2（`ViewAction` + `NavigateAction`） | 实测未保留亚毫秒字段（`450µs` 截断）；Extractor **丢弃 `visit_source=0`（无法区分本地与跨设备同步）** 和 `visit_duration`；Transformer 丢弃 `visit_id`、`transition` |
| `4` | 自动子帧（`core_type=3`） | **跳过** | 0 | `filtered_at_extractor:skipped_core_type_3` |
| `5` | 浏览器内置页 `chrome://settings` | **跳过** | 0 | `filtered_at_extractor:non_http_scheme_chrome` |
| `6` | Firefox 导入记录（`visit_source=3`） | **跳过** | 0 | `filtered_at_extractor:non_browsed_visit_source_3` |
| `7` | 空标题 HTTPS 页（`title=""`） | 保留（`title=null`） | 1 `ViewAction`（省略 `object.name`） | Extractor 丢弃 `visit_source`、`visit_duration`；Transformer 丢弃 `visit_id`、`transition` 并注入当前账号 |
| `99` | 悬空外键访问（`url_id=999`，`urls` 表无对应行） | **跳过** | 0 | `filtered_at_extractor:unmatched_url_reference`（`ChromeExtractor` 使用 `INNER JOIN urls` 静默丢弃；独立原库基准用 `SELECT COUNT(*) FROM visits` + `LEFT JOIN urls` 保留并归因） |

### 3.2 只读快照、WAL 与排他锁实测

| 实测项 | 预期原库 ID | 实测读取 ID | 关键发现 |
|---|---|---|---|
| `SqliteExtractor`（声明 `static databases`）读未 checkpoint 的 WAL 库 | `[1, 2, 3]` | `[1, 2, 3]` | 通过 `snapshot()` 使用 `COPYFILE_FICLONE` 同时复制主库与 `-wal`（最多重试 3 次、间隔 200ms），以 `{ readOnly: true }` 打开临时副本，**源目录文件列表零改动**（`source_dir_unchanged = true`） |
| 仅复制主库文件（不带 `-wal`）对照 | `[1, 2, 3]` | `[1]` | 未 checkpoint 的 2 条 WAL 行（`2`、`3`）静默不可见 |
| `ChromeExtractor.copyHistory()` 读 WAL 模式合成 `History` 库 | `[1, 2]` | **`[1]`** | **重要实测缺陷**：`ChromeExtractor` 未声明 `static databases` 并覆写了 `setup()`，其 `copyHistory()` 仅检查 `-journal` 而不复制 `-wal`；若源库处于 WAL 模式且存在未 checkpoint 写入，会**静默丢失**未落主库的行（`chrome_extractor_missed_uncheckpointed_wal = true`） |
| 未声明 `static databases` 的 `SqliteExtractor` | — | 直接打开原文件 | 直接 `new DatabaseSync(input, { readOnly: true })`，遇到宿主排他锁会抛 `SQLITE_BUSY`（`errcode % 256 === 5`），需子类自行回退复制 |

### 3.3 结构变化（Schema Drift）与版本限制实测

通过真实 `assertDatabaseSchema()` 实测 5 种场景（基线要求 `events(id, at, note?)`，另含 `supported: false` 的旧版 `legacy_events`）：

| 场景 | 是否接受 | 错误码 / 行为 |
|---|---|---|
| `full_schema`（表与全列齐备） | 接受 | 返回全部小写表列映射 |
| `optional_column_omitted`（缺少 `note?` 可选列） | 接受 | 兼容旧版本缺可选列（如 `ChromeExtractor` 手动检查 `PRAGMA table_info(visits)` 兼容 2022 年前缺少 `opener_visit`） |
| `required_column_missing`（缺少必选列 `events.at`） | **拒绝** | `input-not-found`（`"That’s a version of the database this can’t read"`，`missing: ["events.at"]`） |
| `unsupported_schema_version`（命中 `supported: false`） | **拒绝** | `input-not-found`（`"That’s a version of the database this can’t read"`） |
| `unknown_database`（无关表结构） | **拒绝** | `input-not-found`（`"That isn’t the database"`） |

> **注意**：`ChromeExtractor` 在 `6caefe2` 中**未声明 `static databases`**，因此不会走 `assertDatabaseSchema()` 预检，结构变化只会在 `extract()` 执行 SQL 时才报错；而 `SafariExtractor` 声明了 `static databases`，会在 `setup()` 阶段拦截结构不匹配。

### 3.4 时间窗口边界实测（`timeRangeConditions`）

在合成表 `ticks = [(1, 1000), (2, 1500), (3, 2000)]` 上查询 `since = 1000`、`until = 2000`：

- 默认比较符：`ts > ? AND ts < ?` → 仅返回 **`[2]`**，精确落在 `since`（`1000`）和 `until`（`2000`）边界的两条记录均被静默排除。
- 显式传入 `{ sinceOp: '>=', untilOp: '<=' }` → 返回 `[1, 2, 3]`。
- 这意味着直接复用默认 `since`/`until` 做分片回填或增量同步时，**必须设置重叠扫描窗口并靠稳定 `ext_id` 去重**，不可用严格接缝拼接时间窗。

### 3.5 上游额外读取范围与权限审计（`6caefe2` 源码核查）

| 组件 / 插件 | 目标主文件 | 额外读取的文件或系统命令 | 权限与边界风险 |
|---|---|---|---|
| `@chronicle.app/apple`（`account.ts`） | 无单独主库 | `~/Library/Preferences/MobileMeAccounts.plist`、调用 `/usr/bin/plutil` 与 `/usr/bin/defaults`、回退只读打开 `~/Library/Accounts/Accounts4.sqlite` | 默认静默读取本机当前 Apple Account，并把当前账号标注为所有历史记录的 `agent`；除非显式传 `account: null` |
| `@chronicle.app/apple`（`addressbook.ts`） | 通讯录辅助库 | `~/Library/Application Support/AddressBook/**/AddressBook-v22.abcddb` | 在 `6caefe2` 中由 `imessage` 与 `apple-call-history` 调用；`apple-notes` 未调用，但未来升级须防引入未授权通讯录读取 |
| `@chronicle.app/safari` | `~/Library/Safari/History.db` | 同目录 `Bookmarks.plist`（书签提取器）+ 上述 `getICloudAccount()` | macOS 强依赖 Full Disk Access；不发现 `~/Library/Safari/Profiles/<UUID>/History.db` 多配置 |
| `@chronicle.app/chrome` | `.../Chrome/{profile}/History` | 同目录 `Preferences`（读 `sync.gaia_id`、`google.services.last_gaia_id`、`account_info`）；`ChromeLocator` 另读上级 `Local State`（`profile.info_cache`）与全部配置的 `Preferences` | 未读取 `Cookies`、`Login Data` 等凭据库，但 `Preferences` 含账号元数据且仅反映当前/最后同步账号，**不能证明历史单条访问时的账号** |
| `@chronicle.app/apple-notes` | `~/Library/Group Containers/group.com.apple.notes/NoteStore.sqlite` | 同容器内 `Accounts/` 媒体附件路径（仅校验存在并记录路径，非完整字节复制） | macOS 依赖 Full Disk Access；详细边界交由 `#40` 实测 |

---

## 4. 上游升级对照检查清单与停止条件

未来若评估从 `6caefe2` 升级到更新的 Chronicle 提交，必须按以下门禁在隔离环境先跑回归，再决定是否采纳：

### 4.1 升级前必跑检查

1. **提交与许可核验**：记录新旧完整 commit SHA、diff 范围与 `LICENSE` / 各依赖包许可，确认无非开源或传染性变更。
2. **依赖与运行时核验**：检查 Node.js 最低版本、新增 npm 依赖与原生二进制模块，禁止引入常驻后台服务或网络遥测。
3. **三层回归对照**：执行 `PYTHONPATH=. python -m evaluation.chronicle.baseline --chronicle-dir <new_checkout> --allow-unpinned` 及 `#39`/`#40` 来源套件，逐项比对与 `baseline_6caefe2.json` 的条数、字段、跳过原因、时间精度、WAL 与结构检查差异。
4. **额外读取范围审计**：重新 grep/审查新增文件系统路径、外部命令调用（`execFileSync`/`spawn`）和网络请求（`axios`/`fetch`）。

### 4.2 强制停止条件（触发任一条即停止升级，维持旧基线或独立实现）

- 未经许可变更（离开 MIT 或引入不兼容商业条款）；
- 引入强制依赖 `core/persistence`、`apps/cli` 存储/同步、远端上报或联网遥测；
- 未经授权扩大本机读取范围（如读取浏览器 `Login Data`/`Cookies`、未授权通讯录 `AddressBook`、钥匙串或无关配置目录）；
- 三层对照出现**静默丢行、静默截断时间精度恶化、未解释的过滤条件收紧、或 WAL 未落盘数据丢失加剧**且无显式开关可关闭；
- 破坏只读打开约束（在源目录产生 `-wal`/`-shm` 或修改源库 `journal_mode`）。

---

## 5. 可复现命令、实测结果与未覆盖项

### 5.1 可复现命令

离线验证（不依赖网络或外部 Chronicle 检出；实时检出测试在未设置 `CHRONICLE_DIR` 时会**显式报告 `SKIPPED`** 而非静默返回）：

```bash
PYTHONPATH=. .venv/bin/python -m pytest --noconftest -v tests/test_chronicle_baseline.py
.venv/bin/python scripts/check_boundaries.py --review --guards
```

连接真实固定提交 `6caefe2` 检出复现全套实时对照（先在独立目录检出并构建 `6caefe2` 的核心与浏览器工作区；供验收及 `#39` 下游复跑核验）：

```bash
CHRONICLE_DIR=/path/to/chronicle-6caefe2 PYTHONPATH=. \
  .venv/bin/python -m pytest --noconftest -v tests/test_chronicle_baseline.py
PYTHONPATH=. .venv/bin/python -m evaluation.chronicle.baseline \
  --chronicle-dir /path/to/chronicle-6caefe2
```

### 5.2 下游兼容说明与未覆盖项

- **对 `#39`（PR #104）及 `#40` 的共享契约**：`#38` 统一维护独立原库读取（`read_raw_chrome_visits`）、三层比对（`compare_three_layers`，区分匹配与意外转换动作计数并与逐行及异常清单对账）、实际声明 `@key` 解析与按结构化作用域（如 `profile`）区分的碰撞检测（`resolve_action_key`、`find_action_key_collisions`、`group_action_key_collisions`）、易变字段规范化（`strip_volatile_extraction_fields`）及时间精度留存核验（`check_timestamp_precision`）。`#39`（PR #104）须直接复用上述共享辅助函数，并基于本修订后的 `#103` 基线重跑并核对全部下游证据。
- 主力浏览器完整选型与保真度验证（同秒多页、重定向长链、旧标题前后对照、多配置隔离、回填与增量代价）：归 [#39](https://github.com/shabi640/local-helper/issues/39)；
- Apple Notes 快照、共享作者、锁定笔记与云端附件边界：归 [#40](https://github.com/shabi640/local-helper/issues/40)；
- 最小适配器向 Local Helper 现有采集协议交付：归 [#41](https://github.com/shabi640/local-helper/issues/41)；
- 真实用户浏览器/Notes 数据库与 macOS TCC/Full Disk Access 弹窗实测：按隐私边界不进入公开仓库。
