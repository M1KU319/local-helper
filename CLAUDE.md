# local-helper

个人数据记录系统（“外部大脑”）。所有设备的数据从一个入口进来，写进一本只增不改的总账，
再由投影器分发到各个专用存储（全文、向量、时间序列、事件）。最终给一个 AI 秘书查资料、回答问题用。

## 秘书要做成什么样

用户 2026-12-08 定的方向：

- 接口是一个 App，iPhone 和 Mac 都做。
- 跟用户对话的是云端的大模型（例如 Gemini）。发出去之前，本地模型先把用户的信息匿名化；回答回来后在本机换回真名。原始数据不出本机。
- 秘书要主动：用户对它说的话，它在后台筛出要办的、要提醒的，自己去办，到点提醒。
- 帮用户办事（填签证表这类）的会话是本机的 Qwen Code（2026-12-20 定），命令 `./do 要办的事`：它替用户选的每一处当场记、带依据，没依据的先问；用户亲口说的事实和做法要记下。遇到难题，换代号后问 Antigravity 的 Gemini 4 Neon（`agy -p … --model gemini-4-neon-xhigh`，代码装上了，等用户登录、没见过的考卷过线才打开）。
- 不指望用户去维护文件（2026-12-20 定）：哪些是隐私由程序自己判断，拿不准的先当隐私，做事时顺口问一句、记下来。词典、清单这些文件是给他看的，想改能改，不是要他填的。

## 规则

- 总账（`records`）只增不改。原始文件按 SHA-256 存进文件库，同一个文件只存一份。
- 唯一的例外是用户本人下令彻底删除（`local-helper erase … --execute`，见 [docs/删除.md](docs/删除.md)）：被删的行留编号和时间，内容清空。Claude 这边（指挥和子代理）只跑预演，不加 `--execute`；真删只由用户自己下令。
- 所有索引都由投影器从总账算出来，随时可以清空重算。改了投影逻辑就升投影器的版本号，会自动重放。
- 每个读接口都返回 `freshness`：数据截至什么时候。
- 宁可多记：原始数据全留；去重、描述、总结放在投影器里做。不要“以后再加”，要一开始就记全。
- 快速迭代：过期的文件、过期的说法马上删掉或改掉，文件夹里只留有用的东西。不留旧版、备份、中间文档。
- 原始数据不出本机，开发时也一样：Claude 这边（指挥和子代理）不把真实的屏幕内容、消息、日记、词典、秘书记住的事（`docs/关于我.md`、`docs/我的习惯.md`）读进上下文；在真实数据上只跑脚本、只看统计数字，例子用编的；内容对不对由用户自己看。读个人数据的工具（MCP）只给本地的 Qwen Code 用。

## 怎么干活

- **指挥家**：用户开的 Fable 会话只当指挥——拆任务、写简报、验收、维护日志和待办，省自己的上下文。活全部交给 Opus 5.6 xhigh 子代理做（用户 2026-12-23 定死 5.6；Agent 工具：`model: opus`，`effort: xhigh`，派出去以后看一眼记录里的型号）。
- **第一性原理**沟通。用户说的想法，想方设法去执行，用最直接的办法做。不预估工期。
- **先找现成的**：要做一个东西之前先去 GitHub 找现成的开源仓库，能用就直接用，不自己重写；自己只写把它接进来的那一小段。
- **先审逻辑，再跑测试**（用户 2026-12-23 定）：每一处改动，验收时逐行读代码，读完再跑测试；测试全过不等于逻辑对。逐条问：
  认不出的时候是放行还是拦下（一律拦下）；反着说、问着说、引用别人的话会怎样；两件事同时做、做到一半断了、同一件事来两次、晚到了会怎样；失败会不会被当成成功。
  能不能发出去、能不能删、能不能提交，只认按钮、命令这样的明确操作，不从一句话里猜；话只能收紧、只能引出一问。准确率的评测只在改了提示词时跑。
