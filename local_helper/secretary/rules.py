"""程序认得的习惯（docs/秘书后台.md「它怎么学」）：程序自己定的默认值只有这几样，你的习惯能管到它们。

  time       没说几点的提醒定在几点（默认 9:00）
  morning    只说了上午的提醒定在几点（默认 9:00）
  afternoon  只说了下午的（默认 15:00）
  evening    只说了晚上的（默认 20:00）
  hours      主动消息只在几点到几点说（默认 9–21 点，.env 的 LOCAL_HELPER_PROACTIVE_HOURS）
  daily      每天最多主动说几条（默认 3 条）
  lead       截止的事提前多久提醒（默认：带钟点的提前 1 小时，只说了哪天的提前 1 天；when.py）
  followup   推断的跟进在一天里什么时候问（默认：模型挑的档自带的钟点，when.BUCKETS）。记钟点（at）或时段（part：morning、
             afternoon、evening；时段换成钟点照上面 morning / afternoon / evening 的习惯，没有就 9、15、20 点）。
             跟进的时刻取不早于原来时刻的第一个这个钟点（when.bucket）
  cloud.<类>  他本人、家里人的健康、钱、身份和居留、官司和案底、宗教政治和性取向的事发不发给云端（../sensitive.py；
             默认：这一轮先在本机答，再问他，secretary/consent.py）。程序照这一行的字认（parse_cloud），不问模型

一条习惯记下时（你说的、亲手写的、学来的都一样），本地模型填 values 的那一步顺带看它是不是在定其中一样（remember.py、
memory.fill）：是，就把值结构化地记在这条习惯上（rule）。程序定这几样时先看在用的习惯：有就照它，决定记录的依据是 habit、
指到那一条；没有才用默认，依据照旧是 self。两条习惯定同一样：新的换掉旧的（memory.py）。认不成这几样的照旧只进提示词。
"""

from __future__ import annotations

import re

from .. import sensitive
from ..vision import schema
from .when import span

KINDS = ("time", "morning", "afternoon", "evening", "hours", "daily", "lead", "followup")
CLOCKS = ("time", "morning", "afternoon", "evening")
RANGE = {"time": (0, 23), "morning": (5, 11), "afternoon": (12, 17), "evening": (17, 23)}   # 几点算得上这一种
WHAT = {"time": "没说几点的提醒", "morning": "只说了上午的提醒", "afternoon": "只说了下午的提醒", "evening": "只说了晚上的提醒"}
PART = {"上午": "morning", "下午": "afternoon", "晚上": "evening"}                     # 跟进的时段：模型的写法 → 程序的
PART_NAME = {v: k for k, v in PART.items()}
PART_WORDS = {"morning": re.compile("上午|早上|早晨|清晨"), "afternoon": re.compile("下午|午后"),
              "evening": re.compile("晚上|傍晚|夜里|晚间")}                          # 这句话里要说到这个时段
PART_HOURS = {"morning": 9, "afternoon": 15, "evening": 20}                          # 时段没有习惯管着时定在几点
# 给模型的写法：kind 是 none 就不是这几样（不用 anyOf：本地模型的结构化输出认得简单的）
SCHEMA = schema(kind={"type": "string", "enum": ["none", *KINDS]}, at={"type": ["string", "null"]},
                part={"type": ["string", "null"]}, start={"type": ["integer", "null"]}, end={"type": ["integer", "null"]},
                n={"type": ["integer", "null"]})
ASK = ("- rule：这条做法是不是在定下面其中一样，是就写出来，不是就写 {\"kind\": \"none\"}，别的项写 null："
       "time（没说几点的提醒定在几点）、morning / afternoon / evening（只说了上午 / 下午 / 晚上的提醒定在几点），这四样 at 写他说的钟点"
       "（「早上 8 点」写 \"08:00\"），他没说具体几点就不是这四样；"
       "followup（你自己要回头问他的跟进——不是他让你提醒的——放在一天里什么时候问：说了钟点的 at 写钟点；"
       "只说了上午 / 下午 / 晚上的 at 写 null，part 写 \"上午\"、\"下午\" 或 \"晚上\"）、"
       "hours（主动给他发消息只在几点到几点，start、end 写钟点，如 8 和 22）、daily（每天最多主动给他发几条，n 写条数）、"
       "lead（有截止的事提前多久提醒，n 写换成小时的数：「提前一天」写 24，「提前两小时」写 2）。\n")
NONE = {"kind": "none", "at": None, "part": None, "start": None, "end": None, "n": None}
_HM = re.compile(r"([0-9]{1,2}):([0-9]{2})")
_NUM = re.compile(r"[0-9]{1,2}|[零一二两三四五六七八九十]+")
_CN = "零一二三四五六七八九"


def _number(s: str) -> int:
    if s.isdigit():
        return int(s)
    s = s.replace("两", "二")
    if "十" not in s:
        return _CN.index(s[-1])
    a, _, b = s.partition("十")
    return (_CN.index(a[-1]) if a else 1) * 10 + (_CN.index(b[0]) if b and b[0] in _CN else 0)


