"""换成代号、发出前最后一查、边收边换回。秘书网关（gateway.py）用；这里不连网、不碰数据库。

代号写成 <人物1>、<公司2>、<电话1>：类别 + 编号。每个对话一本对照表（Codebook）：同一对话里同一个真值始终是同一个代号，
换一个对话重新编号。用户本人（词典里「你」那一节）写成「你」。

Pseudonymizer.apply()：换成代号，按这个顺序，换过的地方不再动：
  1. 密钥、密码、令牌：删掉，写成 [已删除的密钥]，不进对照表。
  2. 网址：留域名，路径和参数换成代号；主机是 IP 或局域网名字的，整个网址换掉。
  3. 邮箱；/Users/名字 换成 ~；身份证（校验位对）；银行卡（Luhn 校验过）；电话（带国际区号的、中国、英国）；IP；设备名。
  4. 词典、这个对话已有的代号、本地模型列出的实体：照原文匹配（英文不分大小写），长的先换。
Pseudonymizer.final_check()：发出前最后一查。词典和对照表里的真值换个写法也算：全角半角、号码里的空格和横线、
  字之间的空格、人名的拼音。查到就换成代号，记进 caught。
Restorer：边收边换回，见它的说明。

正则不用 \\b、\\w：名字和号码常夹在中文里（「昨天张三说」「电话13812345678吧」），\\b、\\w 在这里认不出边界。字符类只用 ASCII。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Iterator

from pypinyin import Style, lazy_pinyin, pinyin

ME = "你"
PENDING = "待确认"
ENTITY_TYPES = ("人物", "公司", "机构", "项目", "地点", "地址", "账号", "车牌", "设备")   # 本地模型列实体用的类别
OTHER = "其他"            # 本地模型给的类别不在上面：照样换，记成这一类
STRUCTURAL = ("网址", "IP")   # 只由正则按位置认：真值不拿去别处匹配（路径「v1」、端口到处都有）
PERSONS = (ME, "人物")     # 最后一查时也认拼音
SECRET = "[已删除的密钥]"
HOLD = 16                 # 边收边换回：< 后面最多扣住几个字

CODE_RE = re.compile(r"[<＜][ ]?(?P<cat>[一-鿿]{1,6}|IP)[ ]?(?P<n>[0-9]{1,4})[ ]?[>＞]")
_PROTECTED = re.compile(f"{CODE_RE.pattern}|{re.escape(SECRET)}")


def key(v: str) -> str:
    """同一个真值的不同写法（大小写、全角半角、空格、横线）算一个。"""
    return re.sub(r"[\s\-]", "", unicodedata.normalize("NFKC", v)).lower()


# ───────────── 词典 ─────────────

TEMPLATE = """# 词典

秘书网关把要发给云端的文字换成代号时，先按这里换。一行一个人或一样东西：`- 真名 | 别名 | 别名`，同一行的换成同一个代号。
节名就是代号的类别，用中文（人物、公司、机构、项目、地点、地址、电话、邮箱、账号、设备……）；「你」这一节写你自己的名字、昵称、用户名，都换成「你」。
「待确认」里的不用：要用就把那一行剪到对应的节下，不要就删掉；行尾的（N 次）是出现次数，不用删。存盘就生效。

## 你

## 人物

## 公司

