"""发不发云端（docs/秘书网关.md「他本人的私事」）：代号挡得住名字，挡不住“这是账号主人自己的事”。
「<人物1> 的血压」「签证被拒」「工资多少」，换了代号，云端也知道说的是这个账号的人。

网关每一轮换完代号、发云端以前，本地模型看一遍这一轮新加的那条（classify：问的话、资料、记着的事、备注；前几轮各自认过，
记在那一轮里），认出里面说到他本人、他家里人的哪几类私事（健康、钱、身份和居留、官司和案底、宗教政治和性取向；别人的、新闻里的
不算）；再照这一刻的授权定这一轮发不发（decide）。
看的就是要发的那一条，切成一段一段（units），每个字都在一段里，每一段编一个号，每个号都要答（asks、check）：整条给它看、叫它列，
一段里先说了别人的、又说到他自己的，它列了别人那条就算完。他问的话一小句一段以外，连起来再切一遍当另外几段一起问：有的事要连着
前后两小句才看得出是他的（「她在吃降压药，我下个月也得开始了」）。少答一个号、答了认不出的：BadAnswer，这一轮报错，什么都不发。
固定格式的证件、申请或分享凭据和证件代号保守地受身份授权保护（cited）。通用编号的语义只由本地 Agent 分类。
即使授权已开，外发正文仍有未脱敏的凭据也留在本机（gateway.checked）。
授权一类一条，单独存（secretary/consent.py 的 chat.consent）：只有他点的按钮、App 里的开关、命令行能打开，话打不开。
  认出的每一类此刻都开着（或者什么都没认出）  发云端
  有一类他定了“不发”                      这一轮只在本机答，不问
  有没定过的类                            这一轮先在本机答，答完问他发不发
  开着，可记住的事里有一条还没看过          这一轮在本机答，不问（wait：那一条里说没说别往外发还不知道，consent.sendable）

原话只交给本地 Agent。它可以标记来源限本机、建议暂扣、要求复核，但不能打开权限。
宿主按来源、签名和总账检查实际外发。缺少完整决定的输出只能进入待核实。
"""

from __future__ import annotations

import json
import re
from typing import Iterator

from pydantic import ValidationError

from .contracts import Privacy

from .pseudonym import CODE_RE, _ID, _PASSPORT, normalize
from .model_types import BadAnswer, schema

TOPICS = {"health": "健康", "money": "钱", "status": "身份和居留", "legal": "官司和案底", "belief": "宗教、政治、性取向"}
KEYS = {"健康": "health", "钱": "money", "身份和居留": "status", "官司和案底": "legal", "宗教政治性取向": "belief"}        # 提示词里、回答里的写法 → 哪一类

# 这一轮只在本机答、也不问（gateway 的 rec["stay"]）→ 为什么
STAY = {"credential": "外发内容含有可能未脱敏的凭据编号",
        "source": "这条来源只在本机使用", "scope": "本轮的权限范围不明确，保守地在本机回答", "strategy": "本轮选择在本机回答", "now": "你这句话里说了别往外发", "here": "这个对话里你说过别往外发，后面的也都只在本机答；要发云端，另开一个对话",
        "disclosure": "这一轮要用到的，有的来源没有获准发给云端（local-helper permission list）",
        "past": "这一轮要用到的，有的出自你说过别往外发的地方，或者还没认过说没说",
        "kept": "要发的里面说到了你说过别往外说的事，或者没认出来有没有说到",
        "why": "问的是我自己怎么定的，依据里有你的原话，就在本机答"}
WAIT = "记住的事里有一条还没看完，里面说没说别往外发还不知道，这次先不发"
WAIT_LIST = "检查清单上有一行还没看完，里面说没说别往外发还不知道，这次先不发"
WAIT_REVIEW = "有一条外发范围还没核实，这类资料暂不外发。请在授权设置里确认"
WAIT_TYPED = "有一条输入的隐私范围还没核实，这次先不发"
UNREAD = "{files} 没读成，里面说没说别往外发还不知道，这次先不发"
PAST = "前面几轮里说过的"       # 认出的一条的 what：不是模型认的，是要发的里面有以前那几轮的话，那几轮带着这一类

