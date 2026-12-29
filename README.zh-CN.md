# Local Helper

[English](README.md) · **简体中文** · [文档导航](docs/README.md) · [开发流程](CONTRIBUTING.md)

**模型可以替换，人生无法重来。** Local Helper 把获准采集的屏幕活动、邮件、语音备忘和手机记录保存到自己的设备。换一个 Agent，可以继续从同一份档案检索原文、查看依据、使用已确认的记忆。

> 半年前我为什么放弃了那个想法？哪些困难现在可以解决？

要回答这样的问题，原始资料、当时的意见和真正的执行结果都要能回查。下面的安装说明使用已完成离线验证的第五阶段接口。

## 5.5 计划 · 多来源采集与可信个人记忆

[GitHub 里程碑](https://github.com/shabi640/local-helper/milestone/1) · [设计](docs/5.5.md) · [Epic 索引](docs/待办.md) · [职责边界](docs/adr/0001-memory-boundary.md) · [验收](docs/5.5-验收.md)

5.5 计划接入 Codex、本地 Git、一个主力浏览器和 Apple Notes，补齐覆盖区间、授权历史回查、备份恢复、跨来源关联与可追溯日记。相关能力按各 Issue 验收，建单不代表已经交付或部署。

采集器负责读取和续传。内核负责原件、版本、权限和查询。可关闭的后台组件整理事件和候选记忆。Agent 决定如何回答、建议和跟进。所有正式开发任务统一在 [GitHub Issues](https://github.com/shabi640/local-helper/issues) 跟踪。

## 先了解各部分怎么配合

从[只读查询提醒](#在-macos-上快速上手)开始。第一次调用会经过数据库、本地服务和客户端，无须加载模型、配对手机或登录外部账户。设计初衷见[项目简介](docs/项目简介.md)。

```text
Collectors → ingestion API → records + archived bytes → projections
                                  ↑                       ↓
Script / App ──────────→ local-helper services ← search, events, sync
                                  ↑
Agent ─┬─ local-helper MCP ───────┘
       ├─ external MCP / SDK ── remote services
       └─ host tools ────────── browser, other native tools
```

| 组件 | 负责什么 |
|---|---|
| 个人档案 | 采集器通过[收件协议](docs/protocol.md)提交带版本的记录。PostgreSQL 总账保留设备、来源、时间和内容指纹。上传原包和媒体按内容指纹归档。备份时两者都要保留。 |
| 投影 | 后台按总账顺序建立时序数据、全文索引、可选向量和结构化事件。查不到资料时，先看投影处理到了哪一条。 |
| 本地服务 | 维护授权、隐私限制、版本、事务、回执和恢复。Python 脚本、MCP 客户端和 App 复用相同的本地操作。 |
| 内置小 Agent | 签名 App 默认使用这个可替换的循环。它可以回答、追问、申请操作、核对证据、等待或结束。独立客户端也可以直接使用本地服务。 |
| 其他工具 | Agent 或宿主直接接入外部 MCP、SDK 或浏览器，分别授权。本地工具令牌不授予 Gmail、桌面、终端或任意文件访问权。 |

除了用户明确要求的[删除](docs/删除.md)，总账只追加。核对投影名称和所需输入后，可用 `local-helper replay NAME` 重建相应派生数据。全文检索使用 PostgreSQL GIN 索引。通过纯工具服务查向量时，调用方提供匹配的查询向量。[向量生成](docs/local-embedding.md)、[屏幕采集](docs/screen-capture.md)和[语音转文字](docs/语音转文字.md)可单独配置，各自有运行条件。

## 在 macOS 上快速上手

以下示例使用干净的代码目录和新数据库。项目要求 Python 3.11 或更高版本。本轮离线验证使用 Python 3.13、PostgreSQL 18 和 pgvector。即使不计算向量，建表也需要 `vector` 扩展。TimescaleDB 可选。如果服务端已安装它，请让管理员一并准备好该扩展。

### 1. 准备空数据库

在新装的 Homebrew 环境中，用本机数据库管理员身份执行一次。已有 PostgreSQL 时请使用相匹配的 pgvector 版本和端口。旧版升级请跳过建库步骤。

```bash
brew install python@3.13 postgresql@18 pgvector
brew services start postgresql@18
export PATH="$(brew --prefix postgresql@18)/bin:$PATH"
createuser -P --no-superuser --no-createdb --no-createrole local_helper
createdb -O local_helper local_helper
psql -d local_helper -v ON_ERROR_STOP=1 \
  -c 'REVOKE CONNECT ON DATABASE local_helper FROM PUBLIC' \
  -c 'CREATE EXTENSION IF NOT EXISTS vector'
```

密码放在仓库外。例如使用权限为 `0600` 的 libpq 密码文件 `~/.pgpass`，主机、端口、库名和角色与下文一致。迁移和服务使用新建的专用数据库所有者。

### 2. 单独启动本地工具服务

在仓库根目录打开一个终端。最后一条命令会保持在前台运行。

```bash
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
export LOCAL_HELPER_DSN='postgresql://local_helper@127.0.0.1:5432/local_helper'
export LOCAL_HELPER_BLOB_DIR="$PWD/data/archive"
mkdir -p "$LOCAL_HELPER_BLOB_DIR"
local-helper migrate
python -m uvicorn --factory local_helper.api:create_tools_app --host 127.0.0.1 --port 8097
```

这样只启动回环地址上的 `/v1/tools` 服务，采集、后台投影、聊天和推理均未启动。示例直接导出环境变量。使用私有 `.env` 时，可让进程管理器或 `python -m dotenv -f .env run -- …` 加载。归档、记忆和密钥路径只供受信主机使用。切换工作树时建议指定绝对路径。

### 3. 在受信主机授权并调用一次

在相同目录打开第二个终端，激活 `.venv` 并导出相同的 `LOCAL_HELPER_DSN`。下面的**管理员示例**新建设备，只授权查询 `reminders.list`，有效期十分钟。提醒属于来源 `secretary`，设备还要获准查看这个来源（`access`）。令牌直接存入当前 shell 变量，不会打印到终端。

```bash
LOCAL_HELPER_TOOL_TOKEN="$(python - <<'PY'
import os
import psycopg
from psycopg.rows import dict_row
from local_helper import auth, authorization, operations

with psycopg.connect(os.environ["LOCAL_HELPER_DSN"], row_factory=dict_row) as conn:
    device = auth.create_device(conn, "reminder-reader", "server")
    token = auth.create_token(conn, device, ["tools:read"])
    authorization.decide(conn, "secretary", "access", device, "allow")
    operations.grant(conn, token, tools=["reminders.list"], local_only=True, seconds=600)
print(token)
PY
)"
export LOCAL_HELPER_TOOL_TOKEN
export LOCAL_HELPER_TOOL_URL=http://127.0.0.1:8097
./do --tools list
printf '%s\n' '{}' | ./do --tools call reminders.list
```

清单应包含 `reminders.list`，调用应返回 `state=confirmed`，新库的结果页为空。CLI 从标准输入直接读取工具参数。运行 `./do --tools describe reminders.list` 查看字段说明。受信客户端只需自己的工具地址和短期令牌。不要把数据库凭据或发放授权的脚本交给 Agent。

<details>
<summary>用 Python 客户端完成相同的查询</summary>

```python
import os
from local_helper.tool_client import Client

c = Client(os.environ["LOCAL_HELPER_TOOL_URL"], os.environ["LOCAL_HELPER_TOOL_TOKEN"])
try:
    print([t["name"] for t in c.list_tools()])
    result = c.call("reminders.list", {})
    print(result.state, result.code, result.operation_id)
finally:
    c.close()
```

</details>

## 接入 MCP 客户端

让客户端通过标准输入输出启动虚拟环境里的 Python，命令如下。单独安全传入 `LOCAL_HELPER_TOOL_URL` 和 `LOCAL_HELPER_TOOL_TOKEN`。HTTP 服务需要保持运行。

```bash
python -m local_helper.mcp_server --tools
```

下面的完整示例使用随项目安装的 MCP SDK，输出可用名称和回执状态。

```python
import os
import sys
import anyio
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

async def main():
    spec = StdioServerParameters(
        command=sys.executable,
        args=["-m", "local_helper.mcp_server", "--tools"],
        env={k: os.environ[k] for k in ("LOCAL_HELPER_TOOL_URL", "LOCAL_HELPER_TOOL_TOKEN")},
    )
    async with Client(spec) as peer:
        print([t.name for t in (await peer.list_tools()).tools])
        reply = await peer.call_tool("reminders.list", {"args": {}})
        print(reply.structured_content["state"])

anyio.run(main)
```

### 调用方能发现什么

服务提供 **18 个内置工具**，可选 **6 个本地邮件工具**。实际清单取决于宿主配置和授权。对已授权工具，可用 `tool.describe` 传入 `{"name":"reminders.create"}` 获取完整契约。MCP 另提供 `operation.status`、`operation.result` 和 `operation.cancel`，用于调用方自己的操作。

| 范围 | 本地工具 |
|---|---|
| 档案和索引 | `records.sources`、`records.list`、`records.search`、`records.read`、`files.read`，后者只读记录关联的字节 |
| 日历和进度 | 本地事件 `calendar.events`、`sync.status`、读过哪一段和还缺哪一段 `sync.coverage`、`jobs.status` |
| 提醒 | `reminders.list`、`reminders.create`、`reminders.move`、`reminders.rename`、`reminders.skip`、`reminders.cancel` |
| 记忆和偏好 | `memory.list`、`memory.write`、`memory.forget`，受保护条目和隐私规则继续生效 |
| 已采集邮件 | `mail.accounts`、`mail.search`、`mail.read`、`mail.thread`、`mail.attachments`、`mail.attachment`，需宿主提供账户映射 |

翻页时沿用原筛选条件和返回的游标。修改前读取目标当前编号和版本。记忆与 `LOCAL_HELPER_ABOUT_ME`、`LOCAL_HELPER_HABITS` 指定的文件同步。本地邮件读取已归档的原件。独立的 `gmail.*` 提供方需要另行配置和授权才能查询实时邮箱。

### 显式写入与结果未知

受信管理员可把示例中的两项改为 `["tools:read", "tools:write"]` 和 `tools=["reminders.list", "reminders.create"]`，签发**另一枚**令牌。需要限制对象时一并绑定目标。下面是 `reminders.create` 的 MCP 参数，会**实际新建提醒**，请在可丢弃的测试库试用。每个新的操作使用新的 UUID 和未来时间。

```json
{"args":{"text":"Check the draft","schedule":{"at":"2042-05-10T09:00:00","zone":"UTC"}},"operation_id":"9dfde05b-9fd6-4b91-89da-786ed500bdce"}
```

调用 `operation.status` 或 `operation.result` 时传回同一编号。

```json
{"operation_id":"9dfde05b-9fd6-4b91-89da-786ed500bdce"}
```

超时须大于零且不超过 1,800 秒。请求被拒时，能定位的错误会指出相应字段。若收到 `unknown` 或 `dispatched`，先查原操作。点击成功只能证明发生了点击。回执丢失时不可直接重提，取消也不能撤销已提交的操作。试用后可执行 `unset LOCAL_HELPER_TOOL_TOKEN` 清除临时环境变量。

## 采集资料、使用现有只读入口或配对 App

**采集和投影。** 在配置好的环境中，分别用两个进程运行以下命令。完整 API 也提供本地工具，可以把 `LOCAL_HELPER_TOOL_URL` 指向它，无须重复启动工具服务。投影可能使用已配置的模型。采集器及相应权限请按需开启。

```bash
python -m uvicorn --factory local_helper.api:create_app --host 127.0.0.1 --port 8090
local-helper project --watch
```

**权限。** 每个来源要先获准，才会收、分析、给设备看或发出去。下面收下并保留一个来源，让所有设备都能看。要用模型，先声明它的地址在哪里。见 [authorization](docs/authorization.md)。

```bash
local-helper permission allow iphone:notes collect
local-helper permission allow iphone:notes retain
local-helper permission allow iphone:notes access '*'
```

**原有只读 MCP。** 这个入口依赖完整 API。需要新令牌时，在受信主机执行一次以下命令。

```bash
local-helper token --name local-reader --scopes read
```

仅把输出中的令牌值存到客户端私有环境变量 `LOCAL_HELPER_READ_TOKEN`，再通过标准输入输出启动只读入口。

```bash
export LOCAL_HELPER_URL=http://127.0.0.1:8090
python -m local_helper.mcp_server
```

该模式保留检索、记录回读、屏幕摘要等 7 个只读工具，不会获得写权限。需要更窄的访问范围时，可使用上文的显式授权入口。

**签名 App。** 参照 [App 设置](docs/秘书App.md)、[签名协议](docs/秘书接口.md)、[后台说明](docs/秘书后台.md)和[模型接口](docs/模型接口.md)配置手机能访问的 `LOCAL_HELPER_SECRETARY_URL`、私有密钥目录和聊天所需的本地推理服务。一个库只能由一个签名入口接管。第一条命令在独立终端运行，其余配对及设备命令在受信主机执行。

```bash
python -m uvicorn --factory local_helper.secretary.server:create_app --host 127.0.0.1 --port 8091
local-helper secretary pair
local-helper secretary devices
```

App 使用签名的 `/lh` 请求。配对身份和工具令牌各有用途。默认入口保留本地秘书操作。需要附加能力时，受信宿主通过 `Services.bind` 绑定设备、已有授权和提供方。Agent 可以组合本地读取和单独授权的 SDK 或浏览器。`./do URL …` 使用另行配置浏览器的交互式宿主。`./do --tools` 只访问本地工具 API。项目不提供通用桌面控制服务。详见[接线示例和限制](docs/秘书五阶段收尾.md)。

## 从旧版升级

1. 记录当前提交和设置。一起备份 PostgreSQL、归档原件、记忆文件、密钥和配置，保留本地修改。先在隔离副本上演练。
2. 在维护窗口停写，更新到 `main`，激活目标虚拟环境并执行 `python -m pip install -e .`。保留原数据库和存储绝对路径，加载相应环境后运行一次 `local-helper migrate`。从 `f95a2a87` 演练升级时执行了迁移 034 和 035，原合成记录保持不变。迁移 036 以后，已有的来源照常收、存、看；模型和云端先停下，[声明并批准](docs/authorization.md#upgrading)以后才继续。
3. 按需启动服务。检查投影进度、设备配对、现有提醒和授权，再恢复采集。外部提供方由 Agent 宿主配置。本地 API 已取消通用适配器列表。更新 Git 源码不会自动迁移数据库、重装 App 或重启进程。

## 常见问题

- **找不到工具或返回 `scope_denied`。** 检查 MCP 启动模式、设备、权限范围、工具清单、目标和有效期。未配置的提供方不会自动可用。
- **`403 not_authorized`，或者少了一个来源。** 运行 `local-helper permission list`，见 [authorization](docs/authorization.md)。
- **检索为空。** 先检查来源和时间范围，再看 `sync.status`。核对相应采集器和投影是否运行。实时邮箱和本地快照可能不同。
- **版本或游标过期。** 重新读取变化的对象。游标失效时沿用原条件从头分页。
- **没有模型。** 确定性调用可使用独立工具服务。聊天和依赖推理的后台任务需单独配置。

## 离线验证

使用干净导出、独立 HOME 和装有 pgvector 的专用本地 PostgreSQL 测试集群。以下命令假定本机管理员能创建带标记的测试库和专用角色。请为该隔离集群配置 libpq。**测试会清空测试库**，不要指向存有个人记录的环境。

```bash
python -m pip install -e '.[dev]'
export LOCAL_HELPER_TEST_DSN='postgresql://local_helper_test@127.0.0.1:5432/local_helper_test_docs'
python tests/testdb.py create local_helper_test_docs
python -m pytest -q tests/test_close_mcp.py tests/test_close_pure.py tests/test_close_independent.py
python scripts/check_boundaries.py --review --guards
```

[收尾报告](docs/秘书五阶段收尾.md)和[测试清单](evaluation/stage5-close.json)记录了版本与验证范围。实际运行了 MCP 客户端和服务端、HTTP、签名请求及 PostgreSQL。数据为合成资料，推理、Gmail 和浏览器交互使用受控替身。本轮没有评估模型能力，也没有生产联调。历史结果保留在[既往评测说明](evaluation/README.md)。
