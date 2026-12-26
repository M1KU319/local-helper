"""隐私出处比对、手写偏好分句和称谓归一化。动作和目标均由 Agent 提供。"""

from __future__ import annotations

import re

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
    那几个字都在也算（「明天的药晚点吃」）；去掉以后只剩一个字的（「还书」「叫车」），整个写在他话里也算。宁可多认一次。"""
    said, mine, whole = core(text), core(line), phrase.norm(line)
    return len(whole) > 1 and whole in phrase.norm(text) or bool(pairs(said) & pairs(mine)) or len("".join(mine)) in (2, 3) and set("".join(mine)) <= set("".join(said))


def _bits(x: str) -> set[str]:
    """一句里的两个字两个字、英文词、一串一串的数。"""
    return pairs(core(x)) | set(re.findall(r"\d{2,}", phrase.flat(x)))


def lent(new: str, said: str, other: str) -> bool:
    """本机模型写出来的一句（new）里，有没有他没说（said）、别的一条（other）里有的字：两个字连着一样、一个一样的英文词、一串一样的数。
    给它看着别的几条，它会把那里的字补进来（他说「那件事下周给信」，它写「青栎公司下周给信」）：有就也出自那一条（consent.py「出处」），宁可多算。"""
    return bool((_bits(new) - _bits(said)) & _bits(other))


_ENDS = re.compile(r"[，。；！？;?\n]|,(?!\d)|\.(?=\s|$)|(?<![0-9A-Za-z])!")            # 一段到这里为止（「1,200」「3.5」「Abc123!」里的不算）
FULL = re.compile(r"[。！？!?\n]|\.(?=\s|$)")                                          # 一整句到这里为止
_EDGE = " \t\r\u3000:：,，、"
# 照他原话记的一句，开头只是引出它的、只是指着它的字：「对了，」「两件事：」「东西吗？」「这个：」。「这个月」「还有三天」不是
_OPENING = re.compile(r"(?:(?:另外(?![一两几的])|对了|顺带|顺便)[\s，,：:、。]*+|"
                      r"(?:还有|点|(?:[这那]|[一两二三四五几0-9]{1,2})?(?:个|条|点|件)?(?:东西|事情|事儿?)|[这那][个条件些]|个|如下|以下|内容)[吗呢吧啊是]?(?:\s*[，,：:、。；;？?！!]+\s*|\s+|$))++")
_THAT_ONE = re.compile(r"^([\u4e00-\u9fff]{1,8}?)的?[这那][条个件]事?(?=[\s，,：:])")             # 「停车那条：」


def opened(line: str) -> str:
    """照他原话记的一句（一截），去掉开头只是引出它的字（_OPENING）；「停车那条：换到 C4」里只去掉「那条」：说的是什么要留着。"""
    m = _OPENING.match(line)
    return _THAT_ONE.sub(r"\1", line[m.end():] if m else line, count=1).strip(_EDGE)


_SAID_ON = re.compile(r"(?<!\s)(?:\s*+（\s*[0-9]{4}\s*年\s*[0-9]{1,2}\s*月\s*[0-9]{1,2}\s*日(?:说的|起|起不是了)\s*）)+\s*$")


def undated(line: str) -> str:
    """去掉 dated 加的那一截，和从哪天起、从哪天起不是了的那一截（period.py）。"""
    return _SAID_ON.sub("", line)


# ───────────── 手写规则和习惯提议中的称谓 ─────────────

SOMEONE = re.compile(r"(?<![其吉])(?:他|她|它)们?(?![人乡])|那个?人|对方|(?<![a-z])(?:he|she|they|him|her|them|his|hers|their)(?![a-z])", re.I)       # 单独拿出来，不知道是谁
_SURNAME = ("[王李张刘陈杨黄赵周吴徐孙马朱胡郭何林罗高梁郑谢宋唐许韩冯邓曹彭曾肖田董袁潘蒋蔡余杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱江尹薛闫段雷侯龙史陶"
            "黎贺顾毛郝龚邵万钱严覃武戴莫孔汤尤]")
# 别的人的称呼
PEOPLE = re.compile("妈|爸|爹|母亲|父亲|父母|哥哥|姐姐|弟弟|妹妹|(?:我|表|堂|大|二|三|小)[哥姐弟妹]|老婆|老公|媳妇|妻子|丈夫|爱人|对象|[男女]友|孩子|儿子|女儿|宝宝|闺女|爷爷|奶奶|外公|外婆|"
                    "姥姥|姥爷|公公|婆婆|岳父|岳母|舅舅?|姑姑|姨|叔|伯[父母伯]|婶|嫂|外甥|侄[子女]|亲戚|家人|老板|领导|同事|客户|老师|导师|医生|大夫|护士|房东|朋友|同学|室友|邻居|师傅|快递员|客人|经理|"
                    f"助理|先生|女士|司机|律师|中介|(?<!养)[小老阿]{_SURNAME}|{_SURNAME}(?:总|哥|姐|工(?![作资具程人业厂地]))|"
                    "(?<![a-z])(?:mum|mom|mother|dad|father|wife|husband|son|daughter|brother|sister|boss|landlord|landlady|flatmate|roommate|housemate|friend|colleague|teacher|doctor|neighbou?r|"
                    "partner|girlfriend|boyfriend|manager|aunt|uncle|cousin|grandma|grandpa)s?(?![a-z])", re.I)
_I = re.compile("我|咱|(?<![a-z])(?:i|my|me|mine|we|our|ours)(?![a-z])", re.I)
_KIN = re.compile(f"(?:(?:我|咱)们?的?|(?<![a-z])(?:my|our) )(?=[哥姐弟妹]|{PEOPLE.pattern})", re.I)               # 「我姐」：说的不是他自己


def clauses_at(text: str) -> list[tuple[int, int]]:
    """他的话里的一小句一小句，各从哪到哪。"""
    at = [0, *(m.end() for m in _ENDS.finditer(text)), len(text)]
    return [(a, b) for a, b in zip(at, at[1:]) if text[a:b].strip()]


_KINS = {"妈": "母亲|老妈|妈|mum|mom|mother", "爸": "父亲|老爸|老爹|爸|爹|dad|father", "老婆": "老婆|妻子|太|媳妇|wife", "老公": "老公|丈夫|husband", "哥": "哥|大哥", "姐": "姐|大姐",
         "外婆": "外婆|姥", "外公": "外公|姥爷"}


def kin(who: str) -> str:
    """同一个人的几种叫法写成一种：「我妈」「妈妈」「母亲」都是「妈」。认不得的照原样。"""
    x = re.sub(r"^(?:(?:我|咱)们?的?|(?:my|our)\s*)|的$", "", who.lower())
    x = re.sub(r"^([\u4e00-\u9fff])\1$", r"\1", x)
    return next((k for k, v in _KINS.items() if re.fullmatch(v, x)), x)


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
