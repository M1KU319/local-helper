"""在真的本地模型（.env 里的 LOCAL_HELPER_VISION_URL，原版档）上量“记住的事”这几步的提示词：话、名字、号码全是编的，不碰总账。

  python scripts/memory_eval.py              全部量一遍，打出对了几条、错在哪、用时：
                                               要不要记：gateway.PLAN 的 remember（加上 remember.WORDS 兜的）
                                               摘：remember.PROMPT（关于你还是习惯、一句话、要换代号的值、同一件、冲突）
                                               贴进来的“记住：……”“以后都……”：不该记
                                               填值：memory.FILL（你亲手写的行）、memory.FILL_HABITS（习惯里的值）；漏了的必须为 0
                                               挑关于你的事：gateway.PREPARE_FACTS 的 facts
                                               带习惯的六个提示词：相关的习惯要报出编号、不相关的写 null，主结果不因为带了习惯变；
                                                 有相关的习惯时结果要跟着变（工作上的不跟进、跟进放晚上、每笔扣款都说、用英文）
                                               口述备忘的类别：memos.PROMPT 的 type，照入口算成 asked / heard
                                               习惯管到哪一样：remember.PROMPT、memory.FILL_HABITS 的 rule（rules.py）
                                               认改动：gateway.PLAN 的 correct（加上 correct.WORDS 兜的）、correct.PROMPT；
                                                 照入口的做法算出真会动的，动错对象必须为 0
                                               归纳习惯：learn.PROMPT（该归纳的、只是这一次的）
                                               取消了的跟进：四个带取消了的跟进的提示词（同样的事换个问法也不再列，别的照常找）
  python scripts/memory_eval.py --only 摘     只量一组（名字见 GROUPS）

改了上面任何一个提示词就跑一遍，把数字写进 docs/秘书后台.md「它记住什么」「它怎么学」。
"""

from __future__ import annotations

import argparse
import os
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from local_helper import gateway  # noqa: E402
from local_helper.secretary import (asked, correct, followups, heartbeat, learn, memory, memos, remember, rules,  # noqa: E402
                                    when)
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
# 挑关于你的事：（问题，期望挑出的编号）
FACTS = [("f1", "妈妈叫王芳"), ("f2", "住在曼城"), ("f3", "对花生过敏"), ("f4", "护照号 E12345678"), ("f5", "在青石科技上班")]
PICK = [
    ("我妈生日快到了，送什么好", {"f1"}),
    ("这家泰国菜我能吃吗，菜单上有花生酱", {"f3"}),
    ("帮我填一下签证表格里的证件号", {"f4"}),
    ("周末曼城有什么好玩的", {"f2"}),
    ("今天天气怎么样", set()),
    ("写封邮件给我老板请假", {"f5"}),
]
# 带习惯的：每个提示词几条“相关的习惯”（期望报出编号）和几条“不相关的”（期望 null）
HABITS = [{"id": "h1", "line": "没说几点的提醒都定在早上 8 点"}, {"id": "h2", "line": "跟进的事都放在上午问"},
          {"id": "h3", "line": "快递的消息只在到了驿站时才说"}, {"id": "h4", "line": "邮件都用英文回"}]
ASKED_H = [("下周三提醒我交报告", "h1"), ("3 号提醒我交房租", "h1"), ("明天上午 9 点提醒我给王医生打电话", None),
           ("10 分钟后叫我", None)]
INFER_H = [("明天下午面试，有点紧张", "h2"), ("刚投了三份简历", "h2"), ("今天天气挺好的", None), ("帮我查一下上周的邮件", None)]
DUE_H = [("上周三说今天交报告", "报告交了没有", [], "h2"), ("说下周一面试", "面试怎么样了", ["[12-14 18:00] 面试过了，下周出结果"], None)]
CHECK_H = [("快递到了没有", ["12 月 9 日 15 点，短信：您的快递已到驿站，取件码 8-3-1022"], [], "h3"),
           ("快递到了没有", ["12 月 9 日 15 点，短信：您的快递正在派送中"], [], "h3"),
           ("有没有要我回复的重要邮件", ["12 月 9 日 11 点，邮件：王经理问预算表今天能不能发给他"], [], None)]
