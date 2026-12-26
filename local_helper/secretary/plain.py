"""他这句话是不是干脆的吩咐：建提醒（asked.py）、改提醒（correct.py）都先过这一处（docs/秘书后台.md「主动」「它怎么学」）。

规矩：认得出是干脆的吩咐才动手，别的都不动、问他一句，说出是哪几个字没弄明白。不去列举反着说、问着说有哪些写法，反过来：
动手的那一小句（「看牙那个取消吧」「明天三点提醒我开会」）里，去掉动手的字、说的是哪一条、说时间的字、有没有都一样的字（把、帮我、吧），
一个字都不许剩。「不需要取消」剩「不需要」，「他说要取消」剩「他说」，「可能要取消」剩「可能」：都不动。
  · 客气的问法是吩咐：「能不能提醒我」「帮我取消好吗」。「可以取消吗」「取消了吗」不是。
  · 说缘由的小句（「那天我不在家」）随他怎么说，只看几样：假设（要是、的话）、还没定、刚说「他说」就接上的、说完又收回的
    （「算了」「我自己记吧」）、说这一条要留着的；取消、改时间以后「不过还没跟诊所说」；要提醒以后说那件事不办了、办过了、有人去办、
    那边关门了，或者带着程序算不出来的例外（「下雨就算了」）。这几样认不出来的写法会放过去：他说的缘由千奇百怪，不能一有就问。
  · 因为不去了、不开了才取消的（「看牙不去了，提醒取消吧」）：「不」说的是那件事，是吩咐。
说完吩咐接着又说的话没有边，词表认不全：另让读这句话的模型自己说他接着又说了什么（摘提醒、认改动的回答里的 after，值是固定的几个）。
只有「没有」放行，别的都不动、问他（heard）。它只收紧，不放行：词表这一关和它都过了才动手。
说时间的字有没有着落在 phrase.py（missed）、retime.py（stray）里查，这里只认口气。
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import date

from . import phrase

_LETTER = re.compile("[a-zA-Z'’]")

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
    那几个字都在也算（「明天的药晚点吃」）；去掉以后只剩一个字的（「还书」「叫车」），整个写在他话里也算。宁可多认一次。"""
    said, mine, whole = core(text), core(line), phrase.norm(line)
    return len(whole) > 1 and whole in phrase.norm(text) or bool(pairs(said) & pairs(mine)) or len("".join(mine)) in (2, 3) and set("".join(mine)) <= set("".join(said))


def codes(x: str) -> set[str]:
    """一句里带数字的几串（「B2」「5B」「2580」），单个的数不算。"""
    return {w for w in re.findall("[a-z0-9]{2,}", phrase.flat(x).lower()) if re.search("[0-9]", w)}


def _bits(x: str) -> set[str]:
    """一句里的两个字两个字、英文词、一串一串的数。"""
    return pairs(core(x)) | set(re.findall(r"\d{2,}", phrase.flat(x)))


def added(new: str, said: str) -> bool:
    """本机模型写出来的一句（new）里，有没有他没说（said）的字。没有：它没从别处拿什么来。"""
    return bool(_bits(new) - _bits(said))


def near(a: str, b: str) -> bool:
    """两句沾不沾边：有一样的实词、一样的「B2」这样的号，或者就是一样的几个字。"""
    return mentions(a, b) or mentions(b, a) or bool(codes(a) & codes(b)) or phrase.norm(a) == phrase.norm(b)


def lent(new: str, said: str, other: str) -> bool:
    """本机模型写出来的一句（new）里，有没有他没说（said）、别的一条（other）里有的字：两个字连着一样、一个一样的英文词、一串一样的数。
    给它看着别的几条，它会把那里的字补进来（他说「那件事下周给信」，它写「青栎公司下周给信」）：有就也出自那一条（consent.py「出处」），宁可多算。"""
    return bool((_bits(new) - _bits(said)) & _bits(other))


_TOO = re.compile("也(?!许)|一样|同样|(?<![a-z])(?:too|same|so (?:do|am|is|does)|neither)(?![a-z])", re.I)
_SMALL = {"a", "an", "the", "is", "are", "am", "was", "s", "my", "i", "me", "in", "at", "on", "to", "of", "and", "it", "he", "she", "her", "his", "they", "their"}


def _marks(x: str) -> set[str]:
    """一句里去掉虚字以后的一个一个的字、英文词、数。"""
    return {*"".join(r for r in core(x) if not r.isascii()), *re.findall("[a-z]+", x.lower()), *re.findall("[0-9]+", phrase.flat(x))} - _SMALL


def borrowed(new: str, said: str, other: str) -> bool:
    """本机模型写出来的一句（new）里，有没有他这一句没说（said）、他前面说的一句（other）里有的字：一个字也算，宁可多算。"""
    return bool((_marks(new) - _marks(said)) & _marks(other))


def inside(new: str, other: str) -> bool:
    """一句（new）的实词、数、英文词，是不是全在另一句（other）里。"""
    return bool(mine := _marks(new)) and mine <= _marks(other)


def copied(new: str, said: str, others: list[str]) -> bool:
    """本机模型写出来的一句（new）是不是从他前面说的（others）抄来的：字、词、数全在前面哪一句里，他这一句（said）里一个都没有。「我也是」说的就是前面那件，不算抄；
    换了说法的（他说「I'm vegetarian」，它写「吃素」）也不算。"""
    return not _TOO.search(said) and not _marks(new) & _marks(said) and any(inside(new, x) for x in others)


# ───────────── 共用的字 ─────────────

def _any(*words: str) -> str:
    """几组用 | 隔开的词，长的在前。"""
    return "|".join(sorted("|".join(words).split("|"), key=len, reverse=True))


NO = "不别没莫勿甭非未无休"                                  # 事的名字里有这几个字，也不当成说过了
_ASK = "能不能|可不可以|可以不可以|能否|可否"
_FILL = _any("你|您|我|咱|把|将|帮我|帮忙|帮|给我|替我|给|麻烦|劳驾|辛苦|拜托|请|谢谢|谢了|多谢|那|那么|那就|就|直接|赶紧|赶快|马上|立刻|都|也|全|全部|"
             "一起|还是|干脆|想|想要|要|需要|得|一下|了|啦|吧|呀|啊|哦|噢|哈|嗯|呗|嘛|嘞|哎|唉|喂|嗨|好|好的|好了|行|行了|ok|okay|hi|hey|please|pls|"
             "这个|那个|这条|那条|这件|那件|这|那|它|个|条|件|事|事情|事儿|时间|的|地|得|之|对了|还有|顺便|然后|接着|所以|不过|但是|但|因为|由于|"
             "既然|其实|反正|嗯嗯|小助手|秘书|亲爱的|干活|记得|一定|务必|千万|不好意思|抱歉|对不起|打扰了?|打扰一下|劳烦")
_CHANGE = _any(_FILL, "另外(?![那这]?[一两二三几]?[条个件])|提醒|跟进|闹钟|日程|安排|通知|刚|刚才|刚刚|上面|前面|之前|说的|建的|定的|设的|记的|加的|叫你|让你|这边|那边|里面|里头|里|掉|"
               "所有|这次|那次|这回|那回|下次|那一次|这一次|下一次|当天|现在|先|暂时|临时|要不(?!要)|是|去|来|在|这事|那事|整条|整个|彻底|永久|永远|统统|"
               "剩下的?几[条个件]|其余的?几[条个件]|剩余的?几[条个件]|余下的?几[条个件]|剩下的?|其余的?|剩余的?|余下的?|那些|the|my|about|for|reminder|anymore|原来(?=[的那定约说])|本来(?=[的那定约说])|又(?=[得要])")
LEFT = re.compile("剩下|其余|剩余|余下")                    # 「剩下的都删了」：上面列过、说过的几条里还没动的（correct.reckon）
_POLITE = re.compile(f"(?:{_ASK}|能|可以|方便|可否)")
_TAG = re.compile("(?:好吗|行吗|可以吗|好么|行么|可以么|好不好|行不行|可不可以|成吗|好嘛|好不|行不|ok吗)?$")
_ALLOWED = re.compile("可以(?=(?:删|去|撤|关|停|取消|不用)[^吗么?]{0,6}[了吧]$)")                # 「这条可以删了」：是叫删
_HELP = re.compile("帮|给我|替我|麻烦|请|劳驾|拜托|把|please")
_MIGHT = "如果|(?<![主需重只])要是|假如|假设|倘若|万一|除非|一旦|(?<!可以)(?<!方便)(?<!行)(?<!能)(?<!麻烦)(?<!有空)(?<!没事)(?<!不忙)的话"
_UNSETTLED = ("没(?:有)?(?:想好|定(?!时)|决定|确定|说好|商量好)|不(?:确定|一定)|说不[准定]|拿不准|看情况|考虑|犹豫|纠结|再(?:说|议|定|看看|想想)|"
              "等.{0,8}(?:通知|确认|回复|消息)")
# 前面说的不算：「忽略我刚说的」「别管我刚说的」
_VOID = "忽略(?:我|掉?$|上[一面]|前面|刚|以上|[这那][条句个])|别(?:理|管|听)我(?:刚|说|前|上|之前)"
_JOKE = _VOID + "|当我没说|随便说|说着玩|可惜|开玩笑|逗你|骗你|闹着玩|瞎说|随口|(?:你|你就)?别(?:理|管|听)(?:他|她|它|我)|不是(?:我|跟你|对你)说|" \
        "(?:[这那](?:些?话|句话?)?|话)(?:都|就)?是(?!我(?:自己)?[说讲])[^,]{1,8}[说讲发写]的$|^(?:都|这|那)?(?:都|就)?是?[^,我记发写问听抄]{1,6}的原话$"      # 前面的话是别人说的
_WAITS = re.compile(f"等(?!会|下|一下|我一下).{{1,12}}(?:了|完|好|到|后|再说)|(?:{_UNSETTLED})[吧啊呢了哦]*")       # 「等合同签了」「看情况吧」
_SAYS = re.compile("(?:说|讲|问|告诉我|建议|要求|(?<![别不要用])(?:让我|叫我)|希望|觉得|以为|提到|回复|通知)(?:我)?$")
_MINE = re.compile("(?:我|就)(?:是|想|再|就)?(?:说|讲|问|觉得|希望)$")
_NOTE = re.compile("(?:帮我|给我|你|请|麻烦)*(?:再|先|就)?(?:记(?:一下|下来?|着|个|一条|住)|备忘录?|待办|任务|提醒(?:我|事项)?|建个提醒|设个提醒|安排|事情?|时间|秘书|小助手)?")
# 「我妈让我」「诊所想」「老板通知」「被诊所」：别人说的、让的、想的，或者没说是谁
_THEIRS = re.compile("(?<!我)(?<!我[不没也就又还都是想])(?:说|讲|让|叫|喊|想|建议|要求|希望|劝|催|通知|告诉|觉得|打算|安排|打电话|来电|发消息|发短信|发微信|回复|联系|同意|答应|被)")
_BACK = re.compile("(?:这个|这事|这件事|那|就|还是|要不(?!要)|不过|但是?|先){0,3}(?:(?:(?:不用|不要|不必|别)[了啦吧啊呢]{0,3}){1,3}$|(?:(?:没事|不)[了啦]){1,3}[吧啊呢]{0,2}$|不$|(?:算[了啦]){1,3}(?![一下算账钱命])|等等|等一下|等会儿?$)|"
                   "(?:这个|这事|这件事|那|就|还是){0,2}(?:先[放搁缓别不]|还是[别不]|别了|不对|说错|不不)")
_HM = re.compile("^[哦噢喔呃嗯诶欸哎唉啊额哈嘿哟呀哇嗨啦唷]+")                 # 「哦不用」「哎还是别了」：话头上的语气词
_SELF = re.compile("[^,怕]{0,6}?我(?:还是|就)?自己(?:会|能|可以)?(?:来|设|定|建|加|弄|搞|想着|盯|看着|掐|记|行)(?!不|错|性|忘|混|岔)|"
                   "我(?:自己)?(?:会|能|可以|都)?记(?:得住?|着|住)[的了吧呢啦啊]{0,3}$")                    # 「还是我自己记吧」；「我自己记不住」不是
_LATER = re.compile("(?:还是|要不|那|就|这个|这事|不过|但是?|先){0,3}(?:改天|下次|下回|回头|以后|过[两几]天|过阵子|晚点|到时候?|等会儿?|待会儿?|之后|过后|有空|有时间)"
                    "(?:再?(?:说|议|定|看|弄|设|讲)|也行)?[吧啊呢了哦]{0,3}$")                              # 「改天再说吧」「下次吧」
_TURN = "不过|但是|但|可是|可|然而|就是|只是"
_OTHER = re.compile(f"(?:{_TURN})?(?:别的|其他|其它|其余|剩下|另外|以后|平时|后面|时间|内容|地点|另一)")   # 「明天的改到九点，别的不用改」：反着说的是别的几条
_WONDER = re.compile("合适|来得及|会不会|要不要|是不是|该不该|行不行|对不对|怎么样$|如何$|可以吗$|可以么$")


def _back(x: str, action: str = "") -> bool:
    """说完又收回的一小句：「哦不用」「这个先放放」「我自己来」「改天再说吧」。取消以后说「我自己记得住」的是缘由，不是收回。"""
    x = _HM.sub("", x)
    return any(p.match(x) for p in ((_BACK,) if action == "cancel" else (_BACK, _SELF, _LATER)))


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


def _without(x: str, spans: list[tuple[int, int]]) -> str:
    """spans 里的字换成空格。"""
    out = list(x)
    for a, b in spans:
        out[a:b] = " " * (b - a)
    return "".join(out)


def his(why: str, *texts: str) -> str:
    """why 里引他的英文，照他写的（texts：他的原话）：认字用的那一份没有空格、全是小写（phrase.norm）。只引到半个词的，引整个词。"""
    raw = [unicodedata.normalize("NFKC", t) for t in texts]

    def written(m: re.Match) -> str:
        if not re.search("[a-z]", m[0]):
            return m[0]
        like = re.compile(r"\s*".join(map(re.escape, m[0])), re.I)
        t, k = next(((t, k) for t in raw if (k := like.search(t))), (None, None))
        if k is None:
            return m[0]
        a, b = k.span()
        while a and _LETTER.match(t[a - 1]) and _LETTER.match(t[a]):
            a -= 1
        while b < len(t) and _LETTER.match(t[b]) and _LETTER.match(t[b - 1]):
            b += 1
        return " " * (a > 0 and t[a - 1].isspace()) + t[a:b] + " " * t[b:b + 1].isspace()
    said = re.sub("「([^「」]*)」", lambda q: f"「{re.sub('[!-~’]+', written, q[1]).strip()}」", why)
    return Doubt(said) if isinstance(why, Doubt) else said


def _said(x: str) -> str:
    """剩下的几截里头一截：说给他听的。"""
    return x.split()[0] if x.split() else x


# ───────────── 改以前的：取消、改时间、改内容、撤销记下的 ─────────────

_DO = "去开做吃打买学练看办搞弄搬约见交取寄还上下跑走赶接送拿订修洗喝倒"
_NOT_REMIND = ("(?:noneed|don['’]?tneed|youdon['’]?tneed)toremindme|don['’]?tremindme|(?:不用|不要|别|不必|不需要|没必要|用不着|甭|无需|不)(?:再(?:每次|每天|天天|每周|每月|总|老)?|来|给我|我|都|继续|麻烦){0,3}(?:提醒|[叫喊]醒?(?![^,我你它他她醒了啦])|通知|问|跟进|惦记|管(?!它)|催|响|盯|记着|留着|留(?=[了吧,]|$))"
               "(?:我|它|这个|这事|这件事|了|啦|也行|也可以|也成|就行|就好){0,3}")
