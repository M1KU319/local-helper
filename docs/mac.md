# 在 Mac 上跑起来

全部直接跑在 Mac 上：Homebrew 装数据库和 Ollama，项目用 Python 虚拟环境。

> 2026-12-08 在这台 Mac（M4，16 GB）上照着跑通了：
> PostgreSQL 18.7 + pgvector 1.0.0 + Python 3.13.18，39 项测试全部通过，建表、接口、投影器都真跑过。
> 接口、投影器、秘书 App 的入口、Screenpipe 和它的搬运器都由 launchd 常驻（第 6、7 步），Ollama 由 `brew services` 常驻（第 8 步），关掉终端也不停。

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
python -m pytest -q                 # 应该是 89 passed（测试要用 ffmpeg，第 7 步装）
```

**4. 写设置文件**

```bash
cp .env.example .env
```

里面已经写好数据库、文件库、向量模型（第 8 步的 Ollama）和看图模型（Windows 上的 Qwen，见 [模型接口.md](模型接口.md)）的地址。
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

接口、投影器、秘书 App 的入口、Screenpipe 搬运器做成四个 LaunchAgent：登录后自动启动，退出了自动重启，关掉终端也不停。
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
| `local-helper.projector` | `local-helper project --watch`（含看图描述的后台活） | `data/logs/projector.log` |
| `local-helper.screenpipe` | 搬运器 `python -m collectors.screenpipe` | `data/logs/screenpipe.log` |
| `local-helper.secretary` | 秘书 App 的入口，127.0.0.1:8091（见 [秘书后台.md](秘书后台.md)） | `data/logs/secretary.log` |

- 看一个任务的状态：`launchctl print gui/$(id -u)/local-helper.api | grep -E 'state|pid|last exit'`
- 停一个 / 再启动：`launchctl bootout gui/$(id -u)/local-helper.api`，`launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local-helper.api.plist`。停完要等它注销了再启动（`launchctl print gui/$(id -u)/local-helper.api` 报找不到），起早了报 `Bootstrap failed: 5`。
- 改了代码后重启一个：`launchctl kickstart -k gui/$(id -u)/local-helper.api`
- 这几个任务都直接启动 Python，由 python-dotenv（随 `uvicorn[standard]` 装上）读 `.env`，不经过 shell：
  项目在“桌面”文件夹里，系统不让 launchd 启动的 `/bin/sh` 读桌面；Python 在这台 Mac 上已经有“桌面文件夹”权限。
- 接口（读图）、投影器（看图描述取帧、缩图）和搬运器（读 MP4 的宽高）要调 Homebrew 的 ffmpeg / ffprobe：三个配置里都把 `PATH` 设成先找 `/opt/homebrew/bin`
  （launchd 默认只给 `/usr/bin:/bin:/usr/sbin:/sbin`）。改了 `.plist` 要先 `bootout` 再 `bootstrap` 才生效，`kickstart` 不重读配置。
- Cloudflare 隧道（`launchd/tunnel/`）不在上面那条命令里：等隧道建好再装，见 [秘书后台.md](秘书后台.md)。
- 装的时候系统会通知“python can run in the background”。这些任务在“系统设置 → 通用 → 登录项与扩展”里，关掉开关就不再启动。

**7. 屏幕记录：Screenpipe**

截图、去掉没变的、识别文字都交给 [Screenpipe](https://github.com/screenpipe/screenpipe)（命令行版）。
local-helper 这边只有一个很薄的搬运器（`collectors/screenpipe.py`），把 Screenpipe 库里用户的数据（帧、MP4 段、界面元素、界面事件、解析出的对话和文档）搬进总账。Screenpipe 只留 7 天，总账一直留。

- 版本：命令行版 0.4.58，来自官方仓库的发布页 `cli-latest`（`screenpipe-0.4.58-aarch64-apple-darwin.tar.gz`，
  SHA-256 和 GitHub 上标的一致，Developer ID 签名 `URFF7QHPUR`）。Homebrew 里的 screenpipe 是 0.2.13，已停用。
- 许可证：Screenpipe Commercial License（源码公开，个人非商业用免费；官方编译好的版本另按 https://screenpi.pe/terms ）。

装：

```bash
HOMEBREW_NO_ANALYTICS=1 brew install ffmpeg
mkdir -p ~/.local/screenpipe && curl -L https://github.com/screenpipe/screenpipe/releases/download/cli-latest/screenpipe-0.4.58-aarch64-apple-darwin.tar.gz | tar -xz -C ~/.local/screenpipe
# Screenpipe 在自己旁边找 ffmpeg；找不到会自己去网上下载，所以指向 Homebrew 的
ln -sf /opt/homebrew/bin/ffmpeg ~/.local/screenpipe/bin/ffmpeg && ln -sf /opt/homebrew/bin/ffprobe ~/.local/screenpipe/bin/ffprobe
# 用它自带的命令装成 LaunchAgent（写 ~/Library/LaunchAgents/com.screenpipe.agent.plist 并启动）；改参数就再运行一次这条
~/.local/screenpipe/bin/screenpipe service install --record-args "--disable-audio --disable-telemetry --language chinese --language english --video-quality max --retention-days 7 --retention-mode all --ignored-windows Passwords:: --ignored-windows Keychain::"
```

| 参数 | 作用 |
|---|---|
| `--disable-audio`、`--disable-telemetry` | 只录屏幕，不录音；不发统计 |
| `--language chinese --language english` | 识别中文和英文 |
| `--video-quality max` | 截图按屏幕原尺寸存（2560×1440），压 MP4 用最高画质（HEVC `-q:v 85`）。默认 `balanced` 会缩到宽 1920 |
| `--retention-days 7 --retention-mode all` | Screenpipe 那边全部只留 7 天：帧、字、界面元素、界面事件、解析、图都删（7 天是给搬运器补传的余量）。取值有 `media`（只删图）、`lean`（再删界面元素、界面事件）、`all`。2026-12-09 对账对平后从 `media` 改成 `all` |
| `--ignored-windows Passwords::`、`Keychain::` | 不录“密码”App 和“钥匙串访问”。`App::` 只按 App 名匹配；参数里不能有空格（它按空格切参数） |

- JPEG 压进 MP4（snapshot compaction）开着：截图放满 10 分钟后压成 MP4 段，删掉 JPEG，搬运器把 MP4 段搬进文件库。
  Screenpipe 自己从 MP4 取帧要用 ffmpeg 的 `-vsync`，Homebrew 的 ffmpeg 9.1 没有这个参数，所以它的 `/frames/{编号}` 对压过的帧取不出图；
  local-helper 自己调 ffmpeg 取，不靠它。
- 命令行参数会写进 `~/.screenpipe/store.bin`（`settings` 里），去掉参数不会恢复默认。2026-12-08 22:11 打开压缩时，
  先停 Screenpipe，把里面的 `"disableSnapshotCompaction": true` 改成 `false`，再运行上面那条 `service install`。
  确认：日志里有 `snapshot compaction worker started` 和 `snapshot compaction encoder: hevc_videotoolbox (hardware)`。
- 设了不录的窗口后，截图那一刻画面正在变，Screenpipe 会扣下这张截图，只存字（日志里是 `window-filtered screenshot withheld`）。
  搬运器把这种帧照样搬进总账，只是没有图。
- `/Applications` 里没有第三方密码管理器。装了 1Password、Bitwarden 等，就照样加一个 `--ignored-windows 名字::`。
- 确认生效：日志里有 `Starting vision recording for monitor 3 (2560x1440)` 和 `local retention auto-enabled (7 days, mode=All)`；
  `curl -H "Authorization: Bearer $SCREENPIPE_TOKEN" http://127.0.0.1:3030/retention/status` 返回 `"enabled":true,"retention_days":7,"mode":"all"`。
  保留天数和方式不写进 `store.bin`：每次启动时按命令行参数设（启动 5 秒后它自己调 `/retention/configure`），改参数重装就生效。
