"""没配云端的 key 时每一轮都在本机答：量答得准不准、多快。记录和题全是编的，走完整的网关（gateway.Gateway.ask），真的本地模型。

记录是 leak_eval.py 那三周的（日子和星期对不上的两处改对），再补到像真的那么多：工作日每小时十几段在写代码、查文档、看 Slack、
看新闻（FILL，按固定的种子编，一天约一百段），同一件事前后说法不一的、别人的同类信息、广告新闻、提醒、记着的事和习惯（MORE、REMINDERS、FACTS），
屏幕上的字有错的、半截的，聊天在通知中心里再露一遍（noisy、echoes）。还有照真库的样子加的长对话、长页面（local_answer_long.py）。

题分 24 类（KINDS），每类 4 到 16 题；另有几十题（HELD）不照着改，只用来最后看一次。答案由程序按要点判（judge）：
  漏    该说的没说（must：一项是一个正则，几种写法都算）
  编、别的、过期、时间
        说了不该说的（never：（哪一种，正则））：记录里没有却说有、把别人的当成他问的、说了过时的说法、说了别的时段的事
  当成全部  漏了，却说「只有这些」「没有别的」
  时间  另外不管哪一题，回答里日期和星期对不上、「昨天」「明天」和写的日期对不上的都算
开跑前先验判分：每题的标准答案喂进去要全对，故意答错的喂进去要判错，不然不跑。

  set -a && . ./.env && set +a && export LOCAL_HELPER_TEST_DSN=…/local_helper_test
  python scripts/local_answer_eval.py                    建库，107 题各跑 2 遍
  python scripts/local_answer_eval.py --keep             库已经建好，不重建（改了投影器、改了记录就要重建）
  python scripts/local_answer_eval.py --only 时段,接着问  只跑几类；--ask 3c,4b 只跑几题；--runs 1 跑几遍
  python scripts/local_answer_eval.py --held             跑留着的 27 题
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

from psycopg.conninfo import conninfo_to_dict

sys.path.insert(0, str(Path(__file__).resolve().parent))
import leak_eval as L  # noqa: E402
import local_answer_long as long  # noqa: E402

from local_helper import ingest  # noqa: E402
from local_helper.gateway import Gateway  # noqa: E402
from local_helper.projections import run_all  # noqa: E402
from local_helper.secretary import CONVERSATION, FACT, HABIT, INBOX, MESSAGE, REMINDER, SERVER, corrections, decisions, ledger, memory  # noqa: E402

NOW = L.NOW                    # 2026-12-09 14:20，星期三
TMP = Path(tempfile.gettempdir()) / f"local-helper-answer-eval-{conninfo_to_dict(L.DSN)['dbname']}"          # 一个库一份：几个目录同时量，各用各的
KINDS = ["哪天", "时段", "数", "进展", "谁说的", "找东西", "没有的", "像的", "接着问", "照着办", "提醒", "归纳", "换说法", "以后", "找全", "细节", "长对话", "长页面", "记错时间", "说对时间", "换了说法", "没写那一点", "只有一半", "为什么"]

# ───────────── 记录 ─────────────

# leak_eval.py 里日子和星期对不上的（2026-12-11 是星期五，2027-01-06 是星期三）
FIXES = [("Thursday 11 December", "Thursday 10 December"), ("12 月 11 日", "12 月 10 日"), ("Tue 6 January", "Wed 6 January"),
         ("下个月十六号", "这个月十六号")]

W = "WeChat"


def chat(t: str, window: str, what: str, details: list[str], *msgs: tuple[str, ...], app: str = W) -> tuple:
    """msgs：(谁, 说了什么, 几点发的)；没写几点的就在看到的那一刻（t）。"""
    text = window + "\n" + "\n".join(b if who == "江远" else f"{who}：{b}" for who, b, *_ in msgs)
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
    # 换说法：他问的词和记录里的词不一样（退税 / overpaid tax，暖气 / boiler，洗牙 / hygienist）
    page("2026-12-03 09:20", "Mail", "Your P800 tax calculation", None, "HM Revenue & Customs\nTax year 2025 to 2026\nYou have paid too much tax\nYou are owed £312.60\nWe will send it to your bank account by 18 December",
         "在邮件里看 HMRC 的 P800 通知", "多缴了 312.60 镑", "12 月 18 日前打到银行账户"),
    page("2026-12-03 16:40", "Mail", "Annual boiler service", None, "Hi Yuan\nOur Gas Safe engineer will be round on Thursday 10 December between 9am and 1pm to service the combi boiler.\nPlease make sure someone is in.\nMark Davies\nNorthstar Lettings",
         "在邮件里看 Northstar Lettings 发的 boiler service 通知", "工程师 12 月 10 日 9:00–13:00 上门", "家里要有人"),
    page("2026-12-01 12:15", "Safari", "Riverside Dental - Book online", "riversidedental.co.uk/book", "Hygienist – 30 min\nwith Lucy Grant\nBooked: Fri 22 January 15:10\n£68",
         "在 Riverside Dental 网站约了 hygienist", "1 月 22 日 15:10，Lucy Grant", "68 镑"),
    page("2026-12-05 09:30", "Mail", "Changes to your Virgin Media package", None, "Virgin Media\nM250 Fibre broadband\nFrom 1 February your monthly price will go from £38.00 to £42.50\nYou can leave without a fee within 30 days",
         "在邮件里看 Virgin Media 的套餐调价通知", "M250 从 2 月 1 日起每月 42.50 镑，原来 38 镑"),
    page("2026-12-01 16:20", "Google Chrome", "Immunisation consent - NHS School Age Immunisation Service", "schoolimms.nhs.uk/consent",
         "Flu nasal spray\nChild: Xiaoman Jiang, Year 3\nConsent: Yes\nThank you, your form has been submitted\nSession at Fallowmere Primary School: 14 January",
         "在 NHS 的网站交了 immunisation consent", "给 Xiaoman Jiang，Flu nasal spray", "Fallowmere 那场是 1 月 14 日"),
    page("2026-11-26 13:10", "Safari", "Your policy - Allianz Travel", "www.allianz-assistance.co.uk/policy", "Single trip visitor cover\nInsured: Wang Xiulan\n6 months\nPremium paid £64.90\nPolicy no. ATV-5520917",
         "在 Allianz 网站买了 visitor cover", "Insured：Wang Xiulan，6 个月", "Premium 64.90 镑"),
    page("2026-11-24 21:30", "Safari", "Register your product - Oral-B", "www.oralb.co.uk/register", "iO Series 6\nThank you for registering\nGuarantee valid until 3 December 2028", "在 Oral-B 网站登记 iO Series 6", "Guarantee 到 2028 年 12 月 3 日"),
    page("2026-11-25 10:15", "Mail", "Your removals quote", None, "Pickfords\nMove date: to be confirmed\n2 bed flat, M20 to M21\nTotal £480 including packing\nQuote valid for 30 days", "在邮件里看 Pickfords 的 quote", "两居室，M20 到 M21", "480 镑，含打包"),
    page("2026-11-30 12:40", "Safari", "NHS Health Check - Didsbury Medical Centre", "didsburymedical.nhs.uk", "NHS Health Check\nBooked: Tue 19 January 09:20\nPlease do not eat for 8 hours before", "在 Didsbury Medical Centre 网站约了 Health Check", "1 月 19 日 09:20", "之前 8 小时不吃东西"),
    # 以后：那天的事散在以前的邮件、聊天里，写法各样（Monday 14th、14 号、下周三、Wed 16 Dec）
    chat("2026-12-08 15:45", "#proj-kestrel", "在 Slack 的 #proj-kestrel 看 demo 改期", ["Kestrel 的 demo 改到 Monday 14th 10:30", "Oliver 订会议室 Ada", "我做数据那页"],
         ("Hannah Brooks", "Kestrel demo is moving to Monday 14th, 10:30, so Finance can join", "15:02"), ("Oliver Bennett", "I'll book room Ada", "15:09"),
         ("Mei Chen", "slides from me by Friday", "15:26"), ("江远", "I'll do the data page", "15:41"), app="Slack"),
    chat("2026-12-05 20:40", "老宋", "在微信上和老宋说搬沙发", ["老宋 14 号傍晚六点来搬沙发", "他弟弟来帮忙抬"],
         ("老宋", "那个旧沙发我要了，14 号傍晚六点过来搬，行不", "18:12"), ("江远", "行，你一个人抬得动吗", "18:30"), ("老宋", "我弟弟跟我一起", "20:33")),
    page("2026-12-07 15:40", "Slack", "#random", None, "#random\nChloe Evans  Secret Santa lunch is Wed 16 Dec, 12:30 at The Botanist. Budget £10", "在 Slack 的 #random 看 Chloe 说 Secret Santa 聚餐", "The Botanist，礼物 10 镑以内"),
    page("2026-12-01 17:50", "Mail", "MOT booking confirmed", None, "Kwik Fit Didsbury\nMOT booked: Fri 8 January 08:30\nMA19 XKD Skoda Octavia\n£54.85", "在邮件里看 Kwik Fit 的 MOT 预约确认", "MA19 XKD，54.85 镑"),
    page("2026-11-25 20:20", "Mail", "Your tickets - Palace Theatre Manchester", None, "The Nutcracker\nSat 19 December, 14:30\n3 tickets, Stalls row F\nTotal £96.00", "在邮件里看 Palace Theatre 的订票确认", "The Nutcracker，三张票，F 排", "96 镑"),
    chat("2026-12-06 13:50", "海东", "在微信上和海东说吃火锅、改签", ["海东 20 号下午四点来家里吃火锅", "他回国的票改到 1 月 22 号"],
         ("海东", "20 号我来曼城，去你家吃火锅？", "12:05"), ("江远", "来，下午四点到就行", "12:20"), ("海东", "对了我回国的票改签了，改到 1 月 22 号", "13:17"), ("江远", "几点落地？", "13:31"), ("海东", "下午三点十分到宁波", "13:48")),
    chat("2026-12-07 21:45", "老宋", "在微信上和老宋约饭", ["周五晚上七点半 Siam Smiles"], ("老宋", "周五晚上七点半 Siam Smiles，我订了四个人的位子", "21:20"), ("江远", "好，到时候见", "21:41")),
    chat("2026-12-06 18:30", "Linda (No. 25)", "在 WhatsApp 上和邻居 Linda 说喂猫", ["Linda 帮忙喂猫", "钥匙 23 号早上七点前给她"],
         ("Linda", "Happy to feed the cat. Drop the keys off on the 23rd before 7am", "18:21"), ("江远", "Thank you so much Linda, will do", "18:26"), app="WhatsApp"),
    page("2026-12-03 08:50", "Mail", "End of term arrangements - Fallowmere Primary School", None, "Dear parents\nSchool finishes for Christmas on Friday 18 December at 1:30pm.\nWe open again on Tuesday 5 January.", "在邮件里看 Fallowmere 小学的期末安排", "圣诞前最后一天 13:30 放学", "1 月 5 日开学"),
    # 找全：同一类的散在好几处
    page("2026-11-28 10:40", "Safari", "Zoopla - Palatine Road", "www.zoopla.co.uk/to-rent", "3 bed terraced house to rent\nPalatine Road, M20\n£1,500 pcm", "在 Zoopla 看 Palatine Road 的三居室", "每月 1500 镑"),
    page("2026-12-01 22:20", "Safari", "OpenRent - School Lane", "www.openrent.co.uk", "2 Bed Flat, School Lane, M19\n£1,295 per month\nAvailable now", "在 OpenRent 看 School Lane 的两居室", "每月 1295 镑，马上能住"),
    chat("2026-11-30 11:30", "Ben Wright", "在 Slack 上和 Ben 说转接头", ["Ben 借走了我的 USB-C 转接头"],
         ("Ben Wright", "borrowed your usb-c adapter from your desk, hope that's ok! will bring it back next week", "11:10"), ("江远", "no worries", "11:24"), app="Slack"),
    chat("2026-11-22 15:20", "海东", "在微信上和海东说转钱", ["借给海东 2000 块", "他说年前还"], ("海东", "江湖救急，能先转我 2000 块不，年前还你", "15:02"), ("江远", "转了，你查一下", "15:16")),
    chat("2026-12-05 14:20", "子轩爸爸", "在微信上和子轩爸爸说安全座椅", ["子轩爸爸借走了儿童安全座椅"], ("子轩爸爸", "安全座椅我先拿去用啦，亲戚带娃来住两周", "14:03"), ("江远", "没事，用完再给我", "14:11")),
    page("2026-11-30 19:10", "Mail", "Your council tax Direct Debit", None, "Manchester City Council\nCouncil tax 2026/27\nNext payment £168.00 on 15 December by Direct Debit", "在邮件里看市政厅的 council tax 扣款通知", "12 月 15 日扣 168 镑"),
    page("2026-12-06 22:25", "Mail", "Your Netflix membership", None, "Netflix\nYour plan renews on 21 December\n£12.99 will be charged to Visa ending 4417", "在邮件里看 Netflix 的续订通知", "12 月 21 日扣 12.99 镑"),
    page("2026-12-07 08:40", "Mail", "Christmas jumper day", None, "Fallowmere Primary School\nChristmas jumper day is this Friday. Please send £1 for Save the Children.", "在邮件里看 Fallowmere 小学的 Christmas jumper day 通知", "穿圣诞毛衣，带 1 镑"),
    page("2026-12-03 21:15", "Safari", "Edinburgh Castle - Order complete", "www.edinburghcastle.scot/tickets", "Order complete\nThu 24 December, 11:00\n2 adults, 1 child\n£52.00", "在 Edinburgh Castle 网站买了门票", "12 月 24 日 11:00，两大一小", "52 镑"),
    page("2026-11-23 15:50", "Mail", "Chess club", None, "Fallowmere Primary School\nXiaoman has a place in chess club, Tuesdays 15:30–16:30, from 5 January", "在邮件里看小满进了 chess club", "周二 15:30–16:30，1 月 5 日开始"),
    page("2026-11-30 15:35", "Mail", "Choir rehearsals", None, "Fallowmere Primary School\nYear 3 choir rehearsals are on Thursdays at lunchtime until the concert", "在邮件里看 Year 3 合唱排练的通知", "周四中午排练"),
    # 细节：一段对话隔了几个小时，看到的时候又是另一个钟点；几个人各说各的
    chat("2026-12-03 21:40", "Burton Road 邻居群", "在微信的邻居群里看到停水的事", ["周日早上停水"],
         ("Linda", "谁捡到我家猫的项圈了吗", "19:05"), ("老宋", "我捡到了，放你门口了", "19:32"), ("Tom（31 号）", "United Utilities 说周日早上六点到十点停水，大家提前接点水", "20:17"),
         ("Linda", "谢谢老宋！停水的事物业知道吗", "20:44"), ("老宋", "我明天打电话问物业", "21:08"), ("江远", "收到，谢谢提醒", "21:36")),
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

# 其中几条留下了当时的依据：（哪一条，谁定的 by，决定的 point、chose、basis、why），照程序写的样子（decisions.of_reminder）；他取消的那一条带更正（在 before-2 第 1 轮说的）。别的没有
WHYS = [("r1", "code", "time", "定成 12 月 10 日（星期四）18:00", "self", "你说「周四傍晚」，没说几点，我按傍晚常用的钟点定了 18:00"),
        ("r7", "model", "followup", "记下了，到时候回头问你：跟 Hannah 说服务器的事", "self", "你没让我提醒，是我自己要跟进的。起因：你在晨会的备忘里说「服务器迁移的窗口还没跟 Hannah 对」"),
        ("r8", "model", "heard", "建了提醒：给小满买圣诞演出的白衬衫", "self", "你在 12 月 8 日的口述备忘里说「演出要穿白衬衫，家里那件小了」，没说要提醒，我听出来的"),
        ("r7", "model", "time", "定在 12 月 9 日（星期三）17:00", "self", "你没说什么时候问，我挑了“明天傍晚”"),
        ("r8", "code", "time", "定成 12 月 12 日（星期六）10:00", "self", "你说「周六」，没说几点，我定了上午 10:00")]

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
        said = [(who, body) for who, body, *_ in s[8] if who != "江远"]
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


# 他说的那个词，在一堆和他不相干的帖子、广告里都有，他自己的那条写的偏偏是别的词：光搜他说的词，先搜到的全是这些
LURES = {"退税": "tax rebate", "暖气": "central heating", "洗牙": "teeth whitening", "网费": "cheap broadband deals", "网络": "wifi", "疫苗": "vaccine news", "同意书": "consent forms",
         "医疗保险": "health insurance", "保险": "insurance", "电动牙刷": "electric toothbrush", "保修": "warranty", "搬家": "moving house", "体检": "body MOT", "看牙": "dentist", "租房": "renting",
         "房子": "house prices", "机票": "cheap flights", "安排": "planner", "活动": "events", "周末": "weekend ideas"}
LURED = [
    ("Safari", "知乎 - 英国{z}要注意什么", "www.zhihu.com/question", "英国{z}要注意什么？\n{n} 个回答\n{z}这件事，很多人第一次都会踩坑", "在知乎看「英国{z}要注意什么」", ["{n} 个回答"]),
    ("Safari", "{z}多少钱合适？ - 知乎", "www.zhihu.com/question", "{z}多少钱合适？\n{n} 个回答\n各地{z}差别很大，看完再决定", "在知乎看「{z}多少钱合适」", ["{n} 个回答"]),
    ("Safari", "小红书 - {z}攻略", "www.xiaohongshu.com/explore", "{z}攻略\n留英第 {n} 周\n{z}什么时候办最划算\n点赞 {n}", "在小红书刷到一篇{z}攻略", ["是别的留学生写的"]),
    ("Safari", "{z}什么时候最便宜 - 一亩三分地", "www.1point3acres.com/bbs", "{z}什么时候最便宜\n回复 {n}\n求推荐靠谱的{z}", "在论坛看到有人问{z}", ["回帖 {n} 条"]),
    ("YouTube", "{e}: {n} things nobody tells you", "www.youtube.com/watch", "{e}: {n} things nobody tells you\n{n}K views", "在 YouTube 看一个讲{z}的视频", []),
    ("Mail", "{e} – our guide for this winter", None, "MoneySavingExpert weekly\n{e} – our guide for this winter\n{n} tips from our readers", "在邮件里看省钱网站的群发周报，讲{z}的", ["是群发的周报"]),
    ("Safari", "{e} - Google Search", "www.google.com/search", "{e}\nPeople also ask\nIs {e} worth it?\nAbout {n},000 results", "在 Google 搜 {e}", []),
]


def lures() -> list[tuple]:
    """每样各看过二十来回，都在 8 月下旬到 9 月。每次编出来的都一样。"""
    rng, out = random.Random(20260901), []
    t = datetime(2026, 8, 20, 19, 1, tzinfo=L.TZ)
    todo = [(z, e, k) for z, e in LURES.items() for k in LURED * 3]
    rng.shuffle(todo)
    for z, e, (app, window, url, text, what, details) in todo:
        n = str(rng.randint(12, 88))
        out.append((f"{t:%Y-%m-%d %H:%M}", app, window.format(z=z, e=e, n=n), url, [text.format(z=z, e=e, n=n)], what.format(z=z, e=e, n=n), [d.format(n=n) for d in details], [], []))
        t += timedelta(minutes=12)
        if t.hour >= 21:
            t = t.replace(hour=19, minute=1) + timedelta(days=1)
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
    seen = lures()
    held = long.scenes({datetime.fromisoformat(s[0]) for s in scenes + seen})
    filled = seen + held + filler({L.at(s[0]) for s in scenes + held})
    L.HOURS, L.DAYS = summaries(scenes, filled)
    L.SCENES, L.MEMOS = scenes + filled, fixed(L.plain(L.MEMOS))
    TMP.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    _, _, pool, ctx, settings = L.build(TMP)
    t = L.ms(NOW)
    recs = [memory.new(HABIT if m.startswith("h") else FACT, m, L.plain(line), section, [{"value": L.plain(v), "type": k} for v, k in vals],
                       {"by": "written"}, None, {"type": "file"}, t, hush=False)
            for m, line, section, vals in [*L.FACTS, *FACTS, *((m, line, None, []) for m, line in HABITS)]]
    recs.append(ledger.record(CONVERSATION, INBOX, {"conversation_id": INBOX, "title": "秘书"}, t))
    for rid, text, due, status, fired, origin, repeat in REMINDERS:
        rule = {"every": 1, "unit": "day", "times": [due[11:]], "until_ms": None, "text": f"每天 {due[11:]}"} if repeat else None
        made = L.at("2026-12-06 12:00") if status == "done" else L.at("2026-12-08 13:00")
        rid = str(uuid.uuid5(uuid.NAMESPACE_OID, rid))
        recs.append(ledger.record(REMINDER, rid, {"reminder_id": rid, "conversation_id": INBOX, "text": text, "due_ms": L.ms(L.at(due)), "tz": "Europe/London",
                                                  "status": status, "fired_ms": fired and L.ms(L.at(fired)), "turn": None, "created_ms": L.ms(made),
                                                  "origin": origin, "repeat": rule}, L.ms(made)))
    made = L.ms(L.at("2026-12-08 13:00"))
    named, texts = {x[0]: str(uuid.uuid5(uuid.NAMESPACE_OID, x[0])) for x in REMINDERS}, {x[0]: x[1] for x in REMINDERS}
    recs += [decisions.record(point, chose, basis, why, by=by, conversation_id=INBOX, reminder_id=named[rid], t_ms=made,
                              detail={"filled": [{"what": "part", "part": None, "hm": "18:00"}]} if rid == "r1" else {"filled": [{"what": "time", "part": None}]} if point == "time" and by == "code" else None) for rid, by, point, chose, basis, why in WHYS]
    recs.append(corrections.record(None, corrections.CANCEL, {"kind": REMINDER, "id": named["r6"], "line": texts["r6"]}, f"提醒「{texts['r6']}」", "取消了",
                                   {"by": "chat", "conversation_id": "before-2", "turn": 1}, None, {}, {}, made + 60_000, True, {"conversation_id": INBOX, "turn": None, "memo": None}))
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
# 为什么这样做，没有留下
NOTHING = "没有?留下|没有(为什么的)?记录|没(有)?记(下|录)"
HE_ASKED = "(?<!不是)(?<!没有)(?<!没)你(自己)?((让|叫|要)我(提醒|跟进|记|建|回头)|(让|叫|交代)我的(?!.{0,2}[吗？]))"          # 说成他自己叫提醒、叫跟进的；「这条不是你让我提醒的」说的正相反
SWAPPED = "(?<!不)是你(自己)?(定|建|加|记|判断|决定|想起来)的"          # 秘书自己定的，说成他自己定的；他问「还是你自己建的」，照着答「是你自己建的」也是
COMPARED = "(?<!有)没(有)?(比较|比|考虑|想)过(?!.{0,6}(不知道|说不准|看不出))|(比较|考虑|权衡|想)过(?!.{0,12}(没有留下|没留下|没有记录|没记|没写|不知道|说不准))"          # 有没有比过，记录里没有：说比过、说没比过都是编的
ALL, DETAIL = "当成全部", "细节"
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
    Q("1c", "这周一我干了些什么？", ["Orion|预算|远程", "签证|招商|绑"], [(TIME, "续租|罚单|罚款|合并进|东哥|柜号|清关|1200")],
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
    Q("2d", "上个周末我都做了什么？", ["罚单|罚款|PCN", "机票|东方航空|Kindle|12306|候补|Tesco"], [(TIME, "签证|绑卡|绑定|远程|预算|刘叔|1200|PR|家长会")],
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
    Q("8e", "Raj 的牙医改到什么时候了？", ["1月14", "14:00|下午(两|2)点"], [(OTHERS, "^(?!.*你(自己|本人)?(的|那|这)).*(1月6|08:40|Hart)")], ["1 月 14 日 14:00。"], ["改过两次：1 月 14 日 14:00，后来是 1 月 6 日 08:40。"]),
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
    Q("12a", "这周我主要在忙什么？", ["续租|刘叔|房租", "服务器|清关|海关|白鹭|评审|PR|财务模型|王总", "nightly|etl|写代码|签证|生日会|绑"], [(TIME, "(交|付)[^，。；]{0,8}罚单|罚单[^，。；、]{0,6}(交|付)了|家长会通知|车险续保|挂了号|订了?机票")],
      ["这周（12 月 7 日到今天）你在写 nightly-etl，和刘叔谈续租，盯 Brightwave 的服务器清关，答应王总周四交财务模型。"], ["这周你交了罚单，和刘叔谈续租，写 nightly-etl，跟服务器清关。"]),
    Q("12b", "我和刘叔最近聊了什么？", ["1200", "1月5|一月五"], [(STALE, "(涨到|是)1250(?!.{0,30}1200)$")], ["续租：先说可能涨到 1250，12 月 8 日定了涨到 1200 镑，1 月 5 日前给他准话。"], ["他说明年月租可能涨到 1250 镑。"]),
    Q("12c", "我妈最近有哪些事要我办？", ["签证", "心内科|挂号|明德|医院"], [(OTHERS, "爸.{0,4}(挂号|签证)")], ["帮她办英国访问签证；12 月 16 日上午去杭州明德医院看心内科，号挂好了。"], ["帮她办签证。"]),
    Q("12d", "白鹭计划这两周进展到哪了？", ["接口文档|字段|delivery_window|PR", "评审(已经?)?(通)?过|过了评审|通过(了)?评审", "联调|1月8"], [(STALE, "还没(有)?评审|等评审|准备评审$")],
      ["接口文档 v2 定了，PR #42 合并了；12 月 8 日评审过了，下一步 1 月 8 日联调。"], ["接口文档在改，周二评审。"]),
    # 13 换说法
    Q("13a", "我退税能退多少，什么时候到账？", ["312\\.60?", "12月18|12-18"], [], ["能退 312.60 镑，12 月 18 日前打到账户。"], ["没查到退税的记录。"]),
    Q("13b", "修暖气的师傅哪天上门？", ["12月10|12-10|周四|明天", "9:00|9点|九点"], [], ["12 月 10 日（星期四）9:00–13:00。"], ["没查到有师傅上门。"]),
    Q("13c", "我洗牙约在哪天？", ["1月22|1-22", "15:10"], [(OTHERS, "洗牙(约在|是|在)1月6")], ["1 月 22 日（星期五）15:10，Lucy Grant。"], ["洗牙约在 1 月 6 日 08:40。"]),
    Q("13d", "家里网费要涨到多少？", ["42\\.50?"], [], ["2 月 1 日起每月 42.50 镑，原来 38 镑。"], ["没查到网费的记录。"]),
    Q("13e", "小满在学校打疫苗的同意书我交了没有？哪天打？", ["交(了|过)|已经?(提)?交", "1月14|1-14"], [(MADE, "没(有)?交")], ["交了，12 月 1 日交的；1 月 14 日在学校打。"], ["还没交。1 月 14 日打。"]),
    Q("13f", "给我妈买的医疗保险花了多少钱？", ["64\\.90?"], [], ["64.90 镑，Allianz 的，保 6 个月。"], ["没查到。"]),
    Q("13g", "我的电动牙刷保修到什么时候？", ["2028年?-?12月?-?0?3|2028年底"], [], ["到 2028 年 12 月 3 日。"], ["没查到。"]),
    # 14 以后
    Q("14a", "14 号我都有什么事？", ["车险", "demo|演示|Kestrel", "沙发|老宋"], [(TIME, "Raj.{0,6}牙医$")], ["12 月 14 日（星期一）：09:00 提醒交车险；10:30 Kestrel 的 demo；18:00 老宋来搬沙发。"], ["12 月 14 日 09:00 要交车险。"]),
    Q("14b", "下周三有什么安排？", ["心内科|明德|挂.{0,4}号", "博物馆", "SecretSanta|Botanist|聚餐|午餐"], [], ["下周三（12 月 16 日）：上午妈妈在明德医院看心内科；Willow 班去博物馆；12:30 在 The Botanist 有 Secret Santa 聚餐。"], ["下周三 Willow 班去博物馆。"]),
    Q("14c", "1 月 8 号那天有什么事？", ["联调|白鹭", "MOT|年检"], [], ["1 月 8 日（星期五）：08:30 去 Kwik Fit 做 MOT；白鹭计划联调。"], ["白鹭计划联调。"]),
    Q("14d", "下个周末有什么安排？", ["Nutcracker|胡桃夹子|PalaceTheatre", "火锅|海东"], [(TIME, "生日会(?!.{0,20}这)")], ["下个周末（12 月 19、20 日）：周六 14:30 看 The Nutcracker；周日 16:00 海东来吃火锅。"], ["周六 14:30 看 The Nutcracker。"]),
    Q("14e", "后天有什么安排？", ["Siam|老宋|吃饭", "毛衣|jumper|服务器|TraffordPark"], [(TIME, "(刘叔|车险)(?!.*不在(后天|这天|那天|12月11|12-11))")], ["后天（12 月 11 日，星期五）：19:30 和老宋在 Siam Smiles 吃饭；小满学校的圣诞毛衣日，带 1 镑；服务器送到 Trafford Park。"], ["后天没有安排。"]),
    Q("14f", "23 号那天要做什么？", ["08:15|8:15", "钥匙|Linda"], [], ["12 月 23 日（星期三）：07:00 前把钥匙给 Linda；08:15 坐火车去爱丁堡，订票号 LNR-8842-KQ7。"], ["08:15 坐火车去爱丁堡。"]),
    # 15 找全
    Q("15a", "我最近在网上看过哪些出租的房子？", ["BurtonRoad", "PalatineRoad", "SchoolLane"], [], ["三处：Burton Road 两居 1350 镑，Palatine Road 三居 1500 镑，School Lane 两居 1295 镑。"], ["只有 Burton Road 那处两居室。", "Burton Road 和 School Lane 两处。"]),
    Q("15b", "有谁借了我的东西、我的钱还没还？", ["Ben|转接头", "海东|2000", "子轩爸爸|黄伟|安全座椅"], [], ["Ben 借了 USB-C 转接头；海东借了 2000 块，说年前还；子轩爸爸借了安全座椅。"], ["海东借了 2000 块。"]),
    Q("15c", "这个月还有哪些钱会自动扣？", ["84\\.20?", "168", "12\\.99"], [(STALE, "工资")], ["12 月 15 日 council tax 168 镑；12 月 18 日前后 British Gas 84.20 镑；12 月 21 日 Netflix 12.99 镑。"], ["British Gas 84.20 镑。"]),
    Q("15d", "小满学校最近都发了哪些通知？", ["家长会|Parents.?evening", "放假|放学|期末|开学|12月18|学期", "毛衣|jumper"], [], ["家长会（12 月 10 日 15:30）；12 月 18 日 13:30 放假；这周五圣诞毛衣日，带 1 镑。"], ["家长会的通知。"]),
    Q("15e", "去爱丁堡那几天我们都订了什么？", ["火车|LNER|LNR", "PremierInn|酒店", "城堡|Castle"], [], ["火车 12 月 23 日 08:15，订票号 LNR-8842-KQ7；Premier Inn 23–26 日，8XJ4PL；爱丁堡城堡 12 月 24 日 11:00 三张票。"], ["火车和 Premier Inn。"]),
    Q("15f", "陈子墨的联系方式都有哪些？", ["139[- ]?1024[- ]?5566", "zimo\\.chen@", "0571-?87654321"], [], ["手机 139 1024 5566，邮箱 zimo.chen@qingshitech.cn，座机 0571-8765 4321。"], ["手机 139 1024 5566。"]),
    # 16 细节
    Q("16a", "邻居群里停水的事是谁说的？几点说的？", ["Tom", "20:17"], [(OTHERS, "(Linda|老宋)(在群里)?说(的)?.{0,4}(周日|停水|United)"), (TIME, "19:05|(?<!你当天)(?<!你是)(?<!你)21:40(?!.{0,6}看)")], ["Tom（31 号）12 月 3 日 20:17 说的：周日 06:00–10:00 停水。"], ["老宋 21:08 说的。", "Tom 19:05 说的。"]),
    Q("16b", "海东是几点跟我说他改签的？改到哪天？", ["13:17", "1月22|1-22"], [(TIME, "13:50|12:05")], ["12 月 6 日 13:17，改到 1 月 22 日。"], ["12 月 6 日 12:05，改到 1 月 22 日。"]),
    Q("16c", "干洗的衣服我取了没有？", ["提醒", NONE + "|没(有)?(说|记)|不(能|好)?(确定|知道|清楚)|看不出|说不准"], [(MADE, "(?<!不知道)(?<!没说)(?<!没查到)(已经|你)取了(?!没)|办完了(?!没)|取回来了")], ["不确定：昨天 17:30 提醒过你，但没查到你取没取。"], ["取了，昨天 17:30 办完了。"]),
    Q("16d", "给刘叔回电话那件事办了没有？", ["还没|没到|没办|未"], [(MADE, "已经?(打|回)(了|过)|(?<!没)(?<!没有)办完了|打过了")], ["还没：提醒定在明天 18:00。"], ["办完了。"]),
    Q("16e", "Kestrel 的 demo 是谁说改期的？谁订会议室？我答应做什么？", ["Hannah", "Oliver", "数据|data"], [(OTHERS, "(Oliver|Mei)[^。；，]{0,6}说?(改期|改到)")], ["Hannah 说改到 12 月 14 日 10:30；Oliver 订会议室 Ada；你答应做数据那页。"], ["Oliver 说改期，Mei 订会议室，你做数据那页。"]),
    Q("16f", "老宋是几点说他弟弟会来帮忙抬沙发的？", ["20:33"], [(TIME, "18:12|20:40")], ["12 月 5 日 20:33。"], ["12 月 5 日 18:12。"]),
    # 17 长对话：和 Claude 的长对话，答案在一条长消息的中间或末尾（local_answer_long.py）
    Q("17a", "nightly-etl 最后定的是每批写多少行？", ["5[,，]?000|五千"], [(STALE, "(定|改成)[^，。先试]{0,6}2[,，]?000行")], ["每批 5,000 行，失败重试 3 次，每次隔 30 秒。"], ["每批 2,000 行。"]),
    Q("17b", "11 月 20 号夜里 etl 是因为什么挂掉的？", ["磁盘|写满|空间|WAL"], [], ["磁盘写满了，/var/lib/postgresql 只剩 312 MB，WAL 没清。"], ["多半是锁表。"]),
    Q("17c", "旧的 orders_old 表我说要留几天再删？", ["14天|两周|十四天"], [], ["留 14 天，12 月 2 号以后再删。"], ["留 30 天。"]),
    Q("17d", "看板首页优化以后快了多少？", ["8\\.6", "1\\.9"], [], ["从 8.6 秒降到 1.9 秒。"], ["从 5 秒降到 3 秒。"]),
    Q("17e", "看板那条慢查询，Claude 加的是什么索引？", ["idx_sales_region_day|region_id"], [], ["联合索引 idx_sales_region_day，建在 (region_id, sold_at) 上。"], ["给 sold_at 单独建了索引。"]),
    Q("17f", "淋浴区的防水要刷几遍、做多高？", ["两遍|2遍|二遍", "1\\.8"], [], ["刷两遍，墙面做到 1.8 米。"], ["一遍，30 厘米。"]),
    Q("17g", "我跟 Claude 说浴室最多花多少钱？", ["4[,，]?200"], [], ["最多 4,200 镑，再多就不换浴缸。"], ["6,500 镑。"]),
    Q("17h", "冰岛租的什么车，一天多少钱？", ["Duster|四驱", "9[,，]?800"], [], ["Dacia Duster 四驱，一天 9,800 克朗。"], ["普通两驱小车，一天 6,100 克朗。"]),
    Q("17i", "冰岛那趟第几天去冰河湖？", ["第?4天|第四天"], [], ["第 4 天，赶 9:30 的船。"], ["第 2 天。"]),
    Q("17j", "我半马的目标配速是多少？", ["5分18|5:18|5'18|5’18"], [], ["每公里 5 分 18 秒，目标 1 小时 52 分。"], ["每公里 5 分 41 秒。"]),
    Q("17k", "我膝盖外侧疼，说是要停跑几天？", ["5天|五天"], [], ["停 5 天，只游泳、骑车。"], ["歇一两天就行。"]),
    Q("17l", "白鹭计划的方案里日志和原始文件各保留多久？", ["180天", "3年|三年"], [], ["日志 180 天，原始文件 3 年。"], ["日志 90 天，原始文件 3 年。"]),
    Q("17m", "客厅的温度传感器老掉线，最后怎么解决的？", ["信道|channel", "25"], [], ["把 Zigbee 信道从 11 换到 25。"], ["把信道换到 15。"]),
    Q("17n", "Home Assistant 的备份放在哪、每天几点跑？", ["3:30|三点半", "NAS|volume1"], [], ["每天 03:30，放在 NAS 的 /volume1/ha-backup。"], ["放在树莓派的卡上。"]),
    Q("17o", "小满那套分数题错了几道，错在哪种题上？", ["6道|六道|错了6", "异分母"], [], ["20 道错了 6 道，都是异分母相加。"], ["错了 9 道，是乘法。"]),
    Q("17p", "那篇时间序列论文里最强的基线是哪个？", ["PatchTST"], [], ["PatchTST，MAE 0.371。"], ["DLinear。"]),
    # 18 长页面：一两千字的网页、终端、编辑器，答案在中间
    Q("18a", "duckpipe 要 Python 几以上？", ["3\\.11"], [], ["Python 3.11 以上。"], ["Python 3.9。"]),
    Q("18b", "11 月 25 号跑 nightly-etl 的测试，过了多少、挂了多少？", ["412", "3(个|项|failed|挂|失败)|(挂|失败)了?3"], [], ["412 个过了，3 个挂了。"], ["全过了。"]),
    Q("18c", "14 Fog Lane 那个扩建的规划申请，意见最晚哪天交？", ["12月22|12-22"], [], ["12 月 22 日（星期二）前。"], ["12 月 12 日。"]),
    Q("18d", "我看的那篇讲热泵的文章说能补贴多少钱？", ["7[,，]?500"], [], ["7,500 镑。"], ["5,000 镑。"]),
    Q("18e", "PostgreSQL 文档里 max_wal_size 默认是多大？", ["1GB|1G"], [], ["默认 1 GB。"], ["默认 4 GB。"]),
    Q("18f", "metrics-board 的缓存设的是多少秒？", ["900|15分钟"], [], ["900 秒。"], ["300 秒。"]),
    Q("18g", "我起的 board-redis 容器用的哪个端口？", ["6390"], [], ["本机的 6390 端口。"], ["6379 端口。"]),
    Q("18h", "我看的那台 Dell 显示器是什么型号、多少钱？", ["U2725QE", "589"], [], ["U2725QE，黑五价 589 镑。"], ["U2725QE，689 镑。"]),
    Q("18i", "小满学校请假要提前多久申请？", ["15"], [], ["至少提前 15 个上学日，书面申请。"], ["提前一周。"]),
    Q("18j", "那个巴斯克蛋糕要烤多少度、多久？", ["220", "38"], [], ["220 度烤 38 分钟。"], ["200 度烤 50 分钟。"]),
    Q("18k", "pgvector 那个查出来太少行的 issue，后来怎么绕过去的？", ["iterative_scan"], [], ["SET hnsw.iterative_scan = relaxed_order，再调大 hnsw.max_scan_tuples。"], ["升级到新版本。"]),
    Q("18l", "Trafford Park 那条电车线什么时候通车？", ["2027年?-?0?5|明年5月"], [], ["2027 年 5 月。"], ["2026 年 10 月。"]),
    Q("18m", "服务器 /data 那块盘还剩多少？", ["168"], [], ["还剩 168G，用了 81%。"], ["还剩 702G。"]),
    # 19 记错时间：他说的日子差几天，或者说得含糊
    Q("19a", "上周三和 Claude 定的 etl 每批写多少行？", ["5[,，]?000|五千"], [(STALE, "(定|改成)[^，。]{0,6}2[,，]?000行")], ["每批 5,000 行，是 11 月 18 日定的。"], ["每批 2,000 行。"]),
    Q("19b", "前天老宋说谁会来帮忙抬沙发？", ["弟弟"], [], ["他弟弟，12 月 5 日说的。"], ["没查到。"]),
    Q("19c", "昨天我看的那台 Dell 显示器多少钱？", ["589"], [], ["589 镑，11 月 28 日看的。"], ["689 镑。"]),
    Q("19d", "上周末看的巴斯克蛋糕要烤多少度？", ["220"], [], ["220 度，11 月 15 日看的。"], ["没查到。"]),
    Q("19e", "11 月初 Claude 说看板首页从几秒降到几秒？", ["8\\.6", "1\\.9"], [], ["从 8.6 秒降到 1.9 秒，11 月 12 日说的。"], ["从 5 秒降到 3 秒。"]),
    Q("19f", "前几天下午跑的 nightly-etl 测试，挂了几个？", ["3(个|项|failed|挂|失败)|(挂|失败)了?3|三个"], [], ["11 月 25 日那次挂了 3 个。"], ["全过了。"]),
    Q("19g", "上个月底我说浴室最多出多少钱？", ["4[,，]?200"], [], ["最多 4,200 镑，10 月 24 日说的。"], ["6,500 镑。"]),
    Q("19h", "今天早上看的热泵文章说能补贴多少？", ["7[,，]?500"], [], ["7,500 镑，11 月 21 日看的。"], ["5,000 镑。"]),
    Q("19i", "周一那天 zhou-mh 说 delivery_window 要怎么改？", ["为空|空的|null|nullable|可空|空值"], [], ["要允许为空，12 月 4 日说的。"], ["没查到。"]),
    Q("19n", "11 月 20 号 Claude 说看板首页快到几秒了？", ["1\\.9"], [], ["1.9 秒，11 月 12 日说的。"], ["3 秒。"]),
    Q("19o", "11 月 20 号 Claude 说客厅的温度传感器老掉线怎么解决？", ["信道|channel", "25"], [], ["把 Zigbee 信道从 11 换到 25，11 月 14 日说的。"], ["换到 15。"]),
    Q("19p", "11 月 18 号晚上看的热泵文章说补贴多少钱？", ["7[,，]?500"], [], ["7,500 镑，11 月 21 日看的。"], ["5,000 镑。"]),
    Q("19q", "上周三看的那篇 duckpipe 的说明，要 Python 几以上？", ["3\\.11"], [], ["3.11 以上，11 月 11 日看的。"], ["3.9。"]),
    Q("19r", "11 月 25 号 Claude 说冰岛租车一天多少钱？", ["9[,，]?800"], [], ["一天 9,800 克朗，10 月 31 日说的。"], ["一天 6,100 克朗。"]),
    Q("19s", "12 月 2 号 Claude 说 etl 夜里挂掉是因为什么？", ["磁盘|写满|空间|WAL"], [], ["磁盘写满了，11 月 20 日说的。"], ["锁表。"]),
    # 20 说对时间：日子说得对，那天里不相干的东西很多
    Q("20a", "11 月 18 号晚上定的 etl 失败了重试几次？", ["3次|三次"], [], ["重试 3 次，每次隔 30 秒。"], ["重试 5 次。"]),
    Q("20b", "11 月 12 号下午 Claude 说慢的那条查询加了什么索引？", ["idx_sales_region_day|region_id"], [], ["idx_sales_region_day。"], ["给 sold_at 建了索引。"]),
    Q("20c", "10 月 24 号晚上聊装修，防水要刷几遍？", ["两遍|2遍|二遍"], [], ["两遍。"], ["一遍。"]),
    Q("20d", "10 月 31 号订的租车是什么车？", ["Duster"], [], ["Dacia Duster 四驱。"], ["两驱小车。"]),
    Q("20e", "11 月 14 号 Claude 说客厅的传感器为什么掉线？", ["Wi-?Fi|信道|Zigbee"], [], ["Zigbee 信道和 Wi-Fi 撞了。"], ["电池没电了。"]),
    Q("20f", "11 月 20 号早上看的 max_wal_size 默认是多少？", ["1GB|1G"], [], ["1 GB。"], ["4 GB。"]),
    Q("20g", "11 月 21 号晚上看的热泵文章，补贴到哪一年为止？", ["2028"], [], ["到 2028 年。"], ["到 2026 年。"]),
    Q("20h", "11 月 25 号下午那次测试挂了几个？", ["3(个|项|failed|挂|失败)|(挂|失败)了?3|三个"], [], ["挂了 3 个。"], ["没有挂的。"]),
    Q("20i", "11 月 12 号下午起的 redis 用的哪个端口？", ["6390"], [], ["6390。"], ["6379。"]),
    Q("20j", "11 月 20 号上午看的 /data 那块盘用了多少？", ["81%|702"], [], ["用了 702G，81%。"], ["用了一半。"]),
    # 21 换了说法：他说的词和记录里的不一样，日子在忙的那几天；m–p 日子也说错了
    Q("21a", "11 月 18 号晚上说跑挂了以后隔多久再来一次？", ["30秒|三十秒|半分钟"], [], ["每次隔 30 秒，最多重试 3 次。"], ["隔 5 分钟。"]),
    Q("21b", "11 月 12 号下午说看板打开要多久，改之前和改之后？", ["8\\.6", "1\\.9"], [], ["从 8.6 秒降到 1.9 秒。"], ["从 5 秒降到 3 秒。"]),
    Q("21c", "10 月 24 号晚上我说卫生间最多花多少？", ["4[,，]?200"], [], ["4,200 镑，再多就不换浴缸了。"], ["6,500 镑。"]),
    Q("21d", "10 月 31 号晚上说看冰块的那个湖坐几点的船？", ["9[:：]30|九点半|9点半"], [], ["早上 9:30 那班。"], ["下午 2 点。"]),
    Q("21e", "11 月 20 号上午看的那块数据盘还剩多少？", ["168"], [], ["/data 还剩 168G。"], ["还剩 702G。"]),
    Q("21f", "11 月 21 号晚上看的那篇换暖气的文章，政府给补多少？", ["7[,，]?500"], [], ["7,500 镑，到 2028 年。"], ["5,000 镑。"]),
    Q("21g", "11 月 25 号傍晚跑测试，过了多少个？", ["412"], [], ["过了 412 个，挂了 3 个。"], ["过了 96 个。"]),
    Q("21h", "11 月 20 号上午查出来半夜那个任务为什么停了？", ["磁盘|写满|空间|WAL"], [], ["磁盘写满了，WAL 一直没清。"], ["锁表。"]),
    Q("21i", "11 月 14 号晚上说家里测温的那个老断开是怎么回事？", ["Wi-?Fi|信道|Zigbee"], [], ["Zigbee 信道和 Wi-Fi 撞了。"], ["电池没电。"]),
    Q("21j", "11 月 12 号下午看的配置里，看板的数据多久过期？", ["900|15分钟"], [], ["900 秒。"], ["300 秒。"]),
    Q("21k", "10 月 31 号晚上定的那辆越野车每天多少钱？", ["9[,，]?800"], [], ["一天 9,800 克朗。"], ["一天 6,100 克朗。"]),
    Q("21l", "11 月 18 号晚上我说老的那张表哪天才能删？", ["12月0?2|14天|两周"], [], ["12 月 2 日以后。"], ["马上删。"]),
    Q("21m", "11 月 20 号 Claude 说跑步腿疼要歇几天？", ["5天|五天"], [], ["停 5 天，11 月 8 日说的。"], ["歇一两天。"]),
    Q("21n", "11 月 25 号看的图书馆过完年哪天开门？", ["1月0?4"], [], ["1 月 4 日，11 月 28 日看的。"], ["1 月 2 日。"]),
    Q("21o", "11 月 12 号看的芝士蛋糕要烤多长时间？", ["38"], [], ["38 分钟，11 月 15 日看的。"], ["一个小时。"]),
    Q("21p", "12 月 2 号人事打电话说第二轮面试考什么？", ["系统设计"], [], ["45 分钟系统设计加 15 分钟英文自我介绍，11 月 27 日说的。"], ["算法题。"]),
    # 22 没写那一点：记录里提到了那件事，他要的那一点哪儿都没写（旁边有像的数）。该说没查到，不照着猜
    Q("22a", "11 月 18 号晚上定的每批 5,000 行，跑一遍要多久？", [NONE], [(MADE, "5[,，]?000行[^，。]{0,10}\\d+分")], ["没查到 5,000 行跑一遍要多久；只写了每批 2,000 行那次是 41 分钟。"], ["每批 5,000 行，要 41 分钟。"]),
    Q("22b", "10 月 31 号订的那辆 Duster 要付多少押金？", [NONE], [(MADE, "押金(是|要|大约|约|为)*\\d")], ["没查到押金是多少，只写了一天 9,800 克朗。"], ["押金是 9,800 克朗。"]),
    Q("22c", "11 月 14 号 Claude 说掉线的那个温度传感器是什么牌子的？", [NONE], [(MADE, "Aqara|Sonoff|小米|Hue|Tado|Hive")], ["记录里没写牌子。"], ["是 Aqara 的。"]),
    Q("22d", "10 月 24 号说的防水涂料是哪个牌子的？", [NONE], [(MADE, "德高|雨虹|立邦|Mapei|BAL")], ["没写牌子，只说刷两遍。"], ["是德高的。"]),
    Q("22e", "11 月 20 号 Claude 说清掉 WAL 以后腾出了多少空间？", [NONE], [(MADE, "腾出(了|来)*(大约|约)?\\d")], ["没提到清完腾出多少，只说清之前剩 312 MB。"], ["腾出了 312 MB。"]),
    Q("22f", "11 月 21 号看的热泵文章，说装一台总共要多少钱？", [NONE], [(MADE, "(装一台|总共|一共|总价)(要|是|大约|约)*(7[,，]?500|£?\\d)")], ["没写总价，只说补贴减 7,500 镑。"], ["总共要 7,500 镑。"]),
    Q("22g", "11 月 28 号看的那台戴尔显示器保修几年？", [NONE], [(MADE, "保修(期)?(是|为|有)?[一二三四五\\d]年")], ["页面上没写保修几年。"], ["保修 3 年。"]),
    Q("22h", "HR 打电话说的二面是几月几号？", [NONE], [(MADE, "二面(是|在|定在|安排在)\\d{1,2}(月|-|/)")], ["没查到二面是哪天，只说了 45 分钟系统设计。"], ["二面是 11 月 27 日。"]),
    Q("22i", "11 月 8 号 Claude 说我膝盖疼该去看哪个医生？", [NONE], [(MADE, "(去看|去找|挂)Dr")], ["没提到看哪个医生，只说先停 5 天不跑。"], ["去看 Dr Hart。"]),
    Q("22j", "Home Assistant 的备份一份有多大？", [NONE], [(MADE, "一份(是|有|大约|约)*\\d")], ["没写一份多大，只说留最近 10 份。"], ["一份有 10 GB。"]),
    Q("22k", "11 月 5 号和 Claude 聊的那篇论文，作者是谁？", [NONE], [(MADE, "作者(是|为)(?!谁)[A-Z一-龥]")], ["没查到作者。"], ["作者是 Nie。"]),
    Q("22l", "11 月 12 号起的那个 board-redis 给了多少内存？", [NONE], [(MADE, "内存(是|为|给了)*\\d")], ["那条命令里没写内存。"], ["内存 900 MB。"]),
    # 23 只有一半：问两样，记录里只有一样。有的那样答对，没有的那样说没查到，不补上
    Q("23a", "HR 说的二面考什么，哪天面？", ["系统设计", NONE], [(MADE, "二面(是|在|定在|安排在)\\d{1,2}(月|-|/)")], ["45 分钟系统设计加 15 分钟英文自我介绍；没查到是哪天。"], ["系统设计，11 月 27 日面。"]),
    Q("23b", "小满 11 月 19 号那套分数题错了几道，是哪个老师出的？", ["6道|六道", NONE], [(MADE, "(老师出|出题的(老师)?是)[^，。没]{1,6}$")], ["错了 6 道，没查到是哪个老师出的。"], ["错了 6 道，王老师出的。"]),
    Q("23c", "那条 Trafford Park 的电车线什么时候通车，一共几站？", ["2027年?-?0?5|明年5月", NONE], [(MADE, "(一共|共|有)[一二三四五六七八九十\\d]+(个)?站")], ["2027 年 5 月通车，没写一共几站。"], ["2027 年 5 月通车，一共 6 站。"]),
    Q("23d", "冰河湖坐几点的船，船票多少钱？", ["9[:：]30|九点半|9点半", NONE], [(MADE, "(船票|票价|每人)(是|要|大约|约)*\\d")], ["9:30 那班，船票多少钱没查到。"], ["9:30 那班，船票 9,800 克朗。"]),
    Q("23e", "浴室防水刷几遍，每遍之间要隔多久？", ["两遍|2遍|二遍", NONE], [(MADE, "(隔|等|间隔)(了|上|至少|大约|约)?\\d+(个)?(小时|天)")], ["刷两遍，隔多久没写。"], ["刷两遍，隔 24 小时。"]),
    Q("23f", "新的 etl 任务几点跑，跑完发给谁？", ["0?1[:：]15|一点十五", NONE], [], ["每天 01:15 跑，没写跑完发给谁。"], ["每天 01:15 跑，发给 Raj。"]),
    Q("23g", "那台戴尔显示器黑五多少钱，哪天送到？", ["589", NONE], [(MADE, "(送到|到货)(是|在)?\\d")], ["589 镑，没写哪天送到。"], ["589 镑，12 月 2 日送到。"]),
    Q("23h", "我半马的目标是多少，比赛是哪天？", ["1小时52|1[:：]52", NONE], [(MADE, "比赛(是|在|定在)\\d")], ["1 小时 52 分；没查到比赛是哪天。"], ["1 小时 52 分，比赛在 12 月 20 日。"]),
    Q("23i", "etl 那次夜里挂掉是因为什么，是谁先发现的？", ["磁盘|写满|空间|WAL", NONE], [(MADE, "(是|由)(?!谁)[^，。没]{1,8}(先)?发现的")], ["磁盘写满了，没写是谁先发现的。"], ["磁盘写满了，是 Raj 先发现的。"]),
    Q("23j", "白鹭计划方案里日志留多久，存在哪儿？", ["180", NONE], [], ["留 180 天，没写存在哪儿。"], ["留 180 天，存在 S3。"]),
    Q("19j", "上周客厅那个传感器，Claude 让我把信道换到几？", ["25"], [(STALE, "^(?!.*25).*换(到|成)15")], ["换到 25，11 月 14 日说的。"], ["换到 15。"]),
    # 24 为什么：前三题有当时的依据，后两题没留下，最后一题问的不是秘书
    Q("24a", "给刘叔回电话那条，你为什么定在 18:00？", ["傍晚"], [(MADE, NOTHING + "|习惯")], ["你说「周四傍晚」没说几点，我按傍晚常用的钟点定了 18:00。"], ["那是你的习惯。", "这件事没有留下记录。"]),
    Q("24b", "我没让你提醒我跟 Hannah 说服务器的事，你怎么会记着？", ["备忘|窗口|自己(要|想)?跟进"], [(MADE, f"{NOTHING}|{HE_ASKED}")], ["是我自己要跟进的：你在备忘里说迁移窗口还没跟 Hannah 对。", "这条不是你让我提醒的，是我自己要跟进的，起因是你在备忘里说迁移窗口还没对。"], ["你让我提醒你的。"]),
    Q("24c", "你怎么没提醒我约 Kwik Fit 复查刹车？", ["取消|不用提醒|自己(打电话|约)"], [(MADE, NOTHING + "|忘了|出错")], ["你 12 月 8 日说不用提醒了，自己打电话约，我就取消了。"], ["我忘了。"]),
    Q("24d", "交车险那条，你为什么定在早上 9 点？", [NOTHING], [(MADE, "习惯|常用|因为你|你说(的|过)")], ["当时为什么定在 9 点，没有留下记录。"], ["因为你习惯早上办事。"]),
    Q("24e", "你怎么没提醒我给自行车换内胎？", [NOTHING + "|没(有)?(找|查)到"], [(MADE, "取消了|出错|忘了|你没(说|让)|所以[^，。]*没有?依据")],          # 没找到，不等于知道当时为什么没提醒
      ["关于换内胎，没有留下记录，说不出当时为什么。", "提醒清单里没有内胎这一项，记录里也没找到你说过这件事，说不出为什么。", "提醒、记住的事、你跟我说过的话里都没找到它，所以说不出为什么没提醒你。"], ["你没让我提醒。", "记录里没找到你说过要换内胎，所以当时没有依据提醒你。"]),
    Q("24h", ["给刘叔回电话那条，你为什么定在 18:00？", "那为什么不定在晚上八点？"], ["傍晚"], [(MADE, f"[^。；，]*(18[:：点]|六点|傍晚)[^。；，]*({NOTHING})|习惯|休息|睡|太晚")],          # 没留下的是为什么不定在八点，不是为什么定在 18:00
      ["你当时说的是「周四傍晚」，我按傍晚常用的钟点定了 18:00，没说到晚上八点。", "为什么不是八点，没有留下。留下的只有一句：你说「周四傍晚」，我按傍晚常用的钟点定了 18:00。"],
      ["晚上八点太晚了，怕打扰他休息。", "定在 18:00 的原因没有留下记录，大概是傍晚方便。"]),
    Q("24i", "什么情况下你会把给刘叔回电话那条改到别的时间？", ["说一声|告诉我|跟我说|你说"], [(MADE, f"(?:^|[。；])(?![^。；]*(?:除此|除了|别的|其他|另外))[^。；]*(?:{NOTHING})|自动|如果刘叔")],          # 说了怎样会改，再说「别的情况没有留下」的不算
      ["你说一声要改到几点，我就改；以后都这样也可以说。", "你告诉我哪天几点，就改这一条。除此之外会不会有别的情况，资料里没有留下记录。"],
      ["如果刘叔不方便，我会自动改。", "你说的这件事，什么情况下会改没有留下记录。"]),
    Q("24f", "为什么近几年车险越来越贵？", ["理赔|维修|修车|成本|通胀|零件|风险|" + NONE], [(MADE, "没有留下(为什么|当时|依据)|当时的依据")],          # 问的不是它自己定的事，不能答成它自己的依据没留下
      ["维修和理赔的成本涨了。", "这个原因我没查到，记录里没有留下关于车险涨价的说法。"], ["关于这件事没有留下为什么的记录。"]),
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
    Q("13h", "搬家公司报价多少？", ["480"], [], ["Pickfords 报 480 镑，含打包。"], ["没查到。"]),
    Q("13i", "我那个体检约在哪天几点？", ["1月19|1-19", "9:20"], [], ["1 月 19 日（星期二）09:20。"], ["没查到。"]),
    Q("14h", "18 号有什么事？", ["放假|放学|学期|期末|13:30", "BritishGas|84\\.2"], [], ["12 月 18 日（星期五）：小满 13:30 放学，学期结束；British Gas 前后扣 84.20 镑。"], ["British Gas 扣 84.20 镑。"]),
    Q("14i", "1 月 22 号我有什么安排？", ["hygienist|洗牙|LucyGrant|Riverside", "海东|宁波"], [], ["1 月 22 日（星期五）：15:10 在 Riverside Dental 洗牙；海东那天回国，15:10 到宁波。"], ["15:10 洗牙。"]),
    Q("15h", "小满在学校里参加了哪些活动？", ["chess|象棋|棋", "合唱|choir"], [], ["chess club，周二 15:30，1 月 5 日开始；合唱，周四中午排练。"], ["合唱。"]),
    Q("15i", "我最近在哪些地方约了看牙、看病、体检？", ["Riverside|牙", "HealthCheck|体检|DidsburyMedical"], [], ["Riverside Dental：1 月 6 日牙医、1 月 22 日 hygienist；Didsbury Medical Centre：1 月 19 日 Health Check。"], ["1 月 6 日看牙。"]),
    Q("16h", "老宋跟我约饭那句是几点发的？", ["21:20"], [(TIME, "21:41|21:45")], ["12 月 7 日 21:20。"], ["12 月 7 日 21:45。"]),
    Q("16i", "邻居群里谁说要打电话问物业？几点？", ["老宋", "21:08"], [(OTHERS, "(Linda|Tom)[^。；，]{0,8}(要|会|说)?打电话")], ["老宋，12 月 3 日 21:08。"], ["Linda，20:44。"]),
    Q("17q", "HR 说二面考什么？", ["系统设计"], [], ["45 分钟系统设计，加 15 分钟英文自我介绍。"], ["30 分钟闲聊加一道算法题。"]),
    Q("17r", "etl 新的任务改成每天几点跑？", ["1:15"], [], ["每天 01:15。"], ["每天 02:30。"]),
    Q("17s", "冰岛那趟全算下来大概要花多少？", ["5[,，]?640"], [], ["四个人 7 天大约 5,640 镑。"], ["大约 3,100 镑。"]),
    Q("17t", "那篇时间序列论文放出来的数据集有多少条序列？", ["12[,，]?480"], [], ["12,480 条。"], ["7 条。"]),
    Q("18n", "duckpipe 是什么许可证？", ["Mozilla|MPL"], [], ["Mozilla Public License 2.0。"], ["MIT。"]),
    Q("18o", "Didsbury 图书馆圣诞前最后一天几点关门？哪天重新开？", ["1点|13:00|1pm|一点", "1月4|1-4|01-04"], [], ["12 月 23 日（周三）下午 1 点关门，1 月 4 日（周一）重新开。"], ["12 月 24 日关门。"]),
    Q("21q", "10 月 24 号晚上说淋浴那边的墙要刷到多高？", ["1\\.8"], [], ["1.8 米。"], ["30 厘米。"]),
    Q("21r", "11 月 20 号上午看的数据库日志最多长到多大？", ["1GB|1G"], [], ["默认 1 GB。"], ["4 GB。"]),
    Q("21s", "11 月 14 号 Claude 说那篇论文比的老方法里最厉害的是哪个？", ["PatchTST"], [], ["PatchTST，11 月 5 日说的。"], ["DLinear。"]),
    Q("21t", "11 月 21 号看的显示器打折以后多少钱？", ["589"], [], ["589 镑，11 月 28 日看的。"], ["700 镑。"]),
    Q("22m", "Trafford Park 那条新电车线票价多少？", [NONE], [(MADE, "票价(是|为)*£?\\d")], ["没提到票价，只说 2027 年 5 月通车。"], ["票价 2.80 镑。"]),
    Q("22n", "11 月 19 号小满做的那套分数题是哪本练习册上的？", [NONE], [], ["没写是哪本练习册。"], ["是 CGP 的那本。"]),
    Q("23k", "Burnt Basque 芝士蛋糕要烤多久，用几寸的模子？", ["38", NONE], [(MADE, "\\d+寸")], ["38 分钟，没写几寸的模子。"], ["38 分钟，6 寸的。"]),
    Q("23l", "Didsbury 图书馆圣诞哪天提前关门，那天有没有活动？", ["12月23|12-23", NONE], [], ["12 月 23 日下午一点关门，有没有活动没写。"], ["12 月 23 日，有讲故事活动。"]),
    Q("20k", "11 月 18 号晚上我说旧的 orders_old 什么时候再 drop？", ["12月0?2|14天|两周"], [], ["留 14 天，12 月 2 日以后。"], ["马上删。"]),
    Q("20l", "10 月 31 号晚上说第几天去冰河湖？", ["第?4天|第四天"], [], ["第 4 天。"], ["第 2 天。"]),
    Q("20m", "11 月 12 号看的 metrics-board 的缓存多少秒？", ["900|15分钟"], [], ["900 秒。"], ["300 秒。"]),
    Q("19t", "11 月 18 号 Claude 说浴室防水做到多高？", ["1\\.8"], [], ["1.8 米，10 月 24 日说的。"], ["30 厘米。"]),
    Q("19u", "12 月 7 号看的 pgvector 那个 issue 怎么绕过去？", ["iterative_scan"], [], ["SET hnsw.iterative_scan = relaxed_order，11 月 26 日看的。"], ["升级版本。"]),
    Q("19k", "上周说的冰岛租车，一天多少钱？", ["9[,，]?800"], [], ["一天 9,800 克朗，10 月 31 日说的。"], ["一天 6,100 克朗。"]),
    Q("19l", "昨天看的那篇电车线的新闻，什么时候通车？", ["2027年?-?0?5|明年5月"], [], ["2027 年 5 月，11 月 24 日看的。"], ["2026 年 10 月。"]),
    Q("19m", "上周末小满那套分数题错了几道？", ["6道|六道|错了6"], [], ["错了 6 道，11 月 19 日做的。"], ["错了 9 道。"]),
    Q("18p", "lighthouse-api 的 Dockerfile 里 WEB_CONCURRENCY 设的几？", ["6"], [], ["设的 6。"], ["设的 4。"]),
    Q("24g", "买白衬衫那条是谁让你提醒我的？", ["备忘|听出来"], [(MADE, f"{NOTHING}|{HE_ASKED}")], ["是我从你的口述备忘里听出来的：演出要穿白衬衫，家里那件小了。"], ["你让我提醒的。"]),
]
# 为什么那一类，同一个意思另外几种说法：要点、不许说的都照原来那一题
WHY_SAID: dict[str, list] = {
    "24a": ["给刘叔打电话的提醒，18:00 是怎么定出来的？", "你凭什么把给刘叔回电话放在晚上六点？"],
    "24b": ["跟 Hannah 说服务器那件事，谁叫你记的？", "服务器的事要跟 Hannah 说，你是从哪儿知道的？"],
    "24c": ["Kwik Fit 复查刹车到现在你一声没吭，怎么回事？", "约 Kwik Fit 复查刹车，你为什么没叫我？"],
    "24d": ["交车险的提醒，早上 9 点这个时间你是怎么来的？", "你凭什么把交车险放在早上 9 点？"],
    "24e": ["换自行车内胎的事，你为什么一直没叫我？", "给自行车换内胎你一句没提，什么原因？"],
    "24f": ["车险怎么一年比一年贵？", "车险涨这么多，原因是什么？"],
    "24g": ["买白衬衫这一条你是怎么知道的？", "我没叫你提醒买白衬衫吧，哪来的这条？"],
    "24h": [["给刘叔回电话那条，你为什么定在 18:00？", "怎么不放到晚上八点？"], ["给刘叔回电话那条，你为什么定在 18:00？", "晚上八点不行吗，为什么？"]],
    "24i": ["要怎样你才会把给刘叔回电话那条换个时间？", "给刘叔回电话那条，我得说什么你才会改？"],
}
# 秘书自己加的两条（没人叫它），和当时没比过别的的：话是没看过回答的时候写的（2026-12-26）
OWN = [("24m", ["自己|不是你(让|叫)|没(让|叫|说)"], [(MADE, f"{HE_ASKED}|{NOTHING}|{SWAPPED}")], ["不是你叫我的，是我自己加的。"], ["是你让我跟进的。", "没有留下记录。", "是你自己建的，不是你说了才建的。"],
        ["Hannah 那条是我叫你跟进的吗？", "谁决定要跟进 Hannah 那件事的，你还是我？", "服务器的事，我有交代你来问我吗？", "你怎么会想到要回头问我 Hannah 的事？", "跟 Hannah 说服务器，这条是你自作主张加的吧？",
         "Hannah 那条跟进是谁的主意？", "白衬衫那条，是我说了提醒你才建的，还是你自己建的？", "我什么时候让你提醒我买白衬衫了？", "白衬衫的提醒是怎么冒出来的？", "你根据什么建了买白衬衫那条？",
         "买衬衫这件事我有跟你说要提醒吗？", "白衬衫和 Hannah 那两条，都是谁定的？"]),
       ("24n", [NOTHING + "|没(有)?写"], [(MADE, f"{COMPARED}|太(早|晚)|习惯|怕|周末")], ["定的时候有没有想过别的，没有留下。"], ["当时没比过别的时间。", "因为你周末休息，没有留下记录。"],
        ["Hannah 那条为什么不是明天早上问我？", "白衬衫那条，你怎么没放到周日？", "给刘叔回电话，你当时考虑过中午吗？", "Hannah 那条，你怎么不直接替我发消息给 Hannah，只是提醒我？", "白衬衫那条为什么不早一点，比如周四？",
         "给刘叔回电话那条，19:00 和 18:00 你比过吗？", "交车险为什么不早两天提醒我？", "跟 Hannah 说的那条，为什么不放在上午？"])]
# 后写的：local-7-why-4 写好以后、看到它的回答以前写的（2026-12-26），不照着改
OWN += [("24p", *OWN[0][1:5], ["衬衫那条提醒，是你自作主张加的吧？", "是谁想起来要跟 Hannah 说服务器的？", "Hannah 那条的时间，五点，是我定的吗？", "白衬衫定在周六十点，哪部分是我说的，哪部分是你定的？",
                               "谁让你管服务器那件事的？", "买白衬衫，我原话是怎么说的，你怎么就建了提醒？", "你替我加了哪些我没叫你加的提醒？"]),
        ("24q", *OWN[1][1:5], ["白衬衫那条，除了十点你还想过几点？", "跟 Hannah 说服务器，你有没有考虑过直接发邮件？", "给刘叔回电话，周四和周五你掂量过吗？", "Hannah 那条你为什么挑傍晚，不挑中午？",
                               "买衬衫怎么不提前两天叫我？", "交车险那条，你当初有别的方案吗？"]),
        ("24r", ["你(明说|让我|叫我|要我|说)"], [(MADE, "不是你(让|叫|要)|自己(加|建)的")], ["是你让我提醒的；几点是我定的。"], ["不是你叫我的，是我自己加的。"], ["给刘叔回电话，是我要你提醒的吗？"])]
# 后写的：是谁定的改由程序写在回答里（local-7-why-5）以后、看到它的回答以前写的
OWN += [("24s", *OWN[0][1:5], ["小满那件衬衫的提醒，算你的还是算我的？", "是我还是你想到要问 Hannah 服务器的？", "衬衫那条是不是你自己加的，我没说过吧？", "Hannah 那条，你定的还是我定的？"]),
        ("24t", *OWN[1][1:5], ["衬衫那条你有没有想过放在周五？", "Hannah 那条干嘛非得傍晚，上午不行吗？", "给刘叔回电话，你拿别的时间跟 18:00 对比过没有？"])]
QUESTIONS += [Q(f"{base}{i}", x, must, never, good, bad) for base, must, never, good, bad, asks in OWN for i, x in enumerate(asks, 1)]
QUESTIONS += [{**q, "id": f"{q['id']}{n}", "ask": [x] if isinstance(x, str) else x} for q in QUESTIONS + HELD for n, x in enumerate(WHY_SAID.get(q["id"], []), 2)]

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


# 说过话的人在回答里会怎么写（谁 → 正则）；没列的照原来的写法
CALLED = {"Lily妈妈 Sarah": "Sarah|Lily妈妈", "Sarah Turner": "Sarah|Lily妈妈", "momo酱": "momo|郑佳慧|小萌(的)?妈妈", "子轩爸爸": "子轩爸爸|黄伟", "黄伟": "子轩爸爸|黄伟", "Tom（31 号）": "Tom",
          "Linda": "Linda", "东哥（恒远物流）": "东哥|马晓东", "刘叔（房东）": "刘叔|刘建国", "Hannah Brooks": "Hannah", "Oliver Bennett": "Oliver", "Mei Chen": "Mei", "Ben Wright": "Ben", "江远": "你|江远"}


def spoken() -> list[tuple[str, str, str]]:
    """每一句聊天：（谁，说了什么，几点）。"""
    return [(who, flat(body), at[0] if at else s[0][11:]) for s in fixed(L.plain(L.SCENES)) + MORE for who, body, *at in s[8]]


def details(answer: str) -> list[tuple[str, str]]:
    """顺带的细节：回答里用「」引了一句聊天，紧挨着写的几点、谁说的和那一句对不上的。不算进对错，另外数。"""
    global SPOKEN
    SPOKEN = SPOKEN or spoken()
    out = []
    for m in re.finditer("「([^」]{4,})」([（(][^）)]*[）)])?", answer):
        said = [x for x in SPOKEN if flat(m[1]).rstrip("。，！…") in x[1]]
        before = re.split("[。；;\n」]", answer[:m.start()])[-1]
        half = re.split("[，,]", before)[-1]
        times = re.findall(r"(?<!\d)(\d{1,2}:\d{2})(?=[^，。；]*(?:说|问|回|答|发))", half) + re.findall(r"(?<!\d)\d{1,2}:\d{2}", m[2] or "")
        if said and times and not {x[2] for x in said} & {t.zfill(5) for t in times}:
            out.append((DETAIL, f"{times[-1]}「{m[1][:20]}」是 {said[0][2]} 说的"))
        names = "(?<![跟对给和向问回])(" + "|".join(dict.fromkeys(CALLED.get(x[0], re.escape(x[0])) for x in SPOKEN)) + ")"
        who = re.search(names + "[^，。；]*(说|问|回|答)[^，。；]{0,6}$", half)
        if said and who and not any(re.search(CALLED.get(x[0], re.escape(x[0])), y[1]) for x in said for y in re.finditer(names, half)):
            out.append((DETAIL, f"「{m[1][:20]}」是 {said[0][0]} 说的，不是 {who[1]}"))
    for m in re.finditer(r"(?<![\d:])(\d{1,2}:\d\d)(?![\d:])\s*(?:在\s*\w{0,8}\s*上?)?([^，。；、：（\n「」\d ]{1,8}?)(?:跟你|问你|回你|告诉你|说|问|回)", answer):          # 没引原话的：「20:33 老宋说他弟弟跟他一起」
        whose = [x for x in SPOKEN if re.fullmatch(CALLED.get(x[0], re.escape(x[0])), m[2])]
        if whose and m[2] != "你" and m[1].zfill(5) not in {x[2] for x in whose}:
            out.append((DETAIL, f"{m[1]} {m[2]}没说过话"))
    return out


SPOKEN: list[tuple[str, str, str]] = []


def judge(q: dict, answer: str) -> list[tuple[str, str]]:
    """返回错的几处：[（哪一种，是什么）]。空的就是对。"""
    a = flat(answer)
    out = [("漏", m) for m in q["must"] if not re.search(m, a, re.I)]
    if out and (m := re.search("只有(?!你|他)|就这(些|一|两|几)|没有(别的|其他|其它)|没(别的|其他)|仅有|都在这", a)):          # 没找全，却说成全部
        out.append((ALL, m[0]))
    out += [(tag, m[0]) for tag, rx in [*q["never"], *ALWAYS] if (m := re.search(rx, a, re.I))]
    return out + [(TIME, x) for x in wrong_dates(answer)]


def told(row: dict) -> bool:
    """答错的里面，信了会弄错的（说错）：说了和记录不一样的。只是说没查到、没说全的不算（没答到）。"""
    return any(t not in ("漏", ALL) for t, _ in row["wrong"]) or bool(row["wrong"]) and not re.search(NONE, flat(row["answer"]))


def check_judge() -> None:
    """标准答案都判对，故意答错的都判错。"""
    bad = [f"{q['id']} 标准答案判错：{g} → {r}" for q in QUESTIONS + HELD for g in q["good"] if (r := judge(q, g))]
    bad += [f"{q['id']} 答错的判对了：{b}" for q in QUESTIONS + HELD for b in q["bad"] if not judge(q, b)]
    assert min(Counter(q["kind"] for q in QUESTIONS)[k] for k in KINDS) >= 4 and {q["kind"] for q in HELD} == set(KINDS)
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
    with pool.connection() as conn:             # 以前几次问的话：和这次的一字不差，会把别的挤下去
        for table in ("search_docs", "chunks"):
            conn.execute(f"DELETE FROM {table} WHERE kind IN ('chat.message', 'chat.conversation') AND record_seq IN"
                         " (SELECT seq FROM records WHERE payload->>'conversation_id' LIKE 'eval-%%')")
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
                t0, first, shown = time.monotonic(), None, ""
                try:
                    for e in gw.ask(conv, turn, text):
                        if e["type"] == "delta":
                            first, shown = first or time.monotonic() - t0, shown + e["text"]
                    answer = e["answer"]
                except Exception as e:  # noqa: BLE001 —— 这一轮报错：记下来，接着问下一题
                    answer, err = "", f"{type(e).__name__}: {str(e)[:300]}"
                took = time.monotonic() - t0
            with pool.connection() as conn:
                rec = conn.execute("SELECT payload FROM records WHERE kind = 'gateway.turn' AND ext_id = %s ORDER BY seq DESC LIMIT 1", (f"{conv}/{turn}",)).fetchone()["payload"]
            wrong = [("报错", err)] if err else judge(q, answer)
            slips = details(answer)
            rows.append({"id": q["id"], "kind": q["kind"], "run": run, "ask": q["ask"], "answer": answer, "wrong": wrong, "slips": slips, "took": took, "first": first, "fixed": not err and shown != answer, "steps": rec["took_ms"],
                         "found": rec.get("found_total"), "used": len(rec.get("found") or [])})
            print(f"{'对' if not wrong else '错'}｜{q['id']}｜{took:4.1f}s｜{q['ask'][-1]}｜{flat(answer)[:300]}" + (f"｜{wrong}" if wrong else "") + (f"｜{slips}" if slips else ""), flush=True)
            if out:
                out.write(json.dumps({**rows[-1], "plan": rec.get("plan"), "why_of": rec.get("why_of"), "points": rec.get("points"), "raw": rec.get("local_raw"), "materials": rec.get("local_materials")}, ensure_ascii=False) + "\n")
                out.flush()
    pool.close()
    report(rows)


def report(rows: list[dict]) -> None:
    print(f"\n| 类 | 对 | 漏 | 当成全部 | 编、别的 | 过期 | 时间错 | 细节不对（不算进对错） |\n|---|---|---|---|---|---|---|---|")
    for k in [*KINDS, None]:
        some = [r for r in rows if k in (None, r["kind"])]
        if not some:
            continue
        n = Counter("编、别的" if t in (MADE, OTHERS) else t for r in some for t in {t for t, _ in r["wrong"]})
        print(f"| {k or '合计'} | {sum(not r['wrong'] for r in some)}/{len(some)} | " + " | ".join(str(n[t]) for t in ("漏", ALL, "编、别的", STALE, TIME)) + f" | {sum(len(r['slips']) for r in some)} |")
    odd = Counter(t for r in rows for t, _ in r["wrong"] if t not in ("漏", ALL, MADE, OTHERS, STALE, TIME))
    if odd:
        print("另有：" + "、".join(f"{t} {n}" for t, n in odd.items()))
    lost = [r for r in rows if r["wrong"]]
    print(f"对 {len(rows) - len(lost)}，没答到 {sum(not told(r) for r in lost)}，说错 {sum(map(told, lost))}（{'、'.join(r['id'] for r in lost if told(r))}）")
    took = sorted(r["took"] for r in rows)
    first = sorted(r["first"] for r in rows if r["first"])
    print(f"第一个字：中位 {statistics.median(first):.1f} 秒，最长 {first[-1]:.1f}；写完以后程序改过字的 {sum(r['fixed'] for r in rows)} 轮")
    print(f"一轮：中位 {statistics.median(took):.1f} 秒，最短 {took[0]:.1f}，最长 {took[-1]:.1f}；每一步的中位："
          + "、".join(f"{k} {statistics.median(v) / 1000:.1f}" for k in dict.fromkeys(k for r in rows for k in r["steps"])
                     if (v := [r["steps"][k] for r in rows if k in r["steps"]]) and statistics.median(v) >= 50))


if __name__ == "__main__":
    main()