def said_numbers(line: str) -> set[int]:
    return {_number(m[0]) for m in _NUM.finditer(line)}


def said_hours(line: str) -> set[int]:
    """这句话里说到的钟点（「早上 8 点」「晚上十点」「8 到 22 点」）：每个数算上午、下午两种。"""
    return {h for n in said_numbers(line) for h in (n, n + 12)}


def said_leads(line: str) -> set[int]:
    """这句话里说到的提前多久，换成小时：数 × 这句话里出现的单位（小时 1、天 24、周 168）。"""
    units = [u for w, u in (("小时|钟头|个钟", 1), ("天|日", 24), ("周|星期|礼拜", 168)) if re.search(w, line)]
    return {n * u for n in said_numbers(line) for u in units}


_BA = "(以前|之前|前|以后|之后|后)?"
_SPAN = re.compile(rf"({_NUM.pattern})\s*(?:(?:点钟?|时|:00)\s*{_BA}|(?=[到至~–—-]))[^0-9零一二两三四五六七八九十]{{0,12}}"
                   rf"({_NUM.pattern})\s*(?:点钟?|时|:00)\s*{_BA}")


def said_window(line: str) -> tuple[int, int] | None:
    """这句话说的允许的时段，从几点到几点（只到 12 小时制：上午下午由模型分）。说的是不许的（「晚上十点以后、早上八点以前别找我」
    「10 点到 8 点别找我」）：反过来。看不出是哪一段：None。"""
    m = _SPAN.search(line)
    if m is None:
        return None
    a, b = _number(m[1]) % 12, _number(m[3]) % 12
    if (m[2] or "").endswith("前") or (m[4] or "").endswith("后"):        # 「八点以前、十点以后」：说的是十点到八点
        a, b = b, a
    return (b, a) if re.search("别|不|勿|免", line) and not re.search("只|仅", line) else (a, b)


def within(window: tuple[int, int], hour: int) -> bool:
    """这个钟点在不在时段里。(22, 2) 是晚上 10 点到第二天 2 点。"""
    a, b = window
    return a <= hour < b if a < b else hour >= a or hour < b


def window_text(window: tuple[int, int]) -> str:
    a, b = window
    return f"{a}–{b} 点" if a < b else f"{a} 点到第二天 {b} 点"


def check(raw, line: str) -> dict | None:
    """模型给的 rule → 程序用的；不是这几样、值不合理（上午定在 15 点、允许的时段和他说的正好相反）：None（这条习惯只进提示词）。
    钟点还要是这条习惯里说到的：2026-12-20 真模型上把提示词例子里的钟点照抄过来（「跟进的事都放在上午问」认成上午 10:00；
    改了提示词以后「只说下午的提醒都定在 4 点」又认成没说几点的定在 8:00），提示词挡不住，程序对一遍。
    发不发云端的规矩不看模型，照这一行的字认（parse_cloud）。"""
    if (c := parse_cloud(line)) is not None:
        return c
    if not isinstance(raw, dict) or raw.get("kind") not in KINDS:
        return None
    kind, said = raw["kind"], said_hours(line)
    if kind == "followup":     # 说了钟点的记钟点（这句话里说了时段的，钟点要在这个时段里）；只说了时段的记时段（也要是说到的）
        m = _HM.fullmatch(str(raw.get("at") or "").strip())
        parts = [k for k, w in PART_WORDS.items() if w.search(line)]
        if m and int(m[2]) <= 59 and int(m[1]) in said and all(RANGE[k][0] <= int(m[1]) <= RANGE[k][1]
                                                                 for k in ("time", *parts)):
            return {"kind": kind, "at": f"{int(m[1]):02d}:{m[2]}"}
        part = PART.get(raw.get("part"))
        return {"kind": kind, "part": part} if part in parts else None
    if kind in CLOCKS:
        m = _HM.fullmatch(str(raw.get("at") or "").strip())
        lo, hi = RANGE[kind]
        if not m or not lo <= int(m[1]) <= hi or int(m[2]) > 59 or int(m[1]) not in said:
            return None
        return {"kind": kind, "at": f"{int(m[1]):02d}:{m[2]}"}
    if kind == "hours":
        a, b = raw.get("start"), raw.get("end")
        if not (isinstance(a, int) and isinstance(b, int) and 0 <= a <= 23 and 0 <= b <= 24 and a in said and (b in said or b + 24 in said)):
            return None
        b = b or 24                                  # 到半夜 12 点
        return {"kind": kind, "start": a, "end": b} if a != b and said_window(line) == (a % 12, b % 12) else None
    n = raw.get("n")
    if kind == "lead":                               # 提前多久也要是这句话里说到的（同上）
        return {"kind": kind, "n": n} if isinstance(n, int) and 1 <= n <= 24 * 31 and n in said_leads(line) else None
    return {"kind": kind, "n": n} if isinstance(n, int) and 1 <= n <= 20 else None