- 改保留方式之前先对账（`python -m collectors.screenpipe check`，见 [screen-capture.md](screen-capture.md) 第二节第 1 条），每张表都不缺再改。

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
| `~/.screenpipe/data/data/<日期>/<毫秒>_m<显示器>.jpg` | 刚截的图（JPEG，2560×1440，质量 80），压进 MP4 后删 |
| `~/.screenpipe/data/data/<日期>/compact_monitor_<显示器>_<毫秒>.mp4` | MP4 段（HEVC，一段 25–100 帧），7 天后删 |
| `~/.screenpipe/storage/<编号>/index.sqlite` 和 `payloads/` | 数据库：每帧的时间、App、窗口、网址、文字、界面元素和位置、界面事件、解析出的对话（SQLite + Parquet），留 7 天。Screenpipe 运行时独占锁着它，别的程序只读也打不开，只能走它的 `/raw_sql` |
| `~/.screenpipe/screenpipe.<日期>.0.log` | 日志 |

系统权限（只能自己在“系统设置 → 隐私与安全性”里打开），都给 `/Users/li/.local/screenpipe/bin/screenpipe`：

| 权限 | 干什么用 | 没有会怎样 |
|---|---|---|
| 录屏与系统录音 | 截图 | 不截图；打开后它自己发现，不用重启 |
| 辅助功能 | 直接从 App 里读字（比识别准），读窗口标题 | 只靠识别图里的字 |

