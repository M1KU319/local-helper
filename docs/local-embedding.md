# 用本地模型算向量

向量投影器把每段文字变成一串数（向量）。意思相近的文字，变出来的数也相近。
这样问“回国的航班”，也能找到写着“伦敦—北京 CA938 出票成功”的邮件。

算这串数的模型可以是 OpenAI 的，也可以是你自己电脑上跑的。

## 对模型的要求

参数多少没有硬性要求。0.6B 的小模型就能用，越大越准，也越慢。真正的要求是下面五条：

| 要求 | 为什么 |
|---|---|
| 是**向量模型**（embedding 模型），不是聊天模型 | 向量模型专门练过“意思相近 → 数相近”。聊天模型（比如 [Windows 上的 Qwen 35B](模型接口.md)）没练过这个，算出来的数不好用，还慢得多 |
| 懂中文和英文 | 邮件、笔记两种语言都有，问题和答案也可能不是同一种语言 |
| 一次至少能读约 1000 个词 | 每段最多 800 个字。中文差不多一个字一个词 |
| 每段变成的数不超过 2000 个（2000 维），或者可以截短 | 向量索引最多支持 2000 维。超过的，只要模型支持截短（MRL），设 `LOCAL_HELPER_EMBED_DIM` 留前面的就行 |
| 能用 OpenAI 的 `/v1/embeddings` 格式访问 | Ollama、LM Studio、vLLM、llama.cpp、TEI 都支持 |

## 推荐的模型

| 模型 | 参数 | 原本维度 | `LOCAL_HELPER_EMBED_DIM` | Ollama 里的名字 |
|---|---|---|---|---|
| Qwen3-Embedding-8B | 8B | 4096 | 必须设：1024 或 2000 | `qwen3-embedding:8b`（Q4_K_M 约 4.7 GB） |
| Qwen3-Embedding-4B | 4B | 2560 | 必须设：1024 或 2000 | `qwen3-embedding:4b` |
| Qwen3-Embedding-0.6B | 0.6B | 1024 | 不用设 | `qwen3-embedding:0.6b`（Q8_0 约 639 MB） |
| BGE-M3 | 0.57B | 1024 | 不用设 | `bge-m3` |

能跑 35B 聊天模型的机器，跑 `qwen3-embedding:8b` 很轻松，就用它，维度设 1024。

维度设多少：1024 维每段占 4 KB，2000 维占 8 KB。截短会损失一点点准确度，换来一半的空间。
拿不准就先用 1024。以后想换，改一下设置就行（见下面“换模型”）。

Qwen3-Embedding 要求查询前面加一句英文任务说明。程序看到模型名里有 `qwen3-embedding`，会自动加上，不用自己写。
其他会自动加前缀的模型：`multilingual-e5` 系列、`e5-mistral`、`nomic-embed-text`、`mxbai-embed-large`。

## 三步接上（以 Ollama 为例）

**1. 在有显卡的机器上装 Ollama，下载模型**

```bash
ollama pull qwen3-embedding:8b
```

**2. 在 local-helper 的 `.env` 里写三行**

```bash
LOCAL_HELPER_EMBED_URL=http://host.docker.internal:11434/v1
LOCAL_HELPER_EMBED_MODEL=qwen3-embedding:8b
LOCAL_HELPER_EMBED_DIM=1024
```

地址怎么写，看模型在哪台机器上：

| 模型在哪儿 | `LOCAL_HELPER_EMBED_URL` | 还要做什么 |
|---|---|---|
| 和 local-helper 同一台 Mac 或 Windows | `http://host.docker.internal:11434/v1` | 不用 |
| 和 local-helper 同一台 Linux | `http://host.docker.internal:11434/v1` | Ollama 默认只接本机的请求，容器连不进去：让它监听所有网卡（`OLLAMA_HOST=0.0.0.0`），并确认防火墙不对外开放 11434 端口 |
| 另一台电脑（比如有显卡的台式机） | `http://<那台电脑的 Tailscale 地址>:11434/v1` | 那台电脑上同样设 `OLLAMA_HOST=0.0.0.0`；两台机器用 Tailscale 连成私有网络，不要把端口开到公网 |
| Linux 服务器上用 Docker 跑 Ollama | `http://ollama:11434/v1` | `docker compose --profile ollama up -d`，再 `docker compose exec ollama ollama pull qwen3-embedding:8b`。有 NVIDIA 显卡时，按 `docker-compose.yml` 里的注释打开显卡 |

