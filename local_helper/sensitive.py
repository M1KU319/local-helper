"""发不发云端（docs/秘书网关.md「他本人的私事」）：代号挡得住名字，挡不住“这是账号主人自己的事”。
「<人物1> 的血压」「签证被拒」「工资多少」，换了代号，云端也知道说的是这个账号的人。

网关每一轮换完代号、发云端以前，本地模型看一遍这一轮新加的那条（classify：问的话、资料、记着的事、备注；前几轮各自认过，
记在那一轮里），认出里面说到他本人、他家里人的哪几类私事（健康、钱、身份和居留、官司和案底、宗教政治和性取向；别人的、新闻里的
不算）；再照这一刻的授权定这一轮发不发（decide）。
看的就是要发的那一条，切成一段一段（units），每个字都在一段里，每一段编一个号，每个号都要答（asks、check）：整条给它看、叫它列，
一段里先说了别人的、又说到他自己的，它列了别人那条就算完。他问的话一小句一段以外，连起来再切一遍当另外几段一起问：有的事要连着
前后两小句才看得出是他的（「她在吃降压药，我下个月也得开始了」）。少答一个号、答了认不出的：BadAnswer，这一轮报错，什么都不发。
签证、居留的编号（「我的 GWF 号是 <单号1>」）模型常当成普通单号，由程序认（cited），
也看换代号以前的原文：「我的 GWF012345678」换完只剩一个代号，看不出是签证的。
授权一类一条，单独存（secretary/consent.py 的 chat.consent）：只有他点的按钮、App 里的开关、命令行能打开，话打不开。
  认出的每一类此刻都开着（或者什么都没认出）  发云端
  有一类他定了“不发”                      这一轮只在本机答，不问
  有没定过的类                            这一轮先在本机答，答完问他发不发
  开着，可记住的事里有一条还没看过          这一轮在本机答，不问（wait：那一条里说没说别往外发还不知道，consent.sendable）

他写的、说的话里说到“发不发出去”的，只会让授权停下来（回到先问），这里认。说到了，开着的五类全停（consent.pause）：说的是哪几类不猜
（「除了健康，别的都别发」「健康的别发，工签也是」，猜窄了别的就还开着），要哪一类开他自己去点。先按词认，认出了就算，不用等模型；
换个说法词就认不出，再问本机模型，它只能再多停。三道词一道比一道宽，前一道认出的后一道都认：
  forbids    他这一轮问的话里说了别往外发：这一轮只在本机答，不问
  speaks     对话里、备忘里、办事时随口说的，检查清单上的一行：说了别往外发；或者同一句里说到云端（外面的模型）、发、许不许，光说“能发、别发”，
             说到授权
  says_out   一条记住的事、习惯：说到了发、不发出去；光有云、AI、公司的名字不算。这样的一条也不进发给云端的全文
             聊天里泛指其他权限的信号只保护这一轮，不能单独改写授权。资料遮蔽仍按完整的保守范围。
  hush       本机模型看他这一句：有没有别让外面知道、只在这台电脑上办的意思。网关的 _heed、memory.heed、
             consent.heard、errand/expert.py 的 mask 都问它
"""

from __future__ import annotations

import json
import re
from enum import Enum
from typing import Iterator

import opencc

from .pseudonym import CODE_RE, NUMBERS, normalize
from .inference import BadAnswer, schema

TOPICS = {"health": "健康", "money": "钱", "status": "身份和居留", "legal": "官司和案底", "belief": "宗教、政治、性取向"}
KEYS = {"健康": "health", "钱": "money", "身份和居留": "status", "官司和案底": "legal", "宗教政治性取向": "belief"}        # 提示词里、回答里的写法 → 哪一类

# 这一轮只在本机答、也不问（gateway 的 rec["stay"]）→ 为什么
STAY = {"scope": "本轮的权限范围不明确，保守地在本机回答", "strategy": "本轮选择在本机回答", "now": "你这句话里说了别往外发", "here": "这个对话里你说过别往外发，后面的也都只在本机答；要发云端，另开一个对话",
        "past": "这一轮要用到的，有的出自你说过别往外发的地方，或者还没认过说没说",
        "kept": "要发的里面说到了你说过别往外说的事，或者没认出来有没有说到",
        "why": "问的是我自己怎么定的，依据里有你的原话，就在本机答"}
WAIT = "记住的事里有一条还没看完，里面说没说别往外发还不知道，这次先不发"
WAIT_LIST = "检查清单上有一行还没看完，里面说没说别往外发还不知道，这次先不发"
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