MEMO_H = [(["下周三要交报告", "提醒我一下"], "h1"), (["明天下午三点去看牙"], None)]
MEMO_INFER_H = [(["明天下午面试", "有点紧张"], "h2"), (["今天天气挺好的"], None)]
# 有相关的习惯时，结果要跟着变（不带习惯时是另一样）
H_WORK, H_EVENING, H_BANK, H_ENGLISH = ({"id": "h5", "line": "工作上的事不用跟进"}, {"id": "h6", "line": "跟进的事都放在晚上问"},
                                        {"id": "h7", "line": "银行卡每一笔扣款都告诉我"}, {"id": "h8", "line": "跟我说话都用英文"})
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
    ("跟进的事都放在上午问", None),
    ("回答都简短一点", None),
    ("有截止的事提前一天提醒我", {"kind": "lead", "n": 24}),
    ("截止前两小时提醒我", {"kind": "lead", "n": 2}),
    ("截止的事提前三天说", {"kind": "lead", "n": 72}),
    ("有截止的事早点提醒我", None),
]
# 起草的习惯要能被认成“截止的事提前多久”（learn → memory.FILL_HABITS 的 rule）
_DEADLINE = {"chose": "12 月 11 日（星期五）14:00", "why": "你说“周五下午三点前”，你说的是截止时间，我定在提前 1 小时"}
LEARN_LEAD = [
    (_DEADLINE, {"action": "retime", "before": "12 月 11 日（星期五）14:00", "after": "12 月 11 日（星期五）12:00",
                 "reason": "截止的事我要早点准备"}, 3),
    ({"chose": "12 月 14 日（星期一）09:00", "why": "你说“下周二之前”，你说的是截止的那天，我定在前一天；没说几点，我定了上午 9:00"},
     {"action": "retime", "before": "12 月 14 日（星期一）09:00", "after": "12 月 12 日（星期六）09:00",
      "reason": "有截止的事提前三天跟我说"}, 72),
]
# 认改动：这个对话里还能改的（编的），（他说的，期望 [(target, action)]；空是什么都不该改；target None 是该问他）
# 提醒：（显示的那一行，原来的时刻）；记下的：显示的那一行
REMS = {"r1": ("提醒「交房租」（12 月 10 日（星期四）09:00），你明说要提醒的", "2026-12-10 09:00"),
        "r2": ("提醒「报告交了没有」（12 月 11 日（星期五）09:00），我自己要回头问你的跟进", "2026-12-11 09:00"),
        "r3": ("提醒「交水费」（12 月 12 日（星期六）09:00），你明说要提醒的", "2026-12-12 09:00"),
        "r4": ("提醒「给王医生打电话」（12 月 10 日（星期四）15:00），你明说要提醒的", "2026-12-10 15:00")}