**3. 重启，先试一下**

```bash
docker compose up -d
docker compose exec worker local-helper embed-check
```

`embed-check` 会告诉你：

- 连不连得上，模型原本几维、库里存几维
- 一个小测验：4 段文字、4 个问题（有的跨中英文），看每个问题能不能找到对的那段
- 你的机器每秒能算多少字，以及把库里现有的文字全算一遍要多久

没问题就不用再管了：向量投影器会自己从日志开头把以前的记录全部补齐。

## 其他服务

都用 OpenAI 的格式，只是地址和模型名的写法不同。按各自的说明打开 embedding 模式：

| 服务 | `LOCAL_HELPER_EMBED_URL` | `LOCAL_HELPER_EMBED_MODEL` |
|---|---|---|
| Ollama | `http://<机器>:11434/v1` | `qwen3-embedding:8b` |
| LM Studio | `http://<机器>:1234/v1` | 界面里显示的模型名 |
| vLLM | `http://<机器>:8000/v1` | `Qwen/Qwen3-Embedding-8B` |
| llama.cpp 的 `llama-server` | `http://<机器>:<端口>/v1` | 随便写（它只加载一个模型） |
| OpenAI | 不用设，只设 `OPENAI_API_KEY` | `text-embedding-3-small`（1536 维） |

服务需要密钥时，填 `LOCAL_HELPER_EMBED_KEY`。`OPENAI_API_KEY` 只会发给 OpenAI，不会发给你设的其他地址。

## 换模型会发生什么

改了模型、维度、文档前缀或切段长度，重启 worker 就行，其余自动：

1. 向量投影器发现设置变了，清空向量库；
2. 把向量列改成新的维度，重建索引；
3. 从日志开头重新算，补齐全部记录。

补齐期间检索照常。还没算到的记录只能按关键词找到；检索结果里的 `vector.behind` 显示还差多少条。

算过的向量按模型分别存在缓存里。换回以前用过的模型，一段也不用重算。
原始数据（日志和文件）不受任何影响。

## 放模型的电脑关机了会怎样

- **检索**：自动只按关键词找。结果里 `vector.status` 是 `unavailable`，`detail` 写着原因。连模型最多等 5 秒；连不上之后的 30 秒里，检索不再去试，直接按关键词找，不让人干等。
- **新数据**：照常收下，照常进全文检索和时间序列。向量投影器原地等着，隔 5 秒、10 秒、20 秒……最多 5 分钟再试一次。原因写在 `local-helper status` 里这个投影器的 `last_error`。
- **开机以后**：自动补上关机期间落下的，`last_error` 清空。

## 要等多久

```
要等的时间 ≈ 库里的字数 ÷ 每秒能算的字数
```

比如库里有 5000 万字，模型每秒算 5000 字：5000 万 ÷ 5000 = 1 万秒，约 2.8 小时。
两个数都是假设的。你的真实数字，`local-helper embed-check` 会量出来并替你算好。
只有第一次要等。以后每天新增的文字很少，几乎不花时间。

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
| `LOCAL_HELPER_EMBED_TIMEOUT` | 120 | 一次请求最多等几秒。用 CPU 跑大模型时调大 |
| `LOCAL_HELPER_CHUNK_CHARS` | 800 | 每段几个字。模型一次读不了这么多时调小 |
| `LOCAL_HELPER_CHUNK_OVERLAP` | 100 | 相邻两段重叠几个字，免得一句话被切断后两边都找不到 |
| `OPENAI_API_KEY` | | 没设 `LOCAL_HELPER_EMBED_URL` 时，用它接 OpenAI |

## 那台能跑 35B 的机器还能干什么

聊天模型不适合算向量，但很适合做这两件事（以后接上）：

- **提取器**：读邮件和截图，把航班、订单、日程抽成固定的字段，写进事件存储。
- **秘书本身**：用 `/v1/status`、`/v1/search`、`/v1/records/{seq}` 这几个只读接口查资料、回答问题。

Ollama、LM Studio、vLLM 也用 OpenAI 的格式提供聊天接口，接法和这里一样。
