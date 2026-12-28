# 第五阶段邮件只读验证

> 本文保留收尾前的验证口径。当前默认 Agent、本地 MCP 与外部工具的边界见[第五阶段收尾](../docs/秘书五阶段收尾.md)。

## 接口和授权

第四阶段的签名请求继续走 `mail_sources` 和 `mail_threads`。后者必须同时指定来源与采集设备，前者不能携带这两个字段。来源页应用真实的 `limit`。游标仅在本轮成功交付后生效，清单变化需重新读取。此授权只用于已有的信头查询和回复监控。

受托调用使用 `mail_tools.tools(blobs, accounts)` 注册。宿主提供实时的 `accounts()`，默认空集。每个 `Account` 绑定不含邮箱地址的别名、持有设备、精确的工具名集合和版本，另需指定本机来源与采集设备，或绑定一个 `Gmail` 对象。内核还需授予 read、对应工具和目标 `mail:<别名>`。列表只显示获准的别名、类型和限制状态。模型参数不能提供来源、设备、凭据或授权。邮件和文件名始终是资料。

| 调用 | 参数 | 返回与边界 |
| --- | --- | --- |
| `mail.accounts` | 分页 | 宿主可用的账户绑定，不探测远端 |
| `mail.search` | account、可选 q、分页 | 仅信头。省略 q 浏览。查询用本机已有全文语法或 Gmail q |
| `mail.thread` | account、thread_id、分页 | 仅信头。本机用一封原信的指纹作锚点，Gmail 用原生线程 ID |
| `mail.read` | account、id、offset、size | 去除附件的正文，按字符分段 |
| `mail.attachments` | account、id、分页 | 附件编号和元数据，不调用外部附件接口 |
| `mail.attachment` | account、id、attachment、offset、size | 复查父邮件和部件，按原字节分段返回 base64 |

分页的 limit 为 1 至 100，默认 20。next_cursor 仅适用于同一注册实例、授权版本、账户、查询和工具，十分钟后失效。正文与文件默认每次 8192，最多 65536，返回 total 和 next_offset。本地附件未经解码时 size 为空。无法无损取得的嵌套文件明确返回 `mail_unsupported_part`。返回值分段不代表上游也支持分段下载。

## 复用和验证边界

- 本地直接复用 IMAP 和 EML 采集的总账、原件库、全文投影、CJK 查询、MIME 解析、采集设备检查和监控的上级邮件判定。查询只看当前有效版本，全文索引未就绪返回 `mail_index_pending`。正文和附件校验原件指纹。线程仅沿单一 In-Reply-To 或末尾 References 追溯，歧义拒绝，不按主题合并。现有索引未存父链，故线程读取需扫描该来源的原信头，尚未做大邮箱性能验证。
- 本机只保证已接收快照。last_received_ms 表示来源最近入库时间，checked_ms 表示本次核验时间。收件箱远端是否已同步无法由本机记录证明。版本以有效记录编号集合为准，单封读取只检查该封。邮件时间另给 time_source，采集阶段截短信头会显示 headers_partial。
- Gmail 使用 [Google 官方 Python 客户端](https://developers.google.com/workspace/gmail/api/quickstart/python) 的 Resource 形状。宿主注入 `Gmail(address, service, http)`，自行持有只读授权，`http(秒数)` 提供绑定同一账户、禁重定向且遵守超时的 SDK 传输。每次请求前核对授权与取消，限定官方 Gmail v1 GET。按 [SDK 的长 URI 行为](https://googleapis.github.io/google-api-python-client/docs/epy/googleapiclient.http-pysrc.html) 预先拒绝超过 2048 的 URI，禁用 SDK 重试。适配器不发现凭据、不申请 OAuth、不注册任何写工具。
- 读前和交付前用 [getProfile](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users/getProfile) 核对邮箱地址和 historyId。列表用 [messages.list 和 get](https://googleapis.github.io/google-api-python-client/docs/dyn/gmail_v1.users.messages.html)，按原编号交叉检查 [线程](https://googleapis.github.io/google-api-python-client/docs/dyn/gmail_v1.users.threads.html) 与[附件](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages.attachments)。Gmail full 在宿主侧可能包含内嵌部件。外部 attachmentId 只由已核验的父信提供，正文调用不跟取。授权、分页、内容隔离与错误映射由本机薄适配处理。
- 外部读取仍需宿主对同一操作号、工具、精确参数与 `account.binding(name)` 批准。限制披露的账户默认调用 `Call.protect()`，禁止在同一授权下继续向外发送。此保护仅覆盖经内核受托执行的路径。无法收回已交付数据，无法认证独立宿主之后如何使用它。重放只保留状态，工具操作账本不保存正文、查询文字和附件。

## 离线证据

以隔离临时 PostgreSQL、合成 RFC822、签名客户端及模拟 SDK Resource 验证。未安装或调用真实 Gmail SDK，未接入真实邮箱、网络、OAuth、托管凭据或真实模型。测试证明了调用约定和模拟返回的处理，未证明真实 OAuth 范围、SDK 部署、服务可用性、提供商即时一致性或撤回已发出的 GET。

| 对照 | 结果 |
| --- | --- |
| ad18d65d 叠加同一查询反例，mailbase1 | 13 项中失败 10 项，包括 8 个非法结构和 2 个来源分页错误 |
| 修复查询契约后，mailquery1 | 26 项通过 |
| 本地和 Gmail 工具首轮，mailtool2 | 30 项通过 |
| 组合中间版，mailtool3 | 63 项通过。其余 21 项定位到受托改造期间的消息来源与结果核验接线，保留原断言修复 |
| 同组修复后，mailtool4 | 84 项通过，含 46 项新增、38 项原有监控与授权回归 |
| 写入负对照，`f94e7008` | 模拟草稿、发送、删除 3/3 都不可发现，调用均返回 `tool_unavailable`。模拟 SDK 调用为零，每例随后均能按权限正常读信 |

固定版本各文件的节点数及分组结果见[工程验证](stage5-results.json)。开发选集有重叠，不累加。

在隔离导出根目录配好合成测试库后可复验。

```sh
python -m pytest -q tests/test_stage5_mail.py tests/test_stage5_mail_gmail.py tests/test_stage5_mail_query.py tests/test_stage4_mail.py tests/test_stage4_access_mail.py
```