ACT = {
    "cancel": f"取消|删[掉除]?|撤[掉销]?|去掉|关[掉了闭]|停[掉了]?|跳过|作废|免了|算[了啦]|划掉|拿掉|清掉|{_NOT_REMIND}|(?:不用|不要|不需要|不必)[了啦]|"
              f"(?<![约赶排挂])不(?:再|想|用|要|能|打算)?[{_DO}](?P<thing>[^,了]{{0,5}})了|[{_DO}]不[了成]了?",
    "retime": "改(?:过去(?!的)|[成到为在])?|换[成到]?|推(?:迟|后|延)?[到在成]?|挪[到在]?|移[到在]?|延(?:后|迟|期)?[到在]?|调[到整成]?|提[前早]?[到在]?|往[前后][推挪移延]?[到在]?|"
              "拖到|放[到在]|定[到在成]?|约[到在]|顺延|变[成到]|缓|早|晚|再(?:提醒|叫|喊|说|来|问|响)|叫我",
    "reword": "改[成为问]?|换[成个]?|[再还]?加[上个一]?句?|带上|写[上进明]去?|[写说]成|叫[做成]|名字叫|去掉|删掉|不用|不要|别|补[上充]|添[上加]|备注|注明|而不是|而是|就行|就好|当面",
    "undo": "不是(?:这个|那个)?意思|(?:别|不用|不要|不必)(?:再)?记(?:着|住|这个|这条|下来|了)?|记[错反]了?|不对|撤[销回掉]?|删[掉除]?|去掉|取消|忘[掉了]|不算|作废|说错|"
            "搞错|弄错|没(?:这么)?说过|不是这样",
}
ACT = {k: re.compile(v) for k, v in ACT.items()}
# 小句里有这几个字，说的就是在动这一条（改时间的单个「早、晚」不算，「我起得早」也有）
STRONG = {"cancel": ACT["cancel"], "undo": ACT["undo"], "retime": re.compile("改|换[成到]|推[迟后延到]|挪|延[后迟期]|提[前早]|往[前后][推挪移延]"),
          "reword": re.compile("改|换|[再还]加|加[上一]|去掉|删掉|写[上进]")}
KEEP = {"cancel": re.compile("(?<!不用)(?<!不要)(?<!不必)(?<!需要)(?<!别)(?<![用要必别]再)留着|保留|(?:别|不要|不用|先不|不)(?:动|删|取消|撤|停)|照[旧常]|还要(?:提醒|的?$)|继续提醒|还是(?:得|要|会|想|应该)?去(?:吧|看看|看?$|一趟|[的了])"),
        "retime": re.compile("(?:别|不要|不用|先不|不)(?:动|改|变|挪|推)|照[旧常]|保持"), "undo": re.compile("留着|保留|(?:别|不要|不用|不)(?:动|删|撤|取消)")}
# 说改的字：新内容、原来的内容里的不算。「明天去看牙」「带医保卡去看牙」没有这样的字，是在说那件事，没叫你改
_REWRITES = re.compile("改|换|[写说]成|写[上进明]|叫[做成]|名字叫|应该是|内容|[再还]?加|[补添][上充加]|备注|注明|去掉|删掉|不用|不要|别|而是|不是[^。!?]{1,20}?是")
KEEP["reword"] = re.compile(KEEP["retime"].pattern + "|(?:别|不要|不用|先不|不)也?(?:换|加|写)|[要用]不[要用]")
# 「不过还没跟诊所说」「就是不知道老板同不同意」「只是怕小王来不了」：转折以后说的是还没谈妥。「就是怕忘」不是
_OPEN = re.compile(f"(?:(?:{_TURN}){{1,2}}[\u4e00-\u9fff]{{0,4}}?(?:还没|没(?:有)?(?:人|谁|跟|和|问|定|约|谈|说|确认|通知|告诉|商量|收到|想好|决定)|不(?:太|大)?(?:知道|晓得|清楚|确定|一定|敢|同意|答应|愿意|肯|赞成)|"
                   f"(?:怕|担心)(?!.{{0,4}}忘)|{_UNSETTLED}|(?:得|要|需要|先|再)(?:先|再)?(?:问|等|找|跟|和)|(?:可能|也许|估计).{{0,4}}(?:改|变|取消|推|换))|[就只]怕(?!.{{0,4}}忘))")
_PAST = re.compile("过(?![去来期])")                             # 「取消过一次了」：说的是以前的事
# 「帮我看看能不能取消」「麻烦问一下能改到周三吗」：是去打听，不是吩咐
_LOOK = re.compile("(?:帮我?|帮忙|请|麻烦|劳驾|替我|给我)[你您再先去来我]{0,3}(?:看看|问问|查查|[看问查瞧][一两]?[下眼]|确认|打听|核实|核对|了解)(?:一下|下|清楚)?")
_GONE = re.compile(f"不(?:再|想|能|用|打算)?[{_DO}]|[{_DO}]不[了成]")   # 「那天我去不了」「我不去了」
# 「平常的不变」「以后还是老样子」「别的照旧」「其他不动」：整小句说的只是别的都照原来的。usual：说的是这一条平常的那几次
UNCHANGED = re.compile(f"(?:{_TURN})?(?:(?P<usual>平[常时]|以后|往后|今后)|别的|其[他它余]|剩下)(?:的|那?几[次条个]|每[次天周月]|提醒|事情?|时间|时候)*(?:都|也|就|还是|还|仍然?|依旧|按|照|跟|和|以前)*"
                        f"(?:{KEEP['retime'].pattern}|老样子|原样|原来|一样)(?:不[变动改]|那样|的|了|吧|啦|啊|哈|就[行好])*")
_JUST = "(?<!不)(?<!不是)[就只仅](?:是|有)?(?:改|动|挪|推|换|放)?[这那]一?[次回]"          # 「就这一次」「只改这一次」
_USUAL = re.compile(f"(?:{_TURN})?平[常时]的")
_WORDS = re.compile(_CHANGE)
_EVERY = re.compile(_any(_CHANGE, "以后|往后(?![推挪移延])|今后|从此|每次|每回|开始|起|固定"))
_REWORD = re.compile(_any(_CHANGE, "一句|一条|内容|应该是|问|问问|提一下|顺便|时候|的时候"))
# 光一个「算了」「取消吧」「不要了」没说不要的是什么：别的小句里说着这一条的，去掉它的名字、说时间的字、语气词（_MILD），剩下的整个是下面几样（_dropped）
# 才是连这一条也不要了，别的（「看牙必须去」「看牙不用提前了」「看牙三点也行」）都不动、问他。「得、必须、只能、还是、总、反正、也行、照、先」不在这几张单子里
_MILD = re.compile(_any("了|啦|吧|呀|啊|哦|噢|哈|嗯|呗|嘛|嘞|哎|唉|喂|嗨|呢|的|我|咱|我们|咱们|你|您|那|那个|这个|那一?条|这一?条|那件|这件|[这那][两二三四五六七八九十0-9]{1,2}条|这|它|事|事情|事儿|提醒|跟进|闹钟|因为|由于|所以|既然|其实|"
                        "实在|真的?|确实|已经|现在|最近|这次|那次|这回|那回|那一?天|当天|刚|刚刚|刚才|谢谢|麻烦你|请|秘书|小助手|不好意思|抱歉|也|i'm|im|i|the|it's|its|it|is|that|anymore|now|please|sorry"))
_ONLY_IT = re.compile("那个|这个|[那这]一?[条件]|[这那][两二三四五六七八九十0-9]{1,2}条|[这那的事呢吧啊呀嘛哎唉嗯]|事情|事儿|提醒|跟进|闹钟")          # 「看牙那条，算了」：只说了是哪一条
_ITS = {"会": "开", "课": "上", "班": "上", "电话": "打", "药": "吃", "费": "交", "租": "交", "快递": "取拿"}     # 「例会不开了」「药不用吃了」
_SHIFT = "改|换|挪|推(?!荐|销)|提[前早]|延[后迟期长]|调[整到成]"
_NOT_NEED = "(?:不用|不要|别|不必|不需要|没必要|用不着|甭|无需)"
_VERY = "(?:实在太|真的?太|太|好|真|很|特别|非常|挺|有点儿?)"
_BODY = "(?:我(?:老公|老婆|妈妈?|爸爸?|室友|同事|朋友|哥哥?|姐姐?|弟弟?|妹妹?|儿子|女儿|男朋友|女朋友|对象|家人|家里人)|老公|老婆|室友|同事|别人|有人|他们?|她们?|家里人|小[\u4e00-\u9fff])"
# 缘由：哪一次都说得通的；只说得了这一次的（重复的提醒说这个，是只这一次不要，还是以后都不要，不知道）
_CAUSE = re.compile(f"{_VERY}(?:贵|麻烦|累|折腾)|(?:路|诊所|医院)?{_VERY}远|没有?钱|钱不够|付不起|不划算|不值得?|没意思|没兴趣|没用|不[疼痛](?=了)|怕[疼痛]|好了|改期了|换(?:诊所|医院|医生|地方|别家)了|"
                    "(?:诊所|医院|店里?|那边|他们)?(?:关门|倒闭|停业)了?|停药?了|取消了|黄了|tooexpensive|can'?taffordit")
_ONLY_NOW = re.compile(f"没有?(?:空|时间)去?|抽不出时间|抽不开身|走不开|来不及|赶不上|赶不过去|不在家?|在外地|在国外|要?出差|要?加班|要?上班|忙不过来|{_VERY}忙|下大?[雨雪]|天气不好|(?:公司|单位|学校|家里)?(?:临时|突然)?有(?:别的|点|急|其[他它])?(?:事|安排)|"
                       "(?:公司|单位|学校)有活动|有约了|(?:孩子|{_BODY})?生?病了|感冒了?|发烧了?|不舒服|起不来|家里还?有了?|(?:都)?约满了|没号了|没约[上到]|约不[上到]|"
                       "(?:诊所|医院|店里?|那边|他们)?(?:放假|休息|不开门|不营业)|(?:医生|大夫|老师)(?:请假|不在|病了|休息|出差)|toobusy|busy|notime(?:for)?")
_SHOULD = re.compile("应该(?!是)|估计|可能|也许|大概|恐怕|好像|差点|打算|准备|差不多(?=可以|该|能|要|得|行|就)")


# 「那两条」「三个提醒」「俩」「那一条」：说的是几条。「前两条」不认：他看到的先后和给模型的不一定一样；「另外两条」不认：
# 要先弄清除掉的是哪几条；「剩下两条」认，是哪几条有 correct.reckon
_MANY = re.compile("(?:(?<=剩下|其余|剩余|余下)那?|(?<![外余他下别])[这那]|(?<![前后头首末外余他下别剩上面中这那]))(?:(?P<n>[两二三四五六七八九十0-9]{1,2}|(?<=[这那])一)(?:条|件|个(?!小时|钟|半|月|星期|礼拜|周|多|点|人|工作日))|俩个?)(?:提醒|跟进|事情?)?")


def _counts(x: str, names: tuple[str, ...]) -> list[tuple[int, int, int | None]]:
    """这一小句里说了几条的：起止，几条。names（它的、别的几条的内容，改成的内容）里的不算（「买两条鱼」）。"""
    held = [s for n in names for s in phrase.commons(x, n)]
    return [(*m.span(), phrase.number(m["n"]) if m["n"] else 2) for m in _MANY.finditer(x) if not any(a < m.end() and m.start() < b for a, b in held)]


def named(text: str, line: str, action: str, base: date) -> bool:
    """他说到了这一条的内容：两个字连着一样（mentions，说时间的字不算：「改到十点」没说到「十点开会」）；只说了里头一个字的，那个字要单独
    成词，在动手的那一小句里，或者起头（「药那条改到九点」「会不开了，取消」；「我会记得」不是说「开会」）。"""
    t, cs = clauses(text)
    if mentions(_without(t, [(w.a, w.b) for w in phrase.words(t, base) if w.kind in phrase.TIME]), line):
        return True
    mine = set("".join(core(line)))
    return any(set(w) <= mine and (ACT[action].search(c.text) or re.match(f"(?:把|将|那个?|这个?)?{re.escape(w)}", c.text))
               for c in cs for w in rest(ACT[action].sub(" ", c.text), _EVERY, base).split())


def hinted(text: str, action: str, base: date) -> bool:
    """问了他是哪一条，动手的、指着它的那一小句里，除了这些字还说了别的（「早的那条」「家里的那个取消」）：是在说哪一条。「刚才那条取消」「就那条吧」没有。"""
    cs = clauses(text)[1]
    return any(rest(ACT[action].sub(" ", c.text), _WORDS, base) for c in cs if len(cs) == 1 or ACT[action].search(c.text) or _ENTRY.search(c.text))


def everything(text: str, action: str, when: str | None, names: list[str]) -> bool:
    """动手的那一小句里说了「都、全部、所有」：说的不止一条。「都八点半了」是已经。"""
    held, new = [phrase.norm(n) for n in names], phrase.norm(when or "")
    return any((STRONG[action].search(c.text) or new and new in c.text) and any(
        not any(a <= m.start() < b for n in held for a, b in phrase.commons(c.text, n)) for m in re.finditer("都(?![0-9一二两三四五六七八九十])|(?<![完安])全|所有|统统|通通|一律", c.text))
        for c in clauses(text)[1])


def counted(text: str, action: str, names: list[str], base: date) -> list[tuple[str, int | None]]:
    """他说了是几条的（「那两条都取消」）：他说的那几个字，几条。别的小句里说的是别的东西的（「家里还有两条鱼」）、说的是另一种改法的，不算。
    一小句里数了好多遍的，不是在说几条：当成没说清（None）。"""
    out = []
    for c in clauses(text)[1]:
        many = _counts(c.text, tuple(map(phrase.norm, names)))
        if len(many) > 5:
            out.append((c.text[many[0][0]:many[0][1]], None))
            continue
        for a, b, n in many:
            x = c.text[:a] + " " + c.text[b:]
            its = STRONG[action].search(x) or not any(p.search(x) for k, p in STRONG.items() if k != action) and (
                re.search("^[这那].{1,2}条|提醒|跟进", c.text[a:b]) or not re.sub("[一总]共|加起来", "", _WORDS.sub("", x)).strip() or ACT[action].search(x) and not rest(ACT[action].sub(" ", x), _EVERY, base).strip())
            if its:
                out.append((c.text[a:b], n))
    return out


def _about(cs: list[Clause], line: str, others: list[str], base: date, when: str = "", elsewhen: list[str] = ()) -> list[Clause]:
    """说这一条的那几小句：提到它的，和没提到哪条、跟在它后面的。提到别的几条的、「另外」「对了」起头又没提到它的不算；没提到它，用原来的钟点、别的一条里的
    一个字指着、改到的是别的一条的时间（elsewhen）的，也是说那一条的（「十点的会改到十一点，六点的快递改到七点」；「一个改到九点，一个改到十一点」没指着）。说「剩下的」：没说到它时才是说它。"""
    theirs = {c for o in others for c in "".join(core(o))}

    def to(x: str, *at: str) -> bool:
        got = [m.start() for s in at if s for m in [re.search(f"(?:{_SHIFT})[^,0-9一二两三四五六七八九十]{{0,2}}{re.escape(s)}$", x)] if m]
        return any(theirs & {*x[:a]} or any(w.kind in phrase.TIME for w in phrase.words(x[:a], base)) for a in got)
    out, last, named = [], True, any(mentions(c.text, line) for c in cs)
    for c in cs:
        last = True if mentions(c.text, line) else not named if LEFT.search(c.text) else False if any(mentions(c.text, o) for o in others) else True if to(c.text, when) else False if to(
            c.text, *elsewhen) or re.match("另外|对了|还有(?!就)|顺便|再帮我", c.text) else last
        if last:
            out.append(c)
    return out or cs


