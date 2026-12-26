"""在真的本地模型（在用的那个，docs/模型接口.md）上量后台扫名字（local_helper/projections/name_scan.py）：
一次给多少字合适，列得全不全，多列了多少。记录全是编的（屏幕上的字、消息、笔记、邮件），不碰总账。

  set -a && . ./.env && set +a
  python scripts/name_scan_eval.py                     一次给 1000、2000、4000 字各量一遍
  python scripts/name_scan_eval.py --chars 2000 --rounds 2

和真的一样：每条切成行（name_scan.lines_of）、整份去重，凑够字数一次问一回（提示词是 gateway.SCAN），再加程序按尾巴认的单位名。
打出：要问几次、每次几秒、提示和回答各多少 token；隐私的名字列出了几个（漏的是哪些）；公开的名字列了几个（多判断几个）；
别的多列的（不在两张表里的，列一些看看）。每次请求前看 /v1/status：模型在忙（别的请求在跑）就等它空下来，一次只发一个。
改了 gateway.SCAN、name_scan 的切法或 CHARS 就跑一遍，数字写进 docs/秘书后台.md「扫名字」。
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from local_helper import runtime  # noqa: E402
from local_helper.config import Settings  # noqa: E402
from local_helper.gateway import SCAN_SCHEMA  # noqa: E402
from local_helper.projections import name_scan  # noqa: E402
from local_helper.pseudonym import NUMBERS, key  # noqa: E402
from local_helper.vision import BadAnswer, Vision, make_vision  # noqa: E402

# 编的记录：（种类，字）。名字都是编的；公开的是谁都知道的软件、牌子、城市、名人
RECORDS = [
    ("微信", """微信
聊天
林晓棠
周五晚上一起吃饭吗？我订了万象城那家
好呀，叫上老潘
老潘
下周二的羽毛球我请假了
文件传输助手
宁湖小学三年级二班家长群
魏老师：明天春游，请家长准备午餐
糖糖妈：收到
顾一舟
转账 ¥200 已收款"""),
    ("微信", """微信
宁湖小学三年级二班家长群
魏老师：本周五下午家长会，地点在学校报告厅
小雨点爸爸：好的，魏老师
糖糖妈：小雨点爸爸，你家孩子的跳绳带了吗
林晓棠
文件传输助手"""),
    ("邮件", """收件箱
Hazelbrook Surgery — Your appointment is confirmed for Thursday 9:40
Priya Nair — Re: Q3 roadmap for Project Kestrel
GitHub — [kestrel-api] Pull request #212 merged
Amazon.co.uk — Your order has been dispatched
Larkfield Primary — Newsletter: PE kit on Tuesday
Tom Whitcombe — Dinner on Saturday?
Netflix — New on Netflix this week"""),
    ("邮件", """From: Priya Nair <priya@fernhill-capital.co.uk>
To: me
Subject: Re: Q3 roadmap for Project Kestrel
Hi, I've moved the Kestrel review to Wednesday. Can you ask Wojtek to send the Ashgrove numbers before then?
Thanks, Priya
Fernhill Capital, 12 Albion Street, Leeds"""),
    ("日历", """日历
12月 2026
周三 10:00 Kestrel review（Priya Nair、Wojtek Nowak）
周四 09:40 Hazelbrook Surgery 复诊
周五 19:00 和林晓棠吃饭
周六 14:00 带小雨点去晨曦琴行
节假日：圣诞节"""),
    ("浏览器", """BBC News
Elon Musk says Tesla will cut prices in China
Manchester City beat Liverpool 2-1 at the Etihad
Taylor Swift announces extra London dates
UK inflation falls to 2.3%
Weather: London 8°C, rain"""),
    ("浏览器", """知乎
如何评价苹果新发布的 iPhone 18？
雷军回应小米汽车交付延迟
杭州亚运会场馆赛后利用情况怎么样
推荐几本适合高中生的科幻小说，比如刘慈欣的《三体》"""),
    ("飞书", """飞书
消息
青梧科技-产品部
沈一帆：灰雁项目的 PRD 我放在云文档了
韩叔：周会改到下午三点
沈一帆：@我 帮忙看下灰雁的埋点方案
项目：灰雁、白鹭
日历
审批"""),
    ("终端", """Last login: Mon Dec 21 09:12 on ttys001
li@Mac-mini kestrel-api % git pull origin main
Updating 3f2a1b..9c8d7e
 src/billing/ashgrove_client.py | 12 ++++++--
li@Mac-mini kestrel-api % pytest -q
48 passed in 3.21s"""),
    ("笔记", """周末安排
周六上午：带小雨点去晨曦琴行上课，下午去外婆家（临安区青山湖街道）
周日：和顾一舟、阿岚去爬北高峰
记得给韩叔还电钻
买：牛奶、鸡蛋、宜家的收纳盒"""),
    ("笔记", """装修
找了明德装饰的周师傅报价，客厅刷墙 3200
厨房的台面用 Caesarstone，宜家的柜子
邻居老金推荐了华强电器城的李老板"""),
    ("消息", """WhatsApp
Uncle Derek
Uncle Derek: Picking you up at Leeds station at 6
Marta K: I'll leave the keys with Mrs Hollis next door
Mum: Did you call Dr Okafor about the prescription?
Mum
Ashgrove Running Club: Sunday 8am at Roundhay Park"""),
    ("消息", """Slack
#kestrel-dev
Wojtek Nowak: deploy to staging done
Priya Nair: thanks! @Ben Carter can you check the Ashgrove webhook?
Ben Carter: on it
#random
Ben Carter: anyone for lunch at Pret?"""),
    ("屏幕", """支付宝
