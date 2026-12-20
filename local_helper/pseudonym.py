"""换成代号、发出前最后一查、边收边换回。秘书网关（gateway.py）用；这里不连网、不碰数据库。做法见 docs/秘书网关.md。

代号写成 <人物1>、<公司2>、<电话1>：类别 + 编号。每个对话一本对照表（Codebook）：同一对话里同一个真值始终是同一个代号，
换一个对话重新编号。用户本人（词典里「你」那一节）写成「你」。认不准的一律换掉：回答在本机会换回来。

Pseudonymizer.apply()：先规范化（normalize：NFKC，去掉 Unicode Cf 类字符），再按这个顺序换，换过的地方不再动：
  1. 密钥、密码、令牌：删掉，写成 [已删除的密钥]，不进对照表。gitleaks 的规则表 + 这里补的写法（中文、JSON、口令、Basic……）。
  2. 词典「不换」里的词：原样留着，后面的都不动它。
  3. 网址（带不带协议都认）：userinfo 删掉；主机是常见公共站点的留主机、路径换成代号，别的整个网址换成代号。
  4. 邮箱（含 at/dot 写法）；路径里的用户名；很长的高熵串（删掉）；证件；银行账户；日期、金额、版本号（原样留着）；
     电话；IP；QQ、微信号、@用户名、用户@主机；设备名；车牌；英国邮编；门牌地址。
  5. 名字：词典、口述备忘里听着像词典里名字的写法（heard，和词典里那个名字同一个代号）、这个对话已有的代号、
     本地模型列的实体、词典「待确认」。在折叠过的写法上找（见 fold）。
  6. 兜底：7 位以上的数字串 → <号码N>；数字很多的字母数字混合编号 → <编号N>。
Pseudonymizer.final_check()：发出前最后一查。再加上拼音、屏幕描述和总结里认出的专有名词、别的对话的对照表。查到就换，记进 caught。
Restorer：边收边换回，见它的说明。

正则不用 \\b、\\w：名字和号码常夹在中文里（「昨天张三说」「电话13812345678吧」），\\b、\\w 在这里认不出边界。字符类只用 ASCII。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import islice, product
from pathlib import Path
from typing import Callable, Iterable, Iterator

import opencc
from pypinyin import Style, pinyin

from . import secret_rules
from .public_names import NAMES, PUBLIC_DOMAINS, PUBLIC_HOSTS

ME = "你"
PENDING = "待确认"
KEEP = "不换"
ENTITY_TYPES = ("人物", "公司", "机构", "项目", "地点", "地址", "账号", "车牌", "设备", "证件", "号码", "单号")  # 本地模型列实体用的类别
OTHER = "其他"            # 本地模型给的类别不在上面、词典「待确认」、屏幕上认出的专有名词：记成这一类
STRUCTURAL = ("网址", "IP")   # 只由正则按位置认：真值不拿去别处匹配
GLOBAL = ("人物", "公司", "机构", "地址", "电话", "邮箱", "证件", "银行卡", "银行账户", "号码", "编号", "单号", "车牌",
          "账号", "设备", "邮编")   # 别的对话的对照表只拿这几类来拦
PERSONS = ("人物",)        # 这一类也认拼音（词典里 2–4 个汉字的都认，不看节名）
SECRET = "[已删除的密钥]"
HOLD = 16                 # 边收边换回：< 后面最多扣住几个字

CODE_RE = re.compile(r"[<＜][ ]?(?P<cat>[一-鿿]{1,6}|IP)[ ]?(?P<n>[0-9]{1,4})[ ]?[>＞]")


# ───────────── 规范化和折叠 ─────────────

def normalize(text: str) -> str:
    """外发的文字先规范化：NFKC（全角变半角），去掉 Unicode Cf 类字符（零宽字符、方向控制符、软连字符……）。"""
    return "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf")


_T2S = opencc.OpenCC("t2s")
_SEPARATORS = set(" -_.·・/\\,，、|()（）[]【】{}<>《》'\"‘’“”`:：;；+=~*&#!！?？")


@lru_cache(maxsize=1 << 16)
def _fold_char(ch: str) -> str:
    if ch.isspace() or ch in _SEPARATORS or unicodedata.category(ch) == "Cf":
        return ""
    if "㐀" <= ch <= "鿿" or "豈" <= ch <= "﫿":
        ch = _T2S.convert(ch)
    return "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c)).casefold()


def fold(text: str) -> tuple[str, list[int]]:
    """匹配用的折叠写法：不分大小写、繁转简、去掉组合音标（Zhāng → zhang）、去掉分隔符和空白；
    返回（折叠后的文字，每个字在原文里的位置）。"""
    out, idx = [], []
    for i, ch in enumerate(text):
        for c in _fold_char(ch):
            out.append(c)
            idx.append(i)
    return "".join(out), idx


def key(v: str) -> str:
    """同一个真值的不同写法（大小写、繁简、全角半角、空格、标点、声调）算一个。"""
    return fold(v)[0]


PUBLIC_KEYS = {key(n) for n in NAMES}


# ───────────── 词典 ─────────────

TEMPLATE = """# 词典

秘书网关把要发给云端的文字换成代号时，先按这里换。一行一个人或一样东西：`- 真名 | 别名 | 别名`，同一行的换成同一个代号。
节名就是代号的类别，用中文（人物、公司、机构、地点、地址、电话、邮箱、账号、设备……）；「你」这一节写你自己的名字、昵称、用户名，都换成「你」。
「不换」里的词永远不换。「待确认」里的词出现了就换（记成「其他」）；要归类就把那一行剪到对应的节下，不要就删掉，常见的就挪到「不换」。
行尾的（N 次）是出现次数，不用删。「张总」「老张」「Z. San」这类叫法不会自动认：要换就加在那一行的别名里。存盘就生效。

## 你

## 人物

## 公司

## 地点

## 不换
"""

_COUNT = re.compile(r"\s*[（(][0-9]+ ?次[)）]\s*$")      # 候选行尾的（N 次）
_ITEM = re.compile(r"^(?:[-*+]|[0-9]+[.)])[ \t]+(?P<v>.+)$")


class DictionaryError(ValueError):
    """词典文件有认不出的行。"""


@dataclass
class Dictionary:
    """docs/词典.md：用户自己改的长期词典。
    entries：[(节名, [真名, 别名…])]，「不换」「待确认」两节除外；keep：「不换」里的词；pending：「待确认」里的词。"""
    entries: list[tuple[str, list[str]]] = field(default_factory=list)
    keep: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> "Dictionary":
        """严格读：第一个「## 」节之前只能有标题和说明文字；节里只能是列表行（- * + 或 1.）。认不出就报错。"""
        d = cls()
        section = None
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            s = line.strip()
            if not s:
                continue
            if s.startswith("## "):
                section = s[3:].strip()
                if not section:
                    raise DictionaryError(f"{path} 第 {n} 行：节名是空的")
                continue
            m = _ITEM.match(s)
            if section is None:
                if m or (s.startswith("#") and not s.startswith("# ")):
                    raise DictionaryError(f"{path} 第 {n} 行：第一个「## 」节之前只能写标题和说明")
                continue
            if not m or re.match(r"\[[ xX]\]", m["v"]):
                raise DictionaryError(f"{path} 第 {n} 行认不出：节里每行写 `- 名字 | 别名`")
            values = [x for x in (_COUNT.sub("", v).strip() for v in re.split(r"[|｜]", m["v"])) if x]
            if not values:
                raise DictionaryError(f"{path} 第 {n} 行是空的")
            if section == KEEP:
                d.keep += values
            elif section == PENDING:
                d.pending += values
            else:
                d.entries.append((section, values))
        return d