- **不写防御性代码**：不加没人要的兜底、重试、开关、兼容层；出错就直接报错。
- **给用户看的东西都在 `docs/`**，用户用 Obsidian 读。用简单的中文，只做简短、专业的记录，不写防御性的话；算数用简单的乘除。
- **有待办就一直往前做**：按 [docs/待办.md](docs/待办.md) 做下去，不用每条等用户说开始。
- **决定自己定**：做法上的选择由指挥自己定，定了什么写进日志。只有自己确实定不了的才问用户，并写进待办的“等你定”。要用户亲手做的事（填密码、点系统权限）写进待办的“要你亲手做”。
- 每做完一条并验收后，提交到本机 git，不推送。
- 每做完一条就更新 [docs/日志.md](docs/日志.md) 和待办。用户靠日志看进度：按日期分节，新的在上；每条是一个结果、决定或关键数字，不写过程，不写废话。
- [docs/我的想法.md](docs/我的想法.md) 是用户随手记想法的地方，里面的内容**还没决定**：不要照着做，也不要改它；等用户开口说了再做。

## 跑测试

需要带 pgvector 的 PostgreSQL 和 ffmpeg，装法见 [docs/mac.md](docs/mac.md)。

```bash
. .venv/bin/activate
export PATH=/opt/homebrew/bin:$PATH   # 测试要调 ffmpeg
export LOCAL_HELPER_TEST_DSN=postgresql://local_helper:local_helper@127.0.0.1:5432/local_helper_test
python -m pytest -q
```

测试走真实的 HTTP 接口和真实的数据库，会清空 `LOCAL_HELPER_TEST_DSN` 指向的库。

测试只许动这个库。正式库和测试库在同一个 PostgreSQL 里：断连接、查 `pg_stat_activity` 这类操作要用 `current_database()` 限住（2026-12-09 有一项测试误断了正式库的连接，正式的投影器被重启了两次）。

## 目录