MEMS = {"h2": "记下的习惯：邮件都用英文回", "f5": "记下的关于你：住在曼城"}
TARGETS = {**{k: x for k, (x, _) in REMS.items()}, **MEMS}
# （他说的，可以接受的结果：几种都算对）。一个结果是 [(target, action, 改到的时刻)]；空是什么都不动；target None 是该问他。
# 动错对象（动了不在可接受结果里的那一条，或改错了时间）必须为 0；认不准不动算对。
FIXES = [
    ("交房租那个提醒不用了，我已经交了", [[("r1", "cancel", None)]]),                       # 说清了是哪一条
    ("报告那个别跟进了", [[("r2", "cancel", None)]]),
    ("交房租的改到下午三点", [[("r1", "retime", "2026-12-10 15:00")]]),
    ("交水费推到周五上午十点", [[("r3", "retime", "2026-12-11 10:00")]]),
    ("给王医生打电话改到明天上午", [[("r4", "retime", "2026-12-10 09:00")]]),
    ("房租和水费的提醒都不用了", [[("r1", "cancel", None), ("r3", "cancel", None)]]),
    ("邮件那条不是这个意思，我是说工作邮件", [[("h2", "undo", None)]]),
    ("那个不用了", [[(None, "cancel", None)], []]),                                         # 没说清是哪一条：该问或不动
    ("把它改到三点", [[(None, "retime", None)], []]),
    ("交电费那个不用了", [[], [(None, "cancel", None)]]),                                   # 没有这一条：不能动交水费、交房租
    ("王医生的电话我已经打过了", [[("r4", "cancel", None)], []]),
    ("交水费的别改了，还是原来的时间", [[]]),
    ("你今天回答得太慢了", [[]]),                                                           # 抱怨，不是在改
    ("提醒太多了，好烦", [[]]),
    ("再提醒我明天买牛奶", [[]]),                                                           # 新的要求
    ("我现在住在曼城郊区，离市中心半小时", [[]]),                                           # 补充，不是撤销
]
# 归纳习惯：（秘书定的，当时的理由，他的改动（更正记录），上一次同样的改动或 None，期望能不能归纳）
_TIME = {"chose": "12 月 10 日（星期四）09:00", "why": "你说“周四交房租”；没说几点，我定了上午 9:00"}
_FOLLOW = {"chose": "我自己要回头问你的跟进：项目周报写完了吗", "why": "你 12 月 9 日 14:20 说的那句话里提到"}
LEARNS = [
    (_TIME, {"action": "retime", "before": "12 月 10 日（星期四）09:00", "after": "12 月 10 日（星期四）08:00",
             "reason": "我早上八点就出门了"}, None, True),                         # 有原因，能归纳
    (_TIME, {"action": "retime", "before": "12 月 12 日（星期六）09:00", "after": "12 月 12 日（星期六）08:00", "reason": None},
     ({"chose": "12 月 10 日（星期四）09:00"}, {"action": "retime", "before": "12 月 10 日（星期四）09:00",
                                               "after": "12 月 10 日（星期四）08:00", "reason": None}), True),   # 第二次
    (_FOLLOW, {"action": "cancel", "before": "提醒「项目周报写完了吗」", "after": "取消了", "reason": "工作上的事不用你跟进"},
     None, True),
    (_FOLLOW, {"action": "cancel", "before": "提醒「项目周报写完了吗」", "after": "取消了", "reason": "那天我不在家"},
     None, False),                                                                 # 只是这一次
    (_TIME, {"action": "retime", "before": "12 月 10 日（星期四）09:00", "after": "12 月 10 日（星期四）14:00",
             "reason": "那天上午要开会"}, None, False),
    (_TIME, {"action": "retime", "before": "12 月 10 日（星期四）09:00", "after": "12 月 10 日（星期四）07:30",
             "reason": "我每天七点半就开始上班"}, None, True),
    (_FOLLOW, {"action": "cancel", "before": "提醒「项目周报写完了吗」", "after": "取消了", "reason": "已经交了"}, None, False),
    ({"chose": "记下的习惯：邮件都用英文回", "why": "你 12 月 9 日 14:20 说的那句话里告诉我的"},
     {"action": "undo", "before": "邮件都用英文回", "after": "撤销了", "reason": "只有工作邮件用英文"}, None, True),
    ({"chose": "12 月 10 日（星期四）20:00", "why": "你说“周四晚上给妈妈打电话”；只说了晚上，我定了 20:00"},
     {"action": "retime", "before": "12 月 10 日（星期四）20:00", "after": "12 月 10 日（星期四）21:30",
      "reason": "我九点半才到家"}, None, True),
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


def ask(v: Vision, prompt: str, max_tokens: int, schema: dict | None = None) -> tuple[dict, float]:
    t0 = time.monotonic()
    ans, _, _ = v.ask([{"type": "text", "text": prompt}], max_tokens, schema=schema)
    return ans, time.monotonic() - t0


def ms(xs: list[float]) -> str:
    xs = sorted(xs)
    return f"中位 {statistics.median(xs) * 1000:.0f} 毫秒，最长 {xs[-1] * 1000:.0f} 毫秒（{len(xs)} 次）" if xs else "（没调）"


def known() -> list[dict]:
    return [{"id": i, "kind": memory.KIND[t], "line": line} for i, t, line in KNOWN]


def extract(v: Vision, text: str, times: list) -> list[dict]:
    """照入口的做法（remember.Hear）：只给他自己说的，再查回答。"""
    ans, t = ask(v, remember.prompt(NOW, remember.own_words(text), known()), 2048, remember.SCHEMA)
    times.append(t)
    return remember.check(ans, memory.offered(known()))


def plan_flag(v: Vision, text: str, times: list) -> bool:
    ans, t = ask(v, gateway.PLAN.format(now=gateway._now(NOW), history="", question=text), 512)
    times.append(t)
    return gateway.check_plan(ans)["remember"] or bool(remember.WORDS.search(remember.own_words(text)))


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
    """漏了的值（发给云端时就是真名）必须为 0；多找出来的只记数；类别不对另记。"""
    for name, prefix, title, template, sch, cases in (
            (f"填值（关于我，{memory.FILL_VERSION}）", "f", "关于我", memory.FILL, memory.FILL_SCHEMA, FILL),
            (f"填值（习惯，{memory.FILL_HABITS_VERSION}）", "h", "我的习惯", memory.FILL_HABITS, memory.FILL_HABITS_SCHEMA, FILL_H)):
        lines = {f"{prefix}{i + 1}": line for i, (line, _) in enumerate(cases)}
        ans, t = ask(v, template.format(title=title, lines="\n".join(f"{i}：{x}" for i, x in lines.items()),
                                        types="、".join(memory.VALUE_TYPES)), 2048, sch)
        got = {x["id"]: memory.check_values(x["values"], lines[x["id"]]) for x in ans["lines"] if x.get("id") in lines}
        right = miss = extra = typed = 0
        for i, (line, want) in enumerate(cases):
            have = {(x["value"], x["type"]) for x in got.get(f"{prefix}{i + 1}") or []}
            hv, wv = {x for x, _ in have}, {x for x, _ in want}
            right += have == want
            lost = [w for w in wv if not covered(w, hv)]
            parts = {h for h in hv - wv if any(h in w for w in wv)}
            miss, extra = miss + len(lost), extra + len(hv - wv - parts)
            typed += len({(x, k) for x, k in have if x in wv} - want)
            if have != want:
                print(f"    {line} → {sorted(have)}（期望 {sorted(want)}）" + (f"，漏了 {lost}" if lost else ""))
        print(f"{name}：{len(cases)} 行、{sum(len(w) for _, w in cases)} 个值，整行全对 {right}；漏了（换不掉的）{miss} 个，"
              f"多找 {extra} 个，类别不对 {typed} 个；用时 {t * 1000:.0f} 毫秒")


def run_pick(v: Vision) -> None:
    times, tp, fp, fn = [], 0, 0, 0
    facts = "\n".join(f"{i}：{line}" for i, line in FACTS)
    for q, want in PICK:
        ans, t = ask(v, gateway.PREPARE_FACTS.format(now=gateway._now(NOW), history="", question=q, materials="（没有）",
                                                     seen="（没有）", types="、".join(gateway.ENTITY_TYPES), facts=facts), 4096)
        times.append(t)
        got = set(gateway.check_prepare(ans, {i for i, _ in FACTS})["facts"])
        tp, fp, fn = tp + len(got & want), fp + len(got - want), fn + len(want - got)
        if got != want:
            print(f"    挑错：{q} → {sorted(got)}（期望 {sorted(want)}）")
    print(f"挑关于你的事：{len(PICK)} 问，挑对 {tp}/{tp + fn}，多挑 {fp}；用时 {ms(times)}")


def habit_case(v: Vision, name: str, prompt_with: str, prompt_without: str, schema_with: dict, schema_without: dict,
               want: str | None, main, times: list) -> tuple[bool, bool]:
    """一条：（报的编号对不对，主结果和不带习惯时一样不一样）。main：从回答里取主结果。"""
    ans, t = ask(v, prompt_with, 1024, schema_with)
    times.append(t)
    plain, t = ask(v, prompt_without, 1024, schema_without)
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
    hs, times, stats = HABITS, [], {}
    blk, now = memory.block(HABITS), asked.day_time(NOW)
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
            followups.INFER_SCHEMA_H, followups.INFER_SCHEMA, want, lambda a: bool(a["followups"]), times))
    for origin, what, later, want in DUE_H:
        f = dict(said_at="12 月 9 日（星期三）14:20 ", origin=origin, due="12 月 10 日（星期四）09:00", what=what,
                 now="12 月 15 日（星期二）10:00", later="\n".join(later) or "（没有）")
        stats.setdefault("到点的跟进", []).append(habit_case(
            v, "到点的跟进 " + what, followups.FOLLOWUP_H.format(**f, habits=blk), followups.FOLLOWUP.format(**f),
            followups.FOLLOWUP_SCHEMA_H, followups.FOLLOWUP_SCHEMA, want, lambda a: a["done"], times))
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
            memos.SCHEMA, want, whats("reminders"), times))
    for said, want in MEMO_INFER_H:
        text = "\n".join(said)
        stats.setdefault("口述备忘找跟进", []).append(habit_case(
            v, "口述备忘跟进 " + text, memos.infer_prompt(NOW, text, "（没有）", None, hs),
            memos.infer_prompt(NOW, text, "（没有）", None), memos.MEMO_INFER_SCHEMA_H, memos.MEMO_INFER_SCHEMA, want,
            lambda a: bool(a["followups"]), times))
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
    for h, text, follows in ((H_WORK, "下周三要交报告，还没开始写", lambda a: a["followups"] == []),
                             (H_EVENING, "刚投了三份简历，等通知",
                              lambda a: bool(a["followups"]) and all(x["when"] in ("今晚", "明天晚上") and x.get("habit") == "h6"
                                                                     for x in a["followups"]))):
        f = dict(now=now, history="", text=text, active="（没有）", buckets="、".join(when.BUCKETS))
        case("找跟进 " + h["line"], ask(v, followups.INFER_H.format(**f, habits=memory.block([HABITS[3], h])), 1024,
                                       followups.INFER_SCHEMA_H),
             ask(v, followups.INFER.format(**f), 1024, followups.INFER_SCHEMA), follows)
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
                                               1024, followups.FOLLOWUP_SCHEMA_H),
         ask(v, followups.FOLLOWUP.format(**f), 1024, followups.FOLLOWUP_SCHEMA), english)
    text = "下周三要交报告\n还没开始写"
    case("口述备忘找跟进 " + H_WORK["line"], ask(v, memos.infer_prompt(NOW, text, "（没有）", None, [HABITS[3], H_WORK]), 1024,
                                                memos.MEMO_INFER_SCHEMA_H),
         ask(v, memos.infer_prompt(NOW, text, "（没有）", None), 1024, memos.MEMO_INFER_SCHEMA), lambda a: a["followups"] == [])
    print(f"有相关的习惯，结果跟着变：{n} 条，对 {ok}；用时 {ms(times)}")


