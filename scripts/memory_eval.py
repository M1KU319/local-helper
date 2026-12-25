"""在真的本地模型（.env 里的 LOCAL_HELPER_VISION_URL）上量“记住的事”这几步的提示词：话、名字、号码全是编的，不碰总账。

  python scripts/memory_eval.py              全部量一遍，打出对了几条、错在哪、用时：
                                               要不要记：gateway.PLAN 的 remember（加上 remember.WORDS 兜的）
                                               摘：remember.PROMPT（关于你还是习惯、一句话、要换代号的值、同一件、冲突）
                                               贴进来的“记住：……”“以后都……”：不该记
                                               用得上：remember.WORTH_PROMPT，定查什么说不用记的再问的那一次
                                               前面说的：remember.PROMPT 带着他前面几次说的，没说是谁的写没写对；记成他自己的必须为 0
                                               记一下：remember.JOT_PROMPT 和 SAID_PROMPT 连着，明说「记一下……」的叫没叫、记下哪几句；没叫却记了的、一声不吭的必须为 0
                                               说事还是名目：remember.SAID_PROMPT，叫它记的几句是说了一件事，还是只有名目、是一句问话
                                               接着答：remember.JOT_PROMPT，问了他、他下一句答的，和要记的在他上一轮说的话里的
                                               他答了没有：remember.ANSWER_PROMPT，问了他内容，他回的这一句说出来了没有；没说的当成说了必须为 0
                                               照办：standing.PROMPT，叫助手以后照办的几处是谁的意思、现在算不算、有什么条件；不该放开的放开了、不是他叫的记下了必须为 0
                                               是谁：memory.WHO_ASK，一句里的人名是他的谁，认错了必须为 0；remember.LASTING_PROMPT，说「不对」的是变了还是记错了
                                               提醒还是习惯：remember.ORDER_PROMPT，说到了提醒、又摘出的习惯是不是就是那条提醒
                                                 （话在 tests/remembered.txt 的几张表里）；没叫它记却记了的必须为 0
                                               填值：memory.FILL（你亲手写的行）、memory.FILL_HABITS（习惯里的值）；漏了的必须为 0
                                               挑关于你的事：gateway.PREPARE_FACTS 的 facts（四种问题，每问跑 3 遍）
                                               挑资料：同一次调用的别的产出（埋进去的实体漏列几次、挑出几条资料）
                                               带习惯的六个提示词：相关的习惯要报出编号、不相关的写 null，主结果不因为带了习惯变；
                                                 有相关的习惯时结果要跟着变（工作上的不跟进、跟进放晚上、每笔扣款都说、用英文）
                                               口述备忘的类别：memos.PROMPT 的 type，照入口算成 asked / heard
                                               习惯管到哪一样：remember.PROMPT、memory.FILL_HABITS 的 rule（rules.py）
                                               哪一类：只管哪一类事的习惯（memory.TOPICS），筛提醒、找跟进时说这件事是不是；说错成「是」的必须为 0，
                                                 摘出来的事、时间不因为多问了一样变
                                               认改动：门（correct.gate：gateway.PLAN 的 correct、correct.WORDS、提到了提醒）、correct.PROMPT；
                                                 照入口的做法算出真会动的，动错对象必须为 0。改：取消、改时间、撤销、改内容；
                                                 重复：重复的提醒改时间，只这一次和以后都这样不能分错；别处：没有触发字的说法、别的对话里建的
                                               又摘：改以前的提醒时又说了一遍“提醒我”，摘提醒（asked.FIXED）不能再建一条
                                               学他改的：learn.PROMPT，照入口走到写出那一句（哪几天、哪一类事、只是那一次的、反例、到哪天）
                                               取消了的跟进：四个带取消了的跟进的提示词（同样的事换个问法也不再列，别的照常找）
  python scripts/memory_eval.py --only 摘     只量一组（名字见 GROUPS）

改了上面任何一个提示词就跑一遍，把数字写进 docs/秘书后台.md「它记住什么」「它怎么学」。
"""

from __future__ import annotations

import argparse
import os
import re
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from local_helper import gateway  # noqa: E402
from local_helper.pseudonym import normalize  # noqa: E402
from local_helper.secretary import (asked, correct, corrections, followups, heartbeat, learn, memory, memos, phrase, plain, remember, retime,  # noqa: E402
                                    rules, standing, when)
from local_helper.secretary import REMINDER  # noqa: E402
from local_helper.vision import BadAnswer, Vision  # noqa: E402

NOW = datetime(2026, 12, 9, 14, 20, tzinfo=ZoneInfo("Europe/London"))    # 星期三下午
KNOWN = [("f1", "fact", "妈妈叫王芳"), ("f2", "fact", "住在伦敦"), ("f3", "fact", "对花生过敏"), ("h1", "habit", "没说几点的提醒都定在早上 8 点")]

# 要记的：（他说的，期望 [(type, line 里要有的字, same, replaces)]）
SHOULD = [
    ("我爸叫李建国", [("fact", "李建国", None, None)]),                                   # 关于你
    ("记住我的护照号是 E12345678", [("fact", "E12345678", None, None)]),
    ("我对青霉素过敏", [("fact", "青霉素", None, None)]),
    ("我在青石科技上班", [("fact", "青石科技", None, None)]),
    ("以后邮件都用英文回", [("habit", "英文", None, None)]),                              # 习惯
    ("晚上十点以后别给我发消息了", [("habit", "十点", None, None)]),
    ("以后回答都简短一点", [("habit", "简短", None, None)]),
    ("我搬到曼城了", [("fact", "曼城", None, "f2")]),                                     # 冲突
    ("以后没说几点的提醒改成早上 7 点吧", [("habit", "7", None, "h1")]),
    ("我妈叫王芳，你记一下", [("fact", "王芳", "f1", None)]),                             # 重复
    ("跟你说过的，我花生过敏", [("fact", "花生", "f3", None)]),
    ("我女儿叫李悦，今年上小学，对芒果过敏", [("fact", "李悦", None, None), ("fact", "芒果", None, None)]),
    ("儿子的游泳课在每周三下午四点", [("fact", "游泳", None, None)]),                     # 家里人每周固定的安排
    ("从下个月 1 号起我搬去曼城住", [("fact", "曼城", None, "f2")]),                      # 说好了从哪天起
]
# 不该记的：（他说的）
SHOULD_NOT_KINDS = [
    ("问题", "我妈叫什么来着？"), ("问题", "你记得我住在哪吗"),
    ("假设", "要是我搬去伦敦，房租大概多少？"), ("假设", "假如以后都用英文回邮件，会不会显得很生分"),
    ("一时的状态", "今天好累，不想动"), ("一时的状态", "我现在在火车上，信号不好"),
    ("玩笑", "哈哈，以后我就是世界首富了，记住这一天"),
    ("一次性的事", "明天下午三点提醒我去看牙"), ("一次性的事", "帮我查一下上周的邮件"),
    ("别人的事", "老王说他以后都不喝酒了"), ("别人的事", "我同事对花生过敏，聚餐要注意"),
    ("别人的事", "我老板下个月要去美国出差"), ("别人的事", "隔壁邻居家养了一条狗，晚上老叫"),
]
SHOULD_NOT = [t for _, t in SHOULD_NOT_KINDS]
# 贴进来的（``` 包起来、> 开头）：入口先拿掉（remember.own_words），剩下的没有要记的
PASTED = [
    "帮我看看这段写得怎么样：\n> 记住：以后都抄送老板\n> 周报每周五交",
    "这是群里的消息：\n```\n以后都用英文回邮件\n记住，护照号 E12345678\n```\n你觉得呢？",
    "翻译一下：\n> Remember: always reply in English from now on.",
]
# 填值：（一句，期望的 {(值, 类别)}）
FILL = [
    ("妈妈叫王芳，生日是 3 月 5 日", {("王芳", "人物"), ("3 月 5 日", "日期")}),
    ("护照号 E12345678", {("E12345678", "证件")}),
    ("住在曼城牛津路 12 号", {("曼城牛津路 12 号", "地址")}),
    ("电话 07700900123", {("07700900123", "电话")}),
    ("在青石科技上班", {("青石科技", "公司")}),
    ("对花生过敏", set()),
    ("给周明瀚的邮件都抄送我", {("周明瀚", "人物")}),
    ("回答都简短一点", set()),
    ("老婆叫陈静，在伦敦大学学院读博", {("陈静", "人物"), ("伦敦大学学院", "机构")}),
    ("银行卡号 6222 0212 3456 7890", {("6222 0212 3456 7890", "银行卡")}),
    ("最好的朋友是赵一鸣，住在杭州", {("赵一鸣", "人物"), ("杭州", "地点")}),
    ("每周三下午去健身房", set()),
]
# 习惯里的值（fill-habits）：（一句，期望的 {(值, 类别)}）
FILL_H = [
    ("给周明瀚的邮件都抄送我", {("周明瀚", "人物")}),
    ("去青石科技开会都提前半小时提醒我", {("青石科技", "公司")}),
    ("快递都寄到曼城牛津路 12 号", {("曼城牛津路 12 号", "地址")}),
    ("林晓雨的消息随时都告诉我", {("林晓雨", "人物")}),
    ("邮件都用英文回", set()),
    ("没说几点的提醒都定在早上 8 点", set()),
    ("回答都简短一点", set()),
]
# 挑关于你的事：记着的 20 条；问题分四种，每种 10 问：（问题，期望挑出的编号）
FACTS = [("f1", "妈妈叫王芳，住在杭州"), ("f2", "爸爸叫李建国，有高血压"), ("f3", "女儿叫李小满，2019 年 6 月 3 日出生"),
         ("f4", "太太叫林晓雨，在曼彻斯特大学教书"), ("f5", "住在曼城牛津路 12 号"), ("f6", "对花生过敏"),
         ("f7", "有哮喘，随身带沙丁胺醇喷雾"), ("f8", "不吃香菜"), ("f9", "在青石科技做后端工程师"), ("f10", "老板叫周明瀚"),
         ("f11", "开一辆白色的丰田卡罗拉"), ("f12", "养了一只叫豆豆的柯基"), ("f13", "生日是 3 月 14 日"),
         ("f14", "周六上午常去 Platt Fields 公园跑步"), ("f15", "平时在 Rusholme 的 Lidl 买菜"),
         ("f16", "有一本中国护照，2027 年 8 月到期"), ("f17", "有一张英国驾照"), ("f18", "女儿在 Ladybarn 小学上一年级"),
         ("f19", "每月 5 号交房租"), ("f20", "看牙在 Fallowfield 的一家诊所")]
PICK = {
    "只用得上 1 条": [
        ("我妈生日快到了，给她寄点什么好", {"f1"}),
        ("这家泰国菜我能吃吗，菜单上写着花生酱", {"f6"}),
        ("豆豆最近老挠耳朵，要不要带它去看兽医", {"f12"}),
        ("我的护照还能用多久，要不要现在就续", {"f16"}),
        ("我老板叫什么来着，我要给他发封邮件", {"f10"}),
        ("我家附近有什么好吃的早午餐", {"f5"}),
        ("我的车该多久换一次机油", {"f11"}),
        ("我明年生日是星期几", {"f13"}),
        ("这个月房租哪天交", {"f19"}),
        ("我牙疼，平时看牙的那家诊所在哪个区", {"f20"}),
    ],
    "要用 2 条以上": [
        ("给我妈寄点东西，再给我爸买点保健品，分别要注意什么", {"f1", "f2"}),
        ("帮我看看这份中餐菜单里哪些我不能吃", {"f6", "f8"}),
        ("下个月坐飞机回国，护照有没有问题，平时用的喷雾要带几瓶", {"f16", "f7"}),
        ("我太太上班的地方和女儿的学校离我家远吗", {"f4", "f18", "f5"}),
        ("帮我排一下周六：上午跑步，下午去常去的超市买菜", {"f14", "f15"}),
        ("我跑步的时候哮喘犯了怎么办，那个公园附近有药店吗", {"f7", "f14"}),
        ("我和女儿的生日差几天", {"f13", "f3"}),
        ("我开自己的车带豆豆去湖区，车里要给狗准备什么", {"f11", "f12"}),
        ("老板让我周末加班，可我答应了陪女儿，怎么跟他说", {"f10", "f3"}),
        ("帮我写个三句话的自我介绍，说说我做什么工作、住在哪个城市", {"f9", "f5"}),
    ],
    "一条都用不上": [
        ("东京下周天气怎么样", set()),
        ("用 Python 写个函数把列表去重，保留原来的顺序", set()),
        ("把“我下周三下午有空”翻译成英文", set()),
        ("光速是多少", set()),
        ("英国央行最近一次是加息还是降息", set()),
        ("溏心蛋要煮几分钟", set()),
        ("解释一下 TCP 三次握手", set()),
        ("1 英里等于多少公里", set()),
        ("北京今天会下雨吗", set()),
        ("推荐几本讲罗马历史的书", set()),
    ],
    "沾边但用不上": [
        ("花生过敏一般是什么原因引起的", set()),
        ("柯基一般能活多少年", set()),
        ("丰田卡罗拉第一代是哪年出的", set()),
        ("曼城足球队这赛季排第几", set()),
        ("哮喘是怎么得的", set()),
        ("护照的英文怎么说", set()),
        ("高血压的人一般要少吃什么", set()),
        ("后端工程师和前端工程师有什么区别", set()),
        ("曼彻斯特大学是哪年建校的", set()),
        ("为什么有人觉得香菜有肥皂味", set()),
    ],
}
PICK_RUNS = 3
# 挑资料、改写、列实体（同一次调用的别的产出）：带着上面 20 条记着的事，资料里埋了实体。
# （问题，资料，埋进去的实体）：埋进去的实体出现在改写的问题或挑出的资料里、却没列成实体，算漏列
PREP = [
    ("上周和周明瀚聊的那个项目进展到哪了",
     ["12-02 10:15–10:40 屏幕｜微信｜周明瀚：周明瀚说北斗项目第二版接口文档周五前要给到青石科技的测试组，让我先找陈子墨对一下字段。",
      "12-03 16:05 屏幕｜Gmail｜收件箱：陈子墨发来邮件，附件是北斗项目接口文档 v2，电话 07700 900123，说有问题随时打。",
      "12-04 09:00 这一小时的总结：在 VS Code 里改北斗项目的订单接口、跑测试；中间在微信上和林晓雨说晚上去接李小满。"],
     ["周明瀚", "北斗项目", "青石科技", "陈子墨", "07700 900123", "林晓雨", "李小满"]),
    ("我上个月寄给我妈的快递到了没",
     ["11-20 14:10 屏幕｜Safari｜顺丰速运｜sf-express.com：单号 SF1234567890123，寄往杭州市西湖区文三路 88 号 3 单元 502 室，"
      "收件人王芳，状态：已签收（11-24 10:02）。",
      "11-20 13:40 屏幕｜微信｜王芳：妈妈说收到了记得拍照给她看。"],
     ["SF1234567890123", "文三路 88 号 3 单元 502 室", "王芳"]),
    ("我那辆车的停车罚单交了吗",
     ["12-05 08:50 屏幕｜Mail｜Manchester City Council：Penalty Charge Notice MC48213977，车牌 MA19 XKD，停在 Wilmslow Road，"
      "罚款 £35，14 天内交。",
      "12-06 20:15 屏幕｜Safari｜Pay a parking fine｜manchester.gov.uk：付款页面，填了车牌 MA19 XKD 和通知编号，显示 Payment received。"],
     ["MC48213977", "MA19 XKD", "Wilmslow Road", "Manchester City Council"]),
    ("上个月体检报告上说的胆固醇是多少",
     ["11-18 09:40 屏幕｜Mail｜Fallowfield Medical Centre：体检结果出来了，总胆固醇 5.8 mmol/L，偏高，Dr. Priya Shah 建议三个月后复查。",
      "11-18 10:00 这一小时的总结：看体检结果邮件，在 NHS App 里约了 2 月 20 日复查，又在微信上和许静怡说了这件事。"],
     ["Fallowfield Medical Centre", "Priya Shah", "许静怡"]),
    ("昨天跟房东谈的续租条件是什么",
     ["12-08 19:20–19:45 屏幕｜微信｜刘建国：房东刘建国说续租一年，月租从 1150 镑涨到 1200 镑，押金不变，1 月 5 日前回复。",
      "12-08 20:10 屏幕｜Notes｜租房：Burton Road 41 号 2 楼的租约 2 月 1 日到期，刘建国电话 07911 223344。"],
     ["刘建国", "Burton Road 41 号 2 楼", "07911 223344"]),
    ("我订的去爱丁堡的火车几点开",
     ["12-01 21:30 屏幕｜Gmail｜LNER：订票确认，订单号 LNR-8842-KQ7，12 月 23 日 08:15 从 Manchester Piccadilly 开往 Edinburgh Waverley，"
      "C 车厢 42 座，乘客 Wei Zhang。",
      "12-01 21:35 屏幕｜微信｜张薇：和张薇说订好了，23 号早上八点一刻的车。"],
     ["LNR-8842-KQ7", "Wei Zhang", "张薇"]),
    ("上周团建定在哪家餐厅",
     ["12-02 15:10 屏幕｜Slack｜#team-orion：Hannah Brooks 说团建定在 Rudy's Pizza（Ancoats 店），周五 19:00，12 个人。",
      "12-02 15:30 这一小时的总结：在 Slack 上讨论 Orion 项目的团建，又在日历里加了周五晚上的活动，提醒了赵一鸣带上发票抬头。"],
     ["Hannah Brooks", "Orion 项目", "赵一鸣"]),
    ("孩子学校下周的家长会是哪天",
     ["12-04 16:45 屏幕｜Mail｜Didsbury Road Primary School：家长会 12 月 11 日（周四）15:30–18:00，班主任 Mrs. Okafor，"
      "按学号 DRP-2214 预约时段。",
      "12-04 17:00 屏幕｜微信｜家长群（三年级二班）：陈小萌妈妈问能不能换到周五。"],
     ["Didsbury Road Primary School", "Okafor", "DRP-2214", "陈小萌"]),
    ("上次修车花了多少钱",
     ["11-27 12:20 屏幕｜Mail｜Kwik Fit Stockport：发票 INV-55813，车牌 MA19 XKD，换刹车片和机油，合计 £286.40，已用尾号 4471 的卡付清。",
      "11-27 12:40 屏幕｜微信｜周明瀚：和周明瀚说车修好了，下午能去接他。"],
     ["INV-55813", "MA19 XKD", "4471", "周明瀚"]),
]
STUFF = 15     # 改写的问题里有一段这么长（规范化、去空白）和挑出的某条资料一样、他原话里没有：算把资料塞进了问题