def _section(lines: list[str], name: str) -> tuple[int, int] | None:
    start = next((i for i, x in enumerate(lines) if x.strip() == f"## {name}"), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return start, end


def write_candidates(path: Path, pending: list[tuple[str, int]], keep: list[str]) -> None:
    """「待确认」整节重写成 pending（写法，出现次数）；「不换」保留原有的，再添上 keep 里新的。别的节原样不动。
    没有这个文件就照模板新建。"""
    lines = (path.read_text(encoding="utf-8") if path.exists() else TEMPLATE).rstrip("\n").split("\n")
    span = _section(lines, KEEP)
    if span is None:
        lines += ["", f"## {KEEP}"]
        span = (len(lines) - 1, len(lines))
    have = {key(m["v"]) for x in lines[span[0] + 1:span[1]] if (m := _ITEM.match(x.strip()))}
    new = [f"- {v}" for v in keep if key(v) not in have]
    body = [x for x in lines[span[0]:span[1]] if x.strip()]
    lines[span[0]:span[1]] = [body[0], "", *body[1:], *new] + ([""] if span[1] < len(lines) else [])
    block = [f"## {PENDING}", "", *[f"- {v}（{n} 次）" for v, n in pending]]
    span = _section(lines, PENDING)
    if span is None:
        lines += ["", *block]
    else:
        lines[span[0]:span[1]] = block + ([""] if span[1] < len(lines) else [])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ───────────── 代号对照 ─────────────

class Codebook:
    """一个对话的代号对照。codes：[{code, category, value, turn}]，turn 是第几轮起用的；
    留了主机的网址另有 host（换回时只在这个主机后面换回）。"""

    def __init__(self, codes: Iterable[dict] = ()):
        self.codes: list[dict] = []
        self._by_code: dict[str, dict] = {}
        self._by_key: dict[str, str] = {}
        for c in codes:
            self._add(dict(c))

    @staticmethod
    def _k(category: str, v: str) -> str:
        return "\0" + v if category in STRUCTURAL else key(v)

    def _add(self, c: dict) -> None:
        self.codes.append(c)
        self._by_code[c["code"]] = c
        self._by_key.setdefault(self._k(c["category"], c["value"]), c["code"])

    def code(self, category: str, value: str, turn: int, also: Iterable[str] = (), host: str | None = None) -> str:
        """value 的代号（also：同一个人、同一样东西的别的写法）。没有就在这个类别里编下一个号。"""
        names = [value, *also]
        code = next((self._by_key[k] for k in (self._k(category, v) for v in names) if k in self._by_key), None)
        if code is None:
            n = 1 + max((int(c["code"][len(category) + 1:-1]) for c in self.codes if c["category"] == category), default=0)
            code = f"<{category}{n}>"
            self._add({"code": code, "category": category, "value": value, "turn": turn, **({"host": host} if host else {})})
        for v in names:
            self._by_key.setdefault(self._k(category, v), code)
        return code

    def get(self, code: str) -> dict | None:
        return self._by_code.get(code)

    def value(self, code: str) -> str | None:
        c = self._by_code.get(code)
        return c["value"] if c else None


def canonical(m: re.Match) -> str:
    """CODE_RE 认出的写法（带空格、全角尖括号）→ <人物1>。"""
    return f"<{m['cat']}{m['n']}>"


def codes_in(texts: Iterable[str]) -> set[str]:
    return {canonical(m) for t in texts for m in CODE_RE.finditer(t)}


# ───────────── 正则 ─────────────

_L = r"(?<![A-Za-z0-9])"     # 左边不是英文字母、数字（中文、标点、开头都行）
_R = r"(?![A-Za-z0-9])"
_PREFIX = (r"(?:sk-|AIza|ya29\.|gh[pousr]_|github_pat_|glpat-|xox[abposr]-|hf_|npm_|gsk_|xai-|lh_|pypi-|r8_|"
           r"dop_v1_|shpat_|lin_api_|ntn_|SG\.|AKIA|ASIA|LTAI|AKID)")

_SECRETS = [(name, re.compile(p)) for name, p in (
    ("私钥", r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"),
    ("私钥（没有结尾）", r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----[^\n]*(?:\n(?![ \t]*\n)[^\n]*)*"),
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
    ("阿里云 key", _L + r"LTAI[0-9A-Za-z]{12,30}" + _R),
    ("腾讯云 key", _L + r"AKID[0-9A-Za-z]{13,40}" + _R),
    ("Stripe key", _L + r"[spr]k_(?:live|test)_[0-9A-Za-z]{16,}"),
    ("Hugging Face 令牌", _L + r"hf_[A-Za-z0-9]{30,}"),
    ("npm 令牌", _L + r"npm_[A-Za-z0-9]{36}"),
    ("Groq key", _L + r"gsk_[A-Za-z0-9]{20,}"),
    ("xAI key", _L + r"xai-[A-Za-z0-9]{20,}"),
    ("Telegram 令牌", _L + r"[0-9]{8,10}:AA[0-9A-Za-z_-]{30,}"),
    # 拆成两段（换行、空格）的 key：前缀 + 一段，后面跟着带数字的一段
    ("拆开的 key", _L + _PREFIX + r"[A-Za-z0-9_-]{4,}(?:[ \t]*\n?[ \t]*(?=[A-Za-z0-9_-]*[0-9])[A-Za-z0-9_-]{6,})+"),
    ("Bearer 令牌", r"(?i:bearer)[ \t]*:?[ \t]+(?P<v>[A-Za-z0-9._~+/=-]{12,})"),
    ("Basic 认证", r"(?i:basic)[ \t]+(?P<v>(?=[A-Za-z0-9+/]*[0-9+/=])[A-Za-z0-9+/]{12,}={0,2})"),
    # 写明是密码、令牌的：只删值。键名可以带引号（JSON），中间可以是 是、为、冒号、等号；值可以带引号、可以是几个词
    ("密码", r"(?:(?i:password|passwd|pwd|passcode|passphrase|secret|token|api[_-]?key|access[_-]?key|private[_-]?key"
             r"|client[_-]?secret)|密码|口令|密钥|令牌|验证码)[\"']?[ \t]*(?:(?:是|为)[ \t]*[:=：]?|[:=：])[ \t]*"
             r"(?:\"(?P<q2>[^\"\n]+)\"|'(?P<q1>[^'\n]+)'|(?P<v>[!-+\--:<-~]+(?:[ \t]+[!-+\--9<>-~]+)*))"),
    ("密码", r"(?:密码|口令|密钥|令牌)[ \t]+(?P<v>[!-+\--:<-~]+)"),
)]
_SECRET_GROUPS = ("v", "q1", "q2")

_SCHEME_URL = re.compile(r"(?<![A-Za-z0-9@.])(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)(?:(?P<user>[^\s/?#@<>\"']*)@)?"
                         r"(?P<host>\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*)(?P<port>:[0-9]{1,5})?"
                         r"(?P<rest>[/?#][!-~]*)?")
# 不带协议的网址：有路径的，顶级域在 _TLD 里；只有主机的，要么是 www. 开头，要么顶级域在 _BARE_TLD 里（排除像文件后缀、代码里属性名的）
_TLD = ("com|net|org|edu|gov|mil|int|io|ai|dev|app|co|me|info|biz|xyz|top|site|online|tech|cloud|page|link|store|shop|blog|"
        "news|live|life|world|today|space|fun|icu|vip|club|pro|mobi|asia|tv|so|cn|uk|de|fr|jp|kr|hk|tw|sg|au|ca|us|in|ru|"
        "br|nl|se|no|fi|dk|ch|at|be|es|it|pt|ie|nz|za|mx|ar|tr|il|ae|sa|th|vn|my|ph|eu|ly|gg|to|fm|im|ms|sh|md|cc|ws")
_BARE_TLD = {"com", "net", "org", "edu", "gov", "io", "ai", "co", "cn", "uk", "jp", "kr", "hk", "tw", "sg", "de", "fr",
             "au", "ca", "us", "eu", "me", "xyz", "top", "vip", "tech", "site", "online", "blog"}
_BARE_URL = re.compile(rf"(?<![A-Za-z0-9@./_-])(?P<host>(?:[A-Za-z0-9](?:[A-Za-z0-9-]{{0,61}}[A-Za-z0-9])?\.)+(?P<tld>{_TLD}))"
                       rf"(?P<port>:[0-9]{{1,5}})?(?P<rest>[/?#][!-~]*)?(?![A-Za-z0-9-])", re.IGNORECASE)
_EMAIL = re.compile(r"(?:(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+|(?<![一-鿿])[一-鿿]{1,4})@"
                    r"(?:[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}|localhost)(?![A-Za-z0-9-])")
_AT = r"(?:[\[({][ \t]*(?i:at)[ \t]*[\])}]|[ \t]+(?i:at)[ \t]+)"
_DOT = r"(?:[ \t]*\.[ \t]*|[ \t]*[\[({][ \t]*(?i:dot)[ \t]*[\])}][ \t]*|[ \t]+(?i:dot)[ \t]+)"
_EMAIL_AT = re.compile(rf"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+[ \t]*{_AT}[ \t]*[A-Za-z0-9-]+(?:{_DOT}[A-Za-z0-9-]+)+"
                       r"(?![A-Za-z0-9-])")
_HOME = re.compile(r"(?:/Users|/home)/[^/\s\"'<>]+|[A-Za-z]:[\\/](?:Users|Documents and Settings)[\\/]"
                   r"[^\\/\s\"'<>|:*?]+(?: [^\\/\s\"'<>|:*?]+)?")
_VOLUME = re.compile(r"(?<=/Volumes/)[^/\s\"'<>]+")
_TOKEN = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/=_-]{20,}(?![A-Za-z0-9+/=_-])")
_ID = re.compile(r"(?<![0-9A-Za-z])[1-9][0-9]{5}[ -]?(?:18|19|20)[0-9]{2}[ -]?(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])"
                 r"[ -]?[0-9]{3}[0-9Xx](?![0-9A-Za-z])"
                 r"|(?<![0-9A-Za-z])[1-9][0-9]{7}(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])[0-9]{3}(?![0-9A-Za-z])")
_PASSPORT = re.compile(r"(?<![0-9A-Za-z])(?:[EGDSPHM][A-Z]?[0-9]{7,8}|[A-Z]{1,2}[0-9]{6}[ ]?\(?[0-9A]\)?"
                       r"|[A-Z][12][0-9]{8})(?![0-9A-Za-z])")
_NI = re.compile(r"(?<![0-9A-Za-z])[A-CEGHJ-PR-TW-Z][A-CEGHJ-NPR-TW-Z] ?[0-9]{2} ?[0-9]{2} ?[0-9]{2} ?[A-D](?![0-9A-Za-z])")
_IBAN = re.compile(r"(?<![0-9A-Za-z])[A-Z]{2}[0-9]{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?(?![0-9A-Za-z])")
_SORT_CODE = re.compile(r"(?i:sort[ \t]*code)[ \t]*[:：]?[ \t]*(?P<v>[0-9]{2}[- ]?[0-9]{2}[- ]?[0-9]{2})(?![0-9])")
_CARD = re.compile(r"(?<![0-9])(?:[2-6][0-9]{12,18}|[2-6][0-9]{3}(?:[ -][0-9]{4}){2,3}(?:[ -][0-9]{1,4})?"
                   r"|3[47][0-9]{2}[ -][0-9]{6}[ -][0-9]{5})(?![0-9])")
# 日期、金额、版本号、小数：原样留着（兜底的长数字不拿走它们）
_KEEP_NUM = re.compile(
    r"(?<![0-9])(?:19|20)[0-9]{2}[-/.年](?:0?[1-9]|1[0-2])[-/.月](?:0?[1-9]|[12][0-9]|3[01])日?(?![0-9])"
    r"|(?<![0-9])(?:0?[1-9]|[12][0-9]|3[01])[-/.](?:0?[1-9]|1[0-2])[-/.](?:19|20)[0-9]{2}(?![0-9])"
    r"|(?<![0-9])(?:19|20)[0-9]{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])(?![0-9])"
    r"|(?<![0-9])(?:19|20)[0-9]{2}[ ]?[-–~至到][ ]?(?:19|20)[0-9]{2}(?![0-9])"
    r"|(?:[¥￥$£€]|(?:RMB|CNY|USD|GBP|EUR|HKD)[ ]?)[ ]?[0-9][0-9,]*(?:\.[0-9]+)?"
    r"|(?<![0-9.])[0-9][0-9,]*(?:\.[0-9]+)?[ ]?(?:元|块|万|亿|美元|英镑|欧元|港币|USD|GBP|RMB|CNY|EUR)"
    r"|(?<![0-9,.])[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?(?![0-9,])"
    r"|(?<![0-9.])[0-9]{1,6}\.[0-9]{1,6}(?![0-9.])"
    r"|(?i:v|version|版本)[ ]?[0-9]+(?:\.[0-9]+)+")
_PHONE_INTL = re.compile(r"\(?(?<![0-9A-Za-z+])(?:\+|00)[1-9][0-9]{0,2}\)?(?:[ .\-/]?\(?[0-9]{1,4}\)?){2,6}(?![0-9])")
_PHONE_CN = re.compile(r"(?<![0-9])(?:86[ -]?)?1[3-9][0-9](?:[ .\-/]?[0-9]{4}){2}(?![0-9])")
_PHONE_CN_LAND = re.compile(r"(?<![0-9])(?:\(0[1-9][0-9]{1,2}\)|0[1-9][0-9]{1,2})[ \-]?[0-9]{7,8}"
                            r"(?:[ ]?(?:转|分机|ext\.?|x|-)[ ]?[0-9]{1,5})?(?![0-9])")
_PHONE_UK = re.compile(r"(?<![0-9])0[1-9][0-9]{1,9}(?:[ -][0-9]{3,6}){0,2}(?![0-9])")   # 0 开头共 10–11 位
_PHONE_US = re.compile(r"(?<![0-9])(?:1[ .-]?)?\(?[2-9][0-9]{2}\)?[ .-]?[2-9][0-9]{2}[ .-][0-9]{4}(?![0-9])")
_OCT = r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])"
_IP = re.compile(rf"(?<![0-9A-Za-z.]){_OCT}(?:\.{_OCT}){{3}}(?::[0-9]{{1,5}})?(?![0-9]|\.[0-9])")
_QQ = re.compile(r"(?i:qq)(?:号码|号)?[ \t]*[:：]?[ \t]*(?P<v>[1-9][0-9]{4,11})(?![0-9])")
_WECHAT = re.compile(r"(?:微信号|微信|(?i:wechat)(?:[ \t]?(?i:id))?|(?i:weixin))[ \t]*[:：]?[ \t]*(?P<v>[A-Za-z][-_A-Za-z0-9]{5,19})"
                     r"(?![-_A-Za-z0-9])|(?<![A-Za-z0-9])(?P<w>wxid_[a-z0-9]{8,})")