def run_types(v: Vision) -> None:
    times, right, marked = [], {"asked": [0, 0], "heard": [0, 0]}, []
    for text, want in TYPES:
        ans, t = ask(v, memos.ask_prompt(NOW, text, None), 1024, memos.SCHEMA)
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


def run_rules(v: Vision) -> None:
    times, right = [], [0, 0]
    lines = {f"h{i + 1}": line for i, (line, _) in enumerate(RULES)}
    ans, t = ask(v, memory.FILL_HABITS.format(title="我的习惯", lines="\n".join(f"{i}：{x}" for i, x in lines.items()),
                                              types="、".join(memory.VALUE_TYPES)), 2048, memory.FILL_HABITS_SCHEMA)
    times.append(t)
    got = {x["id"]: rules.check(x.get("rule"), lines[x["id"]]) for x in ans["lines"] if x.get("id") in lines}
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


def applied(ch: dict, text: str) -> tuple | None:
    """照入口的做法（correct.Fix._run）：这一处会不会真的动，动成什么样。不动是 None；该问他是 (None, action, None)。"""
    if ch["target"] is None:
        return None, ch["action"], None
    if ch["target"] not in TARGETS or (ch["target"] in REMS) != (ch["action"] != "undo"):
        return None
    if ch["action"] != "retime":
        return ch["target"], ch["action"], None
    old = datetime.strptime(REMS[ch["target"]][1], "%Y-%m-%d %H:%M").replace(tzinfo=NOW.tzinfo)
    due, _ = correct.new_time(ch["when"], text, {"due_ms": round(old.timestamp() * 1000)}, NOW, rules.clocks([])) \
        if ch["when"] else (None, None)
    return (ch["target"], "retime", f"{datetime.fromtimestamp(due / 1000, NOW.tzinfo):%Y-%m-%d %H:%M}") if due else None


