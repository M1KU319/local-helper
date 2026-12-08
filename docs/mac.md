# 在 Mac 上跑起来

有两种方式，选一种就行：

- **方式一：用 Docker Desktop。** 最省事，数据库、接口、投影器一条命令全起来。
- **方式二：不用 Docker。** 用 Homebrew 装数据库，直接在 Mac 上跑。屏幕记录（Screenpipe）本来就要直接跑在 Mac 上（要录屏权限），所以这种方式更顺手。

> 现在用的是**方式二**。2026-12-08 在这台 Mac（M4，16 GB）上照着跑通了：
> PostgreSQL 18.7 + pgvector 1.0.0 + Python 3.13.18，33 项测试全部通过，建表、接口、投影器都真跑过。
> 方式一（Docker）**还没有真跑过**。
> 接口、投影器、Screenpipe 和它的搬运器都由 launchd 常驻（第 6、7 步），关掉终端也不停。

## 方式一：Docker Desktop

先装好 [Docker Desktop](https://www.docker.com/products/docker-desktop/)（或者 OrbStack），然后：

```bash
cd local-helper
cp .env.example .env            # 打开 .env，把 POSTGRES_PASSWORD 改成别的（只用字母和数字）
docker compose up -d --build    # 第一次要下载镜像，几分钟
docker compose exec api local-helper status
```

- 接口地址：`http://127.0.0.1:8080`
- 文件存在 `./data/archive`；数据库存在 Docker 的 `pgdata` 卷里。
- 向量模型：在 Mac 上直接装 [Ollama](https://ollama.com) 应用（Docker 里用不了 Mac 的显卡），
  `.env` 里写 `LOCAL_HELPER_EMBED_URL=http://host.docker.internal:11434/v1`。详见 [local-embedding.md](local-embedding.md)。

## 方式二：不用 Docker

**1. 装 Python 和数据库**

需要 Python 3.11 或更新（Mac 自带的 `python3` 通常太旧），和带 pgvector 的 PostgreSQL。

```bash
brew install python@3.13 postgresql@18 pgvector
brew services start postgresql@18      # 以后开机登录时自动启动
```

> PostgreSQL 要装 18：Homebrew 里的 pgvector 1.0.0 只配 18 和 19，装 17 会找不到 `vector` 扩展。
> 以后如果 `CREATE EXTENSION vector` 报错，运行 `brew list pgvector`，看它带的是哪几个版本的文件。

**2. 建数据库用户和库**

Homebrew 装的 PostgreSQL，默认用你的 Mac 用户名就能登录：

```bash
psql postgres -c "CREATE ROLE local_helper LOGIN SUPERUSER PASSWORD 'local_helper';"
createdb -O local_helper local_helper         # 正式用的库
createdb -O local_helper local_helper_test    # 跑测试用的库（测试会清空它）
```

**3. 装项目，跑测试**

```bash
cd local-helper
python3.13 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
export LOCAL_HELPER_TEST_DSN=postgresql://local_helper:local_helper@127.0.0.1:5432/local_helper_test
python -m pytest -q                 # 应该是 33 passed
```

**4. 写设置文件**

```bash
cp .env.example .env
```

打开 `.env`，在最后加上：

```bash
LOCAL_HELPER_DSN=postgresql://local_helper:local_helper@127.0.0.1:5432/local_helper
LOCAL_HELPER_BLOB_DIR=./data/archive
# 用 Mac 上的 Ollama 算向量时：
# LOCAL_HELPER_EMBED_URL=http://127.0.0.1:11434/v1
# LOCAL_HELPER_EMBED_MODEL=qwen3-embedding:8b
# LOCAL_HELPER_EMBED_DIM=1024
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
local-helper migrate                     # 建表（以后升级也跑这个）
# 窗口一：收件和查询接口（这台 Mac 的 8080 被别的项目占着，所以用 8090）
uvicorn --factory local_helper.api:create_app --host 127.0.0.1 --port 8090
# 窗口二：投影器（把总账喂给全文、向量、时间序列、事件各个存储）
local-helper project --watch
# 随时看状态
local-helper status
```

**6. 常驻运行（launchd）**

接口、投影器、Screenpipe 搬运器做成三个 LaunchAgent：登录后自动启动，退出了自动重启，关掉终端也不停。
配置的源文件在 `launchd/`，里面的 `@REPO@` 在装的时候换成项目目录。搬运器要先装好 Screenpipe（第 7 步）。

装（在项目目录里运行）：

```bash
mkdir -p data/logs && for f in launchd/*.plist; do sed "s#@REPO@#$PWD#g" $f > ~/Library/LaunchAgents/${f#launchd/} && launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/${f#launchd/}; done
```

卸：

```bash
for f in launchd/*.plist; do launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/${f#launchd/}; rm ~/Library/LaunchAgents/${f#launchd/}; done
```

| 任务 | 跑的是什么 | 日志 |
|---|---|---|
| `local-helper.api` | 接口，127.0.0.1:8090 | `data/logs/api.log` |
| `local-helper.projector` | `local-helper project --watch` | `data/logs/projector.log` |
| `local-helper.screenpipe` | 搬运器 `python -m collectors.screenpipe` | `data/logs/screenpipe.log` |

- 看一个任务的状态：`launchctl print gui/$(id -u)/local-helper.api | grep -E 'state|pid|last exit'`
- 停一个 / 再启动：`launchctl bootout gui/$(id -u)/local-helper.api`，`launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local-helper.api.plist`
- 改了代码后重启一个：`launchctl kickstart -k gui/$(id -u)/local-helper.api`
- 三个任务都直接启动 Python，由 python-dotenv（随 `uvicorn[standard]` 装上）读 `.env`，不经过 shell：
  项目在“桌面”文件夹里，系统不让 launchd 启动的 `/bin/sh` 读桌面；Python 在这台 Mac 上已经有“桌面文件夹”权限。
- 装的时候系统会通知“python can run in the background”。这些任务在“系统设置 → 通用 → 登录项与扩展”里，关掉开关就不再启动。

**7. 屏幕记录：Screenpipe**

截图、去掉没变的、识别文字都交给 [Screenpipe](https://github.com/screenpipe/screenpipe)（命令行版）。
local-helper 这边只有一个很薄的搬运器（`collectors/screenpipe.py`），把 Screenpipe 记下的每一帧搬进总账。

- 版本：命令行版 0.4.58，来自官方仓库的发布页 `cli-latest`（`screenpipe-0.4.58-aarch64-apple-darwin.tar.gz`，
  SHA-256 和 GitHub 上标的一致，Developer ID 签名 `URFF7QHPUR`）。Homebrew 里的 screenpipe 是 0.2.13，已停用。
- 许可证：Screenpipe Commercial License（源码公开，个人非商业用免费；官方编译好的版本另按 https://screenpi.pe/terms ）。

装：

```bash
HOMEBREW_NO_ANALYTICS=1 brew install ffmpeg
mkdir -p ~/.local/screenpipe && curl -L https://github.com/screenpipe/screenpipe/releases/download/cli-latest/screenpipe-0.4.58-aarch64-apple-darwin.tar.gz | tar -xz -C ~/.local/screenpipe
# Screenpipe 在自己旁边找 ffmpeg；找不到会自己去网上下载，所以指向 Homebrew 的
ln -sf /opt/homebrew/bin/ffmpeg ~/.local/screenpipe/bin/ffmpeg && ln -sf /opt/homebrew/bin/ffprobe ~/.local/screenpipe/bin/ffprobe
# 用它自带的命令装成 LaunchAgent（写 ~/Library/LaunchAgents/com.screenpipe.agent.plist）；改参数就再运行一次这条
~/.local/screenpipe/bin/screenpipe service install --record-args "--disable-audio --disable-telemetry --language chinese --language english --video-quality max --retention-days 7 --retention-mode media --disable-snapshot-compaction --ignored-windows Passwords:: --ignored-windows Keychain::"
```

| 参数 | 作用 |
|---|---|
| `--disable-audio`、`--disable-telemetry` | 只录屏幕，不录音；不发统计 |
| `--language chinese --language english` | 识别中文和英文 |
| `--video-quality max` | 截图按屏幕原尺寸存（2560×1440）。默认 `balanced` 会缩到宽 1920 |
| `--retention-days 7 --retention-mode media` | 截图只留 7 天（给搬运器补传的余量），过期删图；数据库里的字和时间线不删 |
| `--disable-snapshot-compaction` | 不把 JPEG 压进 MP4。Homebrew 的 ffmpeg 9.1 去掉了 `-vsync`，Screenpipe 从 MP4 里取不出帧，搬运器补传会失败 |
| `--ignored-windows Passwords::`、`Keychain::` | 不录“密码”App 和“钥匙串访问”。`App::` 只按 App 名匹配；参数里不能有空格（它按空格切参数） |

- 设了不录的窗口后，截图那一刻画面正在变，Screenpipe 会扣下这张截图，只存字（日志里是 `window-filtered screenshot withheld`）。
  搬运器把这种帧照样搬进总账，只是没有图。
- `/Applications` 里没有第三方密码管理器。装了 1Password、Bitwarden 等，就照样加一个 `--ignored-windows 名字::`。
- 确认生效：日志里有 `Starting vision recording for monitor 3 (2560x1440)` 和 `local retention auto-enabled (7 days, mode=Media)`；
  `curl -H "Authorization: Bearer $SCREENPIPE_TOKEN" http://127.0.0.1:3030/retention/status` 返回 `"enabled":true,"retention_days":7`。

把 Screenpipe 本机接口的令牌和 local-helper 的写令牌加到 `.env` 末尾，再装第 6 步的搬运器：

```bash
~/.local/screenpipe/bin/screenpipe auth token          # Screenpipe 本机接口的令牌
local-helper token --name screenpipe --scopes write     # local-helper 的写令牌
# .env 里加这三行
LOCAL_HELPER_URL=http://127.0.0.1:8090
LOCAL_HELPER_TOKEN=lh_...
SCREENPIPE_TOKEN=...
```

启停：

- 停：`launchctl bootout gui/$(id -u)/com.screenpipe.agent`
- 启：`launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.screenpipe.agent.plist`
- 卸：`~/.local/screenpipe/bin/screenpipe service uninstall`
- 看状态：`~/.local/screenpipe/bin/screenpipe status`；接口 `http://127.0.0.1:3030`（只听本机）

数据放在 `~/.screenpipe/`：

| 位置 | 是什么 |
|---|---|
| `~/.screenpipe/data/data/<日期>/<毫秒>_m<显示器>.jpg` | 截图（JPEG，2560×1440，质量 80），留 7 天 |
| `~/.screenpipe/data/data/<日期>/compact_monitor_3_*.mp4` | 2026-12-08 20:26–20:50 的 68 帧（关掉压缩前压的），7 天后删 |
| `~/.screenpipe/storage/<编号>/index.sqlite` 和 `payloads/` | 数据库：每帧的时间、App、窗口、网址、文字、界面元素和位置（SQLite + Parquet），一直留着 |
| `~/.screenpipe/screenpipe.<日期>.0.log` | 日志 |

系统权限（只能自己在“系统设置 → 隐私与安全性”里打开），都给 `/Users/li/.local/screenpipe/bin/screenpipe`：

| 权限 | 干什么用 | 没有会怎样 |
|---|---|---|
| 录屏与系统录音 | 截图 | 不截图；打开后它自己发现，不用重启 |
| 辅助功能 | 直接从 App 里读字（比识别准），读窗口标题 | 只靠识别图里的字 |

麦克风不用给（已关掉录音）。

## Mac 睡着了会怎样

Mac 睡眠时，服务器也跟着停。

- Screenpipe 的截图本来就存在本机（`~/.screenpipe`，留 7 天），搬运器醒来后从书签接着搬，不丢。
- 以后的 iPhone App 按协议先把数据存在手机上，服务器回来后再补传。
- 邮件采集器下次运行时，从上次停下的地方接着收。

以后想换到一台一直开着的机器（迷你主机、NAS）：把数据库导出（`pg_dump`），
连同 `data` 文件夹一起拷过去。代码一行不用改。