_HANDLE = re.compile(r"(?<![A-Za-z0-9._%+\-@])@[A-Za-z0-9_](?:[A-Za-z0-9_.]{0,28}[A-Za-z0-9_])?(?![A-Za-z0-9_@/(-])")
_NOT_HANDLES = {"property", "staticmethod", "classmethod", "dataclass", "abstractmethod", "override", "test", "before",
                "after", "autowired", "component", "service", "bean", "entity", "inject", "media", "import", "keyframes",
                "supports", "tailwind", "apply", "layer", "echo", "param", "return", "returns", "throws", "see", "since",
                "deprecated", "todo", "app", "router", "pytest", "fixture", "mark", "cache", "wraps", "main", "state",
                "published", "observable", "objc", "available", "escaping", "mainactor", "environment", "binding",
                "everyone", "here", "channel", "all"}
_USER_AT_HOST = re.compile(r"(?<![A-Za-z0-9._%+\-@])[A-Za-z0-9._-]{1,32}@[A-Za-z0-9][A-Za-z0-9.-]{0,62}(?![A-Za-z0-9-])")
_DEVICE = re.compile(
    _L + r"[A-Z][A-Za-z0-9]*(?:[ -][A-Z][A-Za-z0-9]*)?(?:'s|’s) ?(?:MacBook(?: Pro| Air)?|Mac ?mini|Mac Studio"
         r"|Mac Pro|iMac|iPhone|iPad(?: Pro| Air| mini)?|Apple Watch|AirPods(?: Pro| Max)?)"
    r"|(?<![A-Za-z0-9-])[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*-(?:MacBook-Pro|MacBook-Air|MacBook|Mac-mini|Mac-Studio|Mac-Pro"
    r"|iMac|iPhone|iPad)(?:-[0-9]+)?(?:\.(?:local|lan))?(?![A-Za-z0-9-])"
    r"|(?<![A-Za-z0-9-])(?:DESKTOP|LAPTOP)-[A-Z0-9]{5,8}" + _R +
    r"|(?<![A-Za-z0-9.-])[A-Za-z0-9][A-Za-z0-9-]*\.(?:local|lan)(?![A-Za-z0-9-])")