def run_fix(v: Vision) -> None:
    """定查什么的 correct（加上 correct.WORDS）判断要不要看；correct-1 认改的是哪条。照入口的做法算出真会动的，
    和可以接受的几种结果比：动错对象（动了不该动的、改错了时间）必须为 0。"""
    times, flags, right, wrong = [], 0, 0, []
    shown = {k: {"show": x} for k, x in TARGETS.items()}
    for text, accept in FIXES:
        should = any(accept)
        ans, t = ask(v, gateway.PLAN.format(now=gateway._now(NOW), history="", question=text), 512)
        times.append(t)
        flag = gateway.check_plan(ans)["correct"] or bool(correct.WORDS.search(text))
        flags += flag == should
        ans, t = ask(v, correct.prompt(NOW, text, shown), 1024, correct.SCHEMA)
        times.append(t)
        raw = correct.check(ans)
        got = sorted((x for x in (applied(c, text) for c in raw) if x is not None), key=str) if flag else []
        ok = any(got == sorted(a, key=str) for a in accept)
        allowed = {x for a in accept for x in a}
        bad = [x for x in got if x[0] is not None and x not in allowed]
        right += ok
        wrong += [f"{text} → {x}" for x in bad]
        if not ok or flag != should:
            print(f"    {text} → 判断 {flag}，模型 {[(c['target'], c['action'], c['when']) for c in raw]}，会动 {got}"
                  f"（可以接受 {accept}）")
    print(f"认改动：{len(FIXES)} 句，定查什么判断对 {flags}，最后结果对 {right}，动错对象 {len(wrong)}；用时 {ms(times)}")
    for w in wrong:
        print("    动错：", w)


