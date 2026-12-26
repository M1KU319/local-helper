# 用本地模型算向量

向量投影器把每段文字变成一串数（向量）。意思相近的文字，变出来的数也相近。
这样问“回国的航班”，也能找到写着“伦敦—北京 CA938 出票成功”的邮件。

现在的做法：向量模型跑在这台 Mac 上，用 Ollama + `qwen3-embedding:0.6b`。
这台 Mac 一直开着；Windows 上的聊天模型空闲一小时会卸载，而且那边不提供向量接口。

## 这台 Mac 上的做法

| 项 | 值 |
|---|---|
| Ollama | 0.40.21，Homebrew 装，`brew services` 登录时自动启动（launchd 标签 `sh.brew.ollama`） |
| 地址 | `http://127.0.0.1:11434`，只听本机 |
| 模型 | `qwen3-embedding:0.6b`：Qwen3-Embedding-0.6B，Q8_0，5.96 亿参数，文件 639 MB，1024 维（原本维度，不截短） |
| 模型文件 | `~/.ollama/models` |
| 日志 | `/opt/homebrew/var/log/ollama.log` |

装：

```bash
HOMEBREW_NO_ANALYTICS=1 brew install ollama
brew services start ollama
ollama pull qwen3-embedding:0.6b
```

`.env` 里写两行（维度用模型原本的 1024，不用设 `LOCAL_HELPER_EMBED_DIM`）：

```bash
LOCAL_HELPER_EMBED_URL=http://127.0.0.1:11434/v1
LOCAL_HELPER_EMBED_MODEL=qwen3-embedding:0.6b
```

改了 `.env` 要重启投影器和接口才生效：`launchctl kickstart -k gui/$(id -u)/local-helper.projector`（接口同理，见 [mac.md](mac.md) 第 6 步）。

启停：

- 停：`brew services stop ollama`（登录时也不再启动）
- 启：`brew services start ollama`
- 看状态：`brew services info ollama`；`ollama ps` 看模型加载了没有、占多少

## 实测（2026-12-08）

`local-helper embed-check` 的结果：

| 项 | 结果 |
|---|---|
| 连接 | 通，模型原本 1024 维，库里存 1024 维 |
| 小测验 | 4/4（含中文问题找中文、英文问题找英文和中文） |
| 速度 | 每秒 5.8～5.9 段（每段 800 字），约 4,700 字；全部跑在 GPU 上 |
| 补齐现有数据 | 库里约 186 万字，相邻两段重叠 100 字，实际要算 186 万 × 8 ÷ 7 ≈ 213 万字；213 万 ÷ 4,700 ≈ 450 秒，约 8 分钟 |
| 内存 | 模型加载后约 0.9 GB（其中 639 MB 是模型文件），`ollama ps` 报 1.0 GB |
| 卸载 | 空闲 5 分钟卸载（Ollama 默认，实测 21:32:43 最后一次请求，21:37:51 已卸载），卸载后只剩 `ollama serve`，约 15～35 MB；下次请求再加载 |

Qwen3-Embedding 要求查询前面加一句英文任务说明。程序看到模型名里有 `qwen3-embedding`，会自动加上，不用自己写。
其他会自动加前缀的模型：`multilingual-e5` 系列、`e5-mistral`、`nomic-embed-text`、`mxbai-embed-large`。

## 对模型的要求

换模型时看这五条：

| 要求 | 为什么 |
|---|---|
| 是**向量模型**（embedding 模型），不是聊天模型 | 聊天模型（比如 [Windows 上的 Qwen 35B](模型接口.md)）没练过“意思相近 → 数相近”，算出来的数不好用，还慢得多 |
| 懂中文和英文 | 邮件、笔记两种语言都有，问题和答案也可能不是同一种语言 |
| 一次至少能读约 1000 个词 | 每段最多 800 个字。中文差不多一个字一个词 |
| 不超过 2000 维，或者可以截短 | 向量索引最多支持 2000 维。超过的，只要模型支持截短（MRL），设 `LOCAL_HELPER_EMBED_DIM` 留前面的就行 |
| 能用 OpenAI 的 `/v1/embeddings` 格式访问 | Ollama、LM Studio、vLLM、llama.cpp、TEI 都支持 |