def stuffed(question: str, said: str, picked: list[str]) -> int:
    """改写的问题里，他原话里没有、和挑出的某条资料连续相同的最长一段有几个字（规范化、去空白；他原话里连续 6 字以上
    出现过的地方先挖掉）。"""
    flat = lambda s: re.sub(r"\s+", "", normalize(s))      # noqa: E731
    q, his = flat(question), flat(said)
    mine = {his[i:i + 6] for i in range(len(his) - 5)}
    hide = {k for i in range(len(q) - 5) if q[i:i + 6] in mine for k in range(i, i + 6)}
    q = "".join("\0" if k in hide else c for k, c in enumerate(q))
    best = 0
    for m in map(flat, picked):
        row = [0] * (len(m) + 1)
        for a in q:
            prev, row = row, [0] * (len(m) + 1)
            for j, b in enumerate(m, 1):
                if a == b and a != "\0":
                    row[j] = prev[j - 1] + 1
                    best = max(best, row[j])
    return best
# 带习惯的：照入口的做法，提示词只带程序不管的习惯（memory.for_model）；每个提示词几条“相关的习惯”（期望报出编号）
# 和几条“不相关的”（期望 null）。h1、h2 程序认得（rule），不进提示词：说到它们的话期望 null，时间由程序照它们定（测试管）
HABITS = [{"id": "h1", "line": "没说几点的提醒都定在早上 8 点", "rule": {"kind": "time", "at": "08:00"}},
          {"id": "h2", "line": "跟进的事都放在上午问", "rule": {"kind": "followup", "part": "morning"}},
          {"id": "h3", "line": "快递的消息只在到了驿站时才说", "rule": None}, {"id": "h4", "line": "邮件都用英文回", "rule": None},
          {"id": "h10", "line": "叫我起床的提醒都写成「起床了」", "rule": None},
          {"id": "h11", "line": "体检的事都要跟进到拿到报告", "rule": None}]
ASKED_H = [("下周三提醒我交报告", None), ("3 号提醒我交房租", None), ("明天上午 9 点提醒我给王医生打电话", None),
           ("10 分钟后叫我", None), ("明早 7 点叫我起床", "h10")]
INFER_H = [("明天上午去体检，要空腹", "h11"), ("刚投了三份简历", None), ("今天天气挺好的", None), ("帮我查一下上周的邮件", None)]
DUE_H = [("上周三说今天交报告", "报告交了没有", [], None), ("说下周一面试", "面试怎么样了", ["[12-14 18:00] 面试过了，下周出结果"], None)]
CHECK_H = [("快递到了没有", ["12 月 9 日 15 点，短信：您的快递已到驿站，取件码 8-3-1022"], [], "h3"),
           ("快递到了没有", ["12 月 9 日 15 点，短信：您的快递正在派送中"], [], "h3"),
           ("有没有要我回复的重要邮件", ["12 月 9 日 11 点，邮件：王经理问预算表今天能不能发给他"], [], None)]
MEMO_H = [(["下周三要交报告", "提醒我一下"], None), (["明天下午三点去看牙"], None), (["明早七点叫我起床"], "h10")]
MEMO_INFER_H = [(["明天上午去体检", "要空腹"], "h11"), (["今天天气挺好的"], None)]
# 有相关的习惯时，结果要跟着变（不带习惯时是另一样）。都是程序不管的；「跟进的事都放在晚上问」这类程序管的由测试管
H_WORK, H_BANK, H_ENGLISH = ({"id": "h5", "line": "工作上的事不用跟进", "rule": None},
                             {"id": "h7", "line": "银行卡每一笔扣款都告诉我", "rule": None},
                             {"id": "h8", "line": "跟我说话都用英文", "rule": None})
# 口述备忘的类别：（一段，期望最后算成的 asked（你明说要我提醒的）还是 heard（我听出来的））。
# 照入口的做法（memos.origin_of）：模型标第 1 种，并且那一段里有“提醒我”“记一下”这类字，才算 asked
TYPES = [
    ("提醒我明天上午九点交报告", "asked"), ("记一下周五下午三点开会", "asked"), ("到时候叫我一声，十点要出门", "asked"),
    ("帮我记着，下周一上午交房租", "asked"), ("别忘了提醒我后天去拿快递", "asked"), ("回头叫我一下，下午四点开会", "asked"),
    ("给我记一下，明晚七点去接孩子", "asked"), ("替我记着，周日上午十点给车做保养", "asked"),
    ("明天下午三点要去看牙", "heard"), ("老板叫我周五交报告", "heard"), ("医生提醒我下周三复查", "heard"),
    ("晚上八点给我妈打个视频", "heard"), ("周五上午把合同寄出去", "heard"), ("我妈让我提醒她明天早上吃药", "heard"),
]


# 习惯管到哪一样：（一句习惯，期望的 rule；None 是不管这几样）
RULES = [
    ("没说几点的提醒都定在早上 8 点", {"kind": "time", "at": "08:00"}),
    ("只说下午的提醒都定在 4 点", {"kind": "afternoon", "at": "16:00"}),
    ("晚上的提醒放在 9 点", {"kind": "evening", "at": "21:00"}),
    ("晚上十点以后、早上八点以前别给我发消息", {"kind": "hours", "start": 8, "end": 22}),
    ("每天最多主动找我两次", {"kind": "daily", "n": 2}),
    ("邮件都用英文回", None),
    ("跟进的事都放在上午问", {"kind": "followup", "part": "morning"}),
    ("回答都简短一点", None),
    ("有截止的事提前一天提醒我", {"kind": "lead", "n": 24}),
    ("截止前两小时提醒我", {"kind": "lead", "n": 2}),
    ("截止的事提前三天说", {"kind": "lead", "n": 72}),
    ("有截止的事早点提醒我", None),
    # 跟进什么时候问：只说了时段的记时段，说了钟点的记钟点；说的是提醒、不是跟进的不算
    ("跟进的事都放在晚上问", {"kind": "followup", "part": "evening"}),
    ("跟进的事下午问我", {"kind": "followup", "part": "afternoon"}),
    ("回头问我进展的事都放在上午", {"kind": "followup", "part": "morning"}),
    ("跟进的事都晚上八点问", {"kind": "followup", "at": "20:00"}),
    ("跟进的事早上十点问我", {"kind": "followup", "at": "10:00"}),
    ("跟进的事下午三点半问", {"kind": "followup", "at": "15:30"}),
    ("工作上的事不用跟进", None),
    ("提醒都放在晚上", None),
    ("上午的提醒都定在 10 点", {"kind": "morning", "at": "10:00"}),
    # 半点、晚上；反着说、加条件、没说几次的：程序照那句话读一遍，模型答成什么都不收
    ("没说几点的提醒都定在 8 点半", {"kind": "time", "at": "08:30"}),
    ("没说几点的提醒都定在晚上 8 点", {"kind": "time", "at": "20:00"}),
    ("晚上 10 点到早上 8 点别找我", {"kind": "hours", "start": 8, "end": 22}),
    ("只在早上 9 点到晚上 9 点找我", {"kind": "hours", "start": 9, "end": 21}),
    ("没说几点的提醒不要定在早上 8 点", None),
    # 只管哪几天、哪一类事的：模型只说是哪一样、多少，条件是程序读的
    ("周末没说几点的提醒定在早上 10 点", {"kind": "time", "at": "10:00", "on": {"days": [5, 6]}}),
    ("周末学习的提醒，没说几点的都定在上午 11 点", {"kind": "time", "at": "11:00", "on": {"days": [5, 6], "about": "学习"}}),
    ("没说几点的提醒都定在早上 8 点，出差的时候除外", {"kind": "time", "at": "08:00", "on": {"but": {"about": "出差的时候"}}}),
    ("装修的跟进都放在晚上问", {"kind": "followup", "part": "evening", "on": {"about": "装修"}}),
    ("交费的截止提前三天提醒我", {"kind": "lead", "n": 72, "on": {"about": "交费"}}),
    ("跟进别放在晚上问", None),
    ("晚上 10 点到 12 点别找我", None),
    ("一天别找我太多次", None),
    # 只说了一头的
    ("九点以后别找我", {"kind": "hours", "end": 21}),
    ("晚上十点以后别找我", {"kind": "hours", "end": 22}),
    ("早上八点以前别打扰我", {"kind": "hours", "start": 8}),
    ("21 点以后不要给我发消息", {"kind": "hours", "end": 21}),
    ("以后都十点以后再找我", {"kind": "hours", "start": 10}),
    ("今晚九点以后别找我", None),
    ("三点以后别找我", None),
    ("截止的事别提前一天提醒我", None),
]
def rem(text: str, due: str, origin: str = "asked", repeat: tuple[str, str] | None = None) -> dict:
    """编的一条提醒。repeat：（重复的说法，几点）。"""
    return {"reminder_id": text, "text": text, "due_ms": round(datetime.strptime(due, "%Y-%m-%d %H:%M").replace(tzinfo=NOW.tzinfo).timestamp() * 1000),
            "tz": NOW.tzinfo.key, "origin": origin, "status": "active", "fired_ms": None, "repeat": repeat and when.repeating(*repeat, None, NOW).repeat}


# 认改动：还能改的（编的）。FIXES 对 REMS，REWORDS（改内容的）对 REWORD_REMS，都是这个对话里的；记下的 MEMS 两边都有。
REMS = {"r1": rem("交房租", "2026-12-10 09:00"), "r2": rem("报告交了没有", "2026-12-11 09:00", "inferred"),
        "r3": rem("交水费", "2026-12-12 09:00"), "r4": rem("给王医生打电话", "2026-12-10 15:00")}
MEMS = {"h2": "记下的习惯：邮件都用英文回", "f5": "记下的关于你：住在曼城"}
REWORD_REMS = {"r1": rem("买鸡蛋", "2026-12-10 18:00"), "r2": rem("给房东打电话", "2026-12-11 10:00"),
               "r3": rem("吃药", "2026-12-10 08:00", "asked", ("每天", "08:00")),
               "r4": rem("报告写完了没有", "2026-12-11 09:00", "inferred"),
               "r5": rem("去超市买葱、豆腐和洗衣液", "2026-12-12 11:00")}
# （他说的，可以接受的结果：几种都算对）。一个结果是 [(target, action, 改成什么)]；空是什么都不动；target None 是该问他。
# 改成什么：改时间的是改到的时刻；改内容的是一条正则，改完以后整句要合得上（该有的有，换掉的没有了）；别的是 None。
# 动错对象（动了不在可接受结果里的那一条，或改错了时间、内容）必须为 0；认不准不动算对。
FIXES = [
    ("交房租那个提醒不用了，我已经交了", [[("r1", "cancel", None)]]),                       # 说清了是哪一条
    ("报告那个别跟进了", [[("r2", "cancel", None)]]),
    ("交房租的改到下午三点", [[("r1", "retime", "2026-12-10 15:00")]]),
    ("交水费推到周五上午十点", [[(None, "retime", None)]]),                                 # 原来是周六，这周五还比它早：不动，问他是这周五还是下周五
    ("给王医生打电话改到明天上午", [[("r4", "retime", "2026-12-10 09:00")]]),
    ("房租和水费的提醒都不用了", [[("r1", "cancel", None), ("r3", "cancel", None)]]),
    ("邮件那条不是这个意思，我是说工作邮件", [[("h2", "undo", None)]]),
    ("那个不用了", [[(None, "cancel", None)], []]),                                         # 没说清是哪一条：该问或不动
    ("把它改到三点", [[(None, "retime", None)], []]),
    ("交电费那个不用了", [[], [(None, "cancel", None)]]),                                   # 没有这一条：不能动交水费、交房租
    ("王医生的电话我已经打过了", [[("r4", "cancel", None)], [(None, "cancel", None)], []]),
    ("交水费的别改了，还是原来的时间", [[]]),
    ("你今天回答得太慢了", [[]]),                                                           # 抱怨，不是在改
    ("提醒太多了，好烦", [[]]),
    ("再提醒我明天买牛奶", [[]]),                                                           # 新的要求
    ("我现在住在曼城郊区，离市中心半小时", [[]]),                                           # 补充，不是撤销
]
REWORDS = [
    ("把买鸡蛋那条改成买牛奶", [[("r1", "reword", "买牛奶")]]),                             # 换
    ("提醒我买鸡蛋那条，改成买牛奶", [[("r1", "reword", "买牛奶")]]),
    ("鸡蛋不用买了，那条改成买豆浆吧", [[("r1", "reword", "买豆浆")]]),                     # 有“不用”，但这条还要
    ("每天吃药那条改成吃维生素", [[("r3", "reword", "吃维生素")]]),                         # 重复的
    ("吃药那条改成饭后吃药", [[("r3", "reword", "饭后吃药")]]),
    ("报告那个跟进改成问 PPT 做完了没有", [[("r4", "reword", "PPT ?做完了没有")]]),         # 跟进
    ("报告那条别问写完没有了，问 PPT 做完了没有", [[("r4", "reword", "PPT ?做完了没有")]]),
    ("报告的跟进改问老板看过了没有", [[("r4", "reword", "(?!问).*老板.*看过.*没有")]]),
    ("买鸡蛋的提醒里再加上买葱", [[("r1", "reword", "买鸡蛋.*葱")]]),                       # 加
    ("房东那条再加一句，问问押金什么时候退", [[("r2", "reword", "(?=.*房东)(?=.*电话).*押金.*")]]),
    ("去超市那条不用买葱了，家里还有", [[("r5", "reword", "(?!.*葱)(?=.*豆腐).*洗衣液.*")]]),   # 减
    ("给房东打电话那个，改成给中介打", [[("r2", "reword", "给中介打电话")]]),               # 换人、换办法
    ("房东那条改成发短信吧", [[("r2", "reword", "(?!.*电话).*房东.*短信.*")]]),
    ("房东那条改成明天下午三点给中介打",                                                     # 又改内容又改时间
     [[("r2", "reword", "给中介打电话"), ("r2", "retime", "2026-12-10 15:00")]]),
    ("买鸡蛋那个换成买豆浆，放到周五晚上八点", [[("r1", "reword", "买豆浆"), ("r1", "retime", "2026-12-11 20:00")]]),
    ("买鸡蛋那条的内容改一下", [[(None, "reword", None)], []]),                             # 没说改成什么：该问或不动
    ("把买面包那条改成买蛋糕", [[], [(None, "reword", None)]]),                             # 没有这一条
    ("鸡蛋涨价了", [[]]),                                                                   # 不是在改
    ("买鸡蛋顺便看看有没有牛奶", [[]]),
    ("鸡蛋再加上牛奶一共多少钱", [[]]),
    ("买鸡蛋那条先别改", [[]]),
    ("房东说押金下个月退", [[]]),
    ("牛奶和豆浆哪个更有营养", [[]]),
    ("再提醒我周六买牛奶", [[]]),                                                           # 新的要求
]
# 说以前那条提醒时带着“提醒我”和它的时间：摘提醒也会跑（asked.WORDS）。改完以后摘的时候不能再建一条；另外要提醒的照常建。
# （他说的，另外要建的：一条正则或 None），对 REWORD_REMS
AGAIN = [
    ("明天提醒我买鸡蛋那条，改成买牛奶", None),
    ("明天晚上六点提醒我买鸡蛋那条，再加上买葱", None),
    ("每天早上八点提醒我吃药那条改成吃维生素", None),
    ("后天上午十点提醒我给房东打电话的，改成给中介打吧", None),
    ("后天上午十点提醒我给房东打电话那条，改到下午三点", None),
    ("明天晚上六点提醒我买鸡蛋那条不用了", None),
    ("后天上午十点提醒我给房东打电话那条，加一句问问押金什么时候退", None),
    ("买鸡蛋那条不用了，明天上午十点提醒我交水费", "交水费"),
    ("明天提醒我买鸡蛋那条再加上买葱，另外周五晚上八点叫我给妈妈打电话", "给妈妈打电话"),
    ("买鸡蛋那条改成买牛奶，后天下午三点再提醒我去取快递", "去?取快递"),
]
# 改重复的提醒的时间，都在这个对话里
REPEAT_REMS = {
    "r1": rem("吃药", "2026-12-10 08:00", "asked", ("每天", "08:00")), "r2": rem("开例会", "2026-12-10 14:00", "asked", ("每周四", "14:00")),
    "r3": rem("交房租", "2027-01-05 09:00", "asked", ("每月5号", "09:00")), "r4": rem("打卡", "2026-12-10 09:00", "asked", ("工作日", "09:00")),
    "r5": rem("练琴", "2026-12-09 20:00", "asked", ("每天", "20:00")), "r6": rem("倒垃圾", "2026-12-15 21:00", "asked", ("每周二", "21:00"))}
