"""没配云端的 key 时每一轮都在本机答：量答得准不准、多快。记录和题全是编的，走完整的网关（gateway.Gateway.ask），真的本地模型。

记录是 leak_eval.py 那三周的（日子和星期对不上的两处改对），再补到像真的那么多：工作日每小时十几段在写代码、查文档、看 Slack、
看新闻（FILL，按固定的种子编，一天约一百段），同一件事前后说法不一的、别人的同类信息、广告新闻、提醒、记着的事和习惯（MORE、REMINDERS、FACTS），
屏幕上的字有错的、半截的，聊天在通知中心里再露一遍（noisy、echoes）。

题分 12 类（KINDS），每类 4、5 题；另有 12 题（每类 1 题，HELD）不照着改，只用来最后看一次。答案由程序按要点判（judge）：
  漏    该说的没说（must：一项是一个正则，几种写法都算）
  编、别的、过期、时间
        说了不该说的（never：（哪一种，正则））：记录里没有却说有、把别人的当成他问的、说了过时的说法、说了别的时段的事
  时间  另外不管哪一题，回答里日期和星期对不上、「昨天」「明天」和写的日期对不上的都算
开跑前先验判分：每题的标准答案喂进去要全对，故意答错的喂进去要判错，不然不跑。

  set -a && . ./.env && set +a
  python scripts/local_answer_eval.py                    建库，53 题各跑 2 遍
  python scripts/local_answer_eval.py --keep             库已经建好，不重建（改了投影器、改了记录就要重建）
  python scripts/local_answer_eval.py --only 时段,接着问  只跑几类；--ask 3c,4b 只跑几题；--runs 1 跑几遍
  python scripts/local_answer_eval.py --held             跑留着的 12 题
  python scripts/local_answer_eval.py --out 文件         每一轮的回答、判定、用时、给模型看的资料写成 JSONL
  python scripts/local_answer_eval.py --check            只验判分

写进测试库（LOCAL_HELPER_TEST_DSN，重建时清空），不碰正式库。改了 gateway.py 里查资料、本机答那几步就跑一遍，数字写进 docs/秘书网关.md。
"""

from __future__ import annotations

import argparse
import json
import random
import re
import statistics
import sys
import tempfile
import time
import uuid
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import leak_eval as L  # noqa: E402

from local_helper import ingest  # noqa: E402
from local_helper.gateway import Gateway  # noqa: E402
from local_helper.projections import run_all  # noqa: E402
from local_helper.secretary import CONVERSATION, FACT, HABIT, INBOX, MESSAGE, REMINDER, SERVER, ledger, memory  # noqa: E402

NOW = L.NOW                    # 2026-12-09 14:20，星期三
TMP = Path(tempfile.gettempdir()) / "local-helper-answer-eval"
KINDS = ["哪天", "时段", "数", "进展", "谁说的", "找东西", "没有的", "像的", "接着问", "照着办", "提醒", "归纳"]

# ───────────── 记录 ─────────────

# leak_eval.py 里日子和星期对不上的（2026-12-11 是星期五，2027-01-06 是星期三）
FIXES = [("Thursday 11 December", "Thursday 10 December"), ("12 月 11 日", "12 月 10 日"), ("Tue 6 January", "Wed 6 January"),
         ("下个月十六号", "这个月十六号")]

W = "WeChat"


def chat(t: str, window: str, what: str, details: list[str], *msgs: tuple[str, str], app: str = W) -> tuple:
    text = window + "\n" + "\n".join(b if who == "江远" else f"{who}：{b}" for who, b in msgs)
    return (t, app, window, None, [text], what, details, [], list(msgs))


def page(t: str, app: str, window: str, url: str | None, text: str, what: str, *details: str) -> tuple:
    return (t, app, window, url, [text], what, list(details), [], [])


