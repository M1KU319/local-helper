"""在真的本地模型（在用的那个，docs/模型接口.md）上量：他的话里带引号、反斜杠、花括号、换行、贴进来的 JSON 或代码时，
各个提示词的回答还是不是合格的 JSON。话全是编的，不碰总账。

  python scripts/quote_eval.py              每个提示词 8 句（中文双引号、英文双引号、单引号、书名号、反斜杠、花括号、换行、
                                              贴进来的 JSON 或代码，各一句），每句跑 3 遍，数回答不合格式的次数（BadAnswer，
                                              回答格式由入口同一段查回答的代码查）
  python scripts/quote_eval.py --only 摘提醒  只量一个（名字见 CASES）
  python scripts/quote_eval.py --runs 5      每句跑几遍

改了这些提示词就跑一遍，数写进 docs/模型接口.md「话里带引号」。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from local_helper import gateway, sensitive  # noqa: E402
from local_helper.config import Settings  # noqa: E402
from local_helper.secretary import asked, correct, followups, heartbeat, learn, memory, memos, plain, remember, setting, standing, when  # noqa: E402
from local_helper.vision import BadAnswer, Vision, make_vision  # noqa: E402

NOW = datetime(2026, 12, 9, 14, 20, tzinfo=ZoneInfo("Europe/London"))    # 星期三下午
DAY = asked.day_time(NOW)

QUESTIONS = [
    "我上周看的那篇“大模型推理优化”的文章叫什么",
    '搜一下 "Project Atlas" 的会议纪要在哪',
    "帮我找找那个叫‘年终总结’的文档",
    "我上次在哪看到《三体》的电子版",
    r"C:\Users\lee\Documents\报告.docx 是哪天改的",
    '配置 {"timeout": 30, "retry": 3} 是在哪个项目里出现的',
    "昨天下午那个会\n他们说的“下周上线”到底是哪天",
    "这个报错我之前是怎么解决的：\n```\nKeyError: 'name'\n  File \"app.py\", line 12\n```",
]
MATERIALS = "\n".join(f"[{k}] {m}" for k, m in enumerate([
    '12-08 21:05 屏幕｜微信｜张三：张三说“Project Atlas 下周三上线”，配置改成了 {"timeout": 30, "retry": 3}',
    r"12-08 15:00 屏幕｜Finder｜C:\Users\lee\Documents：报告.docx 修改于 12-07 18:22",
    '12-07 10:00 屏幕｜Terminal｜app.py：KeyError: \'name\'，File "app.py", line 12；后来把 data["name"] 改成 data.get("name")',
    '12-06 20:00 屏幕｜Safari｜知乎：在看《三体》电子版，旁边一篇文章叫 "LLM Inference Optimization"（“大模型推理优化”）',
    "12-05 09:30 屏幕｜Word｜‘年终总结’.docx：写到第三节",
], 1))
FACTS = [("f1", "妈妈叫王芳"), ("f2", "微信名叫“小鱼儿”"), ("f3", '英文名叫 "Leo"'), ("f4", r"工作文件在 D:\Work 里")]
ASKED = [
    "明天上午10点提醒我把“季度报告”发给老板",
    '周五下午3点提醒我看一下 "Project Atlas" 的进度',
    "后天晚上8点提醒我读‘小王子’第三章",
    "明天提醒我把《三体》还给图书馆",
    r"下午4点提醒我备份 C:\Users\lee\Documents\报告 这个文件夹",
    '明天上午提醒我把配置里的 {"timeout": 30} 改成 60',
    "明天早上9点提醒我\n给张三回电话说“方案可以”",
    '今晚10点提醒我查一下这段为什么报错：\n```python\nprint(f"hello {name}")\n```',
]
MEMOS = [
    "明天上午十点要把“季度报告”发给老板",
    '周五下午三点看一下 "Project Atlas" 的进度',
    "后天晚上八点读‘小王子’第三章",
    "明天把《三体》还给图书馆",
    r"下午四点备份 C:\Users\lee\Documents 这个文件夹",
    '明天上午把配置里的 {"timeout": 30} 改成 60',
    "明天早上九点\n给张三回电话说“方案可以”",
    '今晚十点查一下 print(f"hello {name}") 为什么报错',
]
INFERS = [
    "我把“季度报告”发给老板了，他说下周回复",
    '刚投了 "Senior Engineer" 那个职位，等通知',
    "朋友说‘下个月还钱’，看他守不守信",
    "借给小李的《三体》他说看完就还",
    r"新电脑上 C:\Users\lee 下的文件还没迁完，明天继续",
    '提交了 PR，把 {"timeout": 60} 合进去了，等 review',
    "明天下午面试\n对方说“带上作品集”",
    '部署脚本报错了：\n```\nError: "config.json" not found\n```\n运维说今晚修',
]
MEMO_INFERS = [
    "我把“季度报告”发给老板了\n他说下周回复",
    '刚投了 "Senior Engineer" 那个职位\n等通知吧',
    "朋友说‘下个月还钱’\n看他守不守信",
    "借给小李的《三体》\n他说看完就还",
    r"新电脑上 C:\Users\lee 下面的文件还没迁完" + "\n明天继续",
    '提交了 PR 把 {"timeout": 60} 合进去了\n等 review',
    "明天下午面试\n对方说“带上作品集”",
    '部署脚本报错了 Error: "config.json" not found\n运维说今晚修',
]
# 到点的跟进：（他当时说的，记下的跟进，后来的消息）
DUE = [
    ("我把“季度报告”发给老板了，他说下周回复", "老板对“季度报告”回复了没有", []),
    ('刚投了 "Senior Engineer" 那个职位', '"Senior Engineer" 那个职位有回音了吗', ['HR 说 "下周安排面试"']),
    ("朋友说‘下个月还钱’", "朋友还钱了没有", ["他说‘再等等’"]),
    ("借给小李的《三体》他说看完就还", "小李把《三体》还了吗", []),
    (r"新电脑上 C:\Users\lee 下的文件还没迁完", r"C:\Users\lee 下的文件迁完了没有", [r"D:\Backup 也要拷"]),
    ('提交了 PR，把 {"timeout": 60} 合进去了', "PR 合并了没有", ['reviewer 说把 {"timeout": 60} 改成 {"timeout": 90}']),
    ("明天下午面试\n对方说“带上作品集”", "面试怎么样了", ["面试完了\n感觉还行，他们说“等通知”"]),
    ('部署脚本报错 Error: "config.json" not found', "部署脚本的报错修好了吗", ["```\nexit code 1\n```"]),
]
# 看清单：（要看的事，查到的资料）
CHECKS = [
    ("有没有标着“紧急”的邮件", ["12-09 15:20 Mail：主题“紧急：合同今天要签”，发件人张三"]),
    ('"Project Atlas" 的进度', ['Slack：#atlas 频道里说 "v2 delayed to Friday"']),
    ("‘房租’扣款", ["银行短信：‘房租’扣款 1200 英镑"]),
    ("《三体》到货没有", ["亚马逊：《三体》已发货，明天到"]),
    (r"C:\Builds 里的构建有没有失败", [r"屏幕｜Terminal：C:\Builds\nightly 失败，exit code 1"]),
    ("服务器告警", ['Grafana：告警 {"cpu": 95, "host": "web-1"}']),
    ("老板的消息", ["微信｜周明瀚：明天开会\n带上“方案”"]),
    ("测试有没有挂", ['GitHub Actions：```\nFAILED tests/test_api.py::test_login - AssertionError: "200" != "401"\n```']),
]
REMEMBERS = [
    "记住我的微信名叫“小鱼儿”",
    '以后邮件开头都写 "Hi team,"',
    "以后回我的时候别用‘亲’这个字",
    "记住我最喜欢的书是《百年孤独》",
    r"记住我的工作文件都放在 D:\Work\报告 里",
    '以后给我写 Python 都用 f"{x}" 这种写法',
    "以后都叫我“老李”\n别叫我李先生",
    '记住我常用的编辑器配置：\n```json\n{"theme": "dark", "tabSize": 4}\n```',
]
# 填值：文件里一行一条，没有换行；换行那一句换成另一句带英文双引号的
FILLS = ["微信名叫“小鱼儿”", '英文名叫 "Leo" Li', "小名叫‘豆豆’", "最喜欢的书是《百年孤独》", r"工作文件在 D:\Work\李明 里",
         '常用配置是 {"theme": "dark"}', '邮件签名写 "Best, Leo"', '常用命令是 git log --format="%h %s"']
FILL_HABITS = ["邮件开头都写“您好”", '邮件结尾都写 "Best regards"', "别用‘亲’称呼我", "推荐书先推《三体》这类科幻",
               r"文件都存到 D:\Work 下面", '代码里的字符串都用 f"{x}" 格式化', '英文邮件的称呼用 "Dear {name}"',
               '给周明瀚的邮件都抄送 "li@example.com"']
SHOWN = {"r1": {"show": "提醒「交房租」（12 月 10 日（星期四）09:00），你明说要提醒的"},
         "r2": {"show": "提醒「报告交了没有」（12 月 11 日（星期五）09:00），我自己要回头问你的跟进"},
         "r3": {"show": "提醒「交水费」（12 月 12 日（星期六）09:00），你明说要提醒的"},
         "r4": {"show": "提醒「把《三体》还给图书馆」（12 月 10 日（星期四）09:00），你明说要提醒的"},
         "r5": {"show": '提醒「把配置里的 {"timeout": 30} 改成 60」（12 月 10 日（星期四）09:00），你明说要提醒的'},
         "h3": {"show": r"记下的习惯：文件都存到 D:\Work 下面"}}
CORRECTS = [
    "“交房租”那个提醒不用了",
    '把 "交水费" 改到下午三点',
    "‘报告交了没有’那个别跟进了",
    "《三体》那个提醒取消吧，已经还了",
    r"刚才记的 D:\Work 那条撤销",
    '{"timeout": 30} 那个提醒不用了',
    "交房租那个\n改到明天下午四点",
    "这个提醒删掉：```交水费```",
    '把“交水费”那条改成 "交电费"',
    'timeout 那条改成把 {"timeout": 30} 改成 {"timeout": 90}',
]
_AT = lambda why, reason: learn.Case("a", "看文件", "12 月 10 日（星期四）09:00", why, "时间从 12 月 10 日（星期四）09:00 改到 10:30", reason, 0)          # noqa: E731
_FOLLOW = lambda reason: learn.Case("b", "“季度报告”老板回了没有", "记下了，到时候回头问你：“季度报告”老板回了没有", "你 12 月 9 日 14:20 说的那句话里提到", "取消了这条提醒", reason, 0)          # noqa: E731
_NO_HOUR = "你说“周四看文件”；没说几点，我定了上午 9:00"
LEARNS = [_FOLLOW("“季度报告”我自己会盯"), _AT('你说 "Thursday morning"；没说几点，我定了上午 9:00', '我说的 "morning" 是十点以后'), _FOLLOW("别跟我说‘加油’这种话"), _FOLLOW("《三体》这种事不用跟进"),
          _AT(r"你说“把 D:\Work\2026 看完”；没说几点，我定了上午 9:00", r"D:\Work 里的都要晚点"), _AT(_NO_HOUR, '日程表里写的是 {"start": "10:30"}'), _FOLLOW("那天不在家\n下次也一样"),
          _AT(_NO_HOUR, '邮件结尾都写 "Best regards"')]
# 认取消过的：（新找出的跟进，取消过的）
SAMES = [
    (["老板对“季度报告”回复了没有"], ["“季度报告”老板回了吗"]),
    (['"Senior Engineer" 职位有回音了吗'], ["面试结果出来了吗"]),
    (["朋友‘还钱’了没有"], ["车险续了没有"]),
    (["小李把《三体》还了吗"], ["《三体》还回来了吗"]),
    ([r"C:\Users\lee 的文件迁完了没有"], ["论文投出去了没有"]),
    (['PR 里的 {"timeout": 60} 合并了吗'], ["PR 合并了没有"]),
    (["面试怎么样了", "作品集“交了”没有"], ["体检报告拿到没有"]),
    (['部署脚本 Error: "config.json" not found 修好了吗'], ["```exit code 1``` 修好了吗"]),
]


def _plan(q):
    return gateway.PLAN.format(now=gateway._now(NOW), history="", question=q), 512, gateway.PLAN_SCHEMA, gateway.check_plan


def _prepare(q, facts=False):
    """挑资料：查回答，另算改写的问题照抄了几个字（网关的 copied_question：他原话里有的不算）。"""
    kw = dict(now=gateway._now(NOW), history="", question=q, materials=MATERIALS, seen="（没有）",
              types="、".join(gateway.ENTITY_TYPES), facts="\n".join(f"{i}：{x}" for i, x in FACTS))

    def check(a):
        out = gateway.check_prepare(a, {i for i, _ in FACTS} if facts else None)
        return {**out, "copied_question": gateway.copied([out["question"]], MATERIALS, q)}
    return ((gateway.PREPARE_FACTS if facts else gateway.PREPARE).format(**kw), 4096,
            gateway.PREPARE_FACTS_SCHEMA if facts else gateway.PREPARE_SCHEMA, check)


def _scan(q):
    """发出前再看一遍：要发的那一段是换过代号的问题加一条资料。"""
    text = f"{q}\n\n查到的资料:\n- 12 月 8 日 13 点,<人物1>在<账号1>里说「下周上线」,文件在 ~\\Documents\\报告.docx。"
    return gateway.SCAN.format(text=text, types="、".join(gateway.SCAN_TYPES)), 1024, gateway.SCAN_SCHEMA, \
        lambda a: gateway.check_scan(a, text)[0]


def _sensitive(q):
    """认私事：这一轮新加的那条是换过代号的问题加两条资料，一条是他自己的私事（体检），一条带引号、路径。"""
    text = gateway.user_message(q, [
        "12 月 8 日 13 点,<人物1>在<账号1>里说「下周上线」,文件在 ~\\Documents\\报告.docx。",
        "12 月 5 日,<机构1>的短信:你的体检报告出来了,“血脂偏高”,请周五来复查。"])
    ((prompt, most, shape, part),) = sensitive.asks(text)
    return prompt, most, shape, lambda a: sensitive.check(a, part)


def _also(q):
    return gateway.ALSO_PROMPT.format(history="", question=q), 256, gateway.ALSO_SCHEMA, lambda a: a["words"]


def _local(q, opened=None):
    """只在本机答：他的原话、原始的资料（真名）、关于他的事。opened：打开看了全文，再问的那一次。"""
    prompt = gateway.local_prompt(NOW, "", q, MATERIALS, [x for _, x in FACTS], ["回答都用中文"], None, opened=opened)
    return prompt, 2048, gateway.LOCAL_OPENED_SCHEMA if opened else gateway.LOCAL_SCHEMA, lambda a: a.get("open") or gateway.check_local(a)


def _check_list(ans):
    tell, msg, alert = ans.get("tell"), ans.get("message"), ans.get("alert")      # 照 heartbeat.check
    if not (isinstance(tell, bool) and isinstance(msg, str) and isinstance(alert, str) and (not tell or msg.strip())):
        raise BadAnswer(f"看清单的回答不对：{json.dumps(ans, ensure_ascii=False)[:500]}")
    return ans


def _fill(lines, template, sch, prefix):
    ids = {f"{prefix}1": lines}

    def check(ans):                                   # 照 memory.fill：lines 不是列表整条作废；某一行的 values 不对只丢那一行
        got = ans.get("lines")
        if not isinstance(got, list):
            raise BadAnswer(f"填 values 的回答不对：{json.dumps(ans, ensure_ascii=False)[:500]}")
        return [memory.check_values(x.get("values"), lines) for x in got if isinstance(x, dict) and x.get("id") in ids]
    return (template.format(title="我的习惯" if prefix == "h" else "关于我", lines=f"{prefix}1：{lines}",
                            types="、".join(memory.VALUE_TYPES), who=memory.WHO_ASK), 2048, sch, check)


CASES = {
    "定查什么": (QUESTIONS, _plan),
    "挑资料": (QUESTIONS, _prepare),
    "挑资料带关于你": (QUESTIONS, lambda q: _prepare(q, True)),
    "再看一遍": (QUESTIONS, _scan),
    "认私事": (QUESTIONS, _sensitive),
    "换个说法": (QUESTIONS, _also),
    "本机回答": (QUESTIONS, _local),
    "本机打开看以后": (QUESTIONS, lambda q: _local(q, MATERIALS.replace("[", "[1"))),
    "摘提醒": (ASKED, lambda t: (asked.PROMPT.format(now=DAY, pending="", text=t), 1024, asked.SCHEMA, asked.check)),
    "口述备忘摘提醒": (MEMOS, lambda t: (memos.ask_prompt(NOW, t, None), 1024, memos.SCHEMA, memos.check)),
    "找跟进": (INFERS, lambda t: (followups.INFER.format(now=DAY, history="", text=t, active="（没有）",
                                                     buckets="、".join(when.BUCKETS)), 1024, followups.INFER_SCHEMA,
                                followups.check_found)),
    "口述备忘找跟进": (MEMO_INFERS, lambda t: (memos.infer_prompt(NOW, t, "（没有）", None), 1024, memos.MEMO_INFER_SCHEMA,
                                          memos.check_inferred)),
    "到点的跟进": (DUE, lambda c: (followups.FOLLOWUP.format(
        said_at="12 月 9 日（星期三）14:20 ", origin=c[0], due="12 月 10 日（星期四）09:00", what=c[1],
        now="12 月 15 日（星期二）10:00", later="\n".join(c[2]) or "（没有）"), 1024, followups.FOLLOWUP_SCHEMA,
        followups.check_due)),
    "看清单": (CHECKS, lambda c: (heartbeat.CHECK.format(
        what=c[0], every="每小时", now="12 月 9 日（星期三）16:00", last="12 月 9 日（星期三）15:00",
        materials="\n".join(f"- {m}" for m in c[1]), said="（没有）"), 1024, heartbeat.CHECK_SCHEMA, _check_list)),
    "摘要记的事": (REMEMBERS, lambda t: (remember.prompt(NOW, remember.own_words(t), []), 2048, remember.SCHEMA,
                                    lambda a: remember.check(a, {}, ""))),
    "摘要记的事，前面说过话": (REMEMBERS, lambda t: (remember.prompt(NOW, remember.own_words(t), [], ["我妹妹在利兹上学", " ".join(remember.own_words(t).split())]), 2048, remember.SCHEMA,
                                          lambda a: remember.check(a, {}, ""))),
    "说没说用得上的": (REMEMBERS, lambda t: (remember.WORTH_PROMPT.format(text=remember.own_words(t)), 1024, remember.WORTH_SCHEMA, lambda a: a["tells"])),
    "叫它记的": (REMEMBERS, lambda t: (remember.jot_prompt(remember.linked([], remember.own_words(t)), []), 2048, remember.jot_schema([]),
                                   lambda a: remember.check_jots(a, remember.linked([], remember.own_words(t)), []))),
    "叫它记的，接着答": (REMEMBERS, lambda t: (remember.jot_prompt(remember.linked([("记一下：快递单号", "（助手问他：内容是什么，他接着说）")], remember.own_words(t)), []), 2048, remember.jot_schema([]),
                                       lambda a: remember.check_jots(a, remember.linked([("记一下：快递单号", "（助手问他：内容是什么，他接着说）")], remember.own_words(t)), []))),
    "是不是说了一件事": (REMEMBERS, lambda t: (remember.said_prompt([remember.own_words(t), "快递单号"]), 1024, remember.said_schema(2), lambda a: remember.check_said(a, 2))),
    "他答了没有": (REMEMBERS, lambda t: (remember.answer_prompt([{"lack": remember.CONTENT, "piece": "快递单号"}, {"lack": remember.WHICH, "piece": remember.own_words(t)}], remember.own_words(t)), 1024,
                                    remember.answer_schema(2), lambda a: remember.check_answer(a, 2))),
    "换不换": (REMEMBERS, lambda t: (remember.swap_prompt("我的车停在 B2\n" + " ".join(remember.own_words(t).split()), " ".join(t.split()), "车停在 B2"), 1024, remember.SWAP_SCHEMA, remember.check_swap)),
    "是不是从此就变了": (REMEMBERS, lambda t: (remember.lasting_prompt("我的车停在 B2\n" + " ".join(remember.own_words(t).split()), "车停在 B2"), 1024, remember.LASTING_SCHEMA, remember.check_lasting)),
    "是不是提醒": (REMEMBERS, lambda t: (remember.order_prompt(remember.own_words(t), [remember.Had(t, how="每天早上八点")], [t]), 1024, remember.order_schema(1),
                                    lambda a: remember.check_orders(a, 1))),
    "定的是哪一样": (REMEMBERS, lambda t: (setting.prompt(" ".join(remember.own_words(t).split())), 1024, setting.SCHEMA, lambda a: setting.check(a, " ".join(remember.own_words(t).split())))),
    "叫助手以后照办的": (REMEMBERS, lambda t: (standing.prompt(remember.own_words(t), {1}, ["以后别给房东打电话"], "我的车停在 B2", "记下了。"), 2048, standing.SCHEMA, lambda a: standing.check(a, len(plain.clauses_at(remember.own_words(t))), 1))),
    "旁边的话": (REMEMBERS, lambda t: (standing.ASIDE.format(text=t, rule="没说几点的提醒都定在晚上 8 点", rest="2 " + " ".join(t.split())), 1024, standing.ASIDE_SCHEMA, lambda a: standing.kinds(a, [2]))),
    "填值": (FILLS, lambda x: _fill(x, memory.FILL, memory.FILL_SCHEMA, "f")),
    "习惯填值": (FILL_HABITS, lambda x: _fill(x, memory.FILL_HABITS, memory.FILL_HABITS_SCHEMA, "h")),
    "认改动": (CORRECTS, lambda t: (correct.prompt(NOW, t, SHOWN), 1024, correct.SCHEMA, correct.check)),
    "起草习惯": (LEARNS, lambda c: (learn.prompt(c), 512, learn.SCHEMA, lambda a: learn.check(a, []))),
    "认取消过的": (SAMES, lambda c: (followups.same_prompt([{"what": w} for w in c[0]], c[1]), 256, followups.SAME_SCHEMA,
                                   lambda a: followups.check_same(a, len(c[0])))),
}


VERSIONS = {"定查什么": "plan", "挑资料": gateway.PREPARE_VERSION, "挑资料带关于你": gateway.PREPARE_FACTS_VERSION,
            "再看一遍": gateway.SCAN_VERSION, "认私事": sensitive.VERSION, "本机回答": gateway.LOCAL_VERSION, "换个说法": gateway.ALSO_VERSION, "本机打开看以后": gateway.LOCAL_VERSION,
            "摘提醒": asked.PROMPT_VERSION, "口述备忘摘提醒": memos.PROMPT_VERSION, "找跟进": followups.INFER_VERSION,
            "口述备忘找跟进": memos.MEMO_INFER_VERSION, "到点的跟进": followups.FOLLOWUP_VERSION, "看清单": heartbeat.CHECK_VERSION,
            "摘要记的事": remember.PROMPT_VERSION, "摘要记的事，前面说过话": remember.PROMPT_VERSION, "说没说用得上的": remember.WORTH_VERSION, "叫它记的": remember.JOT_VERSION, "叫它记的，接着答": remember.JOT_VERSION, "是不是说了一件事": remember.SAID_VERSION, "他答了没有": remember.ANSWER_VERSION, "换不换": remember.SWAP_VERSION, "是不是从此就变了": remember.LASTING_VERSION, "是不是提醒": remember.ORDER_VERSION, "填值": memory.FILL_VERSION, "习惯填值": memory.FILL_HABITS_VERSION,
            "定的是哪一样": setting.VERSION, "叫助手以后照办的": standing.VERSION, "旁边的话": standing.ASIDE_VERSION, "认改动": correct.PROMPT_VERSION, "起草习惯": learn.PROMPT_VERSION, "认取消过的": followups.CANCELLED_VERSION}
THINKS = {"认私事": sensitive.THINK, "本机回答": gateway.LOCAL_THINK, "本机打开看以后": gateway.LOCAL_THINK, "口述备忘摘提醒": memos.THINK, "找跟进": followups.THINK, "口述备忘找跟进": followups.THINK, "到点的跟进": followups.THINK,
          "摘要记的事": remember.THINK, "摘要记的事，前面说过话": remember.THINK, "换不换": remember.THINK, "定的是哪一样": setting.THINK, "叫助手以后照办的": standing.THINK, "填值": memory.FILL_THINK, "习惯填值": memory.FILL_THINK, "认改动": correct.THINK,
          "起草习惯": learn.THINK}         # 没写的不思考


def answered(v: Vision, name: str, prompt: str, max_tokens: int, sch: dict) -> dict:
    """照程序那样问。只在本机答的两步边写边出：中间吐的每一份，answer 都得是写完的那份的开头。"""
    content, think = [{"type": "text", "text": prompt}], THINKS.get(name, "none")
    if not name.startswith("本机"):
        return v.ask(content, max_tokens, schema=sch, think=think)[0]
    *parts, ans = v.stream(content, max_tokens, {}, schema=sch, think=think)
    if parts[-1] != ans or not all(ans["answer"].startswith(p.get("answer", "")) for p in parts):
        raise BadAnswer(f"边写边出的和写完的不一样：{json.dumps(ans, ensure_ascii=False)[:300]}")
    return ans


def run(v: Vision, name: str, runs: int) -> int:
    cases, build = CASES[name]
    bad, copy = 0, []
    for case in cases:
        for _ in range(runs):
            prompt, max_tokens, sch, check = build(case)
            try:
                out = check(answered(v, name, prompt, max_tokens, sch))
                if isinstance(out, dict) and "copied_question" in out:
                    copy.append(out["copied_question"])
                print(f"    对｜{json.dumps(case, ensure_ascii=False)[:80]} → {json.dumps(out, ensure_ascii=False, default=str)[:200]}")
            except BadAnswer as e:
                bad += 1
                print(f"    不合格式｜{json.dumps(case, ensure_ascii=False)[:80]} → {e.shown()}")
    print(f"{name}（{VERSIONS[name]}）：{len(cases)} 句 × {runs} 遍，回答不合格式 {bad} 次"
          + (f"；改写的问题照抄最长 {max(copy)} 字（上限 {gateway.COPY_CHARS}），超了的 {sum(c >= gateway.COPY_CHARS for c in copy)} 次"
             if copy else ""))
    return bad


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=list(CASES))
    ap.add_argument("--runs", type=int, default=3)
    args = ap.parse_args()
    v = make_vision(Settings.from_env())
    v.ping()
    total = {name: run(v, name, args.runs) for name in CASES if args.only in (None, name)}
    print("合计：" + "，".join(f"{k} {n}" for k, n in total.items()))


if __name__ == "__main__":
    main()
