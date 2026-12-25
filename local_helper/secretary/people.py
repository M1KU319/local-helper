"""记着的事里谁是谁（docs/秘书后台.md「它记住什么」）：「妹妹叫佟芷兮」「佟芷兮是我妹妹」「房东刘建国」，和词典里同一个人的几种叫法。不另存一份：每次照在用的「关于你」算，
那一条改了、去掉了，跟着就变。记下来的话还是他说的那几个字，用的时候才认「我妹」和佟芷兮是一个人：说的是不是同一件、改的是哪一条（remember.py），回答时带上哪几条（gateway.py）。
一个称呼就是一个人的（ONE）才算；同一个称呼记着两个人（两个妹妹），说不准是哪一个，不算。
"""

from __future__ import annotations

import re

from . import period, phrase
from .plain import kin

# 叫一声就知道是谁的几种称呼（plain.kin 写成的样子）。朋友、同事、医生、表妹这样的可能有好几个，记着一个也不能当成就是他
ONE = set("妈 爸 老婆 老公 先生 哥 姐 弟 妹 大哥 大姐 二哥 二姐 大弟 二弟 大妹 二妹 小弟 小妹 爷 奶 外公 外婆 岳父 岳母 公 婆 儿子 女儿 闺女 大儿子 小儿子 大女儿 小女儿 女朋友 男朋友 女友 男友 爱人 房东 老板 "
          "导师 班主任 brother sister son daughter boss landlord landlady girlfriend boyfriend partner supervisor".split())
_ROLE = ("妈妈|老妈|母亲|爸爸|老爸|老爹|父亲|[我大二三小]?(?:哥哥|姐姐|弟弟|妹妹)|[我大二三小][哥姐弟妹妈爸]|[妈爸哥姐弟妹]|老婆|妻子|太太|媳妇|老公|丈夫|先生|爱人|[男女]朋?友|爷爷|奶奶|外公|外婆|姥姥|姥爷|岳父|岳母|公公|婆婆|"
         "[大小]?(?:儿子|女儿)|闺女|房东|老板|导师|班主任|mum|mom|mother|dad|father|wife|husband|(?:(?:big|little|older|younger|elder) )?(?:brother|sister)|son|daughter|boss|landlord|landlady|girlfriend|boyfriend|partner|supervisor")
_HIS = r"(?:(?:我|咱)们?(?:家)?的?|(?:my|our)\s+)?"
_FROM = r"(?:^|(?<=[，,；;。、：:]))\s*"
_IS = r"\s*(?:的?(?:中文|英文)?名字?)?\s*(?:就?是|叫做?|名叫|[:：]|is|['’]s|is called|is named|['’]s name is|name is|,)?\s*"


def said(e: dict) -> list[tuple[str, str]]:
    """这一条里说的谁是谁：[(称呼, 名字)]。名字是这一条的值里列了的（后台填的）。「李明的妹妹叫王芳」说的不是他的妹妹，「佟芷兮不是我妹妹」不算。"""
    line, out = period.unmarked(e["line"]), []
    for name in dict.fromkeys(v["value"] for v in e["values"] or () if v["type"] == "人物"):
        n = re.escape(name)
        if m := re.search(f"{_FROM}{_HIS}({_ROLE}){_IS}{n}(?![a-z])", line, re.I) or re.search(
                rf"{_FROM}{n}\s*(?:就?是|is|['’]s|,|，)\s*(?:(?:我|咱)们?(?:家)?的?|(?:my|our)\s+)({_ROLE})\s*(?=[，,；;。.、（(]|$)", line, re.I):
            out.append((m[1], name))
    return out


class Who:
    def __init__(self, facts: list[dict] = (), rows: list[list[str]] = ()):
        """facts：在用的「关于你」；rows：词典里一个人的几种叫法，一人一行。"""
        self.told = {e["id"]: xs for e in facts if not period.coming(e["line"]) and (xs := said(e))}
        self.written = [v for vs in rows for v in vs]
        self.names: dict[str, set[str]] = {}                    # 一种叫法 → 是哪几个人（每人用词典里那一行的头一个叫法、没有就是名字自己）
        for vs in rows:
            for v in vs:
                self.names.setdefault(phrase.norm(v), set()).add(phrase.norm(vs[0]))
        self.known = {*self.names, *(phrase.norm(n) for xs in self.told.values() for _, n in xs)}           # 认得的名字
        self.roles: dict[str, set[str]] = {}
        for xs in self.told.values():
            for role, name in xs:
                self.roles.setdefault(kin(role), set()).add(self._one(phrase.norm(name)))
        for role, those in self.roles.items():                  # 「芷兮」和「佟芷兮」是一个人
            self.roles[role] = {x for x in those if not any(y != x and y.endswith(x) for y in those)}

    def _one(self, name: str) -> str:
        those = self.names.get(name, ())
        return next(iter(those)) if len(those) == 1 else name

    def of(self, whom: str) -> str:
        """一句里打头说的那个人（称呼、名字），写成一种。认不得、说不准是哪一个的，照原样。"""
        if (name := phrase.norm(whom)) in self.names:
            return self._one(name)
        role = kin(name)                                        # 只说「姐姐」，记着的有大姐、二姐：说不准
        every = role in "哥姐弟妹" and not re.match("我?大", name)
        those = set().union(*(v for k, v in self.roles.items() if k == role or every and k.endswith(role))) if role in ONE else set()
        return next(iter(those)) if len(those) == 1 else role

    def same(self, a: str, b: str) -> bool:
        return bool(a and b) and self.of(a) == self.of(b)

    def also(self, words: list[str]) -> list[str]:
        """这几个词里说到的人，还有哪几种叫法（称呼、名字），都是记着的、词典里写着的样子。"""
        mine = {self.of(w) for w in words}
        every = [*(x for xs in self.told.values() for pair in xs for x in pair), *self.written]
        return [x for x in dict.fromkeys(every) if self.of(x) in mine and phrase.norm(x) not in {phrase.norm(w) for w in words}]

    def saying(self, facts: list[dict]) -> list[str]:
        """这几条里说到的人，是哪几条说了他是谁（「妹妹叫佟芷兮」）：编号。给「佟芷兮对虾过敏」不给这一条，看的人不知道说的是他妹妹。"""
        those = {self._one(phrase.norm(v["value"])) for e in facts for v in e["values"] or () if v["type"] == "人物"}
        return [i for i, xs in self.told.items() if i not in {e["id"] for e in facts} and any(self._one(phrase.norm(n)) in those for _, n in xs)]


NOBODY = Who()