# 发不发云端（sensitive.py）：一行管一类，程序照字认，不问模型（上面给模型的 rule 没有这一种，提示词不用改）：
#   「健康的事可以发给云端（换代号）」→ {"kind": "cloud.health", "send": true}
#   「健康的事不发给云端，只在本机答」→ {"kind": "cloud.health", "send": false}
# 要说到云端、只说到一类、说了发还是不发；一行说了两类的、看不出发不发的（「问云端前先问我」）不是规矩，下次照样问。
CLOUD = "cloud."
_CLOUD = re.compile(r"云端|云上")
_NO = re.compile(r"不发|别发|不要发|不能发|不许发|不给|别给|不交给|只在本机|只用本机")
_YES = re.compile(r"可以|都发|能发|照发|发给|发到|交给")


def parse_cloud(line: str) -> dict | None:
    keys = sensitive.topics_in(line) if _CLOUD.search(line) else []
    if len(keys) != 1 or not (_NO.search(line) or _YES.search(line)):
        return None
    return {"kind": CLOUD + keys[0], "send": not _NO.search(line)}


def cloud_line(topic: str, send: bool) -> str:
    """问过他以后记进“我的习惯”的那一行（parse_cloud 认得回来）。"""
    return f"{sensitive.TOPICS[topic]}的事可以发给云端（换代号）" if send else f"{sensitive.TOPICS[topic]}的事不发给云端，只在本机答"


def cloud_rules(habits: list[dict]) -> dict[str, dict]:
    """发不发云端的规矩：类 → 管着它的那条习惯。"""
    return {k.removeprefix(CLOUD): e for k, e in of(habits).items() if k.startswith(CLOUD)}


def describe(rule: dict) -> str:
    """“记下了”那一行写它管到了什么：以后没说几点的提醒定在 8:00。"""
    kind = rule["kind"]
    if kind.startswith(CLOUD):
        what = sensitive.TOPICS[kind.removeprefix(CLOUD)]
        return f"以后{what}的事发给云端（名字换成代号）" if rule["send"] else f"以后{what}的事不发给云端，只在本机答"
    if kind in CLOCKS:
        return f"以后{WHAT[kind]}定在 {int(rule['at'][:2])}:{rule['at'][3:]}"
    if kind == "hours":
        return f"以后只在 {window_text((rule['start'], rule['end']))}主动找你"
    if kind == "lead":
        return f"以后有截止的事提前 {span(rule['n'])}提醒你"
    if kind == "followup":
        return (f"以后跟进的事定在 {int(rule['at'][:2])}:{rule['at'][3:]} 问你" if rule.get("at")
                else f"以后跟进的事放在{PART_NAME[rule['part']]}问你")
    return f"以后每天最多主动找你 {rule['n']} 次"


def of(habits: list[dict]) -> dict[str, dict]:
    """在用的习惯里管着这几样的：种类 → 那一条（同一种有两条时取后记的那条；记的时候已经让新的换掉旧的）。"""
    out: dict[str, dict] = {}
    for e in sorted(habits, key=lambda e: (e["changed_ms"], e["id"])):
        if e.get("rule"):
            out[e["rule"]["kind"]] = e
    return out


def clocks(habits: list[dict]) -> dict[str, tuple[int, int, dict]]:
    """when.parse 用的：种类 → （几点，几分，那条习惯）；lead 是（提前几小时，0，那条习惯）。"""
    got = of(habits)
    return {**{k: (int(e["rule"]["at"][:2]), int(e["rule"]["at"][3:]), e) for k, e in got.items() if k in CLOCKS},
            **({"lead": (got["lead"]["rule"]["n"], 0, got["lead"])} if "lead" in got else {})}


def followup(habits: list[dict]) -> tuple[int, int, dict, dict | None] | None:
    """推断的跟进在一天里什么时候问：（几点，几分，那条习惯，时段的钟点照的习惯）；没有这条习惯是 None。
    只说了时段的：照“只说了上午 / 下午 / 晚上的提醒定在几点”的习惯，没有就 9、15、20 点（PART_HOURS）。"""
    got = of(habits)
    e = got.get("followup")
    if e is None:
        return None
    r = e["rule"]
    if r.get("at"):
        return int(r["at"][:2]), int(r["at"][3:]), e, None
    if p := got.get(r["part"]):
        return int(p["rule"]["at"][:2]), int(p["rule"]["at"][3:]), e, p
    return PART_HOURS[r["part"]], 0, e, None


def window(habits: list[dict], default: tuple[int, int]) -> tuple[tuple[int, int], dict | None]:
    """主动消息的时段：（几点到几点，管着它的习惯；默认的是 None）。"""
    e = of(habits).get("hours")
    return ((e["rule"]["start"], e["rule"]["end"]), e) if e else (default, None)


def daily(habits: list[dict], default: int) -> tuple[int, dict | None]:
    """每天最多主动说几条：（条数，管着它的习惯；默认的是 None）。"""
    e = of(habits).get("daily")
    return (e["rule"]["n"], e) if e else (default, None)