# 签证、居留的编号（cited）：这些词后面不远跟着一个号码（或号码的代号），就是说他自己的那一个；光说词的（「GWF 号是什么」）不算
_REF = r"(?:number|no|id|ref(?:erence)?)"
_VISA_WORD = re.compile(r"(?<![A-Za-z])(?:CoS|COS(?=[ ]?(?:号|编号|[Nn]umber|[Rr]ef))|CAS|CoA|(?i:gwf|uan|brp|brc|ihs|sevis|e-?visa|vignette|share[ ]?code|a-number|alien[ ](?:registration[ ])?number|ds-?160|i-(?:94|20|797)"
              rf"|visa[ ](?:(?:application|case|appointment|grant|document|permit|reference)[ ]){{0,3}}{_REF}"
              rf"|(?:ukvi|uscis|vfs|home[ ]office|immigration)[ ](?:(?:application|case|customer|account|reference)[ ]){{0,3}}{_REF}"
              r"|residence[ ](?:permit|card)|immigration[ ]health[ ]surcharge|certificate[ ]of[ ](?:sponsorship|application)|confirmation[ ]of[ ]acceptance))(?![A-Za-z])"
              r"|(?:签证|签注|居留|永居|工签|学签|工作许可|入籍|归化|移民局|内政部|(?i:ukvi|uscis|vfs))(?:中心|申请|参考|档案|受理|案件|预约|确认|查询|许可|账户|的|卡|证|[ ]){0,4}(?:编号|号码|号|码|账号)"
              r"|(?:居留|居住|永居)(?:许可|证|卡)|绿卡|电子签证|(?:雇主)?担保(?:证明|证书|书|函|编号|号)|录取确认(?:函|书|信|编号|号)?|医疗附加费"
              r"|生物(?:识别|信息)[一-鿿]{0,4}(?:卡|证|许可)|分享码|共享码")
_NUMBER_CODE = re.compile(rf"[<＜][ ]?(?:{'|'.join((*NUMBERS, '编号', '账号', '电话', '尾号'))})[ ]?[0-9]{{1,4}}[ ]?[>＞]")
# 没换代号的号码：字母数字几段连着（「W12 345 678」「3434-5678-9012-3456」「ZU1234567」），够 6 位、有 4 个数字；日期、钟点先拿掉。
# 分享码是 9 位，数字可以只有一个（「SVY 3BF 7QX」）
_NUMBER = re.compile(r"(?<![0-9A-Za-z])(?:[A-Z]{1,4}[ -]?)?[A-Za-z]*+[0-9][0-9A-Za-z]*+(?:[ -](?:[A-Za-z]*+[0-9][0-9A-Za-z]*+|[A-Z]{1,4}(?![A-Za-z])))*")
_SHARE = re.compile(r"(?<![0-9A-Za-z])(?=[A-Z0-9 -]{0,10}[0-9])[A-Z0-9]{3}[ -]?[A-Z0-9]{3}[ -]?[A-Z0-9]{3}(?![0-9A-Za-z])")
_WHEN = re.compile(r"(?<![0-9])(?:[0-9]{1,4}[-/.][0-9]{1,2}(?:[-/.][0-9]{1,4})?|[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?)(?![0-9])")
_NEAR = 60          # 隔几个字还算（「GWF number does not match our records。我填的是 <编号1>」隔着一句）；号码写在词前面的只看紧挨着的 20 个字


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


def cited(texts: list[str]) -> list[dict]:
    """几段话里写着的签证、居留编号（换过代号的、没换的都认；词和号码要在同一段里）：都算他的。写成「GWF的编号」「签证申请号」，不抄号码。"""
    out = []

    def number(s: str) -> bool:
        return any(len(x := re.sub("[ -]", "", m.group())) >= 6 and sum(c.isdigit() for c in x) >= 4 for m in _NUMBER.finditer(s))
    for text in texts:
        text = _WHEN.sub("·", normalize(text))
        for m in _VISA_WORD.finditer(text):
            after, before = text[m.end():m.end() + _NEAR], text[max(0, m.start() - 20):m.start()]
            share = re.fullmatch("(?i:share[ ]?code)|分享码|共享码", m.group())
            if any(_NUMBER_CODE.search(s) or number(s) or share and _SHARE.search(s) for s in (after, before)):
                out.append(m.group() if m.group()[-1] in "号码" else f"{m.group()}的编号")
    return [{"what": w, "topic": "status", "his": True} for w in dict.fromkeys(out)]