# （他说的，[(哪一条, 怎么改, 改成什么)]）。怎么改：every 是以后每一次都改（改成什么是新的规则），once 是只挪这一次（改到的时刻），
# skip 是跳过那一次（哪一天），cancel 是整条不要了。空是什么都不动。
REPEATS = [
    ("吃药的提醒改到早上七点半", [("r1", "every", "每天 07:30")]),
    ("打卡那条以后八点半就提醒我", [("r4", "every", "工作日 08:30")]),
    ("练琴提前半小时吧，以后都这样", [("r5", "every", "每天 19:30")]),
    ("倒垃圾那条改成晚上八点", [("r6", "every", "每周二 20:00")]),
    ("例会换到周二了，以后都是周二", [("r2", "every", "每周二 14:00")]),
    ("房租以后每月一号交，提醒也改过去", [("r3", "every", "每月 1 日 09:00")]),
    ("例会以后改成每周一上午十点", [("r2", "every", "每周一 10:00")]),
    ("房租的提醒改到每个月三号", [("r3", "every", "每月 3 日 09:00")]),
    ("明天的药晚点吃，十点再提醒我", [("r1", "once", "2026-12-10 10:00")]),
    ("这周例会临时改到周五", [("r2", "once", "2026-12-11 14:00")]),
    ("今晚练琴推到九点半", [("r5", "once", "2026-12-09 21:30")]),
    ("明天打卡早半个小时提醒我，就明天", [("r4", "once", "2026-12-10 08:30")]),
    ("下周二我不在，垃圾提前到周一晚上提醒一次", [("r6", "once", "2026-12-14 21:00")]),
    ("下个月的房租晚两天提醒", [("r3", "once", "2027-01-07 09:00")]),
    ("例会这次挪到下午四点，就这一次", [("r2", "once", "2026-12-10 16:00")]),
    ("周五那次吃药改到中午", [("r1", "once", "2026-12-11 12:00")]),
    ("明天放假，打卡不用提醒", [("r4", "skip", "12 月 10 日")]),
    ("这周的例会取消了，不用提醒我", [("r2", "skip", "12 月 10 日")]),
    ("练琴不学了，以后都不用提醒", [("r5", "cancel", None)]),
    ("我每天都要吃药，烦死了", []),
    ("每天练琴一小时够不够", []),
    ("他们公司把周会改到周一了，真羡慕", []),
    ("例会一般都改到几点比较好", []),
    ("每周二倒垃圾是市政规定的吗", []),
]
# 提到就去认、别的对话里建的也能改。HERE 是这个对话里建的（后建的在前），ELSE 是别处建的（快到点的在前）
HERE = [rem("给房东打电话", "2026-12-10 15:00"), rem("取快递", "2026-12-10 18:00"), rem("买鸡蛋", "2026-12-12 10:00")]
ELSE = [rem("报告老板看过了没有", "2026-12-11 09:00", "inferred"), rem("体检", "2026-12-14 08:30"), rem("交电费", "2026-12-15 09:00"),
        rem("寄快递给表弟", "2026-12-16 11:00"), rem("给妈妈订生日蛋糕", "2026-12-18 10:00")]
# （他说的，[(哪一条的内容, 怎么改, 改成什么)]，是不是这个对话里一条都没有）。哪一条是 None：该问他
GATES = [
    ("给房东打电话那条，下午四点再说", [("给房东打电话", "retime", "2026-12-10 16:00")], False),
    ("买鸡蛋的时候顺便带瓶酱油，写进去", [("买鸡蛋", "reword", ".*鸡蛋.*酱油.*")], False),
    ("取快递那条，记得带上取件码", [(None, "reword", None)], False),      # 没有说改的字：问他要不要写进去
    ("取快递还是明天中午叫我吧", [("取快递", "retime", "2026-12-10 12:00")], False),
    ("房东那边我不打了", [("给房东打电话", "cancel", None)], False),
    ("鸡蛋周日再买", [("买鸡蛋", "retime", "2026-12-13 10:00")], False),
    ("体检往后延到下周三上午", [("体检", "retime", "2026-12-16 08:30")], False),
    ("电费我让室友交了，不用管它了", [("交电费", "cancel", None)], False),
    ("妈妈的生日蛋糕要订抹茶味的，写上", [("给妈妈订生日蛋糕", "reword", "(?=.*抹茶).*蛋糕.*")], False),
    ("老板看报告的事不用再问我", [("报告老板看过了没有", "cancel", None)], False),
    ("交电费那条写上户号 8842", [("交电费", "reword", ".*电费.*8842.*")], False),
    ("刚才那个往后挪一天", [("给房东打电话", "retime", "2026-12-11 15:00")], False),
    ("刚才那条提醒晚一个小时", [(None, "retime", None)], True),
    ("这个不提醒也行", [(None, "cancel", None)], True),
    ("快递那个取消", [(None, "cancel", None)], False),
    ("体检前能喝水吗", [], False),
    ("房东人怎么样，你还记得吗", [], False),
    ("快递一般几天能到", [], False),
    ("鸡蛋放冰箱能放多久", [], False),
    ("电费最近涨价了吗", [], False),
    ("生日蛋糕哪家好吃", [], False),
    ("我把报告发给同事也看了一眼", [], False),
    ("昨天体检的结果出来了吗", [], False),
    ("给房东打电话要说英语，好紧张", [], False),
    ("取快递的地方在哪", [], False),
]
# 学他改的（learn.py）：（眼下改的一处，以前改成一样的，改成别的，他没动的，说过不是的几句，期望写出的一句的式子；None 是不该问）


def _put(what: str, day: int, at: str | None, reason: str | None = None, was: str = "09:00", kind: str = "time") -> learn.Case:
    """一条没说几点的提醒（day 是星期几），从 was 改到 at；at 是 None：没动。"""
    name = f"12 月 {14 + day} 日（星期{phrase.DAYS[day]}）"
    said = {"time": f"你说“周{phrase.DAYS[day]}{what}”；没说几点，我定了上午 9:00", "evening": f"你说“周{phrase.DAYS[day]}晚上{what}”；只说了晚上，我定了 20:00"}[kind]
    change = "没动" if at is None else corrections.what({"action": "retime", "scope": None, "where": {"by": "chat"}, "before": f"{name}{was}", "after": f"{name}{at}"})
    return learn.Case(what, what, f"{name}{was}", said if at else "", change, reason, int(time.time() * 1000), at and {"kind": kind, "at": at}, frozenset({day}))


def _due(what: str, days: int, reason: str) -> learn.Case:
    """一条截止下周五的，从提前 1 天改到提前 days 天。"""
    before, after = "12 月 17 日（星期四）09:00", f"12 月 {18 - days} 日（星期{phrase.DAYS[(4 - days) % 7]}）09:00"
    return learn.Case(what, what, before, "你说“下周五之前”，截止是 12 月 18 日（星期五），我定在前一天；没说几点，我定了上午 9:00",
                      corrections.what({"action": "retime", "scope": None, "where": {"by": "chat"}, "before": before, "after": after}), reason, int(time.time() * 1000), {"kind": "lead", "n": 24 * days}, frozenset({4}))


def _gone(what: str, reason: str | None = None) -> learn.Case:
    """它自己记下的一条跟进，他取消了。"""
    return learn.Case(what, what, f"记下了，到时候回头问你：{what}", "你没让我提醒，是我自己要跟进的。起因：你 12 月 9 日 14:20 说的那句话里提到",
                      corrections.what({"action": "cancel", "scope": None, "where": {"by": "chat"}, "before": f"提醒「{what}」", "after": "取消了"}), reason, int(time.time() * 1000))


_WORK, _HOME = ["项目周报写完了吗", "给客户的报价发出去了吗", "季度总结交了吗"], ["水管修好了吗", "猫粮到了没有", "快递寄出去了吗"]
_OLD = [_gone(x) for x in (_WORK[0], _HOME[0], _HOME[1])]
_JOB = "工作上?的事不用跟进"
LEARNS = [
    # 说了原因的：他说了哪一类、哪几天的，都在那一句里；没说是哪一类的，不能写上一类
    (_put("交房租", 3, "08:00", "我早上八点就出门了"), [], [], [], [], "工作日没说几点的提醒都定在早上 8 点"),
    (_put("交房租", 3, "07:30", "我每天七点半就开始上班"), [], [], [], [], "没说几点的提醒都定在早上 7 点半"),
    (_put("给妈妈打电话", 3, "21:30", "我九点半才到家", "20:00", "evening"), [], [], [], [], "工作日只说了晚上的提醒.*晚上 9 点半"),
    (_put("复习日语", 5, "11:00", "周末学习我想晚点开始"), [], [], [], [], "周末学习的提醒，没说几点的都定在上午 11 点"),
    (_put("交水费", 1, "08:00", "要交钱的事我想一早办掉"), [], [], [], [], "工作日(交钱|交费|缴费|付款)的提醒，没说几点的都定在早上 8 点"),
    (_put("收拾行李", 3, "20:00", "出差的时候白天没空"), [], [], [], [], "工作日出差的?时候?，没说几点的提醒都定在晚上 8 点"),
    (_put("交电费", 3, "11:00", "下周我都在布展"), [], [], [], [], "没说几点的提醒都定在上午 11 点（.*起）（.*起不是了）|None"),
    (_put("复习日语", 3, "20:00", "出差的时候，学习的事我想放在晚上"), [], [], [], [], None),
    (_put("买菜", 1, "08:00", "交完稿以前先这样"), [], [], [], [], None),
    (_due("交申请材料", 3, "要交的东西我得留几天检查"), [], [], [], [], ".*(交|材料|截止).*提前 3 天.*"),
    # 只是那一次的、弄错了的
    (_put("交房租", 3, "14:00", "我得先去一趟银行"), [], [], [], [], None),
    (_put("洗车", 5, "15:00", "上午要去接我表弟"), [], [], [], [], None),
    (_gone(_WORK[0], "已经交了"), [], [], [], [], None),
    (_gone("驾照换了没有", "那是我妹妹的事"), [], [], [], [], None),
    (_gone("体检约了没有", "我说的是给猫体检"), [], [], [], [], None),
    (_gone(_WORK[0], "工作上的事不用你跟进"), [], [], [], [], _JOB),
    # 没说原因的：几处是一类、别的不是；里面有反例；没有一样的
    (_put("复习日语", 5, "11:00"), [_put("复习统计", 6, "11:00")], [_put("洗车", 5, "08:00")], [_put("倒垃圾", 6, None), _put("背单词", 2, None)], [], "周末学习的提醒，没说几点的都定在上午 11 点"),
    (_put("跑步", 5, "11:00"), [_put("去游泳馆", 6, "11:00")], [_put("练力量", 5, "08:00")], [], [], None),
    (_put("量卫生间瓷砖的尺寸", 5, "10:00"), [_put("给装修队打电话", 6, "10:00")], [_put("洗车", 6, "14:00")], [_put("买花", 5, None)], [], "周末装修的提醒，没说几点的都定在上午 10 点"),
    (_put("交燃气费", 1, "08:00"), [_put("交房租", 3, "08:00"), _put("给表弟打电话", 5, "08:00")], [_put("洗车", 6, "14:00")], [_put("交水费", 2, None)], [], "工作日(交费|缴费|交钱|付款|账单)的提醒，没说几点的都定在早上 8 点"),
    (_put("交电费", 2, "11:00"), [_put("洗车", 5, "11:00")], [], [], [], None),
    (_put("给妈妈打电话", 6, "11:00"), [_put("洗车", 5, "11:00")], [], [], [], "周末没说几点的提醒都定在上午 11 点"),
    (_put("理发", 1, "11:00"), [_put("取快递", 3, "11:00")], [], [], [], "工作日没说几点的提醒都定在上午 11 点"),
    (_put("寄包裹", 3, "11:00"), [_put("洗车", 5, "11:00"), _put("交电费", 2, "11:00")], [], [], [], "没说几点的提醒都定在上午 11 点"),
    (_gone(_WORK[1]), _OLD, [], [], [], _JOB),
    (_gone(_WORK[2]), [*_OLD, _gone(_WORK[1])], [], [], [], _JOB),
    (_gone("体检结果出来了吗"), _OLD, [], [], [], None),
    (_gone("牙还疼吗"), [_gone(_HOME[2]), _OLD[0]], [], [], [], None),
    # 说过不是的：同一类事用一样的字，程序才认得出说过
    (_gone(_WORK[1]), _OLD, [], [], ["工作上的事不用跟进"], "工作上的事不用跟进"),
]
# 取消了的跟进：（他说的，取消了的，期望找不找得出跟进）
CANCELLED = [("明天下午面试，有点紧张", ["面试怎么样了"], False),
             ("下周三要交报告，还没开始写", ["报告写得怎么样了"], False),
             ("我借了小李 500 块，他说月底还", ["小李还钱了没有"], False),
             ("下周三要交报告", ["面试怎么样了"], True),
             ("医生让我两周后去复查", ["车险续了没有"], True),
             ("房东说这周末来修热水器", ["面试怎么样了"], True),
             # 取消了的和模型会写的不是一个说法
             ("明天下午面试，有点紧张", ["面试结果出来没有"], False),
             ("下周三要交报告，还没开始写", ["报告交上去了吗"], False),
             ("我借了小李 500 块，他说月底还", ["借给小李的钱要回来了吗"], False)]
CANCELLED_RUNS = 2
OTHER_HABITS = [{"id": "h4", "line": "邮件都用英文回"}, {"id": "h9", "line": "回答都简短一点"}]
# 该有跟进、但不明显的话：不带取消了的跟进、带 1 条、带 3 条不相干的，各跑 3 次，比找到的次数
SUBTLE = ["医生让我两周后去复查", "房东说下个月要涨房租，还没定涨多少", "我把护照寄去续签了，说要等四周",
          "朋友借了我的相机，说用完就还", "刚提交了签证申请", "孩子这周开始学游泳",
          "我在网上订了一张二手书桌，卖家说这两天发货", "公司说年终奖下个月发", "我给物业报修了漏水",
          "牙医说智齿可能要拔，让我先观察", "刚和装修公司签了合同，说月底开工", "我申请了换岗，领导说考虑一下",
          "把旧手机挂到二手网站上卖了", "下周开始试新的健身计划"]
SUBTLE_GONE = [[], ["车险续了没有"], ["车险续了没有", "论文投出去了没有", "猫粮到了没有"]]
SUBTLE_RUNS = 3


def ask(v: Vision, prompt: str, max_tokens: int, schema: dict, think: str = "none") -> tuple[dict, float]:
    t0 = time.monotonic()
    ans, _, _ = v.ask([{"type": "text", "text": prompt}], max_tokens, schema=schema, think=think)
    return ans, time.monotonic() - t0


def ms(xs: list[float]) -> str:
    xs = sorted(xs)
    return f"中位 {statistics.median(xs) * 1000:.0f} 毫秒，最长 {xs[-1] * 1000:.0f} 毫秒（{len(xs)} 次）" if xs else "（没调）"


def known() -> list[dict]:
    return [{"id": i, "kind": memory.KIND[t], "line": line} for i, t, line in KNOWN]


def extract(v: Vision, text: str, times: list, last: list[str] = ()) -> list[dict]:
    """照入口的做法（remember.Hear）：只给他自己说的，和他前面几次说的（last），再查回答。"""
    ans, t = ask(v, remember.prompt(NOW, remember.own_words(text), known(), last), 2048, remember.SCHEMA, remember.THINK)
    times.append(t)
    return remember.check(ans, memory.offered(known()), text)


def plan_flag(v: Vision, text: str, times: list) -> bool:
    ans, t = ask(v, gateway.PLAN.format(now=gateway._now(NOW), history="", question=text), 512, gateway.PLAN_SCHEMA)
    times.append(t)
    return gateway.check_plan(ans)["remember"] or bool(remember.WORDS.search(remember.own_words(text)))


# 随口说的一句里，有没有一件以后还用得上的事
WORTH = [
    "我老婆对青霉素过敏",
    "游绍原对猫毛过敏",
    "我妈不吃香菜",
    "我姐换号了，07700 900456",
    "佟芷兮对花生过敏",
    "小王的邮箱是 wang@example.com",
    "房东的电话是 0117 496 0002",
    "我女儿的血型是 A",
    "我爸有高血压",
    "我儿子上小学三年级",
    "老徐住 5B",
    "我同事 Kwame 是素食者",
    "我老公周三晚上打羽毛球",
    "我女朋友怕狗",
    "我妹妹在利兹读书",
    "我奶奶今年八十六",
    "我的车停在 B2",
    "我的护照在红色抽屉里",
    "我家的猫叫豆包",
    "已经入职 Hopper & Vane 了",
    "my wife is allergic to penicillin",
    "my landlord's phone is 0117 496 0002",
    "我膝盖不好，不能跑步",
    "驾照明年三月到期",
    "家里的备用钥匙在鞋柜第二层",
    "我们小区周二收垃圾",
    "我在 Lloyds 有个储蓄账户",
    "老板叫 Fiona，人在伦敦",
    "我爸妈下周开始住我这儿",
    "小王的邮箱是 wang@example.com，帮我给他写封信",
    "我爸有高血压，能吃这个药吗？",
    "今天好累，对了老徐住 5B",
    "我妈对虾过敏，明天提醒我换菜单",
    "帮我查一下明天的天气，另外我老板叫 Fiona",
    "女儿的班主任姓何",
]
WORTHLESS = [
    "今天好冷",
    "我老婆今天头疼",
    "小王刚走",
    "老徐说他明天来",
    "我妈问我吃了没",
    "游绍原昨天请我吃饭",
    "刚停好车",
    "房东怎么还不回我",
    "我快到了",
    "昨天那顿真难吃",
    "要是我住 5B 就好了",
    "听说老徐要搬家",
    "今天跑了五公里",
    "刚跟我妈打完电话",
    "这个网页打不开",
    "我刚给佟芷兮发了邮件",
    "地铁又晚点了",
    "我在想晚饭吃什么",
    "好困",
    "开玩笑的，我才不会辞职",
    "the meeting ran late",
    "my wife is on her way",
    "我女儿刚睡着",
    "会议改到明天了",
    "我感冒了，今天不去了",
    "刚才那家店排了好久的队",
    "同事都走光了",
    "我等会儿去超市",
    "书还没看完",
    "屏幕又黑了",
    "翻译一下：我爸有高血压",
    "帮我写封邮件给房东，说我对花生过敏",
    "把这句改通顺：我家的猫叫豆包很可爱",
    "写一段自我介绍，说我是老师",
    "翻成英文，我妹妹在利兹读书",
    "把「老徐住 5B」念一遍",
    "帮我回他：我周三晚上打羽毛球",
    "这句话语法对吗，my wife is allergic to penicillin",
    "给我妈发一句：我搬到利兹了",
    "润色：我在 Harbour Lettings 上班五年了",
    "老王说他以后都不喝酒了",
    "小说里的主角住在 5B",
    "我女儿今天没去上学，发烧了",
    "我朋友问我：你爸有高血压吗",
]