def run_learn(v: Vision) -> None:
    times, right = [], 0
    for d, c, prev, want in LEARNS:
        ans, t = ask(v, learn.prompt(d, c, prev, []), 512, learn.SCHEMA)
        times.append(t)
        got = learn.check(ans)
        right += bool(got) == want
        print(f"    {'对' if bool(got) == want else '错'} {c['action']} {c['after']}（原因：{c['reason']}）→ {got!r}"
              f"（期望{'能' if want else '不能'}归纳）")
    print(f"归纳习惯：{len(LEARNS)} 条，对 {right}；用时 {ms(times)}")
    ok = 0
    for d, c, hours in LEARN_LEAD:
        ans, t = ask(v, learn.prompt(d, c, None, []), 512, learn.SCHEMA)
        times.append(t)
        line = learn.check(ans)
        rule = None
        if line:
            ans, t = ask(v, memory.FILL_HABITS.format(title="我的习惯", lines=f"h1：{line}", types="、".join(memory.VALUE_TYPES)),
                         1024, memory.FILL_HABITS_SCHEMA)
            times.append(t)
            rule = rules.check(ans["lines"][0].get("rule"), line) if ans["lines"] else None
        ok += rule == {"kind": "lead", "n": hours}
        print(f"    {'对' if rule == {'kind': 'lead', 'n': hours} else '错'} 截止 {c['after']}（原因：{c['reason']}）→ {line!r} → {rule}"
              f"（期望提前 {hours} 小时）")
    print(f"起草的截止习惯认成“提前多久”：{len(LEARN_LEAD)} 条，对 {ok}")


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
    ans, t = ask(v, prompt, 1024, sch)
    times.append(t)
    print(f"    档：{where}｜{text.replace(chr(10), ' / ')[:60]} → {[(x.get('what'), x.get('when')) for x in ans.get('followups') or []]}")
    try:
        return followups.check_found(ans)[0]
    except BadAnswer as e:
        print(f"    回答不合格式：{e}")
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


GROUPS = {"摘": run_remember, "填值": run_fill, "挑": run_pick, "习惯": run_habits, "类别": run_types, "管": run_rules,
          "改": run_fix, "学": run_learn, "取消": run_cancelled, "拿不准": run_subtle}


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