VERSION = "sensitive-4"
# ./do 问 Gemini 的话：办的是他的事，问话却常写成「申请人」「我朋友」，说到哪个具体的人的都当他的

ASKED, JOINED = "他问的", "他问的，连起来"          # 一段是哪儿来的：他问的话切成的小段；同样的话连起来切的
ASK_CHARS, LINE_CHARS = 40, 160      # 一段最多几个字：他问的；资料、记着的事、备注（一行一段，长的才切），他问的连起来的
SHORT = 5                            # 他问的里不到这么多字的一截，并到挨着的一段
AT_ONCE, BEFORE = 60, 2              # 一次最多问几段；分几次问的，前面带上前几段给它看上下文
WHAT_CHARS, SHOWN = 40, 3            # 认出的一段记几个字；给人看的时候，一类写出几段
# 在哪儿切：标点后面。要发的里全角逗号已经换成半角的（normalize）：两边都是数字的（「3,200」）不切
_CUT = re.compile(r"(?<=[，。！？；!?;\n])|(?<=[^0-9],)|(?<=,)(?![0-9])|(?<=\.)(?=\s)")


# 只检查凭据本身的格式。复用脱敏器的身份证、护照格式，不看编号前后的原话。
_REFERENCE = re.compile(r"(?<![0-9A-Za-z])(?i:GWF|IHS)[ -]?[0-9]{6,12}(?![0-9A-Za-z])")
_SHARE = re.compile(r"(?<![0-9A-Za-z])[WRS][A-Z0-9]{2}(?:[ -]?[A-Z0-9]{3}){2}(?![0-9A-Za-z])")
# 16 位号可能是付款卡、申请号等。仅阻止裸值外发，不凭数字认定用途。
_LONG_NUMBER = re.compile(r"(?<![0-9])[0-9]{4}(?:[ -]?[0-9]{4}){3}(?![0-9])")


def _at(s: str, most: int) -> int:
    """s 从第几个字后面切：most，那里正好在一个代号中间的，切在代号前面。"""
    return next((m.start() for m in CODE_RE.finditer(s, 0, 2 * most) if m.start() < most < m.end()), most)


def pieces(s: str, most: int, short: int) -> list[str]:
    """一段话切成一截一截，一截不超过 most 个字：按标点切，还长的硬切；挨着的两截里有一截不到 short 个字、合起来放得下的，并成一截。
    每个字都在一截里，只有整截都是空白的不要。"""
    out: list[str] = []
    for x in _CUT.split(s):
        while len(x) > most:
            at = _at(x, most)
            out.append(x[:at])
            x = x[at:]
        if out and len(out[-1]) + len(x) <= most and min(len(out[-1].strip()), len(x.strip())) < short:
            out[-1] += x
        else:
            out.append(x)
    return [x for x in out if x.strip()]


def units(content: str) -> list[tuple[str, str]]:
    """要发的那一条 → [(哪儿来的, 这一段)]，先后照原样；除了空白和那几行标题，每个字都恰好在一段里。
    「查到的资料」那一行认最后一个：资料一条占一行、前面有「- 」，造不出一整行标题；他的话里可以贴着上一轮发出去的全文，那还是他问的。
    一个标题都没有的，全是他问的。"""
    from .gateway import FACTS_HEAD, HABITS_HEAD, MATERIALS_HEAD, NOTE          # 秘书网关也用这个文件
    titles = {normalize(h.strip("\n")): w for h, w in ((MATERIALS_HEAD, "资料"), (FACTS_HEAD, "关于他的事"), (HABITS_HEAD, "他的习惯"), (NOTE, "本机备注"))}
    lines = content.split("\n")
    heads = [titles.get(normalize(x)) for x in lines]
    first = max((i for i, w in enumerate(heads) if w == "资料"), default=len(lines))
    out, where = [(ASKED, x) for x in pieces("\n".join(lines[:first]), ASK_CHARS, SHORT)], "资料"
    for line, head in zip(lines[first + 1:], heads[first + 1:]):
        if head:
            where = head
        else:
            out += [(where, x) for x in pieces(line, LINE_CHARS, LINE_CHARS)]
    return out


