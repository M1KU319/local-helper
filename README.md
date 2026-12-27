# local-helper

## English

### Sleep Is All You Need\*

\*Just hit record first.

[Some engineers](https://arxiv.org/pdf/2612.38354#page=2) are putting off features for a month or two, betting the next AI model can build them faster.

Fair enough. You can wait for a better model. **You can’t go back and record today.**

**local-helper gives you a personal memory that outlasts any one AI model.** It saves your screen history, conversations, emails, and voice notes on your Mac. Switch models and the new one can search the same archive, use your saved preferences, and revisit the original records with fresh eyes.

So when you wake up, ask your new model a question.

> “Which ideas did I shelve six months ago because AI couldn’t handle them yet? What can we build now?”

Today’s model can find the idea. **Tomorrow’s might build it.**

**Models are replaceable. Your history is irreplaceable.**

## 中文

### 睡一觉就够了\*

\*记得先按下记录键。

[有些工程师](https://arxiv.org/pdf/2612.38354#page=2)会把手头的功能往后放一两个月，赌下一代 AI 能更快做出来。

有道理。更强的模型可以等，**今天没留下的记录，明天就很难补了。**

**local-helper 让你拥有一份独立于模型的长期记忆。** 它把屏幕记录、对话、邮件和语音备忘保存在你的 Mac 上。换了模型，积累下来的记忆和偏好都能接着用。新模型还能回头翻看原始记录，发现上一代模型漏掉的线索。

所以，一觉醒来，你可以问问新模型。

> “半年前，我有哪些点子是因为当时的 AI 做不到才搁置的？现在咱们能做出哪些了？”

今天的模型帮你找回那个点子。**明天的模型，也许就能把它做出来。**

**模型可以替换，人生无法重来。**

---

## 个人数据记录系统

一个入口，一条只增不改的日志，多种专用存储。

```
iPhone App ─┐                           ┌─ 文件库         原始文件；每批上传的原样封存
邮件采集器 ─┼─► 收件接口 ─► 日志 ───────┤
Mac 屏幕 ───┤   (HTTP)      (records)   │   投影器：按日志顺序喂数据，可随时从头重放
其他采集端 ─┘                           ├─► 时间序列存储  每个采样点一行
                                        ├─► 全文检索存储  中文按单字和两字词切
                                        ├─► 向量存储      按意思找
                                        └─► 事件存储      航班预订、订单这类结构化记录
```

## 六种存储

| 存储 | 放什么 | 用什么实现 |
|---|---|---|
| 文件库 | 邮件原文、照片、截图（Mac 屏幕存 MP4 段）、录音；每批上传的原始字节 | 这台 Mac 上的一个目录，文件按内容指纹命名 |
| 日志（账本） | 每条记录的每个版本，带三个时间、来源、设备、内容指纹 | PostgreSQL |
| 时间序列 | 心率、步数、定位点、每小时每个 App 的使用时长 | PostgreSQL + TimescaleDB（按周分块，30 天后压缩） |
| 全文检索 | 所有带文字的记录，屏幕片段的看图描述，每小时、每天的总结，口述备忘转出的文字 | PostgreSQL 的 GIN 索引，词由程序切好 |
| 向量 | 文字切成小段后的向量 | PostgreSQL + pgvector（HNSW 索引）；向量由这台 Mac 上的 Ollama（`qwen3-embedding:0.6b`）算 |
| 事件 | 字段固定的结构化记录 | PostgreSQL |

日志和文件库是唯一的事实来源。其余四种都是从日志“投影”出来的，可以随时清空重建。
日志只增不改；唯一的例外是本人下令彻底删除（`local-helper erase`，见 [docs/删除.md](docs/删除.md)），那也只是清空内容，行还在：别的改法、删行、清表，数据库自己就拒绝。

## 为什么这样能一直加东西

- **加一种数据**：App 用一个新的 `kind` 直接上传，服务器不用改。带数值的自动进时间序列，带文字的自动进检索。
- **加一种存储**：在 `local_helper/projections/` 里写一个投影器，登记进 `registry.py`。它会从日志开头把以前的全部记录补齐。
- **换向量模型、改维度**：改 `.env` 重启就行。向量投影器发现设置变了，会自己清空、改表结构、从头补齐。
- **改解析方式、换存储的实现**：把投影器的版本号加一，或执行 `local-helper replay 名字`。它清空自己的存储，从头重放。

因为采集端送来的东西原样留着，以后任何时候想多建一种库，数据都在。

## 启动

直接跑在 Mac 上：Homebrew 装 PostgreSQL + pgvector 和 Ollama，接口、投影器、搬运器由 launchd 常驻。
完整步骤见 [docs/mac.md](docs/mac.md)。装好以后：

```bash
. .venv/bin/activate
set -a; . ./.env; set +a
mkdir -p data/archive       # 文件库，只在第一次
local-helper migrate
local-helper pair-code      # 生成配对码，给 iPhone App 用
local-helper status
```

可选部分：

- 邮件采集器：在 `.env` 里填邮箱和令牌，运行 `python -m collectors.imap_mail imap`。

### 按意思找：接一个向量模型

不接也能用，只是检索只按关键词。这台 Mac 用 Ollama 跑 `qwen3-embedding:0.6b`，`.env` 里写两行：

```bash
LOCAL_HELPER_EMBED_URL=http://127.0.0.1:11434/v1
LOCAL_HELPER_EMBED_MODEL=qwen3-embedding:0.6b
```

然后 `local-helper embed-check` 试一下。装法、实测数字、换模型和 Ollama 停了会怎样，见 [docs/local-embedding.md](docs/local-embedding.md)。

### 秘书 App 的入口

秘书 App（iPhone、Mac）连的是另一个入口：只听 127.0.0.1:8091，只有 `POST /lh`；请求加密给这台 Mac 的公钥、带设备签名，回答分块加密传回。
iPhone 经 Cloudflare 隧道进来，Mac 版 App 直接连。配对码只从一个本用户才连得上的 Unix 套接字给（`pair.sock`）。协议见 [docs/秘书接口.md](docs/秘书接口.md)，怎么起、命令、配置、钥匙见 [docs/秘书后台.md](docs/秘书后台.md)。

```bash
local-helper secretary pair        # 终端里画给 iPhone 扫的配对二维码；Mac 版 App 不用它，点“配对”就行
local-helper secretary devices     # 配对过的设备；revoke dev_… 吊销
```

收件接口（8090）只监听本机，不进隧道，不要暴露到公网。

## 常用命令

| 命令 | 作用 |
|---|---|
| `local-helper migrate` | 建表、升级表结构 |
| `local-helper pair-code` | 生成一次性配对码 |
| `local-helper token --name 名字 --scopes read` | 直接发一个令牌（给秘书、给服务器上的采集器） |
| `local-helper project --watch` | 常驻运行投影器 |
| `local-helper replay 名字` | 让某个投影器清空并从头重放 |
| `local-helper retry screen_descriptions` / `screen_summaries` | 看图描述 / 每小时、每天的总结里没做成的重做一遍（调模型，每条最多问 3 次）：做成的删掉那行错，那一小时、那一天的总结和检索跟着重算；没成的留着 |
| `local-helper retry voice_transcripts` | 口述备忘里没转成文字的重转一遍（在这台 Mac 上跑，见 [docs/语音转文字.md](docs/语音转文字.md)） |
| `python scripts/names_stats.py` | 在真数据上量“像词典里名字”的误认：读词典和检索里屏幕片段、看图描述的正文，只打数字（[docs/语音转文字.md](docs/语音转文字.md)） |
| `local-helper status` | 每个来源最后一次收到数据的时间；各存储追到日志的哪儿了；卡住的原因 |
| `local-helper embed-check` | 试一下配好的向量模型：通不通、几维、找得准不准、多快、补齐要多久 |
| `local-helper revoke 设备编号` | 吊销一台设备（采集端、秘书 App 都行）；编号不对就报错，列出现有的 |
| `local-helper ask [-c 对话] 问题` | 问秘书一句：本机换成代号后问云端大模型，回答边生成边打出来；没配云端的 key 就只在本机答（令牌要 `chat` 权限），见 [docs/秘书网关.md](docs/秘书网关.md) |
| `local-helper preview [-c 对话] 问题` | 只看不发：打出将要发给云端的全文，不发、不留底 |
| `local-helper turns [-c 对话]` | 秘书网关的留底：每一轮发给云端的全文、拦下的、回答、用时 |
| `local-helper secretary pair` | 给 iPhone 扫的配对二维码（15 分钟、一次性），下面是同样内容的一行；Mac 版“秘书”的设置里也能出 |
| `local-helper secretary devices` / `revoke dev_…` | 秘书 App 的设备列表 / 吊销一台 |
| `local-helper secretary reset-keys` | 入口的钥匙全换（所有设备重新配对） |
| `local-helper secretary push-test` | 给所有 iPhone 发一条测试推送 |
| `local-helper secretary remind --in 10m 文字` | 手工建一条提醒，到点入口发主动消息、推送 |
| `local-helper erase range --from … --to … [--source 来源] [--app App]` | 彻底删除一段时间里的（可再限定来源、App）：总账里的内容、文件、MP4 里的帧、检索、总结，按时间段删时连同 Screenpipe 那边；这个窗一直有效，以后送来的也补删。默认只预演，加 `--execute` 才删，见 [docs/删除.md](docs/删除.md) |
| `local-helper erase conversation --app App --title 标题` / `--id 编号` | 彻底删除屏幕上的一个对话 / 秘书的一个对话（“秘书”那个固定的对话是清空，对话本身留着）；`--turns`：引用过被删内容的问答（和这个对话后面的轮次）一并删 |
| `local-helper erase rules [--execute]` | 只删图的规则（`docs/删除规则.md`，常驻的投影器每天跑一次）现在跑一遍 |
| `python -m collectors.imap_mail dir 文件夹` | 导入一批 .eml 文件 |

上传协议和各类数据的填法见 [docs/protocol.md](docs/protocol.md)。

## 本机开发和测试

需要一个带 pgvector 的 PostgreSQL。

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
export LOCAL_HELPER_TEST_DSN=postgresql://local_helper_test:local_helper_test@127.0.0.1:5432/local_helper_test
python tests/testdb.py create local_helper_test      # 连测试用的角色一起建；测试会清空它，见 docs/mac.md 第 3 步
python -m pytest -q
```

## 验证情况

在一台 4 核 Linux 机器上，用 PostgreSQL 16.15 和 pgvector 0.6.0：

- 31 项测试全部通过，都经过真实的 HTTP 接口和真实的数据库。
- 接口、投影器、邮件采集器作为三个独立进程一起运行过。
- 向量部分用一个仿 Ollama 的服务（独立进程，同样的 `/v1/embeddings` 格式，4096 维）走过一遍：
  旧库升级、按 1024 维建库、检索、模型服务关掉后检索退回关键词、常驻投影器隔 5/10/20 秒重试、服务开回来后自动补齐。
- 压力测试（`scripts/bench.py`）：

| 项目 | 结果 |
|---|---|
| 写入 535,408 条记录（其中位置数据 604,800 个点装在 1,008 条记录里） | 32.5 秒 |
| 三个投影器处理全部记录，产出 1,148,000 个采样点和 20,000 篇可检索文字 | 47.1 秒 |
| 50 万个心率点按小时求平均 | 76 毫秒 |
| 取某一天的原始心率点（17,280 个） | 21 毫秒 |
| 取某一小时的每秒定位点（3,600 个） | 28 毫秒 |
| 在 20,000 篇文字里检索两个词 | 22 毫秒 |
| 按编号精确检索 | 3 毫秒 |

在 Mac（M4，16 GB）上，用 PostgreSQL 18.7、pgvector 1.0.0、Python 3.13.18（2026-12-08）：

- 453 项测试全部通过（2026-12-09）。
- 接口、投影器用 launchd 常驻。
- 屏幕记录在真跑：Screenpipe 录屏，搬运器每 30 秒把 Screenpipe 库里用户的数据搬进总账：帧、压好的 MP4 段、界面元素、界面事件、它从 Claude 窗口里解析出的对话消息。屏幕上出现过的字和对话消息能搜到，每一帧的图能从 MP4 里取回（`/v1/frames/{seq}/image`）。Screenpipe 那边只留 7 天，`python -m collectors.screenpipe check` 逐表对账。
- 看图描述在真跑：每个屏幕片段一条，Windows 上的 Qwen 看截图写；这台模型优先给 local-helper 用，没加载或加载着别的型号就加载我们的，做完不卸载。2026-12-08 上线时 41 段用了 5 分 13 秒（含加载 68 秒），见 [docs/screen-capture.md](docs/screen-capture.md)。
- 每小时、每天的总结在真跑（2026-12-09 起）：同一台模型、同一个后台线程，按本地时间切，`/v1/summaries`、检索、秘书工具、每天一个日记文件 `docs/总结/YYYY-MM-DD.md`。
  口述备忘转出的文字也进总结：只有备忘的小时也总结，从备忘来的句子用「口述：」开头，日记里列出几点录了多长。
  改了总结的提示词就跑 `scripts/summary_eval.py`（真 Qwen，例子是编的：屏幕加备忘、只有备忘、没有备忘），见 [docs/screen-capture.md](docs/screen-capture.md)。
- 秘书在真跑：Qwen Code 通过 5 个只读工具（`local_helper/mcp_server.py`，登记在 `qwen-mcp.json`，只给 Qwen Code，Claude Code 不带）回答“我最近一小时在电脑上看了什么”，见 [docs/秘书.md](docs/秘书.md)。
- 秘书网关：代码和测试做完了（本机查资料 → Qwen 挑资料、改写、列实体 → 换成代号、发出前最后一查 → 云端大模型回答 → 边收边换回真名，每一轮留底在总账；`POST /v1/gateway/ask`、`GET /v1/gateway/turns`、`local-helper ask`、`local-helper preview`）。2026-12-09 按复查补了规范化、折叠匹配、正则、密钥规则表（gitleaks）、网址、换回只在链接外；本机的 Qwen 已在真数据上跑到发出前一步；云端还没接（等 key），见 [docs/秘书网关.md](docs/秘书网关.md)。
- 秘书 App 的入口：常驻在 127.0.0.1:8091（launchd `local-helper.secretary`）。加密层过了 RFC 9458 附录 A、分块 OHTTP 草案 08 附录 A 的例子和两份测试向量（Python 生成的、Swift 生成的）；参考客户端对着常驻的入口走过配对、hello、同步。没配云端的 key，每一轮只在本机答。推送只对着假的 APNs 走过（等 `.p8`），隧道还没接，见 [docs/秘书后台.md](docs/秘书后台.md)。
- 语音转文字：2026-12-09 装到正式环境，模型装好了（sherpa-onnx 2.0.3 + Qwen3-ASR-0.6B int8 + Silero VAD，全在这台 Mac 上跑）。编的音频一分钟 6–7 秒转完、内存峰值 2–3 GB、中文字错率 1.1%；正式库里还没有口述备忘（等 App 装到真机），见 [docs/语音转文字.md](docs/语音转文字.md)。
- 向量模型：Ollama 0.40.21 + `qwen3-embedding:0.6b`（1024 维）。`embed-check` 小测验 4/4，每秒约 4,700 字，见 [docs/local-embedding.md](docs/local-embedding.md)。

还没有真跑过的部分（Linux 和 Mac 上都没跑过；下面的“那里”指 Linux 那台机器）：

- 建表脚本里把时间序列表交给 TimescaleDB 分块和压缩的那一段（那里装不了 TimescaleDB；函数签名对照过 2.32.1 的源码）。没有 TimescaleDB 时它是一张普通表，上面的数字就是普通表的成绩。
- 连接真实邮箱的 IMAP 取信（用一个假邮箱对象测过取信和续传的逻辑）。
- OpenAI 的向量接口。

## 接下来

1. 屏幕记录（Mac）：Screenpipe + 搬运器已常驻，按片段建索引，截图长期只存 MP4 段，每段有一条看图描述，每小时、每天有总结。下一步是删除规则，见 [docs/screen-capture.md](docs/screen-capture.md)。
2. iPhone App：按 `docs/protocol.md` 实现发件箱和上传。
3. 提取器：把 kitinerary 和模型抽取各写成一个投影器，往 `events` 表里写。
