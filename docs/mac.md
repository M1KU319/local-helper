# 在 Mac 上运行采集与投影

首次安装或只使用本地 MCP，先看[当前上手指南](../README.zh-CN.md#在-macos-上快速上手)。下面补充完整采集环境的配置及早期部署记录。示例中的机器、服务状态和版本仅对应记录当时的环境。请按实际安装核对路径和权限。5.5 的新来源仍在[计划中](5.5.md)。

测试需要隔离且可清空的 PostgreSQL 实例及专用角色。切勿复用保存个人记录的实例进行验证。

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
psql postgres -c "REVOKE CONNECT ON DATABASE local_helper FROM PUBLIC;"      # 只有 local_helper 和超级用户进得去，测试用的角色进不去
```

**3. 装项目，跑测试**

```bash
cd local-helper
python3.13 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
export LOCAL_HELPER_TEST_DSN=postgresql://local_helper_test:local_helper_test@127.0.0.1:5432/local_helper_test
python tests/testdb.py create local_helper_test      # 跑测试用的角色和库（测试会清空它）
python -m pytest -q                 # 全部通过才算装好（测试要用 ffmpeg，第 7 步装）
```

下文说明早期共用实例的角色设计。测试和会写库的评测脚本每次都会清空目标库。新环境按[离线验证](../README.zh-CN.md#离线验证)建立独立实例。

测试用自己的角色 `local_helper_test`（密码同名）：不是超级用户，没有权限连正式库。拿着测试的 DSN、把库名写成正式的，数据库不让进。
这台 Mac 的 PostgreSQL 不核对密码（Homebrew 的默认，`pg_hba.conf` 里本机都是 `trust`），隔开靠的是 DSN 里写的用户，所以测试的 DSN 里不写 `local_helper`。

测试和脚本都从 `tests/testdb.py` 进。它一连上就核对实际连到的那个库、实际用的角色，六样都对才往下走，不对就报错退出，什么都不动：

- 库名是 `local_helper_test……` 或 `local_helper_e2e`；
- 不是 `.env` 里 `LOCAL_HELPER_DSN` 用的那个库；
- 库上有测试标记。正式库永远不打；
- 角色不是超级用户，也变不成超级用户；
- 角色没有权限连正式库（第 2 步的 `REVOKE`）；
- 库归这个角色。

用哪个库只看 `LOCAL_HELPER_TEST_DSN`，没设就报错退出，没有默认的。一个库同一时间只归一个程序：第一次清库时占下，占到它结束（被杀也会放掉）；
别人正占着就报错，写出是哪个进程，什么都不动。几个人同时跑，各用各的库。

`testdb.py create 库名` 一步做完：没有测试角色先建角色，建库、归它，装 `vector` 扩展，打标记。建角色、装扩展要超级用户，它和 `psql postgres` 一样用你的 Mac 用户名登录。
扩展装在单独的 `extensions` 里，清空 `public` 时还在。已经有的库它不动；不对的（没有标记、归别的角色）确定里面没有要留的东西，删掉重建：

```bash
dropdb local_helper_test && python tests/testdb.py create local_helper_test
```

**4. 写设置文件**

```bash
cp .env.example .env
mkdir -p data/archive      # 文件库：程序不自己建，目录不在就报错
```

`.env` 里写的相对路径按项目目录算，不看在哪个目录里跑命令。里面已经写好数据库、文件库、向量模型（第 8 步的 Ollama）和看图模型（Windows 上的 Qwen，见 [模型接口.md](模型接口.md)）的地址。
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

接口、投影器、秘书 App 的入口、Screenpipe 搬运器做成四个 LaunchAgent：登录后自动启动，退出了自动重启，关掉终端也不停。第五个是连本地模型的转发，有连接时才起。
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
| `local-helper.model-relay` | 转发：127.0.0.1:18080 → Windows 那台的 8080，每个连接起一个系统的 `nc`（见“常驻任务怎么连 Windows 那台”） | 没有 |

- 看一个任务的状态：`launchctl print gui/$(id -u)/local-helper.api | grep -E 'state|pid|last exit'`
- 停一个 / 再启动：`launchctl bootout gui/$(id -u)/local-helper.api`，`launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local-helper.api.plist`。停完要等它注销了再启动（`launchctl print gui/$(id -u)/local-helper.api` 报找不到），起早了报 `Bootstrap failed: 5`。
- 改了代码后重启一个：`launchctl kickstart -k gui/$(id -u)/local-helper.api`
- 这几个任务都直接启动 Python，由 python-dotenv（随 `uvicorn[standard]` 装上）读 `.env`，不经过 shell：
  项目在“桌面”文件夹里，系统不让 launchd 启动的 `/bin/sh` 读桌面；Python 在这台 Mac 上已经有“桌面文件夹”权限。
- 接口（读图）、投影器（看图描述取帧、缩图）和搬运器（读 MP4 的宽高）要调 Homebrew 的 ffmpeg / ffprobe：三个配置里都把 `PATH` 设成先找 `/opt/homebrew/bin`
  （launchd 默认只给 `/usr/bin:/bin:/usr/sbin:/sbin`）。改了 `.plist` 要先 `bootout` 再 `bootstrap` 才生效，`kickstart` 不重读配置。
- Cloudflare 隧道（`launchd/tunnel/`）不在上面那条命令里：等隧道建好再装，见 [秘书后台.md](秘书后台.md)。
- 装的时候系统会通知“python can run in the background”（转发是 nc）。这些任务在“系统设置 → 通用 → 登录项与扩展”里，关掉开关就不再启动。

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
~/.local/screenpipe/bin/screenpipe service install --record-args "--disable-audio --disable-telemetry --language chinese --language english --video-quality max --retention-days 7 --retention-mode all --ignored-windows Passwords:: --ignored-windows Keychain:: --ignored-windows local-helper-test:: --ignored-windows 秘书::"
```

| 参数 | 作用 |
|---|---|
| `--disable-audio`、`--disable-telemetry` | 只录屏幕，不录音；不发统计 |
| `--language chinese --language english` | 识别中文和英文 |
| `--video-quality max` | 截图按屏幕原尺寸存（2560×1440），压 MP4 用最高画质（HEVC `-q:v 85`）。默认 `balanced` 会缩到宽 1920 |
| `--retention-days 7 --retention-mode all` | Screenpipe 那边全部只留 7 天：帧、字、界面元素、界面事件、解析、图都删（7 天是给搬运器补传的余量）。取值有 `media`（只删图）、`lean`（再删界面元素、界面事件）、`all`。2026-12-09 对账对平后从 `media` 改成 `all` |
| `--ignored-windows Passwords::`、`Keychain::`、`local-helper-test::`、`秘书::` | 不录“密码”App、“钥匙串访问”，秘书办事的考卷、测试用的窗口（里面全是编的），和秘书 App 自己的窗口（为什么见 [screen-capture.md](screen-capture.md)「隐私」）。后两样万一录到了，搬运器也不搬。`App::` 只按 App 名匹配；参数里不能有空格（它按空格切参数） |

- JPEG 压进 MP4（snapshot compaction）开着：截图放满 10 分钟后压成 MP4 段，删掉 JPEG，搬运器把 MP4 段搬进文件库。
  Screenpipe 自己从 MP4 取帧要用 ffmpeg 的 `-vsync`，Homebrew 的 ffmpeg 9.1 没有这个参数，所以它的 `/frames/{编号}` 对压过的帧取不出图；
  local-helper 自己调 ffmpeg 取，不靠它。
- 命令行参数会写进 `~/.screenpipe/store.bin`（`settings` 里），去掉参数不会恢复默认。2026-12-08 22:11 打开压缩时，
  先停 Screenpipe，把里面的 `"disableSnapshotCompaction": true` 改成 `false`，再运行上面那条 `service install`。
  确认：日志里有 `snapshot compaction worker started` 和 `snapshot compaction encoder: hevc_videotoolbox (hardware)`。
- 设了不录的窗口后，截图那一刻画面正在变，Screenpipe 会扣下这张截图，只存字（日志里是 `window-filtered screenshot withheld`）。
  搬运器把这种帧照样搬进总账，只是没有图。
- `/Applications` 里没有第三方密码管理器。装了 1Password、Bitwarden 等，就照样加一个 `--ignored-windows 名字::`。
- 确认生效：日志里有 `Starting vision recording for monitor 1 (2560x1440)`（几号屏每次开机会变） 和 `local retention auto-enabled (7 days, mode=All)`；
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

屏幕记录要先获准才收得进来（每个来源都一样，见 [authorization.md](authorization.md)）：

```bash
local-helper permission allow mac:screen collect
local-helper permission allow mac:screen retain
local-helper permission allow mac:screen access '*'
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

- Screenpipe 的数据本来就存在本机（`~/.screenpipe`，留 7 天），搬运器醒来后从书签接着搬，不丢。搬运器停了 7 天以上，那头先删掉的就丢了：`lost` 里记着最多几行，秘书会说。
- 断网、超时、那头 5xx，搬运器和邮件采集器都不退出，下一轮从原来的书签再来。令牌、密码、地址不对的，说明原因后退出。
- 以后的 iPhone App 按协议先把数据存在手机上，服务器回来后再补传。
- 邮件采集器下次运行时，从上次停下的地方接着收。
- 有一封邮件、一帧屏幕怎么也收不进来：别的照收，每一轮再试它。`local-helper status` 里那个来源的 `stuck` 写着是哪一个、为什么。
  一个也收不进来，写的是“从第几个起停住了、哪天起、为什么”。`stuck` 空的：那头现在有的都收了。
  邮箱里有一个文件夹一打开、一问有哪些信就超时、断线（信最多的那个常这样）：也这样写着，重连以后接着收别的文件夹；重连不上才等下一轮。
- 一直没收进来、那头又先删掉了的（Screenpipe 只留 7 天），找不回来：`lost` 写着丢了几个、最后一个是哪个、为什么没收成。
  这两样秘书都在“秘书”对话里说（[秘书后台.md](秘书后台.md) 的系统检查）。

以后想换到一台一直开着的机器（迷你主机、NAS）：把数据库导出（`pg_dump`），
连同 `data` 文件夹一起拷过去。代码一行不用改。

## 常驻任务怎么连 Windows 那台

常驻任务（launchd 起的 Python）不直接连局域网，连本机的转发：`.env` 里 `LOCAL_HELPER_VISION_URL=http://127.0.0.1:18080/v1`。

地址是本机的，资料其实到了 Windows 那台，所以要先说明，再按来源批准（分析和外发都要，见 [authorization.md](authorization.md)）：

```bash
local-helper destination declare http://127.0.0.1:18080 lan:windows
local-helper permission allow mac:screen analyze lan:windows
local-helper permission allow mac:screen disclose lan:windows
```

转发是 `local-helper.model-relay`（`launchd/local-helper.model-relay.plist`，2026-12-20 装上，和第 6 步的任务一起装）：launchd 在 127.0.0.1:18080 听着，每来一个连接起一个系统自带的 `/usr/bin/nc`，接到 Windows 那台的 8080。

- 本机任何程序都能经 18080 连到模型接口（这个接口本来就不要密钥，局域网里谁都能连）。nc 不读写文件。
- 升级 Python、重建 `.venv`、编译秘书 App 都不影响它。Windows 那台换了地址：改这个文件，`bootout` 再 `bootstrap`。
- Windows 那台不在时，程序里还是报“连不上模型”，后台的活照旧等着重试。
- 12-09 在本机用假接口试过（只连 127.0.0.1）：一个连接上连发 3 个请求只起一个 nc；流式回复逐条到；3 路同时流式各起一个 nc，互不等；8 MB 的请求体完整；客户端关掉连接 nc 就退出；对面不在时客户端直接报错。

### 不走代理

系统开着代理（VPN、Clash）时，连本机和局域网的客户端照样直连：模型、向量模型、8090、8091、Screenpipe，代码里都写着 `trust_env=False`。不写，httpx 连 `127.0.0.1` 也会走代理，真名和截图就明文交给了那个程序。
走系统代理的只有两处：云端模型（必须是 `https`）和 Apple 的推送，代理只看到连的是哪台。`tests/test_direct.py` 查每一处，新加的没写就不过。

### 为什么不直连

直连要过系统的“本地网络”权限（系统设置 → 隐私与安全性 → 本地网络 → Python）。权限开着也会断，和重启服务无关（2026-12-09 查系统日志，当天四次都对得上，合计 171 分钟；12-19 18:51 又断，到 12-20 05:31 装转发时还没好，10 小时 40 分钟）：

- 怎么断的：管这个权限的系统服务 `nesessionmanager` 重算放行规则时卡住：日志里连着 `Will reinstall policies after 2000 milliseconds, retry 1` 到 `retry 5`，之后不再试。从这一刻起，内核把常驻 Python 发往 Windows 那台的连接丢掉（`tcp drop outgoing … reason: NECP`），程序里是 `No route to host`。12-09 它重算了 6 次，6 次都卡住。
- 什么时候重算：系统收到“有 App 安装或更新”的通知（编译秘书 App 也算，编译完 1 秒内开始）；或者某些网络变化（06:57 那次没装 App，是配对设备用的隧道网卡 utun8 被拆掉）。
- 怎么好的：`nesessionmanager` 闲下来会退出；下一次网络变化把它重新拉起来，这次不重算，就通了。网络不变就一直不通：四次分别断了 32、48、31、60 分钟，最后一次之前网络 6 小时没变过。断着时后台的活自己重试，问秘书会报本地模型连不上。
- 只有常驻 Python 被丢。终端里起的程序不归这个权限管（苹果 TN3179）：同一时段终端里起的 Qwen Code 每隔几秒拉起一个 Python（Xcode 带的那个）连 Windows 那台，四段里分别通了 424、908、564、1,081 次，一次没丢。所以用 `curl` 或终端里的脚本测得通，不代表常驻任务直连得通。
- Homebrew 的 Python 是临时签名：签名里的名字是 `Python-5555…`（拿程序的 UUID 拼的），程序包的名字是 `org.python.python`，允许的那一条记在后者名下；被丢时系统按进程查出前者、按 UUID 查出后者。苹果说临时签名的程序系统认不准（TN3179）。这可能是 Python 一直好不了的原因，没有证实。
- nc 是系统程序（签名里有 `Platform identifier`）。这个权限的默认规则只管非系统程序（规则名就叫 `PathRuleDefaultNonSystemIdentifier`），内核按“是不是系统程序”放行。

转发是在卡住的状态下装的，当场验证（2026-12-20）：装之前 6 分钟里，投影器的连接被丢 2 次，终端里起的 242 次全通。05:31 投影器改连转发，之后 4 分钟里 nc 连了 227 次、全通，没有一次被丢；投影器的进程不再出现在发往局域网的记录里；描述了 30 个片段，没有报错。

“本地网络”里的 Python 可以关掉：常驻任务不再直连局域网，终端里起的不归它管。

没选的办法：

- 给常驻任务套一个自己签名的小 App（App 起 Python，权限记在 App 名下）：身份对上了，但还归这套放行规则管，卡住时会不会也断，查不到；每次重编还会触发一次重算。
- 换 python.org 的 Python（`python-3.13.17-macos11.pkg`，71 MB，要管理员密码，重建 `.venv`）：同上，而且和 Homebrew 的 Python 程序包同名。
- 在系统里放行这个地址（TN3179 的 `AllowedEthernetLocalNetworkAddresses`，要管理员密码、重启）：这个放行也由 `nesessionmanager` 装，卡住时还在不在，查不到。
- 改 Homebrew 那个 Python 的签名：每次 `brew upgrade` 都被换回去。

### 退回直连

```bash
sed -i '' 's#^LOCAL_HELPER_VISION_URL=http://127.0.0.1:18080#LOCAL_HELPER_VISION_URL=http://192.168.1.169:8080#' .env
for s in api projector secretary; do launchctl kickstart -k gui/$(id -u)/local-helper.$s; done
launchctl bootout gui/$(id -u)/local-helper.model-relay; rm ~/Library/LaunchAgents/local-helper.model-relay.plist
```

### 看内核放行还是丢了

发往模型接口的连接，按程序数（“连”后面是错误号，0 是通；“丢”是被丢）：

```bash
/usr/bin/log show --last 10m --style compact --predicate 'process == "kernel" AND eventMessage CONTAINS ":8080] interface: en0"' | awk '/tcp (drop|connect) outgoing/ {k = ($0 ~ /drop/) ? "丢" : "连"; getline; p = match($0, /process: [^ ]+/) ? substr($0, RSTART + 9, RLENGTH - 9) : "?"; e = match($0, / error: [0-9]+/) ? substr($0, RSTART + 8, RLENGTH - 8) : ""; print k, p, e}' | sort | uniq -c
```

今天丢了几次：

```bash
/usr/bin/log show --last 2h --style compact --predicate 'process == "kernel" AND eventMessage CONTAINS "tcp drop outgoing"' | grep -c ':8080'
```