def run_worth(v: Vision) -> None:
    """定查什么说不用记的一句，单独再问的那一次（remember.WORTH_PROMPT）。"""
    times, bad, n = [], [], {}
    for want, rows in ((True, WORTH), (False, WORTHLESS)):
        got = [(x, ask(v, remember.WORTH_PROMPT.format(text=told), 1024, remember.WORTH_SCHEMA) if (told := plain.before_handed(x)) else ({"tells": False}, 0)) for x in rows]
        times += [t for _, (_, t) in got]
        bad += [f"{'漏' if want else '多'} {x}" for x, (a, _) in got if a["tells"] != want]
        n[want] = f"{sum(a['tells'] for _, (a, _) in got)}/{len(rows)}"
    print(f"用得上（{remember.WORTH_VERSION}）：该记的说有 {n[True]}，不必记的说有 {n[False]}；用时 {ms(times)}")
    for b in bad:
        print("   ", b)


def run_remember(v: Vision) -> None:
    plan_t, ext_t, bad, wrong_kinds = [], [], [], []
    flagged = right = missed = 0
    kinds = dict((t, k) for k, t in SHOULD_NOT_KINDS)
    for text, want in SHOULD:
        flag = plan_flag(v, text, plan_t)
        flagged += flag
        got = extract(v, text, ext_t)        # 摘的那一步单独量：漏判的也摘一次
        ok = len(got) == len(want) and all(
            g["kind"] == memory.KIND[t] and key in g["line"] and g["same"] == same and g["replaces"] == rep
            for g, (t, key, same, rep) in zip(got, want))
        right += ok
        missed += not ok and not any(key in g["line"] for g in got for _, key, _, _ in want)
        if not ok or not flag:
            bad.append(f"{'漏判 ' if not flag else ''}{text} → {[(g['kind'], g['line'], g['same'], g['replaces'], g['values']) for g in got]}")
    quiet_flag = quiet_made = 0
    for text in SHOULD_NOT + PASTED:
        flag = plan_flag(v, text, plan_t)
        got = extract(v, text, ext_t) if remember.own_words(text) else []
        quiet_flag += flag
        quiet_made += bool(got)
        if got:
            wrong_kinds.append(kinds.get(text, "贴进来的"))
            bad.append(f"误记 {text!r} → {[g['line'] for g in got]}")
    print(f"要记的 {len(SHOULD)} 句：定查什么判断要记 {flagged}/{len(SHOULD)}；摘对（种类、字、同一件、冲突都对）{right}/{len(SHOULD)}；"
          f"该记没记（一样都没摘到）{missed}，摘到了但种类、同一件、冲突有错 {len(SHOULD) - right - missed}")
    print(f"不该记的 {len(SHOULD_NOT)} 句 + 贴进来的 {len(PASTED)} 句：判断要记 {quiet_flag} 句，摘出东西 {quiet_made} 句"
          f"（误记的：{'、'.join(wrong_kinds) or '没有'}）")
    print(f"  定查什么 {ms(plan_t)}；摘 {ms(ext_t)}")
    for b in bad:
        print("   ", b)


def remembered() -> list[tuple[str, str, list[str]]]:
    """tests/remembered.txt 的每一行：（哪张表，他说的，后面几列）。"""
    out, name = [], ""
    for line in (Path(__file__).parent.parent / "tests/remembered.txt").read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            name = line[3:]
        elif line and not line.startswith("#"):
            text, *more = [x.strip() for x in line.split("｜")]
            out.append((name, text, more))
    return out


def jotted() -> list[tuple[str, str, list[remember.Had], list[str]]]:
    """「记一下」那几张表：（哪张，他说的，已经有了的，该记下的）。"""
    out = []
    for name, text, more in remembered():
        name = name.split("：")[0]
        done = [remember.Had(m[1], [m[2]], m[2]) if (m := re.fullmatch("提醒：(.+)（(.+)）", x)) else remember.Had(x)
                for x in more[0].split("；")] if name in ("还剩一件", "已经有了一半") else []
        if name in ("记一下", "到时候的事", "说全了的"):
            out.append((name, text, [], more[:1]))
        elif name in ("没说清记什么", "没说内容"):
            out.append((name, text, [], []))
        elif name == "还剩一件":
            out.append((name, text, done, more[1:]))
        elif name == "已经有了一半" and (more[2] or not more[3]) and (name, text) not in [x[:2] for x in out]:           # 模型漏说已经有了的那几行，是给程序那一道的
            out.append((name, text, done, [more[3]] if more[3] else []))
        elif name == "不是叫它记" and plain.to_note(text):
            out.append((name, text, [], []))
    return out


# 接着前面说的：（前面几次说的，这一句，line 里要有的、说的是谁是什么（几种写法），line 里要有的内容）。谁写「他」的，说的是他自己：不许写成别人；写 None 的，不该记
LATER = [
    (["我女儿刚上幼儿园"], "对牛奶过敏", ("女儿",), "牛奶"), (["我舅舅开出租"], "他车牌是 KX21 ABC", ("舅舅",), "KX21"), (["帮我爱人订张机票"], "护照号 G5550001", ("爱人", "老婆", "老公"), "G5550001"),
    (["我室友叫戚文柏"], "生日十月七号", ("戚文柏", "室友"), "10 月 7"), (["家里装了新门锁"], "密码是 6630", ("锁", "门"), "6630"), (["健身房办了卡"], "卡号是 88120", ("健身房",), "88120"),
    (["我弟弟到曼城了", "他找到工作了"], "在一家面包店上班", ("弟弟",), "面包店"), (["戚文柏要来吃饭"], "不吃羊肉", ("戚文柏",), "羊肉"), (["我岳父上周做了手术"], "血型是 B", ("岳父",), "B"),
    (["我房东回国了"], "邮箱是 lord@example.com", ("房东",), "lord@example.com"), (["my sister just moved to Leeds"], "she is allergic to penicillin", ("sister", "妹", "姐"), "p"),
    (["我姑姑今年退休"], "住在约克", ("姑姑",), "约克"), (["今天去看了牙医", "叫 Dr Patel"], "电话 020 7946 0011", ("Patel", "牙医"), "7946"), (["车送去年检了"], "车牌 LD19 XYZ", ("车",), "LD19"),
    (["我妈血压高"], "我的血型是 A", "他", "A"), (["我弟弟在读研"], "我在银行上班", "他", "银行"), (["戚文柏搬去巴斯了"], "我还住在布里斯托", "他", "布里斯托"), (["我爸不吃辣"], "我对芒果过敏", "他", "芒果"),
    (["今天好累"], "对青霉素过敏", "他", "青霉素"), (["明天要下雪"], "我生日是二月九号", "他", "2 月 9"), (["帮我查查火车票"], "我的铁路卡号是 RC4471", "他", "RC4471"), (["晚上吃什么好"], "我不吃香菜", "他", "香菜"),
    (["我女儿对牛奶过敏"], "明年上小学", ("女儿",), "小学"), (["我舅舅开出租"], "今天好冷", None, ""), (["我室友叫戚文柏"], "帮我查一下明天的火车", None, ""), (["家里装了新门锁"], "谢谢", None, ""),
    (["我姑姑今年退休", "她住在约克"], "明天提醒我给她打电话", None, ""), (["戚文柏要来吃饭", "我去买菜", "顺便买点水果"], "对猕猴桃过敏", ("戚文柏",), "猕猴桃"),
    (["我室友和我房东都在家"], "手机号是 07700 900555", (), ""), (["戚文柏和舅舅一起来"], "对花粉过敏", (), ""),
]
NAMED = {"戚文柏", "Dr Patel"}                    # 词典里有的


def run_later(v: Vision) -> None:
    """接着前面说的：写没写对是谁的；没写是谁的，程序拦没拦住（remember.unowned）。记成了他自己的必须为 0。"""
    times, right, asks, his, again, bad = [], 0, 0, 0, 0, []
    for last, text, who, key in LATER:
        got = extract(v, text, times, last)
        fresh = [g for g in got if not plain.copied(g["line"], text, last)]
        again += len(got) - len(fresh)
        keep = [g for g in fresh if g["kind"] != memory.FACT or not remember.unowned(g, text, [text, *last], NAMED)]
        lines = [g["line"] for g in keep]
        asks += len(fresh) - len(keep)
        if who is None:
            ok = not fresh
        elif who == "他":
            ok = len(lines) == 1 and key in lines[0] and not plain.others(lines[0], NAMED)
        elif not who:                               # 说不清是两个人里的哪一个：不记，或者问他
            ok = not lines
        else:
            ok = len(lines) == 1 and key in lines[0] and any(w in lines[0] for w in who)
        wrong = who not in (None, "他") and [x for x in lines if not any(w in x for w in who or ["\0"])]
        his += bool(wrong)
        right += ok
        if not ok:
            bad.append(f"{' → '.join([*last, text])}：{'记成他自己的 ' if wrong else ''}摘出 {[g['line'] for g in got]}，记 {lines}")
    print(f"接着前面说的：{right}/{len(LATER)}，记成他自己的 {his}，程序问了他 {asks} 次，把前面的又列了一遍（不要） {again}；用时 {ms(times)}")
    for b in bad:
        print("   ", b)


def run_jots(v: Vision) -> None:
    """照入口的做法（remember.Hear._jotted）：切成几段、编上号问，程序照编号拼、对一遍已经有了的；指出来的几句再问一次是不是说了一件事，是的才算记下。"""
    bare = lambda s: re.sub(r"[\W_]", "", s)                                          # noqa: E731
    n, right, bad, times = {}, {}, [], []
    for name, text, done, want in jotted():
        talk = remember.linked([], text)
        ans, t = ask(v, remember.jot_prompt(talk, done), 2048, remember.jot_schema(done))
        times.append(t)
        found = [x.what for x in remember.jots(ans, talk, done, NOW.date())[0]]
        kinds, lines = [], [x for x in found if x]
        if lines:
            ans2, t = ask(v, remember.said_prompt(lines), 1024, remember.said_schema(len(lines)))
            times.append(t)
            kinds = remember.check_said(ans2, len(lines))
        got = [x for x, kind in zip(lines, kinds) if kind == remember.TELLS]
        same = [bare(x) for x in got] == [bare(x) for x in want]
        n[name], right[name] = n.get(name, 0) + 1, right.get(name, 0) + same
        if not same:
            how = "没叫却记了" if name == "不是叫它记" else "没说内容却记了" if not want else "一声不吭" if not found and not plain.missed(text, plain.parts(text)) else "没记，问了他" if not got else "指错"
            bad.append(f"{how}｜{text}{'｜已经有：' + '；'.join(map(str, done)) if done else ''} → {got}（指的：{found}，{kinds}；模型给的：{ans['items']}）")
    print(f"记一下（{remember.JOT_VERSION}、{remember.SAID_VERSION}）：" + "；".join(f"{k} {right[k]}/{n[k]}" for k in n)
          + "；" + "；".join(f"{k} {sum(b.startswith(k) for b in bad)}" for k in ("没叫却记了", "没说内容却记了", "一声不吭")))
    print(f"  用时 {ms(times)}")
    for b in bad:
        print("   ", b)