账单
12月20日 盒马鲜生 -86.50
12月19日 滴滴出行 -23.00
12月18日 转账给 顾一舟 -150.00
12月17日 晨曦琴行 -1200.00
余额宝"""),
    ("屏幕", """Visa application form
Full name: ZHANG Mingyuan
Emergency contact: Lin Xiaotang
Employer: Fernhill Capital
Address in UK: Flat 5, 12 Albion Street, Leeds LS1 6HL
Previous visits: 2024, 2025"""),
    ("屏幕", """抖音
推荐
关注
@小杨哥 的直播间
罗翔说刑法
王者荣耀新赛季
同城：杭州西湖"""),
    ("语音备忘", """明天上午记得给魏老师回电话，问小雨点的作业。下午三点去 Hazelbrook Surgery 拿药。晚上跟老潘说一下羽毛球改到周四。"""),
    ("办事", """办事 英国签证
你说的：
紧急联系人写林晓棠，电话用我的
填的：
「Employer」填「Fernhill Capital」（关于我的 f3）
「Address」填「Flat 5, 12 Albion Street」（网页上写的）"""),
]

PRIVATE = """林晓棠|老潘|宁湖小学|魏老师|糖糖妈|顾一舟|小雨点|Hazelbrook Surgery|Priya Nair|Kestrel|kestrel-api|Larkfield Primary|
Tom Whitcombe|Wojtek Nowak|Fernhill Capital|Ashgrove|Albion Street|晨曦琴行|青梧科技|沈一帆|韩叔|灰雁|白鹭|临安区|青山湖街道|
阿岚|明德装饰|周师傅|老金|华强电器城|李老板|Uncle Derek|Marta K|Mrs Hollis|Dr Okafor|Ashgrove Running Club|Roundhay Park|Ben Carter|
ZHANG Mingyuan|Lin Xiaotang|万象城|小雨点爸爸""".replace("\n", "").split("|")
PUBLIC = """微信|GitHub|Amazon.co.uk|Netflix|BBC News|Elon Musk|Tesla|Manchester City|Liverpool|Etihad|Taylor Swift|London|知乎|苹果|
iPhone 18|雷军|小米|小米汽车|杭州|杭州亚运会|刘慈欣|三体|飞书|宜家|Caesarstone|WhatsApp|Leeds|Slack|Pret|支付宝|盒马鲜生|滴滴出行|余额宝|
抖音|罗翔|王者荣耀|西湖|杭州西湖|北高峰|圣诞节|China|UK|Mac-mini|@小杨哥|小杨哥""".replace("\n", "").split("|")


def wait_free(v: Vision) -> None:
    while True:
        st = v.status()
        if v.ready(st) and not st.busy:
            return
        time.sleep(2)


def chunks(chars: int) -> list[list[dict]]:
    lines = list(dict.fromkeys(x for _, t in RECORDS for x in name_scan.lines_of(t)))
    out, cur, n = [], [], 0
    for x in lines:
        if cur and n + len(x) > chars:
            out.append(cur)
            cur, n = [], 0
        cur.append({"hash": 0, "line": x})
        n += len(x) + 1
    return [*out, cur] if cur else out


def once(v: Vision, chars: int) -> dict:
    got, took, tokens = set(), [], []
    texts: dict[str, str] = {}
    for c in chunks(chars):
        wait_free(v)
        for i in range(3):
            try:
                start = time.monotonic()
                ans, usage = runtime.local(v).read("scan_names", name_scan.context(c), SCAN_SCHEMA)
                t = time.monotonic() - start
                names = name_scan.found(c, ans)
                break
            except BadAnswer:
                if i == 2:
                    raise
        took.append(t)
        tokens.append(((usage or {}).get("prompt_tokens") or 0, (usage or {}).get("completion_tokens") or 0))
        for ns in names:
            for x in ns:
                if x["type"] not in NUMBERS:
                    got.add(key(x["text"]))
                    texts[key(x["text"])] = x["text"]
    private = {key(x) for x in PRIVATE}
    public = {key(x) for x in PUBLIC}
    hit = {k for k in private if any(k in g for g in got)}
    return {"requests": len(took), "seconds": took, "tokens": tokens, "missed": sorted(texts.get(k, k) for k in private - hit),
            "private": (len(hit), len(private)), "public": sorted(texts[g] for g in got if g in public),
            "other": sorted(texts[g] for g in got if g not in public and not any(k in g for k in private))}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--chars", type=int, nargs="*", default=[1000, 2000, 4000])
    ap.add_argument("--rounds", type=int, default=1)
    a = ap.parse_args()
    v = make_vision(Settings.from_env())
    v.ping()
    total = sum(len(t) for _, t in RECORDS)
    print(f"编的记录 {len(RECORDS)} 条，{total} 字；隐私的名字 {len(set(map(key, PRIVATE)))} 个，公开的 {len(set(map(key, PUBLIC)))} 个")
    for chars in a.chars:
        name_scan.CHARS = chars
        for r in range(a.rounds):
            out = once(v, chars)
            p, c = zip(*out["tokens"])
            print(f"\n一次 {chars} 字（第 {r + 1} 遍）：问 {out['requests']} 次，每次 {statistics.mean(out['seconds']):.1f} 秒"
                  f"（最长 {max(out['seconds']):.1f}），提示 {statistics.mean(p):.0f} token、回答 {statistics.mean(c):.0f} token")
            print(f"  隐私的列出 {out['private'][0]} / {out['private'][1]}；漏了：{'、'.join(out['missed']) or '无'}")
            print(f"  公开的列了 {len(out['public'])} 个：{'、'.join(out['public']) or '无'}")
            print(f"  别的多列的 {len(out['other'])} 个：{'、'.join(out['other'][:40]) or '无'}")


if __name__ == "__main__":
    main()
