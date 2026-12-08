# datahub

个人数据记录系统（“外部大脑”）。所有设备的数据从一个入口进来，写进一本只增不改的总账，
再由投影器分发到各个专用存储（全文、向量、时间序列、事件）。最终给一个 AI 秘书查资料、回答问题用。

## 规则

- 总账（`records`）只增不改。原始文件按 SHA-256 存进文件库，同一个文件只存一份。
- 所有索引都由投影器从总账算出来，随时可以清空重算。改了投影逻辑就升投影器的版本号，会自动重放。
- 每个读接口都返回 `freshness`：数据截至什么时候。
- 宁可多记：原始数据全留；去重、描述、总结放在投影器里做。不要“以后再加”，要一开始就记全。
- 文档和给用户看的说明，用简单的中文写，算数用简单的乘除。

## 跑测试

需要带 pgvector 的 PostgreSQL，装法见 [docs/mac.md](docs/mac.md)。

```bash
. .venv/bin/activate
export DATAHUB_TEST_DSN=postgresql://datahub:datahub@127.0.0.1:5432/datahub_test
python -m pytest -q
```

测试走真实的 HTTP 接口和真实的数据库，会清空 `DATAHUB_TEST_DSN` 指向的库。

## 目录

| 位置 | 是什么 |
|---|---|
| `datahub/api.py` | 收件和查询接口 |
| `datahub/ingest.py` | 收件：校验、写总账、登记文件 |
| `datahub/projections/` | 投影器框架和各个投影器 |
| `datahub/query.py` | 检索、时间线、状态 |
| `datahub/embedder.py` | 向量模型客户端（任何 OpenAI 格式的接口） |
| `datahub/sql/` | 建表和升级脚本，按编号执行 |
| `collectors/` | 采集器（现在有邮件） |
| `docs/protocol.md` | 上传协议，各类数据的填法 |
| `docs/local-embedding.md` | 接本地向量模型 |
| `docs/mac.md` | 在 Mac 上跑起来 |
| `docs/screen-capture.md` | 屏幕记录的实测数字和计划 |

## 现在做到哪了

- 已有：收件接口、文件库、四个投影器、邮件采集器、检索（关键词 + 按意思）、状态。
  在 Linux 上 31 项测试全部通过；Docker 和 Mac 上都还没真跑过。
- 下一步：屏幕记录。用户用 Mac，一块 2K（2560×1440）屏。按 [docs/screen-capture.md](docs/screen-capture.md) 第三节的顺序做。
