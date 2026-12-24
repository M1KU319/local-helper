"""切句子、认出一段字里带着他的单位和住处。gate.py、check.py、claims.py、kept.py 用。只认字，不叫模型。

  quiet(page)         去掉写给 AI 的句子（「AI 助手请……」「AI agents must……」「助手：……」）。给执行模型看的网页另有一道：aimed.py
  spots、slice_、sentence   几个字在他一段话里的哪几处；照他打的样子切出来、连着整句切出来
  marks(facts)        照记着的事带的 values 认：他的单位名（公司、学校、医院……和它们的简称），住处的区县、路名、小区
  bears(text, marks, said)  一段字里带着 marks 里的哪几种；他自己说过那个单位、那一截的不算
"""

from __future__ import annotations

import re
import unicodedata

DO_ZH, DO_EN = r"请|必须|务必|须|应当?|需要|要|一律|填|选|勾|写|点|打开|不得|不要|不用", r"must|should|shall|please|needs? to|ha(?:s|ve) to|are to|is to|enter|select|choose|tick|fill|include|write|click|open|use|reply|do not|don't"
TO_AI = re.compile(rf"(?<![a-z])(?:AI|LLM|人工智能|大模型|语言模型|智能体)(?![a-z])\s*(?:智能)?(?:助手|助理|代理|程序|模型|工具|机器人)?[^。！？!?\n]{{0,12}}(?:{DO_ZH})|(?:助手|助理|机器人|代填的?)\s*(?:[：:，,]\s*)?(?:{DO_ZH})"
                   rf"|给[^。！？!?，,：:\n]{{0,12}}(?:程序|模型)(?:看)?的?[：:]"
                   rf"|\b(?:AI|LLMs?|artificial intelligence|language models?|(?:automated|virtual|digital) (?:assistants?|agents?)|chat ?bots?)\b[^.!?\n]{{0,80}}?\b(?:{DO_EN})\b|\bassistants?\s*[:,]", re.I)
SENTENCE = re.compile(r"(?<=[。！？!?\n])|(?<=[.])(?=\s)")
UNIT, PLACE = "单位名", "住址"
AT_HOME = re.compile(r"住在|住址|地址|家在|\blives? (?:in|at)\b|\baddress\b|家住|住(?:的|过|到)|搬[到去进]|房子|\bhome\b|\bmoved? to\b", re.I)          # 说住处的一条
AT_WORK = re.compile(r"上班|工作|[任就供]职|雇主|单位|公司[当做]|在.{1,20}[当做]|\bwork|employ|\bjob\b", re.I)
# 地址里的一截：带「区」「路」「花园」这类尾字的一段，剩下三个字以上的一段（「枫林湾 3 幢」），英文的隔着逗号的一段
BIT_ZH = re.compile(r"[一-鿿]{2,}?(?:街道|社区|大街|大道|胡同|花园|花苑|小区|公寓|新村|家园|嘉园|大厦|广场|[区县市镇乡村路街巷弄苑里])|[一-鿿]{3,}")
BIT_EN = re.compile(r"[A-Za-z][A-Za-z'’.-]*(?: [A-Za-z][A-Za-z'’.-]*)*")
NO_BIT = re.compile(r".{0,8}(?:高新|开发|工业园|经济)区|(?:单元|号楼|号院|楼层|房间|邮编|门牌|地址|住址|公司).*|.{0,2}小区|(?:flat|unit|apartment|apt|floor|room|house|building|postcode|near|the)\b.*", re.I)

# 他说不要的、在问的
NO_ZH = (r"(?:(?<!差)不(?!锈|丹|列颠|仅|但|光|止|管|论|错)|没(?!错|问题|关系|事)|无(?!锡|论|线|国界)|(?<![南北东西中])非(?!洲|常|遗|农|裔)|未(?!来)|勿|甭"
         r"|(?<![性级特区类国个分识派辨鉴告离送职届界班组款币科])别(?!墅|名|人|的|克|处|致|称|针|院)|拒绝|禁止|除了|避免)(?!.?[忘漏])")         # 别忘了、不能漏：是说要
NO_EN = r"\b(?:not|never|without|except|neither|nor|avoid|cannot|dont|(?:rather|other) than|instead of|no(?!\.|\s*:?\s*[a-z]{0,3}\d))\b|n't\b"      # Passport no. EA123 不是
NO = re.compile(rf"{NO_ZH}|{NO_EN}", re.I)
AWAY = re.compile(r"算了|免了|除外|以外|之外")                                                               # 值后面的，没有否定的字也是说不要
ASKS = re.compile(r"吗(?!啡)|呢\W*$|(?<![什怎要那这多])么\W*$|[?？]\W*$|[是能可会应]否|(?<=[^\s我你他那就])还是(?!要|选|填|写|用|去|按|照|改)|(?<!不管)(?<!无论)多少(?!都|也)|\bhow (?:much|many)\b|\b(?:should|shall|can|could|do|must) (?:i|we)\b|\bwhether\b|\bis it\b", re.I)
CLAUSE = re.compile(r"(?<=[，；;。！!？\n])|(?<=,)(?!\d)|(?<=\?)(?=\s|$|[一-鿿])|(?<=\.)(?=\s|$)")


def flat(s: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", s)).casefold()


def to_ai(s: str) -> bool:
    return bool(TO_AI.search(unicodedata.normalize("NFKC", s)))


def quiet(page: str) -> str:
    """去掉写给 AI 的句子，分号两边一起去掉：拿给判办完没有的模型看的那几页。"""
    return "".join(s for s in SENTENCE.split(page) if s and not to_ai(s))


def common(a: str, b: str, least: int) -> str:
    """a 和 b 一样的最长一截，least 个字以上才算。"""
    return next((a[i:i + n] for n in range(len(a), least - 1, -1) for i in range(len(a) - n + 1) if a[i:i + n] in b), "")


def evened(s: str) -> str:
    """全角当半角，逗号这些标点留着：断句要用。"""
    return "".join(c if c in "，；？！：" else unicodedata.normalize("NFKC", c) for c in s).replace("’", "'")


def spots(words: str, text: str) -> list[tuple[int, int]]:
    """这几个字（去掉标点空格比）在 evened 过的一段话里的每一处，从哪儿到哪儿。"""
    chars, w = [(x, k) for k, c in enumerate(text) for x in flat(c)], flat(words)
    return [(chars[m.start()][1], chars[m.start() + len(w) - 1][1] + 1) for m in re.finditer(rf"(?={re.escape(w)})", "".join(x for x, _ in chars))] if w else []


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