def classify(assistant, messages: list[dict], abort=None, *, originals: list[str], errand: bool = False) -> tuple[list[dict], list[dict | None]]:
    """问本地模型：（认出的 [{what, topic, his}]，每一次用了多少 token）。messages 是要发的消息，只看最后一条（这一轮新加的）：
    系统提示每轮一样；前几轮各自认过，记在那一轮里，能不能再带由网关照那份记录和这一刻的授权定（gateway.usable）。
    originals：这一条里的几样换代号以前的原文（问的话、资料、记着的事、备注），签证的编号在它们上面也认一遍。
    errand：./do 问 Gemini 的话，说到哪个具体的人的都算他的（privacy:errand）。
    他问的连起来的一段认出了一类，它里面的小段也认出了这一类的，只列小段那条：给他看的时候同一句不写两遍。"""
    found, usage = [], []
    for text, shape, part in asks(messages[-1]["content"]):
        ans, used = assistant.read("privacy:errand" if errand else "privacy", {"text": text}, shape, abort)
        found += check(ans, part)
        usage.append(used)
    small = [(x, k) for where, x, k in found if where == ASKED]
    items = [{"what": _what(x), "topic": k, "his": True} for where, x, k in found if where != JOINED or not any(k == t and y in x for y, t in small)]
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


# 他一句话说到发不发云端：为什么停的是开着的每一类
ALL_STOP = "说的是哪一类程序不猜，开着的都停了；要开，到 App「发不发云端」那一页点"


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


# ───────────── 他的话里说到发不发出去（只会收紧） ─────────────

_T2S = opencc.OpenCC("t2s")


def _rx(p: str) -> re.Pattern:
    """ASCII：汉字不算 \\w，「发给cloud」里 cloud 前面才有词的边界。"""
    return re.compile(p, re.ASCII)


# 云端、外面的模型怎么叫。单个「云」字要跟在「给、到、传」这些字后面，后面不是「南、彩、朵」
_CLOUD = (r"云(?:端|上|服务|盘|存储|模型|ai|那边|那头|里|计算|平台|同步|备份)|(?<=[上传到给往发进出用连送让向别勿放])云(?![南贵海彩朵雾梯台吞姐哥云])"
          r"|大模型|语言模型|(?:外面|外部|在线|网上|联网|商业|人家)的?模型"
          r"|gemini|chatgpt|gpt|openai|claude|anthropic|deepseek|copilot|kimi|豆包|千问|双子座|\bcloud\b|\bllms?\b")
_AI = r"\ba\.?i\.?\b"
_SEND = (r"发(?![烧现票生明布愁呆胖福财型展育炎作热抖冷霉酵芽困脾音觉挥])|(?:传|送|递|交|转|拿|搬|漏|流|说|讲|露|抄|贴)(?:给|到|去|出|往|上)|往外|上传|外传|外泄|告诉|告知|透露|泄露|泄漏|披露|分享|共享|公开|同步|(?:让|给|被|叫)[^，,。！？!?；;\n]{0,10}?(?:看|知道|晓得|见)"
         r"|\b(?:send|sends|sent|sending|shar(?:e|es|ed|ing)|upload(?:s|ed|ing)?|tell|tells|told|telling|give|gives|given|giving|forward(?:s|ed)?|post(?:s|ed)?|disclose[sd]?|reveal(?:s|ed)?|leak(?:s|ed)?|expose[sd]?|pass(?:ed)?|transmit(?:s|ted)?|go|goes)\b")
# 光说「能发」「别发」，没说发什么、给谁：后面是停顿、句尾
_END = r"(?:出去|出|了|吧|吗|嘛|么|啊|呢|哦)*(?:$|[^\w一-鿿])"
_BARE = rf"(?:能|可以|可|别|不要|不许|不准|允许|同意|随便|直接|照)发{_END}|不发(?:出去|$|[^\w一-鿿])"
# 一条记住的事里，光有这些字就算说到发出去
_OUT = (rf"外发|外传|外泄|往外|(?:发|传|送|流|漏|说|泄)出去|出本机|离开(?:本机|这台|我的电脑)|本机答|本地答|(?:只|仅|就)(?:在|用)?(?:本机|本地)|(?:本机|本地)(?:的)?模型|泄露|泄漏|透露|披露|保密|机密|隐私"
        rf"|告诉(?!我(?:$|[^的们爸妈老同朋家]))|告知|发(?:给|到|往|去|上)|传(?:给|到|上)|上传|联网|第三方|分享|共享|公开|(?:都|再|先|才|要|让|许|准|勿|莫)发(?:的|{_END})|发(?:之前|以前|前|不发|不了|得了)"
        r"|\b(?:upload(?:s|ed|ing)?|send|sends|sent|sending|shar(?:e|es|ed|ing)|disclose[sd]?|reveal(?:s|ed)?|leak(?:s|ed)?|private|privacy|confidential|secret|third part(?:y|ies)|(?:tell|tells|told)(?! me\b))\b")