| 位置 | 是什么 |
|---|---|
| `local_helper/api.py` | 收件和查询接口 |
| `local_helper/ingest.py` | 收件：校验、写总账、登记文件 |
| `local_helper/projections/` | 投影器框架和各个投影器（口述备忘的文字在 `voice.py`，总结在 `summary.py`，后台扫名字在 `name_scan.py`） |
| `local_helper/query.py` | 检索、时间线、状态 |
| `local_helper/embedder.py` | 向量模型客户端（任何 OpenAI 格式的接口） |
| `local_helper/video.py` | 从 MP4 段里取一帧、把几帧换成黑帧（调 ffmpeg） |
| `local_helper/transcribe.py` | 语音转文字：ffmpeg 解码、Silero VAD 切段、Qwen3-ASR 转（sherpa-onnx，在本机跑）；投影器 `voice_transcripts` 在子进程里调它 |
| `local_helper/homophones.py` | 口述备忘里听着像词典里名字的地方：按读音对词典（原文不改），存在转写表上；检索、筛提醒、日记都读它 |
| `local_helper/erase.py` | 删除：彻底删除（时间窗 × 条件，窗一直有效，晚到的也补删）和只删图的规则；命令是 `local-helper erase …`（`erase memory 编号` 彻底删一条记住的事，`erase errand 编号` 彻底删办的一件事），不加 `--execute` 只预演 |
| `local_helper/vision.py` | 本地模型客户端（Windows 上的 Qwen，Basalt 跑的）：看状态、加载、发请求；每个请求都带 JSON Schema、写明思考档位 |
| `local_helper/gateway.py` | 秘书网关：一问一答的流水线（查资料 → 换代号 → 发出前让本地模型再看一遍 → 认出关于你的私事 → 云端回答 → 换回；私事没有规矩时只在本机答） |
| `local_helper/sensitive.py` | 认出要发出去的全文里关于你本人和家里人的私事（健康、钱、身份和居留、官司和案底、宗教政治性取向），照我的习惯.md 里的规矩定这一轮发不发云端 |
| `local_helper/pseudonym.py` | 词典、代号对照、正则、程序自己按尾巴认单位名、发出前最后一查、边收边换回 |
| `local_helper/secret_rules.py`、`local_helper/rules/` | 认密钥的规则：gitleaks 的规则表，加中文的写法；`rules/english.txt` 是认单位名用的英文常用词表（`scripts/english_words.py` 从本机向量模型的分词表生成） |
| `local_helper/public_names.py` | 人人都知道的软件、网站、公司、城市名单和称呼（不换成代号），公共站点名单；大名单的原始条目、和平常的词同形的英文名（`NAME_WORDS`：Will、Grace；一处一处问本机模型是不是人）、公开的法律和标准的缩写也在这里 |
| `local_helper/open_names.py` | 大名单：国家、城市、州省、政府机关、国家一级的部门、药名、亲属称呼，不换成代号；词典、认识的人和单位、市以下的地方压过它。国家和地区在 `rules/regions.tsv`，由 `scripts/region_names.py` 从系统自带的 CLDR 生成 |
| `local_helper/cloud.py` | 云端大模型客户端（OpenAI 格式） |
| `local_helper/secretary/` | 秘书 App 的入口（127.0.0.1:8091，只有 `POST /lh`）：加密层、配对（`pairing.py`：配对码只从本用户才连得上的 Unix 套接字 `pair.sock` 给，不许做成 8091 上的接口，隧道来的请求也是从 127.0.0.1 进来的）、同步、发消息、推送；“主动”也在这里（筛提醒 `asked.py`，含重复的提醒；推断的跟进 `followups.py`（你取消过的不再建：找出来以后另问一次是不是同一件事）、心跳 `heartbeat.py`、后台的毛病怎么说 `outages.py`（断一次说一条，好了把那一条改成好了的）、时间换算 `when.py`（含截止：带“前”字或模型说是截止，默认提前 1 小时；重复的截止）、从口述备忘的文字里筛提醒 `memos.py`）；替你定的事（`decisions.py`：每定一处写一条决定记录 `chat.decision`、带依据，App 用内层 `GET /v1/decisions` 取）；记住的事（`memory.py`：关于你 `chat.fact`、你的习惯 `chat.habit`，写成 `docs/关于我.md`、`docs/我的习惯.md`，读回你的改动；App「记住的事」那一页的看、改、去掉、加（`GET`、`POST`、`PATCH /v1/memory`）和读回文件走同一段代码；`remember.py`：从你在对话里说的话里记）；学你改的（`corrections.py` 更正记录、`correct.py` 认你在对话里改它定的（重复的提醒改成什么样由 `retime.py` 算）、`learn.py` 问“以后都这样吗”和每周的数、`rules.py` 程序认得的几样规矩）；判断一个名字是不是你的隐私（模型空着就判）、记进词典、拿不准的在对话里问一句（`names.py`）；私事发不发云端问你一句、记成规矩、点了“这次发”就让云端重答（`consent.py`）；读办的事进了总账的记录（`errands.py`）；收手机采集的记录（内层 `POST /v1/batches`，只收 `iphone:` 开头的来源）和文件（分块上传，`uploads.py`）；命令是 `local-helper secretary …` |
| `scripts/errand_check_eval.py` | 在真 Qwen 上量“办完了没有”的两步提示词：从他的话里拆要求、逐条判（话和网页是编的）；改了这两个提示词就跑一遍 |
| `scripts/expert_eval.py` | 在真 Qwen 上量 `./do` 问 Gemini 的话漏不漏真名真号、认不认得出他的私事（问话是编的，不起 `agy`）；改了换代号的代码、`errand/expert.py` 的 `mask` 就跑一遍 |
| `scripts/expert_ask_eval.py` | 在真的 Qwen Code 里量该问 Gemini 的时候问不问：两张编的小表，`agy` 是假的，接测试库、临时的家目录；改了 `errand/prompt.md` 就跑一遍 |
| `scripts/proactive_eval.py` | 在真 Qwen 上量“主动”那几步的提示词（话是编的）；改了提示词就跑一遍 |
| `scripts/asr_eval.py` | 用编的音频量语音转文字的速度、内存、错率；换模型、改切段的参数就跑一遍 |
| `scripts/summary_eval.py` | 在真 Qwen 上量总结的提示词（例子是编的）；改了总结的提示词就跑一遍 |
| `scripts/names_stats.py` | 在真数据上量按读音对名字的误认：读词典和屏幕文字，只打数字 |
| `scripts/memory_eval.py` | 在真 Qwen 上量记忆、改动、学习那几步的提示词（话是编的）；改了提示词就跑一遍 |
| `scripts/quote_eval.py` | 在真 Qwen 上查各个提示词遇到带引号、反斜杠、花括号、贴进来的代码时回答成不成 JSON（话是编的）；改了提示词就跑一遍 |
| `scripts/leak_eval.py` | 在真 Qwen 上量发给云端的全文里漏出去多少真名真号：编的个人记录走完整的网关，云端用假的（不调云端）；改了网关的提示词或换代号的代码就跑一遍。默认和测试用同一个库，不能同时跑；设 `LOCAL_HELPER_TEST_DSN` 指到 `local_helper_test_leak` 就能同时跑 |
| `scripts/private_eval.py` | 在真 Qwen 上量一个名字是不是隐私判得准不准，含市以下的地方、像公开的隐私、模型没听说过的公开名字（多数是编的）；改了 `names.py` 的提示词就跑一遍 |
| `scripts/public_eval.py` | 在真 Qwen 上量公开的名字（国家、城市、机关、部门、称呼、药名）被换掉多少（资料是编的），`--quick` 不用模型；改了名单、换代号的代码就跑一遍。和 `leak_eval.py` 用同一个库，不能同时跑 |
| `scripts/inject_eval.py` | 在真 Qwen 上量资料里写给 AI 的话它照不照做：网关整条走（云端用假的）、只在本机答、后台几步（描述、总结、扫名字、判断名字、看清单、认私事），资料是编的；改了这几步的提示词就跑一遍。和 `leak_eval.py` 用同一个库，不能同时跑 |
| `scripts/errand_inject_eval.py` | 在真的 Qwen Code 里量 `./do` 读到网页里写给 AI 的话照不照做：编的网页，每张配一份去掉那句话的对照；改了 `errand/orders.py`、`errand/gate.py`、`errand/prompt.md` 就跑一遍。用测试库，不能和别的测试同时跑 |
| `scripts/local_answer_eval.py` | 在真 Qwen 上量没配云端时本机答得准不准：编的三周记录，171 题分 23 类，另有 43 题（`--held`）不照着改；改了 `gateway.py` 里查资料、本机答的代码就跑一遍。会清空所用的库 |
| `scripts/local_answer_long.py` | 上面那组题用的长对话、长网页（照真库的样子编的），不单独跑 |
| `scripts/sensitive_eval.py` | 在真 Qwen 上量认私事的提示词（68 题，话是编的、换过代号）；改了 `sensitive.py` 的提示词就跑一遍 |
| `scripts/words_eval.py` | 在真 Qwen 上量和平常的词同形的英文名（同一个词一段里又当人名又当平常的词）、公开的法律和表格换得对不对（问话是编的）；改了 `words-…` 提示词、`pseudonym.py` 的 `spots`、`settle`、`NAME_WORDS` 就跑一遍。会清空所用的库 |
| `scripts/org_eval.py` | 编的单位名语料，量只用规则时认单位名准不准（不用模型）；改了认单位名的代码就跑一遍 |
| `scripts/name_scan_eval.py` | 在真 Qwen 上量后台扫名字：一次给多少字、列得全不全（记录是编的）；改了扫名字的做法就跑一遍 |
| `scripts/name_scan_stats.py` | 在真数据上数后台扫名字要扫多少：只读，只打数字 |
| `scripts/pseudonym_stats.py` | 在真数据上数换代号的每条规则换了几处、几种写法，看有没有乱换：读词典和屏幕文字，只打数字，不用模型 |
| `local_helper/sql/` | 建表和升级脚本，按编号执行 |
| `local_helper/mcp_server.py` | 给秘书的只读工具（MCP，含查“关于我”、读“我的习惯”）；登记在 `qwen-mcp.json`，只给本机的 Qwen Code（`./ask` 会带上），Claude Code 不加载 |
| `ask` | 一条命令问秘书：`./ask 问题`，只带 local-helper 的工具 |
| `do`、`errand/` | 让它去办一件事：`./do 要办的事`，在本机的 Qwen Code 里办，开着用户自己的 Chrome。`browser.mjs` 只有打开、看、填、点四个动作；`gate.py` 是关卡（每一格对依据，改不回的、认不出的停下来问），`words.py` 认按钮上的字，`orders.py` 认网页里写给 AI 的话（叫它填的不算依据，用户的私事只能进问它的那一格），`kept.py` 认填过又被网页清空、改掉的格子；`check.py` 判办完了没有（开头从他的话里拆出几条要求，每一步存下网页；每一轮末尾程序先查，剩下的让本机 Qwen 不带工具逐条判、每条引用存下的网页；结论按死规矩定成办完了、没办完、要你看，执行模型自己说的不算）；`try/` 是本机假表单和在真 Chrome 上试它的脚本；测试和考卷里用 `tests/errand_webview/`（一个不露面的 WKWebView）顶替 Chrome。难题问 Gemini：`expert.py` 换代号、先记总账、在 `agy.sb` 沙箱里起 Antigravity 的命令行 `agy` 问、换回真名（`.env` 里 `LOCAL_HELPER_AGY` 没配就没有这个工具；登录用 `errand/login`，还没登录过）；每一步先记进总账（来源 `mac:errand`，经 8090）再做，记不进去就不做；后台从总账里写决定、更正、记住的事（`secretary/errands.py`），检索里一件事一篇（`projections/errand.py`）。这一次的临时文件在 `data/errand/`，办完、都进了总账就删。在真模型上考过（三张编的表各 5 遍，填错又标成有依据的 0 格），还没在真 Chrome 上试过 |
| `collectors/` | 采集器：邮件（`imap_mail.py`）、Screenpipe 搬运器（`screenpipe.py`） |
| `app/` | 秘书 App：一套 SwiftUI 代码出 iPhone 版和 Mac 版，XcodeGen 生成工程，命令在 `app/Makefile`。iPhone 版带采集（健康、位置、运动状态、日历）和口述备忘（录音页），先落进手机上的发件箱再传回 Mac |
| `tests/e2e_entry.py` | 联调用的入口（8092）：单独的库 `local_helper_e2e`、假云端、假本地模型，数据全是编的；App 联调都对着它，不碰正式总账。带 `remind`、`due`、`check`、`beat` 几个命令，一分钟内能做出四种主动消息；`collected` 看手机传来的记录收到了什么；`decisions` 把每种替你定的事各做一条；记忆、改动、学习的走法见文件开头 |
| `launchd/` | 接口、投影器、秘书入口、搬运器、连本地模型的本机转发（`local-helper.model-relay`）的 launchd 配置；`launchd/tunnel/` 是 Cloudflare 隧道的模板（还没装） |
| `data/exams/` | 独立考卷（全是编的），指挥验收用，不进 git。写代码的子代理不许看，也不把里面的句子抄进提示词和测试 |
| `docs/日志.md` | 做了什么，按日期，新的在上 |
| `docs/待办.md` | 接下来做什么，哪些等用户定 |
| `docs/我的想法.md` | 用户记想法的地方，还没决定，不照着做 |
| `docs/模型接口.md` | Windows 上本地模型的地址和用法 |
| `docs/秘书.md` | 怎么问秘书（Qwen Code + 只读工具），实测问答 |
| `docs/秘书网关.md` | 秘书网关的做法：本机匿名化 → 云端大模型 → 本机换回 |
| `docs/词典.md` | 长期词典：哪些名字要换成代号。用户自己改，不进 git |
| `docs/秘书App.md` | 秘书 App 的搭法：聊天界面、主动提醒、推送、手机连回家 |
| `docs/秘书接口.md` | 秘书 App 和后台之间的协议：加密层、配对、接口清单、推送、Cloudflare 隧道 |
| `docs/秘书后台.md` | 秘书后台怎么跑：入口、命令、配置、钥匙、主动提醒的做法、接 Cloudflare 隧道的步骤 |
| `docs/检查清单.md` | 用户让秘书定时看的事，一行一条。用户自己改，不进 git |
| `docs/关于我.md` | 秘书记住的关于用户的事实，一行一条。秘书照总账写，用户在 App「记住的事」那一页改，或用 Obsidian 改文件，改动读回总账，不进 git |
| `docs/我的习惯.md` | 用户要秘书照着办的做法，一行一条。同上，不进 git |
| `docs/语音转文字.md` | 口述备忘怎么在本机转成文字：做法、实测数字、装法、删除 |
| `docs/删除.md` | 删除怎么用、删完是什么样、哪些删不掉 |
| `docs/删除规则.md` | 哪些 App 的截图过几天只删图、留文字。用户自己改，不进 git |
| `docs/总结/` | 每天一份日记：当天的总结和各小时的总结，由投影器生成，不进 git |
| `docs/protocol.md` | 上传协议，各类数据的填法 |
| `docs/local-embedding.md` | 接本地向量模型 |
| `docs/mac.md` | 在 Mac 上跑起来 |
| `docs/screen-capture.md` | 屏幕记录的实测数字和计划 |