_DEVICE_ZH = re.compile(r"的 ?(?:iPhone|iPad(?: Pro| Air| mini)?|MacBook(?: Pro| Air)?|Mac ?mini|Mac Studio|Mac Pro|iMac"
                        r"|Apple Watch|AirPods(?: Pro| Max)?)")
_PRONOUNS = {"我", "你", "他", "她", "它", "我们", "你们", "他们", "她们", "自己", "大家", "别人"}
_PLATE = re.compile(r"[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼使领][A-Z][·• -]?[A-HJ-NP-Z0-9]{5,6}"
                    r"[挂学警港澳]?(?![A-Za-z0-9])"
                    r"|(?<![A-Za-z0-9])[A-Z]{2}[0-9]{2} ?[A-Z]{3}(?![A-Za-z0-9])")
_POSTCODE = re.compile(r"(?<![A-Za-z0-9])[A-Z]{1,2}[0-9][A-Z0-9]? ?[0-9][A-Z]{2}(?![A-Za-z0-9])")
# 门牌：「某某路 88 号（3 号楼 2 单元 501 室）」从「路」往左找路名；「3 号楼 2 单元 501」；英文「221B Baker Street」
_ADDR_ZH = re.compile(r"(?:路|街|大街|大道|巷|弄|胡同)[ ]?[0-9]{1,5}[ ]?(?:号|弄)(?:院)?(?:[ ]?[0-9]{1,4}[ ]?(?:号楼|栋|幢|座))?"
                      r"(?:[ ]?[0-9]{1,3}[ ]?单元)?(?:[ ]?[0-9]{1,5}[ ]?室?)?"
                      r"|(?<![0-9])[0-9]{1,4}[ ]?(?:号楼|栋|幢)(?:[ ]?[0-9]{1,3}[ ]?单元)?[ ]?[0-9]{1,5}[ ]?室?"
                      r"|(?<![0-9])[0-9]{1,3}[ ]?单元[ ]?[0-9]{1,5}[ ]?室?")
_ADDR_EN = re.compile(r"(?<![A-Za-z0-9])[0-9]{1,4}[A-Za-z]?,? (?:[A-Z][a-z]+ ){1,3}(?:Street|St|Road|Rd|Avenue|Ave|Lane|Ln"
                      r"|Close|Drive|Dr|Way|Place|Pl|Court|Ct|Gardens|Square|Sq|Crescent|Terrace|Grove|Hill|Row|Mews|Walk)"
                      r"(?![A-Za-z])\.?")
