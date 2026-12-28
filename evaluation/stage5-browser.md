# 第五阶段浏览器接入与隔离验证

> 本文保留收尾前的验证口径。当前默认 Agent、本地 MCP 与外部工具的边界见[第五阶段收尾](../docs/秘书五阶段收尾.md)。

## 入口与复用范围

旧入口沿用 `./do → qwen-host.sh / 自选宿主 → qwen_hooks.py / gate.handle → browser.mjs → dispatch.claim`。启动时独立 URL 才设定目标。任务原话、页面文字和模型返回的编号都不授予权限。旧宿主保留终端审批。

新入口由 `./do --tools` 调用统一 Python 脚本客户端。脚本、秘书或其他客户端共用宿主注册的 `browser_tools.tools(session)`。浏览器插件只经授权内核接收数据，沿用同一 `gate.handle`、`controls`、`sites`、`submission`、`dispatch`、`orders` 及 JS 控件驱动。每次主机操作使用自己的受限任务目录与总账写入器。浏览器会话不启动 Qwen Code、额外 Agent、业务模型或专家服务。

复用 [Qwen Browser Use](https://github.com/QwenLM/qwen-code/blob/main/docs/users/features/browser-use.md) 的 Chrome 运行时和现有表单驱动。实际部署仍需要匹配的 Node、Browser Use 模块、浏览器及其扩展。Node 位置默认取原 MCP 配置，模块沿用已有安装，也可由宿主显式提供。Python 使用 [官方 MCP v2 客户端](https://py.sdk.modelcontextprotocol.io/client/) 和 [stdio 传输](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)，每个任务复用一个子进程。这里只挂接项目的浏览器服务器，其他 MCP 或 SDK 由宿主自行组织。没有增加桌面、键鼠、截图或新浏览器实现。

## 主机接线

受信宿主负责提供私有任务目录、注册受控驱动，为设备授予准确工具、目标和外发权限，并按既有删除或留存策略管理任务。运行目录应位于宿主已配置的办事目录中，末段遵循 `erase.ERRAND_ID`，建议使用 `YYYY-MM-DD-HHMMSS-PID`。首次使用空目录，重开时复核所属设备。关闭会话会结束子进程，目录仍由宿主管理，不能靠关闭进程完成删除。原始资料与总账必须留在已有受控范围，新的通用操作表只保留指纹和状态。

`append` 在可靠接收总账事件后返回，无法写入必须抛错，重送按原事件编号去重。`start` 只接受用户输入通道的正文，`target` 独立传入。受信界面核对真实页面后才调用 `bind`，每次替换整批授权。命令行与 Python 客户端均不能调用 `bind`、设置驱动、替换宿主或恢复提交。

```python
from local_helper.browser_tools import BrowserSession, Control, tools
from local_helper.execution import approve

host = BrowserSession(run, session_id, device_id, append)
host.start(user_text, target=authorized_url)
adapters = tools(host)
# 宿主挂接 adapters 后，客户端才可以调用 browser.open 和 browser.observe。
host.bind(reviewed_version, trusted_roles)

# 等待中的按钮操作由受信界面复核。先向用户显示目标、原参数和完整清单。
view = host.preview(Control(**requested_args))
if trusted_confirmation(view.target, view.args, view.checklist):
    approve(conn, token, operation_id, view.tool, view.args, view.binding)
# 批准提交后，客户端用相同 operation_id 和原参数恢复一次。任务结束时 host.close()。
```

同步宿主也可注入仅处理 `Preview` 的可信批准回调。只有回调明确返回 True 才沿用该次审批。没有回调时走统一等待流程。预览与目标路径中的查询不另存到通用操作表。旧任务私有审计仍适用原来的访问和删除限制。待审期间撤权、改变角色、替换控件、改版或暂停都会拒绝旧审批。每次派发重新检查内核的权限、范围、取消、时限与未决状态，再由浏览器核实 DOM 与单次票据。暂停期间不提交任何原生表单，含 GET 搜索。恢复仅接受宿主给出的本任务当前控制命令。

已配置本机工具主机、凭据与权限后，`./do --tools --help` 显示公共客户端命令。`list` 列出该身份有权调用的工具，`describe browser.click` 返回输入契约。`call` 从标准输入读取参数，恢复用原参数和 `--id`。操作号用于 `status`、`result` 和 `cancel`。重放可查操作收据，不会返回先前页面正文或重新驱动浏览器。需要当前内容时再观察。

| 工具 | 核验范围 |
| --- | --- |
| browser.open | 核对目标及实际来源。未知站点根地址须审查，未经指定的任意路径不放行。 |
| browser.observe、browser.more | 页内文本及控件标为不可信资料。每个偏移位置对应最多 512 字符和一个控件。按返回版本和 next_offset 续读。 |
| browser.fill | 核对字段、原值、来源与授权。搜索词也按字段填写。回读不符时不能确认为已原样写入。 |
| browser.click | 链接、切页、搜索与提交复用真实控件。只有可信导航且观察到变化时才确认技术导航。高风险点击后业务状态保持 unknown。 |
| browser.pause | 只收紧本任务提交权限。工具列表没有恢复、授权和业务成功判定接口。 |

## 防重和证据边界

通用内核以受信资源和效果为未决键，批准指纹额外包含页面版本、控件、来源与权限上下文。其他适配器若能独立证明同一目标，可用 `Binding(address(trusted_endpoint), "submit", provider_version)` 对齐。`address` 由 `local_helper.browser_tools` 提供，只对规范来源与路径计算摘要。不能把模型声称的等价 URL 当作证据。

新旧浏览器宿主须共用同一账户私有任务根目录。`.submissions` 以独占文件保留目标摘要和票据摘要，不存提交正文。在已提交、传输超时或丢失应答时，不以翻页、弹窗、回执文案或再次点击释放。派发前只有驱动明确终止拒绝且票据未被使用，才撤销本次预留。已派发的原生 POST 只有经下文独立受信回执核验后才能解除任务目录中的保留。旧终端没有统一数据库的供应商记录，无法替代跨供应商的权威状态查询。不同地址指向同一业务、同一路径处理不同业务以及仅靠脚本跳转的后台效果，均不能自动证明等价。没有权威回执时保留未决，可能保守拦住同路径的另一笔操作。

观察限于当前驱动实际交付的快照。页内续读不保证取到站点尚未加载的条目。原生表单继续核对提交者、来源、按顺序的全部关联控件及隐蔽项摘要，正文变化会使待执行动作失效。同页另一张无关表单的值不会改变已核对的原生提交载荷。未扩展既有凭据遮蔽，也不根据页面文案判断业务完成。驱动私有回执给出实际浏览器状态，旧独立宿主仍支持固定格式的传输封套。

## 隔离验证

仅用合成账户和隔离数据库、回环测试宿主、官方 Python MCP 客户端、模拟的 JS MCP 端与内存 DOM。实际运行项目的 `browser.mjs`、`gate`、`dispatch` 和操作内核。未启动 Chrome、真实站点、真实邮箱或模型。没有验证用户环境中的扩展、真实导航时序或第三方业务完成情况。

旧回归首次 188/189。唯一失败的 `test_unchanged_target_posts_every_pair_once[other]` 暴露了一次错误拦截。把无关表单的变更也纳入了最后一步确认判据。修复后，浏览器在确认时继续按原生表单的实际归属验证完整载荷，并独立核对页内正文。保持原断言，未修改历史用例。首次新增测试曾用子串检查票据，误把 `not_dispatched` 当作泄漏。已改为检查确切字段，并在丢回执测试中截取合成票据，逐项确认实际值未进入总账和任务文件。

`browser8` 在实际运行脚本客户端、统一工具 HTTP 路由与旧终端宿主的选集上为 29/29。`browser9` 新用例 20/20，其中删除用例实际调用 `erase.drop_errands`，核对目录不再存在、旧会话随后读取失败且未重建目录。跨入口与跨适配器测试双向交换先发顺序，每个用例合计只有一次模拟提交。独立搜索与切页对照没有审批提示。真实业务接受率、模型决策质量与端到端外网延迟没有采样。

早期内存 DOM 合并回归 `browser10` 在同一临时导出中通过 209/209，含 20 项新增与 189 项历史回归，耗时 175.11 秒。该耗时是测试套件的运行时间。复验使用独立 HOME、私有测试数据库，未加载真实配置。以下选集不包含真实浏览器测试。

```sh
python -m pytest -q \
  tests/test_stage5_browser.py \
  tests/test_stage4_browser_address.py tests/test_stage4_browser_empty.py \
  tests/test_stage4_browser_forms.py tests/test_stage4_browser_host.py \
  tests/test_stage4_browser_page_source.py tests/test_stage4_browser_pause.py \
  tests/test_stage4_browser_sites.py tests/test_errand_form.py \
  tests/test_errand_authorization.py tests/test_stage4_boundary_caption.py \
  tests/test_stage4_boundary_destinations.py tests/test_stage3_browser_holdout.py
```

## 候选 740299c8 的扩展复核

合并跑测使用隐藏 WKWebView 和回环测试站点，覆盖了上面内存 DOM 套件未覆盖的页面行为。没有读取真实浏览器配置或访问外站。出现了两类误拦。

- 在同一地址依次执行原生 POST 的表单上，前一步没有独立确认，因而后续操作撞上前一笔未决提交。`hostfix1` 验证仅放行导航无法解决第二个 POST，因此保留原来的 GET、无链接按钮、控件授权与未决检查。
- 真实表格中文字输入后，无操作能力的行和单元格的快照坐标会重新分配。`hostfix2` 观测到 e26、e28 变为 e41、e42，正文与操作对象没变。页面摘要过滤被驱动解析为非交互节点的定位标记。控件编号、按钮正文、相邻行身份、完整表单承诺与网页提供的实际内容仍然核对。没有增加业务词表。

### 宿主核销

`errand.dispatch.reconcile_post(run, view, read)` 是私有宿主入口，不在工具清单、MCP 或页面回调中。宿主留存本次审批时的受限快照，独立核对供应方收到的请求参数，再通过 `read` 返回匹配的 `PostReceipt`。程序核对会话、步骤、原生 POST、目的地址、操作参数、完整快照、该次票据摘要、实际消费与完成回调，并在独占锁下比对当前未决记录。缺失、错配、过期的另一笔或重复使用均不释放。此前的拒绝或未核实事件仍然不能成为收据。

- 模拟挂号应用只为服务端实际收到的中间步骤出具回执。最终挂号没有供应方核销，继续保留未决。
- 三页签证表由回环服务独立记录实际 POST 接收顺序、目标与逐个参数。包括最后一步在内，每个请求都要核对这份服务端记录后才允许该地址的后续操作。原来要求逐页审批、每页仅提交一次、检查所有字段与空密码的断言全部保留。
- 两份总账测试用受控模拟接收器重放中间步骤，核对实际消费的票据和全部预期表单值。最终业务操作仍按原有未核实规则处理。没有把“进入下一页”当作核销凭证。

这些受信回执只处理浏览器任务目录的提交保留。没有真实站点回执适配器时，一律保留未决。通用内核的未决业务结果仍需其自身的授权核验流程，不能由浏览器单独清除。

修复期间，`hostfix7` 在候选归档叠加修改后通过 22/22，耗时 155.45 秒。选集包含 4 项挂号、2 项整表与总账、5 项记忆删除、6 项办事总账的原失败用例，以及 5 项精确回执、跨入口和跨适配器防重对照。该次导出后又将非交互节点坐标的处理限定在摘要中，保留既有正文格式，并对有计划或原生表单的操作都绑定完整参数。这两项收紧已纳入 `b15d2c16`，最终固定版结果见[统一回归](stage5-results.json)。
