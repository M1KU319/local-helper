# 最小离线适配器验证（Chrome 与 Apple Notes）

[采集契约](collector-contract.md) · [Chronicle 基线](chronicle-baseline.md) · [浏览器保真度](browser-fidelity.md) · [Apple Notes 保真度](notes-fidelity.md) · [Epic #6](https://github.com/shabi640/local-helper/issues/6) · [Story #41](https://github.com/shabi640/local-helper/issues/41)

[`evaluation/chronicle/adapter.py`](../evaluation/chronicle/adapter.py) 用 #38–#40 核实过的格式知识，把合成的 Chrome `History` 和 Apple Notes 库按 [#26 契约](collector-contract.md) 交给现有的 `local_helper.client`。读什么、身份、时间、删除的含义写在文件开头的声明里。它是演示，不是正式采集器：没有读过真实数据，不改内核、协议、客户端和表结构。

和正式采集器共用的部分在 `collectors/`（[#52](https://github.com/shabi640/local-helper/issues/52)），这里只引用：数据库副本 [`sqlite_snapshot.py`](../collectors/sqlite_snapshot.py)，逐条核对和分批送 [`delivery.py`](../collectors/delivery.py)，笔记的读取和比较 [`apple_notes.py`](../collectors/apple_notes.py)，正文解码 [`apple_notes_format.py`](../collectors/apple_notes_format.py)。只留在演示里的是 Chrome（等 #49）、Notes 附件的字节（等 #53）和不带条件的书签。那两项做完，这个文件就可以删。

## 1. 固定版本

| 项目 | 值 |
|---|---|
| Chronicle | `6caefe2734d561217a746235a9d395fad7429a33`，MIT，需要 Node.js `>=22.16.0`。只用来对照，适配器不依赖它 |
| 采集契约 | #102，`f9131e82` |
| 对照与正文解码 | #113、#115，`daaa17c7`：动作归属、按编码类型读取正文，解码原样移到 `collectors/apple_notes_format.py` |
| 客户端与授权 | #107，`46d36d9a`：`saved_bookmark`、按来源上传文件 |

## 2. 读不准的怎么办

| 情况 | 处理 |
|---|---|
| 文字没法原样存进总账：网址、标题、文件夹和附件的信息里有 NUL 或不是 UTF-8，或解开的正文里有 NUL | 只有这一条进 `stuck`，不清理后再发，总账已有的版本不动；修好后补上。空的文字是正常内容 |
| Chrome 一行的类型不对 | 这一行进 `stuck`，其余照常；修好后原样补上 |
| Chrome 最后一行没被收下（例如时间超出范围） | 书签照常走过它。认库只看最后一条收下的访问（`accepted_id`）的时间：没收下的行改好了不算换库，收下的变了仍然停住 |
| 没有 `visit_source` 表，或列变了 | 来源记 `unknown`，`schema_gaps` 写明缺哪一样。表在、没有这一行，才是 `local` |
| 编号之间缺行 | 首次运行以前就没有的不算。以后的，等读到编号更大的行才计入 `lost`，同时计入 `lost.unproven`：可能清掉了，也可能从没用过，是上限，不是已证实的丢失 |
| 正文读不出（损坏、字段的编码类型不对、有数超过 64 位）或缺行 | 总账已有正文：不发，保留现有版本，进 `stuck`。从没收到过：发一条写明 `body_state` 的记录，仍留在 `stuck`。确认为空的正文是正常的新版本 |
| 正文不是 BLOB（字节相同的 TEXT 也不算）、时间的类型不对，时间不是有限数或不在公元 2–9998 年，正文里的计数达到 2^63，附件标识为空、空白、含 NUL 或在同一条笔记里重复，笔记的锁定、置顶标记或笔记、附件的删除标记不是空、0、1 | 只有这条笔记进 `stuck`，从没收到过也不发；总账已有的版本不动，修好后补上 |
| 一条笔记有两份正文 | 分不清是哪一份，不发，进 `stuck` |
| 附件不属于指定账号，或归属查不到 | 整条笔记进 `stuck`，不打开它的任何附件 |
| 归档过的附件改指另一条笔记 | 附件和那条笔记属于同一个已知账号，才算移走，原笔记发新版本。两边账号对不上，或有一边为空、查不到，原笔记保留现有版本并进 `stuck`，只写自己附件的标识，账号关系修好后补上。那条笔记不存在时也一样；附件的行已删掉或标为删除（只认 1），算正常移除。别的笔记里可以有同一个标识：笔记自己还有这个标识的行，就只看自己那行，别处对不上的同名行不影响它 |
| 附件路径含 `..`、`/`，或任何一级是符号链接 | 整条笔记进 `stuck`。逐级打开，每一级都不跟随链接，账号文件夹以外的内容不会被读到 |
| 这个账号的笔记（送过，或进过 `stuck`）后来账号对不上或为空 | 进 `stuck`，不当成删除。完整列表里哪一行都没有它，才发 `gone` |
| 从没属于过这个账号、账号又为空或查不到的笔记 | 不发，书签里不写它的标识，也不写有这样的行。只在本机日志里记条数。其余照常 |
| 没有账号、标识也不可用的行 | 它可能是任何一条缺了的笔记：这次缺的进 `stuck`，不发 `gone`。其余照常 |
| 没有账号的行和这个账号的笔记标识相同 | 只有这条笔记进 `stuck` |
| 这个账号里的标识不可用或重复、账号不唯一、库代次或配置对不上 | 整个停住，写 `down`，书签位置不动，等 [#27](https://github.com/shabi640/local-helper/issues/27) 的身份决定。不建议换来源名，那会断开删除历史 |

附件状态：`local_bytes_archived`、`rendered_fallback_archived`（只有渲染图，不是原件）、`local_file_missing`（库里有路径，本机没有文件，不推断是否在云端）、`reference_missing`（缺媒体引用，保留原始字段）、`non_file_inline_object`、`marked_for_deletion`。

## 3. 与 Chronicle 的差别

| 合成样本 | Chronicle `6caefe2` | 适配器 |
|---|---|---|
| Chrome 19 条访问 | 输出 11 条，1 组主键碰撞，微秒截断，丢 `visit_source` 和时长 | 19 条，编号各不相同，原始字段逐项等于读取时的原库 |
| Notes 15 条笔记 | 输出 13 条；2 条读不出的正文变成空字符串 | 15 条；其中 5 条正文读不出，写明原因并留在 `stuck` |
| Notes 附件 | 只给路径 | 本机有的 3 个文件存下字节和指纹 |

适配器也有损失：共享参与者、创建者、设备与用户的对应只记有没有，不解析（里面有他人的邮箱和电话）；`urls.title` 只是当前标题；已删除的文字原库就没有；锁定笔记不解密。

## 4. 替换成本

| | 包裹 Chronicle | 独立适配器 |
|---|---|---|
| 依赖 | Node.js、npm 依赖和跨语言子进程 | 标准库和现有客户端 |
| 要补的 | 上表各项要改写提取和转换两层，还要拦住通讯录与 iCloud 账号读取 | 约 310 行的 `adapter.py` 加 `collectors/` 里共用的部分，两个来源可以分别删掉 |
| 上游变化 | 跟版本、许可和补丁冲突 | 跟 Chromium 与 Notes 的表结构；必需的列变了会停住 |

结论：不包裹 Chronicle，保留它作对照。#49–#51 可以参考这里的读取规则，不直接上线这个文件。

## 5. 验证

| 组 | 需要 | 命令 |
|---|---|---|
| 离线 | 项目依赖 | `PYTHONPATH=. python -m pytest --noconftest tests/test_chronicle_adapter.py` |
| 真实服务 | `LOCAL_HELPER_TEST_DSN` 指向测试库 | `PYTHONPATH=. python -m pytest tests/test_chronicle_adapter.py -k service` |
| 固定版本对照 | `CHRONICLE_DIR` 指向构建好的 `6caefe2` | `PYTHONPATH=. python -m pytest --noconftest tests/test_chronicle_adapter.py -k pinned` |

离线组的替身只检查格式（用服务自己的解析函数）并记下收到的内容。版本、重复、授权、文件和删除由真实服务那一组验证。缺条件的组显示为跳过，不算通过。

## 6. 限制

- Chrome 只读书签以后的新编号和 `stuck` 里的行，收下的行不再读，下面两种情况都不会自动补上：
  - 收下以后才写入或改动的 `visit_duration`、来源等字段看不到，总账里一直是读取时的值。
  - 两次运行之间新增又删掉的末尾行，要等以后读到编号更大的行，才作为空缺计入 `lost.unproven`；一直没有更大的编号就一直看不到。空缺也不能证明那里有过访问。库没有用 `AUTOINCREMENT` 时，删掉的末尾编号还可能直接给了新行，连空缺都没有。
- 从没属于过指定账号的无主笔记只在本机日志里有条数，`/v1/status` 看不到。它若本来属于这个账号，要等账号关系恢复才会送。
- 附件的字节归档过以后，文件不在本机、引用断了或账号对不上，这条笔记的新文字也会等到修好才发，这段时间在 `stuck` 里。
- 书签只记归档过字节的附件。从没归档过的（例如 `local_file_missing`、表格）断了引用或账号对不上时，笔记的新版本里就没有它，不会进 `stuck`；总账的旧版本仍有它的元数据。
- 合成表结构里，文件夹和媒体的行没有自己的账号列。它们的名称、标识等元数据沿选中的笔记或附件的引用读取，不单独核对账号。附件的字节另有限制：只打开 `Accounts/<account_id>` 以内的文件。真实库里的账号关系没有核实。
- 归档过的附件标识丢了，同时又不再指向原笔记，和这一行已删掉分不清：原笔记会发一个没有它的新版本。
- 单个附件超过服务的大小上限，整条笔记进 `stuck`。
- 每次运行都读账号里的全部笔记和本机附件，变化的内容先放在内存里再分批发。
- 没有 `accepted_id` 的旧书签记的是最后一行的时间，不管收没收下。那一行没收下、后来又改了，分不清是改好了还是换了库，会停住，等 #27 的身份决定。
- 库被替换、编号又恰好接得上时认不出来；两个进程写同一个来源会互相覆盖书签（#27）。分来源授权由 [#32](https://github.com/shabi640/local-helper/issues/32) 负责，这里只遵守它的回答。
- 真机的磁盘权限、iCloud 同步和各版本 macOS 的真实库都没有验证。