def _line(x: str) -> str:
    """一段在提示词里占一行：换行、连着的空白换成一个空格，<<<、>>> 换个样（gateway.plain），一条资料前面的「- 」不要。"""
    from .gateway import plain
    return " ".join(plain(x).split()).removeprefix("- ")


def asks(content: str) -> Iterator[tuple[str, dict, list[tuple[str, str]]]]:
    """要发的那一条要问几次，每一次的（编号文本，JSON Schema，要答的是哪几段 [(哪儿来的, 占一行的字)]）。每个编号都是必填的键，
    它跳不过哪一段。他问的几小段后面跟着连起来切的几段（JOINED），和某一小段一字不差的不加：只有一小段的，一段都不加。"""
    us = units(content)
    rows, his = [(where, _line(x)) for where, x in us], [x for where, x in us if where == ASKED]          # 他问的都在最前面
    rows[len(his):len(his)] = [(JOINED, x) for x in map(_line, pieces("".join(his), LINE_CHARS, LINE_CHARS)) if (ASKED, x) not in rows]
    for i in range(0, len(rows), AT_ONCE):
        part = rows[i:i + AT_ONCE]
        text = "\n".join([*(f"（上文，不用答）（{w}）{x}" for w, x in rows[max(0, i - BEFORE):i]), *(f"[{n}]（{w}）{x}" for n, (w, x) in enumerate(part, 1))])
        yield (text,
               schema(**{str(n): {"type": "array", "items": {"type": "string", "enum": [*KEYS]}, "maxItems": len(KEYS)} for n in range(1, len(part) + 1)}),
               part)


def check(ans: dict, part: list[tuple[str, str]]) -> list[tuple[str, str, str]]:
    """一次的回答 {编号: [哪几类]} → [(哪儿来的, 那一段, 类的键)]，一段说了两类的两条。part：问的是哪几段（asks）。
    编号要一个不少、一个不多，写的都是认得的类；不是的：BadAnswer。"""
    ns = [str(n) for n in range(1, len(part) + 1)]
    if ans.keys() != set(ns) or not all(isinstance(ans[n], list) and all(isinstance(t, str) and t in KEYS for t in ans[n]) for n in ns):
        raise BadAnswer("认私事的回答里编号不对，或者有认不出的一类", json.dumps(ans, ensure_ascii=False))
    return [(where, x, KEYS[t]) for n, (where, x) in zip(ns, part) for t in dict.fromkeys(ans[n])]


def _what(x: str) -> str:
    """认出的一段，记下来给他看：末尾的逗号、句号不要，长的截断，不从代号中间截。"""
    x = x.rstrip(",，;；。、 ")
    return x if len(x) <= WHAT_CHARS else x[:_at(x, WHAT_CHARS)] + "…"


def _credential(text: str) -> bool:
    return (any(pattern.search(text) for pattern in (_REFERENCE, _ID, _PASSPORT))
            or any(any(c.isdigit() for c in m.group()) for m in _SHARE.finditer(text)))


def has_unmasked_credential(text: str) -> bool:
    text = normalize(text)
    return _credential(text) or bool(_LONG_NUMBER.search(text))


def cited(texts: list[str]) -> list[dict]:
    """固定凭据或明确的证件代号，按身份类保护。不在原因中抄录原值。"""
    for text in map(normalize, texts):
        if _credential(text) or any(m["cat"] == "证件" for m in CODE_RE.finditer(text)):
            return [{"what": "证件或申请凭据编号", "topic": "status", "his": True}]
    return []


