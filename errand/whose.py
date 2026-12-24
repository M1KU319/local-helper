"""他的一句话里说的是谁：他本人，还是别人（亲属、朋友、房东，「小王的电话」的小王）。

  anyone(text)      说到了哪个别人：他话里的那个称呼，没有是 None
  whose(line, …)    一句里写着这个值的那一小句说的是谁：别人的称呼、他本人（ME）、没说（None）。没主语的一小句跟着同一句里前面的；他点明了写进这一格的（「电话写我妈的 139…」）是 None
  applicant(said)   他说了是替谁办的：那个人的称呼（「帮我妈填这张签证表」）
  same(a, b, …)     两个称呼是不是一个人：妈妈和母亲；有一句说过「老婆叫王芳」，老婆和王芳
  ASKED             格子的名字和它那一组里提到了别人：配偶、联系人、担保人……

健康、犯罪、入境那几样，认不出说的是他本人的弹框问（sides.py）；别的格子照常填，点头的清单里单列一组（gate.fill 记 whose、gate.listing 列）。
"""

from __future__ import annotations

import re
from collections.abc import Callable

from orders import CLAUSE, common, evened, flat

ME = "你自己"
KIN = (r"妈妈|爸爸|母亲|父亲|老婆|老公|妻子|丈夫|太太|爱人|配偶|女朋友|男朋友|儿子|女儿|孩子|哥哥?|弟弟?|姐姐?|妹妹?|爷爷|奶奶|外公|外婆|姥姥|姥爷|岳父|岳母|公公|婆婆"
       r"|\b(?:mother|father|mum|mom|dad|wife|husband|partner|son|daughter|brother|sister|child)\b")
_HIS = r"(?:(?:我|[他她]|用户)的?)?"
_ROLE = r"亲戚|亲属|家人|家属|朋友|同事|同学|同乡|室友|邻居|老板|领导|客户|房东|同伴|旅伴|监护人|中介|客人"
_ROLE_EN = r"(?:friend|colleague|flatmate|roommate|neighbou?r|boss|manager|landlord|landlady|client|spouse|parent|relative|companion|guardian|agent|fianc[ée]e?|girlfriend|boyfriend|uncle|aunt|cousin|grandmother|grandfather)s?"
PRONOUN = re.compile(r"(?<!其)[他她](?!人)|\b(?:he|she|his|her|him|they|their)\b", re.I)
PEOPLE = re.compile(rf"{_HIS}(?:{KIN}|{_ROLE})|(?:我|[他她]|用户)的?(?:[爸妈爷奶哥姐弟妹]|前[妻夫任]|女友|男友)|\b(?:(?:my|his|her|our|the) )?(?:{KIN}|{_ROLE_EN})\b", re.I)
_THING = r"电话|手机|号码|邮箱|邮件|微信|护照|身份证|证件|地址|住址|生日|出生|名字|姓名|单位|公司|学校|国籍|职业|卡号|收入|工资"
_PLAIN = (rf"(?:我自己|我|本人|你|您|用户|[他她]|自己|现在|目前|最新|新|旧|老|常用|平时|以前|之前|原来|上次|上面|刚才|国内|国外|本地|当地|中国|英国|美国|家里?|工作|办公室?|公司|单位|学校|用|说|写|填|住|记着?|要|正确|对|主要|备用|另外|另一?个|这个?|那个?|第[一二]个|上面?|里面?|中文?|英文|拼音|登记|曾用|银行卡?|档案|户口本|表格?|办|签证|报名|注册|登录|租|买|{_THING})*+")
OWNER = re.compile(rf"(?:(?<![^\W\d_])|(?<=[写填用是留]))(?!{_PLAIN}的(?:{_THING}))([^\W\d_]{{1,8}}?)的(?=(?:新|旧|常用)?(?:{_THING}))|\b([A-Z][a-z]+(?: [A-Z][a-z]+)?)'s (?=\w)")      # 「小王的电话」「Tom's email」
SELF = re.compile(rf"(?<![帮给替跟和为找问带陪])我(?!们|的?(?:{KIN}|{_ROLE}|[爸妈爷奶哥姐弟妹]|前[妻夫任]|女友|男友))|本人|\bI\b|\b[Mm]y\b(?! (?:{KIN}|{_ROLE_EN}))")
HIM = re.compile(rf"^\W*(?:用户|[他她])(?!们|的?(?:{KIN}|{_ROLE}|[爸妈爷奶哥姐弟妹儿女夫妻]|前))", re.I)                     # 记着的一条，开头的「他」「用户」就是他本人
WITH = re.compile(r"[和跟带陪给帮替找问为]\s*$|\b(?:with|for|and|to)\s*$", re.I)                                              # 紧挨在前面：说的是跟谁、给谁，不是这一句的主语
WRITE = re.compile(r"(?:写|填|用|留)(?:成|为|上|的是)?\s*$|\b(?:use|put|enter|is)\s*$", re.I)
FOR = re.compile(rf"(?:帮|给|替|为)((?:我的?)?(?:{KIN}|{_ROLE}|[爸妈爷奶哥姐弟妹])|(?!我|他|她|你)[一-鿿]{{2,4}}?)(?=把?(?:填|办|报|申请|订|买|约|预约|预订|注册|续|挂|改签|投))|\b(?:for|on behalf of) ((?:my )?(?:{KIN}|{_ROLE_EN})|[A-Z][a-z]+ [A-Z][a-z]+)\b", re.I)
SAME = [re.compile(p, re.I) for p in (r"妈|母|mother|\bmum|\bmom", r"爸|父|father|\bdad", r"老婆|妻|太太|爱人|配偶|wife|spouse|partner", r"老公|丈夫|爱人|配偶|husband|spouse|partner", r"儿子|孩子|\bson\b|child", r"女儿|孩子|daughter|child",
                                      r"哥|brother", r"弟|brother", r"姐|sister", r"妹|sister", r"爷爷", r"奶奶", r"房东|landlord|landlady", r"女朋友|女友|girlfriend", r"男朋友|男友|boyfriend")]