## 地点
"""

_COUNT = re.compile(r"\s*[（(][0-9]+ ?次[)）]\s*$")      # 候选行尾的（N 次）


@dataclass
class Dictionary:
    """docs/词典.md：用户自己改的长期词典。entries：[(节名, [真名, 别名…])]，节名是「你」的换成「你」。"""
    entries: list[tuple[str, list[str]]] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> "Dictionary":
        """没有这个文件：空词典（还没攒过）。"""
        if not path.exists():
            return cls()
        entries: list[tuple[str, list[str]]] = []
        section = None
        for line in path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith("## "):
                section = s[3:].strip()
            elif section and section != PENDING and s.startswith("- "):
                values = [x for x in (_COUNT.sub("", v).strip() for v in re.split(r"[|｜]", s[2:])) if x]
                if values:
                    entries.append((section, values))
        return cls(entries)


def write_pending(path: Path, items: list[tuple[str, int]]) -> None:
    """把候选（写法，出现次数）写进「待确认」这一节，整节重写；别的节原样不动。没有这个文件就照模板新建。"""
    lines = (path.read_text(encoding="utf-8") if path.exists() else TEMPLATE).rstrip("\n").split("\n")
    body = [f"## {PENDING}", "", *[f"- {v}（{n} 次）" for v, n in items]]
    start = next((i for i, x in enumerate(lines) if x.strip() == f"## {PENDING}"), None)
    if start is None:
        lines += ["", *body]
    else:
        end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
        lines[start:end] = body + ([""] if end < len(lines) else [])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ───────────── 代号对照 ─────────────

class Codebook:
    """一个对话的代号对照。codes：[{code, category, value, turn}]，turn 是第几轮起用的。"""

    def __init__(self, codes: Iterable[dict] = ()):
        self.codes: list[dict] = []
        self._by_code: dict[str, dict] = {}
        self._by_key: dict[str, str] = {}
        for c in codes:
            self._add(dict(c))

    def _add(self, c: dict) -> None:
        self.codes.append(c)
        self._by_code[c["code"]] = c
        self._by_key.setdefault(key(c["value"]), c["code"])

    def code(self, category: str, value: str, turn: int, also: Iterable[str] = ()) -> str:
        """value 的代号（also：同一个人、同一样东西的别的写法）。没有就在这个类别里编下一个号。"""
        names = [value, *also]
        code = next((self._by_key[key(v)] for v in names if key(v) in self._by_key), None)
        if code is None:
            code = f"<{category}{1 + sum(c['category'] == category for c in self.codes)}>"
            self._add({"code": code, "category": category, "value": value, "turn": turn})
        for v in names:
            self._by_key.setdefault(key(v), code)
        return code

    def value(self, code: str) -> str | None:
        c = self._by_code.get(code)
        return c["value"] if c else None


# ───────────── 正则 ─────────────

_L = r"(?<![A-Za-z0-9])"     # 左边不是英文字母、数字（中文、标点、开头都行）
_R = r"(?![A-Za-z0-9])"

_SECRETS = [(name, re.compile(p)) for name, p in (
    ("私钥", r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    ("JWT", _L + r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    ("local-helper 令牌", _L + r"lh_[A-Za-z0-9_-]{20,}"),
    ("Screenpipe 令牌", _L + r"sp-[0-9a-f]{8}" + _R),
    ("sk- 开头的 key", _L + r"sk-[A-Za-z0-9_-]{20,}"),
    ("Google key", _L + r"AIza[0-9A-Za-z_-]{35}"),
    ("Google 令牌", _L + r"ya29\.[0-9A-Za-z_-]{20,}"),
    ("GitHub 令牌", _L + r"(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,})"),
    ("GitLab 令牌", _L + r"glpat-[A-Za-z0-9_-]{20,}"),
    ("Slack 令牌", _L + r"xox[abposr]-[A-Za-z0-9-]{10,}"),
    ("AWS key", _L + r"(?:AKIA|ASIA)[0-9A-Z]{16}" + _R),
    ("Stripe key", _L + r"[spr]k_(?:live|test)_[0-9A-Za-z]{16,}"),
    ("Hugging Face 令牌", _L + r"hf_[A-Za-z0-9]{30,}"),
    ("npm 令牌", _L + r"npm_[A-Za-z0-9]{36}"),
    ("Bearer 令牌", r"(?<=[Bb]earer )[A-Za-z0-9._~+/=-]{16,}"),
    # 写明是密码、令牌的：只删冒号后面的值
    ("密码", r"(?:(?i:password|passwd|pwd|passcode|secret|token|api[_-]?key|access[_-]?key)|密码|口令|密钥|令牌)"
             r"[ \t]*(?:[:=：]|是)[ \t]*(?P<v>[!-~]+)"),
)]

_URL = re.compile(r"(?<![A-Za-z0-9@.])(?P<head>(?:[A-Za-z][A-Za-z0-9+.-]*://|www\.)"
                  r"(?P<host>[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*)(?::[0-9]{1,5})?)(?P<rest>[/?#][!-~]*)?")
_LAN_HOST = re.compile(r"[0-9.]+|localhost|.+\.(?:local|lan|home|internal|localdomain)", re.IGNORECASE)
_EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}"
                    r"(?![A-Za-z0-9-])")
_HOME = re.compile(r"(?:/Users|/home)/[A-Za-z0-9._-]+|[A-Za-z]:\\Users\\[A-Za-z0-9._-]+")
_ID = re.compile(r"(?<![0-9A-Za-z])[1-9][0-9]{5}(?:18|19|20)[0-9]{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])"
                 r"[0-9]{3}[0-9Xx](?![0-9A-Za-z])")
_CARD = re.compile(r"(?<![0-9])(?:[2-6][0-9]{12,18}|[2-6][0-9]{3}(?:[ -][0-9]{4}){2,3}(?:[ -][0-9]{1,4})?"
                   r"|3[47][0-9]{2}[ -][0-9]{6}[ -][0-9]{5})(?![0-9])")
_PHONE_INTL = re.compile(r"(?<![0-9A-Za-z+])\+[1-9][0-9]{0,2}(?:[ -]?\(?[0-9]{1,4}\)?){2,6}(?![0-9])")
_PHONE_CN = re.compile(r"(?<![0-9])1[3-9][0-9](?:[ -]?[0-9]{4}){2}(?![0-9])")
_PHONE_CN_LAND = re.compile(r"(?<![0-9])(?:\(0[1-9][0-9]{1,2}\)|0[1-9][0-9]{1,2}-) ?[0-9]{7,8}(?![0-9])")
_PHONE_UK = re.compile(r"(?<![0-9])0[1-9][0-9]{1,9}(?:[ -][0-9]{3,6}){0,2}(?![0-9])")   # 0 开头共 10–11 位
_OCT = r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])"
_IP = re.compile(rf"(?<![0-9A-Za-z.]){_OCT}(?:\.{_OCT}){{3}}(?::[0-9]{{1,5}})?(?![0-9]|\.[0-9])")
_DEVICE = re.compile(
    _L + r"[A-Z][A-Za-z0-9]*(?:[ -][A-Z][A-Za-z0-9]*)?(?:'s|’s) ?(?:MacBook(?: Pro| Air)?|Mac ?mini|Mac Studio"
         r"|Mac Pro|iMac|iPhone|iPad(?: Pro| Air| mini)?|Apple Watch|AirPods(?: Pro| Max)?)"
    r"|(?<![A-Za-z0-9-])(?:DESKTOP|LAPTOP)-[A-Z0-9]{5,8}" + _R +
    r"|(?<![A-Za-z0-9.-])[A-Za-z0-9][A-Za-z0-9-]*\.(?:local|lan)(?![A-Za-z0-9-])")

_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)


def id_ok(s: str) -> bool:
    """中国身份证的校验位。"""
    return "10X98765432"[sum(int(c) * w for c, w in zip(s, _ID_WEIGHTS)) % 11] == s[17].upper()


def luhn_ok(s: str) -> bool:
    digits = [int(c) for c in s if c in "0123456789"]
    total = sum(d if i % 2 == 0 else (d * 2 - 9 if d > 4 else d * 2) for i, d in enumerate(reversed(digits)))
    return total % 10 == 0


def _digits(s: str) -> str:
    return re.sub(r"[^0-9]", "", s)


def _uk_ok(s: str) -> bool:
    return len(_digits(s)) in (10, 11)


def national(digits: str) -> str:
    """同一个号码带不带国际区号算一个：+86 138… → 138…，+44 7700… → 07700…。"""
    if digits.startswith("86") and len(digits) == 13:
        return digits[2:]
    if digits.startswith("44") and len(digits) == 12:
        return "0" + digits[2:]
    return digits


def _intl(s: str) -> str | None:
    """带国际区号的号码：位数（8–15）对就是。后面粘着别的数字的，一组一组去掉再看。"""
    while len(_digits(s)) > 15 and re.search(r"[ -]", s):
        s = re.split(r"[ -](?=[^ -]*$)", s)[0]
    return s if 8 <= len(_digits(s)) <= 15 else None


# ───────────── 换的办法 ─────────────

Piece = tuple[str, bool]                              # （文字，换过了、不再动）
Finder = Callable[[str], Iterator[tuple[int, int, str]]]


def _split(text: str) -> list[Piece]:
    """已经是代号、已经删掉的地方不再动。"""
    out: list[Piece] = []
    at = 0
    for m in _PROTECTED.finditer(text):
        out += [(text[at:m.start()], False), (m.group(), True)]
        at = m.end()
    out.append((text[at:], False))
    return [p for p in out if p[0]]


def _sub(ps: list[Piece], find: Finder) -> list[Piece]:
    out: list[Piece] = []
    for text, done in ps:
        if done:
            out.append((text, True))
            continue
        at = 0
        for start, end, new in find(text):
            out += [(text[at:start], False), (new, True)]
            at = end
        out.append((text[at:], False))
    return [p for p in out if p[0]]


def _join(ps: list[Piece]) -> str:
    return "".join(t for t, _ in ps)


def _literal(values: Iterable[str]) -> re.Pattern | None:
    """照原文匹配（英文不分大小写），长的在前；两头是英文字母、数字的，要求旁边不再是英文字母、数字。"""
    alts = []
    for v in sorted({v for v in values if len(v) >= 2}, key=len, reverse=True):
        p = re.escape(v)
        if v[0].isascii() and v[0].isalnum():
            p = _L + p
        if v[-1].isascii() and v[-1].isalnum():
            p += _R
        alts.append(p)
    return re.compile("|".join(alts), re.IGNORECASE) if alts else None


_SEP = r"[\s\-_.·]*"


def _skeleton(s: str) -> str:
    return re.sub(r"[\s\-_.·()]", "", unicodedata.normalize("NFKC", s)).lower()


def _loose(value: str, person: bool) -> list[tuple[str, re.Pattern]]:
    """最后一查用的写法：[(骨架，正则)]。骨架是去掉空格、横线后的样子，先拿它粗筛。"""
    v = unicodedata.normalize("NFKC", value).strip()
    digits = _digits(v)
    if re.fullmatch(r"[0-9+()\s.\-]+", v) and len(digits) >= 6:            # 号码：只看数字，带不带国际区号都算
        forms = {digits, national(digits)}
        if digits.startswith("0") and len(digits) == 11:
            forms.add("44" + digits[1:])
        return [(d, re.compile(r"(?<![0-9+])\+?" + r"[\s\-.()]*".join(d) + r"(?![0-9])")) for d in forms]
    chars = [c for c in v if not c.isspace()]
    out = [(_skeleton(v), _words(chars))]
    if person and 2 <= len(chars) <= 4 and all("一" <= c <= "鿿" for c in chars):
        given = lazy_pinyin("".join(chars[1:]))
        for surname in pinyin(chars[0], style=Style.NORMAL, heteronym=True)[0]:   # 姓的读音都算（单 shan、曾 zeng）
            for order in ([surname, *given], [*given, surname]):                  # 张三：zhang san、san zhang
                out.append(("".join(order), _words(order)))
    return out


def _words(parts: list[str]) -> re.Pattern:
    """各部分（字、拼音音节）之间可以夹空格、横线、点；两头是英文字母、数字的，要求旁边不再是英文字母、数字。"""
    p = _SEP.join(map(re.escape, parts))
    if parts[0][0].isascii() and parts[0][0].isalnum():
        p = _L + p
    if parts[-1][-1].isascii() and parts[-1][-1].isalnum():
        p += _R
    return re.compile(p, re.IGNORECASE)


def _view(text: str) -> tuple[str, list[int]]:
    """逐字做 NFKC（全角变半角）后的文字，和每个字在原文里的位置。"""
    out, idx = [], []
    for i, ch in enumerate(text):
        n = unicodedata.normalize("NFKC", ch)
        out.append(n)
        idx += [i] * len(n)
    return "".join(out), idx


class Pseudonymizer:
    """一轮对话里换代号：apply() 换要发的每一段，final_check() 在发出前把整段外发内容再查一遍。

    removed：删掉的密钥（类型、几个字，不留原文）；caught：最后一查拦下的（真值、换成的代号、原文里的写法）。"""

    def __init__(self, book: Codebook, dictionary: Dictionary, turn: int, entities: Iterable[tuple[str, str]] = ()):
        self.book, self.dictionary, self.turn = book, dictionary, turn
        self.removed: list[dict] = []
        self.caught: list[dict] = []
        # 真值 → （类别，代号里记的名字，别名）。先到先得：词典 > 这个对话已有的代号 > 本地模型列的实体
        self._targets: dict[str, tuple[str, str, list[str]]] = {}
        self._dict: dict[str, tuple[str, str, list[str]]] = {}
        for cat, values in dictionary.entries:
            for v in values:
                self._dict.setdefault(key(v), (cat, values[0], values))
        self._targets.update(self._dict)
        sources = [(c["category"], c["value"]) for c in book.codes if c["category"] not in STRUCTURAL]
        for cat, v in [*sources, *entities]:
            self._targets.setdefault(key(v), (cat, v, [v]))
        self._literal = _literal([v for _, values in dictionary.entries for v in values]
                                 + [v for _, v in [*sources, *entities]])

    def _code(self, category: str, value: str) -> str:
        """正则认出来的：词典里有就照词典的类别和名字（词典「你」那一节的号码、邮箱照样编号，不写成「你」）。"""
        cat, name, also = self._dict.get(key(value), (category, value, [value]))
        if cat == ME:
            cat, name, also = category, value, [value]
        if category == "电话":
            also = [*also, national(_digits(value))]
        return self.book.code(cat, name, self.turn, also)

    def _target(self, cat: str, name: str, also: list[str]) -> str:
        return ME if cat == ME else self.book.code(cat, name, self.turn, also)

    # 每一类一个 Finder：在一段还没换过的文字里，给出（开始，结束，换成什么）

    def _secrets(self, rx: re.Pattern, kind: str) -> Finder:
        def find(text):
            for m in rx.finditer(text):
                g = "v" if "v" in rx.groupindex else 0
                self.removed.append({"type": kind, "chars": m.end(g) - m.start(g)})
                yield m.start(g), m.end(g), SECRET
        return find

    def _urls(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _URL.finditer(text):
            rest = (m["rest"] or "").rstrip(".,;:!?)]}'\"")
            end = m.end("head") + len(rest)
            if _LAN_HOST.fullmatch(m["host"]):
                yield m.start(), end, self._code("网址", text[m.start():end])
            elif rest.strip("/"):
                slash = "/" if rest.startswith("/") else ""
                yield m.start(), end, m["head"] + slash + self._code("网址", rest[len(slash):])

    def _regex(self, rx: re.Pattern, category: str, ok: Callable[[str], bool] = lambda s: True) -> Finder:
        def find(text):
            for m in rx.finditer(text):
                if ok(m.group()):
                    yield m.start(), m.end(), self._code(category, m.group())
        return find

    def _phones_intl(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _PHONE_INTL.finditer(text):
            s = _intl(m.group())
            if s:
                yield m.start(), m.start() + len(s), self._code("电话", s)

    def _home(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _HOME.finditer(text):
            yield m.start(), m.end(), "~"

    def _literals(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in self._literal.finditer(text) if self._literal else ():
            yield m.start(), m.end(), self._target(*self._targets[key(m.group())])

    def apply(self, text: str) -> str:
        """换成代号。"""
        ps = _split(text)
        for kind, rx in _SECRETS:
            ps = _sub(ps, self._secrets(rx, kind))
        for find in (self._urls, self._regex(_EMAIL, "邮箱"), self._home, self._regex(_ID, "证件", id_ok),
                     self._regex(_CARD, "银行卡", luhn_ok), self._phones_intl, self._regex(_PHONE_CN, "电话"),
                     self._regex(_PHONE_CN_LAND, "电话"), self._regex(_PHONE_UK, "电话", _uk_ok), self._regex(_IP, "IP"),
                     self._regex(_DEVICE, "设备"), self._literals):
            ps = _sub(ps, find)
        return _join(ps)

    def final_check(self, text: str, others: Iterable[tuple[str, str]] = ()) -> str:
        """发出前最后一查：词典、这个对话的对照表、others（别的对话的对照表里的（类别，真值））里的真值，
        换个写法也不能出现。查到就换成代号，记进 caught。"""
        targets = [(cat, values[0], values, v) for cat, values in self.dictionary.entries for v in values]
        targets += [(c["category"], c["value"], [c["value"]], c["value"]) for c in self.book.codes]
        targets += [(cat, v, [v], v) for cat, v in others]
        skeleton = _skeleton(text)
        found = []
        for cat, name, also, v in targets:
            if cat in STRUCTURAL or len(v.strip()) < 2:
                continue
            for s, rx in _loose(v, cat in PERSONS):
                if s and s in skeleton:
                    found.append((len(s), rx, cat, name, also))
        ps = _split(text)
        for _, rx, cat, name, also in sorted(found, key=lambda f: -f[0]):
            ps = _sub(ps, self._loose_finder(rx, cat, name, also))
        return _join(ps)

    def _loose_finder(self, rx: re.Pattern, cat: str, name: str, also: list[str]) -> Finder:
        def find(text):
            view, idx = _view(text)
            for m in rx.finditer(view):
                a, b = idx[m.start()], idx[m.end() - 1] + 1
                new = self._target(cat, name, also)
                self.caught.append({"value": name, "code": new, "found": text[a:b]})
                yield a, b, new
        return find


# ───────────── 换回 ─────────────

class Restorer:
    """边收边换回真名。遇到 < 先扣住后面的字，等到 > 再整体换回；扣了 16 个字还没等到 > 就原样放出去。
    也认 <人物 1>、＜人物1＞、人物1 这类写法（不带尖括号的只认这个对话用过的类别；末尾是类别名或类别名加数字时也先扣住）。
    对照表里没有的代号原样留着，记进 unknown。"""

    def __init__(self, book: Codebook):
        self.book = book
        self.unknown: list[str] = []
        self.buf = ""
        self._cats = sorted({c["category"] for c in book.codes}, key=len, reverse=True)
        bare = "|".join(map(re.escape, self._cats))
        self._re = re.compile(CODE_RE.pattern + (rf"|(?P<bcat>{bare})[ ]?(?P<bn>[0-9]{{1,4}})(?![0-9])" if bare else ""))

    def feed(self, chunk: str) -> str:
        """收一块，返回现在能放出去的（已换回）。"""
        self.buf += chunk
        cut = self._held()
        out, self.buf = self.buf[:cut], self.buf[cut:]
        return self._swap(out)

    def flush(self) -> str:
        out, self.buf = self.buf, ""
        return self._swap(out)

    def _held(self) -> int:
        """从哪儿起先扣住。"""
        buf, cut = self.buf, len(self.buf)
        for k in range(max(0, len(buf) - HOLD - 1), len(buf)):
            if buf[k] in "<＜" and not any(c in ">＞" for c in buf[k + 1:]):
                cut = k
                break
        for cat in self._cats:
            if m := re.search(re.escape(cat) + r"[ ]?[0-9]*$", buf):
                cut = min(cut, m.start())
            for p in range(1, len(cat)):
                if buf.endswith(cat[:p]):
                    cut = min(cut, len(buf) - p)
        return cut

    def _swap(self, text: str) -> str:
        def one(m: re.Match) -> str:
            g = m.groupdict()
            v = self.book.value(f"<{g['cat'] or g.get('bcat')}{g['n'] or g.get('bn')}>")
            if v is None:
                self.unknown.append(m.group())
                return m.group()
            return v
        return self._re.sub(one, text)