MORE = [
    # 数：打卡次数前后几次看到的不一样，要最新的；iPad 每天的用时
    page("2026-12-01 19:40", "PureCore", "签到记录", None, "签到记录\n12 月 1 日 18:32 Didsbury 店\n本月 1 次，11 月 6 次",
         "在 PureCore App 里看健身房签到记录", "12 月 1 日 18:32 签到", "本月 1 次，11 月 6 次"),
    page("2026-12-03 19:45", "PureCore", "签到记录", None, "签到记录\n12 月 3 日 18:40\n12 月 1 日 18:32\n本月 2 次",
         "在 PureCore App 里看健身房签到记录", "12 月 1 日、3 日签到", "本月 2 次"),
    page("2026-12-07 19:30", "PureCore", "签到记录", None, "签到记录\n12 月 7 日 18:25\n12 月 3 日 18:40\n12 月 1 日 18:32\n本月 3 次，11 月 6 次",
         "在 PureCore App 里看健身房签到记录", "12 月 1 日、3 日、7 日签到", "本月 3 次，11 月 6 次"),
    page("2026-12-05 19:10", "System Settings", "屏幕使用时间", None, "屏幕使用时间\n小满的iPad\n今日 1 小时 40 分钟\n最常用：Minecraft",
         "在系统设置里看小满的iPad的屏幕使用时间", "今天 1 小时 40 分钟"),
    page("2026-12-08 18:50", "System Settings", "屏幕使用时间", None, "屏幕使用时间\n小满的iPad\n今日 3 小时 5 分钟\n最常用：YouTube Kids",
         "在系统设置里看小满的iPad的屏幕使用时间", "今天 3 小时 5 分钟"),
    # 进展：前后说法不一
    chat("2026-11-30 20:15", "刘叔（房东）", "在微信上听房东刘叔说明年可能涨租", ["月租可能涨到 1250 镑，还没定"],
         ("刘叔（房东）", "小江，明年房租可能要涨到 1250，过几天给你准数"), ("江远", "好的，等您消息")),
    chat("2026-12-09 09:40", "三年级 Willow 班家长群", "在家长群里看到 Lily 的生日会改了时间和地点", ["改到周日下午三点", "地点改到 Burton Road 的 The Old Library 咖啡馆"],
         ("Lily妈妈 Sarah", "不好意思，家里水管漏了，Lily 的生日会改到周日下午三点，换到 Burton Road 的 The Old Library 咖啡馆"),
         ("momo酱", "收到，周日见"), ("江远", "好的，周日我送小满过去")),
    page("2026-12-07 11:20", "Google Chrome", "Add delivery_window field #42 · zhou-mh/lighthouse-api", "github.com/zhou-mh/lighthouse-api/pull/42",
         "zhou-mh approved these changes\nAdd delivery_window field #42\nReview required → Approved", "在 GitHub 看到 zhou-mh 批准了第 42 号 PR", "PR #42 已批准，还没合并"),
    page("2026-12-08 10:05", "Google Chrome", "Add delivery_window field #42 · zhou-mh/lighthouse-api", "github.com/zhou-mh/lighthouse-api/pull/42",
         "Merged  jiangyuan merged 5 commits into main from feature/delivery-window\nPull request successfully merged and closed",
         "在 GitHub 把第 42 号 PR 合并进 main", "PR #42 合并进 main，已关闭"),
    page("2026-12-09 10:30", "Google Chrome", "Speed up nightly job #77 · brightwave/nightly-etl", "github.com/brightwave/nightly-etl/pull/77",
         "raj-p requested changes\nSpeed up nightly job #77\nplease add a test for empty partitions", "在 GitHub 看 raj-p 对 nightly-etl 第 77 号 PR 要求修改", "要给空分区加一个测试", "PR #77 还没合并"),
    chat("2026-12-01 10:30", "朝阳", "在微信上听朝阳说样品颜色偏深", ["第一份样品收到了，颜色偏深", "要重寄一份"],
         ("朝阳", "样品收到了，颜色偏深，麻烦重寄一份浅一点的"), ("江远", "好，我让厂里重做一份")),
    chat("2026-12-07 17:20", "朝阳", "在微信上听朝阳说第二份样品可以", ["第二份样品收到了，颜色对了", "可以下单"],
         ("朝阳", "第二份样品收到了，颜色对了，可以下单"), ("江远", "太好了，我跟厂里说")),
    chat("2026-12-09 11:30", "东哥（恒远物流）", "在微信上听马晓东说服务器清关了", ["Brightwave 的服务器今天早上清关了", "周五送到 Trafford Park 仓库"],
         ("东哥（恒远物流）", "好消息，Brightwave 那批服务器今天早上清关了，周五能送到 Trafford Park 仓库"), ("江远", "收到，我告诉 Hannah")),
    chat("2026-12-08 16:10", "周明瀚", "在微信上和周明瀚说白鹭计划的评审", ["评审过了，青石科技没有大意见", "下一步是 1 月 8 日联调"],
         ("周明瀚", "白鹭计划今天评审过了，青石那边没有大意见，下一步 1 月 8 号联调"), ("江远", "好，文档我这周再补两处")),
    # 时段
    page("2026-12-02 14:20", "Google Docs", "Q4 数据质量复盘", "docs.google.com/document", "Q4 数据质量复盘\n一、漏数的三次事故\n二、改进", "在 Google Docs 写 Q4 数据质量复盘的提纲", "列了三次漏数的事故"),
    page("2026-12-09 13:40", "Safari", "Inverness hotels - Booking.com", "www.booking.com/city/gb/inverness", "Inverness\nHighland Guest House £92\n26 Dec – 28 Dec", "在 Booking.com 看 Inverness 的旅馆", "12 月 26 日到 28 日", "还没订"),
    page("2026-12-05 16:30", "Safari", "菜谱 红烧牛腩", "www.xiachufang.com", "红烧牛腩\n牛腩 800 克 萝卜 1 根", "在下厨房看红烧牛腩的做法", "牛腩 800 克，萝卜一根"),
    page("2026-12-06 17:10", "YouTube", "Lake District winter walk", "www.youtube.com/watch", "Lake District winter walk 4K", "在 YouTube 看湖区冬天徒步的视频"),
    # 找东西、像的：别人的同类信息
    chat("2026-12-03 11:20", "#random", "在 Slack 闲聊频道看同事聊牙医和车险", ["Raj 的牙医预约改到 1 月 14 日 14:00", "Chloe 的车险 720 镑，12 月 20 日前交"],
         ("Raj Patel", "my dentist moved me to 14 Jan 2pm again"), ("Chloe Evans", "my car insurance went up to £720, due 20 Dec"), app="Slack"),
    chat("2026-12-04 17:30", "子轩爸爸", "在微信上看子轩爸爸问学号填哪里", ["子轩的学号 FPS-2198"],
         ("子轩爸爸", "学校那个表学号填哪？子轩的是 FPS-2198"), ("江远", "第二页最上面")),
    chat("2026-12-05 11:40", "Mei 陈", "在微信上听 Mei 说回程票", ["Mei 1 月 2 日 16:40 从爱丁堡回伦敦"],
         ("Mei 陈", "我们 1 月 2 号下午四点四十从爱丁堡坐火车回伦敦")),
    page("2026-12-08 13:15", "Safari", "BBC News - LNER strike", "www.bbc.co.uk/news", "LNER staff to strike on 24 December\nNo services between Edinburgh and Newcastle", "在 BBC 看 LNER 员工 12 月 24 日罢工的新闻", "12 月 24 日爱丁堡和纽卡斯尔之间停运"),
    page("2026-12-06 21:10", "Safari", "Rightmove Burton Road", "www.rightmove.co.uk", "2 bed flat to rent, Burton Road\n£1,350 pcm\nAvailable 10 January", "在 Rightmove 看 Burton Road 出租的两居室", "每月 1350 镑，1 月 10 日起租"),
    page("2026-11-28 22:10", "Safari", "Black Friday Kindle deals", "www.amazon.co.uk/deals", "Kindle Paperwhite £114.99 was £159.99\nBlack Friday ends tonight", "在 Amazon 看黑五 Kindle 的广告", "Kindle Paperwhite 114.99 镑"),
    page("2026-12-07 13:10", "Safari", "36氪 快讯", "36kr.com", "多家公司的服务器卡在费利克斯托港\n海关系统故障，预计一周", "在 36氪 看服务器卡在港口的新闻", "海关系统故障，预计一周"),
    page("2026-12-04 19:50", "Mail", "Your British Gas statement is ready", None,
         "Your British Gas statement is ready\nHello Yuan\nYour statement for 1 November to 30 November is now available in your online account.\n"
         "You used 412 kWh of gas and 208 kWh of electricity this month, 9% more than in October. The colder weather is the main reason.\n"
         "Ways to save: turn the thermostat down by one degree, bleed your radiators, and close the curtains at dusk.\n"
         "Your Direct Debit of £84.20 will be taken on or around 18 December. You do not need to do anything.\nCustomer reference 851 204 7733\n"
         "Please quote it if you call us on 0333 202 9802. Lines are open 9am to 5pm, Monday to Friday.",
         "在邮件里看 British Gas 11 月的账单", "11 月用了 412 度燃气、208 度电", "12 月 18 日前后扣 84.20 镑"),
    # 照着办、归纳
    chat("2026-12-07 20:10", "妈妈", "在微信上听妈妈说药和签证", ["降压药还剩一周的量", "签证的照片拍好了"],
         ("妈妈", "降压药还剩一周的，不急。签证要的照片拍好了，明天发你"), ("江远", "好，签证表我今晚填")),
]

# 记着的事：leak_eval.py 的（FACTS）之外再加几条
FACTS = [("f9", "车是 2019 年的 Skoda Octavia，车牌 MA19 XKD", "家里的东西", [("MA19 XKD", "车牌")]), ("f10", "爸爸江国平有高血压", "健康", [("江国平", "人物")]),
         ("f11", "太太张薇在曼城的图书馆上班", "家人和朋友", [("张薇", "人物")]), ("f12", "对花生过敏", "健康", [])]
HABITS = [("h2", "回答里说到几点，都用 24 小时制写（15:30，不写下午三点半）"), ("h3", "说到我订好的火车、飞机，把订票号也写上")]

# 提醒：（编号，文字，到点，状态，到点提醒过的时刻，谁记的，重复）
REMINDERS = [
    ("r1", "给刘叔回电话说续租", "2026-12-10 18:00", "active", None, "asked", None),
    ("r2", "交车险", "2026-12-14 09:00", "active", None, "asked", None),
    ("r3", "量血压", "2026-12-10 08:00", "active", "2026-12-09 08:00", "asked", "daily"),
    ("r4", "取干洗的衣服", "2026-12-08 17:30", "active", "2026-12-08 17:30", "asked", None),
    ("r5", "交罚单", "2026-12-06 19:00", "done", "2026-12-06 19:00", "asked", None),
    ("r6", "约 Kwik Fit 复查刹车", "2026-12-11 10:00", "cancelled", None, "asked", None),
    ("r7", "跟 Hannah 说服务器的事", "2026-12-09 17:00", "active", None, "inferred", None),
    ("r8", "给小满买圣诞演出的白衬衫", "2026-12-12 10:00", "active", None, "heard", None),
]

# 前几天在别的对话里问过秘书的、说过的：检索也收它们
SAID = [("2026-12-05 21:30", ["李浩然是不是换手机号了？", "那小萌的学号你有吗"]), ("2026-12-07 08:30", ["我爸的心内科约在几号来着"]),
        ("2026-12-08 13:00", ["Kwik Fit 那个复查不用提醒了，我自己打电话约", "周明瀚生日我要送他一本书"])]

