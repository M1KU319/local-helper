"""替你定的事（docs/秘书后台.md「它会替你定哪些事」）。

秘书每替你定一处，当场往总账写一条决定记录（chat.decision，来源 secretary，记在入口 dev_secretary 名下），
和它定出来的东西（提醒、消息、提醒的新版本）同一批写。总账里已经有的不再抄一遍：决定记录指过去（refs、reminder_id、
message_id），只多一句给人看的“定成了什么”（chose）和“依据”（why）。

依据只有六种（basis），由程序按代码走的路径定，不让模型自己报；一处只标一种，取最弱的一环：
  said      你说的：指到你那句话（chat.message）或那条口述备忘（voice.memo，带第几秒）
  about_me  “关于我”里记着的（memory.py；模型说照着哪条定的，程序认过它在用）
  habit     按你的习惯（memory.py；同上，见 follow）
  found     从你的资料里找到的：指到用的资料
  page      网页上写的（只有办事时有）
  self      我自己定的：模型的判断、程序的默认值；能指到起因的也指过去
定的是哪一处（point），固定这几种：
  remind    建了一条提醒：你明说了要我提醒（聊天里的、口述备忘里说了“提醒我”的）
  heard     建了一条提醒：口述备忘里你没说“提醒我”，只说了几点要做什么，是我听出来的
  followup  记下一条跟进：你没让我提醒，是我自己要回头问你
  time      提醒、跟进定在什么时候：你说的时间照你说的；没说几点、没说上午下午、最近一次已过了，程序补的；跟进的几档
  unclear   你要提醒，但没说清什么时候：没建，先问你
  late      口述备忘里说的时刻转成文字时已经过了，怎么处理
  held      跟进到点了，按“只在几点到几点说”“每天最多说几条”的默认规矩压住没说
  closed    跟进到点，看了后来的消息认为已经办了：悄悄标成完成
  told      看检查清单的一条：有新情况，告诉了你
  quiet     看检查清单的一条：没什么要说。不写记录（每次心跳都有，成倍地多）：读的时候从 audit.check 里按天、按项数出来
  name      一个名字是不是你的隐私（names.py）：当成隐私、谁都知道、拿不准先当隐私；你答了问的那一句，再写一条。心跳里判断的不属于
            哪个对话（conversation_id 是 null）；不数进每周的数
  fill      办事（./do）时填了网页上的一格：填了什么、依据；从依据推出来的写怎么推的（detail.exact 是 false）；没依据的是猜的（self）。停下来问过你、你点了头的，依据是你说的
  act       办事时没停下来问你就做了：提交、发送、删除、同意条款、签名、注册、上传、登录、跑命令（哪一类在 detail.kind）
  ask       办事时停下来问你（付钱）；连同当时给你看的清单（detail.asked）和你的回答
  gemini    办事时把一个难题换成代号问 Gemini（errand.ask）：为什么能发（没有你本人的私事、你在 App 里开了这一类、你点了头）；
            发出去的全文和回答在 detail.asked。没发的、没问到的也写
  remember  记住了一件关于你的事、一条你的习惯（remember.py；memory_id 指到那一条）；你答了“以后都这样吗”记下的习惯也是它
  cloud     这一轮发不发给云端（../sensitive.py、consent.py）：这一轮的问题和资料里认出了你本人、家里人的哪几类私事，照哪条授权办的
            （没认出的不写）；你说了别往外发的那一轮；你点了卡片上的“这次发”“这类以后都发”，再写一条：这一轮发给云端重答；
            授权每变一次一条：你点的（said），或者你的一句话说到了发不发出去、程序先停下来（self）
谁定的（by）：code（程序），model（本地模型，带提示词版本）。
程序定的默认值（没说几点定在几点、主动消息的时段、每天几条）有你的习惯管着时照习惯（rules.py），依据是 habit。
你改了它定的东西：更正记录（corrections.py）挂在决定上，listing() 给每条决定带上（corrections），另给这一周的两个数（week）。
决定记录跟着它属于的东西删（erase.py）：整个对话（conversation_id）、从某一轮起（turn）、口述备忘（memo.seq）、提醒（reminder_id）、
看清单的那一次（message_id）、彻底删掉的一条记忆（memory_id）；判断名字的，跟着判断时看过的原文（detail.found）；办事的，跟着
办事的那条记录（errand.step）。

另外两样给 App 读：listing()（GET /v1/decisions）、explain()（一轮回答的过程，GET 一轮时带上）。
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Iterable

from psycopg import Connection

from .. import sensitive
from ..projections import errand as work
from ..projections.gateway_codes import TURN
from . import AUDIT_ASKED, AUDIT_CHECK, AUDIT_CORRECT, AUDIT_INFERRED, AUDIT_REMEMBER, CHECKLIST, CONSENT, CORRECTION, DECISION, FACT as FACT_KIND, \
    HABIT as HABIT_KIND, INBOX, MESSAGE, PROACTIVE, SERVER, SOURCE, VOICE_MEMO, corrections, ledger, rules, when
from .when import day_time

SAID, ABOUT_ME, HABIT, FOUND, PAGE, SELF = "said", "about_me", "habit", "found", "page", "self"
BASES = (SAID, ABOUT_ME, HABIT, FOUND, PAGE, SELF)
MINE = (FOUND, SELF)                       # “它自己定的”
REMIND, HEARD, FOLLOWUP, TIME, UNCLEAR, LATE, HELD, CLOSED, TOLD, QUIET, REMEMBER, NAME, FILL, ACT, ASK, GEMINI, CLOUD = (
    "remind", "heard", "followup", "time", "unclear", "late", "held", "closed", "told", "quiet", "remember", "name", "fill", "act",
    "ask", "gemini", "cloud")
CLOUD_ANSWERS = {"once": "这次发", "always": "这类以后都发", "never": "这类不发"}    # 问发不发云端的卡片上的三样（consent.py）
ERRAND, NAMES = "errand", "names"         # 读的时候合成的两种行：办的一件事、判断过的名字
VERDICTS = PRIVATE, PUBLIC, UNSURE = "隐私", "公开", "拿不准"       # 一个名字判成什么（names.py）
CODE, MODEL = "code", "model"
MAX = 200                                  # 一页最多几条

# 资料的种类 → 给人看的说法（别的照原样写种类）
KINDS = {"screen.segment": "屏幕片段", "screen.description": "屏幕片段", "screen.hour": "每小时的总结",
         "screen.day": "每天的总结", "voice.transcript": "口述备忘", "voice.memo": "口述备忘", "email": "邮件",
         "note": "笔记", "calendar.event": "日历", "health.sample": "健康数据", "health.workout": "锻炼",
         "location.visit": "到访的地方", "screen.message": "屏幕上的消息", MESSAGE: "你在秘书里说的话",
         PROACTIVE: "秘书发的消息", FACT_KIND: "关于你", HABIT_KIND: "你的习惯", CONSENT: "发不发云端",
         **dict.fromkeys((DECISION, TURN, AUDIT_CHECK, work.STEP), "我当时的依据"), CORRECTION: "你改过的"}
# 时间是程序补的哪一样（when.Rule 的 filled：定时间的那一处写下的）→ 补了什么；照你的习惯补的是 FOLLOWED 里的那一句
DEFAULTED = {"lead": "我定在提前 {by}", "middle": "离截止已经很近，我定在现在和截止的正中间", "lead_day": "我定在前一天",
             "time": "没说几点，我定了上午 9:00", "part": "没说几点，我按这个时段常用的钟点定了 {hm}",
             "to_night": "没说上午还是晚上，那时上午的已经过了，我定成了晚上 {hm}", "afternoon": "没说上午还是下午，我当成下午",
             "dawn": "没说上午还是下午，这是要早起、熬夜的事，我当成凌晨", "about": "说的是个约数，我取了小的那个", "half_month": "半个月我按 15 天算",
             "range": "说的是一段时间，我定在开始的时候", "month_end": "没有这一天的月份，我定在最后一天", "no_fifth": "没有第五个的月份不提醒",
             "next": "最近的那一次已经过了，我定成了下一次"}
FOLLOWED = {"lead": "按你的习惯「{line}」提前 {by}", "lead_day": "按你的习惯「{line}」提前 {by}", "time": "没说几点，按你的习惯「{line}」定了 {hm}",
            "part": "没说几点，按你的习惯「{line}」定了 {hm}"}
CUT = {"part_begins": "（只说了时段，取开始的时刻）", "first_day": "（说的是一段日子，取第一天）", "last_day": "（说的是一段日子，取最后一天）",
       "from_now": "（从现在算）"}                                                      # 截止怎么读出来的
BECAUSE = {"plan": "本地模型判断你要我到点提醒你", "words": "话里有“提醒我”这类字",
           "pending": "上一句要提醒的事没说清时间，这一句可能补上了", "kept": "上一句要提醒的事没说清时间；这一句只在定以后怎么办，不是在答，接着等"}
BECAUSE_REMEMBER = {"plan": "本地模型判断你说了一件以后一直用得上的事（关于你，或者要我以后都照着办的）",
                    "words": "话里有“记住”“以后都”这类字", "correct": "你说记着的一条不对，又说了别的",
                    "mention": "话里说到了记着的一件事，或者接着上一轮说着的那件说", "answer": "上一轮有没记清的问了你，这句话接着答",
                    "ban": "话里像是在说，不许我做的哪一条不用守了", "worth": "本地模型单独看了一次，说这句话里有以后还用得上的事"}
BECAUSE_CORRECT = {"plan": "本地模型判断你在改我之前替你定的、建的、记下的东西", "words": "话里有“不用了”“改成”这类字",
                   "mention": "话里提到了还在等的提醒", "why": "刚在说我为什么这样定", "kept": "上一轮问了你怎么改；这一句只在定以后怎么办，不是在答，接着等",
                   "asked": "上一轮问了你一条提醒怎么改，这一句可能在答"}


def _local(ms: int, zone) -> datetime:
    return datetime.fromtimestamp(ms / 1000, zone)


def _at(ms: int, zone, ref_ms: int) -> str:
    """说那句话的时刻：和 ref_ms 同一天写“14:20”，不是写“12 月 9 日 14:20”，不是同一年的写出年份。"""
    t, ref = _local(ms, zone), _local(ref_ms, zone)
    return f"{t:%H:%M}" if t.date() == ref.date() else (f"{t.year} 年 " if t.year != ref.year else "") + f"{t.month} 月 {t.day} 日 {t:%H:%M}"


def label(kind: str) -> str:
    return KINDS.get(kind, kind)


def short(text: str) -> str:
    """引他的原话、秘书说过的话：写成一行，太长的截短。"""
    text = " ".join(text.split())
    return text if len(text) <= 60 else text[:60] + "……"


def materials(found: list[dict] | None) -> str:
    """用到的资料，一句：“屏幕片段 3 条、邮件 1 条（12-19 10:00–12-19 11:30）”。"""
    if not found:
        return "没查到资料"
    counts = Counter(label(f["kind"]) for f in found)
    times = sorted(datetime.fromisoformat(f["t"]).astimezone() for f in found)
    span = f"{times[0]:%m-%d %H:%M}" + (f"–{times[-1]:%m-%d %H:%M}" if times[-1] != times[0] else "")
    return "、".join(f"{k} {n} 条" for k, n in counts.most_common()) + f"（{span}）"


# ───────────── 写 ─────────────

def record(point: str, chose: str, basis: str, why: str, *, by: str, conversation_id: str | None, t_ms: int | None = None,
           turn: int | None = None, reminder_id: str | None = None, message_id: str | None = None,
           memo: dict | None = None, check_id: str | None = None, refs: list[dict] = (), detail: dict | None = None,
           model: str | None = None, prompt: str | None = None, memory_id: str | None = None, errand: dict | None = None) -> dict:
    """一条决定记录（ledger.record，调用方和它定出来的东西同一批写）。errand：办哪件事时定的（{id, step}：编号、那条记录的 ext_id）。"""
    did, t = str(uuid.uuid4()), t_ms or ledger.now_ms()
    return ledger.record(DECISION, did, {
        "decision_id": did, "point": point, "conversation_id": conversation_id, "turn": turn, "reminder_id": reminder_id,
        "message_id": message_id, "memo": memo, "check_id": check_id, "memory_id": memory_id, "errand": errand, "chose": chose,
        "detail": detail or {}, "basis": basis, "refs": list(refs), "why": why, "by": by, "model": model, "prompt": prompt}, t)


# 谁定的，照记录里写着的几样：point（有几处不是谁一个人定的）、时间是不是程序补的（detail.filled）、basis，“我自己定的”再照 by。{me}：秘书怎么称自己（who）
WHO_AT = {UNCLEAR: "你没说清，{me}没替你定", ASK: "{me}先停下来问的，做不做是你定的",
          **dict.fromkeys((TOLD, QUIET), "要看这一条是你写在检查清单上的，看了说不说是{me}自己判断的")}
WHO = {SAID: "你说的，{me}照做", ABOUT_ME: "{me}，照记着的关于你的事", HABIT: "{me}，照你的习惯",
       FOUND: "{me}自己，照查到的资料，不是你叫我这样的", PAGE: "{me}自己，照网页上写的，不是你叫我这样的",
       (SELF, MODEL): "{me}自己判断的，不是你叫我这样的", (SELF, CODE): "{me}自己，照程序里的默认规矩，不是你叫我这样的"}
WHO_FILLED = "你说了一部分，没说的那一样是{me}自己照程序里的默认规矩补的，不是你叫我补成这样的"


def who(d: dict, me: str = "我") -> str:
    """一处是谁定的，秘书对他说的话。d：决定记录的 payload，或 decision_obj。me：给模型看的写「我（秘书）」，不会当成是他。"""
    if d["point"] in WHO_AT:
        said = WHO_AT[d["point"]]
    elif d["basis"] == SELF:
        said = WHO_FILLED if d["point"] == TIME and d["by"] == CODE else WHO[SELF, d["by"]]
    else:
        said = WHO[d["basis"]]
    return said.format(me=me)


def follow(d: dict, e: dict | None) -> dict:
    """模型说这一处是照着哪条习惯（关于你的哪件事）定的，程序认过它确实在用（e，memory.pick）：依据改成 habit / about_me，
    指到那一条。原来是“你说的”不改（你明说的更直接），只多指一下。e 是 None：原样。"""
    p = d["payload"]
    if e is None or any(r.get("id") == e["id"] for r in p["refs"]):      # 已经指着它（照它定的跟进时间）
        return d
    what = f"你的习惯「{e['line']}」" if e["kind"] == HABIT_KIND else f"关于你记着的「{e['line']}」"
    p["refs"] = [*p["refs"], {"kind": e["kind"], "id": e["id"]}]
    if p["basis"] in MINE:
        p["basis"] = HABIT if e["kind"] == HABIT_KIND else ABOUT_ME
        p["why"] = f"按{what}。{p['why']}"
    else:
        p["why"] += f"；也照了{what}"
    return d


def remembered(e: dict, replaced: dict | None, *, message_id: str | None, said_ms: int, tz: str, model: str,
               prompt: str, unread: bool) -> dict:
    """记住了一条（e：新建的那一版的 payload，带 kind、id）：依据是你说的，指到你那句话和这一条。换掉了哪条只记编号（detail.over）：
    这条决定跟着新的那条删，那一句留在这里就删不掉了；给人看的时候现查（over）。
    unread：像是在定程序自己定的一样，可没读准（remember.check）：记着，程序还没照它定。"""
    said = e["origin"]
    return record(REMEMBER, f"记下了（{label(e['kind'])}）：{e['line']}", SAID, f"你 {_at(said_ms, when.zone(tz), e['created_ms'])} {'办事的时候' if said.get('errand') else ''}说的那句话里告诉我的",
                  by=MODEL, conversation_id=said["conversation_id"], turn=said["turn"], memory_id=e["id"], errand=said.get("errand"),
                  refs=[{"kind": work.SAID, "id": said["errand"]["step"]} if said.get("errand") else {"kind": MESSAGE, "id": message_id},
                        {"kind": e["kind"], "id": e["id"]}],
                  detail={"over": replaced and replaced["id"], "unread": unread}, model=model, prompt=prompt, t_ms=e["created_ms"])


def ruled(e: dict, rule: dict, *, model: str, prompt: str, t_ms: int) -> dict:
    """他写的一条习惯（e）认出来管着程序定的一样：以后照它定。写清管到了什么，那一句只记编号。"""
    return record(REMEMBER, rules.describe(rule), HABIT, f"你的习惯 {e['id']} 说的是这一样，以后照它定", by=MODEL, conversation_id=None,
                  memory_id=e["id"], refs=[{"kind": HABIT_KIND, "id": e["id"]}], detail={"rule": rule}, model=model, prompt=prompt, t_ms=t_ms)


def _cause(p: dict, message_id: str | None, said_ms: int | None) -> tuple[dict, int, str]:
    """一条提醒的起因：（指到的记录，说的时刻，“你 14:20 说的那句话” / “你 14:20 录的口述备忘”）。"""
    zone, made = when.zone(p["tz"]), p["created_ms"]
    if p.get("memo"):
        m = p["memo"]
        at = m["t_ms"] + int((m.get("at_s") or 0) * 1000)
        return ({"kind": VOICE_MEMO, "id": m["ext_id"], "seq": m["seq"], "at_s": m.get("at_s")}, at,
                f"你 {_at(m['t_ms'], zone, made)} 录的口述备忘")
    return {"kind": MESSAGE, "id": message_id}, said_ms, f"你 {_at(said_ms, zone, made)} 说的那句话"


def _on(p: dict) -> dict:
    """决定记录里指到这条提醒的几项。"""
    return {"conversation_id": p["conversation_id"], "turn": p.get("turn"), "reminder_id": p["reminder_id"],
            "memo": p.get("memo")}


def _time(p: dict, cause: dict, habits: dict[str, dict]) -> dict:
    """时间怎么定的。明说的、听出来的：程序换算（when.py），规则里有补出来的那几样就是“我自己定的”；跟进：模型挑的档。
    habits：在用的习惯，编号 → 那一条（提醒里只记着编号）：引照着的那一句，也说也管这一样、没照的几条各是为什么（how.lost，rules.aside）。"""
    zone = when.zone(p["tz"])
    due, made, how = _local(p["due_ms"], zone), _local(p["created_ms"], zone), p.get("how") or {}
    got, lines = {x["what"]: x for x in how.get("filled", ())}, {i: e["line"] for i, e in habits.items()}
    less, quoted_too = rules.aside((habits[x["id"]], x["why"]) for x in how.get("lost", []))
    used = [how[k] for k in ("lead_habit", "habit", "followup_habit", "part_habit") if how.get(k)]
    less += [rules.DOUBT[h["doubt"]].format(topic=rules.topic(habits[h["id"]]["rule"]["on"])) for h in used if h.get("doubt")]
    refs = [cause, *({"kind": HABIT_KIND, "id": i} for i in dict.fromkeys([*(h["id"] for h in used), *(e["id"] for e in quoted_too)]))]
    detail = {"due_ms": p["due_ms"], "repeat": p["repeat"] and p["repeat"]["text"], "rule": how.get("rule") or "", **{k: how[k] for k in ("filled", "lost", "fits") if k in how}}
    if p["origin"] == "inferred":
        why = f"你没说什么时候问，我挑了“{p['when']}”" + ("；离那时不到 30 分钟，改成了明天上午" if "soon" in got else "")
        if fh := how.get("followup_habit"):          # 跟进在一天里什么时候问照你的习惯（rules.Ways.followup、when.bucket）
            part = how.get("part_habit")
            why += (f"（{day_time(datetime.fromisoformat(how['bucket_due']).astimezone(zone), made)}）；按你的习惯「{lines[fh['id']]}」"
                    + ("那天不在这时候问，挪到 " if fh.get("past") else "定在 ") + day_time(due, made)
                    + (f"（这个时段按你的习惯「{lines[part['id']]}」是 {due:%H:%M}）" if part else ""))
        return record(TIME, f"定在 {day_time(due, made)}", HABIT if fh else SELF, "；".join([why, *less]), by=MODEL, model=p["model"], prompt=p["prompt"],
                      refs=refs, detail=detail, **_on(p))
    if p["repeat"]:
        rep, at, until = (how.get("said") or [None, None, None])[:3]
        said = at if how.get("day") else how.get("whole") or (rep or "") + (at or "")       # whole：照原话接全了的（模型少摘了几个字，asked.judge）
        chose = f"定成{p['repeat']['text']}，下一次 {day_time(due, made)}"
    else:
        said, until, chose = how.get("whole") or how.get("said") or p["when"], None, f"定成 {day_time(due, made)}"
    quoted = f"你说“{said}”" + (f"，日子接着前面说的“{how['day']}”" if how.get("day") else "") + (f"，到“{until}”为止" if until else "") + (f"，“{how['ahead']}”提醒" if how.get("ahead") else "")
    note = "".join(text for key, text in CUT.items() if key in got)
    if cut := how.get("deadline"):                   # 截止读成了什么（when.py 的 _deadline）：带钟点的写到几点，只说哪天的写到日子
        c = datetime.fromisoformat(cut)
        quoted += "，截止是 " + (day_time if "T" in cut else when.day_name)(c, made) + note
    if every := how.get("deadline_every"):           # 重复的截止：每次的截止（when.repeating）
        quoted += f"，截止是{every}" + note
    filled = [text.format_map(got[key]) for key, text in DEFAULTED.items() if key in got and "habit" not in got[key]]
    own = bool(filled or note)
    habit, lead = how.get("habit"), how.get("lead_habit")   # 钟点、截止提前多久照的是你的习惯（rules.py）
    if habit or lead:
        followed = [text.format(line=lines[got[key]["habit"]], **got[key]) for key, text in FOLLOWED.items() if "habit" in got.get(key, ())]
        return record(TIME, chose, SELF if own else HABIT, "，".join([quoted, "；".join([*followed, *filled, *less])]), by=CODE,
                      model=how.get("parser"), refs=refs, detail=detail, **_on(p))
    return record(TIME, chose, SELF if own else SAID, "，".join([quoted, *(["；".join([*filled, *less])] if filled or less else [])]),
                  by=CODE, model=how.get("parser"), refs=refs, detail=detail, **_on(p))


def of_reminder(p: dict, *, message_id: str | None = None, said_ms: int | None = None,
                habit: dict | None = None, habits: list[dict] = ()) -> list[dict]:
    """新建的一条提醒（payload）→ 两条决定：为什么有这条（remind / heard / followup），时间怎么定的（time）。
    聊天里建的给 message_id、said_ms（你那句话的编号和时刻）；口述备忘里建的从 p["memo"] 取。
    habit：模型说这一件是照着哪条习惯办的、程序认过的那一条（memory.pick）：模型定的那几处（为什么有这条；跟进的时间）照它改依据。
    habits：算时间的时候在用的习惯（memory.habits），依据里引照着的那一句。"""
    cause, at, said = _cause(p, message_id, said_ms)
    what, origin = p["text"], p["origin"]
    if origin == "inferred":
        first = record(FOLLOWUP, f"记下了，到时候回头问你：{what}", SELF, f"你没让我提醒，是我自己要跟进的。起因：{said}",
                       by=MODEL, model=p["model"], prompt=p["prompt"], refs=[cause], **_on(p))
    elif origin == "heard":
        first = record(HEARD, f"建了提醒：{what}", SELF, f"你没说“提醒我”，是我从{said}里听出来的：你说了这个时候要做这件事",
                       by=MODEL, model=p["model"], prompt=p["prompt"], refs=[cause], **_on(p))
    else:
        first = record(REMIND, f"建了提醒：{what}", SAID, f"{said}里要我提醒你", by=MODEL, model=p["model"],
                       prompt=p["prompt"], refs=[cause], **_on(p))
    second = _time(p, cause, {h["id"]: h for h in habits})
    return [follow(first, habit), follow(second, habit) if second["payload"]["by"] == MODEL else second]


def unclear(it: dict, *, conversation_id: str, tz: str, model: str, prompt: str, turn: int | None = None,
            message_id: str | None = None, said_ms: int | None = None, memo: dict | None = None) -> dict:
    """要提醒、但没说清什么时候（asked.settle 的 unclear 里的一件）：没建，先问你。"""
    if memo:
        ref, said = ({"kind": VOICE_MEMO, "id": memo["ext_id"], "seq": memo["seq"], "at_s": memo.get("at_s")},
                     "你在口述备忘里")
        quote = "，等你在对话里告诉我哪天几点"
    else:
        ref, said, quote = {"kind": MESSAGE, "id": message_id}, "你", "，让云端问你哪天几点"
    return record(UNCLEAR, f"没建提醒「{it['what']}」，先问你", SAID,
                  (f"{said}说的{it['why']}，我不替你挪到别的时候" if it["gone"] else f"{it['why'].to_you}，没有把握就不建" if it["doubt"] else
                   f"{said}没说清什么时候（{it['why']}），我不替你定") + quote, by=CODE, conversation_id=conversation_id,
                  turn=turn, memo=memo, refs=[ref], detail={"what": it["what"], "why": it["why"], "tz": tz},
                  model=model, prompt=prompt)


def late(p: dict, first_due: datetime, now: datetime, *, message_id: str | None = None, said_ms: int | None = None) -> dict:
    """说的第一次，看到的时候（now）已经过了（早先录的备忘、手机断网攒着的话）：重复的从下一次开始；跟进下次心跳就来问。
    message_id、said_ms 同 of_reminder。"""
    zone = when.zone(p["tz"])
    cause, _, said = _cause(p, message_id, said_ms)
    chose = "这个时候已经过了，下次心跳就来问" if p["origin"] == "inferred" else (
        f"照你说的第一次（{day_time(first_due.astimezone(zone), now)}）已经过了，从下一次 {day_time(_local(p['due_ms'], zone), now)} 开始提醒")
    return record(LATE, chose, SELF, f"{said}，{day_time(now.astimezone(zone))} 才看到，那时已经过了点：这是程序的默认做法",
                  by=CODE, refs=[cause], detail={"due_ms": ledger.ms(first_due)}, **_on(p))


def held(p: dict, kind: str, now: datetime, limit, way: rules.Way = rules.Way(None), message_id: str | None = None) -> dict:
    """跟进到点了没马上说。kind：window（不在允许的时段里，limit 是 (几点, 几点)）、quota（今天说满了，limit 是每天几条）。
    way：这个时段、条数照的哪条习惯（rules.py）；habit 是 None 的是默认的规矩。"""
    due = _local(p["due_ms"], now.tzinfo)
    at = f"{due:%H:%M}" if due.date() == now.date() else day_time(due, now)
    habit, (less, quoted) = way.habit, rules.aside(way.lost)
    rule = f"你的习惯「{habit['line']}」" if habit else None
    if kind == "window":
        chose, why = f"等到了 {now:%H:%M} 才说", f"这条 {at} 就该说，按" + (rule or f"“只在 {rules.window_text(limit)}说”的默认规矩")
        detail = {"kind": kind, "due_ms": p["due_ms"], "hours": list(limit)}
    elif not limit:
        chose = "留到能主动找你的那天再说" if habit["rule"].get("on") else "先不说，等你说可以主动找你了再说"
        why = f"这条 {at} 就该说，按{rule}一条都不主动说"
        detail = {"kind": kind, "due_ms": p["due_ms"], "daily": limit}
    else:
        chose = "留到下一个允许的时段再说"
        why = f"这条 {at} 就该说，今天已经说满 {limit} 条，按" + (rule or f"“每天最多说 {limit} 条”的默认规矩")
        detail = {"kind": kind, "due_ms": p["due_ms"], "daily": limit}
    return record(HELD, chose, HABIT if habit else SELF, "；".join([why, *less]), by=CODE, message_id=message_id, t_ms=ledger.ms(now),
                  detail=detail, refs=[{"kind": HABIT_KIND, "id": e["id"]} for e in ([habit] if habit else []) + quoted], **_on(p))


def closed(p: dict, read: list[tuple[str, str]], model: str, prompt: str, t_ms: int) -> dict:
    """跟进到点，看了这以后的消息（read：(种类, 编号)）认为已经办了：悄悄标成完成。"""
    mine = sum(1 for k, _ in read if k == MESSAGE)
    why = (f"我看了这以后的 {len(read)} 条消息（你说的 {mine} 条、我主动发的 {len(read) - mine} 条），认为这件事已经办了或者已经说过了"
           if read else "这以后没有新的消息，我判断这件事已经办了")
    return record(CLOSED, f"悄悄标成完成，没再问你：{p['text']}", FOUND if read else SELF, why, by=MODEL, model=model, prompt=prompt,
                  t_ms=t_ms, refs=[{"kind": k, "id": x} for k, x in read], **_on(p))


def told(item_id: str, item: str, found: list[dict] | None, audit_id: str, message_id: str, model: str, prompt: str,
         t_ms: int) -> dict:
    """看检查清单的一条，有新情况，说了（消息本身在对话里）。"""
    return record(TOLD, f"看「{item}」时有新情况，告诉了你", FOUND, f"从你的资料里找到的：{materials(found)}", by=MODEL,
                  conversation_id=INBOX, message_id=message_id, check_id=item_id, t_ms=t_ms, model=model, prompt=prompt,
                  refs=[{"kind": AUDIT_CHECK, "id": audit_id}])


def filled(p: dict, link: dict, seq: int, t_ms: int, offset_min: int) -> dict:
    """办事时填了一格（errand.step 做成的那一版）。停下来问过他、他点了头的，是他定的。"""
    base = {"guess": SELF, "said": SAID, "about_me": ABOUT_ME, "habit": HABIT, "page": PAGE, "found": FOUND}[p["basis"]]
    agreed = bool(p["why"])
    return record(FILL, work.did(p), SAID if agreed and base == SELF else base,
                  work.basis(p, offset_min) + work.marks(p) + ("；停下来问过你，你点了头" if agreed else ""), by=MODEL, conversation_id=None, errand=link, t_ms=t_ms,
                  refs=_refs(p, link, seq), detail=_cell(p) | {"asked": p["why"], "agreed": True if agreed else None}, model=p["model"], prompt=p["prompt"])


def _refs(p: dict, link: dict, seq: int) -> list[dict]:
    """办事的一步指到哪：它自己那条记录，引着的记住的事。"""
    return [{"kind": work.STEP, "id": link["step"], "seq": seq},
            *({"kind": FACT_KIND if c["id"].startswith("f") else HABIT_KIND, "id": c["id"]} for c in p.get("cites") or [] if "id" in c)]


def _cell(p: dict) -> dict:
    """填的一格，决定记录里留的几样。"""
    return ({k: p[k] for k in ("site", "title", "url", "page", "group", "on", "cell", "value", "source", "exact")}
            | {k: p[k] for k in ("typed", "kind", "note", "insisted", "stranger", "late", "left") if p.get(k)})


def acted(p: dict, link: dict, seq: int, t_ms: int, offset_min: int) -> dict:
    """办事时没停下来问就做了的一处（work.alone）。是它自己定的：填的一格（同意、签名）哪怕值有出处，也没人点过头。命令的输出不抄，指过去。"""
    more = _cell(p) if p["do"] == "fill" else {"site": p.get("site"), "title": p.get("title"), "url": p["url"], "on": p["on"]} | {
        k: p[k] for k in ("path", "account", "command", "ok", "exit", "late", "changed", "running", "note", "insisted") if p.get(k) is not None}
    return record(ACT, work.what(p), SELF, work.reason(p, offset_min), by=MODEL, conversation_id=None, errand=link, t_ms=t_ms, refs=_refs(p, link, seq),
                  detail={"do": p["do"], "kind": work.sort(p), "asked": None} | more, model=p["model"], prompt=p["prompt"])


def stopped(p: dict, link: dict, seq: int, t_ms: int) -> dict:
    """办事时停下来问他的：他点了头做成的（填格子的算填，见 filled）、没点头的、点了头没做成的。"""
    return record(ASK, f"{work.did(p)}：停下来问你，{work.answered(p)}", SAID, p["why"].split("\n", 1)[0], by=CODE, conversation_id=None,
                  errand=link, t_ms=t_ms, refs=[{"kind": work.STEP, "id": link["step"], "seq": seq}],
                  detail={"do": p["do"], "kind": work.sort(p), "on": p["on"], "site": p.get("site"), "title": p.get("title"), "url": p["url"], "new_site": p["new_site"], "form": p.get("form"),
                          "asked": p["why"], "agreed": p["state"] != "refused", "done": p["state"] == "done", "answer": p.get("answer")}
                  | {k: p[k] for k in ("late", "changed") if p.get(k) is not None})


def consulted(p: dict, link: dict, seq: int, t_ms: int) -> dict:
    """办事时难题问 Gemini 的一次。依据是凭什么发、不发：你点了头、你开过的授权、没认出你本人的私事。"""
    sens = p.get("sensitive") or {"found": [], "rules": {}, "ask": []}
    seen, ruled = sensitive.seen(sens, p.get("codes", [])) if sens["found"] else "", sens["rules"]
    if sens["ask"] or sens.get("wait") or p.get("stay"):
        what = f"里面说到你的{seen}" + (f"，{sens['wait_why']}" if sens.get("wait") else "") if sens["ask"] or sens.get("wait") else "你说过别往外发"
        basis, why = SAID, f"{what}，发以前停下来问你，" + ("你没点头" if p["state"] == "refused" else "你点了头" if p.get("sent") else "没等到你点头")
    elif ruled:
        basis, why = SAID, f"里面说到你的{seen}，照你定的办：" + "；".join(f"{sensitive.names([k])}{'发' if r['send'] else '不发'}（{r['why']}）" for k, r in ruled.items())
    else:
        basis, why = SELF, "名字、号码换成了代号，没认出你本人的私事" if p.get("outgoing") else "发出去以前由程序换代号、查一遍"
    sent = p["outgoing"]["text"] if p.get("sent") else None
    return record(GEMINI, f"难题问 Gemini：{p['question']}\n{work.consulted(p)}", basis, why, by=MODEL, conversation_id=None, errand=link, t_ms=t_ms,
                  refs=[{"kind": work.CONSULT, "id": link["step"], "seq": seq}, *({"kind": CONSENT, "id": k} for k in ruled)],
                  detail={"state": p["state"], "sent": bool(sent), "took_ms": p.get("took_ms"), "model": sent and p["outgoing"]["model"],
                          "asked": sent and f"发出去的全文：\n{sent}" + (f"\n\n回答（代号已经换回真名）：\n{p['answer']}" if p["state"] == "done" else "")},
                  model=p["model"], prompt=p["prompt"])


def has_held(conn: Connection, reminder_id: str) -> bool:
    return bool(conn.execute(
        "SELECT 1 FROM records WHERE source_id = %s AND kind = %s AND device_id = %s AND erased_by IS NULL"
        " AND payload->>'reminder_id' = %s AND payload->>'point' = %s LIMIT 1",
        (SOURCE, DECISION, SERVER, reminder_id, HELD)).fetchone())


# ───────────── 读（GET /v1/decisions）─────────────

# 怎样会变：读的时候加上的一句，不存。定的时候看了哪几样、缺了哪一样，决定记录里都有（detail、依据），照它写：有了那一样就照它，当时没有，才这么定。
# 写的每一条都是真改得动的；举的例子程序都读得成规矩（rules.read）
EXAMPLE = {"time": "没说几点的提醒都定在早上 8 点", "morning": "只说了上午的提醒都定在 10 点", "afternoon": "只说了下午的提醒都定在 4 点",
           "evening": "只说了晚上的提醒都定在 9 点", "lead": "截止的事都提前 2 小时提醒", "lead_day": "截止的事都提前 2 天提醒",
           "followup": "跟进的事都放在下午问", "hours": "只在早上 8 点到晚上 10 点找我", "daily": "每天最多找我 5 次"}
# 补上去的哪一样（DEFAULTED、CUT）是因为他没说哪一样，哪一种习惯管得着（只说了时段的：那个时段的，写在 filled 的 part 里）；
# 不在这里的：没说准哪天几点，没有习惯管得着
MISSING = {"lead": ("说了提前多久", "lead"), "lead_day": ("说了提前多久", "lead_day"), "time": ("说了几点", "time"), "part": ("说了几点", None),
           **dict.fromkeys(("to_night", "afternoon", "dawn"), ("说了上午、下午还是晚上", None))}
CHANGE = {HABIT: "跟我说新的做法，或者在「记住的事」里改掉那一条，以后就不这样", ABOUT_ME: "记着的那一条不对，说一声就改"}
CHANGE_AT = {REMIND: "说错了说一声就改，不要了说一声就取消", HEARD: "不要的，说一声就取消；录的时候没说什么时候的，不会建",
             FOLLOWUP: "不用问的，说一声就取消；你自己说了什么时候提醒的，照你说的；你说过已经办了的，到时候不再问", LATE: "告诉我另外哪天几点，就改",
             CLOSED: "还没办完的，跟我说哪天再提醒", TOLD: "这样的不用告诉你，说一声",
             UNCLEAR: "告诉我哪天几点，就建", REMEMBER: "不对的，说一声，或者在「记住的事」里改", FILL: "填得不对，办的时候告诉我该填什么",
             CLOUD: "要改，在 App「发不发云端」那一页改：说的话只会让我停，不会让我发", NAME: "不对的，在词典里改"}
CHANGE_ONLY = (CLOUD, NAME, ASK, GEMINI, QUIET, ACT)                           # 不看依据
# 只在本机答的一轮（网关的 stay）：怎样才会发云端。只是说给他听，发不发照旧只认那几样
CHANGE_STAY = {**dict.fromkeys(("now", "here"), "说了别往外发，这个对话就一直留在本机；另开一个对话，没说过的才会发"),
               **dict.fromkeys(("past", "kept"), "不用到那几处的才会发；你说过别往外发的，一直只在本机"), "why": "问的不是我自己怎么定的，才会发"}
NO_CLOUD = "配上云端的 key 以后才会发"


def change(p: dict) -> str | None:
    """这一处怎样会变。p：决定记录。"""
    at, d = p["point"], p["detail"]
    if at == CLOUD:
        return _change_cloud(d)
    if at not in CHANGE_ONLY and p["basis"] in (HABIT, ABOUT_ME):
        return ("这一条告诉我哪天几点就改；往后的，" if at == TIME else "") + CHANGE[p["basis"]]
    if at == REMEMBER and d.get("unread"):
        return f"这一句像是要改我自己定的几点、几条，可我没读准，定的时候没照它：单独说一句「{EXAMPLE['time']}」这样的，往后就照它"
    return _change_time(p) if at == TIME else _change_held(d) if at == HELD else CHANGE_AT.get(at)


def _missing(said: str, kinds: list[str]) -> str:
    """当时看过、照不上的：他没说的那一样（said），和管得着的习惯。"""
    if not kinds:
        return f"以后你{said}，就照你说的。定这条的时候你没说，才由我自己定"
    return f"以后你{said}，就照你说的；跟我说一句{'、'.join(f'「{EXAMPLE[k]}」' for k in kinds)}这样的，我记着，往后就照它。定这条的时候这两样都没有用得上的，才由我自己定"


def _change_time(p: dict) -> str:
    if p["basis"] == SAID:
        return "说错了，告诉我哪天几点就改"
    if p["by"] == MODEL:                                    # 跟进：哪天问是模型挑的档
        return f"告诉我哪天几点问，就改这一条。{_missing('说了什么时候问', ['followup'])}"
    filled = p["detail"].get("filled")
    if filled is None:
        return "告诉我哪天几点，就改这一条。那时补了哪一样没记下，往后怎样会变说不出"
    lost = {x: k or part for x, k, part in ((*MISSING.get(f["what"], ("说准了哪天几点", None)), f.get("part")) for f in filled if "habit" not in f)}
    if not lost:
        return "告诉我哪天几点，就改这一条"
    return f"告诉我哪天几点，就改这一条。{_missing('、'.join(lost), [k for k in lost.values() if k])}"


def _change_held(d: dict) -> str | None:
    """跟进到点没马上说，照的是默认的规矩（held）。没记下是哪一样规矩的，不说。"""
    if not d:
        return None
    if d["kind"] == "window":
        return f"以后你跟我说一句「{EXAMPLE['hours']}」这样的，我记着，往后就照那个时段。那时没有，才照默认的 {rules.window_text(d['hours'])}。你说了几点的提醒，到点就说"
    return f"以后你跟我说一句「{EXAMPLE['daily']}」这样的，我记着，往后就照那个数。那时没有，才照默认的 {d['daily']} 条。你说了几点的提醒，到点就说，不占这几条"


def _change_cloud(d: dict) -> str | None:
    if d.get("stay"):
        return CHANGE_STAY.get(d["stay"])
    if d.get("ask"):
        return f"在 App「发不发云端」那一页给{sensitive.names(d['ask'])}点了发，才会发：当时你还没定过。说的话只会让我停，不会让我发"
    if d.get("action") == "cloud":
        return "不想发的，说一声就停，或者在 App「发不发云端」那一页关掉"
    return CHANGE_AT[CLOUD] if d else None                  # 以前的记录没写是为什么留在本机的：不说


def past(conn: Connection, ds: list[dict]) -> None:
    """提醒已经取消、办完了的，怎样能改那一句不写了：没有可改的。它自己收起来的那一条（CLOSED）照写：没办完可以再提醒。"""
    ids = [d["reminder_id"] for d in ds if d["reminder_id"]]
    on = {r["id"] for r in conn.execute("SELECT reminder_id AS id FROM chat_reminders WHERE status = 'active' AND reminder_id = ANY(%s)", (ids,))} if ids else set()
    for d in ds:
        if d["reminder_id"] and d["reminder_id"] not in on and d["point"] != CLOSED:
            d["change"] = None


def his_words(conn: Connection, ds: list[dict]) -> None:
    """依据是你说的几条（decision_obj），怎样能改那一句前面写上你的原话；那句话删了的、在口述备忘里和办事时说的，不写。"""
    mine = {d["id"]: r["id"] for d in ds if d["basis"] == SAID and d["point"] in (REMIND, TIME) for r in d["refs"] if r["kind"] == MESSAGE}
    text = {r["ext_id"]: r["text"] for r in conn.execute(
        "SELECT ext_id, payload->>'text' AS text FROM records WHERE source_id = %s AND kind = %s AND ext_id = ANY(%s) AND erased_by IS NULL ORDER BY seq",
        (SOURCE, MESSAGE, [*mine.values()]))} if mine else {}
    for d in ds:
        if d["change"] and (said := text.get(mine.get(d["id"]))):
            d["change"] = f"你的原话是「{short(said)}」，{d['change']}"


def decision_obj(r: dict) -> dict:
    p = r["payload"]
    return {"id": r["ext_id"], "seq": r["seq"], "created_ms": ledger.ms(r["t_event"]), "point": p["point"],
            "chose": p["chose"], "basis": p["basis"], "why": p["why"], "by": p["by"], "model": p["model"],
            "prompt": p["prompt"], "conversation_id": p["conversation_id"], "turn": p["turn"],
            "reminder_id": p["reminder_id"], "message_id": p["message_id"], "memo": ledger.memo_obj(p),
            "check_id": p["check_id"], "memory_id": p.get("memory_id"), "errand_id": (p.get("errand") or {}).get("id"),
            "refs": p["refs"], "detail": p["detail"], "change": change(p), "count": 1, "corrections": [], "errand": None}


def wording(conn: Connection, mid: str, at: datetime) -> dict | None:
    """记住的一条（mid）在 at 那一刻（写进去的时刻，t_captured）是什么样；那一版彻底删了，或者那时还没有它：None。"""
    r = conn.execute("SELECT seq, kind, ext_id, t_event, payload, erased_by FROM records WHERE source_id = %s AND kind = ANY(%s) AND ext_id = %s AND device_id = %s AND t_captured <= %s"
                     " ORDER BY t_captured DESC, seq DESC LIMIT 1", (SOURCE, [FACT_KIND, HABIT_KIND], mid, SERVER, at)).fetchone()
    return ledger.memory_entry(r) if r and r["erased_by"] is None else None


def since_then(conn: Connection, e: dict, zone) -> tuple[str, dict | None]:
    """记住的一条那时候是 e 这样（wording），后来怎么了：（「12 月 9 日 10:00 你改成了「…」」，写着它的那一行）；没变：空的。"""
    rows = [(r, ledger.memory_entry(r)) for r in ledger.versions(conn, e["kind"], e["id"])]
    if not rows:
        return "那一条后来彻底删了", None
    now = lambda x: (x["line"], x["status"], x["replaced_by"])         # noqa: E731
    last = now(rows[-1][1])
    if last == now(e):
        return "", None
    i = len(rows) - 1
    while i and now(rows[i - 1][1]) == last:                    # 填值、挪到别的节也写一版：从变成这样的那一版算
        i -= 1
    r, x = rows[i]
    at = _at(ledger.ms(r["t_event"]), zone, ledger.now_ms())
    if x["status"] == "active":
        return f"{at} 你改成了「{x['line']}」", r
    new = x["replaced_by"] and ledger.head(conn, e["kind"], x["replaced_by"])
    return (f"{at} 你去掉了这一条" if x["status"] == "removed" else f"{at} 换成了「{new['payload']['line']}」" if new else f"{at} 起不算了"), r


def over(conn: Connection, decisions: list[dict]) -> list[dict]:
    """记下新的一条时换掉了以前的一条（detail.over）：“定成了什么”后面接上换掉的那一句，照换掉那时的版本；彻底删了的写明删了。
    decisions：decision_obj 或决定记录的 payload；返回接好的，不改原来的。"""
    olds = {d["detail"]["over"] for d in decisions if d["detail"].get("over")}
    lines = {(r["old"], r["new"]): f"「{r['line']}」" for r in conn.execute(
        "SELECT ext_id AS old, payload->>'replaced_by' AS new, payload->>'line' AS line FROM records WHERE source_id = %s AND kind = ANY(%s)"
        " AND ext_id = ANY(%s) AND payload->>'replaced_by' IS NOT NULL AND erased_by IS NULL ORDER BY seq",
        (SOURCE, [FACT_KIND, HABIT_KIND], [*olds]))} if olds else {}
    return [{**d, "chose": f"{d['chose']}，换掉了以前记的{lines.get((d['detail']['over'], d['memory_id']), '一条（已经彻底删了）')}"}
            if d["detail"].get("over") else d for d in decisions]


def _row_obj(id: str, seq: int, t: datetime, point: str, chose: str, basis: str, why: str, **more) -> dict:
    """读的时候合成的一行（办的一件事、名字）：和一条决定一样的样子。"""
    return {"id": id, "seq": seq, "created_ms": ledger.ms(t), "point": point, "chose": chose, "basis": basis, "why": why, "by": MODEL,
            "model": None, "prompt": None, "conversation_id": None, "turn": None, "reminder_id": None, "message_id": None, "memo": None,
            "check_id": None, "memory_id": None, "errand_id": None, "refs": [], "detail": {}, "change": None, "count": 1, "corrections": [], "errand": None,
            **more}


def _quiet_obj(r: dict) -> dict:
    day, n = r["day"], r["n"]
    looks = f"{n} 次" if n > 1 else ""
    return _row_obj(f"quiet/{r['item_id']}/{day.isoformat()}", r["seq"], r["t"], QUIET, f"{day.month} 月 {day.day} 日看了「{r['item']}」{looks}，没什么要说", FOUND,
                    f"每次都从你的资料里查了（一共用到 {r['used']} 条），没有你还不知道的新情况", model=r["model"], prompt=r["prompt"], conversation_id=INBOX,
                    check_id=r["item_id"], detail={"day": day.isoformat(), "looks": n}, count=n)


def quiets(conn: Connection, before: int = 1 << 62, limit: int = 1, item: str | None = None) -> list[dict]:
    """看清单的一条没什么要说的（总账里 before 那一行以前的，新的在前），一天一条。item：只要这一条的。"""
    return [_quiet_obj(r) for r in conn.execute(
        "SELECT * FROM (SELECT payload->>'item_id' AS item_id, (t_event AT TIME ZONE %s)::date AS day, max(seq) AS seq,"
        " max(t_event) AS t, count(*) AS n, (array_agg(payload->>'item' ORDER BY seq DESC))[1] AS item,"
        " (array_agg(payload->>'model' ORDER BY seq DESC))[1] AS model,"
        " (array_agg(payload->>'prompt' ORDER BY seq DESC))[1] AS prompt,"
        " sum(CASE WHEN jsonb_typeof(payload->'found') = 'array' THEN jsonb_array_length(payload->'found') ELSE 0 END)"
        "   AS used"
        " FROM records WHERE source_id = %s AND kind = %s AND device_id = %s AND erased_by IS NULL"
        " AND payload->>'error' IS NULL AND payload->>'tell' = 'false' AND (%s::text IS NULL OR payload->>'item_id' = %s) GROUP BY 1, 2) q"
        " WHERE q.seq < %s ORDER BY q.seq DESC LIMIT %s",
        (when.local_zone(), SOURCE, AUDIT_CHECK, SERVER, item, item, before, limit)).fetchall()]


_WRITTEN = "r.source_id = 'secretary' AND r.kind = 'chat.decision' AND r.device_id = 'dev_secretary' AND r.erased_by IS NULL"


def _errands(conn: Connection, ids: list[str]) -> dict[str, dict]:
    """这几件事（编号 → 一件）：哪个网站、填了几处、猜了几处、你改过几处、停下来问过几次、做了哪些改不回的（pressed：交、发、删这几类的，和你点了头按的）、
    按过哪些认不出是哪一类的（unsure）、结束没有、办完了没有（verdict：最后一次判的结论和逐条的判定，没判过是 None）；
    acts（没问你就做了的）、cells、asks、others 是它的各条决定，一格只有现在的那一条，填过几次的，前几次的更正都挂到它下面。
    认不出是哪一类的点击、做到一半还没有下文的几下，没有决定记录：从那几步里读出来，各合成一行（loose）。"""
    rows = over(conn, [decision_obj(r) for r in conn.execute(
        f"SELECT r.seq, r.ext_id, r.t_event, r.payload FROM records r WHERE {_WRITTEN} AND r.payload->'errand'->>'id' = ANY(%s)"
        " ORDER BY r.seq", (ids,))])
    corrections.attach(conn, rows)
    run = {r["ext_id"]: r["payload"] for r in conn.execute(
        "SELECT ext_id, payload FROM records WHERE source_id = %s AND kind = ANY(%s) AND ext_id = ANY(%s) AND erased_by IS NULL ORDER BY seq",
        (work.SOURCE, [work.SAID, work.RUN, work.VERDICT], [*ids, *(f"{i}/s1" for i in ids), *(f"{i}/verdict" for i in ids)]))}      # 结论有好几版：最后一版
    steps: dict[str, list[dict]] = {}                 # 没有决定记录的几步（work.loose、work.hanging）
    for r in conn.execute("SELECT * FROM (SELECT DISTINCT ON (ext_id) seq, ext_id, t_event, payload FROM records WHERE source_id = %s AND kind = %s"
                          " AND split_part(ext_id, '/', 1) = ANY(%s) AND erased_by IS NULL ORDER BY ext_id, t_captured DESC, seq DESC) r"
                          " WHERE payload ? 'kind' AND (payload->>'state' IN ('doing', 'asking') OR payload->>'do' = 'click') ORDER BY seq", (work.SOURCE, work.STEP, ids)):
        steps.setdefault(work.id_of(r["ext_id"]), []).append(r)
    last = {d["refs"][0]["id"]: d["seq"] for d in rows if d["point"] in (ACT, ASK)}                 # 同一步先记成不知道、晚到的又说做成了：只留后一条
    out = {}
    for i in ids:
        mine, now, loose = [d for d in rows if d["errand_id"] == i and (d["point"] not in (ACT, ASK) or d["seq"] == last[d["refs"][0]["id"]])], {}, [r for r in steps.get(i, []) if work.loose(r["payload"])]
        half = [r for r in steps.get(i, []) if work.hanging(r["payload"])]
        for d in (d for d in mine if "cell" in d["detail"]):
            before = now.pop(d["detail"]["cell"], None)
            now[d["detail"]["cell"]] = {**d, "corrections": (before["corrections"] if before else []) + d["corrections"]}
        cells = {k: d for k, d in now.items() if d["point"] == FILL}
        acts = sorted([*(d for d in mine if d["point"] == ACT and "cell" not in d["detail"]), *(d for d in now.values() if d["point"] == ACT)], key=lambda d: d["seq"])
        asks, done = [d for d in mine if d["point"] == ASK], [d for d in mine if d["point"] in (FILL, ACT, ASK)]
        final = [d for d in acts if d["detail"]["kind"] in work.FINAL and d["detail"]["do"] != "fill"] + [
            d for d in asks if d["detail"]["done"] and (d["detail"].get("kind") in work.FINAL or d["detail"]["do"] == "click" and (d["detail"].get("form") or not d["detail"]["new_site"]))]
        about = {
            "id": i, "site": "、".join(dict.fromkeys(d["detail"]["site"] for d in done if d["detail"]["site"])) or "这台 Mac" * any(d["detail"].get("do") == "run" for d in done),
            "title": next((d["detail"]["title"] for d in reversed(done) if d["detail"]["title"]), None),
            "filled": len(cells), "guessed": sum(d["basis"] == SELF for d in cells.values()), "corrected": sum(len(d["corrections"]) for d in now.values()),
            "asked": len(asks) + sum(1 for d in mine if d["point"] == FILL and d["detail"]["asked"]),
            "pressed": [work.button(d["detail"]) if d["detail"]["do"] == "click" else d["chose"] for d in sorted(final, key=lambda d: d["seq"])],
            "unsure": [*(work.button(r["payload"]) for r in loose), *(work.button(d["detail"]) if d["detail"]["do"] == "click" else d["chose"] for d in acts
                                                                      if not d["detail"]["kind"] and (d["detail"]["do"] == "click" or d["detail"].get("ok"))),
                       *(f"{r['payload']['on'] or '没写字的按钮'}（还没有下文）" for r in half if r["payload"]["do"] in ("click", "answer"))],
            "over": i in run, "said": run[f"{i}/s1"]["said"] if f"{i}/s1" in run else None,
            "verdict": work.verdict(run[f"{i}/verdict"]) if f"{i}/verdict" in run else None}
        more = [_row_obj(f"errand/{i}/{id}", rs[-1]["seq"], rs[-1]["t_event"], ACT, say([r["payload"] for r in rs]), SELF, why, errand_id=i) for id, rs, say, why in (
            ("loose", loose, work.others, "它自己做的，没停下来问你"), ("half", half, work.halfway, "总账里只有开始，没有结果：正在做，或者断在中间")) if rs]
        out[i] = {"about": about, "acts": acts, "loose": more, "cells": list(cells.values()), "asks": asks, "gemini": [d for d in mine if d["point"] == GEMINI],
                  "others": [d for d in mine if d["point"] not in (FILL, ACT, ASK, GEMINI)]}
    return out


def _errand_obj(e: dict, seq: int, t: datetime) -> dict:
    """“它替你定的”里办的一件事那一行。没填过、没问过的（跑命令、查东西）不说填了几处、提没提交；按过认不出的、在网页弹的框里点了确定的、按到一半的、填完网页自己走了的，不说没提交，说没看到。"""
    a, derived, v = e["about"], sum(not d["detail"]["exact"] for d in e["cells"]), e["about"]["verdict"]
    form, bases = bool(e["cells"] or any(d["detail"]["do"] != "run" for d in e["asks"])), {d["basis"] for d in e["cells"] + e["acts"]}
    kinds, unknown = Counter(work.KINDS.get(d["detail"]["kind"], "别的") for d in e["acts"]), sum(bool(d["detail"].get("late") or d["detail"].get("running")) for d in e["acts"])
    parts = [*([v["verdict"] + (f"（差 {len(v['missing'])} 条）" if v["verdict"] == "没办完" else "")] if v else []),
             *([f"填了 {a['filled']} 处", f"猜了 {a['guessed']} 处"] if form else []), *([f"推了 {derived} 处"] if derived else []), *([f"你改了 {a['corrected']} 处"] if a["corrected"] else []), *([f"问过你 {a['asked']} 次"] if form or a["asked"] else []), *([f"问过 Gemini {len(e['gemini'])} 次"] if e["gemini"] else []),
             *([f"没问你就做了 {len(e['acts'])} 处（" + "、".join(f"{k} {kinds[k]}" for k in [*work.KINDS.values(), "别的"] if k in kinds) + f"；{unknown} 处做成没有不知道" * bool(unknown) + "）"] if e["acts"] else []),
             *(["按了" + "".join(f"「{x}」" for x in a["pressed"])] if a["pressed"] else [] if not form else ["没看到提交" if a["unsure"] or any(d["detail"].get("left") for d in e["cells"]) else "没提交" if a["over"] else "还没提交"])]
    why = ([work.gist(v)] if v and v["verdict"] != "办完了" else []) + ([f"你说的：{a['said'][:80]}"] if a["said"] else [])
    return _row_obj(f"errand/{a['id']}", seq, t, ERRAND, f"{a['site']}：" * bool(a["site"]) + "，".join(parts), next((x for x in (SELF, FOUND) if x in bases), SAID), "\n".join(why), errand=a, errand_id=a["id"])


def of_errand(conn: Connection, id: str) -> dict:
    """一件事的每一处（App 点进去看的）：没问你就做了的；每一格现在填的，猜的在最前，然后是推的、别的；再是停下来问过的、难题问过 Gemini 的、记下的。"""
    e = _errands(conn, [id])[id]
    cells = sorted(e["cells"], key=lambda d: (d["basis"] != SELF, d["detail"]["exact"], d["seq"]))
    rows = [*e["acts"], *e["loose"], *cells, *e["asks"], *e["gemini"], *e["others"]]
    return {"decisions": rows, "more": False, "errand": e["about"] if rows else None}


# 一个名字现在判成什么：它最后那一条
_NAMES = ("(SELECT DISTINCT ON (r.payload->'detail'->>'name') r.seq, r.ext_id, r.t_event, r.payload FROM records r WHERE"
          f" {_WRITTEN} AND r.payload->>'point' = 'name' ORDER BY r.payload->'detail'->>'name', r.seq DESC) r")


def _names_row(conn: Connection, before: int, mine: list[str]) -> list[dict]:
    """名字那一行：判断过几个、各判成什么。"""
    rows = conn.execute(f"SELECT r.payload->'detail'->>'verdict' AS verdict, count(*) AS n, max(r.seq) AS seq, max(r.t_event) AS t FROM {_NAMES}"
                        " WHERE r.payload->>'basis' = ANY(%s) GROUP BY 1", (mine,)).fetchall()
    if not rows or (seq := max(r["seq"] for r in rows)) >= before:
        return []
    by, n = {r["verdict"]: r["n"] for r in rows}, sum(r["n"] for r in rows)
    return [_row_obj("names", seq, max(r["t"] for r in rows), NAMES, f"名字（{n} 个）", SELF,
                     "哪些是你的隐私：" + "、".join(f"{v} {by[v]} 个" for v in VERDICTS if v in by), count=n)]


def listing(conn: Connection, *, limit: int = 50, before: int | None = None, mine: bool = False,
            reminder_id: str | None = None, message_id: str | None = None, conversation_id: str | None = None,
            turn: int | None = None, errand_id: str | None = None, memory_id: str | None = None, point: str | None = None) -> dict:
    """最近的决定，新的在上（按 seq）。筛法最多一种：这条提醒的；这条主动消息的（它自己的，它连着的提醒的，
    它出自的口述备忘的，它问的那个名字是怎么判断的）；这个对话（这一轮）的；办的这件事的（of_errand，一次全给）；
    记住的这一条的（什么时候记下的、你后来怎么改的；从另一个文件挪来的，连它挪来以前的）；point 是 name：每个名字现在判成什么。mine：只要它自己定的（found、self）。
    不筛的时候几样合成一行，seq 是那一组最后一条的：看清单“没什么要说”的按天、按项一条；办的事一件一条（照 mine 筛时，
    有过猜的才有）；名字一共一条。"""
    if errand_id:
        return {**of_errand(conn, errand_id), "week": _this_week(conn)}
    table, sql, args = "records r", "", []
    if reminder_id:
        sql, args = " AND r.payload->>'reminder_id' = %s", [reminder_id]
    elif message_id:
        m = ledger.head(conn, PROACTIVE, message_id)
        p = m["payload"] if m else {}
        sql = (" AND (r.payload->>'message_id' = %s OR r.payload->>'reminder_id' = %s"
               " OR r.payload->'memo'->>'seq' = %s OR r.ext_id = %s)")
        args = [message_id, p.get("reminder_id") or "", str((p.get("memo") or {}).get("seq", "")), p.get("decision_id") or ""]
    elif conversation_id:
        sql, args = " AND r.payload->>'conversation_id' = %s", [conversation_id]
        if turn is not None:
            sql += " AND (r.payload->>'turn')::int = %s"
            args.append(turn)
    elif memory_id:
        e = ledger.head(conn, FACT_KIND if memory_id.startswith("f") else HABIT_KIND, memory_id)
        sql, args = " AND r.payload->>'memory_id' = ANY(%s)", [ledger.came_from(conn, ledger.memory_entry(e)) if e else [memory_id]]
    elif point == NAME:
        table = _NAMES
    else:
        sql, args = " AND r.payload->>'point' <> %s AND r.payload->'errand'->>'id' IS NULL", [NAME]
    if mine:
        sql += " AND r.payload->>'basis' = ANY(%s)"
        args.append(list(MINE))
    if before is not None:
        sql += " AND r.seq < %s"
        args.append(before)
    rows = conn.execute(
        f"SELECT r.seq, r.ext_id, r.t_event, r.payload FROM {table} WHERE {'true' if point else _WRITTEN}{sql}"
        " ORDER BY r.seq DESC LIMIT %s", [*args, limit + 1]).fetchall()
    out = over(conn, [decision_obj(r) for r in rows])
    corrections.attach(conn, out)
    past(conn, out)
    his_words(conn, out)
    if not (reminder_id or message_id or conversation_id or memory_id or point):
        top = before or (1 << 62)
        groups = conn.execute(
            f"SELECT r.payload->'errand'->>'id' AS id, max(r.seq) AS seq, max(r.t_event) AS t FROM records r WHERE {_WRITTEN}"
            " AND r.payload->'errand'->>'id' IS NOT NULL GROUP BY 1 HAVING max(r.seq) < %s AND bool_or(r.payload->>'basis' = ANY(%s))"
            " ORDER BY 2 DESC LIMIT %s", (top, list(MINE if mine else BASES), limit + 1)).fetchall()
        done = _errands(conn, [g["id"] for g in groups])
        out += [_errand_obj(done[g["id"]], g["seq"], g["t"]) for g in groups]
        out += _names_row(conn, top, list(MINE if mine else BASES))
        out += quiets(conn, top, limit + 1)
        out.sort(key=lambda d: d["seq"], reverse=True)
    return {"decisions": out[:limit], "more": len(out) > limit, "week": _this_week(conn), "errand": None}


# ───────────── 每周的数（learn.weekly、listing 的 week）─────────────

# 它自己定的、分开数的几种（只数写了记录的；“没什么要说”是读的时候合成的，不算）
COUNTED = (HEARD, FOLLOWUP, TIME, HELD, CLOSED, TOLD, FILL)
COUNTED_LABEL = {HEARD: "听出来的提醒", FOLLOWUP: "跟进", TIME: "自己定的时间", HELD: "压住没说", CLOSED: "悄悄标完成",
                 TOLD: "看清单后告诉你的", FILL: "办事时猜的和查到的"}


def week_start(now: datetime) -> datetime:
    """这一周的星期一 0 点（now 的时区）。"""
    return (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)


def _this_week(conn: Connection) -> dict:
    now = datetime.now(when.zone(when.local_zone()))
    start = week_start(now)
    return {"from_ms": ledger.ms(start), **week(conn, start, now + timedelta(seconds=1))}


def week(conn: Connection, start: datetime, end: datetime) -> dict:
    """这段时间里它自己定了几处（依据 found、self，分开数），你改了几处（算数的更正，没撤销的）。"""
    mine = {r["point"]: r["n"] for r in conn.execute(
        "SELECT payload->>'point' AS point, count(*) AS n FROM records WHERE source_id = %s AND kind = %s AND device_id = %s"
        " AND erased_by IS NULL AND payload->>'basis' = ANY(%s) AND payload->>'point' = ANY(%s) AND t_event >= %s"
        " AND t_event < %s GROUP BY 1", (SOURCE, DECISION, SERVER, list(MINE), list(COUNTED), start, end))}
    mine = {k: mine.get(k, 0) for k in COUNTED}
    return {"mine": mine, "mine_total": sum(mine.values()), "corrected": len(corrections.counted(conn, start, end))}


# ───────────── 一轮回答的过程（GET /v1/conversations/{id}/turns/{turn} 的 explain）─────────────

def _span(f: str | None, t: str | None) -> str:
    def show(x: str) -> str:
        d = datetime.fromisoformat(x).astimezone()
        return f"{d.month} 月 {d.day} 日 {d:%H:%M}"
    if f and t:
        return f"{show(f)} 到 {show(t)}"
    return f"{show(f)} 以后" if f else f"{show(t)} 以前"


def _due(iso: str) -> str:
    return day_time(datetime.fromisoformat(iso).astimezone(), datetime.now())


def turn_lines(conn: Connection, conv: str, turn: int) -> list[dict]:
    """一轮回答的过程（explain）：这一轮的当前版本和它的几份留底从总账读齐，记住的事照这一轮那时候的字，后来改了的写在后面。这一轮还没写进留底：空的。"""
    h = ledger.turn_head(conn, conv, turn)
    if h is None:
        return []
    asked, inferred, kept, fixed = (ledger.head(conn, x, f"{conv}/{turn}") for x in (AUDIT_ASKED, AUDIT_INFERRED, AUDIT_REMEMBER, AUDIT_CORRECT))
    k, zone = kept and kept["payload"], when.zone(when.local_zone())
    old = {m["replaced"] for m in k["made"]} | {*k.get("dropped", [])} if k else set()          # 换掉了的、不用守了的：后来怎么了，那一行自己写着
    at = {i: h["t_captured"] for i in (h["payload"].get("memory") or {}).get("left", ())} | (
        {i: kept["t_captured"] for i in [*(m["id"] for m in k["made"]), *old, *k["same"]] if i} if k else {})
    entries = {i: (e := wording(conn, i, t)) and {**e, "later": "" if i in old else since_then(conn, e, zone)[0]} for i, t in at.items()}
    return explain(h["payload"], asked and asked["payload"], inferred and inferred["payload"], k, entries, fixed and fixed["payload"])


def explain(r: dict, asked: dict | None, inferred: dict | None, kept: dict | None = None,
            entries: dict[str, dict] | None = None, fixed: dict | None = None) -> list[dict]:
    """gateway.turn 的当前版本（和这一轮筛提醒、找跟进、记住的事、认你改了什么的留底；entries：说到的记忆那时候的样子，编号 → 一条，彻底删了的是 None，
    later 是后来怎么了，见 turn_lines；没去查的编号不在里面，用到了就报错，不写成删了）→ 给人看的几节：[{"key": 哪一节, "title", "lines"}]。走到哪一步就写到哪一步（没走到的那一节没有）。不写密钥本身，只写种类和处数。"""
    out = []
    plan = r.get("plan")
    if plan:
        gap = f"（没说上午还是下午，中间 {_span(*plan['gap'])} 没查）" if plan.get("gap") else ""
        lines = ["搜的词：" + "、".join(plan["keywords"]) if plan["keywords"] else "没定关键词，只按意思搜了你这句话",
                 *(["记录里可能的别的写法，也搜了：" + "、".join(plan["also"])] if plan.get("also") else []),
                 (f"时间：{_span(plan['from'], plan['to'])}{gap}" + (f"（照你说的「{plan['said']}」算的）" if plan.get("said") else ""))
                 if plan["from"] or plan["to"] else "没限定时间",
                 *(f"没查全：{x}" for x in r.get("missing", ()))]
        if "found" in r:
            found, total = r["found"], r.get("found_total", len(r["found"]))
            lines.append(f"找到 {total} 条，用了 {len(found)} 条（资料最多给本地模型 2 万字，装不下的没用上）"
                         if total > len(found) else f"找到 {total} 条，都用上了" if total else "什么都没找到")
            groups: dict[str, list[str]] = defaultdict(list)
            for f in found:
                groups[label(f["kind"])].append(f"{datetime.fromisoformat(f['t']).astimezone():%m-%d %H:%M}")
            lines += [f"{k} {len(v)} 条：{'、'.join(v)}" for k, v in groups.items()]
            if r.get("opened"):
                lines.append(f"资料里只有半截，又打开 {len(r['opened'])} 条看了全文再答")
        out.append({"key": "search", "title": "查资料", "lines": lines})
    if "rewritten" in r:
        picked = r.get("picked") or []
        lines = [f"问题改写成：{r['rewritten']}", f"留下 {len(picked)} 条资料" + ("：" if r.get("refused") else "，用本地模型自己的话压缩过：") if picked
                 else "一条资料也没留：查到的都用不上"]
        out.append({"key": "tidy", "title": "整理", "lines": lines + [f"· {m}" for m in picked]})
    if "removed" in r or (r.get("error") or "").startswith("Refused: "):
        lines = []
        if "removed" in r:
            codes = r.get("codes") or []
            new = sum(1 for c in codes if c.get("turn") == r["turn"])
            removed = Counter(x["type"] for x in r["removed"])
            caught = len(r.get("caught") or [])
            lines += [f"这一轮新换了 {new} 个代号，连同前几轮一共 {len(codes)} 个",
                      ("删了 " + "、".join(f"{t} {n} 处" for t, n in removed.items()) + "（发出去的是“[已删除的密钥]”）")
                      if removed else "没有要删的密钥",
                      f"发出前最后一查又拦下 {caught} 处，换成了代号" if caught else "发出前最后一查没拦下什么"]
            if "scan" in r:
                n = len(r["scan"]["replaced"])
                lines.append(f"发出前本地模型再看了一遍，又换了 {n} 处" if n else "发出前本地模型再看了一遍，没找到还剩的名字、号码")
        if (r.get("error") or "").startswith("Refused: "):
            lines.append("没发出去：" + r["error"].removeprefix("Refused: "))
        out.append({"key": "codes", "title": "换代号", "lines": lines})
    check = r.get("remind_check")
    if check is not None:
        if not check["ran"]:
            lines = ["没有当成提醒：本地模型判断你这句话不是要我到点提醒你，话里也没有“提醒我”这类字"]
        else:
            lines = [f"看了有没有要建的提醒：{BECAUSE[check['because']]}"]
            if asked is None:
                lines.append("还没看完")
            elif asked["error"]:
                lines.append("没能检查（出错了），没建提醒")
            else:
                lines += [f"建了重复提醒：{m['repeat']}，{m['what']}，下一次 {_due(m['due'])}" if m.get("repeat")
                          else f"建了提醒：{_due(m['due'])}，{m['what']}" for m in asked["made"]]
                lines += [f"要提醒「{u['what']}」，但没说清（{u['why']}），没建，先问你" for u in asked["unclear"]]
                if check["because"] == "kept":
                    lines += [f"还没建，等你说清：{p['what']}" for p in asked["pending_out"]]
                elif not asked["made"] and not asked["unclear"]:
                    lines.append("看了一遍，没有要建的提醒")
        lines += [f"没再记跟进「{x}」：你取消过同一件" for x in ((inferred or {}).get("same") or {}).get("dropped", ())]
        if inferred and inferred["made"]:
            lines += [f"另外记下了跟进：{_due(m['due'])} 来问你“{m['what']}”（你没让我提醒，是我自己要跟进的）"
                      for m in inferred["made"]]
        out.append({"key": "remind", "title": "提醒", "lines": lines})
    if check is not None or "memory" in r:
        out.append({"key": "remember", "title": "记住", "lines": _kept(r, kept, entries or {})})
    if r.get("no_cloud"):
        out.append({"key": "cloud", "title": "发不发云端", "lines": ["没配云端的 key：这一轮只在本机答，什么都没发出去，也就没换代号、没认有没有你的私事"]})
    elif r.get("stay"):
        out.append({"key": "cloud", "title": "发不发云端", "lines": [sensitive.STAY.get(r["stay"], "没发云端"), *(_compared(r["kept"]) if r["stay"] == "kept" else []), "这一轮只在本机答，什么都没发出去"]})
    elif r.get("refused"):
        out.append({"key": "cloud", "title": "发不发云端", "lines": ["整理出来的资料照抄了原文一大段，没发云端，在本机答的"]})
    elif "sensitive" in r:
        out.append({"key": "cloud", "title": "发不发云端", "lines": _sent(r)})
    if fixed is not None:
        out.append({"key": "correct", "title": "改", "lines": _fixed(fixed, kept)})
    return out


def _fixed(f: dict, kept: dict | None) -> list[str]:
    lines = [f"看了你是不是在改我之前定的：{BECAUSE_CORRECT[f['because']]}"]
    if f["error"]:
        return lines + ["没能检查（出错了），什么都没改"]
    if f.get("again") and not f["made"]:
        return lines + ["刚才没答完的那一轮已经照这句话改过了，没再改一遍"]
    if f["because"] == "kept" and not f["unclear"]:          # 等着的是要撤记下的哪一条，见“记住”
        return lines
    if not f["targets"] and not f["made"] and not f["unclear"]:
        return lines + ["没有还能改的提醒，这个对话里也没有记下的事，什么都没改"]
    if f.get("erased"):                       # 说的那条提醒彻底删了（erase._scrub）：留底里只剩编号
        return lines + ["说的那条提醒已经彻底删了，改了什么不留"]
    if f.get("reply"):
        lines.append(f"前面问了你一条提醒怎么改，这一句本地模型看成「{f['reply']}」")
    lines += [f"改了：{m['line']}" for m in f["made"]]
    swapped = {m["replaced"] for m in kept["made"]} if kept else set()
    lines += ["你说记着的一条不对：照你说的换掉了（见“记住”）" if swapped & set((u.get("left") or {}).get("ids", [])) else
              f"上一轮问你的还没动，等你说{u['needs']}" if "from" in u else f"{u['why']}，没动，先问你" if u["action"] == "unclear" else f"你要改之前定的，但{u['why']}，没动，先问你" for u in f["unclear"]]
    return lines if f["made"] or f["unclear"] else lines + ["看了一遍，你没在改哪一条"]


NOT_NOW = "出自这会儿不能发的地方：你说过别往外发，那一类没开着，或者说不清出自哪里"


def _kept(r: dict, kept: dict | None, entries: dict[str, dict]) -> list[str]:
    def line(mid: str) -> str:
        e = entries[mid]
        return f"（{label(e['kind'])}）：{e['line']}" + (f"（{e['later']}）" if e["later"] else "") if e else "一条（已经彻底删了）"

    def old(mid: str) -> str:
        e = entries[mid]
        return f"「{e['line']}」" if e else "一条（已经彻底删了）"
    if kept is None:          # 没另外摘（入口以外问的没有这一步：remind_check 也没有）
        lines = ["没有当成要记住的事：本地模型判断你这句话里没有以后一直用得上的事，话里也没有“记住”“以后都”这类字"
                 ] if r.get("remind_check") is not None else []
    elif kept["error"] == "cancelled":
        lines = ["你点了停止：有没有要记住的事没看完，什么都没记"]
    elif kept["error"]:
        lines = [f"看了有没有要记住的事：{BECAUSE_REMEMBER[kept['because']]}", "没能检查（出错了），什么都没记"]
    else:
        lines = [f"看了有没有要记住的事：{BECAUSE_REMEMBER[kept['because']]}"]
        lines += [f"记下了{line(m['id'])}" + (f"，换掉了以前记的{old(m['replaced'])}" if m["replaced"] else "")
                  for m in kept["made"]]
        lines += [f"以前就记着{line(x)}" for x in kept["same"]]
        lines += [f"你不许我做的，不用守了{line(x)}" for x in kept.get("dropped", [])]
        theirs = {x["kind"] for x in kept.get("theirs", []) if x["why"] != "dropped"}
        if any(x["why"] == "dropped" for x in kept.get("theirs", [])):
            lines.append("有一处说的是记着的哪一条不要了，见“改”，没另记")
        if kept.get("orders") or HABIT_KIND in theirs:
            lines.append("有一条说的是这一轮的提醒，没另记成习惯")
        if FACT_KIND in theirs:
            lines.append("有一处说的就是改提醒，照着改了、问你了，没另记成关于你的事")
        if kept.get("asked"):
            lines.append("有没记的（没说内容、没认出是哪一句、没说清是谁、太长……），告诉你了")
        elif not kept["made"] and not kept["same"] and not kept.get("orders") and not kept.get("theirs") and not kept.get("dropped"):
            lines.append("看了一遍，没有要记住的")
    if "memory" in r:
        used, here = r["memory"], r.get("no_cloud") or r.get("refused") or r.get("stay")
        who = "给本地模型看的" if here else "发给云端的" if r.get("cloud_called") else "留着没发的"
        lines.append(f"{who}：关于你 {len(used['facts'])} 条" + ("" if here else "（只挑和这句话有关的）")
                     + f"、你的习惯 {len(used['habits'])} 条")
        if used.get("left"):
            lines.append("没带的：" + "、".join(f"「{entries[i]['line']}」" for i in used["left"] if entries.get(i)) + f"，{NOT_NOW}")
    return lines


_PLACES = {TURN: "对话", work.SAID: "办的事", VOICE_MEMO: "口述备忘", FACT_KIND: "记住的事", HABIT_KIND: "记住的事", CHECKLIST: "检查清单"}
_ELSEWHERE = "在 App 和命令行里打的字"


def places(kinds: Iterable[str]) -> str:
    """他的几句话是在哪儿说的（consent.Secret 的 kind），一样的说一次。"""
    where = {_PLACES.get(k, _ELSEWHERE) for k in kinds}
    return "、".join(x for x in dict.fromkeys([*_PLACES.values(), _ELSEWHERE]) if x in where)


def _compared(k: dict) -> list[str]:
    """别往外说的一查（kept.py 的 note）：说到的那几句是在哪儿说的，没认出来的是为什么。"""
    return [*([k["odd"]] if k["odd"] else []), *([f"那几句是在这些地方说的：{places(x['kind'] for x in k['told'])}"] if k["told"] else [])]


def _sent(r: dict) -> list[str]:
    """发不发云端（sensitive.py）：认出了什么、照哪条授权、怎么办的；先在本机答、后来点了发的，写走到了哪一步（resent.state）。"""
    s, sent = r["sensitive"], r.get("resent")
    lines = [f"因为你这句话，{sensitive.paused(r['paused'])}"] if r.get("paused") else []
    if s["found"]:
        lines.append(f"这一轮的问题和资料里认出了你的{sensitive.seen(s, r.get('codes') or [])}")
        lines += [f"{sensitive.TOPICS[k]}：{'发' if x['send'] else '不发'}，{x['why']}" for k, x in s["rules"].items()]
        lines.append("发给了云端（名字换成代号）" if s["action"] == "cloud"
                     else f"你还没定{sensitive.names(s['ask'])}发不发给云端：这一轮先只在本机答，答完问你" if s["ask"] else "只在本机答，没发给云端")
        if s.get("wait"):
            lines.append(f"{sensitive.names(s['wait'])}开着，可{s['wait_why']}")
    else:
        lines.append("这一轮的问题和资料里没认出你本人、家里人的健康、钱、身份和居留、官司和案底、宗教政治和性取向的事")
    if r.get("kept") and not _compared(r["kept"]) and r["kept"]["of"]:
        lines.append(f"和你说过别往外说的 {r['kept']['of']} 句比过，没说到")
    if sent:
        lines.append(f"你点了“{CLOUD_ANSWERS[sent['by']]}”：" + {
            "sending": "正在发给云端重答", "done": "发给云端重答了，现在的回答是云端的",
            "failed": f"{'没有发' if sent.get('error_code') in ('dictionary', 'local_model') else '发给云端时出错了'}（{sent.get('error')}），回答还是本机的",
            "withdrawn": f"没有发，{sent.get('why')}，回答还是本机的",
            "gone": f"没有重答，{sent.get('why')}。回答还是本机的",
            "interrupted": "还没答完后台就重启了，没再发，回答还是本机的"}[sent["state"]])
    if r.get("withheld"):
        lines.append(f"查到的资料里有 {len(r['withheld'])} 条没放进要发的，{NOT_NOW}")
    if r.get("cloud_called") and (past := r["outgoing"]["history"]):
        lines.append(f"发出去的带着前面第 {'、'.join(map(str, past))} 轮的问答")
    return lines


def hold_slot(due: datetime) -> datetime:
    """到点以后第一次心跳的时刻（整点、半点）。"""
    base = due.replace(second=0, microsecond=0)
    if base < due:
        base += timedelta(minutes=1)
    return base + timedelta(minutes=(30 - base.minute % 30) % 30)