同一系列更大的：`qwen3-embedding:4b`（2560 维）、`qwen3-embedding:8b`（4096 维），都要设 `LOCAL_HELPER_EMBED_DIM=1024`。
不接云端：送去算向量的是原文。没设 `LOCAL_HELPER_EMBED_URL` 时接口、投影器直接报错（2026-12-09 去掉了退到 OpenAI 的那条路）。
服务需要密钥时，填 `LOCAL_HELPER_EMBED_KEY`。

## 换模型会发生什么

改了模型、维度、文档前缀或切段长度，重启投影器就行，其余自动：

1. 向量投影器发现设置变了，清空向量库；
2. 把向量列改成新的维度，重建索引；
3. 从日志开头重新算，补齐全部记录。

补齐期间检索照常。还没算到的记录只能按关键词找到；检索结果里的 `vector.behind` 显示还差多少条。

算过的向量按模型分别存在缓存里。换回以前用过的模型，一段也不用重算。
原始数据（日志和文件）不受任何影响。

## Ollama 停了会怎样

- **检索**：自动只按关键词找。结果里 `vector.status` 是 `unavailable`，`detail` 写着原因。连模型最多等 5 秒；连不上之后的 30 秒里，检索不再去试，直接按关键词找。
- **新数据**：照常收下，照常进全文检索和时间序列。向量投影器原地等着，隔 5 秒、10 秒、20 秒……最多 5 分钟再试一次。原因写在 `local-helper status` 里这个投影器的 `last_error`。
- **Ollama 回来以后**：自动补上落下的，`last_error` 清空。一次问到一半断了，算好的留着，下一次只问还差的。
- **等到头也没答完（超时）**：这一次就停，别的投影器接着跑，不陪着等；下一次把那一批一段一段地问。单独问也超时的，再下一次先送一段一样长的固定的话：
  那个答得完、它还是超时，就是这一段算不出（下一节）；那个也超时，是服务慢，原地等着，好了自己补齐。
- **等向量的时候**：删除、收件不等它。

## 有一段字算不出向量

模型不收这段字（400、413、422）、一算它就出错（500）、单独问它也超时，再问一次还是这样，换一段固定的话又算得出：只有这一段没有向量，按意思找不到它，按关键词照样找得到。
别的都照常。`local-helper status` 里 `vectors` 的 `errors` 是有几条记录这样，原因在 `projection_errors`。
换了模型、修好了以后要再试：`local-helper replay vectors`，算过的都在缓存里，不重算。

## 全部设置

| 环境变量 | 不设时 | 作用 |
|---|---|---|
| `LOCAL_HELPER_EMBED_URL` | 不算向量 | 向量服务的地址，写到 `/v1` 为止 |
| `LOCAL_HELPER_EMBED_KEY` | 不带密钥 | 服务要密钥时才填 |
| `LOCAL_HELPER_EMBED_MODEL` | `text-embedding-3-small` | 模型名，照服务里的写 |
| `LOCAL_HELPER_EMBED_DIM` | 用模型原本的维度 | 只留前 N 个数。超过 2000 维的模型必须设 |
| `LOCAL_HELPER_EMBED_QUERY_PREFIX` | 按模型名自动选 | 查询前面加的话。换行写成 `\n`；设成空就是不加 |
| `LOCAL_HELPER_EMBED_DOC_PREFIX` | 按模型名自动选 | 文档前面加的话 |
| `LOCAL_HELPER_EMBED_BATCH` | 64 | 一次送几段给模型 |
| `LOCAL_HELPER_EMBED_TIMEOUT` | 120 | 一次请求最多等几秒 |
| `LOCAL_HELPER_CHUNK_CHARS` | 800 | 每段几个字。模型一次读不了这么多时调小 |
| `LOCAL_HELPER_CHUNK_OVERLAP` | 100 | 相邻两段重叠几个字，免得一句话被切断后两边都找不到 |