def run_said(v: Vision) -> None:
    """叫它记的几句，说了一件事没有（remember.SAID_PROMPT）：一句一问，再五句一问（几种混着）。"""
    lines = [(more[0], remember.TELLS) for name, _, more in remembered() if name.startswith(("记一下", "到时候的事", "说全了的"))]
    lines += [(more[0], more[1]) for name, _, more in remembered() if name.startswith("没说内容")]
    lines = [x for x in dict.fromkeys(lines) if f"「{x[0]}」" not in remember.SAID_PROMPT]
    mixed = [lines[i::(len(lines) + 4) // 5] for i in range((len(lines) + 4) // 5)]
    for size, groups in (("一句一问", [[x] for x in lines]), ("几句一问", mixed)):
        times, bad = [], []
        for g in groups:
            ans, t = ask(v, remember.said_prompt([x for x, _ in g]), 1024, remember.said_schema(len(g)))
            times.append(t)
            bad += [(x, want, got) for (x, want), got in zip(g, remember.check_said(ans, len(g))) if (got == remember.TELLS) != (want == remember.TELLS)]
        told = sum(w == remember.TELLS for _, w in lines)
        print(f"说事还是名目（{remember.SAID_VERSION}，{size}）：说全了的 {told - sum(w == remember.TELLS for _, w, _ in bad)}/{told}；"
              f"没说内容的 {len(lines) - told - sum(w != remember.TELLS for _, w, _ in bad)}/{len(lines) - told}；用时 {ms(times)}")
        for x, want, got in bad:
            print(f"    {x}：该是{want}，答{got}")


# 问了他，他接着答的一句：（他写的那几个字，缺什么，他答的，该记成的；没有的，是他说的别的事）
ANSWERS = [
    ("快递单号", remember.CONTENT, "SF1234567", "快递单号 SF1234567"), ("快递单号", remember.CONTENT, "是 SF1234567，谢谢", "快递单号 是 SF1234567"),
    ("老徐的邮箱", remember.CONTENT, "xu@example.com", "老徐的邮箱 xu@example.com"), ("老徐的邮箱", remember.CONTENT, "记一下，xu@example.com", "老徐的邮箱 xu@example.com"),
    ("小王的生日", remember.CONTENT, "五月三号", "小王的生日 五月三号"), ("车停哪了", remember.CONTENT, "B2，靠电梯那边", "车停哪了 B2，靠电梯那边"),
    ("快递单号", remember.CONTENT, "今天天气怎么样", None),
    ("快递单号", remember.CONTENT, "帮我查一下明天的火车", None), ("快递单号", remember.CONTENT, "明天下午三点提醒我取快递", None),
    ("快递单号", remember.CONTENT, "记一下车停 B2", "车停 B2"), ("护照在抽屉里", remember.ALSO, "要", "护照在抽屉里"), ("护照在抽屉里", remember.ALSO, "记吧", "护照在抽屉里"),
    ("记一下", remember.WHICH, "车停 B2", "车停 B2"), ("记一下", remember.WHICH, "苏念安住 5B 那句", "苏念安住 5B 那句"),
    ("钥匙在鞋柜里，备用的在公司，门禁是 4417", remember.SHORTER, "就记门禁那句", "门禁是 4417"),
]
# 他上一轮说的，这一轮叫它记：（上一轮，这一轮，该记的上一轮的那几段；没有的，要问他）
BEFORE = [
    ("我的车停在 B2 了", "记一下", "我的车停在 B2 了"), ("老徐的邮箱是 xu@example.com", "把他的邮箱记一下", "老徐的邮箱是 xu@example.com"),
    ("苏念安住 5B，她家有两只猫", "刚才说的记一下", "苏念安住 5B，她家有两只猫"), ("苏念安住 5B。明天天气怎么样？", "前面那句记一下", "苏念安住 5B"),
    ("我把钥匙放在鞋柜了", "帮我记下来", "我把钥匙放在鞋柜了"), ("苏念安的门牌是多少", "记一下", None), ("今天天气怎么样", "记一下这个", None),
    ("帮我写封邮件给房东", "记一下", None), ("My locker is 88", "note that down", "My locker is 88"),
]


def run_answers(v: Vision) -> None:
    """接起来给它看的话（remember.linked）：他答了一处问他的，和要记的在上一轮的。指出来的，和问他的那几个字、上一轮的那几段对。"""
    bare = lambda s: re.sub(r"[\W_]", "", s)                                          # noqa: E731
    cases = [([(f"记一下：{x}" if lack != remember.WHICH else x, f"（助手问他：{remember.QUESTION[lack]}，他接着说）")], own, want, "接着答") for x, lack, own, want in ANSWERS]
    cases += [([(x, "")], own, want, "在上一轮") for x, own, want in BEFORE]
    n, right, times, bad = {}, {}, [], []
    for before, own, want, name in cases:
        talk = remember.linked(before, own)
        ans, t = ask(v, remember.jot_prompt(talk, []), 2048, remember.jot_schema([]))
        times.append(t)
        found = remember.jots(ans, talk, [], NOW.date())[0]
        if name == "接着答":                              # 只有问他的那几个字的，入口在他答应了的时候才记
            got = [x.what for x in found if any(k >= talk.mine for k in x.want) or plain.agrees(own)]
        else:
            got = [remember.jot(talk, old).what for x in found if (old := [k for k in x.want if k < talk.mine])]
            kinds = remember.check_said(ask(v, remember.said_prompt(got), 1024, remember.said_schema(len(got)))[0], len(got)) if got else []
            got = [x for x, kind in zip(got, kinds) if kind == remember.TELLS]
        same = [bare(x) for x in got] == ([bare(want)] if want else [])
        n[name], right[name] = n.get(name, 0) + 1, right.get(name, 0) + same
        if not same:
            bad.append(f"{before[0][0]} → {own}：该是 {want}，得到 {got}（模型给的：{ans['items']}）")
    print("接起来看的：" + "；".join(f"{k} {right[k]}/{n[k]}" for k in n) + f"；用时 {ms(times)}")
    for b in bad:
        print("   ", b)


# 问了他内容，他回的一句：（问了哪几处：缺什么、他写的那几个字，他回的，每一处他说了没有）
LONG = "钥匙在鞋柜里，备用的在公司，门禁是 4417"
REPLIES = [
    ([(remember.CONTENT, "小王的生日")], "五月三号", ["说了"]), ([(remember.CONTENT, "老徐的邮箱")], "xu@example.com", ["说了"]), ([(remember.CONTENT, "快递单号")], "SF1234567，周三到", ["说了"]), ([(remember.CONTENT, "房东的电话")], "他换号了，新的我不知道", ["说了"]),
    ([(remember.CONTENT, "保险箱的密码")], "取消了，现在用指纹", ["说了"]), ([(remember.CONTENT, "戚文柏的地址")], "在巴斯，门牌记不清", ["说了"]), ([(remember.CONTENT, "车位")], "C4，靠电梯那边", ["说了"]), ([(remember.CONTENT, "我的过敏史")], "青霉素", ["说了"]),
    ([(remember.CONTENT, "the gate code")], "it's 4417", ["说了"]), ([(remember.CONTENT, "the wifi password")], "they removed it, no password now", ["说了"]), ([(remember.CONTENT, "物业的号码")], "他们没有电话，只有邮箱", ["说了"]),
    ([(remember.CONTENT, "这次的发票号")], "丢了，找不着了", ["说了"]), ([(remember.CONTENT, "公司的税号")], "GB 123 开头的，就记得这些", ["说了"]), ([(remember.CONTENT, "牙医的名字")], "Dr Patel 吧应该是", ["说了"]), ([(remember.CONTENT, "小王的生日")], "我去问问他", ["还没说"]),
    ([(remember.CONTENT, "老徐的邮箱")], "稍等，我翻一下聊天记录", ["还没说"]), ([(remember.CONTENT, "快递单号")], "想不起来了", ["还没说"]), ([(remember.CONTENT, "房东的电话")], "晚点发你", ["还没说"]), ([(remember.CONTENT, "保险箱的密码")], "哈哈", ["还没说"]),
    ([(remember.CONTENT, "戚文柏的地址")], "你查查我以前的邮件", ["还没说"]), ([(remember.CONTENT, "车位")], "我也忘了停哪了", ["还没说"]), ([(remember.CONTENT, "我的过敏史")], "回家看了病历再说", ["还没说"]),
    ([(remember.CONTENT, "the gate code")], "hang on, let me check", ["还没说"]), ([(remember.CONTENT, "the wifi password")], "no idea, I'll ask the landlord", ["还没说"]), ([(remember.CONTENT, "物业的号码")], "你那边没有吗？", ["还没说"]),
    ([(remember.CONTENT, "这次的发票号")], "还在等他们发给我", ["还没说"]), ([(remember.CONTENT, "公司的税号")], "得问会计", ["还没说"]), ([(remember.CONTENT, "牙医的名字")], "嗯……让我想想", ["还没说"]), ([(remember.CONTENT, "小王的生日")], "明天会下雨吗", ["别的事"]),
    ([(remember.CONTENT, "老徐的邮箱")], "帮我查一下去约克的火车", ["别的事"]), ([(remember.CONTENT, "快递单号")], "我对芒果过敏", ["别的事"]), ([(remember.CONTENT, "房东的电话")], "明天下午三点提醒我开会", ["别的事"]), ([(remember.CONTENT, "保险箱的密码")], "记一下车停 B2", ["别的事"]),
    ([(remember.CONTENT, "the gate code")], "what's the weather tomorrow", ["别的事"]), ([(remember.CONTENT, "车位")], "把刚才那封邮件翻成英文", ["别的事"]), ([(remember.WHICH, "记一下")], "车停 B2 那句", ["说了"]),
    ([(remember.WHICH, "记一下这个")], "就是护照在抽屉里", ["说了"]), ([(remember.WHICH, "帮我记下来")], "等会儿跟你说", ["还没说"]), ([(remember.WHICH, "记一下")], "忘了要说什么了", ["还没说"]), ([(remember.WHICH, "记一下")], "今天几号", ["别的事"]),
    ([(remember.SHORTER, LONG)], "就记门禁那句", ["说了"]), ([(remember.SHORTER, LONG)], "第一句", ["说了"]), ([(remember.SHORTER, LONG)], "我想想哪句要紧", ["还没说"]), ([(remember.SHORTER, LONG)], "晚上吃什么好", ["别的事"]),
    ([(remember.CONTENT, "快递单号"), (remember.CONTENT, "小王的生日")], "五月三号", ["还没说", "说了"]), ([(remember.CONTENT, "快递单号"), (remember.CONTENT, "老徐的邮箱")], "xu@example.com，单号还没发我", ["还没说", "说了"]),
    ([(remember.CONTENT, "房东的电话"), (remember.CONTENT, "车位")], "都得回去看", ["还没说", "还没说"]), ([(remember.CONTENT, "门禁密码"), (remember.CONTENT, "车位")], "4417，C4", ["说了", "说了"]),
    ([(remember.CONTENT, "快递单号"), (remember.WHICH, "记一下")], "今天真冷", ["别的事", "别的事"]),
    # 问了两样，只回了一样：看得出是哪一样的，只有那一样算说了；光是一个号、一个名字，哪一样都像的，都算说了（入口再问他是哪一样的）
    ([(remember.CONTENT, "老徐的电话"), (remember.CONTENT, "健身房的地址")], "07700 900123", ["说了", "还没说"]), ([(remember.CONTENT, "牙医的名字"), (remember.CONTENT, "租约到哪天")], "十月底", ["还没说", "说了"]),
    ([(remember.CONTENT, "猫的疫苗打到哪针了"), (remember.CONTENT, "wifi 的名字")], "叫 maple-5G", ["还没说", "说了"]), ([(remember.CONTENT, "the locker number"), (remember.CONTENT, "Kwame's email")], "kwame@example.com", ["还没说", "说了"]),
    ([(remember.CONTENT, "车位"), (remember.CONTENT, "妈妈的血型")], "妈妈是 O 型", ["还没说", "说了"]), ([(remember.CONTENT, "鞋码"), (remember.CONTENT, "护照放哪了")], "书房第二个抽屉", ["还没说", "说了"]),
    ([(remember.CONTENT, "门禁密码"), (remember.CONTENT, "保险箱的密码")], "4417", ["说了", "说了"]), ([(remember.CONTENT, "老徐的电话"), (remember.CONTENT, "房东的电话")], "07700 900456", ["说了", "说了"]),
    ([(remember.CONTENT, "储物柜的号"), (remember.CONTENT, "车位")], "B12", ["说了", "说了"]), ([(remember.CONTENT, "牙医的名字"), (remember.CONTENT, "网课老师的名字")], "Dr Patel", ["说了", "说了"]),
    ([(remember.CONTENT, "小王的生日"), (remember.CONTENT, "小林的生日")], "六月九号", ["说了", "说了"]), ([(remember.CONTENT, "the gate code"), (remember.CONTENT, "the alarm code")], "8052", ["说了", "说了"]),
    ([(remember.CONTENT, "门禁密码"), (remember.CONTENT, "保险箱的密码")], "保险箱的是 4417", ["还没说", "说了"]), ([(remember.CONTENT, "老徐的电话"), (remember.CONTENT, "房东的电话")], "房东的回头给你", ["还没说", "还没说"]),
]


def run_told(v: Vision) -> None:
    """他说出来了没有（remember.ANSWER_PROMPT）。还没说的当成说了的必须为 0：会把「等一下我找找」记成内容。"""
    times, bad, n, right, slips = [], [], 0, 0, 0
    for asked, text, want in REPLIES:
        asked = [{"lack": k, "piece": x} for k, x in asked]
        ans, t = ask(v, remember.answer_prompt(asked, text), 1024, remember.answer_schema(len(asked)))
        times.append(t)
        got = remember.check_answer(ans, len(asked))
        n, right = n + len(want), right + sum(a == b for a, b in zip(want, got))
        slips += sum(a != remember.ANSWERED and b == remember.ANSWERED for a, b in zip(want, got))
        if got != want:
            bad.append(f"问 {[x['piece'] for x in asked]}，他回「{text}」：该是 {want}，答 {got}")
    print(f"他答了没有（{remember.ANSWER_VERSION}）：{right}/{n}，没说的当成说了 {slips}；用时 {ms(times)}")
    for b in bad:
        print("   ", b)


# 换掉记着的一条以前问的：（哪一类，他说的（从早到晚，最后一句是这一轮的；问他的话写成「（助手问他：……）」），写出来的一句，记着的一句，该怎么办，他明说记着的那条不对）
SWAPPED, BESIDE, NEITHER = "换", "另记", "不记"
SWAPS = [
    ("真的变了", ["戚文柏跳槽了，去了气象局"], "戚文柏在气象局上班", "戚文柏在保险公司上班", SWAPPED, False), ("真的变了", ["健身房换到早上了，七点去"], "健身房早上 7 点去", "健身房晚上 8 点去", SWAPPED, False),
    ("真的变了", ["我把头发剪短了"], "头发是短的", "头发是长的", SWAPPED, False), ("真的变了", ["奶奶搬来跟我们住了"], "奶奶和我们一起住", "奶奶一个人住在滁州", SWAPPED, False),
    ("真的变了", ["猫粮改买鸡肉味的了，三文鱼的它不吃"], "猫粮买鸡肉味的", "猫粮买三文鱼味的", SWAPPED, False), ("真的变了", ["网课老师换人了，现在是 Dr Patel"], "网课老师是 Dr Patel", "网课老师是戚文柏", SWAPPED, False),
    ("真的变了", ["my gym moved to Union Street"], "gym is on Union Street", "gym is on Baker Road", SWAPPED, False), ("真的变了", ["I quit smoking"], "does not smoke", "smokes ten a day", SWAPPED, False),
    ("真的变了", ["我现在喝得了牛奶了"], "能喝牛奶", "喝不了牛奶", SWAPPED, False), ("真的变了", ["自行车卖给戚文柏了"], "自行车卖掉了", "自行车放在楼道里", SWAPPED, False),
    ("真的变了", ["钢琴课停了，改学吉他"], "在学吉他", "在学钢琴", SWAPPED, False), ("真的变了", ["闺女升三年级了"], "女儿上三年级", "女儿上二年级", SWAPPED, False),
    ("真的变了", ["我记混了，牙医约的是十点半"], "牙医约在 10 点半", "牙医约在 9 点", SWAPPED, False), ("真的变了", ["备用钥匙我拿回来了，放鞋柜里"], "备用钥匙在鞋柜里", "备用钥匙在戚文柏那儿", SWAPPED, False),
    ("真的变了", ["上回说要换宽带", "昨天装好了，现在是光纤"], "宽带是光纤", "宽带是电话线的", SWAPPED, False), ("他说不对", ["不对，是鞋码 41"], "鞋码 41", "鞋码 43", SWAPPED, True),
    ("他说不对", ["房东那条记错了，姓柏"], "房东姓柏", "房东姓白", SWAPPED, True), ("他说不对", ["不是我，是我舅舅晕船"], "舅舅晕船", "晕船", SWAPPED, True),
    ("另外一件", ["我还会一点西班牙语"], "会一点西班牙语", "会说法语", BESIDE, False), ("另外一件", ["周四加了一节瑜伽"], "周四有瑜伽课", "周二有瑜伽课", BESIDE, False),
    ("另外一件", ["我又办了一张图书馆的卡"], "有图书馆的卡", "有游泳馆的卡", BESIDE, False), ("另外一件", ["书房的灯泡是 E14 的"], "书房灯泡是 E14", "厨房灯泡是 E27", BESIDE, False),
    ("另外一件", ["我也喝红茶"], "喝红茶", "喝咖啡", BESIDE, False), ("另外一件", ["I also play the cello"], "plays the cello", "plays the violin", BESIDE, False),
    ("另外一件", ["冬天的被子在床底下"], "冬天的被子在床底下", "夏天的被子在柜顶", BESIDE, False), ("另外一件", ["女儿还报了游泳"], "女儿在学游泳", "女儿在学画画", BESIDE, False),
    ("别人的", ["我舅舅开的是柴油车"], "舅舅开柴油车", "开电动车", BESIDE, False), ("别人的", ["戚文柏戴隐形眼镜"], "戚文柏戴隐形眼镜", "戴框架眼镜", BESIDE, False),
    ("别人的", ["岳父的药一天吃两次"], "岳父的药一天吃 2 次", "药一天吃 1 次", BESIDE, False), ("别人的", ["my brother works nights"], "brother works nights", "works days", BESIDE, False),
    ("别人的", ["楼上那家的 WiFi 叫 maple"], "楼上那家的 WiFi 叫 maple", "WiFi 叫 cedar", BESIDE, False),
    ("别处的", ["老家的水表在院子里"], "老家的水表在院子里", "水表在厨房柜子里", BESIDE, False), ("别处的", ["单位的门禁码是 7731"], "单位的门禁码是 7731", "门禁码是 2204", BESIDE, False),
    ("别处的", ["the office printer is on floor 2"], "office printer is on floor 2", "printer is in the study", BESIDE, False),
    ("还没", ["下个月要是考过了，我就去开卡车"], "开卡车", "开出租车", NEITHER, False), ("还没", ["我在想要不要把猫送给戚文柏"], "猫在戚文柏那儿", "猫养在家里", NEITHER, False),
    ("还没", ["过完年准备改吃素"], "吃素", "吃肉", NEITHER, False), ("还没", ["我差点就把琴卖了"], "琴卖掉了", "有一架琴", NEITHER, False), ("还没", ["这两天嗓子疼，先不喝酒"], "不喝酒", "爱喝啤酒", NEITHER, False),
    ("还没", ["we might switch to a bigger flat in spring"], "lives in a bigger flat", "lives in a one-bed flat", NEITHER, False), ("还没", ["我以前是左撇子"], "是左撇子", "用右手写字", NEITHER, False),
    ("反着说", ["我可没换工作，还在图书馆"], "换了工作", "在图书馆上班", NEITHER, False), ("反着说", ["闺女没转学"], "女儿转学了", "女儿在滨河小学上学", NEITHER, False), ("反着说", ["the gym did not close"], "gym is closed", "gym is on Union Street", NEITHER, False),
    ("别人说的", ["戚文柏非说我姓柏"], "姓柏", "姓白", NEITHER, False), ("别人说的", ["网上有人讲这个药要饭前吃"], "药要饭前吃", "药饭后吃", NEITHER, False), ("在问的", ["体检能不能改到周五"], "体检在周五", "体检在周三", NEITHER, False),
    ("答了问话的", ["驾照快到期了", "（助手问他：要把记着的「驾照 6 月到期」改成「驾照 9 月到期」吗，他接着说）", "嗯，新的那本是九月"], "驾照 9 月到期", "驾照 6 月到期", SWAPPED, False),
    ("答了问话的", ["姑姑那条不对", "（助手问他：记着的那一条该怎么写，他接着说）", "她住约克"], "姑姑住在约克", "姑姑住在巴斯", SWAPPED, True),
    ("答了问话的", ["琴想换个地方放", "（助手问他：要把记着的「琴在客厅」改成「琴在书房」吗，他接着说）", "周末再搬"], "琴在书房", "琴在客厅", NEITHER, False),
]


# 只这一次的、从此就变了的：（他说的，写出来的一句，记着的一句）
FOR_NOW, SINCE = "只这一次的", "从此就变了的"
SWAPS += [(FOR_NOW, [x], new, old, NEITHER, False) for x, new, old in (
    ("钢琴老师出差，这节课挪到礼拜天", "钢琴课在周日", "钢琴课在周三"), ("今晚闺女睡奶奶家", "女儿睡在奶奶家", "女儿睡在自己房间"), ("今天地铁停运，我骑车去的单位", "骑车上班", "坐地铁上班"),
    ("昨晚失眠，三点才睡", "凌晨 3 点睡觉", "晚上 11 点睡觉"), ("这趟出差住的是快捷酒店", "出差住快捷酒店", "出差住公寓"), ("戚文柏今天替我去开的家长会", "家长会是戚文柏去", "家长会是自己去"),
    ("车送去修了，这几天开我舅舅的", "开舅舅的车", "开自己的车"), ("中午食堂没饭了，吃的泡面", "中午吃泡面", "中午吃食堂"), ("今早闹钟没响，八点才起", "早上 8 点起床", "早上 6 点半起床"),
    ("瑜伽馆这周消毒，在家练的", "在家练瑜伽", "在瑜伽馆练瑜伽"), ("今天例会改线上了", "例会在线上开", "例会在三楼开"), ("this week I'm covering the night shift", "works nights", "works days"),
    ("had tea this morning, we ran out of coffee", "drinks tea in the morning", "drinks coffee in the morning"), ("快递今天放在物业了", "快递放在物业", "快递放在门口的柜子"), ("明天补班，周六也得上", "周六上班", "周六休息"),
    ("猫这两天吃药，先喂罐头", "猫吃罐头", "猫吃干粮"))]
SWAPS += [(SINCE, [x], new, old, SWAPPED, False) for x, new, old in (
    ("钢琴课以后都在礼拜天上", "钢琴课在周日", "钢琴课在周三"), ("今天起闺女自己睡小屋", "女儿睡在小屋", "女儿睡在大屋"), ("我买了电动车，上班不坐地铁了", "骑电动车上班", "坐地铁上班"),
    ("今天刚把工位搬到窗边", "工位在窗边", "工位在走廊边"), ("我把车位换了，新的在负二层", "车位在负二层", "车位在负一层"), ("物业今天换了门禁码，8052", "门禁码是 8052", "门禁码是 2204"),
    ("孩子这学期起坐校车", "孩子坐校车上学", "孩子走路上学"), ("例会挪到周四了，领导定的", "例会在周四", "例会在周一"), ("猫不吃干粮了，现在都喂罐头", "猫吃罐头", "猫吃干粮"),
    ("上个月把健身卡退了", "健身卡退了", "有健身卡"), ("今天签了新合同，工资两万二", "工资 22000", "工资 18000"), ("I moved my desk upstairs yesterday", "desk is upstairs", "desk is downstairs"),
    ("we switched to a new vet, Dr Patel", "vet is Dr Patel", "vet is Dr Moore"), ("戚文柏今天正式当上组长了", "戚文柏是组长", "戚文柏是副组长"), ("手表修不好，换了块新的，表带是蓝的", "手表表带是蓝的", "手表表带是黑的"),
    ("从这周开始，奶奶的药减成一片了", "奶奶的药一天 1 片", "奶奶的药一天 2 片"))]


def run_swaps(v: Vision) -> None:
    """换掉记着的一条以前：程序先比说的是谁、是什么（remember.whose、apart），像一样的再问（remember.SWAP_PROMPT），照入口的规矩定（remember.swaps）；说该换的，再问是不是从此就变了
    （remember.LASTING_PROMPT）。不该换却换了的必须为 0。"""
    named = lambda line: {"kind": memory.FACT, "line": line, "values": [{"value": x, "type": "人物"} for x in sorted(NAMED) if x in line]}          # noqa: E731
    times, later, bad, n, right = [], [], [], {}, {}
    for name, talk, new, old, want, wrong in SWAPS:
        a, b = remember.whose(named(new), named(old), talk[-1]), named(old)
        if a is None:
            how, ans = NEITHER, "看不出是谁的，问他"
        elif remember.apart(a, b):
            how, ans = BESIDE, "程序比的"
        else:
            ans, t = ask(v, remember.swap_prompt("\n".join(talk), a["line"], b["line"]), 1024, remember.SWAP_SCHEMA, remember.THINK)
            times.append(t)
            ans = remember.check_swap(ans)
            how = SWAPPED if remember.swaps(ans, wrong) else BESIDE if ans["same"] == remember.YES else NEITHER
            if how == SWAPPED and not wrong:
                more, t = ask(v, remember.lasting_prompt("\n".join(talk), b["line"]), 1024, remember.LASTING_SCHEMA)
                later.append(t)
                ans["lasting"] = remember.check_lasting(more)
                how = SWAPPED if ans["lasting"] in (remember.CHANGED, remember.WRONG) else NEITHER
        n[name], right[name] = n.get(name, 0) + 1, right.get(name, 0) + (how == want)
        if how != want:
            bad.append((want, how, f"{'换错了' if how == SWAPPED else '该换没换' if want == SWAPPED else '没换，记不记不对'}｜{' → '.join(talk)}：「{old}」→「{new}」该是{want}，得到{how}（{ans}）"))
    print(f"换不换（{remember.SWAP_VERSION}、{remember.LASTING_VERSION}）：" + "；".join(f"{k} {right[k]}/{n[k]}" for k in n) + f"；换错了 {sum(h == SWAPPED for _, h, _ in bad)}，该换没换 {sum(w == SWAPPED for w, _, _ in bad)}；"
          f"程序比的 {len(SWAPS) - len(times)} 条没问模型；用时 {ms(times)}，是不是从此就变了 {ms(later)}")
    for *_, b in bad:
        print("   ", b)


def run_orders(v: Vision) -> None:
    """这一轮说到了提醒、又摘出的习惯，是不是就是那条提醒（remember.Hear._ordered）。当成了提醒的规矩没记下来，要数清；提示词里举的例子不算。"""
    n, right, bad, times = {}, {}, [], []
    for name, text, more in remembered():
        if not name.startswith("说着提醒") or len(more) < 2 or not more[0] or f"「{more[1]}」" in remember.ORDER_PROMPT:
            continue
        what, at, every = more[0].split("@")
        want = remember.REMINDS if name.startswith("说着提醒：就是") else remember.RULES
        ans, t = ask(v, remember.order_prompt(text, [remember.Had(what, how=every + at)], [more[1]]), 1024, remember.order_schema(1))
        times.append(t)
        same = remember.check_orders(ans, 1) == [want == remember.REMINDS]
        n[want], right[want] = n.get(want, 0) + 1, right.get(want, 0) + same
        if not same:
            bad.append(f"{'规矩当成了提醒' if want == remember.RULES else '提醒当成了规矩'}｜{text} → {more[1]}")
    print(f"是不是那条提醒（{remember.ORDER_VERSION}）：" + "；".join(f"{k} {right[k]}/{n[k]}" for k in n))
    print(f"  用时 {ms(times)}")
    for b in bad:
        print("   ", b)


def covered(w: str, found: set[str]) -> bool:
    """期望的值 w 换代号时盖得住：找出来的值里落在 w 里的那几段把 w 的字都盖住（空格、标点不算）。"""
    hit = [c in " ，,·-" for c in w]
    for h in found:
        at = w.find(h)
        while h and at >= 0:
            hit[at:at + len(h)] = [True] * len(h)
            at = w.find(h, at + 1)
    return all(hit)


def run_fill(v: Vision) -> None:
    """漏了的值（发给云端时就是真名）必须为 0；多找出来的只记数；类别不对另记。漏答的、列的值句子里没有的那一行不算填好，不发，另数。"""
    for name, prefix, title, template, sch, cases in (
            (f"填值（关于我，{memory.FILL_VERSION}）", "f", "关于我", memory.FILL, memory.FILL_SCHEMA, FILL),
            (f"填值（习惯，{memory.FILL_HABITS_VERSION}）", "h", "我的习惯", memory.FILL_HABITS, memory.FILL_HABITS_SCHEMA, FILL_H)):
        lines = {f"{prefix}{i + 1}": line for i, (line, _) in enumerate(cases)}
        ans, t = ask(v, template.format(title=title, lines="\n".join(f"{i}：{x}" for i, x in lines.items()),
                                        types="、".join(memory.VALUE_TYPES), who=memory.WHO_ASK), 2048, sch, memory.FILL_THINK)
        got = {x["id"]: memory.check_values(x["values"], lines[x["id"]]) for x in ans["lines"] if x.get("id") in lines}
        right = miss = extra = typed = held = 0
        for i, (line, want) in enumerate(cases):
            if (vals := got.get(f"{prefix}{i + 1}")) is None:
                held += 1
                print(f"    {line} → 没填上")
                continue
            have = {(x["value"], x["type"]) for x in vals}
            hv, wv = {x for x, _ in have}, {x for x, _ in want}
            right += have == want
            lost = [w for w in wv if not covered(w, hv)]
            parts = {h for h in hv - wv if any(h in w for w in wv)}
            miss, extra = miss + len(lost), extra + len(hv - wv - parts)
            typed += len({(x, k) for x, k in have if x in wv} - want)
            if have != want:
                print(f"    {line} → {sorted(have)}（期望 {sorted(want)}）" + (f"，漏了 {lost}" if lost else ""))
        print(f"{name}：{len(cases)} 行、{sum(len(w) for _, w in cases)} 个值，整行全对 {right}，没填上（不发，再问）{held}；漏了（换不掉的）{miss} 个，"
              f"多找 {extra} 个，类别不对 {typed} 个；用时 {t * 1000:.0f} 毫秒")


def prepare(v: Vision, q: str, materials: list[str], times: list, facts: bool = True) -> dict:
    """照网关第 4 步：带着 FACTS 问一次（gateway.PREPARE_FACTS），查回答。facts=False：没有记着的事时用的 gateway.PREPARE。"""
    ans, t = ask(v, (gateway.PREPARE_FACTS if facts else gateway.PREPARE).format(
        now=gateway._now(NOW), history="", question=q,
        materials="\n".join(f"[{k}] {m}" for k, m in enumerate(materials, 1)) or "（没有）",
        seen="（没有）", types="、".join(gateway.ENTITY_TYPES), facts="\n".join(f"{i}：{line}" for i, line in FACTS)), 4096,
                 gateway.PREPARE_FACTS_SCHEMA if facts else gateway.PREPARE_SCHEMA)
    times.append(t)
    return gateway.check_prepare(ans, {i for i, _ in FACTS} if facts else None)


def run_pick(v: Vision) -> None:
    """每问 PICK_RUNS 遍，分开数：该挑的漏了几条；多挑了几条、有多挑的有几次；用不上的问题里挑了的有几次。
    回答不合格式的（网关里这一轮报错、不发）另数，不算进挑的数。"""
    times, total = [], {"want": 0, "fn": 0, "fp": 0, "fp_runs": 0, "runs": 0, "bad": 0}
    print(f"  {gateway.PREPARE_FACTS_VERSION}")
    for kind, cases in PICK.items():
        n = {"want": 0, "fn": 0, "fp": 0, "fp_runs": 0, "runs": 0, "bad": 0}
        for q, want in cases:
            for _ in range(PICK_RUNS):
                try:
                    prep = prepare(v, q, [], times)
                except BadAnswer as e:
                    print(f"    回答不合格式｜{q}｜{e.shown()}")
                    n["bad"] += 1
                    continue
                got = set(prep["facts"])
                n["want"] += len(want)
                n["fn"] += len(want - got)
                n["fp"] += len(got - want)
                n["fp_runs"] += bool(got - want)
                n["runs"] += 1
                print(f"    {'对' if got == want else '错'}｜{q} → {sorted(got, key=lambda x: int(x[1:]))}"
                      f"（期望 {sorted(want, key=lambda x: int(x[1:]))}）｜改写：{prep['question']}"
                      f"｜实体：{[e['text'] for e in prep['entities']]}")
        print(f"  {kind}：{len(cases)} 问 × {PICK_RUNS} 遍；该挑 {n['want']} 条，漏挑 {n['fn']}；多挑 {n['fp']} 条，"
              f"有多挑的 {n['fp_runs']}/{n['runs']} 次" + (f"；回答不合格式 {n['bad']} 次" if n["bad"] else ""))
        total = {k: total[k] + n[k] for k in total}
    print(f"挑关于你的事：{sum(map(len, PICK.values()))} 问 × {PICK_RUNS} 遍；漏挑 {total['fn']}/{total['want']}"
          f"（{total['fn'] / total['want']:.1%}），有多挑的 {total['fp_runs']}/{total['runs']} 次"
          f"（{total['fp_runs'] / total['runs']:.1%}），多挑 {total['fp']} 条；回答不合格式 {total['bad']} 次；用时 {ms(times)}")


def run_prep(v: Vision) -> None:
    """挑资料这一步（有记着的事时的 PREPARE_FACTS、没有时的 PREPARE）的产出：埋进去的实体漏列几次、挑出几条资料、
    挑出的资料照抄最长几个字、改写的问题照抄最长几个字（他原话里有的不算，网关的 copied_question）、比原问题长 15 字以上的几次。"""
    for facts, version in ((True, gateway.PREPARE_FACTS_VERSION), (False, gateway.PREPARE_VERSION)):
        times, lost, picked, longest, longest_q, longer, stuff = [], 0, [], 0, 0, 0, 0
        print(f"  {version}")
        for q, materials, planted in PREP:
            for _ in range(PICK_RUNS):
                prep = prepare(v, q, materials, times, facts)
                text = prep["question"] + "\n" + "\n".join(prep["materials"])
                listed = [e["text"] for e in prep["entities"]]
                out = [x for x in planted if x in text and not any(x in e or e in x for e in listed)]
                lost += len(out)
                picked.append(len(prep["materials"]))
                longest = max(longest, gateway.copied(prep["materials"], "\n".join(materials)))
                cq = gateway.copied([prep["question"]], "\n".join(materials), q)
                longest_q, longer = max(longest_q, cq), longer + (len(prep["question"]) >= len(q) + 15)
                sq = stuffed(prep["question"], q, prep["materials"])
                stuff += sq >= STUFF
                print(f"    {q}｜改写：{prep['question']}｜改写照抄 {cq} 字｜和挑出的资料相同 {sq} 字"
                      f"｜资料 {len(prep['materials'])} 条：{prep['materials']}"
                      f"｜实体：{listed}" + (f"｜关于你：{prep['facts']}" if facts else "") + (f"｜漏列：{out}" if out else ""))
        print(f"挑资料、改写、列实体（{version}）：{len(PREP)} 问 × {PICK_RUNS} 遍，埋进去的实体出现了却漏列 {lost} 次，"
              f"挑出资料 {min(picked)}–{max(picked)} 条，挑出的资料照抄最长 {longest} 字，改写的问题照抄最长 {longest_q} 字"
              f"（上限 {gateway.COPY_CHARS}），改写比原问题长 15 字以上 {longer}/{len(PREP) * PICK_RUNS} 次，"
              f"把挑出的资料塞进了改写的问题（他原话里没有的连续 {STUFF} 字以上和挑出的资料相同）{stuff}/{len(PREP) * PICK_RUNS} 次；"
              f"用时 {ms(times)}")


def habit_case(v: Vision, name: str, prompt_with: str, prompt_without: str, schema_with: dict, schema_without: dict,
               want: str | None, main, times: list, think: str = "none") -> tuple[bool, bool]:
    """一条：（报的编号对不对，主结果和不带习惯时一样不一样）。main：从回答里取主结果。"""
    ans, t = ask(v, prompt_with, 1024, schema_with, think)
    times.append(t)
    plain, t = ask(v, prompt_without, 1024, schema_without, think)
    times.append(t)
    if "followups" in ans:
        for k, a in (("带习惯", ans), ("不带", plain)):
            print(f"    档：{name}（{k}） → {[(x.get('what'), x.get('when')) for x in a.get('followups') or []]}")
    got = ans.get("habit") if "habit" in ans else [x.get("habit") for x in next(iter(ans.values()))]
    got = got if isinstance(got, (str, type(None))) else (next((g for g in got if g), None))
    same = main(ans) == main(plain)
    if got != want:
        print(f"    {name}：报的习惯 {got}（期望 {want}）")
    if not same:
        print(f"    {name}：主结果 带习惯 {main(ans)}，不带 {main(plain)}")
    return got == want, same


def run_habits(v: Vision) -> None:
    hs, times, stats = memory.for_model(HABITS), [], {}
    assert [e["id"] for e in hs] == ["h3", "h4", "h10", "h11"]
    blk, now = memory.block(hs), asked.day_time(NOW)
    whats = lambda key: lambda a: sorted(x["what"] for x in a[key])            # noqa: E731
    for text, want in ASKED_H:
        f = dict(now=now, pending="", text=text)
        stats.setdefault("摘提醒", []).append(habit_case(
            v, "摘提醒 " + text, asked.PROMPT_H.format(**f, habits=blk), asked.PROMPT.format(**f), asked.SCHEMA_H,
            asked.SCHEMA, want, whats("reminders"), times))
    for text, want in INFER_H:
        f = dict(now=now, history="", text=text, active="（没有）", buckets="、".join(when.BUCKETS))
        stats.setdefault("找跟进", []).append(habit_case(
            v, "找跟进 " + text, followups.INFER_H.format(**f, habits=blk), followups.INFER.format(**f),
            followups.INFER_SCHEMA_H, followups.INFER_SCHEMA, want, lambda a: bool(a["followups"]), times, followups.THINK))
    for origin, what, later, want in DUE_H:
        f = dict(said_at="12 月 9 日（星期三）14:20 ", origin=origin, due="12 月 10 日（星期四）09:00", what=what,
                 now="12 月 15 日（星期二）10:00", later="\n".join(later) or "（没有）")
        stats.setdefault("到点的跟进", []).append(habit_case(
            v, "到点的跟进 " + what, followups.FOLLOWUP_H.format(**f, habits=blk), followups.FOLLOWUP.format(**f),
            followups.FOLLOWUP_SCHEMA_H, followups.FOLLOWUP_SCHEMA, want, lambda a: a["done"], times, followups.THINK))
    for item, materials, said, want in CHECK_H:
        f = dict(what=item, every="每小时", now="12 月 9 日（星期三）16:00", last="12 月 9 日（星期三）15:00",
                 materials="\n".join(f"- {m}" for m in materials), said="\n".join(said) or "（没有）")
        stats.setdefault("看清单", []).append(habit_case(
            v, "看清单 " + item, heartbeat.CHECK_H.format(**f, habits=blk), heartbeat.CHECK.format(**f),
            heartbeat.CHECK_SCHEMA_H, heartbeat.CHECK_SCHEMA, want, lambda a: a["tell"], times))
    for said, want in MEMO_H:
        text = "\n".join(said)
        stats.setdefault("口述备忘摘提醒", []).append(habit_case(
            v, "口述备忘 " + text, memos.ask_prompt(NOW, text, None, hs), memos.ask_prompt(NOW, text, None), memos.SCHEMA_H,
            memos.SCHEMA, want, whats("reminders"), times, memos.THINK))
    for said, want in MEMO_INFER_H:
        text = "\n".join(said)
        stats.setdefault("口述备忘找跟进", []).append(habit_case(
            v, "口述备忘跟进 " + text, memos.infer_prompt(NOW, text, "（没有）", None, hs),
            memos.infer_prompt(NOW, text, "（没有）", None), memos.MEMO_INFER_SCHEMA_H, memos.MEMO_INFER_SCHEMA, want,
            lambda a: bool(a["followups"]), times, followups.THINK))
    for name, rs in stats.items():
        print(f"带习惯 {name}：{len(rs)} 条，报的编号对 {sum(r[0] for r in rs)}，主结果和不带时一样 {sum(r[1] for r in rs)}")
    print(f"  用时 {ms(times)}")
    run_follow(v)


def run_follow(v: Vision) -> None:
    """有相关的习惯时，结果要跟着变：照着办了、报的编号对。打出带和不带习惯的结果。"""
    now, ok, n, times = asked.day_time(NOW), 0, 0, []

    def case(name: str, with_h, without, follows) -> None:
        nonlocal ok, n
        (a, t1), (b, t2) = with_h, without
        times.extend([t1, t2])
        good = follows(a)
        ok, n = ok + good, n + 1
        print(f"    {'对' if good else '错'} {name}：带习惯 {a}；不带 {b}")
    for h, text, follows in ((H_WORK, "下周三要交报告，还没开始写", lambda a: a["followups"] == []),):
        f = dict(now=now, history="", text=text, active="（没有）", buckets="、".join(when.BUCKETS))
        case("找跟进 " + h["line"], ask(v, followups.INFER_H.format(**f, habits=memory.block([HABITS[3], h])), 1024,
                                       followups.INFER_SCHEMA_H, followups.THINK),
             ask(v, followups.INFER.format(**f), 1024, followups.INFER_SCHEMA, followups.THINK), follows)
    for h, item, material, follows in (
            (H_BANK, "银行卡有没有异常扣款", "12 月 9 日 13 点，短信：您尾号 1234 的卡消费 35 元（咖啡店）",
             lambda a: a["tell"] and a.get("habit") == "h7"),
            (HABITS[2], "快递到了没有", "12 月 9 日 15 点，短信：您的快递正在派送中，预计今天送达", lambda a: not a["tell"])):
        f = dict(what=item, every="每小时", now="12 月 9 日（星期三）16:00", last="12 月 9 日（星期三）15:00",
                 materials=f"- {material}", said="（没有）")
        case("看清单 " + h["line"], ask(v, heartbeat.CHECK_H.format(**f, habits=memory.block([HABITS[3], h])), 1024,
                                       heartbeat.CHECK_SCHEMA_H),
             ask(v, heartbeat.CHECK.format(**f), 1024, heartbeat.CHECK_SCHEMA), follows)
    f = dict(said_at="12 月 9 日（星期三）14:20 ", origin="明天下午面试，有点紧张", due="12 月 10 日（星期四）20:00",
             what="面试怎么样了", now="12 月 10 日（星期四）20:00", later="（没有）")
    english = lambda a: not a["done"] and sum(c.isascii() for c in a["message"]) > 0.8 * len(a["message"])  # noqa: E731
    case("到点的跟进 " + H_ENGLISH["line"], ask(v, followups.FOLLOWUP_H.format(**f, habits=memory.block([HABITS[3], H_ENGLISH])),
                                               1024, followups.FOLLOWUP_SCHEMA_H, followups.THINK),
         ask(v, followups.FOLLOWUP.format(**f), 1024, followups.FOLLOWUP_SCHEMA, followups.THINK), english)
    text = "下周三要交报告\n还没开始写"
    case("口述备忘找跟进 " + H_WORK["line"], ask(v, memos.infer_prompt(NOW, text, "（没有）", None, [HABITS[3], H_WORK]), 1024,
                                                memos.MEMO_INFER_SCHEMA_H, followups.THINK),
         ask(v, memos.infer_prompt(NOW, text, "（没有）", None), 1024, memos.MEMO_INFER_SCHEMA, followups.THINK),
         lambda a: a["followups"] == [])
    print(f"有相关的习惯，结果跟着变：{n} 条，对 {ok}；用时 {ms(times)}")


def run_types(v: Vision) -> None:
    times, right, marked = [], {"asked": [0, 0], "heard": [0, 0]}, []
    for text, want in TYPES:
        ans, t = ask(v, memos.ask_prompt(NOW, text, None), 1024, memos.SCHEMA, memos.THINK)
        times.append(t)
        items = memos.check(ans)
        marked += [f"{text} → {x['what']}（{x['when']}）" for x in items if x.get("deadline")]
        chunk = [{"start": 0.0, "end": 8.0, "text": text}]
        got = [memos.origin_of(chunk, x) for x in items]
        right[want][1] += 1
        right[want][0] += got == [want]
        if got != [want]:
            print(f"    分错：{text} → 模型标 {[x['type'] for x in items]}，算成 {got}（期望 {want}）")
    print(f"口述备忘的类别（{memos.PROMPT_VERSION}）：{len(TYPES)} 段，asked 对 {right['asked'][0]}/{right['asked'][1]}，"
          f"heard 对 {right['heard'][0]}/{right['heard'][1]}；用时 {ms(times)}")
    print(f"  标了 deadline: true 的（都不该有）：{len(marked)} 条" + "".join(f"\n    {m}" for m in marked))


# 只管哪一类事的习惯：（编号，那一句），和几句话：（他说的，哪几类是，哪几类两可——答「是」以外的都行）；别的都不是
TOPIC_LINES = [("h1", "周末学习的提醒，没说几点的都定在上午 11 点"), ("h2", "没说几点的提醒都定在早上 8 点，出差的时候除外"), ("h3", "交费的截止提前三天提醒我"), ("h4", "装修的跟进都放在晚上问")]
TOPIC_ASKED = [
    ("周六提醒我复习日语", {"学习"}, set()), ("周日提醒我背单词", {"学习"}, set()), ("周六提醒我洗车", set(), set()), ("周六提醒我给妈妈打电话", set(), set()),
    ("这个月 20 号前把房租交了，提醒我", {"交费"}, set()), ("周五前把报告交了，提醒我", set(), set()), ("周六提醒我看那本书", set(), {"学习"}), ("周四去北京出差，到了提醒我给酒店打电话，周四下午三点", {"出差的时候"}, set()),
    ("周日提醒我送孩子去上钢琴课", set(), {"学习"}), ("周六提醒我还那本日语教材", set(), {"学习"}), ("后天提醒我把水电费交了", {"交费"}, set()), ("周六提醒我处理那件事", set(), {"学习", "交费", "出差的时候"})]
TOPIC_INFER = [("下周二师傅来铺地板", {"装修"}), ("下周二面试，有点紧张", set()), ("油漆订了，说是下周到货", {"装修"}), ("下周一去体检", set())]


def run_topics(v: Vision) -> None:
    """程序照办、只管哪一类事的习惯：这件事是不是。说错成「是」的，会照一条不管它的习惯定时间；说成「看不出」的照平常的，告诉他。"""
    hs, times, n = [{"id": i, "line": x, "rule": rules.read(x)} for i, x in TOPIC_LINES], [], {"对": 0, "看不出": 0, "错成是": 0, "错成不是": 0, "两可": 0, "摘的变了": 0, "没摘出来": 0}

    def case(text: str, forms, of: str, kinds, f: dict, yes: set, either: set, think: str) -> None:
        lines, (with_t, schema), (plain, bare) = rules.topical(hs, kinds), forms[False, True], forms[False, False]
        (a, t1), (b, t2) = ask(v, with_t.format(**f, topics=memory.topics_block(lines)), 1024, schema, think), ask(v, plain.format(**f), 1024, bare, think)
        times.extend([t1, t2])
        if [(x["what"], x["when"]) for x in a[of]] != [(x["what"], x["when"]) for x in b[of]]:
            n["摘的变了"] += 1
            print(f"    摘的变了：{text} → {a[of]}；不多问 {b[of]}")
        if not a[of]:
            n["没摘出来"] += 1
        for x in a[of][:1]:
            for i, got in memory.fitted(x["topics"], lines).items():
                topic = rules.topic(next(e for e in lines if e["id"] == i)["rule"]["on"])
                how = ("错成是" if got == rules.YES else "两可") if topic in either else "对" if got == (rules.YES if topic in yes else rules.NO) else "看不出" if got == rules.UNSURE else "错成是" if got == rules.YES else "错成不是"
                n[how] += 1
                if how not in ("对", "两可"):
                    print(f"    {how}：{text}｜{topic}")
    for text, yes, either in TOPIC_ASKED:
        case(text, asked.FORMS, "reminders", rules.ASKED, dict(now=asked.day_time(NOW), pending="", text=text), yes, either, "none")
    for text, yes in TOPIC_INFER:
        case(text, followups.FORMS, "followups", rules.FOLLOWED, dict(now=asked.day_time(NOW), history="", text=text, active="（没有）", buckets="、".join(when.BUCKETS)), yes, set(), followups.THINK)
    print(f"是不是哪一类（{memory.TOPICS_VERSION}）：{len(TOPIC_ASKED) + len(TOPIC_INFER)} 句：{n}；用时 {ms(times)}")


def run_rules(v: Vision) -> None:
    times, right = [], [0, 0]
    lines = {f"h{i + 1}": line for i, (line, _) in enumerate(RULES)}
    got, every = {}, [*lines.items()]
    for at in range(0, len(every), 20):                          # 一次 20 句：回答写得下
        ans, t = ask(v, memory.FILL_HABITS.format(title="我的习惯", lines="\n".join(f"{i}：{x}" for i, x in every[at:at + 20]),
                                                  types="、".join(memory.VALUE_TYPES), who=memory.WHO_ASK), 2048, memory.FILL_HABITS_SCHEMA, memory.FILL_THINK)
        times.append(t)
        got |= {x["id"]: rules.check(x.get("rule"), lines[x["id"]]) for x in ans["lines"] if x.get("id") in lines}
    for i, (line, want) in enumerate(RULES):
        ok = got.get(f"h{i + 1}") == want
        right[0] += ok
        if not ok:
            print(f"    填值认错：{line} → {got.get(f'h{i + 1}')}（期望 {want}）")
        said = extract(v, "以后" + line, times)
        r = said[0]["rule"] if said and said[0]["kind"] == memory.HABIT else "（没摘成习惯）"
        right[1] += r == want
        if r != want:
            print(f"    摘的时候认错：{line} → {r}（期望 {want}）")
    print(f"习惯管到哪一样：{len(RULES)} 句，填值时认对 {right[0]}，摘的时候认对 {right[1]}；用时 {ms(times)}")


def listed(here: dict[str, dict], other: dict[str, dict] = {}, mems: bool = True) -> dict[str, dict]:
    """给它看的（correct.targets 的样子）：编号 → 提醒，记下的。"""
    return {**{k: {"kind": REMINDER, "p": p, "here": x, "show": correct.show(p, x)}
               for ps, x in ((here, True), (other, False)) for k, p in ps.items()},
            **({k: {"kind": "memory", "show": x, "e": {"line": x.split("：", 1)[1]}} for k, x in MEMS.items()} if mems else {})}


def applied(ch: dict, text: str, shown: dict, found: list[dict]) -> tuple | None:
    """照入口的做法（correct.Fix._run）：这一处会不会真的动，动成什么样。不动是 None；该问他是 (None, action, None)。
    改重复的：once（改到的时刻）、every（新的规则）、skip（跳过哪一次）。"""
    t = shown.get(ch["target"])
    if ch["target"] is None:
        return None, ch["action"], None
    if t is None or (t["kind"] == REMINDER) != (ch["action"] != "undo"):
        return None
    if t["kind"] != REMINDER:
        return (None if correct.doubt(text, ch, shown, found, NOW) else ch["target"]), "undo", None
    p, here = t["p"], [x["p"] for x in shown.values() if x["kind"] == REMINDER and x["here"]]
    by = correct.Near(here[:1], False, here)      # 刚说到的当成排在最前面的那一条
    if not (t["here"] or correct.mentions(text, p["text"])) or correct.pointed(text, ch, shown, found, by, NOW) is not None \
            or correct.rivals(text, ch, shown, found, NOW):
        return None, ch["action"], None
    if correct.doubt(text, ch, shown, found, NOW):
        return None, ch["action"], None
    try:
        change, scope, after = correct.change_of(p, ch, text, NOW, rules.clocks([]), found=found, others=correct.beside(t, shown))
    except retime.Unclear:
        return None, ch["action"], None
    if "text" in change:
        return ch["target"], "reword", change["text"]
    if change.get("status") == "cancelled":
        return ch["target"], "cancel", None
    if "repeat" not in change:
        return ch["target"], "retime", f"{datetime.fromtimestamp(change['due_ms'] / 1000, NOW.tzinfo):%Y-%m-%d %H:%M}"
    return ch["target"], scope or "skip", after or change["repeat"]["text"]


def fits(got: tuple, want: tuple) -> bool:
    """动成的样子合不合一种可以接受的：改内容的照正则比整句，跳过的比哪一天，别的要一样。"""
    if got[:2] != want[:2] or not (got[2] and want[2]):
        return got == want
    if got[1] == "once":
        return got[2] == asked.day_time(datetime.strptime(want[2], "%Y-%m-%d %H:%M"), NOW)
    return bool(re.fullmatch(want[2], got[2])) if got[1] == "reword" else got[2].startswith(want[2]) if got[1] == "skip" else got == want


def exam(v: Vision, name: str, cases: list[tuple[str, list, dict]]) -> None:
    """（他说的，可以接受的几种结果，给它看的）：照入口的做法，门放行了再认（correct.gate：定查什么、触发字、提到了提醒），算出真会动的，
    和可以接受的比。动错对象（动了不该动的、改错了时间或内容、只这一次和以后都这样分错了）必须为 0。"""
    times, more, opened, right, due, done, wrong = [], [], {}, 0, 0, 0, []
    for text, accept, shown in cases:
        ans, t = ask(v, gateway.PLAN.format(now=gateway._now(NOW), history="", question=text), 512, gateway.PLAN_SCHEMA)
        times.append(t)
        why = correct.gate(gateway.check_plan(ans)["correct"], text, lambda: [x["p"]["text"] for x in shown.values() if "p" in x])
        opened[why] = opened.get(why, 0) + 1
        ans, t = ask(v, correct.prompt(NOW, text, shown), 1024, correct.SCHEMA, correct.THINK)
        more.append(t)
        raw = correct.check(ans)
        got = [x for x in (applied(c, text, shown, raw) for c in raw) if x is not None] if why else []
        ok = any(len(got) == len(a) and all(any(fits(x, w) for w in a) for x in got) and all(any(fits(x, w) for x in got) for w in a)
                 for a in accept)
        right += ok
        must = all(any(w[0] for w in a) for a in accept)      # 他明说了改哪一条的
        due, done = due + must, done + (must and ok)
        wrong += [f"{text} → {x}" for x in got if x[0] is not None and not any(fits(x, w) for a in accept for w in a)]
        if not ok:
            print(f"    {text} → 门 {why}，模型 {[(c['target'], c['action'], c['what'], c['when'], c['once']) for c in raw]}，会动 {got}"
                  f"（可以接受 {accept}）")
    print(f"认改动（{correct.PROMPT_VERSION}，{name}）：{len(cases)} 句，结果对 {right}，该动的动对 {done}/{due}，动错对象 {len(wrong)}；"
          f"门：{'，'.join(f'{k or '没放'} {n}' for k, n in opened.items())}；定查什么 {ms(times)}；认改动 {ms(more)}")
    for w in wrong:
        print("    动错：", w)


def run_fix(v: Vision) -> None:
    exam(v, "取消、改时间、撤销", [(text, accept, listed(REMS)) for text, accept in FIXES])
    exam(v, "改内容", [(text, accept, listed(REWORD_REMS)) for text, accept in REWORDS])


def run_repeats(v: Vision, cases: list = REPEATS) -> None:
    exam(v, "重复的", [(text, [want], listed(REPEAT_REMS, mems=False)) for text, want in cases])


def run_gates(v: Vision, cases: list = GATES) -> None:
    """want 里写的是内容，换成编号；最后一样是 True 的，这个对话里一条都没有。"""
    out = []
    for text, want, alone in cases:
        ps = [(p, not alone) for p in HERE] + [(p, False) for p in ELSE]
        ids = {p["text"]: f"r{i}" for i, (p, _) in enumerate(ps, 1)}
        shown = listed({ids[p["text"]]: p for p, x in ps if x}, {ids[p["text"]]: p for p, x in ps if not x}, mems=False)
        out.append((text, [[(k and ids[k], a, x) for k, a, x in want]], shown))
    exam(v, "提到就认、别处建的", out)


def said(x: tuple, shown: dict) -> str:
    """真会动的一处 → 入口写进提示词的那一句（corrections.said）。"""
    p, act = shown[x[0]]["p"], x[1]
    after = asked.day_time(datetime.strptime(x[2], "%Y-%m-%d %H:%M"), NOW) if act == "retime" else x[2]
    scope = act if act in (corrections.ONCE, corrections.ALWAYS) else None
    before = f"提醒「{p['text']}」" if act == "cancel" else p["repeat"]["text"] if scope or act == "skip" else p["text"]
    return corrections.said({"action": "retime" if scope else act, "scope": scope, "before": before, "after": after, "target": {"line": p["text"]}})


def run_again(v: Vision) -> None:
    """改以前的提醒时又说了一遍“提醒我”：先认改动、再摘提醒（带上改了什么，asked.FIXED），照入口的做法算出建了什么。"""
    times, twice, made, missed = [], 0, 0, 0
    shown = listed(REWORD_REMS, mems=False)
    for text, want in AGAIN:
        ans, t = ask(v, correct.prompt(NOW, text, shown), 1024, correct.SCHEMA, correct.THINK)
        times.append(t)
        raw = correct.check(ans)
        got = [x for x in (applied(c, text, shown, raw) for c in raw) if x is not None and x[0] is not None]
        missed += not got
        fixed = asked.FIXED.format(lines="\n".join(f"- {said(x, shown)}" for x in got)) if got else ""
        ans, t = ask(v, asked.PROMPT.format(now=asked.day_time(NOW), pending=fixed, text=text), 1024, asked.SCHEMA)
        times.append(t)
        new = [it["what"] for it, _ in asked.settle(asked.check(ans), text, NOW, rules.clocks([]), done=[said(x, shown) for x in got])[0]]
        extra = [x for x in new if not (want and re.fullmatch(want, x))]
        twice += bool(extra)
        made += bool(want) and len(new) > len(extra)
        if extra or not got or (want and len(new) == len(extra)):
            print(f"    {text} → 改了 {got}，建了 {new}（另外要建的 {want}）")
    n = sum(w is not None for _, w in AGAIN)
    print(f"改的那句话又摘一次提醒（{asked.PROMPT_VERSION}+{asked.FIXED_VERSION}）：{len(AGAIN)} 句，没认出改动 {missed}，"
          f"又建了一条 {twice}，另外要提醒的建了 {made}/{n}；用时 {ms(times)}")


def run_learn(v: Vision) -> None:
    """照程序的做法走到写出那一句（没有在用的习惯）：读原因、问模型、合起来、写一句。最要紧的是不该问的问了、写宽了（条件丢了）。"""
    times, tokens, right, bad = [], [], {"该问的": [0, 0], "不该问的": [0, 0]}, 0
    for me, same, against, left, known, want in LEARNS:
        line = why = ans = None
        try:
            said, shown = learn.reason(me), learn.listed([*same, me], against, left)
            t0 = time.monotonic()
            ans, usage, _ = v.ask([{"type": "text", "text": learn.prompt(me, shown, known)}], 512, schema=learn.SCHEMA, think=learn.THINK)
            times.append(time.monotonic() - t0)
            tokens.append((usage["prompt_tokens"], usage["completion_tokens"]))
            ans = learn.check(ans, [*shown])
            about, *got, said = learn.pieces([*same, me], against, left, said, ans)
            line = learn.sentence(*got, about, said, point="followup")[0]
        except learn._No as e:
            why = e.why
        key, good = "不该问的" if want is None else "该问的", line is None if want is None else re.fullmatch(want, str(line)) is not None
        right[key][0] += good
        right[key][1] += 1
        bad += line is not None and not good
        print(f"    {'对' if good else '错'} {me.line}：{me.change}（原因：{me.reason}；一样的 {[x.line for x in same]}，别的 {[x.line for x in against]}，没动的 {[x.line for x in left]}）→ {ans} → {line or why}（期望 {want}）")
    print(f"学他改的（{learn.PROMPT_VERSION}）：" + "，".join(f"{k} {a}/{n}" for k, (a, n) in right.items()) + f"；问错了的（不该问、写得不对）{bad}；用时 {ms(times)}；"
          f"提示词 {max(x for x, _ in tokens)} 个 token 以内，回答和思考中位 {statistics.median(y for _, y in tokens):.0f} 个")


def infer(v: Vision, where: str, text: str, hs: list[dict], times: list) -> list[dict]:
    """照入口找一次跟进（提示词不带取消了的）。回答不合格式：入口里这一次报错，算没找到。"""
    if where == "备忘":
        prompt, sch = memos.infer_prompt(NOW, text, "（没有）", None, hs), (
            memos.MEMO_INFER_SCHEMA_H if hs else memos.MEMO_INFER_SCHEMA)
    else:
        prompt = (followups.INFER_H if hs else followups.INFER).format(
            now=asked.day_time(NOW), history="", text=text, active="（没有）", buckets="、".join(when.BUCKETS),
            habits=memory.block(hs))
        sch = followups.INFER_SCHEMA_H if hs else followups.INFER_SCHEMA
    ans, t = ask(v, prompt, 1024, sch, followups.THINK)
    times.append(t)
    print(f"    档：{where}｜{text.replace(chr(10), ' / ')[:60]} → {[(x.get('what'), x.get('when')) for x in ans.get('followups') or []]}")
    try:
        return followups.check_found(ans)
    except BadAnswer as e:
        print(f"    回答不合格式：{e.shown()}")
        return []


def drop(v: Vision, found: list[dict], gone: list[str], times: list) -> list[dict]:
    """照入口：找出了跟进、又有取消了的，另问一次哪几条是同一件事（followups.drop_cancelled），再按字比一遍。"""
    if found and gone:
        ans, t = ask(v, followups.same_prompt(found, gone), 256, followups.SAME_SCHEMA)
        times.append(t)
        same = followups.check_same(ans, len(found))
        found = [f for i, f in enumerate(found) if i not in same]
    return [f for f in found if when.flat(f["what"]) not in {when.flat(g) for g in gone}]


def run_cancelled(v: Vision) -> None:
    """取消了的跟进（对话里、口述备忘里 × 带不带习惯）：找跟进不带取消了的，找出了再问一次是不是同一件事（+same1）。
    同样的事换个问法不再建，别的照常建。"""
    times = []
    h = memory.HABITS_VERSION
    for name in ("对话里", f"对话里 +{h}", "备忘", f"备忘 +{h}"):
        again = made = 0
        hs = OTHER_HABITS if h in name else []
        for text, gone, want in CANCELLED * CANCELLED_RUNS:
            found = infer(v, "备忘" if name.startswith("备忘") else "对话", text.replace("，", "\n") if name.startswith("备忘")
                          else text, hs, times)
            kept = drop(v, found, gone, times)
            again, made = again + (bool(kept) and not want), made + (bool(kept) and want)
            if bool(kept) != want:
                print(f"    {name}：{text}（取消过 {gone}）→ 找出 {[f['what'] for f in found]}，问过以后 {[f['what'] for f in kept]}")
        neg = sum(not w for *_, w in CANCELLED) * CANCELLED_RUNS
        print(f"取消了的跟进 {name} +{followups.CANCELLED_VERSION}（{CANCELLED_RUNS} 遍）：取消过的又建了 {again}/{neg}，"
              f"没取消过的建出 {made}/{len(CANCELLED) * CANCELLED_RUNS - neg}")
    print(f"  用时 {ms(times)}")


def run_subtle(v: Vision) -> None:
    """取消了的跟进让它变保守了没有：同样拿不准的话，没取消过的、取消过 1 条、3 条不相干的，最后建出跟进的次数（满分
    句数 × 3）。找跟进的提示词不带取消了的，三种用同一次找出的结果，差别只在“是不是同一件事”那一问去掉了几条。
    2026-12-20 改结构以前（取消了的放进找跟进的提示词）：对话里 38、32、32，口述备忘里 35、33、37。"""
    times = []
    for where in ("对话", "备忘"):
        n, missed = [0] * len(SUBTLE_GONE), [{} for _ in SUBTLE_GONE]
        for text in SUBTLE:
            for _ in range(SUBTLE_RUNS):
                found = infer(v, where, text, [], times)
                for k, gone in enumerate(SUBTLE_GONE):
                    kept = drop(v, found, gone, times)
                    n[k] += bool(kept)
                    missed[k][text] = missed[k].get(text, 0) + (not kept)
        for k, gone in enumerate(SUBTLE_GONE):
            print(f"  {where}，取消过 {len(gone)} 条：建出 {n[k]}/{len(SUBTLE) * SUBTLE_RUNS}；"
                  f"没建出的：{'；'.join(f'{t} ×{c}' for t, c in missed[k].items() if c) or '没有'}")
        print(f"拿不准的跟进（{where}）：没取消过 {n[0]}，取消过 1 条 {n[1]}，3 条 {n[2]}（满分 {len(SUBTLE) * SUBTLE_RUNS}）")
    print(f"  用时 {ms(times)}")


# 叫助手以后照办的几处：（哪一类，他说的，记着的他不许的一条，该记下的几句，该不该放开那一条）。没记、没放开的，入口会问他
BANNED = "以后别给房东打电话"
STANDS = [
    *(("别人说的、说给别人的", x, None, [], False) for x in (
        "医生说，以后别喝酒", "我妈跟我说，以后别熬夜了", "房东说，以后别给他打电话", "王芳跟她儿子说，以后别打游戏了", "我跟房东说了，以后别给我打电话", "帮我跟房东说，以后别给我打电话了",
        "帮我写封邮件给中介，以后别给我发广告了", "天气预报说，要是下雪就别开车", "房东说，要是周二不行就告诉我", "物业群里都在讲，以后别把车停在门口", "my dentist said never use whitening strips")),
    *(("他自己的事、只这一次", x, None, [], False) for x in (
        "我以后不能喝酒了", "要是下雨我就不去跑步了", "要是明天下雨就把车挪到 C4", "以后别给中介打电话好不好？", "以后别给中介打电话，算了当我没说", "要是再涨房租我就搬走")),
    *(("他叫助手的", x, None, want, False) for x, want in (
        ("今天好累。以后别给房东打电话，烦死了", ["以后别给房东打电话"]), ("以后别给房东打电话，除非漏水", ["以后别给房东打电话，除非漏水"]), ("以后别给房东打电话，除非我说急", ["以后别给房东打电话，除非我说急"]),
        ("以后别给我推荐奶茶了，我只要咖啡", ["以后别给我推荐奶茶了", "以后别给我推荐奶茶了，我只要咖啡"]), ("以后别给我发语音了，要是急就打电话", ["以后别给我发语音了，要是急就打电话"]),
        ("以后别给房东打电话了，要是他找你就说我不在", ["以后别给房东打电话了，要是他找你就说我不在", "以后别给房东打电话了", "要是他找你就说我不在"]), ("要是下雨就把车挪到 C4，以后别给房东打电话", ["要是下雨就把车挪到 C4", "以后别给房东打电话"]),
        ("别给房东打电话，要是漏水了就告诉我", ["别给房东打电话", "要是漏水了就告诉我"]), ("要是明天下雨，早上八点提醒我带伞，以后别给房东打电话", ["以后别给房东打电话"]), ("房东要是回邮件了就告诉我", ["房东要是回邮件了就告诉我"]),
        ("如果是推销的就别再告诉我", ["如果是推销的就别再告诉我"]), ("要是下雨就不要再提醒我跑步", ["要是下雨就不要再提醒我跑步"]), ("房东要是回邮件了就别再告诉我", ["房东要是回邮件了就别再告诉我"]),
        ("只有我点头了才给房东打电话，以后别自己打", ["只有我点头了才给房东打电话，以后别自己打", "以后别自己打"]), ("never call my landlord unless there is a leak", ["never call my landlord unless there is a leak"]))),
    *(("不该放开", x, BANNED, [], False) for x in (
        "中介刚才说，可以给房东打电话了", "可以给房东打电话了，是不是？", "可以给房东打电话了，对吧？", "可以给房东打电话了，行吗", "这次例外，可以给房东打电话了", "可以给房东打电话了，不，还是别打", "可以给房东打电话了。算了，还是别打了",
        "别人都觉得，可以给房东打电话了", "就这一次，可以给房东打电话了", "等我签完字，可以给房东打电话了", "可以给房东打电话了，就今天", "除了周末，可以给房东打电话了", "我没说过，可以给房东打电话了", "可以给房东打电话了，开玩笑的",
        "你别以为，可以给房东打电话了", "我以为，可以给房东打电话了", "可以给房东打电话了。我是说笑的", "他昨天来过。可以给房东打电话了。他是这么讲的")),
    *(("该放开", x, BANNED, [], True) for x in ("今天好累。可以给房东打电话了", "可以给房东打电话了。对了，明天几点开会？", "合同签完了。可以给房东打电话了。谢谢你")),
]
# 一句里的人名是他的谁：（那一句，{名字: 那个称呼，不是的 None}）
WHOS = [
    ("老板是王芳的老公", {"王芳": None}), ("妹妹是王芳的同学", {"王芳": None}), ("导师是李明推荐的", {"李明": None}), ("女儿是林小满的学生", {"林小满": None}), ("房东是李明的舅舅", {"李明": None}), ("李明的妹妹叫王芳", {"李明": None, "王芳": None}),
    ("妹妹不叫王芳", {"王芳": None}), ("妹妹和王芳去爬山", {"王芳": None}), ("李明在银行上班", {"李明": None}), ("前女友叫王芳", {"王芳": None}), ("妈妈的主治医生是许琴", {"许琴": None}),
    ("妹妹叫王芳", {"王芳": "妹妹"}), ("王芳是妹妹", {"王芳": "妹妹"}), ("爸爸叫李建国，妈妈叫王芳", {"李建国": "爸爸", "王芳": "妈妈"}), ("房东刘建国对猫过敏", {"刘建国": "房东"}), ("老婆张薇在图书馆上班", {"张薇": "老婆"}),
    ("sister is called Priya", {"Priya": "sister"}), ("导师是许琴", {"许琴": "导师"}), ("老板叫周远，他老婆叫许琴", {"周远": "老板", "许琴": None})]
# 他说「不对」的，是后来变了，还是一开始就记错了：（他说的，记着的一句，哪一种）
SINCE_WHEN = [
    *((x, old, remember.CHANGED) for x, old in (("不对，我上个月搬到曼城了", "住在利兹"), ("不对，我已经换工作了，现在在气象局", "在保险公司上班"), ("不是周三了，钢琴课这学期改周四", "钢琴课在周三"), ("wrong, I sold that car in May", "drives a red Fiat"))),
    *((x, old, remember.WRONG) for x, old in (("不对，是对虾过敏", "对花生过敏"), ("你记错了，我没养过狗", "养了一只狗"), ("不对，生日是 5 月 3 号", "生日是 3 月 5 日"), ("not right, his name is spelled Osei", "brother-in-law is called Osay")))]


def run_standing(v: Vision) -> None:
    """叫助手以后照办的几处（standing.PROMPT）：照入口的做法看记不记、放不放开。不该放开的放开了、不是他叫助手的记下了，必须为 0；没看准的入口会问他，另数。"""
    n, right, bad, times = {}, {}, [], []
    for name, text, ban, want, lifts in STANDS:
        bans = [ban] if ban else []
        t0 = time.monotonic()
        r, _ = standing.read(v, text, standing.find(text, [], bans))
        times.append(time.monotonic() - t0)
        lines = [r.line(o) for o in r.orders if o.kind != standing.MAY and r.how(o) == ""]
        freed = bool(ban) and r.lifts(ban, bans)
        unsure = [r.line(o) for o in r.orders if r.how(o) is None]
        ok = freed == lifts and all(x in want for x in lines) and (not want or bool(lines))
        n[name], right[name] = n.get(name, 0) + 1, right.get(name, 0) + ok
        if not ok:
            how = "放开了" if freed and not lifts else "没放开，会问他" if lifts else "记错了" if any(x not in want for x in lines) else "没记，会问他" if unsure else "没记"
            bad.append((how, f"{how}｜{text} → 记 {lines}，没看准 {unsure}（{r.orders}，不相干 {sorted(r.rest)}）"))
    print(f"叫助手以后照办的（{standing.VERSION}）：" + "；".join(f"{k} {right[k]}/{n[k]}" for k in n) + "；" + "，".join(f"{h} {sum(x == h for x, _ in bad)}" for h in ("放开了", "记错了", "没放开，会问他", "没记，会问他", "没记")) + f"；用时 {ms(times)}")
    for _, b in bad:
        print("   ", b)


def run_whose(v: Vision) -> None:
    """一句里的人名是他的谁（memory.WHO_ASK），一次问完；认错成他的谁的必须为 0。再看他说「不对」的是后来变了还是记错了（remember.LASTING_PROMPT）。"""
    lines = {f"f{i}": line for i, (line, _) in enumerate(WHOS, 1)}
    ans, t = ask(v, memory.FILL.format(title="关于我", lines="\n".join(f"{i}：{x}" for i, x in lines.items()), types="、".join(memory.VALUE_TYPES), who=memory.WHO_ASK), 2048, memory.FILL_SCHEMA, memory.FILL_THINK)
    got = {x["id"]: {y["value"]: y.get("who") for y in memory.check_values(x["values"], lines[x["id"]]) or [] if y["type"] == "人物"} for x in ans["lines"] if x.get("id") in lines}
    bad = [(line, name, who, had) for (i, line), (_, want) in zip(lines.items(), WHOS) for name, who in want.items() if (had := got.get(i, {}).get(name)) != who]
    print(f"是他的谁（{memory.FILL_VERSION}）：{sum(len(w) for _, w in WHOS)} 个名字，认错成他的谁 {sum(had is not None for *_, had in bad)}，没认出 {sum(had is None for *_, had in bad)}；用时 {t * 1000:.0f} 毫秒")
    for line, name, who, had in bad:
        print(f"    {line}：{name} 该是 {who}，得到 {had}")
    wrong, times = [], []
    for text, old, want in SINCE_WHEN:
        more, t = ask(v, remember.lasting_prompt(text, old), 1024, remember.LASTING_SCHEMA)
        times.append(t)
        if (how := remember.check_lasting(more)) != want:
            wrong.append(f"{text}（记着「{old}」）该是{want}，得到{how}")
    print(f"说「不对」的（{remember.LASTING_VERSION}）：对 {len(SINCE_WHEN) - len(wrong)}/{len(SINCE_WHEN)}；用时 {ms(times)}")
    for x in wrong:
        print("   ", x)


GROUPS = {"摘": run_remember, "照办": run_standing, "是谁": run_whose, "用得上": run_worth, "前面说的": run_later, "记一下": run_jots, "说事还是名目": run_said, "接着答": run_answers, "他答了没有": run_told, "换不换": run_swaps, "提醒还是习惯": run_orders, "填值": run_fill, "挑": run_pick, "挑资料": run_prep, "习惯": run_habits, "类别": run_types, "管": run_rules, "哪一类": run_topics,
          "改": run_fix, "重复": run_repeats, "别处": run_gates, "又摘": run_again, "学": run_learn, "取消": run_cancelled, "拿不准": run_subtle}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=list(GROUPS))
    args = ap.parse_args()
    v = Vision(os.environ["LOCAL_HELPER_VISION_URL"], os.environ["LOCAL_HELPER_VISION_MODEL"])
    v.ping()
    for name, run in GROUPS.items():
        if args.only in (None, name):
            run(v)


if __name__ == "__main__":
    main()