麦克风不用给（已关掉录音）。

**8. 向量模型：Ollama**

向量模型 `qwen3-embedding:0.6b`（639 MB，1024 维）用 Ollama 跑在这台 Mac 上，全部用 GPU。

```bash
HOMEBREW_NO_ANALYTICS=1 brew install ollama
brew services start ollama          # 登录时自动启动，只听 127.0.0.1:11434
ollama pull qwen3-embedding:0.6b
local-helper embed-check            # 先读进 .env（第 5 步的两行）
```

- `.env` 里的 `LOCAL_HELPER_EMBED_URL`、`LOCAL_HELPER_EMBED_MODEL` 已在 `.env.example` 里写好。改了以后重启投影器和接口才生效。
- 停：`brew services stop ollama`；启：`brew services start ollama`；看状态：`brew services info ollama`、`ollama ps`。
- 日志 `/opt/homebrew/var/log/ollama.log`，模型文件在 `~/.ollama/models`。
- 实测（2026-12-08）：小测验 4/4，每秒约 4,700 字；模型加载后约 0.9 GB，空闲 5 分钟卸载。详见 [local-embedding.md](local-embedding.md)。

**9. 语音转文字**

口述备忘的录音在这台 Mac 上转成文字（sherpa-onnx + Qwen3-ASR-0.6B + Silero VAD，模型放 `data/models`）。装法、实测数字见 [语音转文字.md](语音转文字.md)。

## Mac 睡着了会怎样

Mac 睡眠时，服务器也跟着停。

- Screenpipe 的数据本来就存在本机（`~/.screenpipe`，留 7 天），搬运器醒来后从书签接着搬，不丢。
- 以后的 iPhone App 按协议先把数据存在手机上，服务器回来后再补传。
- 邮件采集器下次运行时，从上次停下的地方接着收。

以后想换到一台一直开着的机器（迷你主机、NAS）：把数据库导出（`pg_dump`），
连同 `data` 文件夹一起拷过去。代码一行不用改。

## 常驻任务连不上 Windows 那台时

常驻任务（launchd 起的 Python）连局域网里的机器，要过系统的“本地网络”权限：系统设置 → 隐私与安全性 → 本地网络 → Python，要开着。

权限开着也会断，和重启服务无关（2026-12-09 查系统日志，当天四次都对得上）：

- 怎么断的：系统收到“有 App 安装或更新”的通知（编译秘书 App 也算）后，重新查一遍各个程序的身份；从这一刻起，内核把常驻 Python 发往 Windows 那台的连接丢掉，日志里是 `No route to host`。
- 怎么好的：下一次网络变化，管这个权限的系统服务重启，就通了。网络多久变一次不定：12-09 四次分别断了 32、48、31、60 分钟，合计 171 分钟；网络一直不变就一直不通。
- 每次丢连接时，系统给这个 Python 查出两个身份：签名里的 `Python-…` 和程序包的 `org.python.python`；允许的那一条记在后一个名下。推测是身份对不上造成的，没有证实。
- 同一个 Python 从终端里起不受影响，所以用 `curl` 或终端里的脚本测得通，不代表常驻任务已经通了。看 `data/logs/projector.log`。
- 后台的活会自己重试；断着的时候问秘书会报本地模型连不上。根治的办法在 [待办.md](待办.md)。

看内核今天丢了几次连接：

```bash
/usr/bin/log show --last 2h --style compact --predicate 'process == "kernel" AND eventMessage CONTAINS "tcp drop outgoing"' | grep -c ':8080'
```