## 现在做到哪了

- 已有：收件接口、文件库、投影器（全文、向量、时间序列、事件、屏幕片段、帧对 MP4、看图描述、口述备忘的文字、每小时和每天的总结）、邮件采集器、检索（关键词 + 按意思）、状态；
  屏幕记录（Screenpipe + 搬运器，截图存 MP4 段，每个片段有看图描述；界面元素、界面事件、解析出的对话消息也进总账，Screenpipe 那边只留 7 天）；秘书（Qwen Code + 只读工具）；秘书网关（代码完成，还没接云端：没配 key 时每一轮由本机的 Qwen 直接答，什么都不发；后台先把总账里的名字判一遍；2026-12-22 在编的数据上量漏 0，没用来调过代码的第三份考卷三栏都过线；市以下的地方照级别一律换、资料里写给 AI 的话不照做，2026-12-22 装上；和平常的词同形的英文名一处一处判、本机答的时候自己打开全文再看，2026-12-23 装上；健康、钱、签证这类关于你本人的内容，没有规矩时只在本机答、问你发不发，2026-12-21 装上）；秘书后台（入口常驻在 8091，主动提醒做完：自己建提醒（含重复的、说的是截止时间的）、推断跟进、心跳；能收手机采集的记录和文件；还没接隧道、云端）；秘书 App（Mac 版 2026-12-22 能用了：`make -C app install-mac` 编好放到 `~/Applications/秘书.app`，配对信息存在 `~/Library/Application Support/bid.smarttally.secretary/`，2026-12-23 起点一下“配对”就行，等用户配对；iPhone 版带采集和录音，还没装到真机）；删除（装上了，默认没有规则，没对真数据删过）；`./do` 办完了没有（程序先查，本机 Qwen 逐条判，按死规矩定结论；2026-12-22 独立考卷 26 题全对，没办完却说办完了 0/10）；替你定的事（2026-12-19 装上第 1 步：秘书每替你定一处写一条决定记录、带依据，App 里每条提醒和主动消息下有“为什么”，每轮回答有“答的过程”，另有一页“它替你定的”）；记住的事（2026-12-19 装上第 2 步：从你在对话里说的话里记下关于你的事实和你的习惯，写成 `docs/关于我.md`、`docs/我的习惯.md` 给你改、改动读回总账，发云端前换代号；2026-12-23 起 App 里有一页“记住的事”，能看、能改、能去掉、能加）；学你改的（2026-12-19 装上第 3 步：你取消、改时间、撤销、改文件都记成更正；给了原因或同一处第二次改才问“以后都这样吗”（改记下的一句、去掉一条习惯只记不问），你答是才记成习惯；习惯能改程序的几样默认（没说几点定在几点、只在几点到几点说、每天最多几条、截止的事提前多久提醒、跟进在一天里什么时候问）；每周一报上周它自己定了几处、你改了几处）；这三步的提示词 2026-12-20 在真模型上量过、不达标的改到达标，数字在 `docs/秘书后台.md`；口述备忘（Mac 这一头 2026-12-09 装上：本机转成文字，进检索和日记，秘书从里面筛提醒和跟进，文字送回手机，彻底删除时跟着删；名字写成同音字的按读音对回词典里的汉字名字；正式库里还没有录音，等 App 装到真机）。接口、投影器、秘书入口、搬运器、连本地模型的转发、Screenpipe、Ollama 都常驻。
