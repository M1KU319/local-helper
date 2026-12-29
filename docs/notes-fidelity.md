# Apple Notes 快照、共享作者与附件边界验证

[5.5 设计](5.5.md) · [Chronicle 基线与对照](chronicle-baseline.md) · [主力浏览器保真度](browser-fidelity.md) · [上传协议](protocol.md) · [ADR 0001](adr/0001-memory-boundary.md) · [ADR 0002](adr/0002-maintenance-cost.md) · [Epic #6](https://github.com/shabi640/local-helper/issues/6) · [Story #40](https://github.com/shabi640/local-helper/issues/40)

本文在 [#38 固定基线](chronicle-baseline.md)（Chronicle `6caefe2734d561217a746235a9d395fad7429a33`；仓库 `origin/main` 基线提交 `b80f220afbf955b696db1355d9252970dbdd44ba`）与 [#39 浏览器保真度](browser-fidelity.md) 经验之上，使用 `#38` 共享的三层对照框架（`compare_three_layers`、`resolve_action_key`、`find_action_key_collisions`、`strip_volatile_extraction_fields`）对 **Apple Notes（`@chronicle.app/apple-notes`）** 执行纯合成隔离验证，覆盖只读快照与 WAL/排他锁、共享作者与未授权通讯录负对照、删除片段与 CRDT 墓碑、锁定笔记与损坏载荷区分、云端未下载附件与真实字节、表结构兼容性及 2,000 条笔记扫描代价。

> **严格合成隔离与明确未验证范围**：本 Story 全程仅使用隔离临时目录中的合成 SQLite 数据库、合成 CRDT Protobuf / `NSKeyedArchiver` 二进制 plist、合成附件文件及隔离假 `HOME` 中的诱饵通讯录库；**未打开、扫描或读取任何真实用户的 Apple Notes、Contacts、iCloud 账号、系统数据库或个人文件**，亦不向 `local_helper/` 引入生产依赖、新运行时或内核改动。以下依赖真实设备与操作系统的项目在本轮**明确标为未验证（Unverified）**：
> - 真实 macOS `~/Library/Group Containers/group.com.apple.notes/NoteStore.sqlite` 上的 TCC / Full Disk Access 授权弹窗与拒权行为；
> - 真实 macOS Contacts TCC 授权弹窗；
> - 真实 iCloud CloudKit 并发同步竞争与 Notes.app 实时 WAL checkpoint 锁竞争；
> - 真实锁定笔记的口令解密（Apple CryptoKit / PBKDF2 / AES-GCM）；
> - 历史各版本真实 macOS 产出的原始 `NoteStore.sqlite` 库文件。

---

## 1. 15 条主合成库三层对照（Raw SQLite → Extractor → Transformer）

合成库构造、独立的 SQLite 读取与三层比对位于 [`evaluation/chronicle/notes_fidelity.py`](../evaluation/chronicle/notes_fidelity.py)，正文解码器位于 [`collectors/apple_notes_format.py`](../collectors/apple_notes_format.py)（与 #52 采集器共用，不含 Chronicle 的代码；合成正文的编码器仍在前一个文件，两者不共用代码），实测脱敏证据保存于 [`evaluation/chronicle/apple_notes_fidelity_6caefe2.json`](../evaluation/chronicle/apple_notes_fidelity_6caefe2.json)（在真实编译的 `6caefe2` 上运行获得，验证环境 Node `v26.14.0`）。

- **独立原库基准**：先无关联直接对 `ZICCLOUDSYNCINGOBJECT WHERE Z_ENT = ICNote` 计数并读取全部 15 条 `Z_PK`，再独立解压并严格校验每条记录的 `ZICNOTEDATA.ZDATA`（要求正向结构证据——非空合法 gzip → Protobuf `document` 字段 2 → `note` 字段 3 → 显式 UTF-8 `text` 字段 2——才可判为有效正文或显式空正文，同时统计存活字符数、CRDT 删除墓碑条数/字符长度、带时间戳与无时间戳片段数）以及全部 7 条 `ICAttachment` 与磁盘实际字节/SHA-256。
- **条数汇总**：
  - 原库 `ICNote` 独立计数 **15 条**；
  - `AppleNotesExtractor`（`notes`）输出 **13 条**（`survey.notes.count = 13`，跳过 **2 条**：`NOTE-MARKED-DELETED`、`NOTE-MISSING-CREATED`；0 重复 ID、0 意外 ID）；
  - `AppleNotesTransformer` 对 `notes` 输出 **26 条 Action**（`transformed_actions_matched = 26`、`transformed_actions_unexpected = 0`、`transformed_actions_total = 26`：13 条 `UpdateAction` + 13 条 `CreateAction`）；
  - `AppleNotesEditsExtractor`（`edits`，默认 `sessionGap = 20` 分钟）仅输出 **9 条存活写作片段**（缩短为 `sessionGap = 0.5` 分钟 / 30 秒时拆分为 **11 条**）。
  - 另：`AppleNotesBaseExtractor` **未实现 `keyOf()`**，也**未声明 `static databases`**（详见第 4 节）。

| 笔记 ID | 合成场景（原库） | Extractor（`notes` / `edits`） | Transformer（`notes`） | 实测信息损失与边界 |
|---|---|---|---|---|
| `NOTE-SHARED-EDITS` | 共享笔记（Owner + Sam + 未接受邀请人）；含 2 处 CRDT 删除墓碑（共 18 字符）；已下载图片（2 代）、云端未下载图片、手绘回退图、标签 `#project` | `notes` 保留当前正文；`edits` 输出 3 段存活片段 | `UpdateAction` + `CreateAction` | 删除的 18 字符**原库仅存墓碑长度，无法还原**；未接受邀请人丢弃；`pinned` 丢失；已下载附件仅路径无字节/哈希；云端未下载图片 `file=null` / 无 `contentPath` |
| `NOTE-PARTNER-SHARED` | Sam 共享文件夹；第 2 个邮箱与电话跨共享汇总；未映射设备 `REPLICA_UNKNOWN_A` 晚于 `ZMODIFICATIONDATE1` 写入；含表格、已下载/未下载标注 PDF | `notes` `lastEdit.at` 采用 CRDT 时间且 `author=null`；`edits` 输出 3 段 | `UpdateAction` + `CreateAction` | `author` 为共享提示汇总而非逐次实证；未映射设备明确留 `null`；非文件表格 `TBL-1` 从 `contains` 丢弃；未下载 PDF 无 `contentPath` |
| `NOTE-ALL-DELETED-SESSION` | 早期写作片段被**整段删除**（仅剩 24 字符 CRDT 墓碑），仅保留后期重写段；含 1 条软删附件 | `notes` 仅见后期正文；`edits` 仅 1 段（**早期片段彻底消失**） | `UpdateAction` + `CreateAction` | **绝不可把消失的历史片段标成已恢复**；软删附件 `ATT-DELETED-SOFT` 被过滤 |
| `NOTE-EMPTY-VALID` | 未锁定、有效 gzip+protobuf 且正文为 `""` 的真实空笔记 | `locked=false, body=""`；`edits` 0 条 | `UpdateAction`（**省略 `body`**，`@asserts=["body","tags","contains","*"]`） | Transformer 中 `""` 为 falsy 导致省略 `body`；未同步局部默认推断 `self` |
| `NOTE-LOCKED` | 密码锁定笔记（`ZISPASSWORDPROTECTED=1`，密文 29 字节） | `locked=true, body=null`；`edits` 0 条 | `UpdateAction`（无 `body`、**丢弃 `locked` 标志**，`@asserts=["contains","*"]`） | **Transformer 完全丢失锁定状态**，与损坏/缺失无法区分 |
| `NOTE-CORRUPT-ZDATA` | 未锁定，但 `ZDATA` 为损坏的非 gzip 字节（24 字节） | `locked=false, body=null`（仅打日志告警，**无错误字段**） | `UpdateAction`（无 `body`，`@asserts=["contains","*"]`） | **读取失败被静默压成 `null`**，Extractor 层与缺失不可区分，Transformer 层与锁定/缺失完全混同 |
| `NOTE-MISSING-DATA` | 未锁定，无对应 `ZICNOTEDATA` 行（`ZDATA IS NULL`） | `locked=false, body=null`（无错误字段） | `UpdateAction`（无 `body`，`@asserts=["contains","*"]`） | 与损坏载荷在 Extractor/Transformer 两层均无法区分 |
| `NOTE-PRE2021-UNDATED` | 2020 年本机未同步笔记（无 `ZSERVERRECORDDATA`、无 `ZREPLICAIDTOUSERIDDICTDATA`、无 `writtenAt`） | `notes` 正文可读；**`edits` 输出 0 条** | `UpdateAction` + `CreateAction` | 无 `writtenAt` 的旧正文在 `edits` 完全不可见；在无 CloudKit 记录与副本映射时仍推断为 `self` |
| `NOTE-TRASH-FOLDER` | 位于「最近删除」文件夹（`ZFOLDERTYPE=1`，`ZMARKEDFORDELETION=0`） | `notes` 保留且 `folder.trash=true`；`edits` 1 条 | `UpdateAction`（**`Collection` 丢弃 `trash` 字段**） | Transformer 层回收站笔记与普通文件夹笔记仅靠文件夹名/ID 区分 |
| `NOTE-MARKED-DELETED` | `ZMARKEDFORDELETION=1`（标记待清理） | **Extractor 跳过** | 0 | `filtered_at_extractor:marked_for_deletion` |
| `NOTE-MISSING-CREATED` | `ZCREATIONDATE3 IS NULL` 的残缺行 | **Extractor 跳过** | 0 | `filtered_at_extractor:null_creation_date` |
| `NOTE-UNMAPPED-COLLISION` | 两台不同的未映射设备（`REPLICA_UNKNOWN_A`、`REPLICA_UNKNOWN_B`）在**同一秒**写入 | `notes` `lastEdit.author=null`；**`edits` 将两台未知设备合并为 1 条 `author=null` 记录**（`replicas` 保留两 UUID） | `edits` `UpdateAction`（`agent` 省略，**丢弃 `replicas` UUID 列表**） | 多台未知设备在 `edits` 中按 `author=null` 折叠；Transformer 丢弃 `replicas` 且 `@key` 中 `agent.sourceId` 为 `null` |
| `NOTE-ZERO-LEN-ZDATA` | 未锁定，但 `ZDATA` 为零长度字节串（`b""`） | `locked=false, body=null`（Node `gunzipSync` 抛错被吞，无错误字段） | `UpdateAction`（无 `body`，`@asserts=["contains","*"]`） | 绝不可算作有效空正文；原库归 `corrupt_decode_error`（`EmptyBlobError`），提取层静默压成 `null`（`corrupt_zdata_emitted_null`） |
| `NOTE-EMPTY-GZIP-ZDATA` | 未锁定，`ZDATA` 为解压后为空的合法 gzip 流（`gzip(b"")`） | **`locked=false, body=""`**（**误报为有效空正文**，无错误字段） | `UpdateAction`（无 `body`，**误声明 `@asserts=["body","tags","contains","*"]`**） | **严重假空正文缺陷**：缺 Protobuf `document`/`note`/`text` 结构，Chronicle `6caefe2` 将不可读载荷静默压成 `""`（`unreadable_structure_coerced_to_empty_string`） |
| `NOTE-UNREADABLE-NO-DOC` | 未锁定，`ZDATA` 为 `gzip(08 00)`（仅含 varint，缺字段 2 `document` / `note` / `text`） | **`locked=false, body=""`**（**误报为有效空正文**，无错误字段） | `UpdateAction`（无 `body`，**误声明 `@asserts=["body","tags","contains","*"]`**） | 同上：`decodeNoteBody()` 对缺失字段回退空数组与 `?? ''`，使缺失文档结构被伪装为已核实空笔记并触发快照清空旧正文断言 |

---

## 2. 五项核心边界区分实测结论

### 2.1 当前正文 vs 存活历史片段 vs 不可恢复的已删文字

1. **当前正文（`notes`）≠ 完整编辑历史**：Apple Notes 在 `ZICNOTEDATA.ZDATA` 中用 gzip 压缩的文本 CRDT 仅存储**当前存活字符**（`note.text`），每个字符附带写入设备副本编号（`replica`），属性段附带 2021 年（iOS 15）之后引入的秒级 `writtenAt`。
2. **已删文字不可还原（CRDT 墓碑无字符）**：在 `NOTE-SHARED-EDITS`（2 处墓碑共 18 字符）和 `NOTE-ALL-DELETED-SESSION`（1 处墓碑共 24 字符）中，独立 Python Protobuf 解码证实 `substrings` 里 `field 4 = 1` 的墓碑仅保留**删除长度与副本号，完全不含被删文字字节**。因此：
   - 无法从 `NoteStore.sqlite` 还原任何已删除的旧文字；
   - 被整段删除的早期写作会话（`NOTE-ALL-DELETED-SESSION`）在 `notes` 和 `edits` 中均完全消失；
   - `AppleNotesEditsExtractor` 产出的 `Changeset` 只是**当前存活文字按 `writtenAt` 与 `author` 切分出的残留片段**，且 2021 年前无 `writtenAt` 的文本（`NOTE-PRE2021-UNDATED`）产出 0 条 `edits`；
   - 任何归档设计都**不得把残留片段或当前快照标成“完整历史编辑过程”或“已恢复旧文字”**。历史版本的唯一可靠来源是采集器在变更发生前已按时间归档入总账的先前快照（对应 [5.5 设计](5.5.md) 与 [上传协议](protocol.md)）。
3. **回收站与软删分离**：`ZFOLDERTYPE=1`（最近删除）仍被读取但 Transformer 丢弃 `folder.trash`；`ZMARKEDFORDELETION=1` 被 Extractor 静默过滤。上游笔记进入回收站或被删均属于上游状态变化，不得自动触发 Local Helper 主动擦除。

### 2.2 显式空正文 vs 锁定 vs 缺失 vs 损坏 vs 结构不可读（Empty vs Failure）

独立原库解码器（`decode_raw_note_zdata_independently`）要求**正向结构证据**（非空合法 gzip 流 → Protobuf 字段 2 `document` → 字段 3 `note` → 显式存在的 UTF-8 字段 2 `text`）才可将 `""` 判定为已核实空正文（`empty_body`）；零长度字节串、非 gzip 载荷、解压为空的 gzip 流，以及缺失 `document` / `note` / `text` 字段的 Protobuf 一律判为 `corrupt_decode_error` 或 `unreadable_structure`，且损失标签严格依据 Extractor **实际吐出的值**（`emitted_null` vs `coerced_to_empty_string`）记录。

实测 7 条对照笔记在三层的精确表现：

| 笔记 ID | 独立原库状态（`body_state`） | Extractor `locked` | Extractor `body` | Extractor 有错误字段？ | Transformer `body` / `locked` | Transformer `@asserts` | 实际损失分类 |
|---|---|---:|---|---:|---|---|---|
| `NOTE-EMPTY-VALID` | `empty_body`（61B，含显式 `document→note→text=""`） | `false` | `""` | 否 | 无 / 无 | `["body","tags","contains","*"]` | `empty_body_omitted_at_transformer`（无解码失败） |
| `NOTE-LOCKED` | `locked_encrypted`（29B 密文） | `true` | `null` | 否 | 无 / **丢弃** | `["contains","*"]` | `password_protected_emitted_null` + `field_dropped_at_transformer:locked` |
| `NOTE-MISSING-DATA` | `missing_notedata`（无 `ZICNOTEDATA` 行） | `false` | `null` | 否 | 无 / 无 | `["contains","*"]` | `missing_notedata_row_emitted_null` |
| `NOTE-CORRUPT-ZDATA` | `corrupt_decode_error`（24B 非 gzip，`BadGzipFile`） | `false` | `null` | **否（静默吞错）** | 无 / 无 | `["contains","*"]` | `corrupt_zdata_emitted_null` |
| `NOTE-ZERO-LEN-ZDATA` | `corrupt_decode_error`（0B，`EmptyBlobError`） | `false` | `null` | **否（静默吞错）** | 无 / 无 | `["contains","*"]` | `corrupt_zdata_emitted_null` |
| `NOTE-EMPTY-GZIP-ZDATA` | `unreadable_structure`（20B `gzip(b"")`，`EmptyGzipPayload`） | `false` | **`""`（假空正文）** | **否** | 无 / 无 | **`["body","tags","contains","*"]`** | `unreadable_structure_coerced_to_empty_string` + `unreadable_blob_asserted_as_empty_body_at_transformer` |
| `NOTE-UNREADABLE-NO-DOC` | `unreadable_structure`（22B `gzip(08 00)`，`MissingDocumentMessage`） | `false` | **`""`（假空正文）** | **否** | 无 / 无 | **`["body","tags","contains","*"]`** | `unreadable_structure_coerced_to_empty_string` + `unreadable_blob_asserted_as_empty_body_at_transformer` |

**关键结论**：
- `AppleNotesExtractor`（`6caefe2`）不仅把非 gzip / 零长度 `ZDATA` 静默吞错返回 `body: null`（与 `missing_notedata` 无法区分），还会因 `noteBody.ts` 对缺失 `document`/`note`/`text` 字段回退 `?? ''` 而将 **`gzip(b"")`、`gzip(08 00)`、缺 `note` 或缺 `text` 字段的不可读结构误报为 `body: ""`**；
- 更严重的是，由于 `AppleNotesTransformer` 依据 `note.body === null` 决定 `@asserts`，这些被误报为 `""` 的不可读载荷会在 Transformer 侧发出 **`@asserts: ["body", "tags", "contains", "*"]`**（在快照语义中错误宣告“该笔记正文已清空”），而真正的 `locked`、`corrupt`、`missing` 三者在 Transformer 侧又完全不可区分；
- Local Helper 采集器必须校验完整正向结构（`gzip` → `document` → `note` → 显式 `text` 字段），显式输出结构化状态枚举 `body_state ∈ {"readable", "empty", "locked_unreadable", "missing_notedata", "corrupt_decode_error", "unreadable_structure"}` 与 `decode_error` 详情，严禁把失败、缺结构或锁定记成空正文或成功。

### 2.3 附件路径 vs 真实字节 vs 云端未下载附件

7 条合成附件三层实测对照：

| 附件 ID | UTI | 原库状态与磁盘字节 / SHA-256 | Extractor `file` | Transformer `contains` | 实测缺口 |
|---|---|---|---|---|---|
| `IMG-DOWNLOADED` | `public.jpeg` | 已下载（`GEN-2` 胜出 `GEN-1`），**12 B**，SHA-256 `5b045dc3…` | `<fixture_primary>/.../GEN-2/diagram.jpeg` | `ImageObject` + `contentPath` | **仅返回路径字符串，不读字节、不报大小与 SHA-256** |
| `IMG-CLOUD-MISSING` | `public.jpeg` | **云端未下载占位**（库有 `MEDIA-CLOUD-MISSING/GEN-1/cloud-only.jpeg`，磁盘无文件） | `null` | `ImageObject`（`contentPath=null`） | 无显式 `undownloaded` 状态，无法区分未下载与缺字段 |
| `DRAW-RENDERED` | `com.apple.paper` | 已下载渲染图 `FallbackImage.png`，**17 B**，SHA-256 `5f67831f…` | `<fixture_primary>/.../FallbackImage.png` | `ImageObject` + `contentPath` | 仅为 Notes 预渲染位图路径，非原始矢量笔画，且无字节/哈希 |
| `PDF-MARKUP` | `com.apple.paper.doc.pdf` | 已下载渲染 PDF `FallbackPDF.pdf`，**30 B**，SHA-256 `d68b97eb…` | `<fixture_primary>/.../FallbackPDF.pdf` | `DocumentObject` + `contentPath` | 仅路径无字节/哈希 |
| `PDF-CLOUD-MISSING` | `com.apple.paper.doc.pdf` | **云端未下载回退 PDF**（磁盘无文件） | `null` | `DocumentObject`（`contentPath=null`） | 同上，无显式未下载标记 |
| `TBL-1` | `com.apple.notes.table` | 非文件表格附件（无磁盘路径） | 保留在 `attachments`，`file=null` | **从 `contains` 丢弃**（仅正文 `[table]`） | 表格结构内容未提取 |
| `ATT-DELETED-SOFT` | `public.png` | `ZMARKEDFORDELETION=1` | **跳过** | 跳过 | 按软删过滤 |

**结论**：Chronicle 的 `contentPath` 只是本机瞬时文件路径（一旦 iCloud 清理本地缓存或换机即失效），**不能替代内容寻址字节入库**。Local Helper 采集器须区分：
- `local_bytes_archived`（实际读取并按 `blobs/` SHA-256 上传原件字节）；
- `undownloaded_cloud_placeholder`（记录期望路径/元数据与缺失状态，绝不标为已归档字节，后续下载后可补传）；
- `rendered_fallback_only`（手绘/标注文档须注明是渲染回退件而非原始可编辑笔画）；
- `non_file_inline_object`（表格/链接预览，不冒充文件附件）。

### 2.4 共享作者提示 vs 可核实身份与显式未知

1. **共享参与者仅是“上次同步时的提示”**：`ZSERVERSHAREDATA` 保存的姓名、邮箱、电话来自各共享邀请快照，且 `AppleNotesBaseExtractor.people()` 会跨整库所有共享按 CloudKit 用户 ID 汇总邮箱/电话（如 `NOTE-PARTNER-SHARED` 将 `sam.personal@example.test`、`sam.work@example.test` 与 `+14155550199` 合并至 `_synth_sam`）。尚未接受的邀请人（`pending.invite@example.test`）因无 CloudKit `RecordName` 被直接丢弃。
2. **本机未同步笔记被无凭据推断为 `self`**：`NOTE-PRE2021-UNDATED` 无 `ZSERVERRECORDDATA` 且无 `ZREPLICAIDTOUSERIDDICTDATA`，`AppleNotesExtractor` 仍将 `creator` 与 `lastEdit.author` 设为 `self: true`（`_synth_you`）。这只是默认推断而非加密签名的作者证明。
3. **未映射设备与未知身份**：
   - `NOTE-PARTNER-SHARED` 中 `REPLICA_UNKNOWN_A` 不在副本映射表中，`lastEdit.author` 明确保留为 `null`；
   - `NOTE-UNMAPPED-COLLISION` 中两台不同的未映射设备（`REPLICA_UNKNOWN_A`、`REPLICA_UNKNOWN_B`）在同一秒写入，`writingSessions()` 因两者均映射为 `null` 而**合并成同一条 `Edit`**，`AppleNotesTransformer` 进一步**丢弃 `replicas` UUID 列表**，使两台未知设备的区分信息在转换层彻底消失；
   - `schema_corrupt_meta` 实测证实 `ZREPLICAIDTOUSERIDDICTDATA` 损坏时静默回退为 `lastEdit.author = null`（无错误标记）。
4. **工程约束**：归档层必须把 `author_source`（`cloudkit_creator_hint` / `replica_map_hint` / `inferred_local_self` / `unknown_unmapped_replica` / `parse_error_unknown`）与 `replica_uuids` 一并保存，**绝不把共享提示或本机推断冒充为经核实的作者身份**。
5. **创建者提示的类型要对得上**（[`record_creator`](../collectors/apple_notes_format.py)，#52）：归档要以 `bplist00` 开头，别的签名即使后面完整可读也记 `parse_error_unknown`；归档写了 `RecordType`，就必须是 `Note`；创建者对象写了类，就必须是 `CKRecordID`。写成别的（例如 `Folder`、`cloudkit.share`、`NSPersonNameComponents`），即使里面的 `RecordName` 可用，也记 `parse_error_unknown`，不当成创建者。正文和副本映射照常保存，修好后补上。没写类型不算矛盾。这两个名称只在合成样本上核对过；真实库里的笔记若还有别的 `RecordType`，创建者会显示为读不出，不会认错人。

---

## 3. 未授权通讯录访问的离线负对照实测

源码核查发现：`@chronicle.app/apple-notes` 的 **`AppleNotesTransformer.ts:143`** 默认调用 `@chronicle.app/apple` 的 `lookupContact()`（读取 `$HOME/Library/Application Support/AddressBook/**/AddressBook-v22.abcddb`），且 **`AppleNotesTransformer.ts:57`** 默认调用 `buildICloudPersonSchema()`（读取 `MobileMeAccounts.plist`、`/usr/bin/defaults` 与 `Accounts4.sqlite`）。

为在不触碰任何真实用户目录与系统守护进程的前提下离线实证该行为，我们在隔离临时目录构造合成假 `HOME`（内含诱饵 `AddressBook-v22.abcddb`，仅存一条合成记录 `DECOY-CONTACT-999` / `Sam DecoyCard` / `+1 415-555-9999` 匹配 `sam.personal@example.test`），并在子进程强制校验 `os.homedir() === fakeHome` 且固定 `account: null`（避免触发 macOS `/usr/bin/defaults`）运行三组对照：

| 对照模式 | `homedir` 隔离校验 | 是否读取诱饵通讯录 | 实测结果 |
|---|---:|---:|---|
| 1. 仅 `AppleNotesExtractor` + `AppleNotesEditsExtractor` | `true` | **否** | 输出中零 `DECOY-CONTACT-999`、零 `+14155559999`，证实提取层本身不访问通讯录 |
| 2. 默认 `AppleNotesTransformer({ account: null })`（未禁用 `lookupContact`） | `true` | **是（静默越界读取）** | **自动打开诱饵 `AddressBook-v22.abcddb`**，向输出注入 4 处 `source: "apple-contacts"`（`DECOY-CONTACT-999`、`Sam DecoyCard`）与诱饵号码 `+14155559999` |
| 3. **无通讯录授权负对照**：`AppleNotesTransformer({ account: null, lookupContact: spyNull })` | `true` | **否（零泄露）** | 输出零 `apple-contacts` 节点、零诱饵数据，但探针记录到转换器**仍尝试查询了 3 个共享句柄**（`+14155550199`、`sam.personal@example.test`、`sam.work@example.test`） |

**强制边界结论（对照 Issue #40 验收标准 & ADR 0001）**：
- 未经用户显式授权通讯录权限时，**严禁调用默认 `AppleNotesTransformer`**（也严禁把 Notes 采集权限静默扩大为 Contacts 或 iCloud Account 读取权限）；
- 若仅做离线对照研究须同时显式传 `account: null` 与拒查 `lookupContact: () => null`；生产采集器应**独立实现，零通讯录依赖、零 `MobileMeAccounts.plist`/`Accounts4.sqlite` 读取**。

---

## 4. 只读快照、WAL/排他锁、结构兼容性与扫描代价实测

### 4.1 只读快照、WAL 与排他锁

| 实测项 | 预期笔记 ID | 实测结果 | 工程发现 |
|---|---|---|---|
| `AppleNotesExtractor.databases` 静态声明 | — | **`false`** | **未声明 `static databases`**，因此 `SqliteExtractor.setup()` **既不调用 `snapshot()` 复制副本，也不运行 `assertDatabaseSchema()` 预检**，而是直接只读打开源 `NoteStore.sqlite` |
| 仅复制主库（不带 `-wal`）对照 | `[UNCHECKPOINTED, CHECKPOINTED]` | **`[CHECKPOINTED]`** | 仅拷主库会**静默丢失**未 checkpoint 的 WAL 笔记（`main_file_only_missed_wal = true`） |
| 开放 WAL 写入器时直接运行 `AppleNotesExtractor` | `[CHECKPOINTED, UNCHECKPOINTED]` | `[CHECKPOINTED, UNCHECKPOINTED]` | 普通 WAL 读并发下可见 WAL 行且源目录文件列表未改（`source_dir_unchanged_after_direct = true`） |
| 写入器持有 `PRAGMA locking_mode=EXCLUSIVE` 时直接运行 `AppleNotesExtractor` | `[CHECKPOINTED, UNCHECKPOINTED]` | **报错 `"database is locked"`** | 因未先做快照拷贝，遇到排他锁直接失败 |
| 排他锁下使用 `snapshot()`（同拷主库 + `-wal`）再读取 | `[CHECKPOINTED, UNCHECKPOINTED]` | **`[CHECKPOINTED, UNCHECKPOINTED]`** | 先同拷 `NoteStore.sqlite` + `-wal`（必要时含 `-shm` 忽略/重建于临时目录）可在排他锁下无损读取且零改动源目录 |

**#41 和 #52 共用的副本只读什么**（[`collectors/sqlite_snapshot.py`](../collectors/sqlite_snapshot.py)）：只有一个名字的普通文件，连同它旁边的 `-wal` 或 `-journal`。符号链接、硬链接和不是普通文件的，复制以前就拒绝，按整库读不了处理，原因和限制见[读不准的怎么办](chronicle-adapter.md#2-读不准的怎么办)。

### 4.2 结构变化（Schema Drift）与损坏元数据兼容实测

| 场景 | `setup()` 是否通过（无预检） | `extract()` 行为 |
|---|---:|---|
| `legacy_column_suffix_drift`（旧 macOS 后缀 `ZCREATIONDATE1` / `ZACCOUNT4`） | **`true`（未预检拦截）** | 中途抛原始 SQLite 异常 `no such column: n.ZCREATIONDATE3` |
| `missing_icnote_entity`（`Z_PRIMARYKEY` 缺 `ICNote`） | **`true`** | 中途抛 `This Notes database has no ICNote entity` |
| `corrupt_metadata_blobs`（截断 `ZREPLICAIDTOUSERIDDICTDATA`、坏 `ZSERVERSHAREDATA`、溢出 `writtenAt = 2**60`） | `true` | 不抛错、返回 1 条正文，但静默将 `lastEdit.author` 置 `null`、丢弃溢出时间且**无结构化异常字段** |

**兼容性结论**：Apple Notes 的 Core Data 列后缀（`ZTITLE1`、`ZCREATIONDATE3`、`ZMODIFICATIONDATE1`、`ZACCOUNT7`、`ZGENERATION1`）会随 macOS 大版本递增。生产采集器必须在打开快照后先查 `PRAGMA table_info(ZICCLOUDSYNCINGOBJECT)` 与 `Z_PRIMARYKEY` 做**显式结构校验与清晰版本拒绝**，不得把坏结构留到查询中途炸裂，也不得静默吞掉 `ZDATA` / 副本映射解码错误。

**#41 和 #52 共用的读取器实际检查什么**（[`collectors/apple_notes.py`](../collectors/apple_notes.py)）：需要的列都在；`Z_PRIMARYKEY` 给要读的每种行一个自己的编号；`ZICCLOUDSYNCINGOBJECT` 的每一行有自己的整数 `Z_PK`；指向别的行或行类型的列（`Z_ENT`、`ZACCOUNT7`、`ZFOLDER`、`ZNOTE`、`ZACCOUNT1`、`ZMEDIA`，以及 `ZICNOTEDATA.ZNOTE`）声明为整数。有一项不满足就整库不读，书签里除了 `down` 什么都不动，不转换也不猜。`Z_PK` 看的是每一行的值，不看有没有声明主键：没有声明、但编号各不相同的表照常读。真实库的列声明没有核实。

### 4.3 时间窗边界（半开 `[since, until)`）与 `survey()` 限制

在 5 条边界合成库（`since = 2025-04-01T12:01:40.000Z`，`until = 2025-04-01T12:03:20.000Z`）上实测：
- 返回 **`[B4, B3, B2, B1]`**（共 4 条）：
  - `B1`（精确等于 `since`）被**包含**，`B5`（精确等于 `until`）被**排除**——为**左闭右开 `[since, until)`**（与 Chrome 的严格 `(since, until)` 语义相反，跨来源切忌混用默认边界假设）；
  - `B2` 保留了 Core Data 浮点亚秒精度（`12:01:40.500Z`），而 CRDT `writtenAt` 仅整秒；
  - `B3` 的 `ZMODIFICATIONDATE1` 早于 `since`，但 CRDT `writtenAt` 落在窗内而被纳入——证实单凭 `ZMODIFICATIONDATE1` 无法保证捕获所有晚到同步文本；
  - `survey()` 不带 `since`/`until` 返回完整月度统计，**只要传入 `since` 或 `until` 即返回 `null`**。

### 4.4 扫描代价实测（2,000 条、365 天合成 `NoteStore.sqlite`）

由于 `AppleNotesExtractor.extract()` 为了计算 `max(modified, newest_writtenAt)` 会执行 `this.noteRows(null)` 并在 JS 中**逐条解压与解析全部笔记的 gzip+protobuf `ZDATA`**，本机（APFS，Node `v26.14.0`，合成库 `573 KB`）实测结果如下（单次合成基准，随真实库大小与笔记长度变化）：

| 模式 | 返回条数 | `setup` | `extract` | 总耗时 | 相对 1 天元数据 SQL 扫描 |
|---|---:|---:|---:|---:|---:|
| `AppleNotesExtractor` 全量（`limit: 0`） | 2,000 | 0.05 ms | 38.01 ms | **38.13 ms** | 191× |
| `AppleNotesExtractor` 近 1 天增量（`since`） | **6** | 0.17 ms | 30.73 ms | **30.94 ms** | **155×** |
| `AppleNotesExtractor` 小限量（`limit: 10`） | **10** | 0.17 ms | 25.94 ms | **26.15 ms** | 131× |
| `AppleNotesEditsExtractor` 全量（`limit: 0`） | 2,000 | 0.17 ms | 33.65 ms | **33.94 ms** | 170× |
| `AppleNotesEditsExtractor` 近 1 天增量（`since`） | **6** | 0.25 ms | 28.31 ms | **28.63 ms** | 143× |
| 独立 SQLite 仅查近 1 天 `ZMODIFICATIONDATE1` 元数据（不解压未变正文） | 6 | — | — | **0.20 ms** | 1× |

**扫描代价结论**：
- Chronicle `6caefe2` 的 `--since` 与 `--limit` **几乎不节省解码开销**（仅取 6 条近 1 天笔记仍耗时全量的 ~81%，随总笔记数与正文体积线性 `O(N)` 增长）；
- 生产采集器应对每条笔记记录轻量指纹（`ZMODIFICATIONDATE1` + `length(ZDATA)` + `sha256(ZDATA)` 或 `ZDATA` 摘要对比，并配合周期性全量核对捕捉仅改附件或云端迟到同步），只对内容真正变化的笔记执行 CRDT 解析与新版本上传，把常规增量扫描成本压低 1–2 个数量级。

---

## 5. 适配建议（直接复用 vs 补采 vs 独立实现，对接 `docs/protocol.md` 与 `#41`）

对照 [ADR 0001](adr/0001-memory-boundary.md)、[ADR 0002](adr/0002-maintenance-cost.md) 与 [上传协议](protocol.md)，对 `@chronicle.app/apple-notes`（`6caefe2`）给出明确结论：

1. **严禁复用 `AppleNotesTransformer`**：
   - 默认静默读取宿主通讯录（`AddressBook-v22.abcddb`）与 iCloud 账号（`MobileMeAccounts.plist` / `/usr/bin/defaults` / `Accounts4.sqlite`），违反最小权限与不授权不查联系人约束；
   - 丢弃 `locked`、`pinned`、`folder.trash`、`replicas`、`attachments[].uti`、`attachments[].created` 及错误原因；
   - 把空正文（`""`）、锁定、损坏与缺失全部折叠为无 `body`，且附件仅输出本机 `contentPath` 而非字节/指纹。
2. **不原样黑盒复用 `AppleNotesExtractor`**：
   - 存在 6 处实测缺口：(a) 未声明 `static databases`，不先做只读 WAL 快照且排他锁直接报错；(b) 无结构预检，旧 macOS 列后缀变化中途炸裂；(c) 损坏 `ZDATA` 与缺失 `ZICNOTEDATA` 均静默压成 `null` 无错误字段；(d) 附件只吐本机路径、不区分云端未下载占位与字节归档；(e) 无 `ZSERVERRECORDDATA`/`ZREPLICAIDTOUSERIDDICTDATA` 时将作者静默推断为 `self`，且两台未知设备在 `edits` 中折叠；(f) 每次增量扫描均全库解压所有 CRDT 正文（且引入 Node.js 运行时依赖）。
3. **推荐路线（复用已核实的数据格式知识 + 独立薄 Python 只读采集器，留待 `#41` 验证）**：
   - **借鉴其已验证的解析规则**：`Z_PRIMARYKEY` 实体编号发现、gzip + Protobuf CRDT 文本/属性段/墓碑长度解析、副本映射字典解析、`NSKeyedArchiver` CloudKit `CreatorUserRecordID` / `CKShareParticipant` 解析，以及 `Accounts/<account>/{Media,FallbackImages,FallbackPDFs}/<id>/<gen>/` 路径解析规则；
   - **独立 Python 实现（零 Node.js 依赖、零 Contacts / iCloud 外部读取）**：
     - **先快照后读取**：将 `NoteStore.sqlite` 与 `-wal` 同拷至临时隔离目录以 `?mode=ro` 打开，源目录零写入；
     - **结构预检与显式失败**：先查 `Z_PRIMARYKEY` 与 `PRAGMA table_info`，不兼容列后缀立即明确拒收；
     - **显式状态枚举**：每条笔记带 `body_state`（`readable` / `empty` / `locked_unreadable` / `missing_notedata` / `decode_error`）、`decode_error`、`deleted_tombstone_count`、`deleted_tombstone_chars`（明确标注已删字符不可恢复）、`folder_trash`、`marked_for_deletion`；
     - **诚实作者归因**：保存 `author_attribution_source`（共享提示 / 副本映射 / 未验证本机推断 / `unknown`）与 `replica_uuids`，**完全不读通讯录与系统账号库**；
     - **附件字节与状态分离**：本地存在则读取真实字节并按 `docs/protocol.md` 上传内容寻址 `blobs/`（记录 `sha256`、`byte_size`、`kind: original|rendered_fallback`）；磁盘缺失则显式记为 `undownloaded_cloud_placeholder` 待后续下载补采，绝不冒充已存档；
     - **稳定身份与增量成本控制**：`source = "mac:apple-notes:<account_id>"`，`ext_id = "<note_uuid>"`；正文变更按 `ZDATA` 指纹与时间水位驱动增量，周期核对附件下载状态与 `ZMODIFICATIONDATE1` 漂移，同时保留已归档历史版本（上游删除或进回收站不触发本地主动擦除）。

---

## 6. 可复现命令与未覆盖项

### 6.1 可复现命令

```bash
# 1. 纯离线验证（未设置 CHRONICLE_DIR 时实时用例显式报 SKIPPED）
env -u CHRONICLE_DIR PYTHONPATH=. .venv/bin/python -m pytest --noconftest -v tests/test_notes_fidelity.py

# 2. 连接已构建的 Chronicle 6caefe2 检出实时复现全部 #40 用例（含隔离假 HOME 通讯录负对照与 WAL 排他锁）
CHRONICLE_DIR=/path/to/chronicle-6caefe2 PYTHONPATH=. \
  .venv/bin/python -m pytest --noconftest -v tests/test_notes_fidelity.py

# 3. 单独生成/复现完整脱敏证据（含 2,000 条规模基准）
PYTHONPATH=. .venv/bin/python -m evaluation.chronicle.notes_fidelity \
  --chronicle-dir /path/to/chronicle-6caefe2

# 4. 联动复跑受影响的共享基线（#38、#39、#21）与仓库边界检查
CHRONICLE_DIR=/path/to/chronicle-6caefe2 PYTHONPATH=. \
  .venv/bin/python -m pytest --noconftest -v \
  tests/test_chronicle_baseline.py tests/test_browser_fidelity.py \
  tests/test_notes_fidelity.py tests/test_backup_inventory_doc.py
.venv/bin/python scripts/check_boundaries.py --review --guards
```

### 6.2 明确未覆盖项（须真机/后续 Story 验证）

- 真实 macOS 用户设备上的 Full Disk Access / Contacts TCC 权限提示与拒权体验；
- 真实 iCloud 多端并发同步下的 `NoteStore.sqlite` WAL 竞争与附件按需下载触发时机；
- 真实旧版 macOS（如 Monterey/Ventura/Sonoma/Sequoia）历代 `NoteStore.sqlite` 真实列后缀与自定义附件类型（如嵌入录音转写、数学笔记、智能文件夹）；
- 真实密码锁定笔记的口令解密（本地采集原则上不索取用户笔记口令，锁定笔记默认仅记录元数据与 `locked_unreadable` 状态）；
- 最小适配器向 Local Helper 总账的正式交付与端到端回执演练：归 [#41](https://github.com/shabi640/local-helper/issues/41)。
