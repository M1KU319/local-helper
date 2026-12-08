# 在 Mac 上跑起来

有两种方式，选一种就行：

- **方式一：用 Docker Desktop。** 最省事，数据库、接口、投影器一条命令全起来。
- **方式二：不用 Docker。** 用 Homebrew 装数据库，直接在 Mac 上跑。以后屏幕采集程序本来就要直接跑在 Mac 上（要录屏权限），所以这种方式调试起来更顺手。

> 说明：这个项目是在一台 Linux 云服务器上写的，那里 31 项测试全部通过。
> 但那里没有 Docker，也没有 Mac，所以下面两种方式都**还没有在 Mac 上真跑过**。
> 哪一步报错，把报错原样贴给 Claude 就行。

## 方式一：Docker Desktop

先装好 [Docker Desktop](https://www.docker.com/products/docker-desktop/)（或者 OrbStack），然后：

```bash
cd local-helper
cp .env.example .env            # 打开 .env，把 POSTGRES_PASSWORD 改成别的（只用字母和数字）
docker compose up -d --build    # 第一次要下载镜像，几分钟
docker compose exec api datahub status
```

- 接口地址：`http://127.0.0.1:8080`
- 文件存在 `./data/archive`；数据库存在 Docker 的 `pgdata` 卷里。
- 向量模型：在 Mac 上直接装 [Ollama](https://ollama.com) 应用（Docker 里用不了 Mac 的显卡），
  `.env` 里写 `DATAHUB_EMBED_URL=http://host.docker.internal:11434/v1`。详见 [local-embedding.md](local-embedding.md)。

## 方式二：不用 Docker

**1. 装 Python 和数据库**

需要 Python 3.11 或更新（Mac 自带的 `python3` 通常太旧），和带 pgvector 的 PostgreSQL。

```bash
brew install python@3.13 postgresql@17 pgvector
brew services start postgresql@17
```

> 这几个包名在云服务器上没法核对。如果后面 `CREATE EXTENSION vector` 报错，
> 运行 `brew info pgvector`，看它支持哪个版本的 PostgreSQL，换装那个版本。

**2. 建数据库用户和库**

Homebrew 装的 PostgreSQL，默认用你的 Mac 用户名就能登录：

```bash
psql postgres -c "CREATE ROLE datahub LOGIN SUPERUSER PASSWORD 'datahub';"
createdb -O datahub datahub         # 正式用的库
createdb -O datahub datahub_test    # 跑测试用的库（测试会清空它）
```

**3. 装项目，跑测试**

```bash
cd local-helper
python3.13 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
export DATAHUB_TEST_DSN=postgresql://datahub:datahub@127.0.0.1:5432/datahub_test
python -m pytest -q                 # 应该是 31 passed
```

**4. 写设置文件**

```bash
cp .env.example .env
```

打开 `.env`，在最后加上：

```bash
DATAHUB_DSN=postgresql://datahub:datahub@127.0.0.1:5432/datahub
DATAHUB_BLOB_DIR=./data/archive
# 用 Mac 上的 Ollama 算向量时：
# DATAHUB_EMBED_URL=http://127.0.0.1:11434/v1
# DATAHUB_EMBED_MODEL=qwen3-embedding:8b
# DATAHUB_EMBED_DIM=1024
```

`.env` 不会被提交到 git（已经写在 `.gitignore` 里），密钥可以放这里。

**5. 启动**

每开一个终端窗口，先进项目目录，运行这两行，把设置读进来：

```bash
. .venv/bin/activate
set -a; . ./.env; set +a
```

然后：

```bash
datahub migrate                     # 建表（以后升级也跑这个）
# 窗口一：收件和查询接口
uvicorn --factory datahub.api:create_app --host 127.0.0.1 --port 8080
# 窗口二：投影器（把总账喂给全文、向量、时间序列、事件各个存储）
datahub project --watch
# 随时看状态
datahub status
```

## Mac 睡着了会怎样

Mac 睡眠时，服务器也跟着停。

- 屏幕采集程序和以后的 iPhone App 都按协议先把数据存在本机，服务器回来后再补传，不丢。
- 邮件采集器下次运行时，从上次停下的地方接着收。

以后想换到一台一直开着的机器（迷你主机、NAS）：把数据库导出（`pg_dump`），
连同 `data` 文件夹一起拷过去。代码一行不用改。