def change(text: str, line: str, action: str, base: date, when: str | None = None, what: str | None = None, reason: str | None = None,
           others: list[str] = (), repeated: bool = False, also: list[str] = (), follows: bool = False, elsewhen: list[str] = ()) -> str | None:
    """他是不是在干脆地吩咐改这一条（line：它的内容）。是：None；不是、说不准：他的哪几个字没弄明白。
    when：改到什么时候的那几个字；what：改成什么；reason：模型摘的原因，动手的那一小句里他自己的缘由照它认（「看牙太贵了取消吧」），
    别人说的、让的、想的不算（「我妈让我把看牙取消」）；others：给模型看过的别的几条的内容；
    elsewhen：同一句话里别的几条改到什么时候；repeated：这一条是重复的；follows：是到点来问他的跟进；also：这一条同时还要改的另一处摘出来的字（「换成买豆浆，放到周五」）。"""
    t, cs = clauses(text)
    if but := next((c.text for c in cs if re.search(_VOID, c.text) or _spared(c.text, base, phrase.norm(when or "") if action == "retime" else "")), None):
        return but
    line, others, act = phrase.norm(line), [phrase.norm(o) for o in others], ACT[action]
    about, news = _about(cs, line, others, base, phrase.norm(when or ""), [phrase.norm(s) for s in elsewhen]), phrase.norm(what or "")
    at = {w.said for w in phrase.words(phrase.norm(when), base) if w.kind in phrase.TIME} if when else set()
    cause = phrase.norm(reason or "")
    # 「取消看牙这事先不急」：模型把收回的话当成原因摘进来了
    if len(rest(cause, _WORDS, base)) < 2 or re.search(f"{_MIGHT}|{_UNSETTLED}|{_JOKE}", cause) or any(
            _back(x, action) or _back(x.removeprefix(line), action) for x in re.split("[,。;!?\n]", cause)):
        cause = ""
    single, words = "".join(c for c in line if c not in NO), _REWORD if action == "reword" else _EVERY if repeated else _WORDS
    # 新时间的几个字都在的那一小句才是在改（「明天有客人，看牙改到明天晚上」的头一句不是）
    most = max((sum(s in c.text for s in at) for c in about), default=0)
    done: list[Clause] = []
    past = ""                                                # 说以前改过、取消过的那一小句
    turned = any(any(not _PAST.match(c.text, m.end()) for m in STRONG[action].finditer(c.text)) or re.search("换个?(?:时间|日子)|不是", c.text) for c in about)
    for c in about:
        x = c.text
        name = phrase.commons(x, line)
        # 「不去超市了」：中间说的是什么，另外要认得（「不去可惜了」不是）
        hits = [s for m in act.finditer(x) if not any(a <= m.start() and m.end() <= b for a, b in name)
                for s in ([(m.start(), m.start("thing")), (m.end("thing"), m.end())] if m.groupdict().get("thing") else [m.span()])]
        strong = any(not any(a <= m.start() and m.end() <= b for a, b in name) for m in STRONG[action].finditer(x))
        if strong and was(x, action):
            past = past or x
            continue
        # 「看牙不用打电话了」「看牙不用问我了」：不用的是别的。它是到点来问他的那种（follows），「不用问我了」就是不要它了
        if action == "cancel" and any("问" in m[0] and not follows and "问" not in line or (thing := m["thing"]) and not phrase.commons(thing, line)
                                      and rest(thing, words, base, (line,), single) for m in act.finditer(x)):
            return x
        if action == "retime":
            strong = strong or most > 0 and sum(s in x for s in at) == most
        elif action == "reword":
            strong = strong or any(x[a:b] not in line for a, b in phrase.commons(x, news)) or bool(re.search(f"(?:不用|不要|别)(?:再)?[{re.escape(single) or '~'}]", x))
        # 「开会早点结束，11点还有事」；光说一个时间的（「还是八点半吧」）是在改
        if action == "retime" and not (hits or name or turned) and rest(re.sub("还有|了", "有", x), words, base):
            continue
        if not strong or _OTHER.match(x) and any(d is not c for d in about) and KEEP[action].search(x):
            continue
        if len(about) > 1 and re.fullmatch(_JUST + "(?:而已|吧|啊|的|哈)*", x):          # 「放到下午三点，只改这一次」
            continue
        if done and gone(x, action):                          # 「看牙取消吧，医生说不用看了」：前面说过取消了，这是缘由
            continue
        # 「这两天不用提醒」：是吩咐，哪几天没说清由 retime.stray 去问。「看牙那天我去不了」：就是它自己的那天
        known = [(a, b) for a, b, _ in _counts(x, (line, *others, news))] + ([] if action in ("undo", "reword") else [*(m.span() for m in phrase.FEW.finditer(x)), *phrase.own_day(x, 0, len(x), name, not repeated, not repeated and gone(x, action))])
        # 「看牙周五三点行吗」：问合不合适，没叫你改（「晚上」的「晚」不是叫你往后挪）
        if action == "retime" and not turned and _TAG.search(x)[0] and all(
                any(w.kind in phrase.TIME and w.a <= a and b <= w.b for w in phrase.words(x, base)) for a, b in hits):
            return x + "?"
        # 连动手的字一起摘进去的（「诊所改到周五了」）、别人的意思，抵不掉
        own = "" if _THEIRS.search(cause) or any(a <= h[0] and h[1] <= b for a, b in phrase.commons(x, cause) for h in hits) else cause
        if lost := _order(x, c.asks, hits + known, words, base, (line, *others, *map(phrase.norm, also), own) + ((news,) if news else ()),
                          single + (news if action == "reword" else ""), KEEP["reword"] if action == "reword" else None, (line, news)):
            if x in cause:                                # 整句都是缘由（「医生说可以停药了」）：吩咐在另一小句
                continue
            return lost
        done.append(c)
    if not done or past and not turned:
        return past or phrase.norm(text)[:40]
    if action == "reword":
        held = [s for n in (line, news) for s in phrase.commons(t, n)]
        if not any(c.a <= m.start() < c.b and not any(a <= m.start() and m.end() <= b for a, b in held) for m in _REWRITES.finditer(t) for c in about):
            return done[0].text
    if action in ("cancel", "undo") and not any(_names(c.text, line, act) for c in done) and (
            lost := next((c.text for c in about if c not in done and not affirms(c.text) and not _dropped(c.text, line, action, base, repeated)), None)):          # 「对，取消吧」：「对」是答应一声，不是一件事
        return Doubt(f"不知道是「{_topic(lost, line)}」，还是这一条不要了")
    if lost := _around(cs, about, done, line, action, action != "retime" or turned, base):
        return lost
    if action in ("retime", "reword"):                        # 「取快递改到八点，我老公已经取了」：不知道还要不要
        return next((c.text for c in about if c.a > done[0].a and c not in done and (_done(c.text, line, base, repeated) or repeated and _unless(c.text, line, base, True))), None)
    return None


def _names(x: str, line: str, act: re.Pattern) -> bool:
    """动手的这一小句说没说不要的是什么：说了它的名字、「提醒」「那条」，或者说的就是不用提醒、不去了、你记错了。「算了」「取消吧」「这事算了」没说。"""
    return bool(phrase.commons(x, line) or re.search(f"提醒|跟进|闹钟|[这那]一?条|不是(?:这个|那个)?意思|[说记搞弄][错反]|没(?:这么)?说过|不是这样|{_NOT_REMIND}", x) or any(m.groupdict().get("thing") is not None or _GONE.match(m[0]) for m in act.finditer(x)))


def _topic(x: str, line: str) -> str:
    """去掉打头的是哪一条（「看牙那条，」）：「看牙不用提前了」说的是「不用提前了」。"""
    a = next((b for a, b in phrase.commons(x, line) if a == 0), 0)
    return re.sub("^[那这]一?条", "", x[a:]) or x if a and x[a:a + 1] != "的" else x


def _dropped(x: str, line: str, action: str, base: date, repeated: bool) -> bool:
    """光说了「算了」「取消吧」，说着这一条的这一小句是不是也在说不要它了：不用提醒、不去、不办、办完了、去不成了，或者是写明了的缘由（_CAUSE）；一个字
    都不许剩。只说了是哪一条的（「看牙，算了」「28 号的看牙，算了」）也算；名字后面跟着时间的（「看牙三点」）说不准。"""
    named = phrase.commons(x, line)
    times = [w for w in phrase.words(x, base) if w.kind in "DSNMPCLVHQ"]
    if repeated and times or any(w.kind == "C" for w in times):
        return False
    does = f"[去来办弄搞做{''.join(c for c in line if c in _DO)}{''.join(v for k, v in _ITS.items() if k in line)}]"
    ways = [_CAUSE, re.compile(
        f"(?:{_NOT_NEED}|不)再?(?:来|给我)?(?:提醒|[叫喊]醒?|催|通知)我?|{_NOT_NEED}再?(?:记着|留着?)|不留(?=了)|{_NOT_NEED}(?=了|$)|(?:{_NOT_NEED}|不|不想|不打算|不准备|不愿意?|懒得|不能|没法|没办法)再?我?(?:{does}{{1,2}}|#+)|{does}不[了成]|没{does}成|"
        "(?:no ?needto|don'?tneedto|don'?t)remindme(?:about|of|to)?|(?:no ?needto|don'?tneedto|don'?twantto|can'?t|cannot)go(?:to)?|notgoing(?:to)?|don'?tneed(?:it)?|can'?tmakeit(?:to)?")] if action == "cancel" else [
        re.compile("不是|不再|没有|不|没|错了|不对|[说记搞弄]错|[改变]了|搬走|搬家")]
    if action == "cancel" and not repeated:
        ways += [_ONLY_NOW, re.compile(f"(?!看好|去好|来){does}[完过掉好]?了|(?:搞定|解决|处理完?)了|{_BODY}(?:已经|都)?(?:[替帮代给]我)?{does}{{1,2}}[完过掉好走]?了")]
    y, i, told, only = _without(x, [(w.a, w.b) for w in times]), 0, False, True
    for a, b in named:
        y = y[:a] + "#" * (b - a) + y[b:]
    noun = {c for c in line if c not in _DO and c not in NO}
    while i < len(y):
        if y[i] in " #":
            i += 1
            continue
        long = max((m.end() for p in ways if (m := p.match(y, i))), default=0)
        if y.startswith("好了", i) and "#" in y[:i] and only and not told:      # 「看牙好了」：是「那就看牙吧」，还是牙好了，说不准
            return False
        m = _MILD.match(y, i)
        if long < (m.end() if m else i + 1):
            if not m and y[i] not in noun:                    # 「看牙牙不疼了」
                return False
            only = only and bool(_ONLY_IT.match(y, i))
            i = m.end() if m else i + 1
        else:
            i, told = long, True
    return told or not named or only and not any(w.a > named[0][0] for w in times)


def _spared(x: str, base: date, new: str) -> bool:
    """这一小句说了除掉什么：「看牙以外的都取消」「除了那两条都取消」「周一以外的都取消」，说的正好不是它。new：改时间的，摘出来的时间；
    除掉的几个字在里面的（重复的改成「每天九点，周末除外」）由 phrase 去接。"""
    return any(m[0] not in new for m in re.finditer("除[了去开]|[以之除]外|除(?!夕)[^,]{1,8}外", x))


def unchanged(text: str) -> str | None:
    """他还说了别的都照原来的（UNCHANGED）：说的是这一条平常的那几次，是 "usual"；说的是别的，是 "others"。没说：None。"""
    said = [m for c in clauses(text)[1] if not c.asks and (m := UNCHANGED.fullmatch(c.text))]
    return next(("usual" for m in said if m["usual"]), "others" if said else None)


def changing(text: str) -> str:
    """去掉说别的都照原来的那几小句（UNCHANGED）：「以后还是老样子」的「以后」不是新时间里的字。"""
    return "".join(x for x in (text[slice(*k)] for k in clauses_at(text)) if not UNCHANGED.fullmatch(phrase.norm(x).strip(",.;!。")))


def just_once(text: str, flagged: bool) -> bool:
    """他说了这处改动只是这一次的：「就这一次」，平常的不变；只说了「这次」的，模型也这么看（flagged）才算。"""
    return unchanged(text) == "usual" or bool(re.search(_JUST + "|[这那]一?[次回]" * flagged, phrase.norm(text)))


def was(x: str, action: str) -> bool:
    """这一小句说的是以前改过、取消过（「看牙取消过一次了」）。"""
    return any(_PAST.match(x, m.end()) for m in ACT[action].finditer(x))


def gone(x: str, action: str) -> bool:
    """这一小句说的是不去了、去不了（「那天我去不了」），没有别的动手的字。"""
    return action == "cancel" and bool(_GONE.search(x)) and not re.search(f"取消|删|撤|去掉|关掉|停|跳过|作废|免了|算[了啦]|划掉|拿掉|清掉|提醒|不[用要](?![{_DO}])", x)


def _order(x: str, asks: bool, spans: list, words: re.Pattern, base: date, whole: tuple[str, ...], chars: str, no: re.Pattern | None,
           named: tuple[str, ...]) -> str | None:
    """动手的这一小句是不是干脆的：剩下的字；问着说的整句。named：它的内容、改成的内容，里面的字不算他的口气。"""
    y, polite, bare = x, False, _without(x, [s for n in named for s in phrase.commons(x, n)] + spans)
    if tag := _TAG.search(x)[0]:
        y, polite = x[:-len(tag)], True
    if _HELP.search(y) and (m := _POLITE.search(y)):
        y, polite = y[:m.start()] + "请" * (m.end() - m.start()) + re.sub("[吗么]$", "请", y[m.end():]), True
    if no and (m := no.search(y)):
        return m[0]
    y = _ALLOWED.sub("请请", y)
    if spans and (k := y.rfind("还是")) >= max(b for _, b in spans):      # 「别带了吧还是带」：还没选
        return y[k:]
    if m := _SHOULD.search(bare):
        return m[0]
    if lost := _said(rest(y, words, base, whole, chars, [(a, min(b, len(y))) for a, b in spans])):
        end = y.find(lost) + len(lost)
        return lost + "".join(y[a:b] for a, b in spans if a == end) if len(lost) > 1 else x      # 「不用推迟」，不只说「不用」
    # 字都认得、可是整句是假设、没定、去打听：「看牙要是取消了就好了」「帮我看看看牙能不能取消」
    return x if _LOOK.search(bare) or re.search(f"{_MIGHT}|{_UNSETTLED}", bare) else f"{x}?" if asks and not polite else None


def _around(cs: list[Clause], about: list[Clause], done: list[Clause], line: str, action: str, told: bool, base: date) -> str | None:
    """说缘由的那几小句里有没有假设、没定、别人说的、收回的、要留着的。told：话里有动手的字（没有的：「看牙周五三点，行吗」是在问）。"""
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
        if c.a not in its or not c.asks and UNCHANGED.fullmatch(x):
            continue
        if (m := _USUAL.match(x)) and rest(x[m.end():], _EVERY, base, (line,)):          # 「平常的也看着办」：平常的要不要也改，没说清
            return x
        if near and (m := re.search(f"{_MIGHT}|{_UNSETTLED}", x)):
            return m[0]
        if near and c.a < first.a and _LOOK.fullmatch(x) and re.search(f"{_ASK}|能|可以|[吗么]$", first.text):
            return x                                          # 「帮我看看，能不能把看牙取消」
        if (m := KEEP[action].search(x)) and not _OTHER.match(x):
            return m[0]
        if action == "cancel" and c.a > first.a and "还是" in x and mentions(x, line):      # 「看牙取消吧，还是去看牙」
            return x
        if c.a > first.a and _back(x, action):
            return x
        if c.a > first.a and _OPEN.match((cs[i - 1].text if re.fullmatch(_TURN, cs[i - 1].text) else "") + x):
            return x
        if near and not told and (c.asks or _TAG.search(x)[0]):
            return x + "?"
        if near and (c.asks or re.search("[吗么]$", x)) and not _TAG.fullmatch(bare + x[len(bare):]) and (_WONDER.search(x) or mentions(x, line) or len(bare) < 3):
            return x + "?"
        if near and _WONDER.search(x) and not _TAG.fullmatch(x):
            return x
    return None


# ───────────── 要提醒的 ─────────────

_ME = ("提醒(?:一下|下|我一下|我)?|叫(?:醒|一下|一声)?我(?:一声|一下)?|喊(?:醒|一下|一声)?我(?:一声|一下)?|通知(?:一下)?我(?:一声|一下)?|告诉我(?:一声|一下)|"
       "跟我说(?:一声|一下)|(?:说|吱|喊|叫|吭)一?声|(?:别|不要)让我(?:再)?忘(?:记|了)?|闹钟|闹铃|remindme|remind|wakeme(?:up)?|callme|tellme|letmeknow")
REMIND = re.compile(_ME + "|催我")
_TURNED = re.compile(f"(?:别|不要|不用|不必|不需要|没必要|用不着|甭|无需|不许|不准|勿|先不|没让你|没叫你|没要你|don't|donot|no需)(?:再|要|都|来|给我|你|总|老|每次|必){{0,3}}(?:{_ME}|叫|喊)|"
                     "(?:[提叫喊]?不(?:提醒|叫|喊|通知)|[要用]不[要用]提醒)我?[也都]?(?:行|可以|没事|没关系|无所谓|成|罢了|算[了啦])|可(?:提醒)?可不(?:提醒)?")
