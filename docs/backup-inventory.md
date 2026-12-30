# 备份清单与历史兼容

[运行与演练](mac.md#备份与隔离演练) · [恢复后的授权](authorization.md#after-restoring-a-backup) · [删除](删除.md) · [5.5 验收](5.5-验收.md) · [#132](https://github.com/shabi640/local-helper/issues/132)

## 1. 适用范围

这份清单供 [备份程序](../local_helper/backup.py) 直接读取。第 2、3 节的分级同时用于创建和校验。兼容数据库 035 和 036。保留历史表用于恢复、追溯及删除，并不启用旧有采集器、模型、助手或工具。

| 类别 | 备份范围与处理 |
|---|---|
| A | 权威数据，必须整体保存并核对 |
| B | 旧版派生内容。`full` 包含这些表的数据，`authoritative` 不含。5.5 不重新生成，要保留原状时选 `full` |
| C | 凭据与密钥，隔离保护，不进入主备份 |
| D | 临时状态，不复制表数据或临时工作目录 |

## 2. 数据库表

036 共 55 张表。035 没有 `permissions`、`destinations`，共 53 张。两种范围都保留结构、视图、函数及触发器。

### 2.1 A 类：不可替代的权威账本、授权、擦除、同义词种子与幂等表（31 张）

| 表名 | 来源迁移 | 职责与不可替代原因 |
|---|---|---|
| `schema_migrations` | `db.py` | 已执行的迁移版本，决定恢复时表结构与代码版本是否匹配 |
| `synonyms` | `001` | 全文检索同义词表（`001_schema.sql` 一次性写入 28 条种子记录，如 `酒店 → hotel`）。保留 `schema_migrations` 恢复时，`local_helper/db.py:migrate()` 会跳过已记录的 `001`，省略 `synonyms` 数据会使恢复库清零（0 条）并改变同义词扩展检索结果，且严禁重跑整份 `001_schema.sql`。因此当前版本（迁移 `001`–`036`）**必须随 A 类权威备份保留 `synonyms` 种子数据**，除非后续实现并实测验证等价的、不重跑整份 `001` 的版本感知种子恢复路径 |
| `devices` | `001`, `009` | 设备身份、公钥、旧版推送登记与吊销时间 |
| `tokens` | `001` | 令牌 SHA-256 哈希、权限范围（`scopes`）和吊销时间，**不存明文令牌** |
| `sources` | `001` | 各来源采集书签（`cursor`）、首次/最近收件时刻与计数，是续传与防重起点 |
| `batches` | `001`, `024` | 已收批次指纹、归档路径（`object_key`）及首收幂等回执（`receipt`），其中可附仅供内部核对的改写后指纹（`sealed_sha256`） |
| `blobs` | `001` | 文件库原件登记表（`sha256`、`byte_size`、`mime`），与 `blobs/` 目录一一核对 |
| `records` | `001`, `011`, `024`, `028` | 保留版本与擦除依据的核心总账（含 `erased_by`/`image_erased_by` 标记与全部历史版本） |
| `record_blobs` | `001`, `024` | 记录版本与内容寻址原件的关联（角色、原文件名、MIME） |
| `record_seen` | `024` | 来源重复声明“内容未变”的观测记录，乱序补传旧版时决定版本恢复逻辑 |
| `tombstones` | `001`, `011` | 按身份彻底删除的拒收名单（手记、更正、整段活动、到访、录音及历史业务），防止重传复活 |
| `erase_scopes` | `011` | 按时间窗/条件删除的持久规则，后续晚到记录收件时继续自动补删 |
| `erased_blobs` | `011` | 已彻底删除的文件指纹名单，防止被删文件重新传回时残留 |
| `erase_files` | `011`, `013`, `025` | 擦除提交后待完成的文件收尾队列（放黑帧 MP4、删旧文件、重写封存批次） |
| `erase_lists` | `030` | 擦除涉及的片段起始帧与需重索引消息编号，用于追溯引用已删内容的回答 |
| `diary_days` | `025` | 需核实旧日记副本的日期，程序不再写日记 |
| `errand_folders` | `025` | 已删办事的待清理磁盘目录队列 |
| `screenpipe_ranges` | `030` | 历史上未确认外部清理的时间段，新版不连接上游 |
| `push_tokens` | `009` | 旧版推送的登记与作废记录，新版无推送 |
| `memo_screens` | `018` | 旧版筛选标记，只作历史核对 |
| `errand_seen` | `020` | 办事记录已处理标记，防止重复写入决定记录或记忆条目 |
| `job_steps` | `029` | 后台分步任务（筛备忘、读办事）的已完成步骤与重试计数，避免重做已提交动作 |
| `memory_exports` | `026`, `032` | `关于我.md`、`我的习惯.md` 各导出版的条目摘要与文档属性基线，防止读回时误判删除 |
| `dictionary_copy` | `026` | `词典.md` 最近一次完整副本，用于文件残缺或丢失时恢复用户手写条目 |
| `tool_access` | `034` | 受信宿主授予本地工具令牌的能力矩阵（`tools`/`targets`/`local_only`/`expires`） |
| `permissions` | `036` | 每个来源的采集、保留、分析、访问、披露决定（允许、拒绝、撤回、到期），只增不改，一致点记录 `max(seq)` |
| `destinations` | `036` | 本机、局域网 `host:port` 背后真实目的地的声明，只增不改，一致点记录 `max(seq)`，换机或恢复后逐条复核 |
| `tool_operations` | `034`, `035` | 显式写操作的幂等账本、状态机与唯一业务效果键（`effect_key`），防止恢复后重复执行 |
| `tool_observations` | `034` | 某次授权版本实际读到过的记录版本，约束修改前必须先读当前版本 |
| `tool_mail_evidence` | `035` | 已披露本地邮件绑定证据，用于跨轮复核且不额外留存邮件正文 |
| `tool_deliveries` | `035` | 签名读取实际返回给调用方的记录版本集合，用于删除追溯 |

### 2.2 B 类 旧版派生表（19 张）

| 表名 | 历史写入程序 |
|---|---|
| `projections` | 投影框架（`001`, `002`） |
| `projection_errors` | 投影框架（`001`） |
| `projection_touches` | 投影框架（`005`） |
| `ts_points` | `timeseries` |
| `screen_segments` | `screen_segments` |
| `screen_frame_video` | `screen_video` |
| `search_docs` | `search` |
| `events` | `events_jsonld`, `events_calendar` |
| `gateway_codes` | `gateway_codes` |
| `chat_conversations` | `chat` |
| `chat_turns` | `chat` |
| `chat_reminders` | `chat` |
| `screen_descriptions` | `screen_descriptions` |
| `screen_summaries` | `screen_summaries` |
| `voice_transcripts` | `voice_transcripts` |
| `name_texts` | `name_scan` |
| `name_lines` | `name_scan` |
| `chunks` | `vectors` |
| `embed_cache` | `vectors`（缓存） |

### 2.3 D 类：瞬态运行表（5 张，不纳入权威备份）

| 表名 | 来源迁移 | 瞬态原因与恢复处理 |
|---|---|---|
| `pair_codes` | `001` | 15 分钟一次性配对码哈希，恢复后直接清空，需要时重新生成 |
| `seen_requests` | `009` | 请求防重放短窗口，正式恢复前先隔离并核对时钟和密钥 |
| `uploads` | `014` | 手机分块上传未完成进度（对应 `tmp/upload-*`），恢复后清空，由设备重查 `/v1/blobs/held` 重传 |
| `uploaded` | `016` | 刚传完尚未被记录引用的短生命期登记，恢复后清空，未引用原件由采集端重传或 `sweep_unused` 清理 |
| `tool_pages` | `034` | 已停用的历史工具分页游标 |

### 2.4 与 #32 的衔接

历史 PR #107 在迁移 036 引入授权。旧版清单的适配规则是由后合入 `main` 的 PR 完成最终适配，入口见 [docs/README.md](README.md)。

| 对象 | 归类与校验 |
|---|---|
| `permissions` | A 类，保留全部决定、期限和序号。分析与披露仅能拒绝或撤回 |
| `destinations` | A 类，保留旧目的地声明和序号。5.5 不提供新登记，也不连接任何目的地 |
| `public_visible` 的 19 个视图、`summary_sources()`、`scope_chunks()`、`decisions_append_only()` 和触发器 | 恢复后逐项核对，缺失时保持关闭，不能改用原表绕过查看授权 |

## 3. 文件和路径

### 3.1 A 类 原件和手工文件

`LOCAL_HELPER_BLOB_DIR` 下核对 `blobs/` 与 `inbox/`。对照总账、文件指纹、大小和封存批次。拒收或清除的行不能借旧批次恢复。

旧版 JSON 批次有时会在同一对象内重复字段，只有最后一个值进入总账。新版拒收这类输入。核对旧档案时，只有上传时的指纹匹配，或从已核实文件删去整行后登记的指纹匹配，才允许按旧格式解释原文。这个指纹只在内部存储，重传回执不变。即使指纹匹配，仍要比对总账中的保留行与版本。

更早的改写、换文件后尚未提交便中断的改写，可能没有可核实的指纹。此时按严格格式核对。如果遇到重复字段，备份或演练会报告批次损坏。请保全当前文件，结合可信旧备份和后续删除记录核对，不能直接回填含已删内容的整批。


| 手工文件 | 配置项 |
|---|---|
| 关于我 | `LOCAL_HELPER_ABOUT_ME` |
| 我的习惯 | `LOCAL_HELPER_HABITS` |
| 词典 | `LOCAL_HELPER_DICTIONARY` |
| 历史清单 | `LOCAL_HELPER_CHECKLIST` |
| 删除规则 | `LOCAL_HELPER_ERASE_RULES` |

前 3 项还要核对历史版本标记。文件过去从未生成，且库中无版本依据时可以不存在。有应达到的版本却找不到文件时不得视为空文件。

### 3.2 B 类 历史磁盘副本

`LOCAL_HELPER_DIARY_DIR` 是旧日记目录。它不随主备份自动复制，也不再重建。若曾手工编辑，须由本人另行保护，删除时仍要核对。设备待发数据和手工另存的附件也要独立核查。

### 3.3 C 类 密钥和凭据

严禁把以下明文、密钥文件或内容写入主备份、校验报告、普通日志或公开项目。

- `LOCAL_HELPER_SECRETARY_DIR` 的 `ohttp-*.pem` 和历史 `push-*.pem`。核对目录权限和 `tmutil addexclusion` 的实际结果。入口已不需要推送密钥。
- 旧配置 `LOCAL_HELPER_APNS_KEY_FILE_SANDBOX`、`LOCAL_HELPER_APNS_KEY_FILE_PRODUCTION` 指向的私钥。
- `.env`、`~/.pgpass`、配对码、设备令牌、客户端钥匙串及其他旧版凭据。

独立加密保管并验证取回能力。无法确认保管范围或吊销状态时，先吊销对应设备。

### 3.4 D 类 临时目录

`LOCAL_HELPER_BLOB_DIR` 下 `tmp/`、`LOCAL_HELPER_PAIR_SOCKET`、旧版 `LOCAL_HELPER_ERRAND_DIR`、日志和外部缓存不随主备份复制。升级前先保护未送达的原件和未收尾的工作，不能把缺失内容当作已归档。

## 4. 一致性和恢复

- 先核对 `erase_files` 等未完成的清理。优先停写后使用静默备份。`LEDGER_LOCK` 协调写入和删除。旧版 `MEMORY_LOCK` 只在历史实现中存在。备份命令不会代替操作者停写，必须自行保证静默期间没有写入或删除，在线模式也须冻结删除。
- 核对加密卷、可用空间、数据库转储、目录归属、每份原件和清单。新库不需要向量扩展。原库有 `vector` 时保留扩展和类型并核对清单的 `extension:vector`。不向新库加载模型。
- 按[演练规范](mac.md#备份与隔离演练)使用独立预期验证授权、版本和重传。缺少多版本记录时，可用保留的手记和同一设备的更正核对历史。只重建基础表索引。`Search-Equivalence Control` 在旧版用于全文检索。保留 `synonyms` 中的 28 条种子记录，包括“酒店”和 `hotel` 的旧关联，现行查询按字面匹配。
- 旧 `Destination Revalidation` 和 `local-helper destination` 命令仅有历史含义。正式恢复期间关闭全部投递、读取及新授权，补齐备份后的删除、撤回、撤权及吊销。演练副本不允许转正。
- 记录 RPO 时按最近成功备份点计算可能损失的时间。RTO-Core 从开始恢复到原件和权限核对完成，RTO-Full 另计设备重新接入、队列核查和全部获准来源复核。未实测的时间填未知。
- 备份目的地默认未配置即停用，历史副本默认不自动清理。频率、容量及保留期由本人决定。不得拿唯一可恢复副本试验。

历史依据为 [#21](https://github.com/shabi640/local-helper/issues/21)、[#22](https://github.com/shabi640/local-helper/issues/22)、[#23](https://github.com/shabi640/local-helper/issues/23)、[#37](https://github.com/shabi640/local-helper/issues/37)。当前验收按 [5.5 设计](5.5.md) 和 [#132](https://github.com/shabi640/local-helper/issues/132) 执行。
