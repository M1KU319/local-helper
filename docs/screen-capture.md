# 屏幕记录：实测数字和要做的东西

目标：Mac 一直“看着”屏幕，自动记下你在干什么。原图和文字全留（细节不丢），
去重、描述、总结都放在服务器的投影器里做（以后换更好的模型可以重算）。

## 一、实测（2026-12-05，在 Linux 云服务器上模拟）

**怎么测的**：用浏览器模拟一块 2560×1440 的屏幕（和你的 2K 屏一样大），演 10 分钟：
写代码、看网页、微信聊天、看邮件。每 2 秒截一张，共 300 张。然后去掉没变的、压缩、识别文字，
再把这 10 分钟复制 60 份当作“一天用 10 小时”，灌进 local-helper。两种存法各灌一次。

### 截图

300 张里只有 87 张画面真的变了（29%）。其余的跟上一张一样，或者只有菜单栏的时钟在变。

| 每张留下的截图，存成 | 平均大小 |
|---|---|
| PNG | 270 KB |
| JPEG（质量 80） | 181 KB |
| WebP（有损，质量 80） | 75 KB |
| AVIF（质量 60） | 60 KB |
| **WebP 无损** | **53 KB**（最小，而且字不会糊） |

| | 10 分钟 | 一天（×60） | 一年（×365） |
|---|---|---|---|
| 留下的截图 | 87 张 | 5,220 张 | 约 190 万张 |
| 无损 WebP | 4.6 MB | 278 MB | 约 100 GB |
| 整段压成 AV1 视频 | 0.78 MB | 47 MB | 约 17 GB |
| 整段压成 H.264 视频 | 1.76 MB | 106 MB | 约 38 GB |

上传：278 MB 分摊到 10 小时，平均每秒约 8 KB。