_ADDR_STOP = set("在住到于去从是的和与及家我你他她们了")
_ADMIN = set("区县市镇乡省")
# 区、县连着后面的路名、小区名（「西湖区文三路」「钱塘区金沙湖畔花园」），或者前面是「市」「省」（「杭州市西湖区」）：
# 城市以下的地方，没有门牌也换。「小区」「社区」「园区」这类不是地名的不算。只认两个字的区县名
_DISTRICT = re.compile(r"[一-鿿]{2}[区县](?:[一-鿿]{0,6}?(?:路|街|大道|巷|弄|胡同|花园|小区|苑|公寓|新村|家园|大厦|广场))?")
_NOT_DISTRICT = set("小社园校郊景城市山片专辖街营禁灾分战老")
_NUM = re.compile(r"(?<![0-9A-Za-z_])(?<![A-Za-z0-9]-)\(?[0-9](?:[ .\-/()]{0,2}[0-9])+\)?(?![0-9A-Za-z_])(?!-[A-Za-z0-9])")
_ZH_NUM = re.compile(r"[零〇一二三四五六七八九]{7,}")
# 公司、机构的简称：去掉这些尾巴（「合一律师事务所」也写成「合一律所」，「青石科技有限公司」也写成「青石科技」）
_ORG_TAILS = (("律师事务所", "律所"), ("股份有限公司", ""), ("有限责任公司", ""), ("有限公司", ""), (" Limited", ""),
              (" Ltd", ""), (" LLC", ""), (" Inc", ""), (" PLC", ""), (" GmbH", ""))
_ZH_DIGITS = str.maketrans("零〇一二三四五六七八九", "00123456789")
_CODE_TOKEN = re.compile(r"(?<![A-Za-z0-9_-])(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9](?:[A-Za-z0-9_-]*[A-Za-z0-9])?"
                         r"(?![A-Za-z0-9_-])")

_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)


def id_ok(s: str) -> bool:
    """中国身份证的校验位（只拿来区分 18 位里哪些更像身份证；校验位不对的照样换）。"""
    return "10X98765432"[sum(int(c) * w for c, w in zip(s, _ID_WEIGHTS)) % 11] == s[17].upper()


def luhn_ok(s: str) -> bool:
    digits = [int(c) for c in s if c in "0123456789"]
    total = sum(d if i % 2 == 0 else (d * 2 - 9 if d > 4 else d * 2) for i, d in enumerate(reversed(digits)))
    return total % 10 == 0


def iban_ok(s: str) -> bool:
    s = s.replace(" ", "")
    n = "".join(str(int(c, 36)) for c in s[4:] + s[:4])
    return int(n) % 97 == 1


def _digits(s: str) -> str:
    return re.sub(r"[^0-9]", "", s)


def _uk_ok(s: str) -> bool:
    return len(_digits(s)) in (10, 11)


def national(digits: str) -> str:
    """同一个号码带不带国际区号算一个：+86 138… → 138…，0044 7700… → 07700…。"""
    if digits.startswith("00"):
        digits = digits[2:]
    if digits.startswith("86") and len(digits) == 13:
        return digits[2:]
    if digits.startswith("440") and len(digits) == 13:
        return digits[2:]
    if digits.startswith("44") and len(digits) == 12:
        return "0" + digits[2:]
    return digits


def _intl(s: str) -> str | None:
    """带国际区号的号码：位数（8–15）对就是。后面粘着别的数字的，一组一组去掉再看。"""
    while len(_digits(s)) > 15 and re.search(r"[ .\-/]", s):
        s = re.split(r"[ .\-/](?=[^ .\-/]*$)", s)[0]
    return s if 8 <= len(_digits(s)) <= 15 else None


def is_random(s: str) -> bool:
    """很长的高熵串（像 key、令牌）：32 位以上的十六进制；或者大小写字母和数字都有、熵高、没有长串小写（不像代码里的名字），
    也不是横线、下划线连起来的几小段（像文件名、编号）。"""
    if re.fullmatch(r"[0-9a-fA-F]{32,}", s) and re.search(r"[0-9]", s) and re.search(r"[a-fA-F]", s):
        return True
    if not (re.search(r"[0-9]", s) and re.search(r"[a-z]", s) and re.search(r"[A-Z]", s)):
        return False
    parts = re.split(r"[-_]", s)
    if len(parts) >= 3 and max(map(len, parts)) <= 8:     # 下划线、横线连起来的几小段：像文件名、编号，不像 key
        return False
    words = re.findall(r"[A-Z]?[a-z]{4,}", s)               # 像单词的片段
    return (secret_rules.entropy(s) >= 4.0 and sum(map(len, words)) <= len(s) * 0.35
            and max(map(len, re.findall(r"[a-z]+", s)), default=0) <= 6)


def _public(host: str) -> bool:
    h = host.lower().removeprefix("www.")
    return h in PUBLIC_HOSTS or any(h == d or h.endswith("." + d) for d in PUBLIC_DOMAINS)


# ───────────── 换的办法 ─────────────

Piece = tuple[str, bool]                              # （文字，换过了、不再动）
Finder = Callable[[str], Iterator[tuple[int, int, str]]]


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


@dataclass(frozen=True)
class _Form:
    """一种写法：在折叠过的文字里找 s。"""
    s: str
    cat: str
    name: str
    also: tuple[str, ...]
    digits: bool = False      # 号码：只看数字，两边不能再是数字


def _ascii_alnum(c: str) -> bool:
    return c.isascii() and c.isalnum()


def _clash(edge: str, neighbor: str) -> bool:
    """边上的字和旁边的字连在一起（都是英文字母，或者都是数字）：不算这个词。"""
    return (edge.isdigit() and neighbor.isdigit()) or (edge.isascii() and edge.isalpha()
                                                       and neighbor.isascii() and neighbor.isalpha())


def _hits(text: str, forms: list[_Form]) -> list[tuple[int, int, _Form]]:
    """在折叠过的文字里找各种写法，映射回原文；长的优先，不重叠。英文、数字开头结尾的写法，旁边不能再连着同一类字；
    英文名字嵌在用户名里（zhangsan88、limingzhou_1990），整个词换掉。"""
    f, idx = fold(text)
    found = []
    for form in forms:
        at = f.find(form.s)
        while at >= 0:
            a, b = idx[at], idx[at + len(form.s) - 1] + 1
            at = f.find(form.s, at + 1)
            if (a > 0 and _ascii_alnum(form.s[0]) and _clash(form.s[0], text[a - 1])) or \
               (b < len(text) and _ascii_alnum(form.s[-1]) and _clash(form.s[-1], text[b])):
                continue
            if form.digits and a > 0 and text[a - 1] == "+":
                a -= 1
            if not form.digits and _ascii_alnum(form.s[0]):
                while a > 0 and (_ascii_alnum(text[a - 1]) or text[a - 1] == "_"):
                    a -= 1
            if not form.digits and _ascii_alnum(form.s[-1]):
                while b < len(text) and (_ascii_alnum(text[b]) or text[b] == "_"):
                    b += 1
            found.append((a, b, form))
    taken: list[tuple[int, int, _Form]] = []
    for a, b, form in sorted(found, key=lambda h: (-(h[1] - h[0]), h[0])):
        if all(b <= x or a >= y for x, y, _ in taken):
            taken.append((a, b, form))
    return sorted(taken, key=lambda h: h[0])