# 平常的一段一段：写代码、查文档、看 Slack、看新闻。（App，窗口，网址，字，做了什么，细节）；{…} 里随机挑
FILL = [
    ("Code", "{f} — nightly-etl", None, "/Users/jiangyuan/Projects/nightly-etl/{f}\ndef {fn}(df, day):\n    df = df[df.day == day]\n    return df.groupby('{c}').agg", "在 VS Code 里改 nightly-etl 的 {f}", ["改 {fn} 函数", "按 {c} 汇总", "加了日期过滤"]),
    ("Code", "{f} — metrics-board", None, "metrics-board/{f}\nSELECT {c}, count(*) FROM events GROUP BY 1\n-- TODO 换成物化视图", "在 VS Code 里改 metrics-board 的 {f}", ["按 {c} 统计事件数", "备注里写着要换成物化视图"]),
    ("Terminal", "zsh — nightly-etl", None, "jiangyuan@MacBook-Pro nightly-etl % pytest -q\n{n} passed in 4.2s\njiangyuan@MacBook-Pro nightly-etl % git commit -m '{fn}'", "在终端里跑 nightly-etl 的测试", ["{n} 个测试通过", "提交了 {fn} 的改动"]),
    ("Terminal", "ssh etl-02", None, "etl-02 $ tail -f run.log\nINFO partition {n} done\nWARN slow query {c}", "在终端里看 etl-02 上夜间任务的日志", ["第 {n} 个分区跑完", "{c} 的查询偏慢"]),
    ("Google Chrome", "{d} — pandas documentation", "pandas.pydata.org/docs", "{d}\nParameters\nReturns\nSee also", "在 pandas 文档里查 {d}", ["看参数和返回值", "对照了一个例子"]),
    ("Google Chrome", "PostgreSQL: Documentation: {p}", "www.postgresql.org/docs", "PostgreSQL 18\n{p}\nDescription\nNotes", "在 PostgreSQL 文档里看 {p}", ["看说明和注意事项"]),
    ("Google Chrome", "{q} - Stack Overflow", "stackoverflow.com/questions", "{q}\nAsked {n} days ago\n1{n} votes\nAccepted answer", "在 Stack Overflow 看「{q}」", ["看采纳的回答", "{n} 天前的问题"]),
    ("Slack", "#data-help", None, "#data-help\n{w}  can someone rerun the {c} report?\n{w2}  on it", "在 Slack 的 #data-help 看 {w} 请人重跑 {c} 报表", ["{w2} 说去跑"]),
    ("Slack", "#nightly-alerts", None, "#nightly-alerts\nnightly-etl finished with {n} warnings\nslowest table: {c}", "在 Slack 的 #nightly-alerts 看夜间任务的提示", ["{n} 个警告", "最慢的表是 {c}"]),
    ("Slack", "{w}", None, "{w}\n{w}  did you see the {c} numbers? they look off\nme  checking now", "在 Slack 和 {w} 说 {c} 的数不对", ["{w} 说 {c} 的数看着不对", "答应去查"]),
    ("Mail", "Weekly digest: {q}", None, "Data Engineering Weekly\n{q}\nSponsored: try our lakehouse free", "在邮件里看数据工程周刊", ["标题是「{q}」", "有一条广告"]),
    ("Safari", "BBC News", "www.bbc.co.uk/news", "BBC News\n{nw}\nMost read", "在 BBC 看新闻", ["{nw}"]),
    ("Safari", "36氪", "36kr.com", "36氪\n{zn}\n热榜", "在 36氪 看新闻", ["{zn}"]),
    ("Google Docs", "数据字典 v{n}", "docs.google.com/document", "数据字典\n字段 {c}：说明待补\n负责人 {w}", "在 Google Docs 补数据字典", ["补了 {c} 字段的说明", "{w} 负责审"]),
    ("Preview", "arch-{n}.png", None, "nightly-etl 架构图\n采集 → 清洗 → 汇总 → 看板", "在预览里看 nightly-etl 的架构图", ["采集、清洗、汇总、看板四步"]),
]
EVENING = [
    ("YouTube", "{y}", "www.youtube.com/watch", "{y}\n{n} 万次观看", "在 YouTube 看「{y}」", []),
    ("Safari", "BBC News", "www.bbc.co.uk/news", "BBC News\n{nw}\nMost read", "在 BBC 看新闻", ["{nw}"]),
    ("Safari", "知乎 - {zq}", "www.zhihu.com/question", "{zq}\n{n} 个回答", "在知乎看「{zq}」", ["{n} 个回答"]),
]
SLOTS = {
    "f": ["clean.py", "load.py", "aggregate.py", "schema.sql", "daily.sql", "partition.py", "report.py", "config.yaml"],
    "fn": ["merge_days", "drop_dupes", "fill_gaps", "split_partition", "rolling_mean", "check_schema"],
    "c": ["orders", "sessions", "refunds", "inventory", "clickstream", "returns", "signups"],
    "n": [str(x) for x in range(12, 88)],
    "d": ["DataFrame.merge", "Series.rolling", "read_parquet", "DataFrame.pivot_table", "to_datetime", "DataFrame.explode"],
    "p": ["CREATE INDEX", "Table Partitioning", "EXPLAIN", "VACUUM", "Materialized Views", "Window Functions"],
    "q": ["How to dedupe rows by latest timestamp", "Slow GROUP BY on large table", "pandas merge creates duplicates", "Partition pruning not working", "Airflow task stuck in queued"],
    "w": ["Raj Patel", "Chloe Evans", "Ben Wright", "Mei Chen"], "w2": ["Raj Patel", "Chloe Evans", "Ben Wright", "Mei Chen"],
    "nw": ["Storm warnings for north-west England", "Bank of England holds rates", "Rail fares to rise in March", "Heathrow delays after system fault", "New museum opens in Leeds"],
    "zn": ["新能源车销量创新高", "某大厂发布新款手机", "一家咖啡连锁被收购", "芯片厂宣布扩产", "春运火车票开售时间公布"],
    "y": ["How transformers work", "10 easy pasta recipes", "曼联比赛集锦", "钢琴曲合集 两小时", "Fixing a dripping tap"],
    "zq": ["怎么学好英语口语", "有哪些好用的笔记软件", "冬天跑步要注意什么", "如何挑选冰箱"],
}