ASKED = re.compile(rf"{KIN}|{_ROLE}|父|母|子女|孩子|儿童|未成年|伴侣|亲友|同行|联系人|监护|受益|被保|成员|担保|推荐人|证明人|邀请人|介绍人|代理|代办|资助人|介绍信|(?:乘客|旅客|住客|客人)\s*[2-9二三四]"
                   rf"|\b(?:{_ROLE_EN}|emergency|contacts?|next of kin|family|depend[ae]nts?|co-?applicant|children|minors?|referees?|guarantors?|sponsors?|hosts?|witness|(?:guest|passenger|traveller) ?[2-9])\b", re.I)


CITY = re.compile(r"墨西哥|哥伦比亚|哥本哈根|哥斯达|摩洛哥|摩纳哥|多哥|芝加哥|圣地亚哥|马其顿|伯父|师父")                                           # 里面的「哥」不是人


def plain(text: str) -> str:
    return CITY.sub(lambda m: "〇" * len(m[0]), evened(text))


def call(m: re.Match) -> str:
    return next(filter(None, (*m.groups(), m[0]))).strip()


def anyone(text: str) -> str | None:
    text = plain(text)
    m = min((m for p in (PEOPLE, OWNER, PRONOUN) if (m := p.search(text))), key=lambda m: m.start(), default=None)
    return m and call(m)


def subjects(line: str, kept: bool) -> list[tuple[str, str | None, str]]:
    """一句里的每一小句、说的是谁、点明了写进哪一格（「电话写我妈的」的「电话」）。没主语的、用「他」「她」的跟着前面一小句。"""
    who, cell, out = None, "", []
    for x in CLAUSE.split(HIM.sub("我", plain(line)) if kept else plain(line)):
        m = min((m for p in (PEOPLE, OWNER) for m in p.finditer(x) if not WITH.search(x[:m.start()])), key=lambda m: m.start(), default=None)
        if (s := SELF.search(x)) and not (m and m.start() <= s.start()):
            who, cell = ME, ""
        elif m or not kept and who in (None, ME) and (m := PRONOUN.search(x)):
            w = WRITE.search(x[:m.start()])
            who, cell = call(m), x[:w.start()] if w else ""
        out.append((x, who, cell))
    return out


def whose(line: str, words: str, stated: Callable[[str], bool], label: str, where: str, kept: bool) -> str | None:
    """line 里写着这个值的那几小句（stated）说的是谁：别人的称呼、ME、没说（None）；有一小句不是说别人，就不是。推出来的、哪一小句都没有这个值的，看引的那几个字（words）在的几小句。"""
    parts = subjects(line, kept)
    hit = [p for p in parts if stated(p[0])]
    got = [None if cell and common(flat(cell), flat(label), 2) and (not ASKED.search(cell) or ASKED.search(where)) else who
           for x, who, cell in hit or [p for p in parts if flat(p[0]) and (flat(p[0]) in flat(words) or flat(words) in flat(p[0]))]]
    others = [w for w in got if w not in (None, ME)]
    return None if hit and len(others) < len(got) and None in got else others[0] if others and (not hit or len(others) == len(got)) else ME if ME in got else None


def applicant(said: list[str]) -> str | None:
    from local_helper import pseudonym                             # 加载要三分之一秒，真像是在说替谁办的才用得着
    who = [call(m) for t in said for m in FOR.finditer(plain(t))]
    return next((w for w in reversed(who) if PEOPLE.search(w) or not re.match("[一-鿿]", w) or pseudonym._surname_len(w)), None) if who else None


def same(a: str, b: str, lines: list[str]) -> bool:
    kin = lambda x: {k for k, p in enumerate(SAME) if p.search(x)}  # noqa: E731
    return bool(kin(a) & kin(b)) or flat(a) in flat(b) or flat(b) in flat(a) or any(
        flat(n) in flat(x) and kin(k) & kin(x) for line in lines for x in CLAUSE.split(line) for n, k in ((a, b), (b, a)) if kin(k) and not kin(n))