_COMPOUND = {"欧阳", "司马", "上官", "诸葛", "东方", "皇甫", "尉迟", "公孙", "慕容", "长孙", "宇文", "司徒", "夏侯", "令狐", "端木",
             "独孤", "南宫", "西门", "申屠", "轩辕", "澹台", "呼延", "百里", "东郭", "太史", "闻人", "赫连", "万俟", "钟离", "宗政",
             "濮阳", "淳于", "单于", "太叔", "仲孙", "司空", "司寇", "左丘", "拓跋", "第五"}


def _syllables(ch: str) -> list[str]:
    out = []
    for s in pinyin(ch, style=Style.NORMAL, heteronym=True)[0]:
        out.append(s)
        if "v" in s:                                    # 吕：lv、lu、lyu（Lü 折叠后是 lu）
            out += [s.replace("v", "u"), s.replace("v", "yu")]
    return list(dict.fromkeys(out))


def pinyin_forms(name: str) -> list[str]:
    """2–4 个汉字的名字的拼音：每个字的各种读音、姓在前和姓在后两种顺序（复姓算一个姓），连写、小写。"""
    chars = key(name)
    if not (2 <= len(chars) <= 4 and all("一" <= c <= "鿿" for c in chars)):
        return []
    sur = 2 if len(chars) >= 3 and chars[:2] in _COMPOUND else 1
    out = []
    for combo in islice(product(*map(_syllables, chars)), 64):
        s, g = "".join(combo[:sur]), "".join(combo[sur:])
        out += [s + g, g + s]
    return list(dict.fromkeys(out))


def _org_short(v: str) -> list[str]:
    """公司、机构名的简称（去掉「有限公司」「Ltd」这类尾巴，「律师事务所」写成「律所」）；剩下不到两个字、是常见公司名的不要。"""
    out = []
    for tail, short in _ORG_TAILS:
        if v.endswith(tail) and len(key(s := v[:-len(tail)].rstrip(" ,.") + short)) >= 2 and key(s) not in PUBLIC_KEYS:
            out.append(s)
    return out


def _number_like(v: str) -> bool:
    return bool(re.fullmatch(r"[0-9+()\s.\-/]+", v)) and len(_digits(v)) >= 6


def _number_forms(v: str) -> list[str]:
    d = _digits(v)
    n = national(d)
    forms = {d, n}
    if re.fullmatch(r"1[3-9][0-9]{9}", n):
        forms |= {"86" + n, "0086" + n}
    if re.fullmatch(r"0[1-9][0-9]{8,9}", n):
        forms |= {"44" + n[1:], "0044" + n[1:], "440" + n[1:]}
    return sorted(forms, key=len, reverse=True)


