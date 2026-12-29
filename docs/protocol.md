# 上传协议（给 iPhone App 和其他采集端）

> Rules for collectors, worked examples, and failure handling: [collector contract](collector-contract.md).
>
> 本文说明当前收件格式。库代次、换设备、换账户怎么认见[采集约定第 3 节](collector-contract.md#3-identity)。采集器怎么说读过哪一段、还缺哪一段，见[采集约定第 6 节](collector-contract.md#state-what-was-read)，读出来看第 5 节的 `GET /v1/coverage`。现有提交仍须遵守下方字段白名单，新设计须先通过对应验收。

采集端只做三件事：读出数据、原样打包、送到服务器。不做汇总，不做解释。

## 1. 配对

服务器上执行 `local-helper pair-code`，得到一个 15 分钟内有效的一次性配对码。App 里输入它：

```
POST /v1/pair
{"code": "3fa1-09bc-77de", "name": "我的 iPhone", "platform": "ios"}
→ {"device_id": "dev_…", "token": "lh_…", "scopes": ["write"]}
```

令牌存进 iPhone 的钥匙串。此后每个请求带 `Authorization: Bearer lh_…`。
手机的令牌只有写权限，读不到库里的任何内容。

## 2. 上传一批数据的固定步骤

```
1. POST /v1/blobs/held            {"sha256": ["…", "…"]}  → {"held": […], "missing": […]}
2. PUT  /v1/blobs/sha256:<指纹>    正文 = 文件原始字节      （只传 missing 里的；请求头 Local-Helper-Source 写它是哪个来源的）
3. PUT  /v1/batches/sha256:<指纹>  正文 = 这批记录（JSONL，建议 zstd 压缩）
```

指纹 = 正文字节的 SHA-256（64 位小写十六进制）。服务器会重算，对不上就拒收。
因为地址里带着内容的指纹，每个请求都可以原样重发，结果不变；一批的回答也和第一次一样，只是 `status` 是 `duplicate`。

一批的正文可以不压缩，也可以用 zstd 或 gzip，几帧接在一起也行，每一帧都读到结束标记。断在半截的、后面有多余字节的：422，什么都不收。
正文最多 64 MiB（`max_batch_bytes`），解开以后最多是它的 4 倍，256 MiB（边解边数，超过了马上停）；一批最多 200,000 行。

第 1 步的“有”只有一个意思：登记着，文件也在文件库里，大小和登记的一样。登记着、文件没了（或者大小不对）的在 `missing` 里，第 3 步引用了它也回 409；
照常再传一遍（第 2 步）就补上了，以前引用它的记录跟着就取得到；缺着它的时候没整理进检索、事件的，自己重新整理。看图描述记着“文件库里没有这个文件”的，用 `local-helper retry screen_descriptions` 重做。
常驻的投影器每天把登记的和文件库里的对一遍，结果在 `GET /v1/status` 里投影器 `erase_rules` 的 `state.files_check`：`at` 什么时候对的，
`files` 登记着、文件不在或大小不对的几个，`batches` 封存的批次里文件不在的几个，`first` 头 5 个是哪几个。不是 0 的，`projector.log` 里写一行错误。补上以后，下一次对的时候才变回 0。
整个文件库一时读不了（盘没挂上、目录没了、没有权限）不算少了哪个文件：取文件、取图回 500，不是 404；投影器停在那条记录前面等着（`last_error` 写着），好了从那儿接着处理。

一批只有两种结果。收下了（200）：每一条都有着落，书签也走了。别的：什么都没变，这批没登记，书签没动。

```json
{"status":"stored","records":3,"new":1,"same":1,"refused":1}
```

| 项 | 含义 |
|---|---|
| `records` | 这批几条，就是后面三样加起来 |
| `new` | 新存的 |
| `same` | 总账里已经有、没存的（第 3 节的版本规则） |
| `refused` | 本人删掉的，这次拒收或补删的 |

有一行不对，整批不收，回 422，说得出是哪几行、为什么：

```json
{"error":"bad_batch","detail":"第 3 行：gone 只能是 true 或 false（一共 2 行不对）","bad":[{"line":3,"error":"gone 只能是 true 或 false"},{"line":7,"error":"缺少 t_event_ms"}]}
```

`line` 从 1 数，批次头算第 1 行。`bad` 最多列前 100 行，不带那几行的内容；整批读不了的（压缩坏了、太大）是空的。
采集端把这几条单独放开（手机挪进隔离区，搬运器、邮件采集器记进书签的 `stuck`），别的再送。

| 服务器回答 | 含义 | 采集端怎么办 |
|---|---|---|
| 200 / 201 | 每一条都有着落（重复的批次也回 200） | 删掉发件箱里这一批，书签照常往前走 |
| 409 `missing_blobs` | 记录引用的文件还没传 | 传完 `missing` 里的文件，原样重发这批 |
| 409 `bookmark_changed` | 只有带着 `if_cursors` 的批次会有：问过书签以后，别的写的换过它，`sources` 写哪几个来源。记录、文件、书签都没存 | 重新问书签。换的是别的流的那一项：带上它再送；换的是自己这一项：停 |
| 409 `bookmark_protected` | 只有没带 `if_cursors` 的批次会有：要改掉、去掉的书签里有只能带着条件换的一项，`sources` 写哪几个来源。记录、文件、书签都没存 | 停。原样重发没用：来源编号不变，换成会带条件的采集器（[采集约定第 6 节](collector-contract.md#6-the-bookmark)）。不要为了绕过它换一个编号；真是另一个来源，才另外选定，由本人单独确认（[第 3 节](collector-contract.md#3-identity)） |
| 403 `not_authorized` | 用户没有允许采集或保留这一批里的某个来源，或者不许这台设备看它、这一批却带着它的书签（[authorization.md](authorization.md)），`denied` 写哪个来源、哪一项、为什么。记录、文件、书签都没存 | 书签留在原处，等用户允许后再发 |
| 413 | 这批太大 | 拆小再发 |
| 422 | 有几行不对、压缩坏了，或指纹对不上。什么都没收 | 原样重试没用；把不对的那几条挪到隔离区等人看，别的再送 |
| 401 / 403 | 401：没有令牌，或者令牌作废了。403：令牌有效，但没有 `write` 权限 | 停止上传，提示重新配对 |
| 5xx、超时、连不上 | 服务器暂时不可用 | 留在发件箱，稍后重试 |

### App 必须守的四条规矩

1. **先写发件箱，再挪书签。** 读到一批数据，先把它写成手机上的一个文件，再把“读到哪儿了”往前挪。
2. **服务器回答成功之前，不删发件箱里的文件。** 服务器一周连不上也不能丢。
3. **用系统的后台传输（background URLSession）发，一批一个请求。**
4. **发件箱文件的保护级别设成“开机后解锁过一次即可读”**，否则锁屏时被系统唤醒读不出文件。

### 经加密层上传（秘书 App）

秘书 App 在外面只够得到秘书入口（`/lh`），健康、位置、运动、日历、口述备忘走那一层（[秘书接口.md](秘书接口.md) 第 3.6、3.7 节），不走上面三步：

- 文件（录音）：`POST /v1/blobs/held` 问，`PUT /v1/blobs/sha256:<指纹>` 一块一块传（每块最多 512 KiB，断了从 Mac 收到的地方接着传），意思和上面第 1、2 步一样。
- 记录：`POST /v1/batches`，一批是 `{"records":[…]}`，每条就是第 3 节的一行，每条带 `t_captured_ms`；带文件的在 `blobs` 里按指纹引用。没有批次头（书签留在手机上）。只收 `iphone:` 开头的来源。
- 回 `200` `{"records","new","same","refused"}`：删掉这一批。回 `409` `missing_blobs`：先传 `missing` 里的文件，再原样重发。回 `422` `bad_batch`：不对的那几条挪进隔离区，别的再送。外层 `401`：停止上传，提示重新配对。别的（外层错误、`500`、连不上、超时）：留在发件箱，下次再送。
- 第 3 条规矩改成：一批一个请求，在 App 醒着的时候发普通请求，不用系统的后台传输（加密层的请求要当场签名、当场解开回答）。第 1、2、4 条照旧。

## 3. 一批记录的格式

每行一个 JSON 对象。第一行是批次头，其余每行一条记录。

```json
{"local_helper_batch": 1, "created_ms": 1764547200000, "cursors": {"iphone:health": {"anchor": "…"}}}
{"source": "iphone:health", "kind": "health.sample", "ext_id": "9A1F…", "t_event_ms": 1764547200000, "payload": {"type": "heart_rate", "value": 62, "unit": "count/min"}}
```

| 字段 | 必填 | 含义 |
|---|---|---|
| `source` | 是 | 来源，如 `iphone:health`。同一个来源的数据共用一个书签和一个“最后收到时间” |
| `kind` | 是 | 种类，小写加点号，如 `health.sample`、`screenshot` |
| `ext_id` | 否 | 来源自己的编号（HealthKit 的 UUID、照片的 localIdentifier……）。不填就用内容指纹 |
| `t_event_ms` | 是 | 事情发生的时间，毫秒时间戳，是数字。几个时间都要在公元 2 年到 9998 年之间 |
| `t_event_end_ms` | 否 | 结束时间（一段睡眠、一次到访） |
| `tz_offset_min` | 否 | 当地时区与 UTC 相差的分钟数（北京是 480），整数 |
| `t_captured_ms` | 否 | App 读到它的时间，各版按它排先后（见下面“同一条记录的版本”）。不填用批次头的 `created_ms`。会从头再读一遍的采集端要写一个再读还是它的时间（比如那一行自己的时间），不写“现在”：不然每读一遍都像新说的一次，会多出版本 |
| `gone` | 否 | 只能是 `true` 或 `false`。来源那边删除了这条时填 `true`，`payload` 可以只剩认它要的几项。总账里只是追加一版，不会真的删（本人要真删用 `local-helper erase`，见 [删除.md](删除.md)）；时间序列、事件、检索里这条以前的东西清掉 |
| `payload` | 否 | 来源给的字段，一个对象，原样放。上限 512 KB，更大的东西作为文件上传。不能有 NaN、无穷大；字符串里不能有空字符（`\u0000`）和落单的代理字符，数据库存不下，发之前去掉 |
| `blobs` | 否 | 引用的文件：`[{"sha256": "…", "role": "original", "mime": "image/png", "name": "IMG_1.png"}]` |

`cursors` 是采集端的书签。它和这批记录在服务器上同时生效。
采集端每次开始前调用 `POST /v1/exchange {"sources": ["mac:screen"]}` 取回书签，接着往下读。来源是 `null` 有两种：回答的 `denied` 里没有它，是从没收到过，从头开始；
`denied` 里有它，是没被允许采集、保留，或者不许这台设备看，书签不给（存着的不动）：不是空的，停下来报错，准了以后从原来的地方接着来（[authorization.md](authorization.md)）。

几个写的共用一个来源时，书签要带着条件换：对表的回答里 `if_cursors` 是每个来源的书签现在的版本（没收到过、清空过的也有），批次头写 `"local_helper_batch": 2`，把它原样放进 `if_cursors`。
`cursors` 里的每个来源都要有。书签还是那一版才收，比对和存记录、换书签在同一个事务里；不是就整批不收，回 409 `bookmark_changed`。
回答里没有 `if_cursors` 的服务器不会这样换，也不收写着 2 的批次头，所以不会收下了、却没看条件。写 1 的照旧，谁后写算谁的，只有一样例外：一条流的那一项里写着 `"conditional": true`，或者有还没用掉的 `confirmed_by_owner`，
没带条件的批次就要原样带着它，改了、去掉了整批不收，回 409 `bookmark_protected`。要清空它，也带着条件清（[采集约定第 6 节](collector-contract.md#6-the-bookmark)）。
书签里一条流的 `confirmed_by_owner` 只有本人的 `local-helper confirm` 能写，采集端只能原样带着或者去掉，写别的值整批不收（422）。

iPhone App 不用这个接口：它的书签在手机上，秘书入口（8091）不收批次头。

只有上面这几个字段。写了别的（比如把 `payload` 拼错了），这一行不对：不当成没写，不然存下来的是一条空的。来源自己的东西都放在 `payload` 里，里面叫什么都行。

有一条字段不对（类型不对、缺了、多了不认得的、这个入口不收的来源和种类），整批不收（第 2 节的 422）。8090 和秘书入口用的是同一套检查。

### 同一条记录的版本

同一条 = `source`、`kind`、`ext_id` 都一样。内容 = 来源说的全部：`payload`、`gone`、开始和结束时间、时区偏移、每个附件（指纹、角色、名字、类型；不分先后）。
来源每说一次，按采集时间（`t_captured_ms`）放进这条记录的历史：

1. 同一个采集时间、同样的内容，总账里有了：重传，不存。
2. 采集时间不晚于它的里头，最新的那一次内容和它一样：没变，不存，只记一笔“这个时候还是这样”（表 `record_seen`，没有内容）。
3. 别的：存成新的一版。改回以前的值、删了又恢复，都是新的一版。
4. 晚到的旧一版插在一次“没变”前面：那一次其实是又变回来了，把它也补成一版。

当前版本是采集时间最新的那版，同一刻里后到的（`seq` 大的）算。它的内容总是来源最后一次说的，和分几批送、谁先到、重送几遍无关。
彻底删掉的版本不算，当它没有。没存新版的，回答里算 `same`。

这台 Mac 上的程序自己写的（来源 `secretary`、`mac:gateway`、`local-helper`），写在最后的就是当前版本：采集时间取它写的时刻，和这条最后一次的时刻加 1 毫秒，两个里晚的那个。
Mac 的钟往回拨过也一样，所以按 `seq` 认的（App）和按采集时间认的是同一版。采集端送来的照它们自己的时刻，不动。

例子在 [tests/vectors/versions.json](../tests/vectors/versions.json)，别处要照着做的（比如 App 的测试里那个假的 Mac）也拿它对。

本人删掉的（`local-helper erase`，见 [删除.md](删除.md)）再上传：按身份删的（秘书的对话、问答，整件删掉的办的事的每一条）拒收；落在某次删除的时间窗里、
符合那次条件的，收下以后马上补删（窗外的版本、窗外的新版本照收）。回答照样成功，`refused` 是这两样一共几条（`new` 里不算），
封存的批次里不留它们的行。文件照常传：删掉的文件又传上来、没有记录在用，收完就删掉。
MP4 段（`screen.video`）里有删掉的帧，或者落在删过的窗里、总账里又没有记录的帧（同一批里送来的算有）：收，那几帧换成黑帧，`frames` 里这几帧记上 `"erased": true`；全是这样的帧：这一段不收。要换黑、可是这个 MP4 编不出来（文件坏了，或者两分钟没编完）：这一行不对，整批不收（第 2 节的 422），`error` 里写着原因。早就在总账里的一段，这一批的帧要它换黑：文件坏了，那一段整段删，这一批照收；没坏、这一次没编成，不对的是帧那几行，过一会儿再送就行。`gone` 的段不能带文件。

### 书签里没收成的

Mac 上的两个采集器（搬运器、邮件）的书签只走到有着落的地方：收进了总账，或者问过、那头已经没有了。书签里另有：

- `ahead`、`stuck`：有几个自己坏了（取不出来、总账不收，后面的都成）。`ahead` 是已经看到第几个，`stuck` 是没收成、那头还在的，
  `{"编号": "为什么（哪天起）"}`。书签停在它们前面，后面的照搬，每一轮再试它们。
- `down`：停住了，这一个起一个也收不成，往后看了五页、又看了最后一页都没有成的，或者整张表、整个文件夹问不出来。
  `{"from": 从第几个起, "why": 为什么, "day": 哪天开始的, "ids": [试过的那几个]}`。书签不动，每一轮再来；有一个收成了就没有这一项。
  换了原因就写新的，日子还是开始的那天。第一次收，那头最早的是第几个还没问出来就停住了，另有 `"fresh": true`：问出来以前都算第一次，以前就删了的不算丢。
- `lost`：没收成，那头又删掉了，找不回来的；停了很久、还没看过就删了的也算（按编号数，中间本来空着的号也在里面，是“最多”几个）。第一次收以前那头就删了的不算。
  `{"n": 一共几个, "last": 最后一个的编号, "why": 它为什么没收成, "day": 哪天发现的}`，一直留着。

`stuck` 和 `down` 都没有 = 书签以前的每一个都有着落，也没有停住。

- 邮件：写在那个文件夹自己的一项里，`{"mailboxes":{"INBOX":{"uidvalidity":7,"last_uid":41,"ahead":58,"stuck":{"42":"…"}}}}`。
- 搬运器：前三样放在 `late` 里，按哪张表，`{"frame_id":41,…,"late":{"frame_id":{"ahead":58,"stuck":{"42":"…"}}}}`；`late` 里没有这张表，就是都有着落、没有停住。
  整个 Screenpipe 问不通：哪张表都不算停住，另写一项 `"late":{"Screenpipe":{"down":{"why":"…","day":"…"}}}`（没有 `from`、`ids`；换了原因就写新的，日子不变），问通了就去掉。
  `lost` 另放一项，`{"lost":{"frame_id":{…}}}`。书签里的 `library` 是这些编号属于哪个 Screenpipe 的库（哪天建的）。

`GET /v1/status` 每个来源的 `stuck` 把没收成的、停住的列成一行一个（`INBOX 42：…`、`frame_id 从第 42 个起停住了（…）：…`、`Screenpipe 整个停住了（…）：…`），空的就是都收了，`lost` 列丢了的。

## 4. 各类数据怎么填

服务器不需要认识每一种 `kind`。只要 payload 符合下面的形状，就会自动进对应的存储。

### 数值和坐标 → 时间序列存储

| payload 的形状 | 例子 | 进哪个序列 |
|---|---|---|
| `value` 加 `type` | `{"type": "heart_rate", "value": 62, "unit": "count/min"}` | `<kind>.<type>` |
| `metrics` 加 `key` | `{"key": "com.tencent.xin", "metrics": {"seconds": 1260, "pickups": 4, "notifications": 12}}` | `<kind>.seconds` 等，`key` 是维度 |
| `lat` 加 `lon` | `{"lat": 51.5, "lon": -0.12, "accuracy_m": 5}` | `<kind>` |
| `samples` | `{"samples": [{"t_ms": …, "lat": …, "lon": …}, …]}` | 每个采样点一行 |

**高频数据用 `samples` 成块发送**：比如每秒一个定位点，十分钟装成一条记录。
在压力测试里，成块发送的入库速度约是“一个点一条记录”的 4.7 倍，
日志里每个点占的空间约是八分之一（40 字节对 332 字节），细节一点不丢。

建议的种类：

| 数据 | source | kind | ext_id | payload |
|---|---|---|---|---|
| 健康采样 | `iphone:health` | `health.sample` | HealthKit 的 UUID | `type`、`value`、`unit`、`identifier`（HealthKit 的类型名），HealthKitReporter 给的其余字段原样（`harmonized`、`device`……） |
| 睡眠 | `iphone:health` | `health.sleep` | UUID | `type` 是阶段（`in_bed`、`asleep`、`awake`、`asleep_core`、`asleep_deep`、`asleep_rem`），`value` 分钟，`unit` 是 `min`；起止时间用 `t_event_ms` 和 `t_event_end_ms` |
| 锻炼 | `iphone:health` | `health.workout` | UUID | `type` 是运动种类（`walking`……），`value` 分钟（不算暂停），`unit` 是 `min`；起止同上 |
| 锻炼路线 | `iphone:health` | `health.route` | `<路线的 UUID>\|<这一段第一个点的毫秒>` | `type` 是 `workout_route`，`route` 是路线的 UUID，`samples` 最多 600 个点（字段同连续定位）。一条路线拆成几段，每段一条记录 |
| 连续定位 | `iphone:location` | `location.track` | 块里第一个点的毫秒 | `samples`，每个点带 `t_ms`、`lat`、`lon`、`accuracy_m`、`altitude`、`vertical_accuracy_m`、`speed`、`course`，有的话还有 `speed_accuracy`、`course_accuracy`、`floor`、`simulated`（系统说这个点是模拟的） |
| 到访地点 | `iphone:location` | `location.visit` | 到达的毫秒；不知道什么时候到的写 `d<离开的毫秒>` | `lat`、`lon`、`accuracy_m`、`arrival_ms`、`departure_ms`；离开时间也写在 `t_event_end_ms`。离开以后再送一版 |
| 屏幕使用（每小时每个 App） | `iphone:usage` | `usage.app` | `小时\|App 标识` | `key` = App 标识，`metrics` = `seconds`、`pickups`、`notifications` |
| 网站使用 | `iphone:usage` | `usage.web` | `小时\|域名` | `key` = 域名，`metrics` = `seconds` |
| App 打开、关闭 | `iphone:usage` | `usage.event` | 不填 | `key` = App 名，`type` = `open` 或 `close`，`value` = 1 |
| 运动状态 | `iphone:motion` | `motion.activity` | 开始的毫秒 | `type` 是最具体的一个状态（`automotive` > `cycling` > `running` > `walking` > `stationary` > `unknown`），`value` 是置信度（0–2），`confidence`（`low` / `medium` / `high`），六个状态各一个 `true` / `false` |

手机上删掉的：健康样本送一条 `gone`（同一个 UUID，`payload` 只有 `type`、`identifier`；HealthKit 不说它原来是什么时候的，`t_event_ms` 写发现删除的时间）；锻炼路线按每一段自己的 `ext_id` 各送一条 `gone`。时间序列里这条（这一段）的点清掉。

### 文字 → 全文检索和向量存储

payload 里有 `title`、`subject`、`name`、`text`、`body`、`ocr_text`、`content`、`summary`、`note`、
`transcript`、`url` 任何一个，就会被检索到。

| 数据 | source | kind | payload | 文件 |
|---|---|---|---|---|
| 截图 | `iphone:photos` | `screenshot` | `ocr_text`（手机上识出的字，可以没有）、`width`、`height` | 原图 |
| 照片 | `iphone:photos` | `photo` | `lat`、`lon`、`camera` | 原图 |
| 通知 | `iphone:notifications` | `notification` | `app`、`title`、`body` | |
| 新来的短信 | `iphone:messages` | `message` | `sender`、`text` | |
| 分享进来的东西 | `iphone:share` | `share` | `title`、`url`、`text`、`app` | 分享的文件 |
| 口述备忘 | `iphone:voice` | `voice.memo` | 见下 | 录音 |
| 日历 | `iphone:calendar` | `calendar.event` | 见下 | |
| 通讯录 | `iphone:contacts` | `contact` | `name`、`phones`、`emails`、`org` | |
| 付款 | `iphone:wallet` | `transaction` | `merchant`、`value`（金额）、`currency`、`card` | |
| 手动记一笔 | `iphone:manual` | `note` | `text` | |
| 邮件 | `mail:<地址>` | `email` | 由服务器上的采集器产生，见下 | 整封邮件的原始字节 |

邮件（`mail:<地址>`，`email`，`collectors/imap_mail.py`）：

- `source`：`MAIL_SOURCE` 写的那个，必须写，定下来就不改。`<地址>` 是定它那时的地址，以后换了邮箱地址、登录名也还是原来的（[采集约定第 2 节](collector-contract.md#2-declare-the-source)）。
- `ext_id`：原信的 SHA-256。同一封从两个文件夹取到、字节一样的是一条；字节不一样的各是一条，Message-ID 相同也一样（那是写信的人填的）。
- `payload`：`subject`、`from`、`to`、`cc`、`date`、`message_id`（信里的头，有的才有）、`size`。几个头加起来放不下的，每个头只留前 16,000 个字，`headers_cut` 是 `true`；整封信在文件里。
- `t_event_ms`：信自己的 Date。没有、读不懂的，`time_from` 写明从哪儿来：`received`（它自己最上面那个 Received）、`server`（邮箱记的收到时间）、`file`（导入的那个文件的时间）、`unknown`（都没有，时间记成 0）。照 Date 来的没有 `time_from`。
- `t_captured_ms`：和 `t_event_ms` 一样，所以从哪个文件夹取、再取几遍都是同一版。

日历（`iphone:calendar`，`calendar.event`）：

- `ext_id`：不重复的日程是日程的编号；重复的日程每次一条，`<日程的编号>|<这一次原定开始的毫秒>`（改到别的时间也不变）。起止用 `t_event_ms`、`t_event_end_ms`；`tz_offset_min` 按日程自己的时区，全天的、不带时区的不填。
- 全天的另写 `start_day`、`end_day`：第一天和最后一天的日期（`"2026-12-25"`，最后一天也算；只有一天的两个一样），手机日历上显示的是哪几天就写哪几天。读的一方只看这两个日期，在哪个时区都是那几天；`t_event_ms`、`t_event_end_ms` 是手机当时那个时区的零点，换了时区就差一天，不看。不是全天的不写这两个。
- `payload`：`title`、`place`、`note`、`calendar`、`calendar_id`、`account`、`all_day`、`start_day` 和 `end_day`（全天的才有，见上）、`status`（`none` / `confirmed` / `tentative` / `canceled`）、`availability`、`event_id`、`occurrence_ms`、`detached`（从重复的日程里单独改过的那一次）；有的话还有 `external_id`、`url`、`time_zone`、`created_ms`、`modified_ms`、`organizer`、`attendees`、`recurrence`、`alarms`、`place_lat`、`place_lon`。
- 人（`organizer`、`attendees` 的每一项）：`name`、`url`（多半是 `mailto:`）、`status`、`role`、`type`、`me`（是不是机主）。
- 每次全扫，只送新的和改了的。不见了的不都是删了：还没过完的送一条 `gone`（删了，或者那个账户从手机上退出了）；同一个日程换了编号还在的（账户重新同步过、重复的日程改了时间，照服务器给的 `external_id` 认），原来那一条送 `gone`；过完了的，只有 13 天以内、它那个日历别的日程还在手机上的才送 `gone`，别的不送：手机的日历可以只同步往前一段（最短 2 周），账户也会退出，那些事是真有过的。他自己改不了的日历（订阅的、别人共享给他只让看的）里，已经开始了的，有依据才送 `gone`，没有就留着，因为很多订阅过完一件就去掉一件。依据有三样：换了编号还在的（名字和时间都一样的也算：有的订阅每刷新一次，`external_id` 也全换）；`external_id` 还在、改到了别的时间的；那个日历过完的也留着的，就是主办方去掉的：它还列着一个过完了的日程，开始、结束都不比不见了的这个晚（重复的、全天的不能当这个依据；不重复的，`external_id` 还在的是改了日子，不是去掉了，不看这一样）。改到别的时间的这样认：`external_id` 还在，最早的一次不比它晚；重复的同一次（编号里原定的时间一样）还在；不重复的，没见它开始过、看到的时候它也还没过完，现在列在后面；重复的，这次多出来的里面，它和它的下一次往后挪了一样多（见过它开始的、看到时已经过完了的，挪去的那一次也得已经开始了）。过完了才看到的不算改到后面：推迟了，还是有过了、同一个日程给下一次接着用，分不清，留着。后两种和“过完的也留着”只在它不见了的那一次看，那时没依据就留着，以后别的几次怎么改都不再动它。`gone` 的 `payload` 是空的。没有改动就不送，`local-helper status` 过 24 小时把这个来源标成 stale，不要紧。
- 进检索（关键词和按意思：标题、地点、备注，加组织者、参与人的名字）和事件表 `events`，一个日程一行，`type` 是 `calendar`，`extractor` 是 `events_calendar`，`data` 是 payload 原样，`identifiers` 是 `event_id`、`external_id` 和 `ext_id`；改了换掉，`gone` 清掉。锻炼、到访不进 `events`，在时间序列里。

口述备忘（`iphone:voice`，`voice.memo`，秘书 App 里自己的录音页录的）：

- `ext_id`：这条备忘在手机上的编号（小写 UUID）。`t_event_ms` 开始录的时刻，`t_event_end_ms` 停下的时刻，`tz_offset_min` 录的时候的时区。
- `payload`：`duration_s`（录了多少秒，从文件里读，可以带小数）；`stop`（怎么停下的：`user` 按了停止、`interrupted` 被打断（接了电话、Siri、闹钟，这一段到此为止）、`limit` 录满 4 小时、`failed` 录音器出错、`recovered` 没正常收尾，下次打开 App 时找回的）；`continues`（可以没有：被打断后系统让接着录，App 自动开的新一段带它，值是上一段的 `ext_id`；一次录音被打断几次就连成一串）；`transcript`（手机上转出来的文字，可以没有）。
- `blobs`：一项，`{"sha256":"<录音的指纹>","role":"original","mime":"audio/aac","name":"<ext_id>.aac"}`。录音是 ADTS 的 AAC（`.aac`，单声道，44.1 kHz，64 kbps）：一帧一帧自带帧头，录到一半 App 被杀也读得出来（m4a 停下时才写样本表，没收尾就整段读不了）。文件先传好再送记录：秘书 App 经入口分块传（[秘书接口.md](秘书接口.md) 第 3.7 节），别的采集端用上面第 2 节的 `PUT /v1/blobs/sha256:<指纹>`。
- 手机上删掉的送一条 `gone`（同一个 `ext_id`，`payload` 是空的，不带 `blobs`）。
- 有 `transcript` 的按它的字进检索（关键词和按意思）。
- Mac 转出的文字，秘书照你对它说的话筛：说了时间要做的、要提醒的建成提醒（说了“提醒我”这类字的算你明说的，只说了几点要做什么的标“我听出来的”），以后该回头问一句的记成跟进，在“秘书”对话里说一句记下了什么，每一处替你定的都写一条决定记录（[秘书后台.md](秘书后台.md)「口述备忘」「它会替你定哪些事」）。手机用 `POST /v1/memos` 取自己传的备忘转出的文字（[秘书接口.md](秘书接口.md) 第 3.8 节）。
- 不管有没有 `transcript`，录音都在 Mac 上转成文字（[语音转文字.md](语音转文字.md)，投影器 `voice_transcripts`）：存在表 `voice_transcripts`（各段的起止秒数和字、全文），文字另成一条进检索和向量（`kind` 是 `voice.transcript`，`seq` 是这条备忘），`/v1/records/{seq}` 带 `transcript`。认录音按种类和 `role`（`original`），不看 `mime`、扩展名：ffmpeg 解得开就行（m4a、ADTS 的 `.aac`、CAF 里的 PCM 都测过）。

```json
{"source":"iphone:voice","kind":"voice.memo","ext_id":"5d0f8c2e-3b7a-4f1e-9c6d-8a2b4e6f1a3c","t_event_ms":1796810400000,"t_event_end_ms":1796810400600,"tz_offset_min":0,"t_captured_ms":1796810405000,"payload":{"duration_s":0.6,"stop":"user"},"blobs":[{"sha256":"968381111b74…","role":"original","mime":"audio/aac","name":"5d0f8c2e-3b7a-4f1e-9c6d-8a2b4e6f1a3c.aac"}]}
```

### Mac 屏幕（由 Mac 上的 Screenpipe 搬运器产生）

Screenpipe 库里用户的数据全部搬进来，每张表一种或几种 `kind`，来源都是 `mac:screen`。payload 基本是 Screenpipe 那一行的原样（列名不改，二进制的列写成小写十六进制），另加几项对上别的记录用的字段。

| 数据（Screenpipe 的表） | kind | ext_id | t_event | payload | 文件 |
|---|---|---|---|---|---|
| 一帧屏幕（`frames`） | `screen.frame` | 显示器-毫秒时间 | 截图时间 | `app`、`window`、`url`、`text`、`text_source`、`display`、`trigger`、`screenpipe_frame_id`、`width`、`height` | 平时不带（图在 `screen.video` 里）。截下 70 分钟还没压进 MP4 的，再发一版带 JPEG。2026-12-08 22:23 以前的帧带一张 JPEG |
| 一个 MP4 段（`video_chunks`） | `screen.video` | MP4 的文件名 | 第一帧到最后一帧 | `video_chunk`（这一段的全部字段）、`frames`（每一帧的 `ext_id`、它是 MP4 的第几帧 `offset_index`、截图时间 `timestamp`） | MP4（`video/mp4`） |
| 一帧的界面元素和其余的列（`elements`，`frames` 里 `screen.frame` 没带的列） | `screen.elements` | 同一帧的 ext_id | 截图时间 | `screenpipe_frame_id`、`elements_frame_id`（元素是哪一帧的）、`rows`（几个元素）、`focused`、`document_path`、`semantic_run_id` | 这一帧的元素：`elements` 表的行原样排成 JSON 数组、zstd 压缩（`application/zstd`）。没有元素的帧不带 |
| 一个界面事件（`ui_events`） | `screen.ui_event` | 事件类型-微秒时间，如 `click-1796763606000001` | 事件时间 | `ui_events` 的一行，另加 `frame_ext_id`（对上的那一帧） | |
| 一次解析（`semantic_runs`、`semantic_run_items`） | `screen.semantic_run` | `input_fingerprint`；分成几条的，第 2 条起加 `\|2`、`\|3` | 解析时间 | 这一行，另加 `items`（解析出的条目，按顺序：`local_id`、`item`（条目的 ext_id）、`kind`、`parent_local_id`、`sort_order`、`source_node_ids`）、最早对上的一帧（`screenpipe_frame_id`、`frame_ext_id`、`app`）。一条放不下的分成几条，见下 | |
| 解析出的一条（`semantic_items`，说话人并进来：`semantic_item_actors`、`semantic_actors`、`semantic_actor_aliases`） | `screen.message`、`screen.conversation`、`screen.document`（Screenpipe 的 `kind` 前面加 `screen.`） | `version_fingerprint` | Screenpipe 第一次解析出它的时间（`created_at`） | 这一行（`metadata_json` 解开成 `metadata`），另加：第一次出现的那次解析（`run_id`、`local_id`、`parent_local_id`、`sort_order`、`app_id`、`parser_id`、`app_version`，上一级是对话时对话的标题 `conversation`）、那次解析最早对上的一帧（`screenpipe_frame_id`、`frame_ext_id`、`app`）、说话人（`actor` 是原样的叫法，`actor_id`、`actor_name` 是 Screenpipe 认定的人） | |
| 显示器排布（`display_layout`） | `screen.display_layout` | 毫秒时间 | 那一刻 | `id`、`timestamp`、`reason`、`layout`（`layout_json` 解开） | |

- `t_captured_ms` 就是 `t_event`，带 JPEG 的那一版 `screen.frame` 晚 70 分钟：都由那一行算出来，从头再搬一遍还是它，不会多出版本。
- 一次解析的条目太多、一条放不下（512 KB）的，分成几条 `screen.semantic_run`：别的字段都一样，`items` 各带一截（这一截的上一级，比如对话，每条里都有），`part` 是第几条、`parts` 一共几条。没分的没有这两项。
- 别的 `payload` 放不下的：全文（JSON，zstd 压缩）存成它的一个文件，`role` 是 `payload`；`payload` 里的长字截短，`cut` 是 `true`。
- `screen.frame` 按片段进检索；`screen.message` 进检索（关键词和按意思），同一个 App、同一个对话里同一个人说的同一段话只进一次，留第一次看到的那条：Screenpipe 每看一次对话窗口，看得见的消息各记一行。其余种类只留在总账里。
- `screen.ui_event` 的 `element_value`：切 App、切窗口那一刻焦点输入框里的字（键盘、剪贴板不记，这一列照样有）。`text_content` 也照搬。
- 消息没有说出来的时间（Screenpipe 的 `occurred_at` 是空的），`t_event` 是第一次在屏幕上看到它的时间。
- 字段说明、每类多大见 [screen-capture.md](screen-capture.md)。

### 办事（由 `./do` 的关卡 `errand/gate.py` 产生）

来源 `mac:errand`。一件事的编号是开始的时刻（`2026-12-20-153012`），`ext_id` 都以它开头。走 `PUT /v1/batches/…`，用搬运器的令牌。先记，记进去了才做；`t_event_ms` 是那一步开始的时刻，`t_captured_ms` 是写这一版的时刻。

| kind | `ext_id` | 什么时候写 | `payload` |
|---|---|---|---|
| `errand.said` | `<编号>/s<第几句>` | 他说了一句 | `session`、`turn`、`said`（全文，贴进来的也在内）、`typed`（他自己敲的，贴进来的一大段是一个占位） |
| `errand.step` | `<编号>/<这次调用的编号>` | 打开、填一格、点一下，走一步写一版 | 见下 |
| `errand.page` | `<编号>/o<第几步>` | 打开、看、填、点做完以后，存下当时的网页 | 见下 |
| `errand.needs` | `<编号>/needs` | 这一轮末尾，他说了新的话就拆一遍要求，写新的一版 | `submit`（要不要交上去：他明说了不用交才是 `false`；没拆成是 `null`）、`hold`（他让晚点再交的原话）、`no_submit`（他说不用交的原话）、`needs`（本机模型从他的话里拆的要求；他改过主意的格，提示词里带上改前改后，从 `errand.step` 里看得到）、`said`（用到他的第几句）、`model`、`prompt`、`error`（没拆成的原因） |
| `errand.verdict` | `<编号>/verdict` | 这一轮末尾判办完了没有，结论变了写新的一版；中途退出的，结束时不叫模型再判一版 | 见下 |
| `errand.ask` | `<编号>/g<第几次>` | 难题问 Gemini，走一步写一版，发出去以前一定写过一版 | 见下 |
| `errand.run` | `<编号>` | 办完 | `state`（`over`）、`reason`（怎么结束的） |

`errand.step` 的 `payload`：

- `do`：`open`、`fill`、`click`。`state`：`doing`（放行了）、`asking`（停下来问了）→ `done`、`refused`（他没点头，`answer` 是他接着说的那句）、`failed`（`error`）；`denied` 是关卡拦下的，不带填的值。
- 在哪：`url`、`site`、`title`（网页的标题）、`page`（这一页的大标题）、`group`（哪一组）、`on`（哪一格、哪个按钮）、`cell`（同一格的记号，填过几次都一样）。
- 填的：`value`、`basis`（`said`、`about_me`、`habit`、`page`、`guess`）、`source`（模型说的出处；猜的是为什么这么猜）、`cites`（关卡找到的原文）、`exact`（值原样在原文里是 `true`，推出来的是 `false`）、`how`（怎么推的，推出来、翻译过来的才有）。`basis` 是关卡认定的：模型写 `guess`、`source` 里却有真编号或者引了他的原话，记成那一种；都没有的，和值里有数、引的那几处里却没有数的，是 `guess`。
- 问的：`why`（当时给他看的清单；没停下来问是 `null`）、`new_site`（要去他没点过名的哪个网站）。
- `errand`、`session`、`turn`、`model`、`prompt`（提示词的版本）。

`errand.ask` 的 `payload`（`errand/expert.py`）：

- `question`：模型写的问话（真名）。`state`：`doing`（在换代号、在问）、`asking`（停下来问他了）→ `done`、`failed`（没问到，`error`）、`denied`（程序没让发，`why`）、`refused`（他没点头，`answered` 是他接着说的那句）。`sent`：真发出去了是 `true`。
- 发出去的：`outgoing`（`model`、`text`：换过代号的全文，前面一段固定的话在内）、`codes`（代号对照）、`removed`、`caught`、`scan`（本机模型两次各列了哪些名字、最后一次换了什么）、`sensitive`（认出的私事、照哪条规矩、发不发，和 `gateway.turn` 的一样）、`prompts`（几份提示词的版本）。
- 回来的：`answer_raw`（带代号的）、`answer`（换回真名的）、`took_ms`。`net`：`agy` 这一次要连的几台，`connected`（连了）、`refused`（没让它连）、`failed`（名单上的，没连上）。
- `errand`、`session`、`turn`、`model`、`prompt`：同 `errand.step`。

`errand.step` 照 Gemini 说的填的那一格另有 `gemini`（是哪几次问的，`["g1"]`），`basis` 一定是 `guess`。

`errand.page` 的 `payload`：`n`（第几步：这次对话里打开、看、填、点的每一次调用按先后编号，被拦下的也占号）、`step`（那次调用的编号，`errand.step` 是 `<编号>/<step>`；看没有 `errand.step`）、`do`、`url`、`title`、`page`、`shown`（工具回给模型的那段：整页，或者「某格现在是什么」）、`words`（页面上的字，不含格子里的值；工具回的是整页才有，不然是 `null`）。

`errand.verdict` 的 `payload`（`errand/check.py`，照英伟达 NOCA 的做法）：

- `verdict`：`办完了`、`没办完`、`要你看`。`missing`：没办完时是差的那几条，要你看时是看不出的那几条。`why`：要求以外让人拿不准的（本机模型连不上、判了 3 次回答都不能用、有一步做没做成不知道、交上以后又按了改不回的、要求没拆成）。
- `requirements`：逐条，`id`（`r1`、`r2`……，程序的几条在前）、`text`、`by`（`program`、`model`）、`check`（程序那几条是哪一种：`fields`、`same`（核对页上的和填的一样，后面的页上写出了填过的格才有）、`submit`、`confirm`、`tell`）、`status`（`satisfied`、`unmet`、`unknown`）、`reason`、`evidence`（`[{step, obs}]`：哪一步做的，哪一页看得到）。
- `told`：给他看的那段话，第一行就是结论（「办完了。」「没办完。差：…」「要你看：…」）；交上以后做没做成不知道、不要紧的几步各写一行（「交完以后第 6 步按「打印回执」，网页弹了一个框（「…」），你看一眼」）。`upto`：判到第几步（`steps`）、他的第几句（`said`）。
- `judge`：叫本机模型判的那一次（`model`、`prompt`、`tries`、`errors`：每次回答不能用的原因，`failed`：3 次都不能用）；没叫是 `null`。`session`、`turn`：哪一轮末尾判的，结束时补的是 `null`。

这些记录一条一条不进检索；投影器把一件事写成一篇（`errand.doc`，`local_helper/projections/errand.py`；存下的网页不进这一篇）。决定、更正由秘书入口从这里读出来写。

### 新增一种数据

App 直接用一个新的 `kind` 上传即可，服务器不用改。来源 `secretary`、`mac:gateway` 和种类 `chat.*`（对话、消息、提醒、替你定的事 `chat.decision`）、`gateway.turn`、`push.sent` 只有本机的秘书入口和秘书网关能写，从这里传回 `422`。它会原样进日志；
带数值的自动进时间序列，带文字的自动进检索。以后想为它建专门的存储，
在服务器上加一个投影器，它会从日志开头把以前的记录全部补齐。

## 5. 读取接口（给秘书用，需要 read 权限）

| 接口 | 作用 |
|---|---|
| `GET /v1/status` | 每个来源最后一次收到数据的时间、是否超时没更新、采集器还没收成的（`stuck`）和丢了的（`lost`，第 3 节）、各存储追到哪儿了（`lag` 条没处理）、卡住的原因（`last_error`）、文件库里少了几个文件（`erase_rules` 的 `state.files_check`，第 2 节）、用的哪个向量模型（`embedder`） |
| `GET /v1/coverage?source=…&kind=…&from=…&to=…` | 覆盖：每个来源、种类一项，可以只问一段时间，见下 |
| `GET /v1/search?q=机票&kind=email&from=2026-12-01&to=2027-01-01` | 检索。空格是“并且”，`\|` 是“或者”；`mode` 可选 `auto`、`keyword`、`vector`。`more`：对上关键词的不止返回的这些。`keyword`、`vector` 里的 `behind`：收到了、还没整理进检索的有几条（最多数到 10000）；`failed`：整理时出错、搜不到的有几条。不是 0 就可能没查全。全天的日程另有 `start_day`、`end_day`。号码（单号、电话：几组字母、数字，中间一个空格或横线，连起来 6 到 24 个字、有数字，字母组最多 4 个字；记录里的要大写）连着写、分开写都搜得到 |
| `GET /v1/records?kind=note&from=…&to=…` | 时间线 |
| `GET /v1/records/{seq}` | 一条记录、它的文件、它的全部版本、来源的最后更新时间；屏幕帧另有 `video`（图在哪个 MP4 段的第几帧）；邮件另有 `text`（标题、发件人、收件人、抄送、日期、附件名、正文，从原文里取）。彻底删掉的：`payload` 是 `{}`，`erased_by` 是删除记录的编号；图删了的帧：`image_erased_by` |
| `GET /v1/segments?from=…&to=…` | 屏幕片段：从几点到几点、哪个 App 和窗口、哪些帧。`behind`、`failed` 同上，说的是片段：还没切成片段的、切的时候出错的有几条 |
| `GET /v1/summaries?level=hour&from=…&to=…` | 每小时、每天的总结（`level` 是 `hour`、`day`，不写两种都给）。也带 `behind`、`failed`；`unwritten`：这段时间里有记录、总结还没写出来的有几个（小时、天各算一个），不是 0 就不能当成没有记录。试过没写成的那一条 `summary` 是 `null`，`error` 是原因 |
| `GET /v1/frames/{seq}/image` | 一帧屏幕的图：带着图的老帧原样给，其余从它所在的 MP4 段里取出来给 JPEG；还没压进 MP4、图删了、文件库里没有那个文件时 404 |
| `GET /v1/blobs/sha256:<指纹>` | 取回原始文件；文件库里没有（登记着、文件没了的也是）：404 |
| `GET /v1/series` | 有哪些时间序列、各有多少个点。这两个也带 `behind`、`failed` |
| `GET /v1/series/{名字}?key=…&from=…&to=…&bucket=1h&agg=avg` | 原始采样点，或按时间段汇总；最多 `limit` 个（默认 10000），还有没给出来的，`truncated` 是 `true` |
| `GET /v1/events?type=FlightReservation&id=ABC123&from=…&to=…` | 结构化事件：和这段时间有重叠的（没写结束的看开始那一刻）。全天的日程按日期比：`from`、`to` 在它们自己写的时区（没写的、毫秒的是 UTC）是哪天。邮件里写了几点、没写时区（或者认不出）的：`t_start`、`t_end` 空着，原话在 `data` 里，排在最后，按时间段查不到，按编号查得到；给了 `from`、`to` 时，`undated` 是这样说不准在不在那段里的有几条。也带 `behind`、`failed`（日历、邮件里的事件两个投影器，照慢的那个算） |

`from`、`to` 写 ISO 时间（不写时区按 UTC）、毫秒时间戳（11 到 13 位数字）或秒时间戳（10 位）；别的写法回 422。
`from` 不早于 `to`、筛的 `kind`、`source`、`type` 从来没有过（多半是写错了）：也回 422，写着有哪些可用，不给空的。事件还没整理完时（`behind` 不是 0），没见过的 `type` 照样给空的：说不准有没有。

每个读接口的结果里都有 `freshness`：每个相关来源最后一次收到数据的时间（`last_received`），
和它送来的数据里最新一条发生的时间（`last_event`；收到的时候还没发生的不算：日历里以后的事、日期写错的信）。按来源筛选时只列那个来源；按种类筛选时列记录过这些种类的来源；
没有筛选时列全部来源。没找到结果也照样带。值是 `null` 表示这个来源从来没送过数据。
秘书回答“截至某时”时用这个字段，不要让模型自己推断。

### 覆盖

`GET /v1/coverage` 说每个来源、种类读过哪一段、还缺哪一段、存着多少。宿主明确授权了 `sync.coverage` 的工具调用方拿到的是同一份，只有授权里的那几对，邮件和秘书自己的记录不在里面。
签名 App 里的助手没有这个工具，授权里写了也没有：它读到的会给模型，这份报告里的来源却可能一条记录都没有，给模型以前核对不出这个来源准不准分析。
`null` 和空的 `scans` 都是不知道，不能当成没有，也不能当成都收全了。

| 项 | 含义 |
|---|---|
| `as_of` | 这份是什么时候的（服务器的钟） |
| `items[].collecting` | 用户现在准不准收、准不准留。`false`：新的不会再来。`null`：这台 Mac 自己写的，不是采集来的 |
| `items[].scans` | 采集器说的，一条流一项。空的：没有采集器说过 |
| `scans[].result` | 最后一次读得怎么样：`read` 都读到了，`partial` 只读到一部分，`not_enabled` 来源那边没开，`no_access` 系统或 App 不让读，`failed` 没读成。`null`：写了，认不出，这条流全当不知道 |
| `scans[].tried_at`、`read_at` | 最后一次试的时间、最后一次全读到的时间（采集器的钟）。`tried_at` 旧了，就是采集器没在跑 |
| `scans[].observed` | 完整读过的时间段（按事情发生的时间，含头不含尾），重叠的并在一起，去掉了 `gaps`。一个种类有几条流的，每一条都有的那一段才算读全 |
| `scans[].gaps` | 缺的：`pending` 来源还有，`lost` 找不回来了。`count` 是 `null`：不知道缺几个 |
| `scans[].reach`、`available`、`fidelity` | 来源最早给得出哪一刻、来源说自己有几个、要读的字段是不是都读得到。`available` 和 `records` 不能直接相除：来源删掉的，这里可能还留着 |
| `scans[].stopped`、`stuck_items`、`lost_items` | 书签里的 `down`、`stuck`、`lost`：停住没有、几个没收成、丢了几个。`lost_items` 是 0：书签里没写丢过；`null`：不知道丢了几个（书签里写着 `unknown`，或者 `unproven` 说有几个只是可能丢了），不能当成 0，也不能当成书签里的那个数；别的数：采集器自己写的，不是核实过的，按编号数的可能偏多，以前的书签没数全也看不出来。换过库的，旧库里没补上的也在这里，是哪一段说不出来 |
| `items[].records`、`received`、`latest_event` | 现在存着几条（当前版本）、最后收到、最新一条发生的时间。读过的一段里没有记录：来源那时没有，或者用户删掉了 |
| `items[].indexes` | 关键词检索和日历事件各追到这几条里的哪一条（`indexed_through`）、还有几条没整理（`waiting`）、几条整理时出错（`failed`）。`waiting` 不是 0，搜不到不等于没有。`built` 是 `false`：还没建过 |
| `items[].files`、`file_bytes`，最外面的 `files`、`file_bytes` | 用到的文件有几个、多少字节，旧版本、来源删掉的用的，还存着就也算。最外面的同一个文件只算一次，所以可能比各项加起来少。只算这份报告里的几项；数据库、索引、封存的批次不在里面 |
| `truncated` | 超过 100 对，后面的没给：用 `source`、`kind` 分开问 |

**只问一段时间**：`from`、`to`（工具里是 `start`、`end`），按事情发生的时间，含头不含尾，可以只给一头。认不出的、倒着的、两头一样的不回答：接口回 422，工具回 `invalid_time`、`invalid_interval`。

| 跟着这一段变的 | 怎么算 |
|---|---|
| `scans[].observed`、`gaps` | 只给落在这一段里的部分。缺口只有一部分在里面的，`count` 是 `null`：那一部分缺几个，没人说过。`null` 还是不知道。`[]`：说过了，这一段里没有。哪边都没列的时间，没说读过，也没说缺，不能当成那时没有 |
| `items[].records` | 当前版本的时间在这一段里的有几条。改过时间的只算在新的那一段，旧版本不算 |
| `files`、`file_bytes`，里外都是 | 当前版本在这一段里的那些用到的文件。同一个文件几段里都可能有，几段的数不能相加 |

其余的说的都是整个来源、种类或者整条流，不跟着变，问哪一段都一样：`lost_items` 不是 0，不等于丢在这一段；`latest_event`、`read_at` 可以在这一段外面；`waiting` 不是 0，说不出没整理的是哪一段的。这一段里什么都没有的来源、种类也照样列出来。

不许这台设备看的来源不在里面，按名字问它，回答和从没收到过的来源一样：422，一句固定的话，不重复问的名字，也不像别的读接口那样写有哪些可用。没有的 `kind` 不回 422，`items` 是空的：不知道有没有。
`source`、`kind` 照原样认。里面有数据库存不下的字（空字符、落单的代理项）的，查以前就不收，不会去掉那个字、答成另一个来源的：接口回 422，也是一句固定的话，工具回 `invalid_schema`。
工具按名字问的 `kind` 要合收件的规矩：1 到 100 个小写字母、数字、点、下划线、连字符。有一个不合的，整个请求回 `invalid_schema`，别的几对也不答。合规矩、从没收到过的照样答，都是不知道。
一份里的数是同一刻数的：正好在收的一批，记录、文件、书签、索引要么都算进去了，要么都没有。
给出去以前再核对一次，对不上的整份都不给，只说是哪一种，不说是哪个来源、数过什么。重新问，就照那时的答：

| 数完以后、给出去以前 | 接口 | 工具 |
|---|---|---|
| 设备吊销了，令牌作废了 | 401 | `revoked` |
| 这份回答靠到的来源里，有撤了、不许了、到期了的：列出来的；`truncated` 照着说的第 101 对的；按名字问的，`items` 是空的也算，因为没有这个来源回的是 422 | 403 | `scope_denied` |
| 删过东西，不管删的是不是这里的，只删图也算 | 409 | `erased` |

最后一次核对和交出去在同一个事务里，核对完到它结束，吊销、撤权、删除都插不进来：正好这时来的，等它结束才生效，从下一次请求起算。已经交出去的收不回来。

这里没有 `freshness`，时间都写在各项里。

### 检索里的向量

检索结果里还有 `vector`，说明“按意思找”这部分用上没有：

| `vector.status` | 含义 |
|---|---|
| `ok` | 用上了。`behind` 是向量库还没算到的日志条数（最多数到 10000），换模型重建期间会比较大 |
| `off` | 没配向量模型，或者这次 `mode=keyword` |
| `unavailable` | 向量模型暂时用不了（比如放模型的电脑关机了），`detail` 写着原因 |
| `not_ready` | 向量库还是按别的模型建的，正在等重建 |

不是 `ok` 时，结果只来自关键词。秘书应该把这一点告诉提问的人。
