"""local_answer_eval.py 的另一半记录：照真库的样子加的长文字，内容全是编的。

真库里 `screen.message` 大多是他和 AI 助手的对话（一条字数中位 632、九成在 1,500 以内、最长 4,000，三分之二在 300 字以上；对话只有几个，最大的占四分之三），
屏幕片段字数中位 1,494、一成到 4,000，同一个窗口反复出现。这里照着编：

  TALKS   和 Claude 的几个长对话，约 900 条；答案（FACTS）放在一条长消息的中间或末尾，前后是同一话题的别的话，另有几条说法相近的干扰（DECOYS）
  PAGES   一两千字的网页、终端、编辑器、Claude 窗口，约 700 段（四成停在同一页上，隔十来分钟又记一段）；答案同样埋在中间

每次编出来的都一样（固定的种子）。日子都在 10 月 5 日到 11 月 29 日，不和另一半题问的那几天混在一起。
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta

ME, AI = "江远", "Claude"

# 话题：（对话的标题，几条，这个话题里常说的话）。{n} 是一个数，{f} 是一个文件名，{fn} 是一个函数名
TOPICS: dict[str, tuple[str, int, list[str]]] = {
    "etl": ("nightly-etl 重构", 470, [
        "把 {f} 里读文件和清洗拆成两个函数，出错的时候能看出是哪一步。", "{fn} 现在一次把整张表读进内存，表一大就慢，可以改成边读边写。",
        "日志里把每一步的开始时间、行数、用时都打出来，查问题的时候不用猜。", "这张表的主键有重复，先按 updated_at 去重再写。",
        "我跑了一遍 {f} 的测试，{n} 项都过了，再看下一步。", "分区按天建，旧的分区直接整个删，比一行行删快得多。",
        "{fn} 里的异常被吞掉了，外面以为成功了，这里应该往上抛。", "先不动线上的任务，在 staging 上跑两天看看数字对不对。",
        "这一步的结果最好落一张中间表，重跑的时候可以从中间接着来。", "时区要统一成 UTC，报表那边再换成当地时间。",
        "把配置从代码里挪到 config.yaml，{f} 里只读一次。", "空值和 0 要分开：没有数据写 NULL，不要写 0。",
        "依赖关系画出来是：采集、清洗、汇总、看板，前一步没完后一步不起。", "{f} 第 {n} 行的条件写反了，所以周一的数据总是少一截。"]),
    "board": ("看板性能优化", 60, [
        "先用 EXPLAIN ANALYZE 看是哪一步慢，不要凭感觉改。", "同一份数据页面上三个组件各查了一次，可以合成一次。",
        "图表库按需加载，首屏只要那 {n} 个点。", "筛选条件变了再查，不要每敲一个字就查一次。", "这个接口返回了 {n} 列，页面上只用到四列。",
        "缓存的键里要带上筛选条件和日期，不然会串。", "{fn} 在每次渲染的时候都重新算，挪到外面去。", "图片换成 webp，能小一半。",
        "先记下现在的数字，改一处量一处，不然不知道是哪一处起的作用。", "慢的那一次多半是冷缓存，要量两遍。"]),
    "home": ("家里装修和水电", 50, [
        "先把水电的位置定下来，再谈瓷砖和柜子。", "插座多留两个，以后想加就要砸墙。", "旧房子的水管多半是铜管，接头要找会焊的师傅。",
        "报价单要写清包不包垃圾清运、包不包材料。", "瓷砖多买一成，切坏了、以后补都用得上。", "通风不好容易发霉，换气扇要接到外面。",
        "先问三家，价格差得太多的那家要问清楚为什么。", "热水器离淋浴房越远，等热水的时间越长。", "地面要找坡，水往地漏流，大约百分之一。"]),
    "trip": ("冰岛旅行攻略", 40, [
        "冬天白天只有几个小时，一天别排太多地方。", "一号公路冬天会临时封路，早上先看路况网站。", "超市比餐馆便宜得多，自己带点吃的。",
        "极光要看云量，不只看指数。", "租车要看清楚保险包不包碎石和沙尘。", "瀑布边上很滑，鞋底要防滑。",
        "住的地方尽量订能取消的，天气不好就改。", "加油站在南岸隔得远，剩半箱就加。", "雨衣比雨伞有用，风太大了。"]),
    "run": ("跑步训练计划", 40, [
        "一周跑四次，其中一次慢的、长的，一次快的。", "每周的总量加得别超过一成。", "慢跑就是能边跑边说话的速度。",
        "跑完拉伸十分钟，第二天腿不那么沉。", "鞋子跑到六七百公里就该换了。", "天冷先在屋里热身再出门。",
        "赛前两周开始减量，不要临时加练。", "补给在训练的时候就试，不要比赛那天第一次吃。"]),
    "egret": ("白鹭计划方案评审", 40, [
        "方案里先写清楚要解决什么问题，再写怎么做。", "接口要带版本号，以后改了旧的还能用。", "鉴权放在网关这一层，后面的服务不各写一套。",
        "测试环境和正式环境的配置要分开放。", "评审前先把会上可能被问的几个问题写好答案。", "上线分三批，每批看一天的数字再放下一批。",
        "失败了怎么退回去要写在方案里，不能到时候再想。", "字段的含义写在文档里，不要只写在代码注释里。"]),
    "ha": ("Home Assistant 折腾", 40, [
        "自动化先写成最简单的一条，跑通了再加条件。", "设备起个看得懂的名字，不然半年后不知道 switch_{n} 是哪一个。",
        "升级之前先看发布说明里的不兼容改动。", "传感器的电池快没电的时候读数会乱跳。", "能走本地的就别走云端，断网也能用。",
        "面板上只放每天看的，别的收进二级页面。", "日志里反复出现同一行错误的，先把那个集成关掉看看。"]),
    "maths": ("小满数学题讲解", 30, [
        "先让她自己说说每一步为什么这么做，再指出错在哪。", "画一个圆切成几块，比直接讲通分好懂。", "一次只练一种题，练熟了再混着做。",
        "错题抄在本子上，过三天再做一遍。", "应用题先圈出数字和问的是什么。", "做对了也问一句是怎么想的。"]),
    "paper": ("论文阅读：时间序列预测", 40, [
        "先看摘要和图，再决定要不要细读。", "这篇的贡献主要在怎么切片段，模型本身没有新东西。", "消融实验里去掉通道独立以后变差得最多。",
        "他们用的窗口长度是 {n}，和别的论文不一样，比的时候要小心。", "附录里有超参数的表，复现的时候照那个来。",
        "作者说代码会开源，仓库里现在只有推理的部分。", "这个指标越小越好，注意别看反了。"]),
    "job": ("简历和面试准备", 30, [
        "简历上每一条都写做了什么、结果是多少。", "先准备三个故事，换着角度都能用。", "不会的就说不会，再说说你会怎么去查。",
        "把和岗位无关的经历压到一行。", "面试完当天写一封短的感谢信。", "问对方团队现在最头疼的是什么。"]),
}
GLUE = ["先说结论：", "我看了一下，有几点。", "可以，按下面的来。", "接着上面说的。", "这里有个地方要注意。", "分三步：", "如果你同意，我就接着做。", "要不要我把改好的整段贴出来？",
        "这样改的好处是以后好查，坏处是多写几行。", "我先列出来，你挑。", "两种做法都行，我倾向第一种，因为简单。", "这一步做完先停一下，确认没问题再往下。",
        "上面的数字是我照你贴的日志算的，不一定准。", "你可以先跑一遍看看。", "```python\ndef {fn}(rows):\n    seen = set()\n    for r in rows:\n        if r.id in seen:\n            continue\n        seen.add(r.id)\n        yield r\n```"]
ASKS = ["继续。", "可以，就这样改。", "这一步为什么要这么做？", "我跑了，报错贴在下面，你看看。", "还有别的要改的吗？", "先不改这个，讲讲别的办法。", "好的，下一步呢？", "这个太复杂了，有没有简单一点的？"]
FILES = ["clean.py", "load.py", "aggregate.py", "daily.sql", "partition.py", "report.py", "config.yaml"]
FUNCS = ["merge_days", "drop_dupes", "fill_gaps", "split_partition", "rolling_mean", "check_schema"]

# 答案：（哪个话题，哪天几点，谁说的，那一句，前后各约多少字）
FACTS = [
    ("etl", "2026-11-18 21:42", AI, "最后就按你说的定：每批写 5,000 行，失败了重试 3 次，每次隔 30 秒。", 620, 240),
    ("etl", "2026-11-20 10:15", AI, "查到了，昨天夜里 02:40 那次挂掉是磁盘写满：/var/lib/postgresql 只剩 312 MB，WAL 一直没清。", 900, 500),
    ("etl", "2026-11-18 22:20", ME, "旧的 orders_old 先别删，留 14 天，到 12 月 2 号以后再 drop。", 380, 60),
    ("etl", "2026-11-23 20:05", AI, "cron 我改好了，新的任务从每天 01:15 开始跑，避开 02:00 的备份。", 700, 380),
    ("board", "2026-11-12 16:30", AI, "量下来首页从 8.6 秒降到 1.9 秒，主要是把三次重复的查询合成了一次。", 540, 420),
    ("board", "2026-11-12 17:10", AI, "慢的那条查询加了联合索引 idx_sales_region_day，建在 (region_id, sold_at) 上。", 860, 200),
    ("home", "2026-10-24 20:12", AI, "淋浴区的防水涂料刷两遍，墙面做到 1.8 米高，别的墙做到 30 厘米就够。", 760, 340),
    ("home", "2026-10-24 20:40", ME, "浴室这块我最多出 4,200 镑，再多就不换浴缸了。", 420, 120),
    ("trip", "2026-10-31 21:05", AI, "车就订 Dacia Duster 四驱，一天 9,800 克朗，已经含了碎石险。", 660, 300),
    ("trip", "2026-10-31 21:30", AI, "第 4 天去 Jökulsárlón 冰河湖，赶早上 9:30 那班船。", 980, 260),
    ("trip", "2026-11-01 11:20", AI, "四个人 7 天全算下来，大约 5,640 镑，其中机票占了三分之一。", 520, 300),
    ("run", "2026-10-18 09:10", AI, "你的目标是 1 小时 52 分跑完半马，换成配速就是每公里 5 分 18 秒。", 480, 360),
    ("run", "2026-11-08 18:25", AI, "右膝外侧疼就先停 5 天不跑，这几天只游泳、骑车。", 700, 200),
    ("egret", "2026-11-10 15:45", AI, "数据保留这样写：日志保留 180 天，原始文件保留 3 年，过期自动清掉。", 1100, 400),
    ("ha", "2026-11-14 22:10", AI, "客厅那个温度传感器老掉线，是因为 Zigbee 信道和 Wi-Fi 撞了：把信道从 11 换到 25 就不掉了。", 640, 260),
    ("ha", "2026-11-15 10:30", AI, "备份我设成每天 03:30 跑，放在 NAS 的 /volume1/ha-backup 下面，留最近 10 份。", 820, 300),
    ("maths", "2026-11-19 19:50", ME, "小满今天那套 20 道分数题错了 6 道，全是异分母相加。", 350, 80),
    ("paper", "2026-11-05 23:05", AI, "表 3 里最强的基线是 PatchTST，MAE 是 0.371，这篇只比它低了 0.008。", 940, 420),
    ("paper", "2026-11-05 23:20", AI, "他们新放出来的数据集一共 12,480 条序列，每条是一年的小时数据。", 600, 280),
    ("job", "2026-11-27 12:40", ME, "HR 刚打电话说二面是 45 分钟系统设计，再加 15 分钟英文自我介绍。", 330, 90),
]
# 同一件事别的说法：先试过的、别人的、后来改掉的。放在答案以前的几条里
DECOYS = {
    "etl": ["先按每批 2,000 行试了一遍，要 41 分钟，太慢。", "也可能是锁表，先看看有没有长事务。", "原来的 cron 是 02:30，和备份撞上了。", "日志文件留 30 天就够。"],
    "board": ["同事那个页面从 5 秒降到 3 秒，用的是分页。", "只给 sold_at 单独建索引没什么用，还是全表扫。"],
    "home": ["厨房不用做到那么高，一遍就行。", "邻居家的浴室花了 6,500 镑。"],
    "trip": ["普通两驱小车一天 6,100 克朗，冬天不建议。", "第 2 天走黄金圈，傍晚回雷克雅未克。", "按两个人算大约是 3,100 镑。"],
    "run": ["上一场的配速是每公里 5 分 41 秒。", "要是只是酸，歇一两天就行。"],
    "egret": ["别的项目日志只留 90 天。"],
    "ha": ["信道换到 15 试过，还是掉。", "以前的备份放在树莓派的卡上，留 3 份。"],
    "maths": ["上周那套错了 9 道，是乘法。"],
    "paper": ["DLinear 的 MAE 是 0.398。", "ETT 那几个老数据集只有 7 条序列。"],
    "job": ["一面是 30 分钟闲聊加一道算法题。"],
}

# 网页、终端、编辑器：（窗口，App，网址，几段，平常的话）
SITES: dict[str, tuple[str, str, str | None, int, list[str]]] = {
    "claude": ("Claude", "Claude", None, 60, []),
    "term": ("~/work/nightly-etl — zsh", "Terminal", None, 70, [
        "$ git status\nOn branch main\nYour branch is up to date with 'origin/main'.", "$ python -m pytest -q tests/test_{fn}.py\n{n} passed in 4.{n}s",
        "$ ls -la\ndrwxr-xr-x  12 jy  staff   384 Nov 11 09:{n} .\n-rw-r--r--   1 jy  staff  4{n}2 Nov 11 09:{n} {f}", "$ tail -n 20 logs/run.log\nINFO step=clean rows={n}4210 took={n}s\nINFO step=load rows={n}4198 took={n}s",
        "$ psql metrics -c 'select count(*) from orders'\n count\n-------\n {n}81245\n(1 row)", "$ git log --oneline -3\na{n}f1c2 split {fn}\nb{n}03de add checks to {f}\nc{n}77ab tidy", "$ make lint\nAll checks passed!"]),
    "code": ("{f} — nightly-etl", "Visual Studio Code", None, 70, [
        "def {fn}(rows, day):\n    out = []\n    for r in rows:\n        if r.day != day:\n            continue\n        out.append(r)\n    return out", "import logging\nfrom pathlib import Path\n\nlog = logging.getLogger(__name__)",
        "class Loader:\n    def __init__(self, dsn, size={n}):\n        self.dsn = dsn\n        self.size = size", "# TODO: {fn} should not swallow errors", "with connect(dsn) as conn:\n    conn.execute(sql, params)\n    log.info('done %s', {n})",
        "EXPLORER\nNIGHTLY-ETL\n> .venv\n> logs\n> tests\n  {f}\n  README.md", "PROBLEMS {n}   OUTPUT   DEBUG CONSOLE   TERMINAL\nLn {n}, Col 12  Spaces: 4  UTF-8  LF  Python"]),
    "docs": ("PostgreSQL: Documentation: 18: Runtime Configuration", "Google Chrome", "www.postgresql.org/docs/18/runtime-config.html", 50, [
        "This parameter can only be set in the postgresql.conf file or on the server command line.", "If this value is specified without units, it is taken as milliseconds.",
        "Increasing this parameter can increase the amount of time needed for crash recovery.", "The default setting is usually adequate; raise it only if you see many of these messages in the log.",
        "Only superusers and users with the appropriate SET privilege can change this setting.", "Prev   Up   Home   Next\nChapter 19. Server Configuration", "See Section 28.{n} for more information about this behaviour.",
        "When this is turned off, the server writes the file synchronously, which is safer but slower."]),
    "github": ("GitHub", "Google Chrome", "github.com", 60, [
        "Code   Issues {n}   Pull requests {n}   Actions   Projects   Security   Insights", "main   {n} Branches   {n} Tags   Go to file   Add file", "Installation\n\nClone the repository and install the package in a virtual environment.",
        "Contributing\n\nPlease open an issue before sending a large change.", "A small library that keeps the state in one file and can be embedded anywhere.", "Watch {n}   Fork {n}   Star {n}00", "Commits on Nov 1{n}\nfix flaky test\nbump version\nupdate docs",
        "Quick start\n\nSee the examples folder for a complete pipeline."]),
    "news": ("新闻", "Safari", "www.manchestereveningnews.co.uk", 50, [
        "The council said it would publish the full report in the new year.", "Residents have raised concerns about parking and noise during the works.", "Subscribe to our newsletter for daily updates\nSign in   Register",
        "Most read\n1. Weather warning issued for the north west\n2. Popular cafe to close after {n} years", "A spokesperson said the scheme had been delayed by the cost of materials.", "Share this article   Comments {n}", "The plans were first announced three years ago.",
        "Advertisement\nCompare energy deals in your area"]),
}
# 页面上的答案：（哪一种，窗口，网址，哪天几点，那一句，在 App 里做什么，前后各约多少字）
ON_PAGE = [
    ("github", "acme/duckpipe: tiny pipelines on DuckDB", "github.com/acme/duckpipe", "2026-11-11 10:20", "Requirements\n\nduckpipe needs Python 3.11 or newer and DuckDB 1.4.", 900, 700),
    ("term", None, None, "2026-11-25 17:32", "FAILED tests/test_partition.py::test_leap_day\n=== 3 failed, 412 passed, 7 skipped in 96.21s ===", 1300, 500),
    ("news", "128905/FO/2026 | 14 Fog Lane | Planning", "pa.manchester.gov.uk/online-applications", "2026-11-22 20:15", "14 Fog Lane, two storey side extension. Comments must be received by 22 December 2026.", 1000, 600),
    ("news", "Heat pumps: is it worth switching?", "www.which.co.uk/reviews/heat-pumps", "2026-11-21 21:05", "The Boiler Upgrade Scheme takes £7,500 off the price of an air source heat pump until 2028.", 1200, 900),
    ("docs", None, None, "2026-11-20 10:40", "max_wal_size (integer)\nMaximum size to let the WAL grow during automatic checkpoints. The default is 1 GB.", 1500, 800),
    ("code", "config.yaml — metrics-board", None, "2026-11-12 15:20", "cache:\n  backend: redis\n  cache_ttl_seconds: 900\n  prefix: board", 800, 700),
    ("term", None, None, "2026-11-12 15:48", "$ docker run -d --name board-redis -p 6390:6379 redis:8\n3f1c9a7be02d", 1100, 400),
    ("news", "Dell UltraSharp 27 4K monitor - Dell UK", "www.dell.com/en-uk", "2026-11-28 14:10", "Dell UltraSharp 27 4K Thunderbolt Hub Monitor - U2725QE\nBlack Friday price £589.00, delivery included", 700, 900),
    ("news", "Attendance policy | Fallowmere Primary School", "www.fallowmere.example.sch.uk/policies/attendance", "2026-11-17 21:40", "Requests for leave during term time must be made in writing at least 15 school days before the first day of absence.", 1400, 600),
    ("news", "Burnt Basque cheesecake recipe", "www.seriouseats.com", "2026-11-15 11:05", "Bake at 220°C for 38 minutes, until the top is dark brown and the middle still wobbles.", 1100, 500),
    ("github", "Filtered HNSW query returns too few rows · Issue #678", "github.com/pgvector/pgvector/issues/678", "2026-11-26 11:30", "Workaround for anyone landing here: SET hnsw.iterative_scan = relaxed_order; and raise hnsw.max_scan_tuples.", 1600, 700),
    ("news", "Trafford Park tram line extension", None, "2026-11-24 08:25", "The new line will open to passengers in May 2027, seven months later than planned.", 900, 800),
    ("term", None, None, "2026-11-20 10:12", "$ df -h /data\nFilesystem      Size  Used Avail Use% Mounted on\n/dev/sda2       916G  702G  168G  81% /data", 1000, 600),
    ("github", "acme/duckpipe: tiny pipelines on DuckDB", "github.com/acme/duckpipe", "2026-11-11 10:26", "License\n\nduckpipe is released under the Mozilla Public License 2.0.", 1500, 200),
    ("news", "Didsbury Library - opening hours", "www.manchester.gov.uk/libraries", "2026-11-28 10:15", "Christmas opening: the library closes at 1pm on Wednesday 23 December and reopens on Monday 4 January.", 1000, 600),
    ("code", "Dockerfile — lighthouse-api", None, "2026-11-19 11:35", "FROM python:3.14-slim\nENV WEB_CONCURRENCY=6\nHEALTHCHECK --interval=20s CMD curl -f http://localhost:8000/up", 700, 500),
]


# 忙的那几天：真库里一天有约两百段屏幕，说了是哪天的问题，那天里不相干的东西能把资料占满
BUSY = ["2026-10-24", "2026-10-31", "2026-11-12", "2026-11-14", "2026-11-18", "2026-11-20", "2026-11-21", "2026-11-25", "2026-12-02", "2026-12-07"]
BUSY_SEGMENTS = 150


def _fill(s: str, rng: random.Random) -> str:
    return s.replace("{n}", str(rng.randint(12, 88))).replace("{fn}", rng.choice(FUNCS)).replace("{f}", rng.choice(FILES))


def _prose(pool: list[str], size: int, rng: random.Random, sep: str = "") -> str:
    """从 pool 里拼出约 size 个字。"""
    out: list[str] = []
    while sum(map(len, out)) < size:
        out.append(_fill(rng.choice(pool), rng))
    return sep.join(out)


def _length(rng: random.Random) -> int:
    """一条消息多长（他说的短句 ASKS 另算）：和那些合起来，三分之一不到 300 字，中位六百多，一成过 1,500，最长 4,000。"""
    x = rng.random()
    return rng.randint(20, 290) if x < 0.18 else rng.randint(300, 1500) if x < 0.9 else rng.randint(1500, 3900)


def talks() -> list[tuple]:
    """每个对话分成几段（一次坐下来聊十几条），一段是屏幕上的一段：窗口里看得到最后几条，消息另是一条一条的。"""
    out = []
    for topic, (title, n, pool) in TOPICS.items():
        rng = random.Random(f"talk-{topic}")
        facts = sorted((f for f in FACTS if f[0] == topic), key=lambda f: f[1])
        decoys = list(DECOYS[topic])
        # 答案所在的几次，加上在它们前后散开的几次
        first = datetime.fromisoformat(facts[0][1])
        starts = [datetime.fromisoformat(f[1]) - timedelta(minutes=6) for f in facts]
        while sum(12 for _ in starts) < n:
            t = datetime(2026, 10, 5, 19, 0) + timedelta(days=rng.randint(0, 54), minutes=rng.randint(0, 150))
            if rng.random() < 0.5:                       # 一半在忙的那几天，从早到晚
                t = datetime.fromisoformat(rng.choice(BUSY[:8])) + timedelta(hours=9, minutes=rng.randint(0, 800))
            if all(abs(t - s) > timedelta(minutes=40) for s in starts):
                starts.append(t)
        for start in sorted(starts):
            fact = next((f for f in facts if datetime.fromisoformat(f[1]) - timedelta(minutes=6) == start), None)
            msgs = []
            for k in range(12):
                t, who = start + timedelta(minutes=k), ME if k % 2 == 0 else AI
                if fact and k == 6:
                    who, body = fact[2], _prose(pool + GLUE, fact[4], rng) + fact[3] + _prose(pool + GLUE, fact[5], rng)
                elif who == ME and rng.random() < 0.35:
                    body = rng.choice(ASKS)
                else:
                    body = _prose(pool + GLUE, _length(rng), rng)
                    if decoys and start <= first + timedelta(days=2) and rng.random() < 0.5:
                        body = body[:len(body) // 2] + decoys.pop() + body[len(body) // 2:]
                msgs.append((who, body[:4000], f"{t:%H:%M}"))
            shown = "\n\n".join(b for _, b, _ in msgs[-3:])[-3800:]
            out.append((f"{start:%Y-%m-%d %H:%M}", "Claude", title, None, [f"{title}\n{shown}"], f"在 Claude 里聊{title}", [], [], msgs))
    return out


def pages() -> list[tuple]:
    rng, out, at = random.Random("pages"), [], datetime(2026, 10, 5, 9, 3)
    for kind, title, url, t, fact, before, after in ON_PAGE:
        window, app, site, _, pool = SITES[kind]
        window = _fill(title or window, rng)
        out.append((t, app, window, url or site, [f"{window}\n{_prose(pool, before, rng, chr(10))}\n{fact}\n{_prose(pool, after, rng, chr(10))}"], f"在 {app} 里看 {window}", [], [], []))
    todo = [k for k, (_, _, _, n, _) in SITES.items() for _ in range(n)]
    rng.shuffle(todo)
    for kind in todo:
        window, app, url, _, pool = SITES[kind]
        topic = rng.choice(list(TOPICS))
        window = _fill(window, rng) if kind != "claude" else TOPICS[topic][0]
        size = rng.choice([rng.randint(300, 1400), rng.randint(1000, 2200), rng.randint(1000, 2200), rng.randint(2200, 3900)])
        body = _prose(pool or TOPICS[topic][2] + GLUE, size, rng, "\n")
        for again in range(4 if rng.random() < 0.4 else 1):              # 停在这一页上：每十来分钟又记一段，字一样
            t = at + timedelta(minutes=11 * again)
            out.append((f"{t:%Y-%m-%d %H:%M}", app, window, url, [f"{window}\n{body}"[:4000]], f"在 {app} 里看 {window}", [], [], []))
        at += timedelta(minutes=rng.randint(50, 85))
        if at.hour >= 18:
            at = at.replace(hour=9) + timedelta(days=1)
    return out


def busy() -> list[tuple]:
    rng, out = random.Random("busy"), []
    for day in BUSY:
        at = datetime.fromisoformat(day) + timedelta(hours=9)
        for _ in range(BUSY_SEGMENTS):
            kind = rng.choice([k for k in SITES for _ in range(3 if k in ("claude", "term", "code") else 2)])
            window, app, url, _, pool = SITES[kind]
            topic = rng.choice(list(TOPICS))
            window = _fill(window, rng) if kind != "claude" else TOPICS[topic][0]
            body = _prose(pool or TOPICS[topic][2] + GLUE, rng.choice([rng.randint(300, 1400), rng.randint(1000, 2200), rng.randint(2200, 3900)]), rng, "\n")
            out.append((f"{at:%Y-%m-%d %H:%M}", app, window, url, [f"{window}\n{body}"[:4000]], f"在 {app} 里看 {window}", [], [], []))
            at += timedelta(minutes=rng.randint(4, 7))
    return out


def scenes(taken: set[datetime]) -> list[tuple]:
    """全部，按时间排；开始时间撞在同一分钟的挪开（同一刻只能有一段）。taken：别的记录占着的（不带时区）。"""
    out, taken, last = [], set(taken), {}
    for s in sorted(talks() + pages() + busy(), key=lambda s: s[0]):
        t = max(datetime.fromisoformat(s[0]), last.get(s[1:3], datetime.min) + timedelta(minutes=11))          # 同一个窗口挨得太近会并成一段
        while t in taken:
            t += timedelta(minutes=2)
        taken.add(t)
        last[s[1:3]] = t
        out.append((f"{t:%Y-%m-%d %H:%M}", *s[1:]))
    return out