class Pseudonymizer:
    """一轮对话里换代号：apply() 换要发的每一段，final_check() 在发出前把整段外发内容再查一遍。

    entities：本地模型列的（类别，原文）；seen：查到的屏幕描述、总结里认出的专有名词（只在最后一查里用）。
    heard：口述备忘里听着像词典里名字的写法（原文的写法，词典的写法）（homophones.py）：换成词典里那个名字的代号，
    对照表里只记词典的写法；词典的写法现在已经不在词典里（或挪到了「不换」）的不换。
    memory：秘书记住的事里要换代号的值（类别，原文）（secretary/memory.py）：换的时候最先认（在认日期、号码、地址那些
    写法之前，生日这类日期也换），最后一查也认；词典里有的照词典的类别和写法。
    removed：删掉的密钥（类型、几个字，不留原文）；caught：最后一查拦下的（真值、换成的代号、原文里的写法）。"""

    def __init__(self, book: Codebook, dictionary: Dictionary, turn: int, entities: Iterable[tuple[str, str]] = (),
                 seen: Iterable[str] = (), heard: Iterable[tuple[str, str]] = (),
                 memory: Iterable[tuple[str, str]] = ()):
        self.book, self.dictionary, self.turn = book, dictionary, turn
        self.removed: list[dict] = []
        self.caught: list[dict] = []
        named = {key(v) for _, values in dictionary.entries for v in values}
        self._keep_words = [v for v in dictionary.keep if key(v) not in named and len(key(v)) >= 2]
        self._kept = {key(v) for v in self._keep_words}
        self._dict = {key(v): (cat, values[0], tuple(values)) for cat, values in dictionary.entries for v in values}
        rows = {**{key(v): (OTHER, v, (v,)) for v in dictionary.pending if key(v) not in self._kept}, **self._dict}
        # 先到先得：词典 > 记住的事 > 备忘里的同音写法 > 这个对话已有的代号 > 本地模型列的实体 > 词典「待确认」；
        # 「不换」压过后面五种
        targets = [(cat, values[0], tuple(values), v, True) for cat, values in dictionary.entries for v in values]
        mem = [(*d, v, d[0] in PERSONS) for cat, v in memory if key(v) not in self._kept
               for d in [self._dict.get(key(v), (cat, v, (v,)))]]
        targets += mem
        targets += [(*rows[key(name)], h, True) for h, name in heard if key(name) in rows]
        targets += [(c["category"], c["value"], (c["value"],), c["value"], c["category"] in PERSONS)
                    for c in book.codes if c["category"] not in STRUCTURAL]
        targets += [(cat, v, (v,), v, cat in PERSONS) for cat, v in entities]
        targets += [(OTHER, v, (v,), v, True) for v in dictionary.pending]
        targets += [(cat, name, also, s, False) for cat, name, also, v, _ in list(targets) if cat in ("公司", "机构")
                    for s in _org_short(v)]
        self._targets = [t for t in targets if t[3] in {v for _, vs in dictionary.entries for v in vs}
                         or key(t[3]) not in self._kept]
        self._seen = [(OTHER, v, (v,), v, False) for v in seen if key(v) not in PUBLIC_KEYS and key(v) not in self._kept]
        self._apply_forms = self._forms(self._targets, phonetic=False)
        self._memory_forms = self._forms(mem, phonetic=False)
        self._keep_forms = self._forms([(KEEP, v, (v,), v, False) for v in self._keep_words], phonetic=False)

    @staticmethod
    def _forms(targets, phonetic: bool) -> list[_Form]:
        out: dict[str, _Form] = {}
        for cat, name, also, v, person in targets:
            if _number_like(v):
                for s in _number_forms(v):
                    out.setdefault(s, _Form(s, cat, name, also, digits=True))
                continue
            s = key(v)
            if len(s) >= 2:
                out.setdefault(s, _Form(s, cat, name, also))
            if phonetic and (person or cat == ME):
                for p in pinyin_forms(v):
                    out.setdefault(p, _Form(p, cat, name, also))
        return list(out.values())

    def _protected(self, text: str) -> list[Piece]:
        """这本对照表里有的代号、已经删掉的密钥：不再动。别的长得像代号的照常查。"""
        out: list[Piece] = []
        at = 0
        for m in re.finditer(f"{CODE_RE.pattern}|{re.escape(SECRET)}", text):
            if m.group() == SECRET or self.book.get(canonical(m)):
                out += [(text[at:m.start()], False), (m.group(), True)]
                at = m.end()
        out.append((text[at:], False))
        return [p for p in out if p[0]]

    def _code(self, category: str, value: str, host: str | None = None) -> str:
        """正则认出来的：词典里有就照词典的类别和名字（词典「你」那一节的号码、邮箱照样编号，不写成「你」）；
        「不换」里有的原样留着。"""
        if key(value) in self._kept:
            return value
        cat, name, also = self._dict.get(key(value), (category, value, (value,)))
        if cat == ME:
            cat, name, also = category, value, (value,)
        if category == "电话":
            also = (*also, national(_digits(value)))
        return self.book.code(cat, name, self.turn, also, host)

    def _target(self, cat: str, name: str, also: tuple[str, ...]) -> str:
        return ME if cat == ME else self.book.code(cat, name, self.turn, also)

    # 每一类一个 Finder：在一段还没换过的文字里，给出（开始，结束，换成什么），按位置排好、不重叠

    def _drop(self, kind: str, a: int, b: int) -> tuple[int, int, str]:
        self.removed.append({"type": kind, "chars": b - a})
        return a, b, SECRET

    def _secrets(self, rx: re.Pattern, kind: str) -> Finder:
        def find(text):
            for m in rx.finditer(text):
                g = next((g for g in _SECRET_GROUPS if g in rx.groupindex and m.group(g)), 0)
                yield self._drop(kind, m.start(g), m.end(g))
        return find

    def _gitleaks(self, rule) -> Finder:
        def find(text):
            for a, b in secret_rules.matches(rule, text):
                yield self._drop(f"gitleaks:{rule.id}", a, b)
        return find

    def _keep(self, text: str) -> Iterator[tuple[int, int, str]]:
        for a, b, _ in _hits(text, self._keep_forms):
            yield a, b, text[a:b]

    def _url(self, text: str, m: re.Match, scheme: str) -> tuple[int, int, str]:
        rest = (m["rest"] or "").rstrip(".,;:!?)]}'\"")
        end = m.end("port") if m["port"] else m.end("host")
        end += len(rest)
        if m.groupdict().get("user") is not None:
            self.removed.append({"type": "网址里的账号密码", "chars": len(m["user"]) + 1})
        host = m["host"]
        if not _public(host):
            return m.start(), end, self._code("网址", scheme + host + (m["port"] or "") + rest)
        head = scheme + host + (m["port"] or "")
        if not rest.strip("/"):
            return m.start(), end, head + rest
        slash = "/" if rest.startswith("/") else ""
        return m.start(), end, head + slash + self._code("网址", rest[len(slash):], host.lower().removeprefix("www."))

    def _scheme_urls(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _SCHEME_URL.finditer(text):
            yield self._url(text, m, m["scheme"])

    def _bare_urls(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _BARE_URL.finditer(text):
            if m["rest"] or m["host"].lower().startswith("www.") or m["tld"].lower() in _BARE_TLD:
                yield self._url(text, m, "")

    def _emails_at(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _EMAIL_AT.finditer(text):
            s = m.group()
            if re.search(r"[\[({]", s) or re.search(r"(?i)[ \t]dot[ \t]", s):    # 光是「x at y.com」不算（英文里太常见）
                yield m.start(), m.end(), self._code("邮箱", s)

    def _home(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _HOME.finditer(text):
            yield m.start(), m.end(), "~"

    def _volumes(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _VOLUME.finditer(text):
            yield m.start(), m.end(), self._code("路径", m.group())

    def _random(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _TOKEN.finditer(text):
            if is_random(m.group()):
                yield self._drop("高熵串", m.start(), m.end())

    def _regex(self, rx: re.Pattern, category: str, ok: Callable[[str], bool] = lambda s: True,
               group: str | int = 0) -> Finder:
        def find(text):
            for m in rx.finditer(text):
                g = group if isinstance(group, int) or m.group(group) else 0
                if m.group(g) and ok(m.group(g)):
                    yield m.start(g), m.end(g), self._code(category, m.group(g))
        return find

    def _wechat(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _WECHAT.finditer(text):
            g = "v" if m["v"] else "w"
            yield m.start(g), m.end(g), self._code("账号", m.group(g))

    def _handles(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _HANDLE.finditer(text):
            if m.group()[1:].lower() not in _NOT_HANDLES:
                yield m.start(), m.end(), self._code("账号", m.group())

    def _user_at_host(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _USER_AT_HOST.finditer(text):
            yield m.start(), m.end(), self._code("邮箱" if m.group().lower().endswith("@localhost") else "账号", m.group())

    def _phones_intl(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _PHONE_INTL.finditer(text):
            s = _intl(m.group())
            if s:
                yield m.start(), m.start() + len(s), self._code("电话", s.strip("()") if s.count("(") != s.count(")") else s)

    @staticmethod
    def _owner(text: str, at: int, longest: int, stop: set[str] = frozenset()) -> int:
        """at 往左的人名、路名：最多 longest 个汉字，遇到不是汉字的、「在」「住」这类字或 stop 里的字就停。"""
        a = at
        while (a > 0 and at - a < longest and "一" <= text[a - 1] <= "鿿" and text[a - 1] not in _ADDR_STOP
               and text[a - 1] not in stop):
            a -= 1
        return a

    def _devices_zh(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _DEVICE_ZH.finditer(text):
            a = self._owner(text, m.start(), 3)
            owner = text[a:m.start()]
            if owner and owner not in _PRONOUNS and self._dict.get(key(owner), ("",))[0] != ME:
                yield a, m.end(), self._code("设备", text[a:m.end()])

    def _addresses(self, text: str) -> Iterator[tuple[int, int, str]]:
        last = 0
        for m in _ADDR_ZH.finditer(text):
            a = m.start()
            if m.group()[0] in "路街大巷弄胡":
                a = self._owner(text, a, 4, _ADMIN)
                if a == m.start():
                    continue                                       # 没有路名：不像门牌
            else:
                a = self._owner(text, a, 6, _ADMIN)                # 前面的小区、大楼名：「金沙湖畔花园7幢」一起换
            if a > 0 and text[a - 1] in _ADMIN and (b := self._owner(text, a - 1, 3, _ADMIN)) < a - 1:
                a = b                                              # 前面是「朝阳区」这样的：一起换
            a = max(a, last)
            last = m.end()
            yield a, m.end(), self._code("地址", text[a:m.end()])

    def _districts(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _DISTRICT.finditer(text):
            s = m.group()
            if s[1] in _NOT_DISTRICT or any(c in _ADDR_STOP for c in s):
                continue
            if len(s) == 3 and (m.start() == 0 or text[m.start() - 1] not in "市省"):
                continue                                           # 单独一个「XX区」：前面是「市」「省」才算
            yield m.start(), m.end(), self._code("地点", s)

    def _keep_numbers(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _KEEP_NUM.finditer(text):
            yield m.start(), m.end(), m.group()

    def _numbers(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _NUM.finditer(text):
            s = m.group()
            if s.count("(") != s.count(")"):
                s = s.strip("()")
                a = m.start() + m.group().index(s)
            else:
                a = m.start()
            if len(_digits(s)) >= 7:
                yield a, a + len(s), self._code("号码", s)

    def _zh_numbers(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _ZH_NUM.finditer(text):
            d = m.group().translate(_ZH_DIGITS)
            yield m.start(), m.end(), self._code("电话" if re.fullmatch(r"1[3-9][0-9]{9}", d) else "号码", d)

    def _code_tokens(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _CODE_TOKEN.finditer(text):
            if any(len(_digits(part)) >= 6 for part in re.split(r"[-_]", m.group())):
                yield m.start(), m.end(), self._code("编号", m.group())

    def _names(self, text: str) -> Iterator[tuple[int, int, str]]:
        for a, b, form in _hits(text, self._apply_forms):
            yield a, b, self._target(form.cat, form.name, form.also)

    def _memory(self, text: str) -> Iterator[tuple[int, int, str]]:
        for a, b, form in _hits(text, self._memory_forms):
            yield a, b, self._target(form.cat, form.name, form.also)

    def apply(self, text: str) -> str:
        """换成代号。"""
        text = normalize(text)
        ps = self._protected(text)
        for kind, rx in _SECRETS[:2]:
            ps = _sub(ps, self._secrets(rx, kind))
        for rule in secret_rules.rules_for(text):
            ps = _sub(ps, self._gitleaks(rule))
        for kind, rx in _SECRETS[2:]:
            ps = _sub(ps, self._secrets(rx, kind))
        for find in (self._scheme_urls, self._regex(_EMAIL, "邮箱"), self._emails_at, self._bare_urls, self._keep,
                     self._memory, self._home, self._volumes, self._random,
                     self._regex(_ID, "证件"), self._regex(_PASSPORT, "证件"), self._regex(_NI, "证件"),
                     self._regex(_IBAN, "银行账户", iban_ok), self._regex(_SORT_CODE, "银行账户", group="v"),
                     self._regex(_CARD, "银行卡", luhn_ok), self._code_tokens, self._keep_numbers,
                     self._phones_intl, self._regex(_PHONE_CN, "电话"), self._regex(_PHONE_CN_LAND, "电话"),
                     self._regex(_PHONE_UK, "电话", _uk_ok), self._regex(_PHONE_US, "电话"), self._regex(_IP, "IP"),
                     self._regex(_QQ, "账号", group="v"), self._wechat, self._handles, self._user_at_host,
                     self._regex(_DEVICE, "设备"), self._devices_zh, self._regex(_PLATE, "车牌"),
                     self._regex(_POSTCODE, "邮编"), self._addresses, self._districts, self._regex(_ADDR_EN, "地址"),
                     self._names, self._zh_numbers, self._numbers):
            ps = _sub(ps, find)
        return _join(ps)

    def final_check(self, text: str, others: Iterable[tuple[str, str]] = ()) -> str:
        """发出前最后一查：词典、这个对话的对照表、这一轮本地模型列的实体、词典「待确认」、屏幕上认出的专有名词、
        others（别的对话的对照表里的（类别，真值），只用 GLOBAL 那几类）；名字也认拼音。查到就换成代号，记进 caught。"""
        text = normalize(text)
        targets = [*self._targets,
                   *[(c["category"], c["value"], (c["value"],), c["value"], c["category"] in PERSONS)
                     for c in self.book.codes if c["category"] not in STRUCTURAL],
                   *self._seen,
                   *[(cat, v, (v,), v, cat in PERSONS) for cat, v in others
                     if cat in GLOBAL and key(v) not in self._kept]]
        forms = self._forms(targets, phonetic=True)
        ps = _sub(self._protected(text), self._keep)

        def find(piece):
            for a, b, form in _hits(piece, forms):
                new = self._target(form.cat, form.name, form.also)
                self.caught.append({"value": form.name, "code": new, "found": piece[a:b]})
                yield a, b, new
        return _join(_sub(ps, find))


# ───────────── 换回 ─────────────

_LINK_TAIL = re.compile(r"\S*$")


def _in_link(before: str) -> str | None:
    """代号前面的文字说明它在网址、Markdown 链接或图片地址、HTML 属性里：返回所在网址到代号为止的那一段，不在返回 None。"""
    run = _LINK_TAIL.search(before).group()
    paren = before.rfind("](")
    if paren >= 0 and not re.search(r"[)\s]", before[paren + 2:]):
        return before[paren + 2:]
    if re.search(r"://|^www\.|(?:src|href)=|[A-Za-z0-9-]+\.[A-Za-z]{2,}[/?#]", run, re.IGNORECASE):
        return run
    return None


class Restorer:
    """边收边换回真名。遇到 < 先扣住后面的字，等到 > 再整体换回；扣了 16 个字还没等到 > 就原样放出去。
    也认 <人物 1>、＜人物1＞。只换这个对话里确实发出去过的代号（sent）；对照表里没有、没发出去过的原样留着，记进 unknown。
    网址、Markdown 链接和图片地址、HTML 属性里的代号不换回（记进 in_links）：免得云端把真名拼进一个会被打开的地址。
    例外：留了主机的网址代号（<网址N>），前面正好是原来那个主机，照常换回。"""

    def __init__(self, book: Codebook, sent: Iterable[str]):
        self.book = book
        self.sent = set(sent)
        self.unknown: list[str] = []
        self.in_links: list[str] = []
        self.buf = ""
        self.tail = ""          # 已经放出去的原文（云端写的）的最后一段：判断代号在不在链接里

    def feed(self, chunk: str) -> str:
        """收一块，返回现在能放出去的（已换回）。"""
        self.buf += chunk
        cut = len(self.buf)
        for k in range(max(0, len(self.buf) - HOLD - 1), len(self.buf)):
            if self.buf[k] in "<＜" and not any(c in ">＞" for c in self.buf[k + 1:]):
                cut = k
                break
        out, self.buf = self.buf[:cut], self.buf[cut:]
        return self._swap(out)

    def flush(self) -> str:
        out, self.buf = self.buf, ""
        return self._swap(out)

    def _swap(self, text: str) -> str:
        parts, at = [], 0
        for m in CODE_RE.finditer(text):
            parts.append(text[at:m.start()])
            parts.append(self._one(m, self.tail + text[:m.start()]))
            at = m.end()
        parts.append(text[at:])
        self.tail = (self.tail + text)[-400:]
        return "".join(parts)

    def _one(self, m: re.Match, before: str) -> str:
        code = canonical(m)
        c = self.book.get(code)
        if c is None or code not in self.sent:
            self.unknown.append(m.group())
            return m.group()
        link = _in_link(before)
        if link is not None:
            host = re.match(r"(?:[A-Za-z][A-Za-z0-9+.-]*://)?(?:www\.)?([^/\s]+)/$", link)
            if not (c.get("host") and host and host.group(1).lower() == c["host"]):
                self.in_links.append(m.group())
                return m.group()
        return c["value"]