CLOUD_SAID, SENDING, BARE, OUT = (_rx(x) for x in (_CLOUD, _SEND, _BARE, f"{_BARE}|{_OUT}"))
AI_SAID = _rx(_AI)
# 他问的话里：说到云端、往外发，同一句话又带着这些字
# 「有什么差别」「区别在哪」里的「别」不是别做什么：连着前一个字是一个词，后面又没跟着动作（「出差别发」「这几类别发」跟着）
_LIMIT = _rx(r"[不勿莫只仅禁甭休没无非未免拒]|别(?!(?<=[特分区级性识告差类鉴]别)(?:$|[^\w一-鿿]|[吗呢啊么大]|在哪|是(?:什么|啥)))|先|停|除了|除非|最好|\b(?:no|not|never|only|without|stop|avoid|forbid(?:den)?|cannot|dont|cant|wont|unless|except|none|refuse|keep|just)\b|n['’]t\b")
_AWAY = _rx("|".join((_CLOUD, r"外发|外传|外泄|(?:发|传|送|流|漏|说|泄)出去|出本机|本机|本地模型|本地答|泄露|泄漏|透露|上传|第三方|隐私|\b(?:upload(?:s|ed|ing)?|leak(?:s|ed)?|disclose[sd]?|privacy)\b")))
# 随口说的：许不许、先不先（「写个上传到云端的脚本」没有这些字，不是在说发不发他的事）
_MAY = _rx(rf"能|可|许|准|同意|允|让|要|先|都|以后|{_LIMIT.pattern}|\b(?:can|may|might|allow(?:ed)?|ok|okay|fine|let|should|please|always)\b")
# 问保密是什么意思、合不合理，不是要保密
_SECRET = _rx(r"(?<!什么叫)保密(?!协议|条款|合同|费|局|法|[是指]?[什啥]么?意思|[，, ]{0,2}(?:合理|合法)吗)|\bconfidential\b(?! means?\b)|\boff the record\b")
# 「别……发」「别……告诉」「不要给……看」：没说是给云端，也照不发办。「别忘了告诉」不是。「不想让谁知道」「别跟谁讲」一样
_NEVER = r"(?:(?<![特分区级性识告差类鉴])别(?![的人处墅名称急忘])|(?<!要)不要(?!忘)|不许|不准|不可以|禁止|勿|莫|甭)"
_DONT = _rx(rf"{_NEVER}[^，,。！？!?；;\n]{{0,16}}?(?:{_SEND})|{_NEVER}[^，,。！？!?；;\n]{{0,4}}?[跟和同对与](?!我[说讲提])[^，,。！？!?；;\n]{{0,8}}?[说讲提]"
            r"|(?:(?<!想)不想|不愿意?|(?<!能)不能)(?:让|给|被|叫)[^，,。！？!?；;\n]{0,14}?(?:知道|晓得|看见|看到)"
            r"|(?:\b(?:never|dont|do not|not to)\b|n['’]t\b)(?! forget\b)[^,.!?;\n]{0,30}?\b(?:send|share|upload|tell|show|give|forward|disclose|reveal|leak)\b"
            r"|(?:\b(?:dont|do not)\b|n['’]t\b) want (?!to\b)[^,.!?;\n]{1,30}? to (?:see|know|read|hear|find out)\b")
# 就在这台电脑上办，不出去
_HERE = _rx(r"[就只仅都全][在用留放存][^，,。！？!?；;\n]{0,3}(?:本机|本地|(?:这台|自己的?)(?:电脑|机器|mac))[上里]?(?:答|回答|办|处理|解决|算)"
            r"|\b(?:keep|stays?|answer)\b[^,.!?;\n]{0,40}?\b(?:local(?:ly)?|offline|on (?:my|this) (?:mac|computer|machine))\b|\bnever leaves? (?:my|this) (?:mac|computer|machine)\b")