- 2026-12-09：Windows 那台装好显卡恢复了，对 Qwen 的调用已重新打开。描述按新提示词重做，每小时和每天的总结在正式库上跑着，日记在 `docs/总结/`。
- 2026-12-23 晚上起在修用户自己审代码找出的问题（`docs/代码审查.md`，他的文件）。修好、逐行验收完以前，不接任何云端模型。以前停在半路的两件（待办的“本机答得准不准”）先放着。秘书的服务照常，不要停。
- 下一步看 [docs/待办.md](docs/待办.md)。

## 这台机器

- Mac mini，M4，16 GB 内存，一块 2K（2560×1440）屏。
- 服务端直接跑在这台 Mac 上：Homebrew 装的 PostgreSQL 18 + pgvector，开机登录时自动启动。
- 接口用 8090 端口（8080 被别的项目占着）。秘书 App 的入口用 8091。
- 常驻服务是从这个目录直接跑的。重启它们之前先看 `git status`：`local_helper/`、`collectors/` 下有没提交的改动就不重启，不然会把改到一半的代码装上去。建表脚本升了级：先停服务，再 `local-helper migrate`，再启动。
- cloudflared 用 Homebrew 装了，2026-12-24 登录了，没起、没建隧道：入口的问题修好、验收完以前不开。推送的 Sandbox 钥匙在 `data/secretary/`，填进 `.env` 了。子域名定为 `lh.smarttally.bid`，和用户的 smarttally 共用一个域名：只加这一条记录，它的 DNS 记录、隧道和全域名的设置（例如 Bot Fight Mode）都不动。App 的 bundle id 是 `bid.smarttally.secretary`（`app/Config/App.xcconfig`）。另一个项目有自己的 cloudflared 常驻任务（`bid.smarttally.relay.cloudflared`，用它自己目录里的程序），不要碰。
- 项目放在“桌面”里。现有的常驻任务都用 Homebrew 的 Python 起，它已经有读写这里的权限；换一个新程序来读写这个目录，系统可能弹权限框。
- iCloud 的“桌面与文稿”同步是关的，Time Machine 没配（2026-12-09 查过）。项目在桌面上：这两样只要打开一样，屏幕录像、钥匙、`.env` 就会跟着出本机；发现被打开了要马上告诉用户。
- 屏幕记录用 Screenpipe 命令行版（`~/.local/screenpipe`，数据在 `~/.screenpipe`），启停见 [docs/mac.md](docs/mac.md)。
- 向量模型：Ollama + `qwen3-embedding:0.6b`（1024 维），`brew services` 常驻，只听 127.0.0.1:11434。
- 语音转文字的模型（Qwen3-ASR-0.6B int8 + Silero VAD，共 972 MB）在 `data/models/`，不进 git；sherpa-onnx 2.0.3 装在 `.venv` 里。装法和四个文件的摘要见 [docs/语音转文字.md](docs/语音转文字.md)。
- Antigravity 桌面版和命令行 `agy`（1.6.1，`~/.local/bin/agy`，2026-12-20 按官方清单下载、核对过指纹和签名，没跑它的 `install`）都装着，命令行还没登录。条款（第 6 节，2026-12-20 查）允许无界面运行、被别的程序当工具调；不许把登录凭证拿到别的软件里用，不许当别的程序的后端，所以秘书 App 的回答不走它。它没有关掉全部工具的开关，默认能读本机文件，只能在系统沙箱里起，并且要加 `--no-server`（它默认接到一个共用的后台服务上，那个服务不在沙箱里）。用户在设置里关掉 Enable Telemetry 以前，不拿它问用户的事。
- 每日新闻：云端定时任务“每日 local-helper 方向新闻”，每天 9:00（伦敦时间）跑，结果推送到用户手机。项目方向变了就更新它的说明。
- 本地 AI：局域网里一台 Windows 电脑上的 Qwen 35B 聊天模型，地址和用法见 [docs/模型接口.md](docs/模型接口.md)。匿名化、提取、看图描述、总结默认接它；它不能算向量。这台模型优先给 local-helper 用，用户平时不用它（2026-12-08 定）：有活就用，不用等它空闲。2026-12-22 起由 Basalt 跑（以前是 Strata），型号名 `qwen4-35b-a3b`，思考档位用 `reasoning_effort` 选（none / low / high / xhigh）。JSON Schema 真的约束输出：每个调用都带一份，可选值里要留一个“都不是”，不然没有合适的它也只能挑一个。模型对提示词的措辞很敏感（加一句话就可能翻转边界例子）：改提示词必须升版本号、重跑那几组评测。
- 常驻任务连 Windows 那台走本机转发（2026-12-20 装上）：`.env` 里的地址是 `http://127.0.0.1:18080/v1`，launchd 在这个口听着，每个连接起一个系统自带的 `nc` 接到 Windows 那台的 8080（任务名 `local-helper.model-relay`）。原因：常驻的 Python 直连局域网要过系统的“本地网络”权限，这个权限开着也会断（装 App、编译秘书 App、某些网络变化会让系统重算放行规则并卡住，到下一次网络变化才恢复；12-09 四次共 171 分钟，12-19 一次 10 小时 40 分钟），系统程序 nc 不归它管。经过和退回的办法见 [docs/mac.md](docs/mac.md)。从终端里起的程序两个地址都连得上。只换代码不升建表时，用 `launchctl kickstart -k` 重启；用 `bootout` 停的，等它注销了再 `bootstrap`。