_FORGOT = re.compile("(?:别|不要|千万别|可别)(?:让我)?(?:再)?忘(?:记|了)?")
_LEAD = re.compile("[设定建加弄订搞][上好]?(?:[0-9]{1,2}个|[一二两三四五六七八九十几好]{1,2}个|[俩仨])|" + _any(_FILL, "另外|到时候?|到点|到那时|再|还|可以|能|先|准时|准点|定|定个|设|设个|设置|建|建个|加|加个|来|来个|弄个|整个|开个|叫你|让你|要你|想让你|"
                        "设一个|定一个|建一个|加一个|来一个|以后|从此|今后|开始|起|每次|等下|等会|等会儿|待会|待会儿|一会儿|回头|晚点|分别|稍微|大概|大约|左右|差不多|之|是|大家|早点|提早|提前|并且|以及|同时|随后|之后|最后(?![一两几0-9])|canyou|couldyou|would|can|you|at|on|by|to|around|in|for|and|also|"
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
# 「手机会明天早上7点提醒我」「我的闹钟每天6点叫我」：是别的东西在提醒他（说时间的字换成一个空格再看）
_THING = "手机|闹钟|闹铃|手表|手环|日历|日程表?|系统|电脑|平板|音箱|软件|程序|应用|app"
_ELSE = re.compile(f"(?:{_THING})(?:上|里)?(?:的[^ ,]{{1,4}})? ?(?:自己|自动|到时候?|准时|每次|一直|也|还|又|早就){{0,3}} ?(?:会|就(?!定|设|调|行|好|用|可以)|已经|都|总|老)|"
                   f"(?<!把)我的?(?:{_THING}) ?(?:提醒|叫|喊)|你 ?[也都就还]?会|我记得(?!提醒|叫|喊)")
# 「我设了闹钟明天7点叫我」「你提醒过我了」：说的是做过的事。「帮我把闹钟设了」是吩咐
_SET = re.compile(f"(?:[设建加定弄调存][好置上下]?[了过](?!吧)|开了?[一两几]?个?(?:{_THING}|提醒))")
_TOLD = re.compile("(?:提醒|叫|喊|通知|催|说)过(?![来去])")
_SETUP = re.compile(f"(?:我|手机|已经|刚刚?|昨天|之前|上次|自己|都|也){{0,4}}{_SET.pattern}(?:[一两几三]?个)?(?:{_THING}|提醒|日程)[了啦]?")
_USED = re.compile("以前|过去|从前|原来|本来|之前(?!提醒)|那时候|小时候")
_FREED = re.compile("提醒(?:就|也|都|这个|那个|什么的)*(?:免|算|省|取消|停)[了吧]")
_STOPPED = re.compile("(?<!的)(?:别|不要|不用|不必)(?:急着|着急)?(?:设|建|加|定|弄|管)|(?:现在|后来|今后|以后)?(?:都|已经|就)?不(?:用|要|需要|必)(?:了|再?提醒|再?叫)|^(?:还是)?(?:算[了啦]){1,3}$|取消了?吧?$|(?:^|提醒|闹钟|这个|那个|就|都)停了")


NOTHING = "没有"                                                   # after：没再说什么，说的是缘由、别的事
# after 的别的几个值，为什么不动。建提醒的（asked.py、memos.py）、改提醒的（correct.py）
AGAIN = {"收回": "说完又像是不用提醒了", "不办了": "说完又像是这件事不办了、已经办了，或者有别人去办", "没定": "说完又像是这件事还没定",
         "说不准": "说完又说了一句，没看懂是不是还要提醒"}
AGAIN_CHANGE = {"收回": "说完又像是收回了", "没定": "说完又像是还没定", "说不准": "说完又说了一句，没看懂是不是还要改，或者是不是他自己的意思"}


class Doubt(str):
    """不是干脆的吩咐：为什么不动（没说清时间的原因是平常的 str）。"""

    @property
    def to_you(self) -> str:
        """说给他听的写法（引他的话不动）。"""
        return re.sub("他(?=说的像是|是不是要提醒$)", "你", self)


def heard(after: str) -> Doubt | None:
    """要提醒的一件，模型说他接着又说了什么：没有放行的，为什么。"""
    return None if after == NOTHING else Doubt(AGAIN[after])


def order(text: str, what: str, base: date, times: list[str], others: list[str] = (), elsewhen: list[str] = ()) -> str | None:
    """他是不是在干脆地要你到时候提醒他这一件（_wanted）。是：None；不是、说不准：为什么（Doubt）。"""
    lost = _wanted(text, what, base, times, others, elsewhen)
    if lost is None:
        return None
    if phrase.ODD.search(lost) or phrase.TIMES.fullmatch(lost) or lost in ("经常", "时常", "常常", "时不时", "偶尔", "定期"):      # 「考试那天」「周5」「三次」：口气没问题，是不知道说的哪天、几点
        return f"没听懂「{lost}」"
    return Doubt("他说的像是不用提醒" if _TURNED.search(lost) or _FREED.search(lost) else f"「{lost}」这几个字没弄明白，不能确定他是不是要提醒")


def anew(text: str, line: str, base: date, others: list[str] = (), repeated: bool = False) -> bool:
    """他是另要一次提醒（「下周二提醒我练吉他」），不是在改记着的这一条（line）：说着这件事的那一整句里自己在叫人提醒，说着哪天、几点，口气干脆（order），哪一小句都没有
    说改、说不要的字（STRONG、还是、不是、换）。说别的几条（others）的小句不看；「提前半小时提醒我」说的是早多久叫，不算改。记着的是重复的（repeated），又说每天的、说再提醒一次的，还是在说它。"""
    line, others, (_, cs) = phrase.norm(line), [phrase.norm(o) for o in others], clauses(text)
    lines = {c.n for c in cs if mentions(c.text, line)}
    here = [c for c in cs if mentions(c.text, line) or not any(mentions(c.text, o) for o in others)]
    times, asks = [], False
    for c in here:
        names, ws = phrase.commons(c.text, line), phrase.words(c.text, base)
        early = {w.a for w in ws if w.kind == "L" and re.search("提[前早]$", c.text[:w.a])}
        if any(not any(a <= m.start() and m.end() <= b for a, b in names) and m.end() not in early
               for m in re.finditer(f"{STRONG['retime'].pattern}|{STRONG['cancel'].pattern}|还是|不是|换", c.text)):
            return False
        if c.n in lines:
            if repeated and (any(w.kind in "VH" for w in ws) or re.search("再(?:提醒|叫|喊)", c.text)):
                return False
            times += [w.said for w in ws if w.kind in "DSNHVPCL" and w.a not in early]
            asks = asks or any(not re.search("[的条个]$", c.text[:m.start()]) for m in REMIND.finditer(c.text))
    return asks and bool(times) and order(text, line, base, times, others) is None


def _wanted(text: str, what: str, base: date, times: list[str], others: list[str], elsewhen: list[str]) -> str | None:
    """要是干脆的：None；不是、说不准：哪几个字没弄明白。times：摘出的说时间的几个字；others：同一段话里
    别的几件，elsewhen：它们说时间的那几个字：说着它们的那几小句由它们自己去看。话里没有「提醒我」这类字的（口述备忘里听出来的、答上一轮问的）：只看有没有假设、说不用了的。"""
    t, cs = clauses(text)
    what, others = phrase.norm(what), [phrase.norm(o) for o in others]
    marks = {w.said for s in times if s for w in phrase.words(phrase.norm(s), base) if w.kind in "CPLDSNVHM"}
    repeated = any(w.kind in "VH" for s in times if s for w in phrase.words(phrase.norm(s), base))
    at = [c for c in cs if any(m in c.text for m in marks)]
    # 几个字都在的那几小句在前：「3点提醒我开会，3点半……」
    most = max((sum(m in c.text for m in marks) for c in at), default=0)
    home = [c for c in at if sum(m in c.text for m in marks) == most]
    homes, lines = {c.a for c in home}, {c.n for c in home} or {c.n for c in cs}
    here = [c for c in cs if c.n in lines]
    named = {c.a: phrase.commons(c.text, what) for c in here}

    def verbs(c: Clause) -> list[re.Match]:
        return [m for m in REMIND.finditer(c.text) if not any(a <= m.start() and m.end() <= b and b - a > len(m[0]) for a, b in named[c.a])]
    said, own, elsewhen = [c for c in here if verbs(c)], [phrase.norm(s) for s in times if s], [phrase.norm(s) for s in elsewhen]

    def theirs(c: Clause) -> bool:
        return not mentions(c.text, what) and (any(mentions(c.text, o) for o in others) or any(s in c.text for s in elsewhen) and not any(s in c.text for s in own))
    # 「十一点开会不用提醒」：不要的是那一件
    here = [c for c in here if not ((thing := spared(c.text, base)) and not mentions(c.text, what) and not set(thing) & set(what)
                                    and not any(w.said in marks for w in phrase.words(c.text, base) if w.kind == "C"))]
    said = [c for c in said if c in here]
    mine = [c for c in said if not theirs(c)] or said
    for c in mine:                                             # 「明天早上别叫我，后天早上8点叫我」：说着别的日子的不算
        if c.a not in homes and any(w.kind in "DSNHVPC" for w in phrase.words(c.text, base)):
            continue
        if m := _TURNED.search(_FORGOT.sub(lambda f: "记" * len(f[0]), c.text)) or _FREED.search(c.text):
            return m[0]
    if not said:
        for c in home or cs:
            if m := _STOPPED.search(c.text) or re.search(f"^(?:不用|不要|算[了啦]|别)|{_MIGHT}", c.text):
                return m[0]
        return next((c.text for c in here if home and c.a > home[0].a and c.a not in homes and _undone(c.text, what, base, marks, repeated)), None)
    first = next((c for c in mine if c.a in homes), None) or next((c for c in mine if home and c.a > home[0].a), None) or mine[-1]
    if lost := _asks(first, verbs(first)[0], what, others, base):
        return lost
    for i, c in enumerate(here):
        if c is first or theirs(c):
            continue
        x = c.text
        if x.startswith(("你", "您")) and rest(_FORGOT.sub("请", x), _LEAD, base, (what, *others)) and not verbs(c):
            return x                                          # 冲着秘书说的，要听得懂：「你记错了吧」「你看着办」
        if m := re.search(_JOKE, x) or re.search(_MIGHT, x) or _WAITS.fullmatch(x) or c.a > first.a and re.match("或者|或是|要么|要不(?!要)", x):
            return m[0]
        if c.end in (":", "：") and here[i + 1:i + 2] == [first] and not _NOTE.fullmatch(x):
            return x                                          # 「帮我翻译：明天9点提醒我开会」：后面是引的
        if i + 1 < len(here) and here[i + 1] is first and _SAYS.search(x) and not _MINE.search(x) and not (
                verbs(c) and _asks(c, verbs(c)[0], what, others, base) is None):        # 「提前三小时叫我」是另一件的吩咐
            return x
        if c.a > first.a and re.match("(?:这|那|你|我)?(?:有没有|是不是|会不会|行不行|对不对)", x) and not _TAG.fullmatch(x):
            return x
        if here[i + 1:i + 2] == [first] and _SETUP.fullmatch(x):
            return x
        if c.a > first.a and (_undone(x, what, base, marks, repeated) or re.match(f"(?:不过|但是?)?(?:时间|几点|还|我){{0,3}}(?:{_UNSETTLED})", x)
                              or _off(x, what, base, marks) is None and not _dated(x, base) and _STOPPED.search(x)):
            return x
    after = [c for c in cs if c.n == first.n + 1 and _HM.sub("", c.text)]
    if after and (re.match(f"{_JOKE}|不用提醒|别提醒|取消吧", after[0].text) or _undone(after[0].text, what, base, marks, repeated)):
        return after[0].text
    return None


_KEPT = re.compile(f"(?:{_TURNED.pattern}|我(?:自己)?(?:会|能|都)?记(?:得住?|着|住))(?:我|了|啦|吧|啊|哈|就行|就好)*")


def spared(x: str, base: date) -> str:
    """这一小句说的是另一件事不用提醒：有它自己的钟点、说得出是什么事，后面只有「不用提醒」「我自己记得」（「十一点开会不用提醒」）。返回是什么事；
    不是、说不准的：空的。"""
    if not any(w.kind == "C" for w in phrase.words(x, base)) or not (m := next((m for m in _KEPT.finditer(x) if m.end() == len(x)), None)):
        return ""
    thing = rest(x[:m.start()], _LEAD, base)
    return "" if " " in thing or WHO.match(thing) or re.search("[说讲问让叫怕谁不没别]|以前|的时候", thing) else thing


def refused(text: str, what: str, when: str, base: date) -> bool:
    """他说了这一件（what，when 那个时候）不用提醒，而且说得干脆（spared）：它的钟点就是那一小句里的，话里别处没有。"""
    (t, cs), what = clauses(text), phrase.norm(what)
    at = [w.said for w in phrase.words(when, base) if w.kind == "C"]
    return len(at) == 1 and t.count(at[0]) == 1 and any(at[0] in c.text and thing and (thing in what or what in thing) for c in cs for thing in [spared(c.text, base)])


def _undone(x: str, what: str, base: date, marks: set[str], repeated: bool) -> bool:
    """接在吩咐后面的一小句：又收回了、那件事不办了、办过了、有人去办、去不成、有算不出来的例外。"""
    return _back(x) or bool(_off(x, what, base, marks)) or _needless(x, what, base, marks, repeated) or _unless(x, what, base, repeated)


_OFF = re.compile(f"(?:[^,]{{0,8}}?(?:说|讲|通知|来电话|发消息))?(?:好像|听说|其实|可能|突然|临时){{0,2}}(?P<who>[^,不别没]{{0,6}}?)(?:刚刚?|刚才|突然|临时|现在|又|也|都|就|可能|好像|已经|被|要|应该|估计){{0,3}}"
                  f"(?:不(?:用|再|想|打算|需要|必|准备|能)?(?P<do>[{_DO}办聚考])(?P<it>[^,了]{{0,5}})了|(?P<cant>[{_DO}办聚考])不[了成]了?|(?:取消|改期|延期|推迟|作废|泡汤|黄|吹|停|改天|改时间)了)[吧啊呢哦]{{0,3}}")
_NOGO = re.compile("(?:^|[了我又]|还是|这次|那天)不(?:想|打算|用|准备)?[去走]了[吧啊]?$")          # 「票退了不走了」「我不去了」
_CHASE = re.compile("催|问|查|联系|电话|找|投诉|告诉|通知|说|补|货|请假|退|取消|改签|发")           # 要做的事就是去说一声、去催的
_MEET = re.compile("(?:会议?|课|活动|比赛|考试|面试|饭局|聚餐|聚会|讲座|培训|演出|典礼|婚礼)$")


def _off(x: str, what: str, base: date, marks: set[str]) -> bool | None:
    """这一小句说的是要提醒的那件事本身不办了、改期了（「刚说会不开了」「诊所说看不了了」）：True。说的是别的事不办了（「提醒我告诉小李，会不开了」）、
    别的日子的（「今天的会不开了」）：False。没说什么不办了：None。marks：摘出的说时间的字。"""
    x = _HM.sub("", x)
    if _NOGO.search(x) and not _CHASE.search(what):
        return True
    m = _OFF.fullmatch(x)
    if m is None:
        return None
    if x in what or any(w.kind in "DSNH" and w.said not in marks for w in phrase.words(x, base)):
        return False
    who, it = re.sub("提醒|闹钟|[的我这那个场次事得 ]", "", untimed(m["who"], base)), re.sub("[的这那个边儿里次]", "", m["it"] or "")
    if any(c not in what for c in who + it):
        return False
    do = m["do"] or m["cant"]
    return do is None or do in what or bool(_MEET.search(who)) and do in "开上办聚考去吃"


# 说这话的不是他自己
_ANOTHER = "(?:(?!老[忘是想爱记得不]|我们?(?![妈爸老媳孩儿女宝爷奶外姥哥姐弟妹])|咱|你|您)" + WHO.pattern + "|有人|别人|家里人)"
_WORK = f"{_DO}办聚考换缴付存退报填签"
_DID = re.compile(f"(?P<do>[{_WORK}])[完好掉到回过来去走]{{0,2}}(?P<it>[^,了过不没]{{0,4}})[了过][了啦吧啊呢的]{{0,2}}$")
_ALREADY = re.compile("(?P<who>[^,不没别]{0,6}?)(?:已经|早就|早已)(?![^,]{0,6}(?:[约订定说答准写收催忘等晚迟错欠拖开快不没别]|(?<![拿取买领])到|到(?!了)))[^,]{1,8}[了过][吧啊呢]?$|"
                      "(?P<it>[^,不没别]{0,4}?)(?:办|弄|搞定|处理|解决|完成|做)[完好掉]?[了过][了啦吧啊呢]{0,2}$")
_PAID = re.compile("[扣付缴交结转续][清掉完好上]?(?:费|款|钱)?[了过]")
_WILL = re.compile(f"{_ANOTHER}(?:(?:[^,不没别也陪跟和让叫]{{0,6}}?(?:会|去|来|帮我?|替我|给我|负责){{1,3}})?(?P<do>[{_WORK}])(?P<it>[^,了也]{{0,4}})|"
                   "[^,不没别也陪跟和让叫]{0,6}?(?:办|弄|搞定|处理|代劳|负责|管))[了吧啦的]{0,2}$")
_SENT = re.compile("[送带拿](?:过来|上门|到家|回来|来)[了吧啦]?$")


def _done(x: str, what: str, base: date, repeated: bool) -> bool:
    """这一小句说的是那件事已经办了、有别人去办：「我取过了」「已经办好了」「我老公去取」。「快递到了」「材料弄好了」（要去交的）不是；
    「上个月的交了」「今天的吃过了」说的是另一次，也不是。"""
    x = _HM.sub("", x)

    def left(s: str | None) -> str:
        return "".join(c for c in re.sub(f"{WHO.pattern}|事情|其实|好像|自己|刚[刚才]?|[的我这那个它事都也就]", "", untimed(s or "", base)) if c not in what)

    def done() -> bool:
        if (m := _DID.search(x)) and m["do"] in what and not left(m["it"]) and not re.search("[不没别又再]|上次", x[:m.start()]):
            return True
        if re.search("[交付缴还充续]", what) and _PAID.search(x) and not re.search("[不没别]", x):
            return True
        if m := _ALREADY.match(x):                            # 「车已经修好了」（去取车）是能去了，不是办完了
            who = m["who"] or m["it"] or ""
            return not left(who) and not any(c in what for c in who)
        if (m := _WILL.search(x)) and not left(m["it"]):
            return m["do"] is None or m["do"] in what or m["do"] == "去" and not m["it"]
        return bool(re.search("[取拿买领]", what) and _SENT.search(x) and not re.search("[不没别]", x))
    return done() and not any(w.kind in "DSNHP" and (repeated or x[w.b:w.b + 1] == "的") for w in phrase.words(x, base))


_LATE = "不然|要不|否则|就|怕|别|晚|再|快(?!递|车|餐)|要|会|才|上[次回]|后|老|总|经常"                      # 「晚了就关门了」：说的是为什么要提醒
_SHUT = re.compile(f"(?:(?!{_LATE})(?!家里|冰箱)[^,]){{0,8}}?(?:关门|下班|打烊|歇业|停业|停办|搬走|倒闭|关张|卖完|卖光|售罄|断货|下架|没货|不营业|不上班|不开门?|闭馆|闭店|停诊|停课|没开门?|"
                   "(?:(?:那边|那里|那儿|他们|店|行|医院|诊所|驿站|超市|馆|局|所|厅|站|中心|窗口|柜台|物业|学校)(?:都|也|已经|在)?(?:放假|休息)))[了啦呢啊]{0,2}")
_YET = re.compile(f"(?:(?!{_LATE})[^,我]){{0,8}}?没(?:有)?(?:到货?|来|发货?|批|开始|消息|动静|通知|(?P<do>[^,]{{1,3}})(?:好|完|到|来|上|成|着))[了呢啊吧]{{0,2}}")


def _needless(x: str, what: str, base: date, marks: set[str], repeated: bool) -> bool:
    """说完吩咐又说事情已经办了、有别人去办，或者那边关门了、东西还没到：不知道还要不要。要去催、去问的（「提醒我催快递，还没到」）、
    说着别的时候的（「六点关门」）不算。"""
    x = _HM.sub("", x)
    if x in what:
        return False
    if _done(x, what, base, repeated):
        return True
    m = _YET.fullmatch(x)                                     # 「提醒我抢票，票没抢到」：就是要去抢
    if not (_SHUT.fullmatch(x) and not phrase.commons(x[-3:], what) or m and not any(c in what for c in m["do"] or "")) or _CHASE.search(what):
        return False
    return not any(w.kind in "DSNHPC" and w.said not in marks and w.said not in ("现在", "今天") for w in phrase.words(x, base))


_IF = re.compile(f"(?P<if>[^,]{{1,10}}?)(?:的?时候?|的话)?(?:就|那就|则|也|都)?(?:算[了啦]|免了|除外|例外|不算|跳过|停[掉用]?|不(?:用|要|必|需要)(?:提醒|叫|去|做|了){{0,2}}|别(?:提醒|叫)|不(?P<do>[{_WORK}])(?P<it>[^,了]{{0,4}}))我?[了吧啦]{{0,2}}")
_WEATHER = re.compile("(?:[下有]大?雨|[下有]大?雪|刮风|台风|雾霾|天气|天冷|天热|太热|太冷|降温|高温|[雨雪阴晴]天|[春夏秋冬][天季]|入[春夏秋冬]|雨季|旺季|淡季|出差|生病|感冒|加班)[^,]{0,6}?(?:就|改|换|停|免|才|再|别|不用|不要|不去)")
_ONLY = re.compile("(?:只有?|仅)(?:在|限|是)?(?P<a>[^,]{1,10})|(?P<b>[^,]{1,10})才(?:提醒|叫|喊|响|算|去)")


def _unless(x: str, what: str, base: date, repeated: bool) -> bool:
    """接着说的例外、条件，程序算不出来的：「下雨就算了」「冬天不用」「天气好才提醒」。只说着日子的（「周末除外」）由 phrase 去接。"""
    x = _HM.sub("", x)

    def left(s: str) -> str:
        return rest(re.sub(f"{WHO.pattern}|自己|提醒|过[了完]|到了", " ", s), _LEAD, base)
    if re.search("老[是]?|总是?|又|从来|经常|一直", x):
        return False
    if m := _IF.fullmatch(x):
        if "不能" in m["if"] or "停" in x and len(m["if"]) < 2 or m["do"] and (m["do"] not in "去做" + what or any(c not in what for c in m["it"])):
            return False
        return bool(left(m["if"])) and (repeated or bool(m["do"] or re.search("就|雨|雪|天气", x)) and not re.search("来不及|赶不上|不行|没空", m["if"]))
    return repeated and bool(_WEATHER.search(x) or (m := _ONLY.fullmatch(x)) and left(m["a"] or m["b"]))


def _dated(x: str, base: date) -> bool:
    """这一小句里自己说着哪天：「下周五之后就不用了」说的是到哪天为止，由 phrase.missed 去看。"""
    return any(w.kind in "DSNHVL" for w in phrase.words(x, base))


def _asks(c: Clause, verb: re.Match, what: str, others: list[str], base: date) -> str | None:
    """「提醒我」所在的那一小句：前面的字（时间以前的、时间和「提醒我」中间的）、要做的事说完以后的字都要认得，后面的不能是在问。"""
    x, tag = c.text, _TAG.search(c.text)[0]
    lead, tail = x[:verb.start()], x[verb.end():len(x) - len(tag)]
    bare = _without(x, phrase.commons(x, what))              # 去掉要做的事，剩下的是他的口气
    polite = bool(tag) or bool(re.search(f"{_ASK}|能|可以|方便|canyou|couldyou", lead))
    lead = _FORGOT.sub(lambda f: "请" * len(f[0]), lead)
    if m := _USED.match(re.sub("^(?:你|我|他|她)", "", lead)) or re.search(f"{_UNSETTLED}|{_MIGHT}", tail):
        return m[0]
    if not verb[0].endswith("我") and (m := WHO.match(tail)) and m[0] not in what and not m[0].startswith(("我", "咱")):
        return f"{verb[0]}{m[0]}"                            # 「明天4点提醒小李见客户」：要提醒的是别人
    if polite and tail[-1:] in ("吗", "么") and not _DOING.search(tail):
        tail = tail[:-1]
    pieces = untimed(re.sub("到点|到时候?|到那时候?", " ", lead), base).split()
    for r in pieces:
        if rest(r, _LEAD, base, (what, *others)) and not _EVENT.fullmatch(r) and not WHO.fullmatch(r):
            return r if len(r) > 1 else x
    if they := next((r for r in pieces if _THEY.match(r)), None):
        return they
    # 字都认得、可是整句是假设、没定、去打听、做过的事、别的东西在提醒他
    if (re.search(f"{_MIGHT}|{_UNSETTLED}", bare) or _LOOK.search(bare) or _TOLD.search(bare) or not _HELP.search(bare) and _SET.search(bare)
            or _ELSE.search(re.sub(" +", " ", untimed(bare, base)))):
        return x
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


def untimed(x: str, base: date) -> str:
    """说时间的词换成空格。"""
    out = list(x)
    for w in phrase.words(x, base):
        if w.kind not in "?-":
            out[w.a:w.b] = " " * (w.b - w.a)
    return "".join(out)


# ───────────── 不要了的一句：撤销记下的（correct.py 里记住的事那一半）─────────────

# 说这一条不对、记错了；说不要它了。两样分开：不对，后面多半接着说对的是什么；不要了，后面多半是缘由
_WRONG = re.compile("(?:是?[我你])?(?:说|记|搞|弄|写|打|听|讲)[错反]了?|(?<!对)(?:不对)+(?![劲称付等])|(?<![没说记搞弄写打听讲不])错了|不准确?|不正确|不属实|有误|不算数?(?!了?吗)|不是这样|不是(?:这个|那个|这)?意思|"
                    "我?(?:可|从来|根本)?没(?:有)?(?:这么|这样|那么)?说过?|(?:that'?s|it'?s)?(?:wrong|notright|incorrect)")
_DROP = re.compile("(?:不用|不要|不必|不需要|没必要|用不着|别|甭)再?(?:帮我|给我)?(?:记|留|存|保留|保存)(?:着|住|下来|下|在)?(?!得)了?|(?:不要|不用)(?=[了啦吧]|$)|(?:删除?|撤[销回]?|取消|清除|作废)[掉去]?|(?:划|抹|擦)[掉去]|(?:去|拿|清|忘)掉|"
                   "忘了(?=吧|它|[这那刚])|(?:delete|remove|forget)(?=it|that|this|the|$)")
# 有没有都一样的字：是哪一条、谁记的、口气。「我」「对」「是」不在里面：「是我对花生过敏」「对虾过敏」说的是别的
_ENTRY = re.compile("[你我](?:刚才|刚刚|刚|上面|前面|之前)?(?:说|讲|写|记|存|加)(?:过的|下来的|下的|的)|(?:说|讲|写|记|存|加)(?:过的|下来的|下的|的)|我(?:想要|想|要|让|叫)(?:请?你)?(?=[把将删去忘撤划取])|"
                    "我的(?=[ 这那])|(?:麻烦|请|劳驾)你|你(?:帮我)?(?=[别把将删去忘撤划取不给])|[这那]?[一两二三四五六七八九十俩](?:条|句|个|件)?(?=都|全|[不别删去忘撤划取记]|$)|"
                    + _any("把|将|请|麻烦|劳驾|帮我|帮忙|给我|替我|刚刚|刚才|刚|上面|前面|之前|先前|最后|记忆里|记录里|里面|里头|里|关于|有关|这|那|它|条|句话|句|个|件|行|样|些|记录|记忆|内容|的|都|全都|全部|全|统统|"
                           "也|就|先|还是|直接|赶紧|马上|立刻|干脆|彻底|吧|了|啦|啊|呀|哦|噢|哈|嗯|呗|嘛|嘞|哎呀|哎|唉|喂|诶|呃|额|嘿|好的|好了|好|行了|行|ok|okay|那么|一下|谢谢你|谢谢|谢了|多谢|辛苦了|辛苦|不好意思|"
                           "抱歉|对不起|秘书|小助手|please|pls|the|that|this|one|it|note"))
_THIS = re.compile("[这那刚]|它")
_NEVER = re.compile("算[了啦][吧啊]?")                                                     # 「算了，别记了」；「别记了，算了」是收回
# 说不要它的缘由，没说别的：随口说的、没用、以前的事
_IDLE = re.compile("(?:我|那|这)?(?:就|只|都)?(?:是|只是|就是)?(?:随口(?:一)?说说?的?|说着玩的?|开玩笑的?|瞎说的?|没(?:什么|啥)?用|不重要|没(?:这个)?必要|用不[着上]|(?:以前|过去|从前|老早)的事情?|过时|过期)[了吧啦]{0,2}")
_INSTEAD = re.compile("改[成为]|换成|写成|应该|而是|其实|是|叫|[他她它]")          # 说的是对的是什么
_GOES_ON = re.compile(f"{_INSTEAD.pattern}|我|不是")                                          # 紧跟在「记错了」后面：接着说对的是什么
_LOOSE = re.compile(f"{_MIGHT}|{_UNSETTLED}|{_VOID}")                                          # 还没定、又收回了


def disown(text: str, line: str, others: list[str], base: date, elsewhere: list[str] = ()) -> tuple[str, str]:
    """他是不是说记着的这一条（line）不要了、不对。返回（哪一种，他还说了什么）：
      drop  不要了、不对，别的什么都没说；或者说了不要它，又说了和它不相干的话（「那条删了吧，我搬走了」）：撤销
      fix   不对，又说了对的是什么、是谁（「不对，是对虾过敏」）；说不要它，又说着它的事：不撤，另去记他说的（remember.py）
      ask   认不出：不动，问他
    others：别的几条；elsewhere：这句话里已经当成改别的一条的那几个字。和别处一样，不列举反着说的写法：说不要的那一小句里，去掉说不要的字、
    是哪一条、有没有都一样的字，一个字都不许剩（「那条别删」剩「别」，「是不是记错了」剩「是不是」）。"""
    t, all_ = clauses(text)
    line, others, given = phrase.norm(line), [phrase.norm(o) for o in others], [phrase.norm(x) for x in elsewhere if x]
    if but := next((c.text for c in all_ if re.search(_VOID, c.text) or _spared(c.text, base, "")), None):
        return "ask", but
    cs = [c for c in _about(all_, line, others, base) if mentions(c.text, line) or not REMIND.search(c.text) and not any(g in c.text for g in given)]
    said, dropped, at, more_ = False, False, set(), []

    def left(x: str) -> tuple[str, bool]:
        """这一小句去掉认得的以后剩下的字；里面有没有说着这一条的内容。"""
        mine = [(a, b) for a, b in phrase.commons(x, line) if core(x[a:b])]
        mine += [m.span() for m in re.finditer("[\u4e00-\u9fff](?=的?[这那][条句个])", x) if m[0] in line and core(m[0])]
        y = _without(x, mine)
        for p in (_WRONG, _DROP, _ENTRY):
            y = p.sub(lambda m: " " * len(m[0]), y)
        return re.sub(r"[\W_]+", "", y), bool(mine)
    for c in cs:
        x = _HM.sub("", c.text)
        if not c.asks and _YES.fullmatch(x.strip(_MILDLY)):                          # 「是的，撤销那条」：答应的那一声，不是说对的是什么
            continue
        if any(not _stands(x[:m.start()]) for m in re.finditer("错了", x)):          # 「车停错了」：那件事办错了，不是记错了
            return "ask", x
        tag = _TAG.search(x)[0]
        y = _ALLOWED.sub("请请", x[:len(x) - len(tag)])
        if _HELP.search(y) and (m := _POLITE.search(y)):
            y, tag = y[:m.start()] + "请" * (m.end() - m.start()) + re.sub("[吗么]$", "", y[m.end():]), tag or "好吗"
        more, named = ("", False) if (never := _NEVER.fullmatch(y)) else left(y)
        wrong, drop = _WRONG.search(_without(y, phrase.commons(y, line))), _DROP.search(_without(y, phrase.commons(y, line)))
        if never and dropped:                                                         # 「别记了，算了」
            return "ask", x
        if wrong or drop:
            at.add(c.n)
            if dropped and not drop and not _THIS.search(y) and not named:          # 「那条删掉，不对」：收回了
                return "ask", x
            if more and (m := wrong or drop) and not left(y[:m.end()])[0] and _GOES_ON.match(y[m.end():]):      # 「记错了是小王对花生过敏」
                more_.append((c, y[m.end():]))
            elif more or c.asks and not tag or not drop and re.search("吧$", y):       # 「不对吧」：吃不准
                return "ask", x
            said, dropped = said or bool(wrong), dropped or bool(drop)
        elif more or said and named and not _THIS.search(y):                          # 「过敏那条，」「嗯，谢谢」不是别的；「不对，对花生过敏」是
            more_.append((c, x + "?" * c.asks))
    if not said and not dropped:
        return ("fix" if _INSTEAD.search(t) and not _LOOSE.search(t) and not any(c.asks or re.search("[吗么]$|谁|什么|哪|怎么|是不是|有没有", c.text) for c in cs) else "ask"), t
    # 只说记着的不是这样的、不要它的缘由，不是别的；隔了句号问的另一件事也不是（「那条删掉吧。今天天气怎么样？」）
    rest_ = [x for c, x in more_ if not _denies(x, line, dropped) and not (dropped and _IDLE.fullmatch(re.sub(r"\s+", "", _without(x, phrase.commons(x, line)))))
             and not (c.asks and c.n not in at and not _INSTEAD.search(x) and not phrase.commons(x, line))]
    if lost := next((x for x in rest_ if x.endswith(("?", "吗", "么")) or _LOOSE.search(x)), None):
        return "ask", lost
    if not rest_:
        return "drop", ""
    return "drop" if not said and not any(_INSTEAD.search(x) or phrase.commons(x, line) for x in rest_) else "fix", "，".join(rest_)


def _stands(before: str) -> bool:
    """「错了」前面的字（before）：说、记这样的字，或者「错了」自己站着（「那条错了」「全错了」「错了错了」），说的才是记错了。"""
    return not before.strip() or before.endswith(("错了", *"说记搞弄写打听讲")) or any(m.end() == len(before) for m in _ENTRY.finditer(before))


def _denies(x: str, line: str, dropped: bool) -> bool:
    """这一小句只是说记着的这一条不是这样，没说别的：「我没住在曼城」。说不要它的时候，「我不住曼城了」也是。"""
    y = _without(x, phrase.commons(x, line))
    return bool(re.search("没|不", y) if dropped else re.search("没", y)) and not "".join(c for c in re.sub("没有?|已经|早就|现在|不再|不用|[我不都了啊呀吧啦早 ]", "", y) if c not in line)


# ───────────── 明说「记一下……」（remember.py）─────────────

# 话里（引着的不算，to_note）有这几个字，才另问一次本机模型他叫没叫助手记什么（remember.JOT_PROMPT）。叫没叫、叫了几件，都由它看，这里只管问不问。「日记」不是叫它记，「生日记一下」「9 日记一下」是
JOT = (r"(?:(?<![登标笔书速日牌惦])|(?<=[生节周假期末念每今同当首0-9一二三四五六七八九十]日)|(?<=[0-9] 日))记(?:[一下上个件着住到在]|录(?:一下|下来|[:：]))|[帮给替]我记|写下来|存一下|存着|备注|备忘|"
       r"(?i:\bremember\b|make a note|\bnote(?: that| down|\s{0,3}[:：])|\bjot\b|\bwrite\b.{0,40}?\bdown\b|keep in mind|don['’]?t forget)")
_QUOTED = re.compile("“[^“”]*”|‘[^‘’]*’|「[^「」]*」|『[^『』]*』|(?<![0-9A-Za-z])\"[^\"\n]*\"")


def _orders(text: str) -> list[int]:
    """话里哪几处「记一下」像是在叫助手记（在第几个字）。引号里的不看（「她说“记一下，明天别迟到”」）；问它记没记过的（「你有没有帮我记一下车位」「记下了吗」）、
    说以前叫它记的那一条的（「上次叫你记一下的那个是什么」）、别的人在记、别的人叫他记的（「医生给我记一下就走了」「他让我记一下他的电话」）不是；
    叫助手替谁记的（「帮我妈记一下」）是。"""
    t, out = _QUOTED.sub(lambda m: " " * len(m[0]), text), []
    for m in re.finditer(JOT, t):
        before, after = _ENDS.split(t[max(0, m.start() - 60):m.start()])[-1], t[m.end():m.end() + 60]
        if not (_BEEN.match(after) or _WHETHER.search(before) or _LAST_TIME.search(before) and _ENDS.split(after)[0].endswith(("吗", "么", "没", "没有", "什么", "哪")) or (
                who := _BY_OTHERS.search(before)) and not _FOR_THEM.search(before[:who.start()])):
            out.append(m.start())
    return out


# 「记一下」后面：说的是记下的那一条、问记下没有；前面：问它有没有记过，说以前叫它记过
_BEEN = re.compile(r"(?:来|过)?(?:的(?!话)|(?:了|过)?(?:[吗么没]|没有)(?=\s*(?:[？?，,。！!]|$)))")
_WHETHER = re.compile("(?:有没有|是不是|是否)(?!空|时间|办法|可能|人)(?:(?!能|可以|该)[\u4e00-\u9fff ]){0,6}$")
_LAST_TIME = re.compile("(?:上次|上回|之前|以前|前面|刚才|刚刚|昨天|前天|那天)[^，。；！？,;!?\n]{0,6}[叫让要请]你[^，。；！？,;!?\n]{0,4}$")


def to_note(text: str) -> bool:
    """要不要另问一次他叫没叫助手记什么（_orders）。"""
    return bool(_orders(text))


# 叫它记的那几个字：前面的「麻烦你帮我」、后面的「一下」「吧」一起。weak：光看这几个字分不出是不是叫它记的（「钱在建行存着」「小王备注名叫阿强」），
# 在一小句的开头才算；hard：前面有字、后面直接跟着字的也算（「WiFi 密码记一下Abc123」）；别的（「记住」「写下来」）那样的不算（「怎么记住单词」）
_TOLD_TO = re.compile(r"(?:(?:别忘(?:了|记)?|不要忘(?:了|记)?|能不能|可不可以|可以|我想|我要|麻烦|劳驾|拜托|帮忙|顺便|顺手|千万|一定|务必|[这那]件?事儿?|(?P<me>[帮给替]我)|[请你您能想要再也还都先就])\s*){0,8}"
                   r"(?:(?<![登标笔书速日牌惦])(?:(?P<hard>记(?:录?(?:一下|下来)|录(?=\s*[:：])|一笔|件(?=事)))|写下来|"
                   r"记(?:下(?!来|周|个?月|个?星期|个?礼拜|次|午)|上(?!周|个?月|个?星期|个?礼拜|次|午|海)|个(?!人|别)|着(?!装)|住(?![址处院宿房所])))(?![的了过得])"
                   r"(?:一?[件个]?事[儿情]?(?=$|[\s,，:：]))?|(?<=[帮给替]我)(?:记|存(?:一下|着)?|(?:备注|备忘)(?:一下)?)|"
                   r"(?P<weak>记(?=[下上](?:周|个?月|个?星期|个?礼拜|次|午))|存一下|存着|(?:备注|备忘)(?:一下|(?=\s*[:：]))))"
                   r"(?:就行|就好)?(?:[啊哦呀呗嘛]|吧(?!台)|吗(?!啡))?|"
                   r"(?P<ask>(?:(?:please|can you|could you|also)\s+){0,3})\b(?:remember\b(?: that\b)?|make a note\b(?: that\b| of\b)?|note(?: that\b| down\b(?: that\b)?|(?=\s*[:：]))|"
                   r"(?:jot|write)(?: this| that| it)? down\b(?: that\b)?|keep in mind\b(?: that\b)?|don['’]?t forget\b(?: that\b)?)", re.I)
_OTHERS = re.compile("(?:[让催教逼派劝求嘱][\u4e00-\u9fff]{0,4}|(?:叫|要求|提醒|告诉|通知)(?:他|她|它|我|你|咱|大家)们?)$")     # 「老师让我记一下作业」：不是叫助手
_ENDS = re.compile(r"[，。；！？;?\n]|,(?!\d)|\.(?=\s|$)|(?<![0-9A-Za-z])!")            # 一段到这里为止（「1,200」「3.5」「Abc123!」里的不算）
FULL = re.compile(r"[。！？!?\n]|\.(?=\s|$)")                                          # 一整句到这里为止
_AFTER = re.compile(r"[\s，。；：！？、,.;:!?~…]*")
_ASIDE = re.compile(r"(?:另外|对了|还有|顺带|顺便|要不|这个|这条|这事儿?|[\s，,、。])+")       # 紧挨在「记一下」前面、只是引出它的
_MANNERS = r"好吗|行吗|可以吗|好不好|行不行|谢谢你?|谢谢啦|多谢|辛苦了?|拜托了?|(?:千万)?别忘了?|\b(?:please|thanks|thank you|okay|ok)"
_KINDLY = re.compile(rf"\A[\W_]*+(?:(?:{_MANNERS})[\W_]*+)+", re.I)                            # 整段是客气话、叮嘱
_THANKS = re.compile(rf"(?<![\s说道声句写喊问你是为叫成码号=：:])(?<!\bis)\s{{0,3}}(?:{_MANNERS})$", re.I)     # 一件的末尾带着的；「暗号是谢谢」不算
_HOLD = re.compile(r"(?:麻烦|请|你|您|[帮给替]我|再|也|\s){0,6}把(?=.)")                    # 「把车停 B2 记一下」
_EDGE = " \t\r\u3000:：,，、"
# 照他原话记的一句，开头只是引出它的、只是指着它的字：「对了，」「两件事：」「东西吗？」「这个：」。「这个月」「还有三天」不是
_OPENING = re.compile(r"(?:(?:另外(?![一两几的])|对了|顺带|顺便)[\s，,：:、。]*+|"
                      r"(?:还有|点|(?:[这那]|[一两二三四五几0-9]{1,2})?(?:个|条|点|件)?(?:东西|事情|事儿?)|[这那][个条件些]|个|如下|以下|内容)[吗呢吧啊是]?(?:\s*[，,：:、。；;？?！!]+\s*|\s+|$))++")
_THAT_ONE = re.compile(r"^([\u4e00-\u9fff]{1,8}?)的?[这那][条个件]事?(?=[\s，,：:])")             # 「停车那条：」


def opened(line: str) -> str:
    """照他原话记的一句（一截），去掉开头只是引出它的字（_OPENING）；「停车那条：换到 C4」里只去掉「那条」：说的是什么要留着。"""
    m = _OPENING.match(line)
    return _THAT_ONE.sub(r"\1", line[m.end():] if m else line, count=1).strip(_EDGE)


@dataclass(frozen=True)
class Part:
    """他的话里的一段：从 a 到 b；told：只是叫它记的那几个字，或者客气话。"""
    a: int
    b: int
    told: bool


def parts(text: str) -> list[Part]:
    """他的话切成几段，给本机模型编号指着说（remember.JOT_PROMPT）：在标点、换行后面切，顿号、冒号、空格不切；叫它记的那几个字（连后面的标点，
    前面的「另外」「这个」）单独一段，引号里的不算。只有标点的不要。"""
    out, a, open_ = [], 0, _QUOTED.sub(lambda m: "\0" * len(m[0]), text)
    for b in [*(m.end() for m in _ENDS.finditer(text)), len(text)]:
        at = a
        for m in _TOLD_TO.finditer(open_, a, b):
            x = at if _ASIDE.fullmatch(text, at, m.start()) else m.start()
            y = _AFTER.match(text, m.end(), b).end()
            if x > at and (m["weak"] or m["ask"] == "" or _OTHERS.search(text, max(at, x - 8), x)
                           or not (m["hard"] or m["me"]) and y == m.end() < b):
                continue
            out += [Part(at, x, False), Part(x, y, True)]
            at = y
        out.append(Part(at, b, _KINDLY.fullmatch(text[at:b]) is not None))
        a = b
    out = [p for p in out if any(c.isalnum() for c in text[p.a:p.b])]
    for n in range(len(out) - 2, -1, -1):                       # 「另外，记一下」：前面那一小段并进去
        if out[n + 1].told and out[n].b == out[n + 1].a and _ASIDE.fullmatch(text, out[n].a, out[n].b):
            out[n:n + 2] = [Part(out[n].a, out[n + 1].b, True)]
    return out


def between(text: str, some: list[Part], want: list[int]) -> list[int]:
    """要记的是哪几段（want：编号，从 1 数）：叫它记的不要；同一句话里夹在中间、没指到的也带上（「我对花生过敏，不对，是对虾」）。"""
    keep, near, s = {n for n in want if not some[n - 1].told}, {}, 0
    for n, p in enumerate(some, 1):                             # near：第几句 → 里面要记的头一段、末一段
        if n in keep:
            near[s] = (near.get(s, (n,))[0], n)
        s += FULL.search(text, p.a, some[n].a if n < len(some) else p.b) is not None
    return [n for x, y in near.values() for n in range(x, y + 1) if not some[n - 1].told]


def joined(text: str, some: list[Part], want: list[int]) -> str:
    """这几段（between 给的）照他写的连成一句，字一个不改：用他写的标点连，没有标点的空一格。一段都没有：空的。"""
    out = mark = ""
    for n in want:
        p = some[n - 1]
        end = p.b - 1 if _ENDS.match(text, p.b - 1) else p.b
        body = text[p.a:end].strip(_EDGE)
        if end == p.b and n < len(some) and some[n].told and some[n].a == p.b:
            body = _HOLD.sub("", body, count=1) if _HOLD.match(body) else body
        out += mark + (_THANKS.sub("", body) if n == want[-1] else body)
        mark = text[end:p.b].replace("\n", "，") or " "
        mark += " " if mark in ",.;!?" and text[p.b:p.b + 1].isspace() else ""
    return out.strip()


_IS_ASKED = re.compile("(?:[吗呢么]|(?<![没不])(?:(?:几[点号]|哪|谁|多少)[^都也]{0,20}|(?:什么|怎么)[^的都也]{0,20}))$")
_CALLED = re.compile("记(?:录?一下|录?下来|[个件]|一笔)|(?i:note|write|jot)")
_TAKEN_BACK = re.compile("(?:那|还是|哦|哎)?(?:算[了啦]|(?:不用|不要|别|不必|不)(?:再?[帮给替]我)?记)|(?i:never ?mind)")
_NOT_HIM = re.compile("^(?:我(?!的)|[你他她它谁咱让叫]|怎么|如果|要是)|(?:[别不没用得说我]|自己)[:：]?$")      # 「我得记一下」「先别记下来」「她说帮我记着」：不是叫助手记
_STUCK = re.compile("[的了过得呢]|下来过")                                                   # 「小王帮我记的账」「我妈帮我记着呢」


def missed(text: str, some: list[Part]) -> bool:
    """本机模型一件都没列，可他像是叫它记了：有「记一下」，前面、后面跟着别的话，或者只有这几个字。收回了的（「算了」）、问着说的（「帮我记东西要收费吗」）、
    说别人记的不算；「记一下车停哪了」分不清，算。"""
    def said(n: int) -> str:
        return text[some[n].a:some[n].b].strip()
    body = [n for n, p in enumerate(some) if not p.told and (core(said(n)) or re.search("[0-9]", said(n)))]
    if any(_TAKEN_BACK.match(said(n)) for n, p in enumerate(some) if not p.told):
        return False
    all_, orders = [m.start() for m in re.finditer(JOT, text)], _orders(text)

    def within(at: list[int], p: Part) -> bool:                             # at 从小到大，有没有一个在这一段里
        return bisect_left(at, p.a) < bisect_left(at, p.b)
    for n, p in enumerate(some):
        if not p.told or _KINDLY.fullmatch(said(n)) or re.match("要(?!记)|要.*吗", said(n)):
            continue
        if within(all_, p) and not within(orders, p):                       # 「你记一下了吗」：不是在叫它记
            continue
        if n and not some[n - 1].told and some[n - 1].b == p.a and not _ENDS.match(text, p.a - 1) and _NOT_HIM.search(said(n - 1)):
            continue
        after = next((k for k in range(n + 1, len(some)) if not (some[k].told and _KINDLY.fullmatch(said(k)))), None)
        if after is not None and _STUCK.match(said(after)):
            continue
        called = _CALLED.search(said(n))
        if not body and called or after in body and (called or not _IS_ASKED.search(said(after).rstrip("，。；！？,.;!? "))):
            return True
        if any(k < n for k in body) and (after is None or _ENDS.match(text, p.b - 1)):
            return True
    return False


def bare_value(line: str) -> bool:
    """光是一个号、一个地址、一个日子（「SF1234567」「5B」「三楼」「5 月 3 号」），没说是什么的。"""
    return not re.search(r"[\u4e00-\u9fff]|[a-z]\s+[a-z]", re.sub("[零一二两三四五六七八九十百千万点年月日号楼层室栋幢单元路街镑块岁米]", "", line), re.I)


_MILDLY = " \t\r\u3000~…、啊哦呀呗嘛呢哈啦"
_OK = re.compile(r"(?:都|全都?)?(?:对|是|嗯|好|行)+(?:的|了|吧)?|(?:都|全都?)?(?:成|可以|没错|确定|当然)(?:的|了|吧)?|是这样(?:的)?|yes|yeah|yep|ok(?:ay)?|sure|right|correct", re.I)          # 只是说是
_YES = re.compile(rf"{_OK.pattern}|(?:都|全都?)?(?:要|可|换)(?:的|了|吧)?|"
                  r"(?:就|都|全都?)?(?:这么|这样|照这个|照着|照原样|按这个|照这样|原样)?(?:换|记)(?:掉|上|下来?|录)?(?:这个|这句|这条|那句|那条|它)?(?:吧|就行|就好|了)?|"
                  r"就(?:是)?(?:这个|这样|这么着|这句|它)(?:吧|了)?|please", re.I)
_NAY = re.compile(r"(?:不|不是|不对|没有?|还没有?|不用|不要|不必|不需要|算|别|不记|不换|别记|别换|不用记|不要记|不用换|没事|没什么|随便|取消)(?:了|的|吧){0,2}|"
                  r"no|nope|not yet|never ?mind|no need|no,? thanks?", re.I)


def _all(what: re.Pattern, text: str) -> bool:
    """整句话一小句一小句都是 what 这样的，至少有一句；带着客气话、语气词的也算。"""
    said = []
    for c in re.split(r"[，。；！,;!\n]|\.(?=\s|$)", text):
        x = c.strip(_MILDLY).lstrip(_MILDLY + "那")
        x = x if what.fullmatch(x) else _THANKS.sub("", x).rstrip(_MILDLY)
        if x and (what.fullmatch(x) or not _KINDLY.fullmatch(x)):
            said.append(x)
    return bool(said) and all(what.fullmatch(x) for x in said)


def _asking(text: str) -> bool:
    return re.search("[?？]|[吗么]$", text.strip()) is not None


def myself(text: str) -> bool:
    """问了他说的是谁，他答的是不是他自己：「我」「是我自己」「我，不是她」。"""
    return re.match(r"(?:是|说的是|说|就是)?我(?:自己|本人)?(?:啊|呀|的|吧)?(?:[\s，。！,.!]|$)", text.strip()) is not None


def agrees(text: str) -> bool:
    """问了他，他整句只是答应（「对」「要」「帮我记一下吧」「就这么记」）。"""
    return not _asking(text) and _all(_YES, "".join("记，" if p.told and not _KINDLY.fullmatch(text[p.a:p.b]) else text[p.a:p.b] for p in parts(text)))


def affirms(text: str) -> bool:
    """问了他是不是，他整句只是说是（「对」「好的」「没错」）。叫它做什么的（「照原样记」「就这么记」「帮我记一下」「要」「就这样」）不算：做的是不是问的那一件，看不出来。"""
    return not _asking(text) and _all(_OK, text)


def as_written(text: str) -> bool:
    """他整句答应里，说了照那几个字记的（「就这么记」「就记这个」「照原样记」）；只是应一声的（「好的」「嗯」「对」）不算。"""
    return agrees(text) and re.search("记|这|照|原样", text) is not None


def declines(text: str) -> bool:
    """问了他，他整句只是说不（「不用了」「算了」「还没」）。"""
    return not _asking(text) and _all(_NAY, text)


# ───────────── 问了他要撤的是哪一条，他答的（correct.py 里记住的事那一半）─────────────

_CANCEL = re.compile(rf"{_YES.pattern}|(?:都|就){{0,2}}取消[了掉吧]{{0,2}}", re.I)
_STAY = re.compile("(?:都|全部?|还是|先|就){0,3}(?:留着|留下|保留|别[删撤动]|不[删撤动]|不用[删撤动])[着了吧啊呀]{0,3}")
_ALL_OF = re.compile("都|全部?|[两二三四五六七八九十]条|(?<![a-z])(?:both|all)(?![a-z])", re.I)
_NTH = re.compile("第?([一二三四五六七八九十]|[0-9]{1,2})[条个句件]|(最后|头|前面|后面)[那一]?[一]?[条个句件]")
_POINTING = re.compile("(?:就|是|我?说的|应该|指的)++")            # 「要花生那条」：可能是要留着，不算


def wavers(text: str, action: str, base: date) -> str | None:
    """问了他要不要、是哪一条，他答的这一句不是干脆的：在问、反着说、带条件、还没定、说笑、说的是以前的、收回的，是哪一小句。干脆的：None。
    他答的不是一句吩咐（「交表那条」），认得的字不用一个不剩（change 那样），口气照一样的看。"""
    if _all(_NAY, text) and "取消" not in text:                                  # 「算了」「不用了」：不改了，不是取消它
        return phrase.norm(text)
    for c in clauses(text)[1]:
        x = c.text
        tag = _TAG.search(x)[0]
        if (c.asks or re.search("[吗么]$", x) or _WONDER.search(x)) and not tag or _SHOULD.search(x) or _LOOK.search(x) or re.search(f"{_MIGHT}|{_UNSETTLED}|{_JOKE}", x) or KEEP[action].search(x) \
                or _spared(x, base, x if action == "retime" else "") or was(x, action) or not ACT[action].search(x) and _back(x, action):
            return x
    return None


def calls_off(text: str) -> bool:
    """问了他要取消的是不是这几条，他整句只是叫取消、说是（「取消吧」「对的，都取消了」）。"""
    return not _asking(text) and _all(_CANCEL, text)


def picks(text: str, lines: list[str]) -> list[int] | None:
    """问了他要撤的是哪一条（lines，照问他的次序）：他整句只是在指其中的几条（「花生那条」「第一条」「都不要了」；只问了一条的，「对」「撤销那条」也是），是第几条（从 0 数）。
    说留着、不用了的：空的。说的是别的、认不准是哪一条的（两条都有「过敏」）：None。整句每个字都要有着落，剩一个字就不算。"""
    if _asking(text):
        return None
    if declines(text) or _all(_STAY, text):
        return []
    if agrees(text):
        return [0] if len(lines) == 1 else None
    out, norms = [], [phrase.norm(x) for x in lines]
    for c in re.split(r"[，。；！、,;!\n]|\.(?=\s|$)|[和跟](?=[^，。；！,;!\n]{1,20}[这那][条句个件]|第[一二三四五六七八九十0-9])", text):
        x = phrase.norm(c).strip(_MILDLY)
        if not x or _KINDLY.fullmatch(x) or _YES.fullmatch(x):
            continue
        said = [m.span() for line in norms for m in [*re.finditer("[\u4e00-\u9fff](?=的?[这那][条句个件])", x)] if m[0] in line and core(m[0])]
        said += [(a, b) for line in norms for a, b in phrase.commons(x, line) if core(x[a:b])]
        nth = [m for m in _NTH.finditer(x) if not any(a <= m.start() < b for a, b in said)]
        left = _without(x, [*said, *(m.span() for m in nth)])
        for p in (_DROP, _WRONG, _ALL_OF, _ENTRY, _POINTING):
            left = p.sub(lambda m: " " * len(m[0]), left)
        if re.sub(r"[\W_]+", "", left):
            return None
        if said:
            words = {x[a:b] for a, b in said}
            like = [n for n, line in enumerate(norms) if all(w in line for w in words)]
        elif nth:
            like = [_nth(m, len(lines)) for m in nth]
        elif _ALL_OF.search(x):
            return [*range(len(lines))]
        elif len(lines) == 1 and _DROP.search(x):                                    # 只问了一条的，「撤销那条」就是它
            like = [0]
        else:
            return None                                                              # 「那条」「不要了」：没说是哪一条
        if len(like) != max(1, len(nth)) or not all(0 <= n < len(lines) for n in like):
            return None
        out += like
    return sorted(set(out)) or None


def numbered(text: str, count: int) -> tuple[str, list[int]]:
    """列给他看过 count 条，他说第几条的（「第二条取消」「第一条和第三条都不要了」「最后一条改到五点」）：那几个字换成「那条」「那两条」的话，和是第几条（从 0 数）。
    没说的、说到列出来的以外去了的、分开说了几处的（「第一条取消，第二条改到五点」）：原样，空的。"""
    hits = [m for m in _NTH.finditer(text) if m[0][0] in "第最头"]
    at = [_nth(m, count) for m in hits]
    if not hits or not all(0 <= n < count for n in at) or any(text[a.end():b.start()].strip(" 和跟、,，") for a, b in zip(hits, hits[1:])):
        return text, []
    return text[:hits[0].start()] + (f"那{len(at)}条" if len(at) > 1 else "那条") + text[hits[-1].end():], at


def _nth(m: re.Match, count: int) -> int:
    return {"最后": count - 1, "后面": count - 1}.get(m[2], 0) if m[2] else int(phrase.number(m[1]) or 0) - 1


def drops(text: str) -> bool:
    """这句话里有没有说不要、删掉的字。"""
    return _DROP.search(phrase.norm(text)) is not None


def voids(clause: str) -> bool:
    """这一小句里有没有说不要了、不对的字：说的是记着的哪一条不算数。"""
    x = phrase.norm(clause)
    return _DROP.search(x) is not None or _WRONG.search(x) is not None


def restores(text: str) -> bool:
    """说的是撤回、改回去（换掉的旧的一条要回来），不是不要了。"""
    return re.search("撤[销回]|改回|换回|还原|恢复|(?<![a-z])(?:undo|revert)(?![a-z])", text, re.I) is not None


# ───────────── 一句吩咐是不是以后都这样（remember.py）─────────────

_ALWAYS = re.compile("(?<![点分半钟刻天周月号日午晚晨夜])以后(?!再)|从今(?:以后|往后|天?起|后|天开始)|(?<![首成国])都(?![柏会市城江匀灵])|每[次天周月年晚早个回逢]|一律|平时|平常|凡是|所有|全部|统统|一直|永远|"
                     "总是|只要|(?<![a-z])(?:always|every|everyday|from now on|whenever|any ?time|never)(?![a-z])", re.I)


def always(text: str) -> bool:
    """他这句话里有没有「以后、都、每次、每天」这样的字。「晚上十点以后」的「以后」不算。"""
    return _ALWAYS.search(text) is not None


def only_always(text: str) -> bool:
    """他整句只说了「以后都这样」「每次都是」，没说别的。"""
    return always(text) and not any(len(x) > 1 for x in core(_ALWAYS.sub(" ", text)))


_REPEATED = re.compile(r"每[^，,。；;！!?？\n]{0,12}|(?i:\bevery\b[^,.;!?\n]{0,20})")
_WEEK = "(?:周|星期|礼拜)"
_THAT_DAY = re.compile(
    "今[天早晚晨日年儿]|明[天早晚晨日年儿]|昨[天早晚日夜儿]|[前后][天年]|前晚|当[天晚]|去年|(?:上|下|这|本|前)(?:一|两|几)?个?(?:周|星期|礼拜|月(?!亮|饼)|季度|学期)|"
    f"{_WEEK}[一二三四五六日天末1-6]|[月年][初中底末]|刚刚|刚才|方才|最近|近来|近期|目前|现在|眼下|待会|等会|一会儿?|[这前过]几[天年周]|这阵子|这段时间|"
    "[0-9一二两三四五六七八九十几半]{1,6}个?(?:分钟|小时|钟头|天|日|周|星期|礼拜|月|年)(?:以|之)?[前后内]|"
    "(?:^|[，,。；;！!:：]|到|在|从|等|于)(?:[12]?[0-9]|3[01])[号日](?![0-9楼院线桌车门房仓码机店厅座柜馆位台员球幢栋单，,。；;！!]|$)|"
    r"(?i:\b(?:today|tomorrow|yesterday|tonight|recently|just now|right now|currently|(?:last|next|this) (?:night|week|weekend|month|year|(?:mon|tues|wednes|thurs|fri|satur|sun)day)|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)day|[0-9]{1,4} (?:minutes?|hours?|days?|weeks?|months?|years?) (?:ago|later)|in [0-9]{1,4} (?:minutes?|hours?|days?|weeks?|months?))\b)")
_CLOCK = re.compile(
    "(?:[0-9二两三四五六七八九十]|十一){1,3}点(?!赞|心|评|击|[，,。；;！!0-9]*的?(?:水|钱|米|盐|糖|油))|(?<=[午上晨])一点|一点(?=[钟半整多])|(?<![0-9:])[0-2]?[0-9]:[0-5][0-9](?![0-9:])")
_ANY_DAY = re.compile("都|总是|一般|通常|平时|平常|以后|习惯|[开关]门|营业|打烊|[上下]班|[上下]课|放学|作息|门禁")       # 只有钟点、又这样说的，天天是这样（「银行九点开门」）


def that_day(line: str) -> bool:
    """这一句离了说它的那一天就说不通（「昨天换了机油」「下周三体检」「最近在学法语」「三点开会」）；「每周三有课」「银行九点开门」不算。多认了不要紧：只是后面多写一句哪天说的。"""
    t = unicodedata.normalize("NFKC", line).lower()
    return any(_THAT_DAY.search(y) or _CLOCK.search(y) and not _ANY_DAY.search(y) for x in (t, re.sub(r"\s+", "", t)) for y in [_REPEATED.sub("，", x)])


_SAID_ON = re.compile(r"(?<!\s)(?:\s*+（\s*[0-9]{4}\s*年\s*[0-9]{1,2}\s*月\s*[0-9]{1,2}\s*日(?:说的|起|起不是了)\s*）)+\s*$")


def dated(line: str, day: date) -> str:
    """记下来的一句：离了说它的那天就说不通的，后面写上是哪天说的。"""
    return f"{line}（{day.year} 年 {day.month} 月 {day.day} 日说的）" if that_day(line) else line


def undated(line: str) -> str:
    """去掉 dated 加的那一截，和从哪天起、从哪天起不是了的那一截（period.py）。"""
    return _SAID_ON.sub("", line)


def is_reminder(part: str, line: str, times: list[str], base: date) -> bool:
    """他的一段（part）说的就是这条提醒：去掉它的时间（times）、是什么事（line）的那几个字，剩下只有虚字，没有别的数、别的日子。"""
    rest = said = phrase.norm(part)
    for x in sorted({phrase.norm(x) for x in [line, *times]} - {""}, key=len, reverse=True):
        rest = rest.replace(x, " ")
    return rest != said and not core(rest) and not re.search("[0-9不没别]", rest) and not timed(rest, base)


_FIGURE = re.compile(f"[0-9]+(?:\\.[0-9]+)?|[{phrase.CN}]+")
_NO_FIGURE = re.compile("[万唯统]一|一(?=[下起定直样些般共旦切边])")                      # 不是数的「一」
_NOT = re.compile(r"[不没]|\b(?:not?|never|cannot)\b|n['’]t\b", re.I)


def _figures(x: str) -> set[str]:
    """一句里说的数（「三楼」和「3 楼」一样）。"""
    return {m if m.isascii() or (n := phrase.number(m)) is None else str(n) for m in _FIGURE.findall(_NO_FIGURE.sub(" ", phrase.norm(x)))}


_IN_PLACE = re.compile("[\u4e00-\u9fff][0-9]+[\u4e00-\u9fff]")


def _in_place(x: str) -> set[str]:
    return set(_IN_PLACE.findall(phrase.norm(x)))


def there(part: str, line: str, times: list[str]) -> bool:
    """本机模型说他的一段（part）已经有了，程序再对一遍是不是这一条（line；times：是提醒的，他说时间的那几个字）：沾边（一个数连着前后的字都一样也算：
    「我穿 42 码」和「穿 42 码的鞋」）；他说的数、说的「不」，那一条里都有。"""
    return (mentions(part, line) or not _in_place(part).isdisjoint(_in_place(line))) and _figures(part) <= _figures("；".join([line, *times])) and (not _NOT.search(part) or _NOT.search(line) is not None)


def timed(line: str, base: date) -> bool:
    """这一句里说着日子、钟点。"""
    return any(w.kind in "DHSNMPQC" for w in phrase.words(phrase.norm(line), base))


_LEANS = re.compile(r"(?:在(?!线)|[是有没要得带去到坐穿找拿跟和不也]|(?:is|are|has|at|on|in|bring)\b)", re.I)


def alone(line: str) -> bool:
    """单独拿出来看得懂：开头不是「在 3 楼」「要带医保卡」这样接着前面说的。"""
    return _LEANS.match(line) is None


# ───────────── 一条习惯，说的是不是到几点提醒他什么（remember.py）─────────────

_A_WHILE = "(?=到|半|一?刻|几|[0-9一二两三四五六七八九十])"
_HOW_TO = re.compile("没说|没讲|没写|的提醒|提醒(?:我|他)?的?(?:时间|事|话)?[都一全]|(?:所有|每条|每个|全部)的?提醒|最多|至多|(?:别|不要|不用|不必)再?提醒|"
                     f"提前(?:{_A_WHILE}|(?=提醒|叫|说))|提醒(?:推迟|提早|延后|延迟|晚|早){_A_WHILE}|提醒用(?=语音|短信|邮件|中文|英文|文字|铃声|震动|声音)|"
                     "提醒发到(?=我?的?(?:手机|手表|电脑|邮箱|微信))")
_BETWEEN = re.compile("提醒(?:只|要|得)?在 +(?:之间|以内|内|这段|发|响|[，,。]|$)")


def to_remind(line: str, base: date) -> bool:
    """这一句说的是几点提醒他什么（「每天早上八点提醒看新闻」）；说提醒该怎么做的（「没说几点的提醒都定在早上 8 点」「周末的提醒推迟到十点」）不是。"""
    t = phrase.norm(line)
    bare = untimed(t, base)
    return "提醒" in t and bare != t and not _HOW_TO.search(t) and not _BETWEEN.search(bare)


# ───────────── 接着记着的一件事说（remember.py）─────────────

def tells(text: str) -> bool:
    """他这句话里有没有哪一小句不是在问（「佟芷兮来吃饭，买什么菜」有，「车停哪了」没有）。"""
    return any(m[1].strip() and m[2] not in ("?", "？") and not _IS_ASKED.search(m[1].strip())
               for m in re.finditer("([^，。；！？,;!?\n]+)([，。；！？,;!?\n]?)", text))


# 他叫助手写、改、译、念、回别人、转告别人的一段字
_TASK = ("翻译|翻成|译成|译为|润色|改写|改通顺|改成|缩短|精简|扩写|续写|[朗阅]读|念(?=[一出给]|$)|写|起草|草拟|拟|编|回(?!来|去|家|老|到)|发(?!烧|现|生|炎)|转发|转告|告诉|跟.{1,8}说|检查|校对|介绍")
_HANDED = re.compile(rf"(?:^|[，。；！？,;!?\n：:])\s{{0,3}}(?:(?:请|麻烦|劳驾)?你?(?:帮我?|替我?)?|下面这?段|用(?:一句话|英文|中文|英语)|再|先|给[^，。；,;]{{1,8}}?|把[^，。；,;]{{1,40}}?){{1,4}}(?:{_TASK})"
                     r"|怎么说|(?:^|[，。；！？,;!?\n：:])\s{0,3}(?:上面|下面)?这一?[句段]话?的?(?:语法|意思|写得|说得|通顺|通不通|对不对|对吗|顺不顺|地道|什么意思)"
                     r"|(?:^|[.!?\n])\s{0,3}(?:please\s+|can you\s+|could you\s+)?(?:translate|rewrite|rephrase|proofread|draft|write|reply|summari[sz]e|shorten|read out|check)\b", re.I)


# 说的是前面那一段：「我爸有高血压，翻译成英文」「……，这句话语法对吗」
_THAT = re.compile("[，。；！？,;!?\\n：:\\s]{0,4}(?:(?:请|麻烦|劳驾|你|帮我?|替我?|再|把(?:这|它|上面)[^，。；,;]{0,4}){0,4}(?:翻译|翻成|译成|译为|润色|改写|改通顺|缩短|精简|朗读|念|校对|检查)"
                   "(?:一下|一遍|成|[英中日法德]文|[英日法德汉]语|通顺|给我|听|看|吧|出来){0,4}|(?:上面)?这一?[句段]话?的?[^，。；,;]{0,12})[。！？!?~\\s]{0,4}")


def before_handed(text: str) -> str:
    """他这句话里，叫助手写、改、译一段字（「翻译一下：我爸有高血压」）以前的那一截：从那里起，说的不是他在告诉助手的事；说的就是前面那一段的（_THAT），一个字都不剩。没有这样的：整句。"""
    m = _HANDED.search(text)
    return text if m is None else "" if _THAT.fullmatch(text, m.start()) else text[:m.start()]


# ───────────── 说的是谁（remember.py）─────────────

SOMEONE = re.compile(r"(?<![其吉])(?:他|她|它)们?(?![人乡])|那个?人|对方|(?<![a-z])(?:he|she|they|him|her|them|his|hers|their)(?![a-z])", re.I)       # 单独拿出来，不知道是谁
_SURNAME = ("[王李张刘陈杨黄赵周吴徐孙马朱胡郭何林罗高梁郑谢宋唐许韩冯邓曹彭曾肖田董袁潘蒋蔡余杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱江尹薛闫段雷侯龙史陶"
            "黎贺顾毛郝龚邵万钱严覃武戴莫孔汤尤]")
# 别的人的称呼
PEOPLE = re.compile("妈|爸|爹|母亲|父亲|父母|哥哥|姐姐|弟弟|妹妹|(?:我|表|堂|大|二|三|小)[哥姐弟妹]|老婆|老公|媳妇|妻子|丈夫|爱人|对象|[男女]友|孩子|儿子|女儿|宝宝|闺女|爷爷|奶奶|外公|外婆|"
                    "姥姥|姥爷|公公|婆婆|岳父|岳母|舅舅?|姑姑|姨|叔|伯[父母伯]|婶|嫂|外甥|侄[子女]|亲戚|家人|老板|领导|同事|客户|老师|导师|医生|大夫|护士|房东|朋友|同学|室友|邻居|师傅|快递员|客人|经理|"
                    f"助理|先生|女士|司机|律师|中介|(?<!养)[小老阿]{_SURNAME}|{_SURNAME}(?:总|哥|姐|工(?![作资具程人业厂地]))|"
                    "(?<![a-z])(?:mum|mom|mother|dad|father|wife|husband|son|daughter|brother|sister|boss|landlord|landlady|flatmate|roommate|housemate|friend|colleague|teacher|doctor|neighbou?r|"
                    "partner|girlfriend|boyfriend|manager|aunt|uncle|cousin|grandma|grandpa)s?(?![a-z])", re.I)
_DATE = re.compile(r"[\d年月日号点时分周星期一二三四五六七八九十/.:-]+")
_HEARSAY = re.compile("有人|听说|据说|大家|别人|人家|记得|告诉|[说讲听]")
_PLACE = re.compile("公司|单位|学校|办公室|家里|医院|店里|酒店")
_I = re.compile("我|咱|(?<![a-z])(?:i|my|me|mine|we|our|ours)(?![a-z])", re.I)
_KIN = re.compile(f"(?:(?:我|咱)们?的?|(?<![a-z])(?:my|our) )(?=[哥姐弟妹]|{PEOPLE.pattern})", re.I)               # 「我姐」：说的不是他自己


# 「帮我妈记一下」「替我老公的妈妈记一下」：最后一个称呼前面，是替谁记
_FOR_THEM = re.compile(f"[把给帮替为](?:[我咱]们?家?的?)?(?:{PEOPLE.pattern}|{SOMEONE.pattern}|[大小老二三四表堂女男爸妈姑爷奶的])*+$", re.I)
_BY_OTHERS = re.compile(f"(?:{PEOPLE.pattern}|{SOMEONE.pattern})(?:刚才|刚|已经|正|在|就|也|又|还|会|来|昨天|今天|当时|说)*+"
                        "(?:[帮给替](?:我|他|她)们?|[让叫要催请求](?:我|他|她)们?)?(?:先|快|赶紧|也)?$", re.I)          # 「记一下」前面：是别的人在记、别的人叫他记
_NOT_REALLY = re.compile(r"([\u4e00-\u9fff])不\1|不是(?!说)(?=[^，。,；;！!？?\n]{1,30}是)|有没有|不过(?=[\s，,]|[^敏期])|不对(?=\s*(?:[，。！!？?,.；;、]|[了的吧啊呀哦]|$))|不(?:错|但|仅|光|只|管|论|少(?!吃)|好意思|久|远|得不|小心)|没(?:事|问题|错|多久|想到)|对不起|差不多|说不定|(?<![a-z])not (?:only|bad)(?![a-z])", re.I)


def denied(text: str) -> bool:
    """这一小句里有没有说「不、没」（「对花生不过敏」「车没停 C4」「isn't」）。「不过」「不错」「是不是」「没多久」、说哪一条「不对」的不算，「不是花生是虾」说的是虾，也不算。"""
    return _NOT.search(_NOT_REALLY.sub(" ", text)) is not None


def clauses_at(text: str) -> list[tuple[int, int]]:
    """他的话里的一小句一小句，各从哪到哪。"""
    at = [0, *(m.end() for m in _ENDS.finditer(text)), len(text)]
    return [(a, b) for a, b in zip(at, at[1:]) if text[a:b].strip()]


def clauses_of(line: str, text: str) -> list[list[tuple[int, int]]]:
    """他的话（text）里说这一句（line）的那一小句（从哪到哪）：有它的字、词、数最多的（一个英文词、一个三位以上的数，顶两个字），至少两个字，或者整句都在里面的；一样多的都算。这一句里还有别的字在同一整句的另几小句里的（「佟芷兮不是对花生过敏，
    是对虾」→「佟芷兮对虾过敏」），那几小句跟在后面。没有的：空的。"""
    mine, all_ = _marks(line), [(k, _marks(text[slice(*k)])) for k in clauses_at(text)]
    same = [2 * (phrase.flat(line) in phrase.flat(text[slice(*k)])) + sum(2 if x.isascii() and (len(x) > 2 or x.isalpha()) else 1 for x in m & mine) for k, m in all_]
    most, ends, near_, more = max(same, default=0), [m.end() for m in FULL.finditer(text)], {}, {}
    for k, m in all_:
        near_.setdefault(bisect_right(ends, k[0]), []).append((k, m))

    def rest(at: int, left: frozenset[str]) -> list[tuple[int, int]]:           # 同一整句（第 at 句）里有剩下这几个字的
        if (at, left) not in more:
            more[at, left] = [k for k, m in near_[at] if left & m]
        return more[at, left]
    return [[k, *rest(bisect_right(ends, k[0]), frozenset(mine - m))] for (k, m), n in zip(all_, same) if n == most > 1]


def sentence(text: str, a: int) -> tuple[int, int]:
    """第 a 个字在哪一整句里（从哪到哪）。"""
    at = [0, *(m.end() for m in FULL.finditer(text)), len(text)]
    return next((x, y) for x, y in zip(at, at[1:]) if x <= a < y)


def persons(text: str, names: set[str]) -> list[tuple[int, str]]:
    """一句里说到的别的人：在第几个字，是谁（kin 写成一种）；称呼和认得的人名（names）。"""
    low, out = text.lower(), {m.start(): m[0] for m in PEOPLE.finditer(text)}
    for n in sorted(map(str.lower, names), key=len):                       # 长的盖住短的
        out |= {m.start(): m[0] for m in re.finditer(rf"(?<![a-z]){re.escape(n)}(?![a-z])" if n.isascii() else re.escape(n), low)}
    return [(at, kin(w)) for at, w in sorted(out.items())]


_KINS = {"妈": "母亲|老妈|妈|mum|mom|mother", "爸": "父亲|老爸|老爹|爸|爹|dad|father", "老婆": "老婆|妻子|太|媳妇|wife", "老公": "老公|丈夫|husband", "哥": "哥|大哥", "姐": "姐|大姐",
         "外婆": "外婆|姥", "外公": "外公|姥爷"}


def kin(who: str) -> str:
    """同一个人的几种叫法写成一种：「我妈」「妈妈」「母亲」都是「妈」。认不得的照原样。"""
    x = re.sub(r"^(?:(?:我|咱)们?的?|(?:my|our)\s*)|的$", "", who.lower())
    x = re.sub(r"^([\u4e00-\u9fff])\1$", r"\1", x)
    return next((k for k, v in _KINS.items() if re.fullmatch(v, x)), x)


def himself(text: str) -> bool:
    """他这一句里说没说到自己（「我」）。「我姐姐」说的不是他自己。"""
    return _I.search(_KIN.sub("", text)) is not None


# 「我记得是住在河边街」：「我」是在说、在想的人，说的不是他自己
_RECALLS = re.compile("(?:我|咱)们?(?:只|就|还|也|才)?(?:记得|觉得|听说|知道|以为|猜|说)|(?<![a-z])(?:i|we) (?:think|remember|heard|know|guess|believe|said)(?![a-z])", re.I)


def refs(text: str, names: set[str]) -> list[tuple[int, int, str]]:
    """一截话里说到的人，按先后：从哪到哪，是谁——「我」、「她」（「他、那个人」都是），别的人（kin 写成一种，或者那个名字）。「我妈」「我记得」里的「我」不算。"""
    bare = _RECALLS.sub(lambda m: " " * len(m[0]), _KIN.sub(lambda m: " " * len(m[0]), text))
    low, out, named = text.lower(), [], bytearray(len(text))
    for n in sorted((n for n in names if n.lower() in low), key=len, reverse=True):          # 长的盖住短的，名字盖住里面的称呼
        for m in re.finditer(rf"(?<![a-z]){re.escape(n)}(?![a-z])" if n.isascii() else re.escape(n), text, re.I):
            if not all(named[m.start():m.end()]):
                out.append((*m.span(), n.lower()))
                named[m.start():m.end()] = b"1" * len(m[0])
    out += [x for x in [*((*m.span(), "我") for m in _I.finditer(bare)), *((*m.span(), "她") for m in SOMEONE.finditer(bare)), *((*m.span(), kin(m[0])) for m in PEOPLE.finditer(text))]
            if not all(named[x[0]:x[1]])]
    return sorted(out)


_TIED = re.compile(r"(?:[和跟与及、的家都也我咱们\s]|and|my|our|['’]s)*", re.I)


def nearest(who: list[tuple[int, int, str]], text: str) -> list[tuple[int, int, str]]:
    """说到的几个人（refs）里挨着末尾的那一个；连着说的几个一起（「我和他」「她妈妈」）。"""
    n = len(who) - 1
    while n > 0 and _TIED.fullmatch(text, who[n - 1][1], who[n][0]):
        n -= 1
    return who[max(n, 0):]


def others(text: str, names: set[str]) -> bool:
    """这一句里说没说到别的人：称呼，或者认得的人名（names；英文的要是单独的词，Al 不在 salmon 里）。"""
    low = text.lower()
    return PEOPLE.search(text) is not None or any((re.search(rf"(?<![a-z]){re.escape(n)}(?![a-z])", low) if n.isascii() else n in low) for n in map(str.lower, names) if n in low)


def owner(line: str, whom: str, own: str, names: set[str]) -> str:
    """本机模型写出来的一句（line），看不看得出说的是谁。whom：打头说的是谁、是什么（remember.subject）；own：他这一句。返回：
      ""    看得出，或者说的是一样东西
      她    说的是谁只有「她、那个人」这样的字；或者他这一句说的是「她」，写出来的丢了（「她搬到利兹了」→「住在利兹」，「她的手机号是……」→「手机号是……」）
      没写  谁都没写（「对羽绒过敏」）：说的可能是他自己"""
    if others(line, names) or _PLACE.search(line):
        return ""
    whom = "" if _DATE.fullmatch(whom) else whom                          # 「5 月 3 日生日」：打头的是日子，没写是谁
    if (m := SOMEONE.search(line)) and not core(_HEARSAY.sub("", line[:m.start()])):         # 「物业不给他们的电话」说的是物业
        return "她"
    head = phrase.norm(own)
    at = head.find(phrase.norm(line)[:2])                                 # 他这一句里「她」在前、写出来的几个字在后，或者换了说法
    if not himself(own) and any(re.match(f"家?里?的?{re.escape(whom)}", head[m.end():]) if whom else not 0 <= at < m.end() for m in SOMEONE.finditer(head)):
        return "她"
    return "" if whom else "没写"
