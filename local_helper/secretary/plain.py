"""他这句话是不是干脆的吩咐：建提醒（asked.py）、改提醒（correct.py）都先过这一处（docs/秘书后台.md「主动」「它怎么学」）。

规矩：认得出是干脆的吩咐才动手，别的都不动、问他一句，说出是哪几个字没弄明白。不去列举反着说、问着说有哪些写法，反过来：
动手的那一小句（「看牙那个取消吧」「明天三点提醒我开会」）里，去掉动手的字、说的是哪一条、说时间的字、有没有都一样的字（把、帮我、吧），
一个字都不许剩。「不需要取消」剩「不需要」，「他说要取消」剩「他说」，「可能要取消」剩「可能」：都不动。
  · 客气的问法是吩咐：「能不能提醒我」「帮我取消好吗」。「可以取消吗」「取消了吗」不是。
  · 说缘由的小句（「那天我不在家」）随他怎么说，只看几样：假设（要是、的话）、还没定、刚说「他说」就接上的、说完又收回的
    （「算了」）、说这一条要留着的。
  · 因为不去了、不开了才取消的（「看牙不去了，提醒取消吧」）：「不」说的是那件事，是吩咐。
说时间的字有没有着落在 phrase.py（missed）、retime.py（stray）里查，这里只认口气。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from . import phrase

# 比提到没提到以前先去掉的：谁都会说的词、虚字。剩下的一截一截，比两个字两个字一样不一样
COMMON = re.compile("提醒|跟进|一下|今天|明天|后天|昨天|今晚|明晚|早上|上午|中午|下午|晚上|每天|每周|每月|时候|时间|事情|东西|怎么|什么|多少|"
                    "没有|知道|觉得|记得|已经|可以|需要|应该|现在|以后|之前|小时|分钟|问问|看看|帮我|周[一二三四五六日天末]|星期|[一两几]个|"
                    "[的了吗呢吧啊呀嘛是不有我你他她它您们这那哪谁就都也还在和跟给把被让叫去来到要能很太没再又]")


def core(line: str) -> list[str]:
    """去掉谁都会说的词、虚字、数字和标点以后剩下的几截：「给房东打电话」→ 房东打电话。"""
    return re.findall("[\u4e00-\u9fff]+|[a-z]{2,}", COMMON.sub(" ", phrase.flat(line).lower()))


def pairs(runs: list[str]) -> set[str]:
    return {x for r in runs for x in ([r] if r.isascii() else [r[i:i + 2] for i in range(len(r) - 1)])}


def mentions(text: str, line: str) -> bool:
    """他的话里提没提到这条提醒：去掉谁都会说的词以后，有两个字连着一样，或有一个一样的英文词；内容只剩两三个字的（「吃药」），
    那几个字都在也算（「明天的药晚点吃」）。宁可多认一次。"""
    said, mine = core(text), core(line)
    return bool(pairs(said) & pairs(mine)) or len("".join(mine)) in (2, 3) and set("".join(mine)) <= set("".join(said))


# ───────────── 共用的字 ─────────────

def _any(*words: str) -> str:
    """几组用 | 隔开的词，长的在前。"""
    return "|".join(sorted("|".join(words).split("|"), key=len, reverse=True))


NO = "不别没莫勿甭非未无休"                                  # 事的名字里有这几个字，也不当成说过了
_ASK = "能不能|可不可以|可以不可以|能否|可否"
_FILL = _any("你|您|我|咱|把|将|帮我|帮忙|帮|给我|替我|给|麻烦|劳驾|辛苦|拜托|请|谢谢|谢了|多谢|那|那么|那就|就|直接|赶紧|赶快|马上|立刻|都|也|全|全部|"
             "一起|还是|干脆|想|想要|要|需要|得|一下|了|啦|吧|呀|啊|哦|噢|哈|嗯|呗|嘛|嘞|哎|唉|喂|嗨|好|好的|好了|行|行了|ok|okay|hi|hey|please|pls|"
             "这个|那个|这条|那条|这件|那件|这|那|它|个|条|件|事|事情|事儿|时间|的|地|得|之|另外|对了|还有|顺便|然后|接着|所以|不过|但是|但|因为|由于|"
             "既然|其实|反正|嗯嗯|小助手|秘书|亲爱的|干活|记得|一定|务必|千万")
_CHANGE = _any(_FILL, "提醒|跟进|闹钟|日程|安排|通知|刚|刚才|刚刚|上面|前面|之前|说的|建的|定的|设的|记的|加的|叫你|让你|这边|那边|里面|里头|里|掉|"
               "这次|那次|这回|那回|下次|那一次|这一次|下一次|当天|现在|先|暂时|临时|要不(?!要)|是|去|来|在|这事|那事|整条|整个|彻底|永久|永远|统统|"
               "原来(?=[的那定约说])|本来(?=[的那定约说])")
_POLITE = re.compile(f"(?:{_ASK}|能|可以|方便|可否)")
_TAG = re.compile("(?:好吗|行吗|可以吗|好么|行么|可以么|好不好|行不行|可不可以|成吗|好嘛|好不|行不|ok吗)?$")
_ALLOWED = re.compile("可以(?=(?:删|去|撤|关|停|取消|不用)[^吗么?]{0,6}[了吧]$)")                # 「这条可以删了」：是叫删
_HELP = re.compile("帮|给我|替我|麻烦|请|劳驾|拜托|把|please")
_MIGHT = "如果|(?<![主需重只])要是|假如|假设|倘若|万一|除非|一旦|(?<!可以)(?<!方便)(?<!行)(?<!能)(?<!麻烦)(?<!有空)(?<!没事)(?<!不忙)的话"
_UNSETTLED = ("没(?:有)?(?:想好|定(?!时)|决定|确定|说好|商量好)|不(?:确定|一定)|说不[准定]|拿不准|看情况|考虑|犹豫|纠结|再(?:说|议|定|看看|想想)|"
              "等.{0,8}(?:通知|确认|回复|消息)")
_JOKE = "当我没说|随便说|说着玩|可惜|开玩笑|逗你|骗你|闹着玩|瞎说|随口|(?:你|你就)?别(?:理|管|听)(?:他|她|它)|不是(?:我|跟你|对你)说"
_WAITS = re.compile(f"等(?!会|下|一下|我一下).{{1,12}}(?:了|完|好|到|后|再说)|(?:{_UNSETTLED})[吧啊呢了哦]*")       # 「等合同签了」「看情况吧」
_SAYS = re.compile("(?:说|讲|问|告诉我|建议|要求|(?<![别不要用])(?:让我|叫我)|希望|觉得|以为|提到|回复|通知)(?:我)?$")
_MINE = re.compile("(?:我|就)(?:是|想|再|就)?(?:说|讲|问|觉得|希望)$")
_NOTE = re.compile("(?:帮我|给我|你|请|麻烦)*(?:再|先|就)?(?:记(?:一下|下来?|着|个|一条|住)|备忘录?|待办|任务|提醒(?:我|事项)?|建个提醒|设个提醒|安排|事情?|时间|秘书|小助手)?")
_BACK = re.compile("(?:不用|不要|不必|别)(?:了|吧|啊|呢)*$|(?:还是)?算了$|等等|等一下|等会儿?$|先别|还是别|还是不|别了|先不|不对|说错|不不")
_OTHER = re.compile("(?:别的|其他|其它|其余|剩下|另外|以后|平时|后面|时间|内容|地点|另一)")   # 「明天的改到九点，别的不用改」：反着说的是别的几条
_WONDER = re.compile("合适|来得及|会不会|要不要|是不是|该不该|行不行|对不对|怎么样$|如何$|可以吗$|可以么$")


@dataclass
class Clause:
    """一小句：在 t 里的起止，后面跟的标点（换行是 \\n），第几句（句号、问号、感叹号、换行隔开）。"""
    a: int
    b: int
    end: str
    n: int
    text: str

    @property
    def asks(self) -> bool:
        return self.end in ("?", "？")


def clauses(text: str) -> tuple[str, list[Clause]]:
    t, ends = phrase.cut(text)
    out, a, n = [], 0, 0
    for i, c in ends:
        if i > a:
            out.append(Clause(a, i, c, n, t[a:i]))
        elif out and c in ("?", "？"):                             # 「取消吧，？」
            out[-1].end = c
        n += bool(c) and c in phrase.STOPS
        a = i + 1
    return t, out


def rest(x: str, words: re.Pattern, base: date, whole: tuple[str, ...] = (), chars: str = "", spans: list[tuple[int, int]] = ()) -> str:
    """x 去掉认得的以后剩下的字：说时间的词、words（有没有都一样的字）、和 whole 里哪一句有两个字以上连着一样的、chars 里的每个字、spans。"""
    seen = bytearray(len(x))

    def drop(a: int, b: int) -> None:
        seen[a:b] = b"\1" * (b - a)
    for a, b in spans:
        drop(a, b)
    for w in phrase.words(x, base):
        if w.kind not in "?" and not (w.kind == "-" and w.said in ("各",)):
            drop(w.a, w.b)
    for line in whole:
        for a, b in phrase.commons(x, line):
            drop(a, b)
    for m in words.finditer(x):
        drop(m.start(), m.end())
    return "".join(" " if s or c in chars else c for s, c in zip(seen, x)).strip()


def _said(x: str) -> str:
    """剩下的几截里头一截：说给他听的。"""
    return x.split()[0] if x.split() else x


# ───────────── 改以前的：取消、改时间、改内容、撤销记下的 ─────────────

_DO = "去开做吃打买学练看办搞弄搬约见交取寄还上下跑走赶接送拿订修洗喝倒"
_NOT_REMIND = ("(?:不用|不要|别|不必|不需要|没必要|用不着|甭|无需|不)(?:再|来|给我|我|都|每次|每天|天天|每周|每月|总|老|继续|麻烦){0,3}(?:提醒|叫|喊|通知|问|跟进|惦记|管|催|响|盯|记着)"
               "(?:我|它|这个|这事|这件事|了|啦|也行|也可以|也成|就行|就好){0,3}")
ACT = {
    "cancel": f"取消|删[掉除]?|撤[掉销]?|去掉|关[掉了闭]|停[掉了]?|跳过|作废|免了|算了|划掉|拿掉|清掉|{_NOT_REMIND}|(?:不用|不要|不需要|不必)[了啦]|"
              f"不(?:再|想|用|要|能|打算)?[{_DO}](?P<thing>[^,了]{{0,5}})了|[{_DO}]不[了成]了?",
    "retime": "改(?:过去(?!的)|[成到为在])?|换[成到]?|推(?:迟|后|延)?[到在成]?|挪[到在]?|移[到在]?|延(?:后|迟|期)?[到在]?|调[到整成]?|提[前早]?[到在]?|往[前后][推挪移延]?[到在]?|"
              "拖到|放[到在]|定[到在成]?|约[到在]|顺延|变[成到]|缓|早|晚|再(?:提醒|叫|喊|说|来|问|响)|叫我",
    "reword": "改[成为问]?|换[成个]?|[再还]?加[上个一]?句?|带上|写[上进明]去?|去掉|删掉|不用|不要|别|补[上充]|添[上加]|备注|注明|而不是|而是|就行|就好|当面",
    "undo": "不是(?:这个|那个)?意思|(?:别|不用|不要|不必)(?:再)?记(?:着|住|这个|这条|下来|了)?|记[错反]了?|不对|撤[销回掉]?|删[掉除]?|去掉|取消|忘[掉了]|不算|作废|说错|"
            "搞错|弄错|没(?:这么)?说过|不是这样",
}
ACT = {k: re.compile(v) for k, v in ACT.items()}
# 小句里有这几个字，说的就是在动这一条（改时间的单个「早、晚」不算，「我起得早」也有）
STRONG = {"cancel": ACT["cancel"], "undo": ACT["undo"], "retime": re.compile("改|换[成到]|推[迟后延到]|挪|延[后迟期]|提[前早]|往[前后][推挪移延]"),
          "reword": re.compile("改|换|[再还]加|加[上一]|去掉|删掉|写[上进]")}
KEEP = {"cancel": re.compile("留着|保留|(?:别|不要|不用|先不|不)(?:动|删|取消|撤|停)|照[旧常]|还要(?:提醒|的?$)|继续提醒"),
        "retime": re.compile("(?:别|不要|不用|先不|不)(?:动|改|变|挪|推)|照[旧常]|保持"), "undo": re.compile("留着|保留|(?:别|不要|不用|不)(?:动|删|撤|取消)")}
KEEP["reword"] = re.compile(KEEP["retime"].pattern + "|(?:别|不要|不用|先不|不)(?:换|加|写)")
_WORDS = re.compile(_CHANGE)
_EVERY = re.compile(_any(_CHANGE, "以后|往后(?![推挪移延])|今后|从此|每次|每回|开始|起|固定"))
_REWORD = re.compile(_any(_CHANGE, "一句|一条|内容|应该是|问|问问|提一下|顺便|时候|的时候"))
_SHOULD = re.compile("应该(?!是)|估计|可能|也许|大概|恐怕|好像|差点|打算|准备")


def _about(cs: list[Clause], line: str, others: list[str]) -> list[Clause]:
    """说这一条的那几小句：提到它的，和没提到哪条、跟在它后面的。提到别的几条的、「另外」「对了」起头又没提到它的不算。"""
    out, last = [], True
    for c in cs:
        last = True if mentions(c.text, line) else False if any(mentions(c.text, o) for o in others) or re.match("另外|对了|还有(?!就)|顺便|再帮我", c.text) else last
        if last:
            out.append(c)
    return out or cs


def change(text: str, line: str, action: str, base: date, when: str | None = None, what: str | None = None, reason: str | None = None,
           others: list[str] = (), repeated: bool = False, also: list[str] = ()) -> str | None:
    """他是不是在干脆地吩咐改这一条（line：它的内容）。是：None；不是、说不准：他的哪几个字没弄明白。
    when：改到什么时候的那几个字；what：改成什么；reason：模型摘的原因；others：给模型看过的别的几条的内容；
    repeated：这一条是重复的；also：这一条同时还要改的另一处摘出来的字（「换成买豆浆，放到周五」）。"""
    t, cs = clauses(text)
    line, others, act = phrase.norm(line), [phrase.norm(o) for o in others], ACT[action]
    about, news = _about(cs, line, others), phrase.norm(what or "")
    at = {w.said for w in phrase.words(phrase.norm(when), base) if w.kind in phrase.TIME} if when else set()
    cause = phrase.norm(reason or "")
    if len(rest(cause, _WORDS, base)) < 2 or re.search(f"{_MIGHT}|{_UNSETTLED}|{_JOKE}", cause):
        cause = ""
    single, words = "".join(c for c in line if c not in NO), _REWORD if action == "reword" else _EVERY if repeated else _WORDS
    # 新时间的几个字都在的那一小句才是在改（「明天有客人，看牙改到明天晚上」的头一句不是）
    most = max((sum(s in c.text for s in at) for c in about), default=0)
    done: list[Clause] = []
    turned = any(STRONG[action].search(c.text) or re.search("换个?(?:时间|日子)|不是", c.text) for c in about)
    for c in about:
        x = c.text
        name = phrase.commons(x, line)
        # 「不去超市了」：中间说的是什么，另外要认得（「不去可惜了」不是）
        hits = [s for m in act.finditer(x) if not any(a <= m.start() and m.end() <= b for a, b in name)
                for s in ([(m.start(), m.start("thing")), (m.end("thing"), m.end())] if m.groupdict().get("thing") else [m.span()])]
        strong = any(not any(a <= m.start() and m.end() <= b for a, b in name) for m in STRONG[action].finditer(x))
        if action == "retime":
            strong = strong or most > 0 and sum(s in x for s in at) == most
        elif action == "reword":
            strong = strong or any(x[a:b] not in line for a, b in phrase.commons(x, news)) or bool(re.search(f"(?:不用|不要|别)(?:再)?[{re.escape(single) or '~'}]", x))
        # 「开会早点结束，11点还有事」；光说一个时间的（「还是八点半吧」）是在改
        if action == "retime" and not (hits or name or turned) and rest(re.sub("还有|了", "有", x), words, base):
            continue
        if not strong or _OTHER.match(x) and any(d is not c for d in about) and KEEP[action].search(x):
            continue
        # 「这两天不用提醒」：是吩咐，哪几天没说清由 retime.stray 去问
        if (lost := _order(x, c.asks, hits if action in ("undo", "reword") else [*hits, *(m.span() for m in phrase.FEW.finditer(x))], words, base, (line, *others, *map(phrase.norm, also), cause) + ((news,) if news else ()),
                           single + (news if action == "reword" else ""), KEEP["reword"] if action == "reword" else None)):
            return lost
        done.append(c)
    if not done:
        return phrase.norm(text)[:40]
    return _around(cs, about, done, line, action)


def _order(x: str, asks: bool, spans: list, words: re.Pattern, base: date, whole: tuple[str, ...], chars: str, no: re.Pattern | None) -> str | None:
    """动手的这一小句是不是干脆的：剩下的字；问着说的整句。"""
    y, polite = x, False
    if tag := _TAG.search(x)[0]:
        y, polite = x[:-len(tag)], True
    if _HELP.search(y) and (m := _POLITE.search(y)):
        y, polite = y[:m.start()] + "请" * (m.end() - m.start()) + re.sub("[吗么]$", "请", y[m.end():]), True
    if no and (m := no.search(y)):
        return m[0]
    y = _ALLOWED.sub("请请", y)
    if spans and (k := y.rfind("还是")) >= max(b for _, b in spans):      # 「别带了吧还是带」：还没选
        return y[k:]
    if m := _SHOULD.search(y):
        return m[0]
    if lost := _said(rest(y, words, base, whole, chars, [(a, min(b, len(y))) for a, b in spans])):
        end = y.find(lost) + len(lost)
        return lost + "".join(y[a:b] for a, b in spans if a == end) if len(lost) > 1 else x      # 「不用推迟」，不只说「不用」
    return f"{x}?" if asks and not polite else None


def _around(cs: list[Clause], about: list[Clause], done: list[Clause], line: str, action: str) -> str | None:
    """说缘由的那几小句里有没有假设、没定、别人说的、收回的、要留着的。"""
    first, lines, acted, its = done[0], {c.n for c in done}, {c.a for c in done}, {c.a for c in about}
    for i, c in enumerate(cs):
        if c.a in acted:
            continue
        x, near = c.text, c.n in lines
        bare = re.sub("[吗么呢?]", "", x)
        if m := re.search(_JOKE, x):
            return m[0]
        if near and i + 1 < len(cs) and cs[i + 1].a in acted and _SAYS.search(x) and not _MINE.search(x):
            return x
        if c.a not in its:
            continue
        if near and (m := re.search(f"{_MIGHT}|{_UNSETTLED}", x)):
            return m[0]
        if (m := KEEP[action].search(x)) and not _OTHER.match(x):
            return m[0]
        if c.a > first.a and (m := _BACK.match(x)):
            return m[0]
        if near and (c.asks or re.search("[吗么]$", x)) and not _TAG.fullmatch(bare + x[len(bare):]) and (_WONDER.search(x) or mentions(x, line) or len(bare) < 3):
            return x + "?"
        if near and _WONDER.search(x) and not _TAG.fullmatch(x):
            return x
    return None


# ───────────── 要提醒的 ─────────────

_ME = ("提醒(?:一下|下|我一下|我)?|叫(?:醒|一下|一声)?我(?:一声|一下)?|喊(?:醒|一下|一声)?我(?:一声|一下)?|通知(?:一下)?我(?:一声|一下)?|告诉我(?:一声|一下)|"
       "跟我说(?:一声|一下)|(?:说|吱|喊|叫|吭)一?声|(?:别|不要)让我(?:再)?忘(?:记|了)?|闹钟|闹铃|remindme|remind|wakeme(?:up)?|callme|tellme|letmeknow")
REMIND = re.compile(_ME + "|催我")
_TURNED = re.compile(f"(?:别|不要|不用|不必|不需要|没必要|用不着|甭|无需|不许|不准|勿|先不|没让你|没叫你|没要你|don't|donot|no需)(?:再|要|都|来|给我|你|总|老|每次|必){{0,3}}(?:{_ME}|叫|喊)")
_FORGOT = re.compile("(?:别|不要|千万别|可别)(?:让我)?(?:再)?忘(?:记|了)?")
_LEAD = re.compile(_any(_FILL, "到时候?|到点|到那时|再|还|可以|能|先|准时|准点|定|定个|设|设个|设置|建|建个|加|加个|来|来个|弄个|整个|开个|叫你|让你|要你|想让你|"
                        "以后|从此|今后|开始|起|每次|等下|等会|等会儿|待会|待会儿|一会儿|回头|晚点|分别|稍微|大概|大约|左右|差不多|之|是|大家|早点|提早|提前|canyou|couldyou|would|can|you|at|on|by|to|around|in|for|and|also|"
                        "the|me|a|an|then|用手机|手机|语音|在|到|所以|今天|能不能|可不可以|能否|可否|可以不可以|定时|另|务必|重复|循环|只要|只|就行|就好"))
# 说时间的字和「提醒我」中间的一件事：「明天三点开会提醒我带电脑」
_EVENT = re.compile("(?!.{0,12}(?:[说讲问谁吗么不没别勿]|以前|有人|应该|可能|也许|大概|要是|如果|是不是|要不要))"
                    "(?:我|我们|咱们|你|他|她|家里)?(?:要|得|有|会|去|来|在)?(?:上课|下课|上班|下班|上学|放学|出门|出发|吃饭|到家|回家|回来|起床|睡觉|看牙|看病|开门|关门|开始|结束|"
                    "[去来接送见赶坐陪看交做打取买寄办吃喝开][^,]{1,8}|有[^,]{1,8}|"
                    ".{0,8}(?:会议?|课|飞机|火车|高铁|动车|航班|车|票|约|电影|手术|集合|聚餐|比赛|面试|考试|体检|培训|讲座|直播|活动|典礼|婚礼|生日|饭局))的?")
WHO = re.compile("(?:我们?|咱们?|你们?|您|他们?|她们?|我?(?:妈妈?|爸爸?|老婆|老公|媳妇|孩子|儿子|女儿|宝宝|爷爷|奶奶|外公|外婆|姥姥|姥爷|哥哥?|姐姐?|弟弟?|妹妹?)|老板|领导|同事|客户|老师|"
                 "医生|大夫|护士|房东|朋友|同学|室友|邻居|师傅|快递员?|客人|家里|公司|学校|医院|店里|大家|人家|[小老阿][\u4e00-\u9fff]|[\u4e00-\u9fff]{1,2}(?:总|哥|姐|老师|医生|经理|师傅|先生|女士|阿姨|叔叔?))")
# 「阿姨会叫我吃饭」「室友每天早上叫我」：叫他的是别人
_THEY = re.compile("(?!我们?(?!妈|爸|老|媳|孩|儿|女|宝|爷|奶|外|姥|哥|姐|弟|妹)|咱|你|您)" + WHO.pattern + "(?:也|都|就|还|总|老|每次|到时候?|自己|自动|准时)*(?:会|要|得|来|再|又)?$")
_WITH = re.compile("(?:给|跟|和|到|去|在|带|用|从)[^,不没别的]{1,10}")                      # 「发邮件给导师」：事的后半截
_ASKING = re.compile("好还是|还是.{1,8}好|的(?:那|这)?[个位]?(?:人|是|都是)|(?:你|先)(?:先|就)?(?:别|不用|不要)(?:先)?(?:弄|管|设|建|定|加|急)|[吗么]|谁|什么|怎么|哪|几点|多少|为什么|是不是|有没有|会不会|要不要|对不对|没有?$|了没")
_DOING = re.compile("[问查看听想确找学选挑定]|讨论|商量|决定")
_USED = re.compile("以前|过去|从前|原来|本来|之前(?!提醒)|那时候|小时候")
_FREED = re.compile("提醒(?:就|也|都|这个|那个|什么的)*(?:免|算|省|取消|停)[了吧]")
_STOPPED = re.compile("(?<!的)(?:别|不要|不用|不必)(?:急着|着急)?(?:设|建|加|定|弄|管)|(?:现在|后来|今后|以后)?(?:都|已经|就)?不(?:用|要|需要|必)(?:了|再?提醒|再?叫)|^(?:还是)?算了$|取消了?吧?$|停了")


class Doubt(str):
    """不是干脆的吩咐：为什么不动（没说清时间的原因是平常的 str）。"""

    @property
    def to_you(self) -> str:
        """说给他听的写法（引他的话不动）。"""
        return re.sub("他(?=说的像是|是不是要提醒$)", "你", self)


def order(text: str, what: str, base: date, times: list[str], others: list[str] = ()) -> str | None:
    """他是不是在干脆地要你到时候提醒他这一件（_wanted）。是：None；不是、说不准：为什么（Doubt）。"""
    lost = _wanted(text, what, base, times, others)
    if lost is None:
        return None
    if phrase.ODD.search(lost) or phrase.TIMES.fullmatch(lost):      # 「考试那天」「周5」「三次」：口气没问题，是不知道说的哪天、几点
        return f"没听懂「{lost}」"
    return Doubt("他说的像是不用提醒" if _TURNED.search(lost) or _FREED.search(lost) else f"「{lost}」这几个字没弄明白，不能确定他是不是要提醒")


def _wanted(text: str, what: str, base: date, times: list[str], others: list[str]) -> str | None:
    """要是干脆的：None；不是、说不准：哪几个字没弄明白。times：摘出的说时间的几个字；others：同一段话里
    别的几件。话里没有「提醒我」这类字的（口述备忘里听出来的、答上一轮问的）：只看有没有假设、说不用了的。"""
    t, cs = clauses(text)
    what, others = phrase.norm(what), [phrase.norm(o) for o in others]
    marks = {w.said for s in times if s for w in phrase.words(phrase.norm(s), base) if w.kind in "CPLDSNVHM"}
    at = [c for c in cs if any(m in c.text for m in marks)]
    # 几个字都在的那几小句在前：「3点提醒我开会，3点半……」
    most = max((sum(m in c.text for m in marks) for c in at), default=0)
    home = [c for c in at if sum(m in c.text for m in marks) == most]
    homes, lines = {c.a for c in home}, {c.n for c in home} or {c.n for c in cs}
    here = [c for c in cs if c.n in lines]
    named = {c.a: phrase.commons(c.text, what) for c in here}

    def verbs(c: Clause) -> list[re.Match]:
        return [m for m in REMIND.finditer(c.text) if not any(a <= m.start() and m.end() <= b and b - a > len(m[0]) for a, b in named[c.a])]
    said = [c for c in here if verbs(c)]
    mine = [c for c in said if not any(mentions(c.text, o) and not mentions(c.text, what) for o in others)] or said
    for c in mine:                                             # 「明天早上别叫我，后天早上8点叫我」：说着别的日子的不算
        if c.a not in homes and any(w.kind in "DSNHVPC" for w in phrase.words(c.text, base)):
            continue
        if m := _TURNED.search(_FORGOT.sub(lambda f: "记" * len(f[0]), c.text)) or _FREED.search(c.text):
            return m[0]
    if not said:
        for c in home or cs:
            if m := _STOPPED.search(c.text) or re.search(f"^(?:不用|不要|算了|别)|{_MIGHT}", c.text):
                return m[0]
        return None
    first = next((c for c in mine if c.a in homes), None) or next((c for c in mine if home and c.a > home[0].a), None) or mine[-1]
    if lost := _asks(first, verbs(first)[0], what, others, base):
        return lost
    for i, c in enumerate(here):
        if c is first or any(mentions(c.text, o) for o in others) and not mentions(c.text, what):
            continue
        x = c.text
        if x.startswith(("你", "您")) and rest(_FORGOT.sub("请", x), _LEAD, base, (what, *others)) and not verbs(c):
            return x                                          # 冲着秘书说的，要听得懂：「你记错了吧」「你看着办」
        if m := re.search(_JOKE, x) or re.search(_MIGHT, x) or _WAITS.fullmatch(x) or c.a > first.a and re.match("或者|或是|要么|要不(?!要)", x):
            return m[0]
        if c.end in (":", "：") and here[i + 1:i + 2] == [first] and not _NOTE.fullmatch(x):
            return x                                          # 「帮我翻译：明天9点提醒我开会」：后面是引的
        if i + 1 < len(here) and here[i + 1] is first and _SAYS.search(x) and not _MINE.search(x):
            return x
        if c.a > first.a and re.match("(?:这|那|你|我)?(?:有没有|是不是|会不会|行不行|对不对)", x) and not _TAG.fullmatch(x):
            return x
        if c.a > first.a and (m := not _dated(x, base) and _STOPPED.search(x) or re.match(f"(?:不过|但是?)?(?:时间|几点|还|我){{0,3}}(?:{_UNSETTLED})", x) or _BACK.match(x)):
            return m[0]
    after = [c for c in cs if c.n == first.n + 1]
    if after and (m := re.match(f"{_JOKE}|(?:还是)?算了|不用了|不用提醒|别提醒|取消吧", after[0].text)):
        return m[0]
    return None


def _dated(x: str, base: date) -> bool:
    """这一小句里自己说着哪天：「下周五之后就不用了」说的是到哪天为止，由 phrase.missed 去看。"""
    return any(w.kind in "DSNHVL" for w in phrase.words(x, base))


def _asks(c: Clause, verb: re.Match, what: str, others: list[str], base: date) -> str | None:
    """「提醒我」所在的那一小句：前面的字（时间以前的、时间和「提醒我」中间的）、要做的事说完以后的字都要认得，后面的不能是在问。"""
    x, tag = c.text, _TAG.search(c.text)[0]
    lead, tail = x[:verb.start()], x[verb.end():len(x) - len(tag)]
    polite = bool(tag) or bool(re.search(f"{_ASK}|能|可以|方便|canyou|couldyou", lead))
    lead = _FORGOT.sub(lambda f: "请" * len(f[0]), lead)
    if m := _USED.match(re.sub("^(?:你|我|他|她)", "", lead)) or re.search(f"{_UNSETTLED}|{_MIGHT}", tail):
        return m[0]
    if not verb[0].endswith("我") and (m := WHO.match(tail)) and m[0] not in what and not m[0].startswith(("我", "咱")):
        return f"{verb[0]}{m[0]}"                            # 「明天4点提醒小李见客户」：要提醒的是别人
    if polite and tail[-1:] in ("吗", "么") and not _DOING.search(tail):
        tail = tail[:-1]
    pieces = _blank(re.sub("到点|到时候?|到那时候?", " ", lead), base).split()
    for r in pieces:
        if rest(r, _LEAD, base, (what, *others)) and not _EVENT.fullmatch(r) and not WHO.fullmatch(r):
            return r if len(r) > 1 else x
    if they := next((r for r in pieces if _THEY.match(r)), None):
        return they
    left = tail                                              # 要做的事里的字不看；「提醒我问问房东暖气什么时候修」是要去问的
    for a, b in phrase.commons(tail, what):
        left = left[:a] + " " * (b - a) + left[b:]
    if (m := _ASKING.search(left)) and not _DOING.search(tail[:m.start() + 1]) and not _ASKING.search(what):
        return x + ("?" if c.asks else "")
    if c.asks and not polite and not _ASKING.search(what) and not _DOING.search(tail):
        return x + "?"
    known = phrase.commons(tail, what)                              # 「提醒我吃药的那个人」「叫我抢票的事你先别弄」：事说完了还有话
    # 后半句里没有摘出的那件事（「周五要交表，明晚8点提醒我填」）：只看有没有说不
    after = tail[known[-1][1]:] if known else tail if re.search("[不别没]|提醒", tail) else ""
    if tail.startswith("的") or not _DOING.search(tail[:3]) and not _WITH.fullmatch(after) and (lost := rest(after, _LEAD, base, (what, *others))):
        return x if tail.startswith("的") else _said(lost) if len(_said(lost)) > 1 else x
    return None


def _blank(x: str, base: date) -> str:
    """说时间的词换成空格。"""
    out = list(x)
    for w in phrase.words(x, base):
        if w.kind not in "?-":
            out[w.a:w.b] = " " * (w.b - w.a)
    return "".join(out)
