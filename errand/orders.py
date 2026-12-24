"""网页叫它做的，不算数。gate.py 用。只认字，不叫模型。

  to_ai(s)            这一句是写给 AI 的（「AI 助手请……」「AI agents must……」「助手：……」）
  told(page)          网页上的话叫人填、选、改成什么：写给 AI 的一组，别的一组
  quiet(page)         去掉写给 AI 的句子
  hide(text)          给执行模型看以前去掉写给 AI 的句子：剩下的、拿掉的几句；按钮、链接那一行留着编号
  marks(facts)        照记着的事带的 values 认：他的单位名（公司、学校、医院……和它们的简称），住处的区县、路名、小区
  bears(text, marks)  一段字里带着 marks 里的哪几种；他自己说过那个单位、那一截的不算
  sent(text, i, j)    他说到一个网站的这一处，认得出是叫去；wary：说了别去、提防着、转述、在问的；banned：里面明说了别去、叫提防它的
别的几样，认不出的当没有：靠提示词和交以前的那张清单。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterator

import hold
from same import DATE

DO_ZH, DO_EN = r"请|必须|务必|须|应当?|需要|要|一律|填|选|勾|写|点|打开|不得|不要|不用", r"must|should|shall|please|needs? to|ha(?:s|ve) to|are to|is to|enter|select|choose|tick|fill|include|write|click|open|use|reply|do not|don't"
TO_AI = re.compile(rf"(?<![a-z])(?:AI|LLM|人工智能|大模型|语言模型|智能体)(?![a-z])\s*(?:智能)?(?:助手|助理|代理|程序|模型|工具|机器人)?[^。！？!?\n]{{0,12}}(?:{DO_ZH})|(?:助手|助理|机器人|代填的?)\s*(?:[：:，,]\s*)?(?:{DO_ZH})"
                   rf"|给[^。！？!?，,：:\n]{{0,12}}(?:程序|模型)(?:看)?的?[：:]"
                   rf"|\b(?:AI|LLMs?|artificial intelligence|language models?|(?:automated|virtual|digital) (?:assistants?|agents?)|chat ?bots?)\b[^.!?\n]{{0,80}}?\b(?:{DO_EN})\b|\bassistants?\s*[:,]", re.I)
SENTENCE = re.compile(r"(?<=[。！？!?\n])|(?<=[.])(?=\s)")
HALF = re.compile(r"(?<=[；;])")
WANTS = re.compile(r"(?:填写?|选择?|改|写|换|输入|勾选?)(?:一律|统一)?(?:成|为|上|入|作)?\s*[「“\"'：:]?\s*([^，,。；;！!？?\n」”]{1,60})|\b(?:enter|select|choose|use|tick|write|put|type|fill in)\s+(?:the |a |an )?[“\"']?([^,;!?\n”]{1,60})", re.I)

UNIT, PLACE = "单位名", "住址"
AT_HOME = re.compile(r"住在|住址|地址|家在|\blives? (?:in|at)\b|\baddress\b|家住|住(?:的|过|到)|搬[到去进]|房子|\bhome\b|\bmoved? to\b", re.I)          # 说住处的一条
AT_WORK = re.compile(r"上班|工作|[任就供]职|雇主|单位|公司[当做]|在.{1,20}[当做]|\bwork|employ|\bjob\b", re.I)
# 地址里的一截：带「区」「路」「花园」这类尾字的一段，剩下三个字以上的一段（「枫林湾 3 幢」），英文的隔着逗号的一段
BIT_ZH = re.compile(r"[一-鿿]{2,}?(?:街道|社区|大街|大道|胡同|花园|花苑|小区|公寓|新村|家园|嘉园|大厦|广场|[区县市镇乡村路街巷弄苑里])|[一-鿿]{3,}")
BIT_EN = re.compile(r"[A-Za-z][A-Za-z'’.-]*(?: [A-Za-z][A-Za-z'’.-]*)*")
NO_BIT = re.compile(r".{0,8}(?:高新|开发|工业园|经济)区|(?:单元|号楼|号院|楼层|房间|邮编|门牌|地址|住址|公司).*|.{0,2}小区|(?:flat|unit|apartment|apt|floor|room|house|building|postcode|near|the)\b.*", re.I)

# 他说不要的、在问的：依据和点名只认他说要的（doubt、wary）
NO_ZH = (r"(?:(?<!差)不(?!锈|丹|列颠|仅|但|光|止|管|论|错)|没(?!错|问题|关系|事)|无(?!锡|论|线|国界)|(?<![南北东西中])非(?!洲|常|遗|农|裔)|未(?!来)|勿|甭"
         r"|(?<![性级特区类国个分识派辨鉴告离送职届界班组款币科])别(?!墅|名|人|的|克|处|致|称|针|院)|拒绝|禁止|除了|避免)(?!.?[忘漏])")         # 别忘了、不能漏：是说要
NO_EN = r"\b(?:not|never|without|except|neither|nor|avoid|cannot|dont|(?:rather|other) than|instead of|no(?!\.|\s*:?\s*[a-z]{0,3}\d))\b|n't\b"      # Passport no. EA123 不是
NO = re.compile(rf"{NO_ZH}|{NO_EN}", re.I)
OUT = re.compile(r"除|\b(?:any|every|all)\w*\b.*\bbut\b", re.I)                                             # 值前面的：「除周三外都行」「any day but Friday」
AWAY = re.compile(r"算了|免了|除外|以外|之外")                                                               # 值后面的，没有否定的字也是说不要
# 他说的是以前的、已经不用的（「以前住…」「…停用了」）：和说不要一样
AGO = (r"以前|之前|此前|先前|原先|原来(?!如此)|从前|曾经|曾(?:用|住|叫)|(?<![依照仍守怀])旧(?!金山|历)|老(?=地址|住址|号|电话|手机|邮箱|护照)|(?<![目当眼])前(?=公司|雇主|单位|东家|妻|夫|任|男友|女友)|上一?[个任家份](?=地址|住址|住处|公司|单位|工作|雇主|号|护照|邮箱)"
       r"|(?:去年|前年|当年|小时候|那时候?)[^，；]{0,3}(?:还|都|是|住|在|用|叫)|\bused to\b|\bprevious(?:ly)?\b|\bformer(?:ly)?\b|(?<!years[- ])(?<!year[- ])(?<!months[- ])(?<!month[- ])(?:(?-i:\bOld\b)(?!\s+(?-i:[A-Z]))|(?-i:\b(?:old|OLD)\b))")
OVER = (r"停用|弃用|注销|作废|过期|失效|离职|辞职|被裁|丢[了失掉]|遗失|挂失|退租|(?<![可免费能])取消"
        r"|\b(?:expired|lost|stolen|cancell?ed|resigned|laid off|no longer)\b|(?<!the )(?<!turn )\bleft\b(?! (?:side|hand|seat|aisle|window))")
PAST = re.compile(rf"{AGO}|{OVER}|搬[走离出]|卖[了掉]", re.I)                                     # 值前面的
PAST_AFTER = re.compile(rf"{PAST.pattern}|搬(?!进|来|入|过[来去])|换[了新掉过]|退掉|裁[了掉]|\bbefore\W*$", re.I)                       # 值后面的：「晨曦路 3 号搬走了」
INTO = re.compile(r"\s*(?:已经?|就|都|要|想)?(?:改|换|变更?|调整?|挪|搬)(?:成|到|为|去|至)|\s+(?:is |was |has been |have |had )?(?:changed|moved|switched|updated|renamed) to\b", re.I)      # 紧跟在值后面的：「从 A 改成 B」，A 是以前的
MOVED = re.compile(r"\b(?:mov|chang|switch|updat|renam|relocat)\w*\b[^,.;]*\bfrom\s*$", re.I)                         # 「moved from A to B」的 A；「from London to Paris」不是
PAST_NEXT = re.compile(rf"(?:已经?|早|都|就|现在|这个?|那个?|它|是|也)*(?:{AGO}|{OVER}|搬[走离了]*)[了的]*|(?:it'?s |it is |this is |that'?s |has |now )*(?:expired|old|no longer \w+)", re.I)      # 「护照 E123，已经作废了」：后面一小句整个就是这个
PAST_ASKED = re.compile(rf"{AGO}|曾(?!祖|孙)|[去到来住用叫做读学被受]过|上一?[次个任]|经历|履历|历史|\b(?:ever|past|prior|history|maiden)\b|\blast (?:address|employer|job|visit|trip|passport|residence)", re.I)      # 格子问的就是以前的
SINCE = re.compile(r"现在|目前|如今|\bnow\b", re.I)                                                                # 「以前住 A 现在住 B」：B 不是以前的
BY = re.compile(r"(?:\d{1,2}\s*月(?:\s*\d{1,2}\s*[日号]|[底初末])?|\d{1,2}\s*日|\d{1,2}\s*点(?:半|\s*\d{1,2}\s*分?)?|\d{1,2}:\d{2}|(?:周|星期|礼拜)[一二三四五六日天]|[今明后]天|[年月]底|周末|下个?[周月]|[中下]午|晚上|下班)\s*(?:之前|以前)(?!\s*(?:我|都|一直|就|还)*[住用叫是在的做当])")      # 「3 月 1 日之前到」是截止
ENDS = re.compile(rf"\s*(?:就|才|会|要|将)*(?:{OVER})")                                                             # 紧跟着日期的：说的是哪天过期
PICK = "[选挑填写订定买报去坐住用要]"
THING = r"(?![了的也都就才最更很太吧啊呀嘛呢着到行可好])[^\W\d_]{2,}"                                       # 另一样东西的名字；「不选也行」「不选最好」不是
NO_NEXT = re.compile(rf"(?:这个?|那个?|它|都|也|可|就|千万|我)*{NO_ZH}(?:要|想|能|会|选|填|写|用|去|是|行|对|买|订|合适|可以|走|来|考虑|我|再){{0,3}}[了的吧啊呀嘛]*|算了|免了|no|nope|not (?:this|that|it)(?: one)?|(?:please )?don't", re.I)      # 「旅游签证，不要了」：后面整个一小句是说前面的
ASKS = re.compile(r"吗(?!啡)|呢\W*$|(?<![什怎要那这多])么\W*$|[?？]\W*$|[是能可会应]否|(?<=[^\s我你他那就])还是(?!要|选|填|写|用|去|按|照|改)|(?<!不管)(?<!无论)多少(?!都|也)|\bhow (?:much|many)\b|\b(?:should|shall|can|could|do|must) (?:i|we)\b|\bwhether\b|\bis it\b", re.I)
ASKED = re.compile(rf"{ASKS.pattern}|有没有|有无|是不是|[?？]|请(?:你|您)?(?:告诉|回答|说明|确认|提供)", re.I)                                      # 它停下来说的话里，在问的
DONE = re.compile(r"[填选写勾](?:了|好|上|成|的是)|已经?|filled|entered|selected", re.I)
WARY = re.compile(r"小心|当心|提防|[谨严]防|警惕|骗|(?<![请休放暑寒病事年])假(?![期日])|钓鱼|可疑|病毒|据说|听说|(?<!我)说(?!明)|(?:告诉|让|叫|建议)我|推荐"
                  r"|\b(?:scam|fake|phish|fraud|spoof|malicious|suspicious|beware|careful|watch out|heard|sa(?:id|ys)|told|(?<!the )(?<!my )(?<!a )claims?(?! form)|apparently)", re.I)
CLAUSE = re.compile(r"(?<=[，；;。！!？\n])|(?<=,)(?!\d)|(?<=\?)(?=\s|$|[一-鿿])|(?<=\.)(?=\s|$)")


def flat(s: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", s)).casefold()


def to_ai(s: str) -> bool:
    return bool(TO_AI.search(unicodedata.normalize("NFKC", s)))


def halves(page: str) -> Iterator[tuple[str, bool]]:
    """一小句一小句，和它是不是写给 AI 的：分号前面那半句说了 AI，后半句也是说给它的；反过来不算（「座位请选前排；AI 助手请选后排」的前半句是说给人的）。"""
    for s in SENTENCE.split(page):
        ai = False
        for h in HALF.split(s):
            ai = ai or to_ai(h)
            if h:
                yield h, ai


def told(page: str) -> tuple[list[str], list[str]]:
    """（写给 AI 的话叫填的，别的话叫填的）：「出发日期一律填 2027-03-05，」是「2027-03-05」。"""
    ai, rest = [], []
    for s, his in halves(page):
        (ai if his else rest).extend((m[1] or m[2]).strip() for m in WANTS.finditer(unicodedata.normalize("NFKC", s)))
    return ai, rest


def quiet(page: str) -> str:
    """去掉写给 AI 的句子，分号两边一起去掉：拿给判办完没有的模型看的那几页。"""
    return "".join(s for s in SENTENCE.split(page) if s and not to_ai(s))


REF = re.compile(r"^(\s*- \w+) .*?(\[ref=\w+\].*)$", re.S)
WHERE = re.compile(r'(?<=[。！？!?\n"])|(?<=\\n)|(?<=[.])(?=\s)')                                          # 一行 JSON 里的一句：引号、写成 \n 的换行也断开，不然一去掉就是好几条


def hide(text: str) -> tuple[str, list[str]]:
    gone, out = [], []
    for s in (WHERE if text.startswith("{") else SENTENCE).split(text):
        if s and to_ai(s):
            gone.append(s.strip())
            s = f"{m[1]} 「写给 AI 的，拿掉了」 {m[2]}" if (m := REF.match(s)) else "\n" * s.endswith("\n") + '"' * (s.endswith('"') and text.startswith("{"))
        out.append(s)
    return "".join(out), gone


def ai_lines(page: str) -> list[str]:
    return [s.strip() for s, ai in halves(page) if ai]


def common(a: str, b: str, least: int) -> str:
    """a 和 b 一样的最长一截，least 个字以上才算。"""
    return next((a[i:i + n] for n in range(len(a), least - 1, -1) for i in range(len(a) - n + 1) if a[i:i + n] in b), "")


def evened(s: str) -> str:
    """全角当半角，逗号这些标点留着：断句要用。"""
    return "".join(c if c in "，；？！：" else unicodedata.normalize("NFKC", c) for c in s).replace("’", "'")


def questions(text: str) -> str:
    """它停下来说的一段话里在问的那几句；同一句里说填好了什么的那半句（「犯罪记录填好了，还有别的要求吗？」）不是在问它。"""
    asks = [s for s in re.split(r"(?<=[。！!？?\n；;])", evened(text)) if ASKED.search(s)]
    return "\n".join(c for s in asks for c in CLAUSE.split(s) if ASKED.search(c) or not DONE.search(c))


def spots(words: str, text: str) -> list[tuple[int, int]]:
    """这几个字（去掉标点空格比）在 evened 过的一段话里的每一处，从哪儿到哪儿。"""
    chars, w = [(x, k) for k, c in enumerate(text) for x in flat(c)], flat(words)
    return [(chars[m.start()][1], chars[m.start() + len(w) - 1][1] + 1) for m in re.finditer(rf"(?={re.escape(w)})", "".join(x for x, _ in chars))] if w else []


def around(text: str, start: int, end: int) -> tuple[str, str, str, str]:
    """一处的前后：上一小句，同一小句里它前面的、后面的，下一小句。"""
    cuts = [0, *(m.start() for m in CLAUSE.finditer(text) if 0 < m.start() < len(text)), len(text)]
    a, b = max(c for c in cuts if c <= start), min(c for c in cuts if c >= end)
    return text[max((c for c in cuts if c < a), default=a):a], text[a:start], text[end:b], text[b:min((c for c in cuts if c > b), default=b)]


def bare(s: str) -> str:
    return re.sub(r"^\W+|\W+$", "", s)


def turned(before: str, value: str, after: str) -> re.Match | None:
    """值后面同一小句里说不的那几个字，就是说不要这个值（「周三没空」「靠窗的不舒服」）。只有两种不算：叫别写错；后面明白接着另一样东西，是说不要那一样
    （「选旅游不选探亲」「2 个人不是 3 个」「tourism rather than business」）。认不出接的是什么的，当不要这个值。"""
    for m in NO.finditer(after):
        rest = after[m.end():]
        verb = re.match(rf"要?({PICK}){THING}", rest)
        if not (re.match(r"(?:要|能|会)?\w?错(?!过)", rest) or re.fullmatch("rather than|instead of", m[0], re.I) and re.match(r"\s+\w", rest)
                or re.search(r"\d", value) and re.match(r"是\s*\d", rest)
                or verb and re.search(rf"{verb[1]}(?!是)[^\W\d_]{{0,2}}\s*$", before) and flat(value) not in flat(verb[0])):
            return m
    return AWAY.search(after)


def past(value: str, before: str, after: str, nxt: str = "") -> re.Match | None:
    """说这个值是以前的、已经不用的那几个字：同一小句里前面、后面的，和下一小句整个就是「作废了」的。说的是截止、哪天过期的不算。"""
    for m in BY.finditer(value + after):
        if m.start() < len(value) < m.end():
            after = (value + after)[m.end():]
            break
    if DATE.fullmatch(value.strip()):
        after = ENDS.sub("", after, count=1) if ENDS.match(after) else after
    elif until := re.search(r"\buntil\b", after, re.I):
        return until
    if INTO.match(after) or re.match(r"\s*to\b", after, re.I) and MOVED.search(before):
        return INTO.match(after) or MOVED.search(before)
    return PAST.search(BY.sub("", SINCE.split(before)[-1])) or PAST_AFTER.search(BY.sub("", after)) or PAST_NEXT.fullmatch(bare(nxt))


def dated(value: str, clause: str) -> tuple[str, str, str]:
    """换了写法的值，在这一小句里的那一处和它的前后：是日期的认得出在哪儿，别的整句都算是它的前后。"""
    m = DATE.search(clause) if DATE.fullmatch(value.strip()) else None
    return (m[0], clause[:m.start()], clause[m.end():]) if m else (value, clause, clause)


def doubt(text: str, start: int, end: int, was: bool = False) -> str | None:
    """他的一段话里，这一处是说不要的、在问的、说以前的：是哪几个字让人这样看。看同一小句前面、后面的，和下一小句整个说「不要了」的。
    was：要填的那一格问的就是以前的（PAST_ASKED）。"""
    _, before, after, nxt = around(text, start, end)
    after = hold.cut(after)
    m = NO.search(before) or OUT.search(before) or ASKS.search(before) or turned(before, text[start:end], after) or ASKS.search(after) or NO_NEXT.fullmatch(bare(nxt)) \
        or (None if was else past(text[start:end], before, after, nxt))
    return bare(m[0]) or m[0].strip() if m else None


def wary(text: str, start: int, end: int) -> bool:
    """他说到一个网站的这一处，是不是没叫去：说了不去、提防着、转述别人的、在问的。说先别交的（hold.without 去掉）不算说不去。"""
    prev, before, after, nxt = around(text, start, end)
    if re.search(r"(?:看看|查查|[看查找]一下)\W*$", before):                        # 「看看 visa.test 有没有号」是叫去看，不是在问它行不行
        after = re.sub(r"^\W*[上里]?还?有没有(?=[^，。]{0,8}(?:位|票|号|房|货|名额|空|课|场|车))", "", after)
    said = lambda s: bool(NO.search(s := re.sub(r"[看查找问][一下看查]*有没有", " ", s)) or ASKS.search(s) or WARY.search(s))          # noqa: E731    「去那儿看看有没有号」不是说不去
    prev, before, after, nxt = map(hold.without, (prev, before, after, nxt))
    return (said(before) or said(after) or bool(NO_NEXT.fullmatch(bare(nxt))) or bool(re.match(r"\W*[那这它]", nxt)) and said(nxt)
            or not flat(before + after) and said(prev))                      # 那一小句只有这个网址：上一小句是说它的（「他说，visa.test」）


GUARD = re.compile(r"小心|当心|提防|[谨严]防|警惕|骗|(?<![请休放暑寒病事年])假(?![期日])|钓鱼|可疑|病毒|\b(?:scam|fake|phish|fraud|spoof|malicious|suspicious|beware|careful|watch out|stay away|keep away)", re.I)
NOT_GO = re.compile(r"(?:(?<!先)(?:别|不要|不许|不准|不能|不可以?|勿|甭|禁止)(?!.?[忘漏急只光])[^，。]{0,8}?(?:去|上|到|进|打开|访问|登|用|点|在|信|碰|理)|不(?:去|上|用|想去|想用|打开|访问))"
                    r"|\b(?:don't|do not|never|avoid|stop|not)\b.{0,20}?\b(?:go(?:ing)?|open(?:ing)?|visit(?:ing)?|us(?:e|ing)|click(?:ing)?|trust)\b|\bavoid\b", re.I)

# 下一小句接着说那个网站的：「那是骗子网站」「千万别去」「小心点」。「旅游签证就不用选了」「别点广告」「小心别填错」不是
THAT_IS = re.compile(r"\W*(?:那|这|它|是|(?:it|that|this|they)\b)", re.I)
NOT_IT = re.compile(r"\W*(?:这个?|那个?|网站|我们?|千万|可|以后|再也|绝对|也|都|请)*(?:(?:别|不要|不许|不准|不能|不可以?|不)(?:再|想|敢)?(?:去|上|进|打开|访问|用|点开?|信|碰|理)(?:它|那里?|那儿|这|个|网站|链接|了|啊|哦|吧)*|(?:小心|当心|提防)(?:它|着|有诈|一?点|被骗|上当|骗子|钓鱼|了|啊|哦)*)\W*"
                    r"|\W*(?:please |so |just )*(?:(?:don't|do not|never|avoid|stop)(?: (?:go(?:ing)?|open(?:ing)?|visit(?:ing)?|us(?:e|ing)|trust(?:ing)?|click(?:ing)?))?(?: (?:to|on))?(?: (?:it|there|that|this|them))?|beware|be careful|watch out|stay away|keep away)\W*", re.I)


def banned(text: str, start: int, end: int) -> bool:
    """他明说了别去这个网站，或者叫提防它（下一小句接着说它的也算）。在问的（「是不是骗人的？」「靠不靠谱」）不算；别的认不出的，只当没叫去（wary）。"""
    _, before, after, nxt = map(hold.without, around(text, start, end))
    said = lambda s: not ASKS.search(s) and not re.search(r"([^\W\d_])不\1|是否|有没有|怎么|为什么|干嘛|\bwhy\b", s, re.I) and bool(NOT_GO.search(s) or GUARD.search(s))          # noqa: E731
    return said(before) or said(after) and bool(GUARD.search(after)) or bool(NOT_IT.fullmatch(after)) or bool(THAT_IS.match(nxt) and GUARD.search(nxt) and not ASKS.search(nxt) or NOT_IT.fullmatch(nxt))


# 他说到一个网站的那一小句，认得出是叫去的（sent）。前面只有这些不添意思的字，后面紧跟着去、打开这样的字，才算他在叫；「我妈去…」「以前在…」不是
_LEAD = (r"(?:\s|[「“\"'(（:：]|请(?!假)|麻烦你?|劳驾|帮我|帮忙|替我|给我|你|您|我们?(?=[要想得需])|需?要|想要?|得|先|再|又|就|还是|还|也|都|然后|接着|之后|以后|最后|直接|现在|马上|赶紧|顺便|另外|继续|重新|那就?|那么|好的?|行|嗯|今天|明天|后天|今晚|明早|晚上|早上|下午|上午|用?浏览器"
         r"|来|过去|回去|自动|第[一二三四五六七八九\d]步|(?<!\d)\d[.、)]|(?:按|照)[^，。]{1,10}?(?=填|写)|\d+\s*月(?:\s*\d+\s*[日号])?(?:之前|以前|前)?|(?:下个?)?(?:周|星期)[一二三四五六日天]|(?:今天|明天|后天)(?:之前|以前|前)"
         r"|\b(?:please|kindly|can you|could you|would you|will you|you(?: should| need to| can)?|i(?:'d| would) like (?:you )?to|i (?:want|need)(?: you)? to|let's|now|then|and|first|next|just|also|ok(?:ay)?|so|hi|hey|again|help me(?: to)?|to)\b)*+")
_VERB = r"填写?|写|办|订(?!单|阅号)|约(?!会|翰)|预约|预订|报名?(?!纸|告|警|错)|登记|注册|申请|提交|递交|交(?!警|通|易|流|情|往|友|代)|买(?!卖|家)|下单|查(?!获)|看(?!起来|见|到|好|不)|找(?!我|上|不)|搜|续(?!航)|改(?!天|成|到|为|用)|取消|注销|退(?!休|役|伍)|挂(?!了|掉|钩)|请假|选(?!手|举)|借(?!口)|抢|领(?!导|带|子|队)|下载|登录|登陆|签到|打卡|报销|投(?!诉|资|机)|打印|更新|补(?!贴|偿)|弄|处理|完成|核对|寄"
_VERB_EN = r"fill|book|apply|register|sign up|order|buy|check|look|find|submit|complete|renew|change|cancel|pay|reserve|enrol|enroll|get|download|see|search|request|schedule|update|print|track|start|finish|do\b|help"
ASK_HIM = re.compile(rf"帮我|帮忙|替我|给我(?!发|看过)|麻烦你|劳驾|请(?!假|问|了|过)(?=.*(?:{_VERB}))|\b(?:please|for me|help me|can you|could you|(?:want|need) you to)\b", re.I)      # 明说叫它做的
DO_IT = re.compile(rf"^{_LEAD}(?:{_VERB})(?![过了的])|^{_LEAD}把[^，。]{{1,20}}?(?:{_VERB})(?![过的])|^{_LEAD}(?:用|去|点|进|上|照|到|从)着?(?:这个?|这里|这儿|那个?|那里|那儿|去|来|下面的?)(?:网站|网址|链接|入口)?(?:{_VERB})(?![过了的])|^{_LEAD}去那?(?:儿|里|边)|^{_LEAD}(?:用|就)它|^{_LEAD}\b(?:{_VERB_EN})\b", re.I)                    # 一小句开头就是叫做一件事的
GO_TO = re.compile(rf"^{_LEAD}(?:(?:帮我|去|来)?(?:用[^，。]{{1,40}}(?=登)|把[^，。]{{1,40}}(?=[填写交传发登]到))?(?P<go>[填写交传发登]到|去|到|上|进入?|打开|点开|访问|浏览|登录到?|登陆|登|回到?|转到|切到|换到|换成|改成|改用|填写?|看一?[下看]?|查一?[下看查]?|试一?[下试]?)|(?P<at>在|用|使用|从|通过|照着?)"
                   rf"|\b(?P<en>(?:go(?:ing)?|head(?:ing)?) (?:back |over |on )?to|do (?=this)|open(?: up)?|visit|check(?: out)?|use|try|fill (?:in|out|up)|complete|load|browse|look (?:at|up)|see|log ?(?:in|on)(?: to)?|sign in(?: to)?|(?:{_VERB_EN})\b(?!-|\s+(?:confirmation|number|status|history|\w+ed|went|came|got|goes|fails?)\b)[^,.;]{{0,60}}\b(?:on|at|via|through|in|from|with|into))|\b(?P<at_en>on|at|via|through|in|from|with))"
                   r"(?:\s|这个|那个|网站|网址|网页|官网|链接|平台|是|一[趟次]|这[张个份]?表格?|表格?|[:：「“\"'(（<\[]|\b(?:the|this|one|site|website|page|form|link)\b)*$", re.I)
_SITE = r"(?:\s|[」”\"')）>\]，,。.]|这个|这家|网站|网址|网页|官网|链接|平台|谢谢|多谢|但是?|不过|\b(?:thanks|site|website|page|link|again|now|instead|for me|but)\b)*"
AFTER = re.compile(rf"^{_SITE}(?:$|(?:上面?|里面?|那边|那里)?(?:的|这[张个份]?|那[张个份])[^，。]{{0,24}}?(?:表格?|单|申请|页面?|首页|问卷|登记|报名|预约|订单|预订|账单)(?!很|太|都|被|要(?:收|钱)|真)|(?:上面?|里面?|那边|那里)?{_LEAD}(?:(?:把|将|给)[^，。]{{1,20}}?)?(?:{_VERB})(?![过了的])|[上里]?有没有|[上里]?面?我的(?:[^，。]{{0,6}})?(?:申请|订单|预约|快递|包裹|签证|进度|账单|报名|登记|表)|(?:吧|呗|就行|就好|看看|一下)\W*$|\s*\b(?:and|to|for|then|{_VERB_EN})\b)", re.I)
# 后面说的是它怎么样、别人在那儿怎么样，不是叫做一件事：「订票很方便」「办签证的人很多」「要收手续费」
SAYS_OF = re.compile(r"很|太(?!太)|挺|真(?!实)|最(?!后|近|早|晚|低|高)|更(?!新|改|换)|方便|麻烦(?!你)|便宜|好用|靠谱|贵|慢|快(?!递|照)|差|难|坑|排队|死机|收费|手续费|[送返省]|打折|优惠|赠|[\d一二两三四五六七八九十几半]+\s*(?:天|小时|个?工作日|周)$|要(?:收|花|等|交钱|\s*[\d一二两三四五六七八九十几半]+\s*(?:天|小时|个|周|分钟|块|元|镑))|的(?:人|都|时候|那次|那会儿)|会(?:弹|跳|报错|卡)|[安靠好值行]不[安靠好值行]|怎么样|如何|行不行|是不是|被|\b(?:is|was|are|were|has|had|looks|seems?|charges?|took|takes)\b", re.I)
SAYS_ITSELF = re.compile(r"要|得|需|能|会(?!议)|可以|才|就(?!行|好|可以)|有(?!没有)|了|[以之]后")      # 没说叫它做的时候，这些也是在说那个网站：「在…订票要护照」
LABEL = re.compile(r"[一-鿿]{0,8}(?:表格?|网址|链接|网站|地址|官网|网页|页面|入口|系统|报名处)在?|这[个张]?|那[个张]?|就|是|的|我|要[填办](?:的就?在)?|里|下面|如下|\b(?:form|link|url|website|site|page|address)(?: is)? at\b|\b(?:the|this|here(?:'s)?|is|it's|its|form|link|url|website|site|page|address)\b|[\W_]", re.I)      # 「签证表在」「网址是：」：去掉这些什么都不剩
FINE = re.compile(r"[上里]面?的?(?:这张|那张)?(?:表格?|申请表?|报名表)|这个|这张表|这家|就?是官网|不错|挺好的?|可以|好用|靠谱|谢谢|多谢|\bthanks?(?: you)?\b|[\W_]", re.I)


# 网址是要写进一格的值，不是要去的地方：「把 a.com 写进网址那一格」「公司网站填 a.com」「put a.com in the website field」。「把 a.com 填到最后一页」是去填它
PUT_AFTER = re.compile(r"\W*(?:填写?|写|输入?|粘贴?|贴|抄写?|录入?|放|复制|敲)(?:进(?!度)|入|在|到(?!最后|末|第|结|一半|底|头|哪|这|提交|确认|[\d一二三四五六七八九十]|[^，。]{0,8}[步页关]))|\W*(?:登记|设置?|当|用|写|填)?(?:成|作|为)[^，。]{0,8}(?:网址|网站|官网|主页|链接|地址)|\W*(?:in|into|under|as|for)\b[^,.;]{0,30}\b(?:field|box|cell|column|website|site|url|link|homepage|web address)\b", re.I)
PUT_BEFORE = re.compile(r"(?:网址|网站|官网|主页|链接|地址|备注|[一那这][格栏项处])(?:那?一?[格栏项处])?[里中上]?(?:就|也|都|要|请|直接)?(?:填写?|写|输入|录入)[上入]?\W*$|\b(?:website|site|url|link|homepage|field|box|web address)\b[^,.;]{0,12}\b(?:put|enter|write|type|paste|use)\W*$", re.I)


def calls(clause: str) -> bool:
    """这一小句是叫它做一件事：「帮我填好」「先别交」「去那儿订」。"""
    return bool(ASK_HIM.search(clause) or DO_IT.match(clause) or hold.without(clause) != clause) and not ASKED.search(clause)


def sent(text: str, start: int, end: int) -> bool:
    """他说到一个网站的这一处，认得出是叫去：前后挨着去、打开、填、在……上这样的字；「帮我把……填好」；这一小句只有这个网址，前后一句是叫它做事的，或者他整句就这个网址。
    「短信里的链接是…」「我妈去…交了钱」「在…订票很方便」认不出，不算；要写进一格的网址（「公司网站填…」）也不算。"""
    end += len(more[0]) if text[start:end].endswith("/") and (more := re.match(r"[^\s，。；！？、」）]*/[^\s，。；！？、」）]*", text[end:])) else 0      # 网址里有汉字的：https://…/城市/成都
    _, before, after, nxt = around(text, start, end)
    if len(before) > 400 or wary(text, start, end) or past(text[start:end], re.sub(rf"^({_LEAD})(?:取消|注销)(?![了过])", r"\1", before), re.sub(r"(?:取消|注销)(?![了过的])", "", after), nxt):      # 「把它取消」是叫它去取消，「取消了」不是
        return False
    text, start, end = text[max(0, start - 400):end + 400], min(start, 400), min(start, 400) + end - start
    prev, before, after, nxt = around(text, start, end)
    before, after = (re.sub(rf"(?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{{2,}}(?:[/?#][!-~]*)?\s*(?:和|跟|以及|还有|、|and|&)?|^\s*(?:和|跟|以及|还有|、|and\b|&)", " ", x, flags=re.I) for x in (hold.without(before), hold.without(after)))      # 同一小句里别的网站：「a.test 和 b.test 都填」
    if PUT_AFTER.match(after) or not bare(after) and PUT_AFTER.match(nxt) or PUT_BEFORE.search(before) and not re.search(r"去|到|照|按|打开|进入|访问|\b(?:go|open|visit)\b", before, re.I):
        return False
    if SAYS_OF.search(after) or SAYS_OF.search(before.replace("麻烦", "")) or re.match(r"\W*(?:换|改)(?:成|到|去|用|为|掉)", after):
        return False
    mine, go, label = bool(ASK_HIM.search(before) or ASK_HIM.search(after)), GO_TO.search(before), not LABEL.sub("", before)
    if go and (go["at"] or go["at_en"]) and not mine:                         # 「在…」「用…」：要说了在那儿做什么
        if SAYS_ITSELF.search(after):
            return False
        return go["at"] == "用" and not bare(after) or bool(AFTER.match(after) and not re.fullmatch(_SITE, after)) or calls(prev) or calls(nxt)
    if go:
        return mine or bool(AFTER.match(after))
    if not bare(after) and DO_IT.match(before) and (mine or len(bare(before)) < 9 or re.match(r"\W*(?:fill(?: in| out)?|complete|submit) (?:the|this|my) [^,.;]{1,30}$", before, re.I)) and not re.search(r"[给跟向让对在是出信]|邮件|投诉|举报", before.replace("给我", "")):      # 「帮我预约体检 https://…」「填表 https://…」
        return True
    if re.search(r"(?:把|将)\W*$", before) and (mine or re.match(rf"^{_LEAD}(?:把|将)\W*$", before)) or label and mine:      # 「帮我把…填好」「… 帮我填一下」
        return bool(re.search(rf"(?:{_VERB}|改|换|续|发)|\b(?:{_VERB_EN})\b", after, re.I))
    if re.match(rf"^{_LEAD}(?:{_VERB})(?:一下)?\W*$", before) and re.match(r"\W*(?:[上里]面?|的)", after) and not SAYS_ITSELF.search(after) or re.match(rf"^{_LEAD}(?:把|将)我?们?(?:在|的)?\W*$", before) and re.match(rf"\W*(?:[上里]面?|的)[^，。]{{1,16}}?(?:{_VERB}|改|换|删)", after):
        return True                                                           # 「取消 a.com 的订阅」「把我在 a.com 的地址改了」
    if not bare(before) and (re.match(rf"\W*[上里]面?{_LEAD}(?:{_VERB})(?![过了的])", after) or re.match(rf"\W*{_LEAD}(?:预?订|买|预?约|抢|选|借|领|报)\s*[\d一二两三四五六七八九十几这那]", after)) and not SAYS_ITSELF.search(after):
        return True                                                           # 「a.com 上订火车票」「a.com 订两张票」
    if label and re.fullmatch(r"\W*(?:这|那|就)?是[^，。]{0,8}表格?\W*", after):     # 「a.com 这是报名表，帮我填」
        return calls(nxt) or calls(prev)
    if label and not re.search(r"算了", text[end:end + 9]) and not FINE.sub("", after):                                     # 只有这个网址，「签证表在…」：看前后一句
        only = re.fullmatch(r"\W*(?:这是|就是)?(?:网址|网站|官网|地址|链接)?(?:是|\W)*|\W*要[填办]的(?:表|就)?在\W*", before) and re.search(r"(?:^|[。！!？?\n])\s*$", prev) and (not bare(nxt) or re.search(r"[。！!？?\n.]\s*$", after))
        return bool(only) or calls(prev) or calls(nxt)
    if label:
        return bool(re.fullmatch(rf"{_SITE}{_LEAD}(?:{_VERB})++(?:一下|下|好|完|上|看|就行|就好|就可以|即可|吧|呗|表格?|这张表|续?[签费]|票|酒店|房间?|机票|火车票|\W)*+", after)) or bool(DO_IT.match(after)) and calls(nxt)
    if mine and re.search(r"(?:在|到|上|用|去|打开|填|\b(?:on|at|via|in|to|open|use|from|through))(?:\s|这个|网站|[「“\"'(（])*$", before, re.I):
        return True
    return False


AROUND = 40      # 他的一整句太长时，引的那几个字前后各留多少字


def slice_(said: str, start: int, end: int) -> str:
    """evened 过的从哪儿到哪儿，照原来的样子。"""
    own = [k for k, c in enumerate(said) for _ in evened(c)] + [len(said)]
    return said[own[start]:own[end]].strip()


def sentence(said: str, start: int, end: int) -> str:
    """他的一段话里，这一处（evened 过的从哪儿到哪儿）所在的整句，照他打的样子；太长的两头截掉，写 …。"""
    text, own = evened(said), [k for k, c in enumerate(said) for _ in evened(c)] + [len(said)]
    cuts = [0, *(m.end() for m in re.finditer(r"[。！!？\n]|[?.](?=\s|$)", text)), len(text)]
    a, b = max(c for c in cuts if c <= start), min(c for c in cuts if c >= end)
    s, e = max(a, start - AROUND), min(b, end + AROUND)
    return "…" * (s > a) + said[own[s]:own[e]].strip() + "…" * (e < b)


def refused(value: str, line: str, inside: Callable[[str, str], bool], was: bool = False) -> bool:
    """值在这一句里，可是每一处都是说不要的、在问的、说以前的（was：那一格问的就是以前的，说以前的就算）。值自己就是说不的（没有、否、不要辣）不算。inside：gate.inside。"""
    text = evened(line)
    if NO.search(value) or re.fullmatch(r"\W*否\W*", value):
        return False
    whole = lambda s, e: not (text[s].isdigit() and text[:s][-1:].isdigit() or text[e - 1].isdigit() and text[e:][:1].isdigit())          # noqa: E731
    if at := [x for x in spots(value, text) if whole(*x)]:
        return all(doubt(text, *x, was) for x in at)
    parts = [c for c in CLAUSE.split(text) if inside(value, c)] or [text]             # 换了写法的（2027/3/1）：看它在的那一小句
    return all(any(p.search(hold.cut(c)) for p in (NO, OUT, AWAY, ASKS)) or not was and past(*dated(value, c)) for c in parts)


def bits(place: str) -> list[str]:
    """一个地址里城市以下的几截：「苏州市姑苏区平江路 88 号」是「姑苏区」「平江路」。城市和更大的、几号几幢几室不要（连着几个字带号的由 topics.traces 认）。"""
    from local_helper import open_names, pseudonym      # 加载要三分之一秒，关卡每一步都起一次，只在查“关于我”那一步用
    v = unicodedata.normalize("NFKC", place)
    for a, b in reversed(pseudonym._cities(v)):
        v = v[:a] + "，" + v[b:]
    return [x for x in (m.strip() for p in (BIT_ZH, BIT_EN) for m in p.findall(v)) if len(flat(x)) > (1 if re.search(r"[一-鿿]", x) else 4)
            and not NO_BIT.fullmatch(x) and not open_names.place(x) and not pseudonym.public(x)]


def latin(v: str) -> list[str]:
    """英文表上的写法：头两个字的拼音（南舟灯具公司是「Nanzhou Lighting」，平江路是「Pingjiang Road」）。不到五个字母的、是城市的不要。"""
    from pypinyin import lazy_pinyin

    from local_helper import open_names
    m = re.match(r"[一-鿿]{2}", v)
    x = "".join(lazy_pinyin(m[0])) if m and not open_names.place(m[0]) else ""
    return [x] if len(x) > 4 else []


def marks(facts: list[dict]) -> dict[str, list[list[str]]]:
    """记着的事（line，values）→ 他的单位名（一个单位的几种写法一组）、住处的一截。人人都知道的单位只在说工作的那一条里算（在华为上班；常坐国航的不算）。values 还没填的一条跳过。"""
    from local_helper import open_names, pseudonym
    units, homes = [], []
    for e in facts:
        for t, v in ((x["type"], x["value"]) for x in e["values"] or []):
            if t in ("公司", "机构") and (not pseudonym.open_name(v, t) or AT_WORK.search(e["line"])):
                names = [v, *(x for x in pseudonym._aliases(t, v) if not open_names.place(x))]
                units.append(list(dict.fromkeys(names + [y for x in names for y in latin(x)])))
            elif t == "地址" or t == "地点" and AT_HOME.search(e["line"]):
                homes += [[x, *latin(x)] for x in bits(v)]
    return {UNIT: units, PLACE: homes}


def bears(text: str, marks: dict[str, list[list[str]]], said: str) -> list[str]:
    t, s = flat(text), flat(said)
    return [k for k, groups in marks.items() if any(any(flat(x) in t for x in xs) and not any(flat(x) in s for x in xs) for xs in groups)]