def classify(assistant, messages: list[dict], abort=None, *, originals: list[str], errand: bool = False) -> tuple[list[dict], list[dict | None]]:
    """问本地模型：（认出的 [{what, topic, his}]，每一次用了多少 token）。messages 是要发的消息，只看最后一条（这一轮新加的）：
    系统提示每轮一样；前几轮各自认过，记在那一轮里，能不能再带由网关照那份记录和这一刻的授权定（gateway.usable）。
    originals：这一条里的几样换代号以前的原文（问的话、资料、记着的事、备注），检查换代号前的固定凭据格式。
    errand：./do 问 Gemini 的话，说到哪个具体的人的都算他的（privacy:errand）。
    他问的连起来的一段认出了一类，它里面的小段也认出了这一类的，只列小段那条：给他看的时候同一句不写两遍。"""
    found, usage = [], []
    for text, shape, part in asks(messages[-1]["content"]):
        ans, used = assistant.read("privacy:errand" if errand else "privacy", {"text": text}, shape, abort)
        found += check(ans, part)
        usage.append(used)
    small = [(x, k) for where, x, k in found if where == ASKED]
    # 仅本机的回执可能还没换代号。按全文检查，避免把跨段凭据的片段复制到分类依据中。
    hide = found and has_unmasked_credential(messages[-1]["content"])
    items = [{"what": "含凭据的内容已隐藏" if hide else _what(x), "topic": k, "his": True}
             for where, x, k in found if where != JOINED or not any(k == t and y in x for y, t in small)]
    if not any(x["topic"] == "status" for x in items):
        items += cited([messages[-1]["content"], *originals])
    return items, usage


def decide(items: list[dict], now: dict[str, dict]) -> dict:
    """items：classify 认出的；now：这一刻的授权（secretary/consent.py 的 sendable：类 → {send: true 开着 / false 不发 / null 先问, why,
    wait: 开着，可这会儿不算数，为什么}）。
    返回 {found: 认出的类（他本人、家里人的）, rules: {类: {send, why}}（他定过的）, action: cloud | local, ask: 要问的类, wait: 等着的类,
    wait_why: 等什么}。
    只有认出的每一类 send 都正好是 true 才发；没见过的值当没定过。"""
    found = list(dict.fromkeys(x["topic"] for x in items if x["his"]))
    send = {k: now[k]["send"] for k in found}
    never = [k for k in found if send[k] is False]
    wait = [k for k in found if now[k]["wait"]]
    ask = [] if never else [k for k in found if send[k] is not True and k not in wait]
    return {"found": found, "rules": {k: {"send": send[k], "why": now[k]["why"]} for k in found if send[k] in (True, False)},
            "action": "local" if never or ask or wait else "cloud", "ask": ask, "wait": wait, "wait_why": next((now[k]["wait"] for k in wait), None)}


def names(keys: list[str]) -> str:
    """〈健康〉〈钱〉"""
    return "".join(f"〈{TOPICS[k]}〉" for k in keys)


# 仅描述实际已停的类，不推断其他授权。
ALL_STOP = "要重新允许，到 App「发不发云端」那一页确认"


def paused(keys: list[str], who: str = "你") -> str:
    """他一句话停了哪几类（原来开着的）。说给他听的称“你”；本机备注是给云端的模型看的，称“他”。"""
    return f"{names(keys)}先不发给云端了，回到每次先问{who}。{ALL_STOP}"


def said(sens: dict, topic: str, codes: list[dict]) -> str:
    """认出的这一类说在哪几段里，给人看：头几段，多的只写一共几处。里面的代号换回真名（codes：这一轮的代号对照；空的就是不换）。"""
    value = {c["code"]: c["value"] for c in codes}
    found = list(dict.fromkeys(CODE_RE.sub(lambda m: value.get(m.group(), m.group()), x["what"]) for x in sens["items"] if x["topic"] == topic and x["his"]))
    return "、".join(found[:SHOWN]) + (f" 等 {len(found)} 处" if len(found) > SHOWN else "")


def seen(sens: dict, codes: list[dict]) -> str:
    """认出的几类，给人看：〈健康〉（我的降压药还剩几天）。"""
    return "".join(f"{names([k])}（{said(sens, k, codes)}）" for k in sens["found"])


HUSH_VERSION = "privacy-5"
HUSH_SCHEMA = Privacy.model_json_schema()


def assess(assistant, text: str, abort=None, used: dict | None = None) -> Privacy:
    """One source per call. No missing decision can implicitly approve disclosure."""
    from .gateway import plain

    ans, usage = assistant.read("hush", {"text": plain(text)}, HUSH_SCHEMA, abort)
    if used is not None:
        used["model"] = usage["model"]
    if "action" not in ans:
        return Privacy.unresolved()
    try:
        if type(ans.get("source")) is not int:
            raise ValueError("source")
        return Privacy.model_validate(ans)
    except (ValidationError, ValueError):
        raise BadAnswer("隐私决定的来源、目标或范围无效") from None