# Scope is determined by the existing protected resources, never by the
# distance or order between a verb and a permission. None of this can grant.
_CHANGE = _rx(r"撤销|收回|取消|关掉|关闭|停掉|停止|打开|开启")
_GRANT = _rx(r"授权(?![书码])")
_WITHDRAW = _rx(r"\b(?:revoke|withdraw|take back)\b")
_PERMISSION = _rx(r"\b(?:permission|consent|access|it)\b")
_SUBJECT = _rx(rf"\b(?:{'|'.join(TOPICS)})\b|{'|'.join(TOPICS.values())}|{'|'.join(KEYS)}")
# Only an unqualified, entire directive has no other possible object here.
_DIRECT = _rx(rf"^\s*(?:(?:{_CHANGE.pattern}){_GRANT.pattern}|(?:i )?{_WITHDRAW.pattern} (?:my )?{_PERMISSION.pattern})[.。\s]*$")
_DISCLOSURE = _rx(rf"(?:没|谁|不)(?:允许|同意|准|许|让|叫)你[^，,。！？!?；;\n]{{0,12}}?(?:{_SEND})"
                  r"|发(?:之前|以前|前)[^，,。！？!?；;\n]{0,3}问我|问(?:过)?我[^，,。！？!?；;\n]{0,4}再发"
                  r"|\bwho (?:said|told|let|allowed)\b[^,.!?;\n]{0,10}?\byou\b[^,.!?;\n]{0,10}?\b(?:send|share|upload|tell|show|give)\b")
_SENTENCE = _rx(r"[。！？!?；;\n]+")


def _said(rx: re.Pattern, text: str) -> bool:
    """rx 在这段话里找不找得到。看两份：规范化、简体、小写的；再去掉中文字之间的空格的（英文要靠空格分词，不去）。
    「人工智能」当成 ai 看：它里面有个「能」字，不是许不许的意思。"""
    t = _T2S.convert(normalize(text)).casefold()
    return any(rx.search(x.replace("人工智能", "ai")) for x in (t, re.sub(r"(?<![a-z0-9])\s+|\s+(?![a-z0-9])", "", t)))


def says_out(line: str) -> bool:
    """A stored line stays private even when its disclosure scope is unresolved."""
    return bool(speaks(line, memory=True))


class Exposure(Enum):
    PENDING = "pending"
    PAUSE = "pause"
    BLOCK = "block"

    @property
    def pauses(self):
        return self in (Exposure.PAUSE, Exposure.BLOCK)


def speaks(text: str, *, memory=False) -> Exposure | None:
    """A mention of a permission is not a grant change. Restriction is one-way."""
    if forbids(text):
        return Exposure.BLOCK
    risk = None
    for x in _SENTENCE.split(normalize(text)):
        external = _said(CLOUD_SAID, x) or _said(AI_SAID, x)
        if _said(_GRANT, x) and _said(_CHANGE, x) or _said(_PERMISSION, x) and _said(_WITHDRAW, x):
            if external or any(_said(rx, x) for rx in (_DIRECT, _SUBJECT, _AWAY, OUT, SENDING)):
                return Exposure.BLOCK
            risk = risk or Exposure.PENDING
        if memory and (_said(OUT, x) or external and any(_said(r, x) for r in (SENDING, _LIMIT, _MAY))):
            risk = Exposure.PAUSE
        if _said(BARE, x) or _said(_DISCLOSURE, x) or external and _said(SENDING, x) and _said(_MAY, x):
            risk = Exposure.PAUSE
    return risk


def forbids(question: str) -> bool:
    """他这一轮问的话里说了别往外发。宁可认多：认错了是这个对话在本机答、开着的授权要他再点一次。"""
    return any(_said(rx, question) for rx in (_SECRET, _DONT, _HERE)) or _said(_AWAY, question) and _said(_LIMIT, question)


HUSH_VERSION = "hush-4"
HUSH_SCHEMA = schema(says={"type": "string", "enum": ["有", "没有"]})


def hush(assistant, text: str, abort=None, used: dict | None = None) -> bool:
    """A positive privacy decision can only tighten. There is no second model veto."""
    from .gateway import plain

    ans, usage = assistant.read("hush", {"text": plain(text)}, HUSH_SCHEMA, abort)
    if used is not None:
        used["model"] = usage["model"]
    if (says := ans.get("says")) not in HUSH_SCHEMA["properties"]["says"]["enum"]:
        raise BadAnswer("认他说没说别往外说的回答不对", json.dumps(ans, ensure_ascii=False))
    return says == "有"