对照：Screenpipe 自己写的占用是每月 5–30 GB（[关于页](https://screenpi.pe/about)、
[架构文档](https://docs.screenpi.pe/docs/architecture)、[项目说明](https://github.com/screenpipe/screenpipe) 说法不一）。
我们每月约 8 GB。

### 识别文字（OCR）

用 RapidOCR（PP-OCRv3，只用 CPU），4 核服务器：

- 每张中位数 2.3 秒（写代码的画面 2.4 秒，微信 1.1 秒）。
- 10 分钟的截图要识别 182 秒。一天 ×60 ≈ **3 小时**。所以识别不能放在服务器上逐张做。
- 中英文混排、微信聊天都认得准。但微信左边的联系人列表和右边的聊天会交错成一行一行
  （“小王 / 圣诞节回国吗… / 项目群 / 应该回…”）。直接从 App 读文字不会有这个问题。

### 文字重复

每张平均识别出约 1,700 字，但连续几张大部分字一样：

| | 每张的字加起来 | 去掉重复 | 重复几倍 |
|---|---|---|---|
| 写代码（56 张） | 131,033 | 6,045 | 22 |
| 浏览器（6 张） | 6,683 | 2,653 | 3 |
| 微信（20 张） | 2,893 | 283 | 10 |
| 邮件（4 张） | 2,951 | 1,341 | 2 |
| 10 分钟合计 | 145,793 | 12,522 | 11.6 |

### 灌进 local-helper（一天的量）

“片段”= 连续在同一个 App 里的几张截图，每行字只留一次。

| | 每张都建索引（系统现在的做法） | 按片段建索引 |
|---|---|---|
| 进索引的条数 | 5,220 | 300 |
| 进索引的文字 | 932 万字 | 79 万字 |
| 收件（含 5,220 个图片文件） | 37 秒 | （截图照样全收） |
| 全文索引 | 48 MB | 9 MB |
| 向量（表 + 缓存） | 211 MB | 24 MB |
| 其中向量索引（HNSW） | 64 MB | 8.9 MB |
| 要模型算向量的段数 | 7,021 | 1,080 |
| 投影器处理时间（不算模型） | 约 3 分钟 | 约 12 秒 |
| 查询（关键词 / 按意思 / 翻一小时） | 30 毫秒以内 | 30 毫秒以内 |
| 搜“CA938”，前 10 条来自几个不同时刻 | 1 个 | 10 个 |

一年（×365）：

| | 每张都建索引 | 按片段建索引 |
|---|---|---|
| 截图文件 | 约 100 GB | 约 100 GB（原图都留） |
| 数据库 | 约 100 GB | 约 17 GB（含每张截图的原文字） |
| 其中向量索引 | 约 23 GB | 约 3.2 GB |

向量索引要整个放进内存才快。每张都建索引，不到一年就超过 16 GB；按片段，放好几年都没问题。

### 这次测试的局限

- 只模拟了一块屏和 4 个 App，动作是排好的。看视频时几乎每张都在变；你实际切换 App 会更勤。
- 每份 10 分钟的“内容行”都改成了互不相同（界面上的菜单、侧边栏保持一样），免得去重占便宜。
- 向量用的是替身模型（1024 维）。占的空间和真模型一样，但没算真模型的计算时间。
- Mac 上的真数见下面一小节。

### 这台 Mac 上的实测（2026-12-08，Screenpipe 0.4.58，跑了 15 分钟）

Screenpipe 用 launchd 常驻（只录屏幕，不录音），搬运器每 30 秒把新帧搬进 local-helper。
下面的数是 20:32–20:44 这 12 分钟量的。这段时间你基本没动电脑，画面不变，Screenpipe 每 30 秒补一张；
前面有 1 分钟（20:29:28–20:30:21）你在切 App、点设置，单独列出来。

| | 画面不动（12 分钟） | 在用（1 分钟） |
|---|---|---|
| 留下的帧 | 24 帧，每分钟 2 帧 | 9 帧，每分钟约 10 帧 |
| 每帧截图 | JPEG，1920×1080，平均 340 KB | 约 335 KB |
| 每帧数据库 | 约 32 KB | — |
| Screenpipe 每小时占 | 44 MB（2 × 60 × 372 KB） | 约 220 MB（10 × 60 × 372 KB） |

- 截图存了两份：Screenpipe 一份，local-helper 文件库一份（同一张 JPEG，约 340 KB）。按每天 10 小时算，
  画面不动时两份加起来约 0.85 GB/天，一直在用时约 4.2 GB/天；一年（×365）约 0.3–1.5 TB。
- Screenpipe 说 10 分钟后会把 JPEG 压进 MP4。这次 20:40 的日志写了“找到 22 张可以压的”，到 20:44 还没看到 MP4 文件，
  压完能省多少没量到。
- CPU：Screenpipe 12 分钟用了 15.9 秒，约占一个核的 2.2%；搬运器 0.4 秒，约 0.05%。
- 内存：Screenpipe 116–187 MB；搬运器 26–33 MB。
- 识别一张：Screenpipe 自己统计平均 0.70 秒（`screenpipe profile`）。

**文字质量**（同一块屏、同一批帧）：

- 给了辅助功能权限后，37 帧里 33 帧的字是直接从 App 读的（`text_source: accessibility`）：字准，一行一段，
  但会带上界面上的按钮名，而且常重复（“Navigation Navigation New New Search Search”）。
- 识别出的字（`ocr`）：中文基本对（“MIPS 地址读取方法理解”“复制 Scrum 项目并开发任务”），
  英文有错字（“local-helper” 认成 “local-nelper”“Tocal-helper”，“Desktop” 认成 “UesKtop”）；
  **各行直接连在一起，没有换行**（“Window HelpDECESSERLondon”），英文词会和下一行粘住。
  每个词和它的位置 Screenpipe 另外存着（`/frames/{编号}/text`）。
- 用读令牌调 local-helper 的 `/v1/search`，刚在屏幕上出现过的字都搜得到：
  “AI转发服务部署测试” 10 条、“Device Control and Data Access” 3 条。

## 二、要做的东西

### 记录格式

搬运器把 Screenpipe 的每一帧发成一条记录：

```json
{
  "source": "mac:screen",
  "kind": "screen.frame",
  "ext_id": "monitor_3-1796761630469",
  "t_event_ms": 1796761630469,
  "payload": {
    "app": "WeChat", "window": "小王", "url": null,
    "text": "Screenpipe 给的字",
    "text_source": "accessibility",
    "display": "monitor_3", "trigger": "visual_change", "screenpipe_frame_id": 11
  },
  "blobs": [{"sha256": "…", "role": "original", "mime": "image/jpeg", "name": "monitor_3-1796761630469.jpg"}]
}
```

- `text_source`：`accessibility` = 从 App 直接读的，`ocr` = 识别图片得来的。都是 Screenpipe 给的原值。
- `ext_id` 用“显示器-毫秒时间”，重传不会重复。`screenpipe_frame_id` 是这一帧在 Screenpipe 里的编号，
  用它可以回 Screenpipe 取更多东西（比如 `/frames/{编号}/text`：每个词和它在屏幕上的位置）。
- `trigger`：Screenpipe 为什么截这一张（`visual_change` 画面变了、`idle` 定时补一张、`manual` 等）。
- Screenpipe 不记 bundle id 和屏幕尺寸，记录里就没有。
- iPhone 上自己截的图还是用 `screenshot`（见 [protocol.md](protocol.md)），每张单独建索引；
  `screen.frame` 是自动连拍，按片段建索引。

### 1. 屏幕记录：Screenpipe + 搬运器

装法和启停见 [mac.md](mac.md) 第 6、7 步。

**Screenpipe 做的**（命令行版，只录屏幕，不录音、不开麦克风）：

- 什么时候截：切换 App、点击、打字停下、画面变了时截一张；画面不动时插电情况下每 30 秒补一张。
- 文字：先从 App 里直接读（辅助功能接口），读不到再用识别（中文 + 英文）。
- 记下 App、窗口标题、浏览器网址，存成 JPEG + SQLite，10 分钟后把 JPEG 压进 MP4。
- 本机接口 `http://127.0.0.1:3030`，要令牌（`screenpipe auth token`）。

**搬运器**（`collectors/screenpipe.py`）：每 30 秒问一次 Screenpipe 有没有新帧
（`/raw_sql` 查 `frames` 表里编号更大的），每帧取文字（`/frames/{编号}/context`）和截图（`/frames/{编号}`），
按上面的格式上传。书签（搬到第几帧）存在服务器上，和记录同时生效；Screenpipe 或服务器不在时等下一轮再搬。

**隐私**：Screenpipe 自带下面这些开关（`screenpipe record --help`），现在都是默认值，没有另配：

| 开关 | 作用 | 默认 |
|---|---|---|
| `--ignored-windows` / `--included-windows` | 不录 / 只录某些 App 或窗口，写法 `App` 或 `App::标题` | 没设 |
| `--url-block` / `--url-allow` | 不录 / 只录某些网站 | 没设 |
| `--ignore-incognito-windows` | 不录浏览器无痕窗口 | 开 |
| `--use-pii-removal` | 去掉文字里的个人信息（具体去哪些没核实） | 开 |
| `--async-pii-redaction`、`--async-image-pii-redaction` | 事后再把文字、图片里的个人信息抹掉 | 关 |
| `--disable-keyboard-capture`、`--disable-clipboard-capture` | 不存打字内容、剪贴板内容 | 开（都不存） |
| `--pause-on-drm-content` | 看 Netflix 这类受保护的内容时暂停 | 关 |
| `--schedule-rule` | 只在某些时段录 | 没设（全天录） |
| `--retention-days`、`--retention-mode` | 过 N 天删 Screenpipe 自己的旧数据 | 0（全留） |
| `screenpipe vault` | 把 Screenpipe 的数据加密锁起来 | 没开 |

暂停：停掉 `com.screenpipe.agent`（命令见 mac.md 第 7 步）。

### 2. 片段投影器（服务器）

- Screenpipe 已经去掉了没变的画面，但画面不动时仍每 30 秒补一张，连着很多帧的字几乎一样。
- 读 `screen.frame`：同一个显示器上，连续在同一个 App（和同一个窗口）里、中间没断太久（比如 60 秒内）的几张，合成一段。
- 每段记下：开始和结束时间、App、窗口、网址、每张截图的编号、去重后的文字。
- 全文和向量只给片段建；全文投影器和向量投影器改成跳过 `screen.frame`（升版本号，自动重放）。
- 每张截图和它的原文字照样留在总账里，时间线上也能翻到每一张。

### 3. 看图描述 + 每小时、每天的总结（服务器）

- Screenpipe 自带一些“管道”（`day-recap`、`time-breakdown` 等），要装 bun 并接 AI 模型，结果存在 Screenpipe 自己那里。
  秘书只查 local-helper，所以总结还是在服务器上做。
- 每段挑 1–2 张关键帧（比如第一张，和新字最多的一张），交给能看图的模型，
  写一句“在干什么”，例如：“14:05–14:12 在微信跟小王约 12 月 26 日聚会，提到航班 CA938”。
- 接任何 OpenAI 格式的看图接口：本地模型（Ollama、LM Studio 等）或 OpenAI。设置名仿照向量模型：
  `LOCAL_HELPER_VISION_URL`、`LOCAL_HELPER_VISION_MODEL`、`LOCAL_HELPER_VISION_KEY`。
- 每小时、每天各总结一次，写进可检索的存储。
- 换模型 = 指纹变了 = 自动从头重算，和向量投影器一样。

### 4. 删除规则（服务器）

- 截图存了两份：Screenpipe 那里一份（`~/.screenpipe`），local-helper 文件库一份。量见第一节 Mac 实测。
- Screenpipe 那一份可以用它的 `--retention-days`（`--retention-mode media` 只删图，字留着）。
- local-helper 这边可以设：某些 App 的截图过 N 天删掉图片只留文字；删掉某一段时间。
- 总账只增不改，所以“删除”是追加一条删除记录，再删掉对应的图片文件；投影器看到后把相关的索引也删掉。

## 三、做的顺序

1. 在 Mac 上把项目跑起来，31 项测试通过（见 [mac.md](mac.md)）。**已完成（2026-12-08）。**
2. 屏幕记录：装 Screenpipe（只录屏幕）+ 搬运器，都用 launchd 常驻。**已完成（2026-12-08）**，实测见第一节。
3. 片段投影器（同时让全文和向量投影器跳过 `screen.frame`）。
4. 看图描述和总结。
5. 删除规则。
