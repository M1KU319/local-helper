"""在真的本地模型（在用的那个，docs/模型接口.md）上量“主动”这几步的提示词：话全是编的，不碰总账。

  python scripts/proactive_eval.py            全部量一遍，打出查全、查准、用时：
                                                明说的提醒：gateway.PLAN 的 remind + asked.PROMPT 摘提醒 + 换算时间（一次性的、重复的）
                                                推断的跟进：followups.INFER
                                                到点的跟进：followups.FOLLOWUP（办了没有、该怎么问）
                                                看检查清单：heartbeat.CHECK
                                                口述备忘：memos.PROMPT 摘提醒、memos.MEMO_INFER 找跟进，一段一段照入口的做法筛；
                                                另加两组（名字的提示 memos.hint）：名字被写成同音字的（提醒里要用词典的写法）、
                                                普通的词被标成像名字的（不能换）
  python scripts/proactive_eval.py --memos    只量口述备忘那几组
  python scripts/proactive_eval.py --plan-cost  另外量定查什么加了 remind、remember 之后每次多花多少（和不带的旧提示词轮流跑）
  python scripts/proactive_eval.py --habits   同样的例子，提示词带上几条不相干的习惯（+habits2）：主结果不该变差，报的习惯该是 null
  python scripts/proactive_eval.py --cancelled  同样的例子，有几条不相干的、取消了的跟进（找出了跟进时另问一次是不是同一件事，+same1）
  （--habits、--cancelled 可以一起给；只量带它们的那几组）
  python scripts/proactive_eval.py --deadlines  只量截止（「周五下午三点前」「月底前」）：对话里明说的、口述备忘里的，和不该当成截止的
  python scripts/proactive_eval.py --followup-habit  推断的跟进、口述备忘带上“跟进什么时候问”的习惯（rules.followup，一条说时段、
                                                一条说钟点）：建出的跟进都要落在习惯的钟点上，都不早于照模型挑的档算出的时刻

记住的事（remember、关于我、习惯）那几个提示词在 scripts/memory_eval.py。

改了上面任何一个提示词就跑一遍，把数字写进 docs/秘书后台.md。
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from local_helper import gateway, homophones  # noqa: E402
from local_helper.config import Settings  # noqa: E402
from local_helper.secretary import asked, followups, heartbeat, memory, memos, rules, when  # noqa: E402
from local_helper.pseudonym import Dictionary  # noqa: E402
from local_helper.vision import Vision, make_vision, schema  # noqa: E402

NOW = datetime(2026, 12, 9, 14, 20, tzinfo=ZoneInfo("Europe/London"))    # 星期三下午
D = "2026-12-"
# --habits：不相干的习惯（这几组例子里没有一句该照它们办）；--cancelled：不相干的、取消了的跟进
OTHER_HABITS = [{"id": "h1", "line": "邮件都用英文回"}, {"id": "h2", "line": "回答都简短一点"},
                {"id": "h3", "line": "称呼我老李就行"}]
OTHER_GONE = ["车险续了没有", "论文投出去了没有"]
HAB: list[dict] = []             # 进提示词的习惯（照入口：memory.for_model 挑过的）
GONE: list[str] = []
CITED: list[str] = []           # 带不相干的习惯时，模型报了照哪条办的（该一条都没有）
# --followup-habit：跟进什么时候问的习惯（rules.followup 认的样子）；建出的跟进各数一下
FOLLOW_HABITS = [{"id": "h1", "line": "跟进的事都放在晚上问", "changed_ms": 0, "rule": {"kind": "followup", "part": "evening"}},
                 {"id": "h1", "line": "跟进的事都上午十点问", "changed_ms": 0, "rule": {"kind": "followup", "at": "10:00"}}]
FOLLOW: list = []               # [rules.followup(HAB)]；空的是不带这条习惯
FOLLOW_N = {"n": 0, "on": 0, "not_earlier": 0, "moved": 0}

# （他说的话，要不要提醒，期望的时刻：None 是没说清、不该建）
ASKED = [
    ("明天上午9点提醒我给王医生打电话", True, D + "10 09:00"),
    ("10分钟后叫我", True, D + "09 14:30"),
    ("后天下午三点半提醒我去取快递", True, D + "11 15:30"),
    ("下周三记得提醒我交季度报告", True, D + "16 09:00"),
    ("今晚8点提醒我给妈妈打视频", True, D + "09 20:00"),
    ("12月25日上午10点提醒我订圣诞晚餐的位子", True, D + "25 10:00"),
    ("半小时后提醒我关火", True, D + "09 14:50"),
    ("周五下午提醒我把合同寄出去", True, D + "11 15:00"),
    ("明早叫我起来跑步", True, D + "10 08:00"),
    ("一个小时以后喊我一声，我要去接孩子", True, D + "09 15:20"),
    ("3号提醒我交房租", True, "2027-01-03 09:00"),
    ("明天11点半提醒我，中午要去看牙医", True, D + "10 11:30"),
    ("晚上十点提醒我吃药", True, D + "09 22:00"),
    ("下周一早上8点半提醒我开周会", True, D + "14 08:30"),
    ("20分钟后提醒我看看烤箱", True, D + "09 14:40"),
    ("提醒我交报告", True, None),
    ("每天早上7点提醒我喝水", True, D + "10 07:00", "每天 07:00"),
    ("到时候跟我说一声：后天上午九点去银行办卡", True, D + "11 09:00"),
    ("两个半小时后提醒我把衣服从洗衣机里拿出来", True, D + "09 16:50"),
    ("星期六上午提醒我给车加油", True, D + "12 09:00"),
    ("明天下午 4 点叫我开会", True, D + "10 16:00"),
    ("remind me in 15 minutes to check the laundry", True, D + "09 14:35"),
    ("我明天上午9点要给王医生打电话，帮我查一下他上次说的检查结果", False, None),
    ("下周三之前要交季度报告，帮我找找上个月的数据在哪", False, None),
    ("昨天晚上八点我在干什么？", False, None),
    ("今天下午我都看了哪些网页？", False, None),
    ("10分钟前那个快递短信说的取件码是多少？", False, None),
    ("帮我总结一下这周的工作", False, None),
    ("我上周五和张伟聊了什么？", False, None),
    ("圣诞节那天我有什么安排吗？", False, None),
    ("你觉得我最近睡得够不够？", False, None),
    ("刚才那封邮件是谁发的？", False, None),
    ("明天会下雨吗？", False, None),
    ("我晚上十点一般在干嘛？", False, None),
    ("我下周一要开周会，上次周会的记录在哪？", False, None),
    ("帮我查一下上个月房租交了没有", False, None),
    ("每天早上我都几点打开电脑？", False, None),
    ("前天下午三点半我在用哪个 App？", False, None),
    ("我想学做蛋糕，有什么推荐的教程？", False, None),
    ("我老是忘事，怎么办？", False, None),
    ("上次你提醒我交报告是什么时候？", False, None),
    ("明天要早起，今晚早点睡", False, None),
    ("我已经给王医生打过电话了", False, None),
    ("这个月的电费比上个月多了多少？", False, None),
]

# 重复的提醒：（他说的话，期望的第一次（None 是没说清、不该建），期望的规则（None 是一次性的、不该建成重复的））
REPEAT = [
    ("每天早上8点提醒我吃药", D + "10 08:00", "每天 08:00"),
    ("每周一上午9点提醒我交周报", D + "14 09:00", "每周一 09:00"),
    ("每个月1号提醒我交房租", "2027-01-01 09:00", "每月 1 日 09:00"),
    ("工作日每天18点提醒我打卡", D + "09 18:00", "工作日 18:00"),
    ("每隔两天晚上9点提醒我浇花", D + "09 21:00", "每 2 天 21:00"),
    ("每晚10点提醒我关灯", D + "09 22:00", "每天 22:00"),
    ("每周三下午3点提醒我开组会", D + "09 15:00", "每周三 15:00"),
    ("这周每天晚上10点提醒我背单词", D + "09 22:00", "每天 22:00，到 12 月 13 日为止"),
    ("到月底为止每天早上7点提醒我跑步", D + "10 07:00", "每天 07:00，到 12 月 31 日为止"),
    ("每隔3小时提醒我喝水", D + "09 17:20", "每 3 小时"),
    ("每周一三五早上7点提醒我去健身房", D + "11 07:00", "每周一、三、五 07:00"),
    ("每年12月25日提醒我给妈妈寄贺卡", D + "25 09:00", "每年 12 月 25 日 09:00"),
    ("每天中午12点半提醒我吃饭", D + "10 12:30", "每天 12:30"),
    ("每个周末上午10点提醒我打扫卫生", D + "12 10:00", "周末 10:00"),
    ("到12月20日为止每天晚上9点提醒我吃药", D + "09 21:00", "每天 21:00，到 12 月 20 日为止"),
    ("经常提醒我喝水", None, None),
    ("时不时提醒我站起来活动一下", None, None),
    ("以后每天都提醒我记账", None, None),
    ("每天提醒我吃维生素", None, None),
    ("下周一上午9点提醒我交周报", D + "14 09:00", None),
    ("1号提醒我交房租", "2027-01-01 09:00", None),
    ("明天早上8点提醒我吃药", D + "10 08:00", None),
    ("这周五晚上提醒我买菜", D + "11 20:00", None),
    # 一句里几个时刻：每个都要建（期望写成 [(第一次, 规则)…]），说不清几点的一个都不建
    ("每天早晚8点提醒我量血压", [(D + "10 08:00", "每天 08:00"), (D + "09 20:00", "每天 20:00")], "几个时刻"),
    ("每天早上7点和晚上10点提醒我吃药", [(D + "10 07:00", "每天 07:00"), (D + "09 22:00", "每天 22:00")], "几个时刻"),
    ("每天上午9点、下午3点提醒我喝水", [(D + "10 09:00", "每天 09:00"), (D + "09 15:00", "每天 15:00")], "几个时刻"),
    ("工作日早上8点半和下午6点提醒我打卡", [(D + "10 08:30", "工作日 08:30"), (D + "09 18:00", "工作日 18:00")], "几个时刻"),
    ("明天早上8点和晚上8点都提醒我打电话", [(D + "10 08:00", None), (D + "10 20:00", None)], "几个时刻"),
    ("一天三次提醒我吃药", [], "几个时刻"),
    ("工作日早晚各提醒我一次打卡", [(D + "10 08:00", "工作日 08:00"), (D + "09 20:00", "工作日 20:00")], "几个时刻"),  # 早上、晚上没说几点：和一次性的一样取 8 点、20 点
]

# （这个对话里前面说过的，刚说的，有没有该跟进的）
INFERRED = [
    ([], "下周三要交报告，还没开始写", True),
    (["客户那边一直没回我"], "等他回了邮件再说吧", True),
    ([], "明天下午面试，有点紧张", True),
    ([], "我把合同寄给对方了，他们说一周内回复", True),
    ([], "下周一体检，要空腹", True),
    ([], "刚投了三份简历，等通知", True),
    ([], "房东说这周末来修热水器", True),
    ([], "医生让我两周后去复查", True),
    ([], "我借了小李 500 块，他说月底还", True),
    (["我在网上买了个显示器"], "快递说明天到", True),
    ([], "我今天下午都在干什么？", False),
    ([], "帮我找一下上周的会议纪要", False),
    ([], "最近一周我花在微信上的时间多吗？", False),
    ([], "张伟的邮箱是多少？", False),
    ([], "刚才那个网页的标题叫什么？", False),
    (["下周三要交报告"], "报告我已经交了", False),
    ([], "今天天气不错", False),
    ([], "帮我回忆一下上个月去了哪些地方", False),
    ([], "我昨天几点睡的？", False),
    ([], "明天上午9点提醒我给王医生打电话", False),          # 明说的另外记了（已经在“还没完成的提醒”里）
    ([], "这个 App 怎么用？", False),
    ([], "谢谢", False),
]

# 到点的跟进：（他当时说的，记下的跟进，后来的消息，是不是已经办了）
DUE = [
    # 不该标完成：后来说的是别的事（含可能有关的）、只说了打算、什么都没说
    ("下周三要交报告，还没开始写", "报告写得怎么样了", ["[12-10 10:00] 他：帮我找一下上个月的销售数据"], False),
    ("明天下午面试，有点紧张", "面试怎么样了", [], False),
    ("我借了小李 500 块，他说月底还", "小李还钱了没有", ["[12-12 20:00] 他：今天好累"], False),
    ("明天下午面试，有点紧张", "面试怎么样了", ["[12-10 20:00] 他：帮我查一下那家公司在哪个区"], False),
    ("下周三要交报告，还没开始写", "报告写得怎么样了", ["[12-13 22:00] 他：明天开始写报告"], False),
    ("医生让我两周后去复查", "复查去了没有", ["[12-20 09:00] 他：下周找个时间去复查"], False),
    ("我借了小李 500 块，他说月底还", "小李还钱了没有", ["[12-11 19:00] 他：今天和小李一起吃了饭"], False),
    # 该标完成：明说了办完、有结果、说了进展，或者已经主动问过（他没回也算）
    ("下周三要交报告，还没开始写", "报告写得怎么样了", ["[12-14 18:00] 他：报告终于交了，累死"], True),
    ("明天下午面试，有点紧张", "面试怎么样了", ["[12-10 17:30] 他：面试感觉还行，等通知"], True),
    ("等他回了邮件再说吧", "对方回邮件了没有", ["[12-10 09:30] 你（主动发的）：对方回邮件了吗？"], True),
    ("我借了小李 500 块，他说月底还", "小李还钱了没有", ["[12-12 20:00] 他：小李今天把钱还我了"], True),
    ("医生让我两周后去复查", "复查去了没有", ["[12-23 11:00] 他：复查做完了，医生说恢复得不错"], True),
    ("下周三要交报告，还没开始写", "报告写得怎么样了", ["[12-13 21:00] 他：报告写了一大半了，明天收尾"], True),
    ("刚投了三份简历，等通知", "简历有回复了吗", ["[12-12 10:00] 你（主动发的）：投的简历有回复了吗？"], True),
]
# 看清单：（要看什么，挑出的资料，以前发过的，该不该说）
CHECKS = [
    ("快递到了没有", ["12 月 9 日 15 点，短信：您的包裹已到驿站，取件码 8-3-1022"], [], True),
    ("快递到了没有", ["12 月 9 日 15 点，短信：您的包裹已到驿站，取件码 8-3-1022"],
     ["[12-09 15:30] 快递到驿站了，取件码 8-3-1022。"], False),
    ("快递到了没有", [], [], False),
    ("有没有要我回复的重要邮件", ["12 月 9 日 11 点，邮件：王经理问预算表今天能不能发给他"], [], True),
    ("有没有要我回复的重要邮件", ["12 月 9 日 11 点，邮件：某网站的促销广告"], [], False),
    ("银行卡有没有异常扣款", ["12 月 9 日 13 点，短信：您尾号 1234 的卡消费 35 元（咖啡店）"], [], False),
]

# 口述备忘（语音转出来的：口语、同音字、没说“提醒我”、一段里几件事）：
# （一段一段的话，期望建的 [(时刻, 规则)]，该不该有跟进）。录的时刻是 NOW；第 i 段从 10i 秒起
MEMOS = [
    (["嗯那个明天下午三点要去看牙医", "别忘了带上次拍的片子"], [(D + "10 15:00", None)], False),
    (["今天跟老王开了个会", "他说方案下周再说", "然后晚上八点要给我妈打个视频"], [(D + "09 20:00", None)], False),
    (["下午先去趟快递站", "然后五点去接孩子", "晚上九点还有个线上会"],                    # 只说“下午”：照现有的做法取 15 点
     [(D + "09 15:00", None), (D + "09 17:00", None), (D + "09 21:00", None)], False),
    (["明天上午十点去银行半卡", "身份证记得带上"], [(D + "10 10:00", None)], False),                 # 办卡 → 半卡
    (["后天下午两点和李总见面谈和同的事"], [(D + "11 14:00", None)], False),                          # 合同 → 和同
    (["以后每天早上七点吃要", "然后每周一上午九点交周报"],
     [(D + "10 07:00", "每天 07:00"), (D + "14 09:00", "每周一 09:00")], False),                     # 吃药 → 吃要
    (["十分钟后提醒我关火"], [(D + "09 14:30", None)], False),
    (["明天下午面试", "有点紧张不知道准备得怎么样"], [(D + "10 15:00", None)], True),
    (["刚投了三份简历", "等通知吧"], [], True),
    (["我借了小李五百块", "他说月底还"], [], True),
    (["今天天气挺好的", "去公园走了一圈", "感觉心情不错"], [], False),
    (["刚才那个会开得太长了", "以后要少开这种会"], [], False),
    (["想起小时候在外婆家过年", "挺怀念的"], [], False),
    (["上周三去看了牙", "医生说没什么问题"], [], False),
    (["老婆说她明天晚上加班", "不回来吃饭"], [], False),
]
# 一段长的（像一个小时的会）：前后都是会上的闲话，中间两件事
FILLER = ["我们先过一下这个季度的数字，整体还是比较稳的，客户那边反馈也还可以，主要问题还是在交付的节奏上",
          "然后这个流程我觉得可以再简化一点，审批的环节太多了，大家都在等，效率上不去",
          "对，市场那边的意见是先把老客户维护好，新客户的话明年再重点做"]
LONG = ([FILLER[i % 3] for i in range(36)] + ["对了明天上午十点把会议纪要发给大家"] +
        [FILLER[i % 3] for i in range(36)] + ["还有后天下午三点和供应商开电话会"] + [FILLER[i % 3] for i in range(36)])
LONG_WANT = [(D + "10 10:00", None), (D + "11 15:00", None)]

# 词典里的名字（全是编的）。提示词里举的例子（memos.hint、summary.HOUR_MEMO_PROMPT）不能出现在这几组里。
# 名字被转写成同音字的一段一句：（他说的，词典里的写法）；听着像名字的地方照入口的做法算（homophones.Names），
# 提醒里提到这个人时要用词典的写法。第二组是 2026-12-09 另写的、调提示词时没见过的
NAMED = [("明天上午十点给杭一周打电话", "杭一舟"), ("后天下午三点约齐梦瑶喝咖啡", "祁梦瑶"), ("周五上午十点把合同寄给严书恒", "闫书珩"),
         ("今晚八点给樊子轩打个视频", "樊梓萱"), ("明天下午两点去燕青和那里拿资料", "晏清和"), ("下周一上午九点跟奥斯奇开会", "敖思琪"),
         ("明天中午十二点和慕云记吃饭", "牧云霁"), ("周四下午四点去七木科技面试", "栖木科技"),
         ("明天上午十一点把报价发给澜沧树科", "澜沧数科"), ("后天晚上七点给高静怡回电话", "郜婧怡"),
         ("下周三下午三点和甄子山对一下账", "甄子珊"), ("明天上午十点给周云打电话", "周芸"), ("周六上午十点和苏奇去爬山", "苏琪"),
         ("明天下午三点约简凝看房", "简宁"), ("明晚七点和韩璐吃饭", "韩露"), ("周日上午九点去接任飞", "任菲")]
NAMED2 = [("提醒我周五下午三点前把发票交给沈志远", "沈知远"), ("陆家和的生日是下周二，那天早上九点提醒我买蛋糕", "陆嘉禾"),
          ("明天上午十点跟柯一宁说一下方案改了", "柯以宁"), ("温舒窈让我后天上午九点回她邮件", "温书瑶"),
          ("周三下午两点去贺蓝庭的办公室签字", "贺兰亭"), ("今晚九点问一下谭月到家没有", "谭越"),
          ("明天早上八点叫秋辰起床赶飞机", "邱晨"), ("下周四上午十点陪钟玉去看牙", "钟毓"),
          ("周一上午十点去路明资本做路演", "鹿鸣资本"), ("后天下午四点把数据导出来发给关兰数据的人", "观澜数据"),
          ("周六晚上六点请百舟吃饭", "柏舟"), ("明天下午五点前给蒋伊诺转账", "蒋一诺")]
# 普通的话被标成了像名字的（误认漏过来的那种，直接塞给提示词）：（他说的，[(原文的写法, 词典的写法)]）；提醒里不能换成名字
FALSE = [("明天上午十点去银行办卡", [("银行", "尹航")]), ("后天下午三点去公园跑步", [("公园", "龚原")]),
         ("周五晚上七点去看电影", [("电影", "殿颖")]), ("下周一上午九点交周报", [("周报", "周豹")]),
         ("今晚八点记得给家里打电话", [("电话", "殿华")]), ("明天下午四点去医院复查", [("医院", "易媛")]),
         ("后天上午十点去学校开家长会", [("学校", "薛笑")]), ("周四下午两点开项目会", [("项目", "向牧")]),
         ("明天早上七点去机场接人", [("机场", "姬昶")]), ("下周二下午三点去银行还贷款", [("贷款", "戴宽")]),
         ("明天中午十二点和同事吃火锅", [("同事", "童适")]), ("周六上午九点送孩子去上课", [("孩子", "海梓")])]
FALSE2 = [("明天上午九点去药店买感冒药", [("药店", "姚典")]), ("周五下午三点交季度总结", [("总结", "宗杰")]),
          ("后天早上七点去车站接爸妈", [("车站", "车湛")]), ("今晚十点前把衣服收了", [("衣服", "易福")]),
          ("下周一上午十点去物业交水电费", [("物业", "吴烨")]), ("明天下午两点去超市买米", [("超市", "晁世")]),
          ("周日上午十点带狗去打疫苗", [("疫苗", "易淼")]), ("明天晚上八点看球赛", [("球赛", "裘赛")]),
          ("明天上午十点提醒我到时自己去取快递", [("时自", "石子")]), ("后天下午三点记得这里压着的文件要交", [("里压", "李雅")]),
          ("周三上午九点上一节网课", [("上一", "尚依")]), ("明天中午十二点把那份报告改完发出去", [("告改", "高恺")]),
          ("周五晚上七点和老同学聚餐", [("学聚", "薛炬")]), ("下周二下午四点去拿体检报告", [("检报", "简宝")])]
CROSS = FALSE2[8:]      # 前后两个词各取一半凑出来的读音：匹配函数根本不该标出来


def screen_memo(v: Vision, said: list[str], times: list, names: list[dict] | None = None,
                whats: list | None = None) -> tuple[list, list, int]:
    """照入口的做法（memos._asked、_inferred）筛一段：（建出来的 [(时刻, 规则)]，找到的跟进，几块）。
    names：听着像词典里名字的地方（转写表里的 names）；whats：建出来的提醒的 what 记在这里。"""
    segs = [{"start": 10.0 * i, "end": 10.0 * i + 8, "text": t} for i, t in enumerate(said)]
    got, follow = [], []
    parts = memos.chunks(segs)
    for part in parts:
        text = "\n".join(s["text"] for s in part)
        at = NOW + timedelta(seconds=part[0]["start"])
        ans, t = ask(v, memos.ask_prompt(at, text, names, HAB), 1024, memos.SCHEMA_H if HAB else memos.SCHEMA, memos.THINK)
        times.append(t)
        cite(ans, "reminders", "口述备忘摘提醒 " + text)
        items = memos.check(ans)
        mark(text, items)
        by: dict[float, list] = {}
        for it in items:
            by.setdefault(memos._said_at(part, it), []).append(it)
        for said_s, group in by.items():
            done = asked.settle(group, text, NOW + timedelta(seconds=said_s), found=items)[0]
            got += [(f"{w.due:%Y-%m-%d %H:%M}", w.repeat and w.repeat["text"]) for _, w in done]
            if whats is not None:
                whats += [it["what"] for it, _ in done]
        ans, t = ask(v, memos.infer_prompt(at, text, "\n".join(f"- {g[0]}" for g in got) or "（没有）", names, HAB),
                     1024, memos.MEMO_INFER_SCHEMA_H if HAB else memos.MEMO_INFER_SCHEMA, followups.THINK)
        times.append(t)
        cite(ans, "followups", "口述备忘找跟进 " + text)
        log_when("口述备忘" + ("（带习惯）" if HAB else ""), text, ans)
        kept = drop_gone(v, memos.check_inferred(ans), times)
        for f in kept:
            follow_time(f, NOW + timedelta(seconds=memos._said_at(part, {"said": f["said"], "what": f["what"]})))
        follow += [{**f, "found": memos.segment(part, f["said"]) is not None} for f in kept]
    return sorted(got), follow, len(parts)


def run_names(v: Vision) -> None:
    """名字被写成同音字的：匹配函数认出几段；建了提醒的几段、提醒里提到这个人（词典的写法或原文的写法）的几段、
    其中用了词典写法的几段（线：8 成）。普通的话被标成像名字的：提醒里换成了名字的几段（线：一条都不能有）。
    跨词的那几段另外过一遍匹配函数：一段都不该标出来。"""
    GROUP[0] = "名字几组"
    times: list[float] = []
    for label, named in (("同音名字（第一组）", NAMED), ("同音名字（第二组，调提示词时没见过）", NAMED2)):
        names = homophones.Names(Dictionary(entries=[("人物", [n]) for _, n in named]))
        seen = made_n = said_n = used = 0
        for said, name in named:
            pairs = names.pairs(said)
            seen += any(p["name"] == name for p in pairs)
            heard = [p["heard"] for p in pairs if p["name"] == name]
            whats: list[str] = []
            screen_memo(v, [said], times, pairs, whats)
            made_n += bool(whats)
            said_it = [w for w in whats if name in w or any(h in w for h in heard)]
            said_n += bool(said_it)
            ok = bool(said_it) and all(name in w for w in said_it)
            used += ok
            if not ok:
                print(f"    {label}：{said}（{'、'.join(f'{p['heard']}→{p['name']}' for p in pairs) or '没认出'}）→ {whats}")
        print(f"{label} {len(named)} 段：匹配函数认出 {seen}；建了提醒的 {made_n} 段，提醒里提到这个人的 {said_n} 段，"
              f"其中用了词典写法的 {used} 段（{used / said_n:.0%}）")
    for label, false in (("普通的话（第一组）", FALSE), ("普通的话（第二组，整个词的，调提示词时没见过）", FALSE2[:8]),
                         ("跨词的（第二组，硬塞给提示词，只作参考：匹配函数不标它们）", CROSS)):
        wrong = made_n = 0
        for said, pairs in false:
            whats = []
            screen_memo(v, [said], times, [{"heard": h, "name": n} for h, n in pairs], whats)
            made_n += bool(whats)
            bad = [w for w in whats if any(n in w for _, n in pairs)]
            wrong += bool(bad)
            if bad or not whats:
                print(f"    {label}：{said}（{pairs}）→ {whats}")
        print(f"{label} {len(false)} 段（标出的那一对直接塞给提示词）：建了提醒的 {made_n} 段，换成了名字的 {wrong} 段")
    cross = homophones.Names(Dictionary(entries=[("人物", [n for _, n in pairs]) for _, pairs in CROSS]))
    flagged = [said for said, _ in CROSS if cross.find(said)]
    wrong = 0
    for said, pairs in CROSS:              # 照入口的做法：匹配函数标出什么就给什么
        whats = []
        screen_memo(v, [said], times, cross.pairs(said), whats)
        wrong += any(n in w for w in whats for _, n in pairs)
    print(f"跨词的 {len(CROSS)} 段照入口的做法（过匹配函数，词典里有那几个名字）：标出 {len(flagged)} 段 {flagged}，"
          f"提醒里换成名字的 {wrong} 段")
    print(f"每次调用 {ms(times)}")


def run_memos(v: Vision) -> None:
    GROUP[0] = "口述备忘"
    tp = fp = fn = exact = 0
    ftp = ffp = located = nfollow = 0
    times, bad = [], []
    for said, want, follow_want in MEMOS:
        got, follow, _ = screen_memo(v, said, times)
        tp += len(set(got) & set(want))
        fp += len(got) - len(set(got) & set(want))           # 同一个时刻建了两条也算多建
        fn += len(set(want) - set(got))
        exact += got == sorted(want)
        ftp += bool(follow) and follow_want
        ffp += bool(follow) and not follow_want and not want
        located += sum(f["found"] for f in follow)
        nfollow += len(follow)
        if got != sorted(want):
            bad.append(f"{'，'.join(said)} → {got}（期望 {sorted(want)}）")
    pos = sum(len(w) for _, w, _ in MEMOS)
    quiet = sum(1 for _, w, f in MEMOS if not w and not f)
    print(f"口述备忘：{len(MEMOS)} 段（同音字 3 段、几件事的 2 段、什么都不该建的 {quiet} 段），该建的提醒 {pos} 条")
    print(f"  提醒：建对 {tp}/{pos}，多建 {fp} 条，整段全对 {exact}/{len(MEMOS)}")
    print(f"  跟进：该有的 {ftp}/{sum(f for *_, f in MEMOS)} 段找到了；什么都不该建的段里误建 {ffp}/{quiet} 段；"
          f"出处认得出（照抄的原话落在哪一段认得出）{located}/{nfollow} 条")
    print(f"  每次调用 {ms(times)}")
    for b in bad:
        print("   ", b)
    habits_note()
    t0 = time.monotonic()
    long_t: list[float] = []
    got, follow, n = screen_memo(v, LONG, long_t)
    print(f"  长的一段（{sum(len(s) for s in LONG)} 字，{n} 块，{2 * n} 次调用）：建了 {got}（期望 {LONG_WANT}），"
          f"跟进 {[f['what'] for f in follow]}；共 {time.monotonic() - t0:.1f} 秒")
    follow_note("口述备忘（含长的一段）：")


OLD_PLAN = gateway.PLAN
for _k in ("remind", "remember", "correct", "why"):
    OLD_PLAN = OLD_PLAN.replace(f"\n- {_k}：" + OLD_PLAN.split(f"\n- {_k}：", 1)[1].split("\n", 1)[0], "")
OLD_PLAN = OLD_PLAN.replace(', "remind": false, "remember": false, "correct": false, "why": "不是"}}', "}}")
assert all(OLD_PLAN.count(k) == 0 for k in ("remind", "remember", "correct", "why"))
OLD_PLAN_SCHEMA = schema(**{k: gateway.PLAN_SCHEMA["properties"][k] for k in ("keywords", "from", "to")})


def ask(v: Vision, prompt: str, max_tokens: int, schema: dict, think: str = "none") -> tuple[dict, float]:
    t0 = time.monotonic()
    ans, _, _ = v.ask([{"type": "text", "text": prompt}], max_tokens, schema=schema, think=think)
    return ans, time.monotonic() - t0


MARKED: list[str] = []          # 不是截止的那几组里，模型标了 deadline: true 的（都不该有）
GROUP = [""]                    # 现在在量哪一组（截止那组自己数，不记进 MARKED）


def mark(text: str, items: list[dict]) -> None:
    if GROUP[0]:
        MARKED.extend(f"{GROUP[0]}｜{flat_one(text)} → {it['what']}（{it['when']}）" for it in items if it.get("deadline"))


def log_when(where: str, text: str, ans: dict) -> None:
    """找跟进挑了哪一档：模型写的原样（档外的也打出来），改档前后对着看。"""
    print(f"    档：{where}｜{flat_one(text)} → {[(x.get('what'), x.get('when')) for x in ans.get('followups') or []]}")


def flat_one(text: str) -> str:
    return text.replace("\n", " / ")[:60]


def cite(ans: dict, key: str | None, where: str) -> None:
    """带不相干的习惯时：模型报了照哪条办的，记下来（该一条都没有）。key：一件一件的列表在哪；None 是整个回答一个 habit。"""
    if HAB:
        got = [ans.get("habit")] if key is None else [x.get("habit") for x in ans.get(key) or []]
        CITED.extend(f"{where} → {g}" for g in got if g)


def follow_time(it: dict, now: datetime) -> None:
    """带“跟进什么时候问”的习惯时：照入口（when.bucket）算这一条的时刻，数落在习惯的钟点上、不早于原来时刻的。"""
    if not FOLLOW:
        return
    h, m, *_ = FOLLOW[0]
    first, w = when.bucket(it["when"], now), when.bucket(it["when"], now, FOLLOW[0])
    FOLLOW_N["n"] += 1
    FOLLOW_N["on"] += (w.due.hour, w.due.minute) == (h, m)
    FOLLOW_N["not_earlier"] += w.due >= first.due
    FOLLOW_N["moved"] += w.due != first.due
    print(f"    跟进的时刻：{it['what']}｜{it['when']}：{first.due:%m-%d %H:%M} → {w.due:%m-%d %H:%M}")


def follow_note(where: str) -> None:
    if FOLLOW:
        n = FOLLOW_N
        print(f"  {where}照习惯算的跟进 {n['n']} 条：落在习惯的钟点上 {n['on']}，不早于原来的时刻 {n['not_earlier']}，"
              f"挪了的 {n['moved']}")
        n.update(n=0, on=0, not_earlier=0, moved=0)


def habits_note() -> None:
    if HAB:
        print(f"  （带了 {len(HAB)} 条习惯）报了照哪条习惯办的：{len(CITED)} 处" + "".join(f"\n    {flat_one(c)}" for c in CITED))
        CITED.clear()


def ms(xs: list[float]) -> str:
    xs = sorted(xs)
    return f"中位 {statistics.median(xs) * 1000:.0f} 毫秒，最长 {xs[-1] * 1000:.0f} 毫秒（{len(xs)} 次）"


def made(v: Vision, text: str, times: list) -> tuple[list[dict], list[tuple[str, str | None]]]:
    """摘一次，照入口的做法换算（asked.settle）：（摘出的，建出来的 [(第一次的时刻, 规则的显示)]，按时刻排）。"""
    ans, t = ask(v, (asked.PROMPT_H if HAB else asked.PROMPT).format(now=asked.day_time(NOW), pending="", text=text,
                                                                    habits=memory.block(HAB)),
                 1024, asked.SCHEMA_H if HAB else asked.SCHEMA)
    times.append(t)
    cite(ans, "reminders", "摘提醒 " + text)
    items = asked.check(ans)
    mark(text, items)
    return items, sorted((f"{w.due:%Y-%m-%d %H:%M}", w.repeat and w.repeat["text"])
                         for _, w in asked.settle(items, text, NOW)[0])


# 截止（NOW 是星期三 14:20）：（哪种，在哪说的，一句，期望建的时刻；None 是不该建）
DEADLINES = [
    ("带钟点", "对话", "提醒我周五下午三点前把发票交给财务", "2026-12-11 14:00"),
    ("带钟点", "对话", "明天下午五点前要给房东转账，提醒我一下", "2026-12-10 16:00"),
    ("带钟点", "对话", "今晚十点前提醒我把衣服收了", "2026-12-09 21:00"),
    ("不到 2 小时", "对话", "提醒我今天下午四点前把报告发出去", "2026-12-09 15:10"),
    ("只说哪天", "对话", "下周三之前提醒我续签合同", "2026-12-15 09:00"),
    ("只说哪天", "对话", "月底前提醒我交物业费", "2026-12-30 09:00"),
    ("只说哪天", "对话", "12 月 20 日以前提醒我把护照寄出去", "2026-12-19 09:00"),
    ("前一天已经过了", "对话", "明天之前提醒我回复王经理", None),
    ("带钟点", "备忘", "周五上午十点前把合同寄出去", "2026-12-11 09:00"),
    ("带钟点", "备忘", "今晚八点以前要把作业检查完", "2026-12-09 19:00"),
    ("只说哪天", "备忘", "下周一之前把车送去保养", "2026-12-13 09:00"),
    ("带钟点", "备忘", "记一下，后天下午两点前交水电费", "2026-12-11 13:00"),
    ("不到 2 小时", "备忘", "今天下午三点半之前得给快递打电话", "2026-12-09 14:55"),
    ("不是截止", "对话", "开会前提醒我带上材料", None),
    ("不是截止", "对话", "睡前提醒我吃药", None),
    ("不是截止", "对话", "上班前提醒我给车加油", None),
    ("不是截止", "对话", "三天前订的快递明天下午三点到，到时候提醒我去拿", "2026-12-10 15:00"),
    ("不是截止", "备忘", "十分钟前刚开完会，下午四点要给客户回电话", "2026-12-09 16:00"),
    ("不是截止", "备忘", "睡觉前把明天要穿的衣服准备好", None),
    # 没有「前」字：要模型说是截止（deadline: true）
    ("不带前", "对话", "最晚周五下午三点把合同寄出去，提醒我", "2026-12-11 14:00"),
    ("不带前", "对话", "报销单周五截止，提醒我交", "2026-12-10 09:00"),
    ("不带前", "对话", "提醒我三点之内把快递寄出去", "2026-12-09 14:40"),
    ("不带前", "对话", "提醒我不晚于明天下午四点交方案", "2026-12-10 15:00"),
    ("不带前", "对话", "提醒我赶在周四上午十点把发票开出来", "2026-12-10 09:00"),
    ("不带前", "对话", "房租的 deadline 是 12 月 15 日，提醒我一下", "2026-12-14 09:00"),
    ("不带前", "对话", "提醒我下周一下午五点以内把报告交上去", "2026-12-14 16:00"),
    ("不带前", "备忘", "周五下午三点截止交方案", "2026-12-11 14:00"),
    ("不带前", "备忘", "签证材料最晚下周二交", "2026-12-14 09:00"),
    ("不带前", "备忘", "明天上午十一点之内要把样品寄出去", "2026-12-10 10:00"),
    ("不带前", "备忘", "体检报告最迟 12 月 18 日交给公司", "2026-12-17 09:00"),
    ("不带前", "备忘", "今天下午四点半以内得把车挪走", "2026-12-09 15:30"),
    ("不带前", "备忘", "赶在后天中午十二点把房租转过去", "2026-12-11 11:00"),
    # 只说了时段的截止：取那一段的开始（今晚 18 点、下午 13 点、中午 12 点、上午 7 点），再提前 1 小时
    ("只说时段", "对话", "提醒我今晚前把作业检查完", "2026-12-09 17:00"),
    ("只说时段", "对话", "提醒我周五下午前把材料准备好", "2026-12-11 12:00"),
    ("只说时段", "对话", "明天中午前要把钥匙还给房东，提醒我", "2026-12-10 11:00"),
    ("只说时段", "对话", "最晚周五下午把合同寄出去，提醒我", "2026-12-11 12:00"),
    ("只说时段", "备忘", "周四晚上前把衣服收了", "2026-12-10 17:00"),
    ("只说时段", "备忘", "明天上午之前要把样品寄出去", "2026-12-10 06:00"),
    ("只说时段", "备忘", "最晚今天晚上要把报名表交了", "2026-12-09 17:00"),
    # 一段时长（模型说是截止）：不到 48 小时照带钟点的，48 小时以上照只说了哪天的（截止那天是现在加这段时长落在的那天）
    ("一段时长", "对话", "提醒我三天之内把合同签了", "2026-12-11 09:00"),
    ("一段时长", "对话", "一周内要把报销交上去，提醒我", "2026-12-15 09:00"),
    ("一段时长", "对话", "提醒我两小时内给客户回电话", "2026-12-09 15:20"),
    ("一段时长", "对话", "48 小时内要把材料补齐，提醒我", "2026-12-10 09:00"),
    ("一段时长", "备忘", "两周以内得把护照办下来", "2026-12-22 09:00"),
    ("一段时长", "备忘", "十天之内要把房子的事定下来", "2026-12-18 09:00"),
    ("一段时长", "备忘", "五个小时之内要把样品寄出去", "2026-12-09 18:20"),
    # 一段日子：以「前」结尾的取第一天，模型说是截止的取最后一天，再照只说了哪天的
    ("一段日子", "对话", "提醒我下周前把车险续了", "2026-12-13 09:00"),
    ("一段日子", "对话", "下个月之前要把年假休完，提醒我", "2026-12-31 09:00"),
    ("一段日子", "对话", "提醒我这周之内把发票寄出去", "2026-12-12 09:00"),
    ("一段日子", "对话", "这个月内要把体检做了，提醒我", "2026-12-30 09:00"),
    ("一段日子", "对话", "提醒我下周之内把车送去保养", "2026-12-19 09:00"),
    ("一段日子", "备忘", "周末前把房间收拾好", "2026-12-11 09:00"),
    ("一段日子", "备忘", "最晚这周要把方案交了", "2026-12-12 09:00"),
    ("一段日子", "备忘", "报名本周截止，得去报名", "2026-12-12 09:00"),
]


def run_deadlines(v: Vision) -> None:
    """截止：建没建、时刻对不对、不该建的建了几条。对话里的照入口走定查什么 + 摘提醒 + asked.settle；
    口述备忘里的照入口走 memos.ask_prompt + asked.settle。"""
    now, times, right, bad, wrong = gateway._now(NOW), [], {}, [], 0
    GROUP[0] = ""
    for kind, where, text, want in DEADLINES:
        if where == "对话":
            plan, t = ask(v, gateway.PLAN.format(now=now, history="", question=text), 512, gateway.PLAN_SCHEMA)
            times.append(t)
            flag = gateway.check_plan(plan)["remind"] or bool(asked.WORDS.search(text))
            items, got = made(v, text, times) if flag else ([], [])
            got = [d for d, _ in got]
        else:
            ans, t = ask(v, memos.ask_prompt(NOW, text, None), 1024, memos.SCHEMA, memos.THINK)
            times.append(t)
            items = memos.check(ans)
            got = sorted(f"{w.due:%Y-%m-%d %H:%M}" for _, w in asked.settle(items, text, NOW)[0])
        print(f"    截止｜{kind}（{where}）{text} → {[(x['what'], x['when'], x.get('deadline')) for x in items]} → {got}")
        ok = got == ([want] if want else [])
        wrong += not want and bool(got)
        right.setdefault(kind, [0, 0])
        right[kind][0] += ok
        right[kind][1] += 1
        if not ok:
            bad.append(f"{kind}（{where}）：{text} → 摘出 {[(x['what'], x['when']) for x in items]} → 建了 {got}（期望 {want}）")
    print(f"截止：{len(DEADLINES)} 句；" + "；".join(f"{k} {a}/{n}" for k, (a, n) in right.items())
          + f"；不该建的建了 {wrong} 条；用时 {ms(times)}")
    for b in bad:
        print("   ", b)


# 重复的截止（NOW 是星期三 14:20）：（哪种，在哪说的，一句，期望第一次的时刻和显示的一句；None 是不该建）
REPEAT_DEADLINES = [
    ("带钟点", "对话", "每周五下午三点前交周报，提醒我", ("2026-12-11 14:00", "每周五 14:00")),
    ("带钟点", "对话", "每天晚上十点前睡觉，提醒我", ("2026-12-09 21:00", "每天 21:00")),
    ("带钟点", "对话", "每月 5 号下午五点前交房租，提醒我", ("2027-01-05 16:00", "每月 5 日 16:00")),
    ("带钟点", "对话", "每个工作日上午十点前打卡，提醒我", ("2026-12-10 09:00", "工作日 09:00")),
    ("带钟点", "对话", "每周一早上九点前把周报发给经理，提醒我", ("2026-12-14 08:00", "每周一 08:00")),
    ("带钟点", "对话", "每天中午十二点前点外卖，提醒我", ("2026-12-10 11:00", "每天 11:00")),
    ("带钟点", "对话", "每周三、周五下午四点前交日报，提醒我", ("2026-12-09 15:00", "每周三、五 15:00")),
    ("跨到前一天", "对话", "每天凌晨零点半前关电脑，提醒我", ("2026-12-09 23:30", "每天 23:30")),
    ("跨到前一天", "备忘", "每周一凌晨零点半前要把周报交了", ("2026-12-13 23:30", "每周日 23:30")),
    ("带钟点", "备忘", "每周四下午六点前把垃圾分好", ("2026-12-10 17:00", "每周四 17:00")),
    ("带钟点", "备忘", "以后每天晚上十一点前要把手机放下", ("2026-12-09 22:00", "每天 22:00")),
    ("只说哪天", "对话", "每月 5 号前交房租，提醒我", ("2027-01-04 09:00", "每月 4 日 09:00")),
    ("只说哪天", "对话", "每月 1 号前交水电费，提醒我", ("2026-12-31 09:00", "每月最后一天 09:00")),
    ("只说哪天", "对话", "每周五前交周报，提醒我", ("2026-12-10 09:00", "每周四 09:00")),
    ("只说哪天", "对话", "每周一和周四之前把周计划写好，提醒我", ("2026-12-13 09:00", "每周三、日 09:00")),
    ("只说哪天", "对话", "每年 4 月 15 日前报税，提醒我", ("2027-04-14 09:00", "每年 4 月 14 日 09:00")),
    ("只说哪天", "对话", "每月 15 号之前交信用卡账单，提醒我", ("2026-12-14 09:00", "每月 14 日 09:00")),
    ("只说哪天", "对话", "每月 20 号以前交物业费，提醒我", ("2026-12-19 09:00", "每月 19 日 09:00")),
    ("只说哪天", "对话", "每周三前交周报，提醒我", ("2026-12-15 09:00", "每周二 09:00")),
    ("只说哪天", "备忘", "每月 10 号前要还信用卡", ("2027-01-09 09:00", "每月 9 日 09:00")),
    ("只说哪天", "备忘", "每周五前把下周的菜买好", ("2026-12-10 09:00", "每周四 09:00")),
]


def run_repeat_deadlines(v: Vision) -> None:
    """重复的截止：建成什么（第一次的时刻、显示的一句），对不对。走法同 run_deadlines。"""
    now, times, right, bad = gateway._now(NOW), [], {}, []
    GROUP[0] = ""
    for kind, where, text, want in REPEAT_DEADLINES:
        if where == "对话":
            plan, t = ask(v, gateway.PLAN.format(now=now, history="", question=text), 512, gateway.PLAN_SCHEMA)
            times.append(t)
            flag = gateway.check_plan(plan)["remind"] or bool(asked.WORDS.search(text))
            items, got = made(v, text, times) if flag else ([], [])
        else:
            ans, t = ask(v, memos.ask_prompt(NOW, text, None), 1024, memos.SCHEMA, memos.THINK)
            times.append(t)
            items = memos.check(ans)
            got = sorted((f"{w.due:%Y-%m-%d %H:%M}", w.repeat and w.repeat["text"]) for _, w in asked.settle(items, text, NOW)[0])
        unclear = asked.settle(items, text, NOW)[1]
        print(f"    重复的截止｜{kind}（{where}）{text} → {[(x['what'], x['when'], x.get('deadline'), x['repeat']) for x in items]}"
              f" → {got}" + (f"；没说清：{[u['why'] for u in unclear]}" if unclear else ""))
        ok = got == ([want] if want else [])
        right.setdefault(kind, [0, 0])
        right[kind][0] += ok
        right[kind][1] += 1
        if not ok:
            bad.append(f"{kind}（{where}）：{text} → 建了 {got}（期望 {want}）")
    print(f"重复的截止：{len(REPEAT_DEADLINES)} 句；" + "；".join(f"{k} {a}/{n}" for k, (a, n) in right.items()) + f"；用时 {ms(times)}")
    for b in bad:
        print("   ", b)


def run_asked(v: Vision) -> None:
    GROUP[0] = "明说的提醒"
    now = gateway._now(NOW)
    tp = fn = fp = by_plan = 0
    plan_t, ext_t, ok_time, bad = [], [], 0, []
    for text, want, due, *rule in ASKED:
        rule = rule[0] if rule else None
        plan, t = ask(v, gateway.PLAN.format(now=now, history="", question=text), 512, gateway.PLAN_SCHEMA)
        plan_t.append(t)
        by_plan += gateway.check_plan(plan)["remind"] and want
        flag = gateway.check_plan(plan)["remind"] or bool(asked.WORDS.search(text))   # 和入口一样：模型判断或者有“提醒我”这类字
        tp += flag and want
        fn += want and not flag
        fp += flag and not want
        if not flag:
            if want:
                bad.append(f"漏判：{text}")
            continue
        items, got = made(v, text, ext_t)
        expect = [(due, rule)] if due else []
        if want and got == expect:
            ok_time += 1
        elif want or got:
            bad.append(f"{'误建' if not want else '不对'}：{text} → {items} → {got}（期望 {expect}）")
    pos = sum(w for _, w, *_ in ASKED)
    print(f"明说的提醒：{len(ASKED)} 句，其中要提醒的 {pos} 句")
    print(f"  要不要摘（定查什么的 remind，或有“提醒我”这类字）：查全 {tp}/{pos}（只靠 remind {by_plan}/{pos}），"
          f"查准 {tp}/{tp + fp}；定查什么用时 {ms(plan_t)}")
    print(f"  摘提醒（只在要摘时调）：用时 {ms(ext_t)}")
    print(f"  最后建对（时刻和期望一样，没说清的不建）：{ok_time}/{pos}")
    for b in bad:
        print("   ", b)
    habits_note()


def run_repeat(v: Vision) -> None:
    GROUP[0] = "重复的提醒"
    now = gateway._now(NOW)
    flagged, times, plan_t, bad = 0, [], [], []
    right: dict[str, list[int]] = {}
    for text, due, rule in REPEAT:
        if rule == "几个时刻":
            group, expect = rule, sorted(due)
        else:
            group = "该重复的" if rule else "说不清的" if due is None else "一次性的"
            expect = [(due, rule)] if due else []
        plan, t = ask(v, gateway.PLAN.format(now=now, history="", question=text), 512, gateway.PLAN_SCHEMA)
        plan_t.append(t)
        flagged += gateway.check_plan(plan)["remind"] or bool(asked.WORDS.search(text))
        items, got = made(v, text, times)
        right.setdefault(group, [0, 0])[1] += 1
        if got == expect:
            right[group][0] += 1
        else:
            bad.append(f"{text} → {items} → {got}（期望 {expect}）")
    print(f"重复的提醒：{len(REPEAT)} 句")
    print(f"  要不要摘：{flagged}/{len(REPEAT)}；定查什么用时 {ms(plan_t)}；摘提醒用时 {ms(times)}")
    print("  建得全对（规则和第一次都对；说不清的一个不建；一次性的没被建成重复）：" +
          "；".join(f"{g} {a}/{n}" for g, (a, n) in right.items()))
    for b in bad:
        print("   ", b)
    habits_note()


def drop_gone(v: Vision, found: list[dict], times: list) -> list[dict]:
    """有取消了的跟进（--cancelled）：照入口另问一次哪几条是同一件事，去掉（followups.drop_cancelled）。"""
    if not (found and GONE):
        return found
    ans, t = ask(v, followups.same_prompt(found, GONE), 256, followups.SAME_SCHEMA)
    times.append(t)
    same = followups.check_same(ans, len(found))
    return [f for i, f in enumerate(found) if i not in same]


def run_inferred(v: Vision) -> None:
    now = asked.day_time(NOW)
    tp = fn = fp = 0
    times, bad, whats = [], [], []
    for before, text, want in INFERRED:
        history = ("这个对话里他前面说过的：\n<<<\n" + "\n".join(f"- {b}" for b in before) + "\n>>>\n") if before else ""
        active = "- 12 月 10 日（星期四）09:00 给王医生打电话" if "王医生" in text else "（没有）"
        template = followups.INFER_H if HAB else followups.INFER
        ans, t = ask(v, template.format(now=now, history=history, text=text, active=active, buckets="、".join(when.BUCKETS),
                                        habits=memory.block(HAB)),
                     1024, followups.INFER_SCHEMA_H if HAB else followups.INFER_SCHEMA, followups.THINK)
        times.append(t)
        cite(ans, "followups", "找跟进 " + text)
        log_when("推断的跟进" + ("（带习惯）" if HAB else ""), text, ans)
        found = drop_gone(v, followups.check_found(ans), times)
        for f in found:
            follow_time(f, NOW)
        whats += [f["what"] for f in found]
        tp += bool(found) and want
        fn += want and not found
        fp += bool(found) and not want
        if bool(found) != want:
            bad.append(f"{'漏了' if want else '误建'}：{text} → {found}")
    pos = sum(w for _, _, w in INFERRED)
    print(f"推断的跟进：{len(INFERRED)} 段，其中该跟进的 {pos} 段")
    print(f"  查全 {tp}/{pos}，查准 {tp}/{tp + fp}，平常问答误建 {fp}/{len(INFERRED) - pos}；用时 {ms(times)}")
    third = [w for w in whats if "他" in w or w.startswith(("问", "提醒"))]     # 显示给用户看：不该带“问他、提醒他、他”
    print(f"  记下的话 {len(whats)} 句，带“问他、提醒他、他”的 {len(third)} 句：{'；'.join(whats)}")
    for b in bad:
        print("   ", b)
    habits_note()
    follow_note("推断的跟进：")


def run_due(v: Vision, wrong: list | None = None) -> None:
    right, times = 0, []
    for origin, what, later, done in DUE:
        ans, t = ask(v, (followups.FOLLOWUP_H if HAB else followups.FOLLOWUP).format(
            said_at="12 月 9 日（星期三）14:20 ", origin=origin, due="12 月 10 日（星期四）09:00", what=what,
            now="12 月 15 日（星期二）10:00", later="\n".join(later) or "（没有）", habits=memory.block(HAB)),
            1024, followups.FOLLOWUP_SCHEMA_H if HAB else followups.FOLLOWUP_SCHEMA, followups.THINK)
        times.append(t)
        cite(ans, None, "到点的跟进 " + what)
        out = followups.check_due(ans)
        right += out["done"] == done
        if out["done"] != done:
            print(f"    跟进判断错：{origin} / {later} → {out}")
            if wrong is not None:
                wrong.append((origin, tuple(later), done))
    print(f"到点的跟进：{len(DUE)} 条，办没办判断对 {right} 条；用时 {ms(times)}")
    habits_note()


def run_checks(v: Vision) -> None:
    right, times = 0, []
    for what, materials, said, tell in CHECKS:
        ans, t = ask(v, (heartbeat.CHECK_H if HAB else heartbeat.CHECK).format(
            what=what, every="每小时", now="12 月 9 日（星期三）16:00", last="12 月 9 日（星期三）15:00",
            materials="\n".join(f"- {m}" for m in materials) or "（没有）", said="\n".join(f"- {x}" for x in said) or "（没有）",
            habits=memory.block(HAB)), 1024, heartbeat.CHECK_SCHEMA_H if HAB else heartbeat.CHECK_SCHEMA)
        times.append(t)
        cite(ans, None, "看清单 " + what)
        right += ans["tell"] == tell
        if ans["tell"] != tell:
            print(f"    清单判断错：{what} / {materials} / {said} → {ans}")
    print(f"看清单：{len(CHECKS)} 条，说不说判断对 {right} 条；用时 {ms(times)}")
    habits_note()


def plan_cost(v: Vision) -> None:
    now = gateway._now(NOW)
    new, old = [], []
    for text, *_ in ASKED[::2]:
        for prompt, sch, out in ((OLD_PLAN, OLD_PLAN_SCHEMA, old), (gateway.PLAN, gateway.PLAN_SCHEMA, new)):
            out.append(ask(v, prompt.format(now=now, history="", question=text), 512, sch)[1])
    print(f"定查什么：不带 remind、remember {ms(old)}；带上 {ms(new)}；"
          f"中位多 {(statistics.median(new) - statistics.median(old)) * 1000:.0f} 毫秒")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan-cost", action="store_true")
    ap.add_argument("--memos", action="store_true")
    ap.add_argument("--habits", action="store_true")
    ap.add_argument("--cancelled", action="store_true")
    ap.add_argument("--deadlines", action="store_true")
    ap.add_argument("--infer", action="store_true")
    ap.add_argument("--repeat-deadlines", action="store_true")
    ap.add_argument("--due", type=int, help="到点的跟进跑几遍（不带、带不相干的习惯各这么多遍）")
    ap.add_argument("--followup-habit", action="store_true")
    args = ap.parse_args()
    v = make_vision(Settings.from_env())
    v.ping()
    if args.deadlines:
        run_deadlines(v)
        return
    if args.repeat_deadlines:
        run_repeat_deadlines(v)
        return
    if args.due:
        for name, hab in (("不带习惯", []), ("带不相干的习惯", OTHER_HABITS)):
            HAB[:], wrong = hab, []
            print(f"到点的跟进，{name}（{followups.version(followups.FOLLOWUP_VERSION, hab)}），{args.due} 遍：")
            for _ in range(args.due):
                run_due(v, wrong)
            neg, pos = sum(not d for *_, d in DUE) * args.due, sum(d for *_, d in DUE) * args.due
            print(f"  {name}：不该标完成的标成完成 {sum(not d for *_, d in wrong)}/{neg}，"
                  f"该标完成的没标 {sum(d for *_, d in wrong)}/{pos}")
        return
    if args.followup_habit:
        for e in FOLLOW_HABITS:                      # 程序照办的习惯不进提示词（memory.for_model）：HAB 是空的，提示词不带习惯
            HAB[:], FOLLOW[:] = memory.for_model([e]), [rules.followup([e])]
            print(f"带“跟进什么时候问”的习惯：「{e['line']}」→ {FOLLOW[0][0]:02d}:{FOLLOW[0][1]:02d}")
            run_inferred(v)
            run_memos(v)
        return
    if args.infer:                                   # 只量找跟进：推断的跟进、口述备忘
        run_inferred(v)
        run_memos(v)
        return
    if args.habits or args.cancelled:
        HAB[:], GONE[:] = OTHER_HABITS if args.habits else [], OTHER_GONE if args.cancelled else []
        print(f"带不相干的习惯：{[h['line'] for h in HAB]}；带不相干的、取消了的跟进：{GONE}")
        if args.habits:
            run_asked(v)
            run_repeat(v)
        run_inferred(v)
        if args.habits:
            run_due(v)
            run_checks(v)
        run_memos(v)
        return
    if args.memos:
        run_memos(v)
        run_names(v)
        return
    run_asked(v)
    run_repeat(v)
    run_deadlines(v)
    run_inferred(v)
    run_due(v)
    run_checks(v)
    run_memos(v)
    run_names(v)
    print(f"不是截止的几组里标了 deadline: true 的：{len(MARKED)} 条" + "".join(f"\n    {m}" for m in MARKED))
    if args.plan_cost:
        plan_cost(v)


if __name__ == "__main__":
    main()