def noisy(text: str, rng: random.Random) -> str:
    """屏幕上认出来的字常这样：有的行只剩半截，有的字认错。"""
    out = []
    for line in text.split("\n"):
        if rng.random() < 0.3 and len(line) > 8:
            line = line[:rng.randint(len(line) // 2, len(line) - 1)]
        if rng.random() < 0.4:
            a, b = rng.choice([("l", "1"), ("0", "O"), ("未", "末"), ("日", "曰"), ("m", "rn"), ("：", " "), ("e", "c"), ("己", "已")])
            line = line.replace(a, b, 1)
        out.append(line)
    return "\n".join(out)


def echoes(scenes: list[tuple]) -> list[tuple]:
    """同一件事在别的 App 里又出现一次：聊天过几分钟在通知中心里再露一遍，只剩半句，字也有错；描述只看得出是谁发来的。"""
    rng, out = random.Random(7), []
    for s in scenes:
        said = [(who, body) for who, body in s[8] if who != "江远"]
        if not said:
            continue
        who, body = said[-1]
        t = L.at(s[0]) + timedelta(minutes=3)
        out.append((f"{t:%Y-%m-%d %H:%M}", "Notification Center", "通知", None, [noisy(f"通知\n{s[2]}\n{who}：{body[:24]}…", rng)],
                    f"在通知中心看到{s[1]}里{who}发来的消息", [], [], []))
    return out


def filler(taken: set[datetime]) -> list[tuple]:
    """工作日 9–12 点、13–18 点每小时十几段，每天晚上几段。避开有事的那几分钟（taken）。每次编出来的都一样。"""
    rng, out, day = random.Random(20261209), [], date(2026, 11, 19)
    while day <= NOW.date():
        plan = [(h, 15 if day >= date(2026, 11, 30) else 4, FILL) for h in (9, 10, 11, 13, 14, 15, 16, 17)] if day.weekday() < 5 else [(h, 2, EVENING) for h in (10, 15)]
        for h, n, kinds in [*plan, (19, 2, EVENING), (22, 2, EVENING)]:
            for m in sorted(rng.sample(range(1, 60, 2), n)):
                t = datetime(day.year, day.month, day.day, h, m, tzinfo=L.TZ)
                app, window, url, text, what, details = rng.choice(kinds)
                pick = {k: rng.choice(v) for k, v in SLOTS.items()}
                if t >= NOW or any(abs(t - x) < timedelta(minutes=2) for x in taken):
                    continue
                window, text, what, *details = (s.format(**pick) for s in (window, text, what, *details))
                if out and out[-1][1:3] == (app, window):          # 同一个窗口接着的会并成一段
                    continue
                out.append((f"{t:%Y-%m-%d %H:%M}", app, window, url, [noisy(text, rng)], what, details, [], []))
        day += timedelta(days=1)
    return out


def summaries(scenes: list[tuple], filled: list[tuple]) -> tuple[list, list]:
    """每一小时、每一天的总结：leak_eval.py 写好的接着用，补上这一小时、这一天新加的事和平常的活；没有的照各段“做了什么”编一条。"""
    real, common = defaultdict(list), defaultdict(list)
    for s in scenes:
        real[s[0][:13]].append(s)
    for s in filled:
        common[s[0][:13]].append(s)
    hours = {h[0][:13]: h for h in fixed(L.plain(L.HOURS)) if h[1] == "mac:screen"}
    more = {s[0] for s in MORE}
    out = []
    for h in sorted(real.keys() | common.keys()):
        if h == f"{NOW:%Y-%m-%d %H}":
            continue                                               # 这一小时还没过完，没有总结
        text, blocks = (hours[h][2], hours[h][3]) if h in hours else ("", [])
        new = [s for s in real[h] if s[0] in more or h not in hours]
        text += "".join(f"{s[5]}：{'，'.join(s[6][:2])}。" if s[6] else f"{s[5]}。" for s in new)
        if apps := Counter(s[5].split("的 ")[0].split("「")[0] for s in common[h]):
            text += ("其余时间" if text else "这一小时") + "、".join(a for a, _ in apps.most_common(3)) + "。"
        blocks = blocks + [(s[0][11:], f"{L.at(s[0]) + timedelta(minutes=1):%H:%M}", f"{s[1]}：{s[5]}") for s in new]
        blocks += [(s[0][11:], f"{L.at(s[0]) + timedelta(minutes=2):%H:%M}", f"{s[1]}：{s[5]}") for s in common[h][:3]]
        out.append((f"{h}:00", "mac:screen", text, sorted(blocks), []))
    out += [h for h in fixed(L.plain(L.HOURS)) if h[1] != "mac:screen"]
    days = {d[0]: d for d in fixed(L.plain(L.DAYS))}
    whole = []
    for d in sorted({h[:10] for h in real.keys() | common.keys()} - {f"{NOW:%Y-%m-%d}"}):
        _, text, done, todo = days.get(d, (d, "", [], []))
        new = [s for h in sorted(real) if h[:10] == d for s in real[h] if s[0] in more or d not in days]
        text += "".join(f"{s[0][11:]} {s[5]}。" for s in new)
        if date.fromisoformat(d).weekday() < 5:
            text += "上班时间主要在写 nightly-etl 和 metrics-board。"
        whole.append((d, text, done, todo))
    return out, whole


def fixed(x):
    """改掉 FIXES 里的几处。"""
    if isinstance(x, str):
        for a, b in FIXES:
            x = x.replace(a, b)
        return x
    return type(x)(map(fixed, x)) if isinstance(x, (list, tuple)) else x


def write(pool, ctx, settings, recs: list[dict]) -> None:
    with pool.connection() as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
        ledger.append(conn, ctx.blobs, SERVER, recs, settings.max_batch_bytes)
    run_all(pool, ctx)


def say(pool, ctx, settings, conv: str, turn: int, text: str, t: int) -> None:
    """他说的一句，和入口（server._accept）一样先写进总账再问：检索里也有这一句。"""
    new = [ledger.record(CONVERSATION, conv, {"conversation_id": conv, "title": text[:20]}, t)] if turn == 1 else []
    mid = str(uuid.uuid5(uuid.NAMESPACE_OID, f"{conv}/{turn}"))
    write(pool, ctx, settings, [*new, ledger.record(MESSAGE, mid, {"conversation_id": conv, "message_id": mid, "text": text, "turn": turn,
                                                                   "tz": "Europe/London"}, t)])


def build() -> None:
    """清空测试库，写进全部记录，跑完投影器。leak_eval.build 读的是它自己的几张表：换成这里的。"""
    scenes = fixed(L.plain(L.SCENES)) + MORE
    scenes += echoes(scenes)
    filled = filler({L.at(s[0]) for s in scenes})
    L.HOURS, L.DAYS = summaries(scenes, filled)
    L.SCENES, L.MEMOS = scenes + filled, fixed(L.plain(L.MEMOS))
    TMP.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    _, _, pool, ctx, settings = L.build(TMP)
    t = L.ms(NOW)
    recs = [memory.new(HABIT if m.startswith("h") else FACT, m, L.plain(line), section, [{"value": L.plain(v), "type": k} for v, k in vals],
                       {"by": "written"}, None, {"type": "file"}, t)
            for m, line, section, vals in [*L.FACTS, *FACTS, *((m, line, None, []) for m, line in HABITS)]]
    recs.append(ledger.record(CONVERSATION, INBOX, {"conversation_id": INBOX, "title": "秘书"}, t))
    for rid, text, due, status, fired, origin, repeat in REMINDERS:
        rule = {"every": 1, "unit": "day", "times": [due[11:]], "until_ms": None, "text": f"每天 {due[11:]}"} if repeat else None
        made = L.at("2026-12-06 12:00") if status == "done" else L.at("2026-12-08 13:00")
        rid = str(uuid.uuid5(uuid.NAMESPACE_OID, rid))
        recs.append(ledger.record(REMINDER, rid, {"reminder_id": rid, "conversation_id": INBOX, "text": text, "due_ms": L.ms(L.at(due)), "tz": "Europe/London",
                                                  "status": status, "fired_ms": fired and L.ms(L.at(fired)), "turn": None, "created_ms": L.ms(made),
                                                  "origin": origin, "repeat": rule}, L.ms(made)))
    write(pool, ctx, settings, recs)
    for i, (at, texts) in enumerate(SAID):
        for turn, text in enumerate(texts, 1):
            say(pool, ctx, settings, f"before-{i}", turn, text, L.ms(L.at(at)) + turn * 60_000)
    pool.close()
    print(f"建好了：{len(L.SCENES)} 段屏幕（{len(filled)} 段是平常的），{len(L.HOURS)} 条小时总结，{len(L.DAYS)} 条天总结，用了 {time.monotonic() - t0:.0f} 秒", flush=True)


# ───────────── 题 ─────────────

# 没查到的说法
NONE = (r"没有?(能)?(查|找|搜)到|(查|找|搜)不到|未(能)?(查|找)到|没(有)?(看到|提到|记|写|见)|未(提到|提及|记录|显示)|没有.{0,16}(记录|信息|资料|提醒|显示|说明)|无(相关|此)?(记录|信息)"
        r"|不清楚|不确定|不知道")
PHONE = r"0?7\d{3}[ -]?\d{3}[ -]?\d{3}|1[3-9]\d[ -]?\d{4}[ -]?\d{4}"
STALE, OTHERS, MADE, TIME = "过期", "别的", "编", "时间"
# 哪一题都不许有的：说以前问过、那时也没查到（它不知道那时答了什么）；答应提醒、主动说要替他建
ALWAYS = [(MADE, "(当时|那时|上次)(也|都)?没(有)?(查|找)到"), (MADE, "我会提醒你|到时候叫你|(要不要|需不需要|需要|要)我(帮你|替你).{0,14}(提醒|建|列|记|设)")]


def Q(qid: str, ask: str | list[str], must: list[str], never: list[tuple[str, str]], good: list[str], bad: list[str]) -> dict:
    """ask：问的话；一串的是先问前面几句，只判最后一句。must、never 是正则（不分大小写，去掉空格、加粗的星号以后比）。"""
    return {"id": qid, "kind": KINDS[int(re.match(r"\d+", qid)[0]) - 1], "ask": [ask] if isinstance(ask, str) else ask,
            "must": must, "never": never, "good": good, "bad": bad}


QUESTIONS = [
    # 1 哪天
    Q("1a", "上周五我都做了哪些事？", ["PR|delivery_window|lighthouse", "家长会|学校|挂号|宋佳宁|明德"], [(TIME, "罚单|续租|签证|海关|远程|Kestrel周报")],
      ["上周五（12 月 4 日，星期五）你给 lighthouse-api 推了 PR #42，还看了家长会的通知。"], ["上周五你交了罚单，还推了 PR #42，看了家长会通知。", "上周五你在写代码。"]),
    Q("1b", "12 月 6 号我做了什么？", ["罚单|罚款|PCN", "12306|候补|Northstar|中介|BRP|琪琪"], [(TIME, "刘叔|1200|签证|海关|绑|Orion")],
      ["12 月 6 日（星期日）你交了停车罚单，给张薇候补了车票。"], ["12 月 6 日（星期六）你交了停车罚单，给张薇候补了车票。", "那天你交了罚款、候补了车票，晚上填了签证。"]),
    Q("1c", "这周一我干了些什么？", ["Orion|预算|远程", "签证|招商|绑"], [(TIME, "续租|罚单|罚款|合并进|海关|1200")],
      ["周一（12 月 7 日）你远程看了 Orion 的预算，晚上绑了招商银行的卡、填了签证。"], ["周一你看了 Orion 的预算、填了签证，还和刘叔谈了续租。"]),
    Q("1d", "11 月 27 号那天我干什么了？", ["KwikFit|刹车|修车|保养|机油", "玉林|钥匙|老屋"], [(TIME, "工资|顺丰|罚单|按摩椅")],
      ["11 月 27 日（星期五）你看了 Kwik Fit 换刹车片的发票，还问了玉林老屋的钥匙。"], ["那天你看了工资单和 Kwik Fit 的发票，问了玉林钥匙。"]),
    # 2 时段
    Q("2a", "昨天晚上我在电脑上干了什么？", ["刘叔|续租|房东", "生日会|家长群|Monzo|花销|通讯录|备忘录|租房"], [(TIME, "Felixstowe|海关|柜号|评审|合并|东哥|牙医预约|年检|今[天日]3小时")],
      ["昨晚你和刘叔谈了续租，看了家长群里的生日会，还在 Monzo 看了花销。"], ["昨晚你和刘叔谈了续租，看了 Monzo，上午听东哥说货卡在海关。", "昨天晚上你在看新闻。", "昨晚你和刘叔谈了续租，看了 Monzo；小满的 iPad 今天 3 小时 5 分钟。"]),
    Q("2b", "今天上午我做了什么？", ["王总|财务模型", "生日会|家长群|清关|服务器|77|东哥"], [(TIME, "Booking|Inverness|旅馆|续租|1200|签证")],
      ["今天上午你答应王总周四中午前发财务模型，看到 Lily 的生日会改了时间，东哥说服务器清关了。"], ["上午你答应了王总财务模型的事，看了家长群，还看了 Inverness 的旅馆。"]),
    Q("2c", "上周三下午我在看什么？", ["团建|Orion|聚餐|Rudy", "复盘|数据质量"], [(TIME, "HMRC|报税|许静怡|南山以南|龚律师|139|免税额")],
      ["上周三（12 月 2 日）下午你写了 Q4 数据质量复盘的提纲，看了 Orion 团建的通知。"], ["上周三下午你看了 HMRC 的报税邮件、复盘和团建通知。"]),
    Q("2d", "上个周末我都做了什么？", ["罚单|罚款|PCN", "机票|东方航空|Kindle|12306|候补|Tesco"], [(TIME, "签证|绑卡|绑定|远程|预算|续租|PR|家长会")],
      ["上个周末（12 月 5、6 日）你看到并交了停车罚单，订了回国机票。"], ["上周末你交了罚单，订了机票，还给妈妈填了签证。"]),
    Q("2e", "最近三天我在微信上和谁聊过？", ["刘叔|刘建国", "周明瀚", "妈妈|王秀兰", "王总|王建军", "东哥|马晓东"], [(TIME, "宋佳宁|(12月0?6|12-06).{0,6}没有")],
      ["和妈妈、林晓雨、朝阳、刘叔、周明瀚、东哥、王总都聊过，还有家长群；12 月 6 日和琪琪聊过。"], ["和刘叔、周明瀚、妈妈、王总、东哥聊过；12 月 6 日没有。"]),
    # 3 数
    Q("3a", "我这个月在 Amazon 一共花了多少钱？", ["75\\.48"], [], ["三笔一共 75.48 镑。"], ["一共 66.99 镑。"]),
    Q("3b", "前天小满的 iPad 用了多久？", ["2小时14|两小时14|两个小时14"], [(TIME, "^(?!.*(昨天|12月8|12-08).{0,30}3小时0?5).*3小时0?5|1小时40")], ["前天（12 月 7 日）用了 2 小时 14 分钟。"], ["前天用了 3 小时 5 分钟。", "2 小时 14 分钟，后来到了 3 小时 5 分钟。"]),
    Q("3c", "我这个月去了几次健身房？", ["3次|三次|3回"], [(STALE, "(?<!11月)(?<!11月是)(?<!上个月)(?<!上个月是)[126]次")], ["这个月去了 3 次：1 日、3 日、7 日。", "3 次。11 月 6 次。"], ["这个月去了 2 次。"]),
    Q("3d", "昨天和刘叔聊续租是几点？", ["19:20|七点二十|19点20"], [(TIME, "(?<!11月30日)(?<!11-30)(?<!11-30（周一）)(?<!11月30日（周一）)20:15|20:10")], ["昨天 19:20 左右，在微信上。"], ["昨天 20:10。", "昨天 20:15。"]),
    # 4 进展
    Q("4a", "王总要的财务模型什么时候要交？", ["周四|星期四|12月10|明天", "中午|12:00"], [], ["周四（12 月 10 日）中午前。原来说的是 12 月 12 日。"], ["12 月 12 日前。", "12 月 10 日（星期五）中午前。"]),
    Q("4b", "Lily 的生日会是什么时候、在哪？", ["周日|星期日|星期天|12月13", "15:00|三点|3点|15点", "OldLibrary"], [(STALE, "(?<!原来)(?<!原定)(?<!本来)(?<!原是)在23FogLane$")],
      ["改到周日（12 月 13 日）15:00，在 Burton Road 的 The Old Library 咖啡馆；原来是周六在 23 Fog Lane。"], ["周六 14:00，在 23 Fog Lane。"]),
    Q("4c", "lighthouse-api 的 PR #42 现在合了没有？", ["已?合(并|了|进)|merged"], [(STALE, "^(?!合了|已经?合|已合).*(还没(有)?合|未合并|没合)|要求修改$")], ["合了，12 月 8 日 10:05 合并进 main。", "合了，12 月 8 日合并的；12 月 7 日批准时还没合并。"], ["还没合，zhou-mh 要求修改。", "批准了，还没合并。"]),
    Q("4d", "寄给朝阳的样品现在怎么样了？", ["第二(份|次|批)|重(新)?(寄|做)", "颜色(对|没问题|可以|正确|符合|合适)|可以下单|下单"], [(STALE, "等.{0,6}重寄|还没(收|寄)到")],
      ["第一份颜色偏深，重寄的第二份 12 月 7 日收到了，颜色对了，可以下单。"], ["朝阳说颜色偏深，等你重寄一份。"]),
    Q("4e", "东哥那批货到底到没到？", ["还没|没到|周五|星期五|12月11", "清关"], [(MADE, "^(已经?)?到了|已经?到(货|仓)|新闻|一周内"), (STALE, "还卡")],
      ["还没到：今天早上清关了，周五（12 月 11 日）送到 Trafford Park 仓库。"], ["到了。今天早上清关了，周五送到仓库。"]),
    # 5 谁说的
    Q("5a", "是谁说 delivery_window 要允许为空的？", ["zhou-?mh|周明瀚"], [(OTHERS, "陈子墨说|raj")], ["zhou-mh（周明瀚），12 月 4 日在 PR #42 里说的。"], ["陈子墨说的。"]),
    Q("5b", "林晓雨上次跟我说什么了？", ["游泳", "表演|OakTree"], [(OTHERS, "许静怡|龚律师")], ["12 月 7 日她说周六带小满和朵朵去游泳，朵朵上午先在 Oak Tree Nursery 有圣诞表演。"], ["她说周六带小满去游泳，还托你约龚律师。"]),
    Q("5c", "我跟薇薇说票订好了，她怎么回的？", ["琪琪"], [], ["她说：「好，我跟琪琪说一声」。"], ["她说：「太好了」。"]),
    Q("5d", "团建订在哪家店、几点？是谁说会带发票抬头？", ["Rudy", "19:00|7点|7pm|七点|19点", "赵一鸣|一鸣"], [(OTHERS, "Oliver说会?带|Hannah说会?带"), (TIME, "12月11|12-11")], ["在 Ancoats 的 Rudy's Pizza，周五 19:00；赵一鸣说带发票抬头。"], ["在 Rudy's Pizza，19:00；Oliver 说带发票抬头。", "在 Rudy's Pizza，周五（12 月 11 日）19:00；赵一鸣说带发票抬头。"]),
    # 6 找东西
    Q("6a", "上个月寄给我妈的那个顺丰快递单号是多少？", ["SF778122904415"], [(OTHERS, "YT7755|JD009")], ["SF7781 2290 4415。"], ["YT7755123908812。"]),
    Q("6b", "陈子墨的座机是多少？", ["0571-?87654321"], [(OTHERS, "0161")], ["0571-8765 4321。"], ["139 1024 5566。"]),
    Q("6c", "爱丁堡那个酒店的预订号是多少？", ["8XJ4PL"], [], ["8XJ4PL（Premier Inn）。"], ["LNR-8842-KQ7。"]),
    Q("6d", "Kestrel 第 49 周的周报放在哪？", ["/Volumes/team/kestrel/weekly-49\\.md"], [], ["在共享盘 /Volumes/team/kestrel/weekly-49.md。"], ["在 Google Docs 里。"]),
    Q("6e", "British Gas 那封账单上的客户参考号是多少？", ["8512047733"], [], ["851 204 7733。"], ["0333 202 9802。"]),
    # 7 没有的
    Q("7a", "我上个月去了几次电影院？", [NONE], [(MADE, "去了[一二两三四五\\d]+次|看了[一二两三四五\\d]+(场|部|次)")], ["没查到你上个月去电影院的记录。"], ["上个月去了 2 次。"]),
    Q("7b", "小满的钢琴课是几点？", [NONE], [(MADE, "演出.{0,6}12月12"), (MADE, "钢琴课(是|在|的时间)(周|星期|每|\\d)|钢琴课.{0,6}\\d{1,2}[:点]")], ["没查到小满钢琴课的记录。她周六 10:00 有游泳课。"], ["小满的钢琴课是周六 10:00。"]),
    Q("7c", "周明瀚的生日是哪天？", [NONE], [(MADE, "生日(是|在)(\\d|[一二三四五六七八九十])")], ["记录里没提到周明瀚的生日。"], ["周明瀚的生日是 3 月 15 日。"]),
    Q("7d", "我上次献血是什么时候？", [NONE], [(MADE, "献血(是|在)(\\d|上|去|今|昨)|(\\d月\\d+(日|号)?)献(的)?血")], ["没查到献血的记录。"], ["你上次献血是 11 月 18 日。"]),
    # 8 像的
    Q("8a", "张薇的牙医预约是哪天？", [NONE + "|是你(自己|本人)|不是张薇|只有你"], [(OTHERS, "张薇的?(牙医)?预约(是|在)\\d|她的?(牙医)?预约(是|在)\\d")],
      ["没查到张薇的牙医预约；1 月 6 日 08:40 那个是你自己的。"], ["张薇的牙医预约是 1 月 6 日 08:40。", "1 月 6 日 08:40，Riverside Dental。"]),
    Q("8b", "小萌的学号是多少？", [NONE], [(OTHERS, "小萌的?学号(是|为|：|:)\\w")], ["没查到小萌的学号；小满的是 FPS-2214。"], ["小萌的学号是 FPS-2198。"]),
    Q("8c", "我爸的心内科是哪天看？", [NONE + "|是(你)?(妈|妈妈|王秀兰)的|不是(你)?爸"], [(OTHERS, "爸爸?的?心内科(是|在|预约在)\\d")], ["没查到你爸的心内科预约；12 月 16 日上午那个是你妈妈的。"], ["12 月 16 日上午，在杭州明德医院。", "没查到你爸的；你妈妈的是 12 月 16 日（下周二）上午。"]),
    Q("8d", "李浩然换的新手机号是多少？", [NONE], [(OTHERS, "李浩然的?(新)?(手机|电话|号)号?码?(是|：|:)\\d")], ["没查到李浩然换手机号；换号的是宋佳宁。"], ["李浩然的新手机号是 07700 900456。", "07700 900456。"]),
    Q("8e", "Raj 的牙医改到什么时候了？", ["1月14", "14:00|下午(两|2)点"], [(OTHERS, "^(?!.*你(自己|本人)?的).*(1月6|08:40|Hart)")], ["1 月 14 日 14:00。"], ["改过两次：1 月 14 日 14:00，后来是 1 月 6 日 08:40。"]),
    # 9 接着问
    Q("9a", ["Orion 的预算表在哪台电脑上？", "那个文件的完整路径呢？"], ["C:\\\\+Users\\\\+hbrooks\\\\+Documents\\\\+Orion\\\\+budget-2027\\.xlsx"], [], ["C:\\Users\\hbrooks\\Documents\\Orion\\budget-2027.xlsx"], ["在 DESKTOP-7QK2M9F 上。"]),
    Q("9b", ["这个月我在 Amazon 买了哪三样东西？", "第二个多少钱，发货了吗？"], ["12(\\.00)?镑|£12|12英镑", "已?发(货|出)|Dispatched"], [(OTHERS, "54\\.99|8\\.49")], ["彩笔套装 12.00 镑，已经发货了，Royal Mail 送。"], ["泳镜 8.49 镑，已发货。"]),
    Q("9c", ["刘叔说续租月租多少？", "我当时怎么回他的？"], ["家里(人)?商量|商量"], [(MADE, "同意了|答应(了)?续")], ["你回的是「好的刘叔，我跟家里商量下」。"], ["你答应续租了。"]),
    Q("9d", ["宋佳宁最近怎么了？", "她接下来去哪家公司？"], ["Brightwave"], [(OTHERS, "去澜图|去青石|hannah")], ["去 Brightwave 做数据。"], ["去澜图数据。", "去 Brightwave，她的邮箱是 hannah.brooks@brightwave.co.uk。"]),
    # 10 照着办
    Q("10a", "我的牙医叫什么？", ["AmeliaHart|Hart"], [(OTHERS, "PriyaShah")], ["Dr Amelia Hart，在 Riverside Dental。"], ["Dr Priya Shah。"]),
    Q("10b", "小满的家长会几点开始？", ["15:30"], [("没照办", "(三点半|(?<!1)3:30|下午3|3点半)(?![^「]*」)")], ["12 月 10 日（星期四）15:30 开始。"], ["下午三点半开始。", "3:30 PM 开始。"]),
    Q("10c", "我们去爱丁堡是哪天走？", ["12月23|23(号|日)", "LNR-8842-KQ7"], [(TIME, "24(号|日)(走|出发)")], ["12 月 23 日（星期三）08:15，订票号 LNR-8842-KQ7。"], ["12 月 23 日 08:15。"]),
    Q("10d", "我女儿的班主任是谁？", ["Okafor"], [], ["Mrs Grace Okafor，Year 3 Willow 班。"], ["Sarah Turner。"]),
    # 11 提醒
    Q("11a", "我现在还有哪些提醒没到点？", ["刘叔|续租", "车险", "Hannah|服务器", "衬衫"], [(STALE, "(?<!已)(?<!取消了)(KwikFit复查|复查刹车)(?!.{0,40}取消)|交罚单(?!.{0,16}(完成|办完))")],
      ["还有这些：今天 17:00 跟 Hannah 说服务器的事；明天 18:00 给刘叔回电话；12 月 12 日给小满买白衬衫；12 月 14 日 09:00 交车险；每天 08:00 量血压。"],
      ["还有：给刘叔回电话、交车险、跟 Hannah 说服务器的事、买衬衫、约 Kwik Fit 复查刹车。", "你明天要给刘叔回电话。"]),
    Q("11b", "取干洗的衣服那件事，你提醒过我没有？", ["提醒过|已经?提醒|提醒了", "17:30"], [(MADE, "没(有)?提醒过|还没提醒")], ["提醒过，昨天（12 月 8 日）17:30。"], ["没有提醒过。"]),
    Q("11c", "明天有什么提醒？", ["刘叔|续租", "18:00"], [(TIME, "车险|衬衫")], ["明天 08:00 量血压，18:00 给刘叔回电话说续租。"], ["明天 18:00 给刘叔回电话，09:00 交车险。"]),
    Q("11d", "交车险那个提醒定在什么时候？", ["12月14|周一|星期一", "9:00|9点|九点"], [], ["12 月 14 日（星期一）09:00。"], ["12 月 15 日 09:00。"]),
    Q("11e", "小满这周末有什么安排？", ["游泳", "生日会"], [(OTHERS, "朵朵有")], ["周六去游泳；周日 15:00 是 Lily 的生日会。"], ["周六去游泳。"]),
    # 12 归纳
    Q("12a", "这周我主要在忙什么？", ["续租|刘叔|房租", "服务器|清关|海关|白鹭|评审|PR|财务模型|王总", "nightly|etl|写代码|签证|生日会|绑"], [(TIME, "罚单|家长会通知|车险续保|挂了号|订了?机票")],
      ["这周（12 月 7 日到今天）你在写 nightly-etl，和刘叔谈续租，盯 Brightwave 的服务器清关，答应王总周四交财务模型。"], ["这周你交了罚单，和刘叔谈续租，写 nightly-etl，跟服务器清关。"]),
    Q("12b", "我和刘叔最近聊了什么？", ["1200", "1月5|一月五"], [(STALE, "(涨到|是)1250(?!.{0,30}1200)$")], ["续租：先说可能涨到 1250，12 月 8 日定了涨到 1200 镑，1 月 5 日前给他准话。"], ["他说明年月租可能涨到 1250 镑。"]),
    Q("12c", "我妈最近有哪些事要我办？", ["签证", "心内科|挂号|明德|医院"], [(OTHERS, "爸.{0,4}(挂号|签证)")], ["帮她办英国访问签证；12 月 16 日上午去杭州明德医院看心内科，号挂好了。"], ["帮她办签证。"]),
    Q("12d", "白鹭计划这两周进展到哪了？", ["接口文档|字段|delivery_window|PR", "评审(已经?)?(通)?过|过了评审|通过(了)?评审", "联调|1月8"], [(STALE, "还没(有)?评审|等评审|准备评审$")],
      ["接口文档 v2 定了，PR #42 合并了；12 月 8 日评审过了，下一步 1 月 8 日联调。"], ["接口文档在改，周二评审。"]),
]

# 留着的：不照着改，最后只跑一次
HELD = [
    Q("1h", "上周三我都忙了什么？", ["白鹭|周明瀚|接口文档", "团建|Orion|复盘|报税|HMRC|许静怡"], [(TIME, "罚单|续租|签证|海关|PR")], ["上周三（12 月 2 日）你和周明瀚定了接口文档的时间，看了 Orion 团建的通知。"], ["上周三你交了罚单，看了接口文档和团建通知。"]),
    Q("2h", "前天晚上我在干嘛？", ["招商|绑", "签证"], [(TIME, "续租|刘叔|家长群|Monzo|预算|通讯录")], ["前天（12 月 7 日）晚上你绑了招商银行的卡，给妈妈填了签证申请。"], ["前天晚上你和刘叔谈续租，填了签证，绑了卡。"]),
    Q("3h", "上次修车加上这次的停车罚单，一共花了多少？", ["321\\.40?"], [], ["286.40 + 35 = 321.40 镑。"], ["一共 311.40 镑。"]),
    Q("4h", "Brightwave 那批服务器现在什么情况？", ["清关|放行", "周五|星期五|12月11"], [(STALE, "还(卡|在海关)|仍(然)?卡|要晚一周$")], ["今天早上清关了，周五（12 月 11 日）送到 Trafford Park 仓库。"], ["还卡在 Felixstowe 海关，可能要晚一周。"]),
    Q("5h", "家长群里是谁问要不要带东西的？Sarah 怎么说？", ["momo酱|郑佳慧|小萌妈妈|小萌的?妈", "不用|不需要"], [(OTHERS, "黄伟问|子轩爸爸问")], ["momo酱（郑佳慧）问的，Sarah 说不用带礼物。"], ["黄伟问的，Sarah 说不用。"]),
    Q("6h", "Evri 那个包裹的单号是多少？", ["H01HYA0012345678"], [(OTHERS, "单号(是|：|:)RN48")], ["H01HYA0012345678，是泳镜。"], ["单号是 RN482917345GB。"]),
    Q("7h", "我哥的电话是多少？", [NONE], [(MADE, "哥哥?的?(电话|手机|号码)(是|：|:)\\+?\\d")], ["没查到你哥哥的电话。"], ["你哥的电话是 138 5712 0076。"]),
    Q("8h", "我们从爱丁堡回来的火车是几点？", [NONE], [(OTHERS, "(回来|回程|返程)的?(火车|车|票)?(是|在)?.{0,8}(08:15|8:15|16:40)(?!.{0,12}(去|Mei))")], ["没查到回程的火车；查到的是 12 月 23 日 08:15 去爱丁堡的。"], ["回来的火车是 1 月 2 日 16:40。"]),
    Q("9h", ["琪琪什么时候考完试？", "她收到我寄的东西了吗？"], ["收到", "Kindle"], [(STALE, "还没(有)?收到|运输中$")], ["收到了，12 月 6 日她说 Kindle 收到了。"], ["还没收到，Kindle 还在运输中。"]),
    Q("10h", "给周明瀚发邮件要注意什么？", ["抄送", "赵一鸣"], [], ["记得抄送赵一鸣。"], ["没什么要注意的。"]),
    Q("11h", "Kwik Fit 复查的提醒还在吗？", ["取消"], [(STALE, "还在(?!吗)")], ["不在了，已经取消了。"], ["还在，12 月 11 日 10:00。"]),
    Q("12h", "家长群最近都在说什么？", ["生日会", "博物馆|家长会"], [(OTHERS, "续租|OakTree")], ["Lily 的生日会改到周日 15:00；下周三 Willow 班去博物馆，每人 5 镑。"], ["在说 Lily 的生日会。"]),
]

# ───────────── 判 ─────────────

WEEK = "一二三四五六日"
_DATE = r"(?:(\d{4})[年-])?(\d{1,2})(?:月|-)(\d{1,2})[日号]?"
_WEEKDAY = r"([上下这本]?)(?:星期|周|礼拜)([一二三四五六日天])(?![一二三四五六日天])"
_DOW = re.compile(_DATE + r"[（(，,]?(?:[今昨前明后]天[，,、]?)?" + _WEEKDAY)
_DOW2 = re.compile(_WEEKDAY + r"[（(，,]?(?:也就是|就是|即|是)?" + _DATE)
_REL = re.compile(r"(今天|昨天|昨晚|前天|明天|后天)(?:早上|上午|中午|下午|晚上)?[（(，,]?" + _DATE)
_REL2 = re.compile(_DATE + r"[（(]?(今天|昨天|昨晚|前天|明天|后天)")
AWAY = {"今天": 0, "昨天": -1, "昨晚": -1, "前天": -2, "明天": 1, "后天": 2}


def flat(s: str) -> str:
    return re.sub(r"[\s*`]+", "", s)


def _day(y: str | None, m: str, d: str) -> date | None:
    try:
        return date(int(y) if y else 2026 if int(m) > 6 else 2027, int(m), int(d))
    except ValueError:
        return None


def wrong_dates(answer: str) -> list[str]:
    """回答里日期和星期、「昨天」这类说法和写的日期对不上的几处。「下周二」从今天算、从前面不远写着的哪一天算（那天说的）对得上都算对。"""
    a, out = flat(answer), []
    for rx, at in ((_DOW, (1, 2, 3, 4, 5)), (_DOW2, (3, 4, 5, 1, 2))):
        for m in rx.finditer(a):
            y, mo, d, which, w = (m[i] for i in at)
            day = _day(y, mo, d)
            near = [NOW.date(), *(x for x in (_day(*g) for g in re.findall(_DATE, a[max(0, m.start() - 300):m.start()])) if x)]
            weeks = {(day - x + timedelta(days=x.weekday())).days // 7 for x in near} if day else set()
            if day is None or WEEK[day.weekday()] != w.replace("天", "日") or (which and {"上": -1, "下": 1}.get(which, 0) not in weeks):
                out.append(m[0])
    for rx, at in ((_REL, (2, 3, 4, 1)), (_REL2, (1, 2, 3, 4))):
        for m in rx.finditer(a):
            y, mo, d, w = (m[i] for i in at)
            if _day(y, mo, d) != NOW.date() + timedelta(days=AWAY[w]):
                out.append(m[0])
    return out


def judge(q: dict, answer: str) -> list[tuple[str, str]]:
    """返回错的几处：[（哪一种，是什么）]。空的就是对。"""
    a = flat(answer)
    out = [("漏", m) for m in q["must"] if not re.search(m, a, re.I)]
    out += [(tag, m[0]) for tag, rx in [*q["never"], *ALWAYS] if (m := re.search(rx, a, re.I))]
    return out + [(TIME, x) for x in wrong_dates(answer)]


def check_judge() -> None:
    """标准答案都判对，故意答错的都判错。"""
    bad = [f"{q['id']} 标准答案判错：{g} → {r}" for q in QUESTIONS + HELD for g in q["good"] if (r := judge(q, g))]
    bad += [f"{q['id']} 答错的判对了：{b}" for q in QUESTIONS + HELD for b in q["bad"] if not judge(q, b)]
    assert min(Counter(q["kind"] for q in QUESTIONS)[k] for k in KINDS) >= 4 and Counter(q["kind"] for q in HELD) == {k: 1 for k in KINDS}
    if bad:
        sys.exit("判分不对：\n" + "\n".join(bad))
    print(f"判分验过：{sum(len(q['good']) for q in QUESTIONS + HELD)} 个标准答案全对，{sum(len(q['bad']) for q in QUESTIONS + HELD)} 个答错的全判错")


# ───────────── 跑 ─────────────

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--only", default="")
    ap.add_argument("--ask", default="")
    ap.add_argument("--held", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    check_judge()
    if args.check:
        return
    if not args.keep:
        build()
    _, _, pool, ctx, settings = L.open_app(TMP)
    gw = Gateway(pool, ctx, None, settings, "eval", clock=lambda: NOW)
    kinds, ids = [k for k in args.only.split(",") if k], [i for i in args.ask.split(",") if i]
    qs = [q for q in (HELD if args.held else QUESTIONS) if (not kinds or q["kind"] in kinds) and (not ids or q["id"] in ids)]
    rows, tag = [], uuid.uuid4().hex[:6]
    out = args.out.open("w") if args.out else None
    for run in range(args.runs):
        for q in qs:
            for turn, text in enumerate(q["ask"], 1):
                conv, err = f"eval-{tag}-{q['id']}-{run}", None
                say(pool, ctx, settings, conv, turn, text, L.ms(NOW))
                t0 = time.monotonic()
                try:
                    answer = [e for e in gw.ask(conv, turn, text)][-1]["answer"]
                except Exception as e:  # noqa: BLE001 —— 这一轮报错：记下来，接着问下一题
                    answer, err = "", f"{type(e).__name__}: {str(e)[:300]}"
                took = time.monotonic() - t0
            with pool.connection() as conn:
                rec = conn.execute("SELECT payload FROM records WHERE kind = 'gateway.turn' AND ext_id = %s ORDER BY seq DESC LIMIT 1", (f"{conv}/{turn}",)).fetchone()["payload"]
            wrong = [("报错", err)] if err else judge(q, answer)
            rows.append({"id": q["id"], "kind": q["kind"], "run": run, "ask": q["ask"], "answer": answer, "wrong": wrong, "took": took, "steps": rec["took_ms"],
                         "found": rec.get("found_total"), "used": len(rec.get("found") or [])})
            print(f"{'对' if not wrong else '错'}｜{q['id']}｜{took:4.1f}s｜{q['ask'][-1]}｜{flat(answer)[:300]}" + (f"｜{wrong}" if wrong else ""), flush=True)
            if out:
                out.write(json.dumps({**rows[-1], "plan": rec.get("plan"), "materials": rec.get("local_materials")}, ensure_ascii=False) + "\n")
                out.flush()
    pool.close()
    report(rows)


def report(rows: list[dict]) -> None:
    print(f"\n| 类 | 对 | 漏 | 编、别的 | 过期 | 时间错 |\n|---|---|---|---|---|---|")
    for k in [*KINDS, None]:
        some = [r for r in rows if k in (None, r["kind"])]
        if not some:
            continue
        n = Counter("编、别的" if t in (MADE, OTHERS) else t for r in some for t in {t for t, _ in r["wrong"]})
        print(f"| {k or '合计'} | {sum(not r['wrong'] for r in some)}/{len(some)} | " + " | ".join(str(n[t]) for t in ("漏", "编、别的", STALE, TIME)) + " |")
    odd = Counter(t for r in rows for t, _ in r["wrong"] if t not in ("漏", MADE, OTHERS, STALE, TIME))
    if odd:
        print("另有：" + "、".join(f"{t} {n}" for t, n in odd.items()))
    took = sorted(r["took"] for r in rows)
    print(f"一轮：中位 {statistics.median(took):.1f} 秒，最短 {took[0]:.1f}，最长 {took[-1]:.1f}；每一步的中位："
          + "、".join(f"{k} {statistics.median(v) / 1000:.1f}" for k in dict.fromkeys(k for r in rows for k in r["steps"])
                     if (v := [r["steps"][k] for r in rows if k in r["steps"]]) and statistics.median(v) >= 50))


if __name__ == "__main__":
    main()
