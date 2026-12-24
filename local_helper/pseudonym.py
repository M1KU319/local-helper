"""换成代号、发出前最后一查、边收边换回。秘书网关（gateway.py）用；这里不连网、不碰数据库。做法见 docs/秘书网关.md。

代号写成 <人物1>、<公司2>、<电话1>：类别 + 编号。每个对话一本对照表（Codebook）：同一对话里同一个真值始终是同一个代号，
换一个对话重新编号。用户本人（词典里「你」那一节）写成「你」。认不准的一律换掉：回答在本机会换回来。

先后次序，换、最后一查、再看一遍都照它：
  · 知道是隐私的（_private：词典、记住的事、代号表、本地模型列的、按写法认的号码），什么放行的规则都压不过；唯一的例外是用户自己写在「不换」里、
    和它整个相等的那个词（_let）。
  · 放行（_release、open_name、common）只认整个对得上，锁住的只是那几个字，不往两边扩。
  · 像号码的先当号码：电话、卡、证件、账号排在金额、日期、编号前面。
  · 两个不同的人、不同的号不会是同一个代号（identity、_owner_of）；拿不准就给两个：一个简称、一个名两家都有的（notice 先把要发的每一段看一遍），
    旁边还连着别的名字的（_whole_en、_other_org），都另编一个号。
  · 密码、口令、验证码删掉，不编代号。换以前先把要发的每一段（notice）、他在这个对话里说过的每一句（recall）看一遍：哪一段写明是密码的，别的几段里也删。
  · 类别只有固定的几种（CATEGORIES）：词典里自起的节名写成「其他」。

Pseudonymizer.apply()：先规范化（normalize：NFKC，去掉 Unicode Cf 类字符），再按这个顺序换（rules），换过的地方不再动：
  1. 密钥、密码、令牌、验证码：删掉，写成 [已删除的密钥]，不进对照表。gitleaks 的规则表 + 这里补的写法（中文、JSON、Basic……）+ 写明是密码的（_passwords）
     + 网址里冒号到 @ 的那一段（_login_urls）；这几样删过的值（_note），别处再出现也删（_repeated）。
  2. 网址（带不带协议都认）：userinfo 删掉；主机整个在公开名单里的留主机、路径换成代号，别的（用户自己能起的子域名也是）整个网址换成代号。邮箱（含 at/dot 写法）。
  3. 放行的先锁住（_release）：「不换」里的词、官方表格的编号（「P85 表」「SA100」，_form_names）、漏洞和标准的编号（_public_ids）。
  4. 本地模型列的整段地址、地点、号码（还有词典、这个对话的对照表里的这几类），规则会把它切开的，先整段换成一个代号（_listed）。
     列的先拆过（_pieces）：省市、号码前面的说明留在外面；日期、时间、金额不换（_dated），列成了号码的看那一处的前后（_number_here）；很短的号码看前后的字（_numbered）。
  5. 标签说了是人名、生日的（_labelled）：「姓（拼音）」填「ZHANG」，First name: Mingyuan，上下两行的表单，生日：1990-03-15。
  6. 按写法认的（_shapes，在 _flat 过的文字上找）：路径里的用户名；很长的高熵串（删掉）；经纬度；证件；银行账户、银行卡和尾号；电话；share code、
     订座码、房间号；数字很多的字母数字混合编号、分段的短编号（「KJT-26-11873」，_segmented）→ <编号N>；IP；QQ、微信号、@用户名、用户@主机；设备名；
     车牌；邮编；门牌地址（路名、小区名从哪个字开始：_name_start）；城市以下的区县、乡镇、村，和跟着的路名。
  7. 按尾巴认的单位名（_orgs）。
  8. 名字（_names）：词典、口述备忘里听着像词典里名字的写法（heard，和词典里那个名字同一个代号）、这个对话已有的代号、
     本地模型列的实体、词典「待确认」。在折叠过的写法上找（见 fold），不跨过标点去配（见 _joined）；抢同一个地方时
     词典的先，其次长的先；长的把词典的整个包在里面的，长的先（见 _hits）；字咬在一起的整段换（_bitten）。
     程序认出来的单位名的简称排在 9 的后面（_org_shorts），只在剩下的字里找。
     人名也认拼音；认得的人只写名（明远、Mingyuan）也认，名本身是平常的词的不认（_parts、_ordinary）。
  9. 称呼、落款这种位置上认得的人的名和姓（_calls）：「Hi Lei」「Dear Mr Zhang」「陈阿姨」「小张」。「三年级 2 班」整个换。
     和平常的词同形的英文名（Will、Grace、May）在 8、9、scan 里都不换：全文换完以后，一处一处问本机模型这一处是不是人（spots、settle）。
  10. 写着是他的单号、账号的（_his_numbers）；日期、金额、版本号原样留着（_keep_numbers）；剩下 7 位以上的数字串 → <号码N>。
  最后，紧挨着地址、地点代号的门牌零头（Flat 2、no. 212）并进地址代号；紧挨着班级代号的年级和「班」（Year 3 <Willow 班>）并进那个代号。
Pseudonymizer.final_check()：发出前最后一查。3、8、9 三步再走一遍（_look），加上屏幕描述和总结里认出的专有名词、别的对话的对照表。查到就换，记进 caught。
Pseudonymizer.scan()：发出前再看一遍，本地模型列的还剩的名字、号码当成这一轮列的，照同一个 _look 再找一遍（正好是一家去掉尾巴的简称，用全称的代号，_short_for；列的整段地址、
号码里夹着代号的，连代号换成一个新的），密码在每一条里都删掉，记进 scanned。
Pseudonymizer.spots()、settle()：最后一步（gateway.worded）。和平常的词同形的英文名，列出每一处给本机模型认，是人的那几处换，记进 scanned。
Restorer：边收边换回，见它的说明。

正则不用 \\b、\\w：名字和号码常夹在中文里（「昨天张三说」「电话13812345678吧」），\\b、\\w 在这里认不出边界。字符类只用 ASCII。
"""

from __future__ import annotations

import importlib.util
import re
import string
import unicodedata
from bisect import bisect_left, bisect_right, insort
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from functools import cached_property, lru_cache
from heapq import heappop, heappush
from itertools import accumulate, islice, product
from pathlib import Path
from typing import Callable, Iterable, Iterator
from urllib.parse import unquote

import opencc
from pypinyin import Style, pinyin

from . import handfile, open_names, secret_rules
from .public_names import (_WORLD, CITIES, COMMON_WORDS, KIN, LOCAL_TOO, NAME_WORDS, NAMES, OWN_ZONES, PLAIN_NAMES, PUBLIC_DOMAINS, PUBLIC_HOSTS, RULE_WORDS, RULES, RULES_CAPS,
                           SITE_PARTS, TITLES, TRADE_WORDS)

ME = "你"
PENDING = "待确认"
KEEP = "不换"
ENTITY_TYPES = ("人物", "公司", "机构", "项目", "地点", "地址", "账号", "车牌", "设备", "证件", "号码", "单号")  # 本地模型列实体用的类别
NUMBERS = ("车牌", "证件", "号码", "单号")                  # 其中号码一类的：没有数字的不换、不当名字记进词典
WHOLE = ("地址", "地点", *NUMBERS)      # 本地模型列了就整段换、规则不许切开的几类（Pseudonymizer._listed）
OTHER = "其他"            # 本地模型给的类别不在上面、词典「待确认」、屏幕上认出的专有名词：记成这一类
PASSWORD = "密码"          # 再看一遍列出来的密码、口令、验证码：删掉，不编代号
STRUCTURAL = ("网址", "IP", "姓名", "生日")   # 只由正则按位置认：真值不拿去别处匹配。姓名、生日：拆开写的姓和名、不带年的生日（整的记成人物、日期）
CATEGORIES = (*ENTITY_TYPES, "电话", "邮箱", "银行卡", "银行账户", "尾号", "邮编", "编号", "日期", "路径", "网址", "IP", OTHER)      # 代号的类别只有这几种（另有 STRUCTURAL）
GLOBAL = ("人物", "公司", "机构", "地址", "电话", "邮箱", "证件", "银行卡", "银行账户", "号码", "编号", "单号", "车牌",
          "账号", "设备", "邮编")   # 别的对话的对照表只拿这几类来拦
PERSONS = ("人物",)        # 这一类也认拼音、只写名、姓加称呼（拼音：词典里 2–4 个汉字的都认，不看节名）
SECRET = "[已删除的密钥]"

CODE_RE = re.compile(r"[<＜][ ]?(?P<cat>[一-鿿]{1,6}|IP)[ ]?(?P<n>[0-9]{1,4})[ ]?[>＞]")
_HALF_CODE = re.compile(r"[<＜][ ]?(?:[一-鿿]{0,6}|I|IP)[ ]?[0-9]{0,4}[ ]?")          # 代号写到一半


# ───────────── 规范化和折叠 ─────────────

@lru_cache(maxsize=1 << 17)
def normalize(text: str) -> str:
    """外发的文字先规范化：NFKC（全角变半角），去掉 Unicode Cf 类字符（零宽字符、方向控制符、软连字符……）。"""
    return "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf")


_T2S = opencc.OpenCC("t2s")
_SEPARATORS = set(" -_.·・/\\,，、|()（）[]【】{}<>《》'\"‘’“”`:：;；+=~*&#!！?？")


_PLAIN_LATIN = {"ł": "l", "ø": "o", "đ": "d", "ð": "d", "ħ": "h", "ı": "i", "æ": "ae", "œ": "oe", "þ": "th"}          # Unicode 不拆成字母加音标的


@lru_cache(maxsize=1 << 16)
def _fold_char(ch: str) -> str:
    if ch.isspace() or ch in _SEPARATORS or (kind := unicodedata.category(ch)) in ("Cf", "Pd") or ch == "−":
        return ""
    if kind == "Nd":                                    # 别的文字的数字（٠٧٧٠٠）
        return str(unicodedata.digit(ch))
    if "㐀" <= ch <= "鿿" or "豈" <= ch <= "﫿":
        ch = _T2S.convert(ch)
    return "".join(_PLAIN_LATIN.get(c, c) for c in "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c)).casefold())


@lru_cache(maxsize=1 << 16)
def _simple_char(ch: str) -> str:
    return c if "㐀" <= ch <= "鿿" and len(c := _T2S.convert(ch)) == 1 else ch


def simplified(text: str) -> str:
    """繁体字一个字一个字换成简体（长度不变，位置对得上），别的字不动。"""
    return text if text.isascii() else "".join(map(_simple_char, text))


def fold(text: str) -> tuple[str, list[int]]:
    """匹配用的折叠写法：不分大小写、繁转简、去掉组合音标（Zhāng → zhang）、去掉分隔符和空白；
    返回（折叠后的文字，每个字在原文里的位置）。"""
    out, idx = [], []
    for i, ch in enumerate(text):
        for c in _fold_char(ch):
            out.append(c)
            idx.append(i)
    return "".join(out), idx


@lru_cache(maxsize=1 << 17)
def key(v: str) -> str:
    """同一个真值的不同写法（大小写、繁简、全角半角、空格、标点、声调）算一个。找写法用它；是不是同一个真值看 identity。"""
    return fold(v)[0]


@lru_cache(maxsize=1 << 12)
def _flat_char(ch: str) -> str:
    kind = unicodedata.category(ch)
    if ch in "_−" or kind == "Pd":
        return "-"
    if ch in "·・•‧∙":
        return "."
    if kind == "Nd":
        return str(unicodedata.digit(ch))
    return " " if kind == "Zs" or ch == "\t" else ch


def _flat(text: str) -> str:
    """找号码用的写法：各种横线、下划线变成 -，各种点变成 .，别的文字的数字变成 0–9，各种空格变成一种。长度不变，位置和原文对得上。"""
    return text.replace("_", "-").replace("\t", " ") if text.isascii() else "".join(map(_flat_char, text))


PUBLIC_KEYS = {key(n) for n in NAMES}
CITY_KEYS = {key(n) for n in CITIES}
NOT_CITIES = PUBLIC_KEYS - CITY_KEYS
KIN_KEYS = {key(n) for n in KIN}
_OPEN_CITIES = CITY_KEYS - {key(n) for n in LOCAL_TOO}          # 地址里的省市：和本地的镇、区同名的不算


def _made_of(k: str, names: set[str]) -> bool:
    """k 能不能整个拆成 names 里的名字（每个至少两个字）。"""
    ok = [True] + [False] * len(k)                  # ok[i]：前 i 个字能拆
    for i in range(1, len(k) + 1):
        ok[i] = any(ok[j] and k[j:i] in names for j in range(max(0, i - 40), i - 1))
    return ok[-1] and bool(k)


def cities(v: str) -> bool:
    """整个由公开的省、市名拼成（「江苏省苏州市」）。"""
    return _made_of(key(v), CITY_KEYS)


@lru_cache(maxsize=1 << 16)
def public(v: str, category: str = "") -> bool:
    """人人都知道的名字：整个在 public_names.py 的 NAMES 里。几个公开的名字拼得出来的不算（「Swift Notes」是他的项目）。一个名字换不换看 open_name；
    这里只有 NAMES，认他认识的人和单位的短写法、拼音时用它：名单加大了，这些不跟着少认。
    列成人物的只看称呼、身份（KIN）：叫「朝阳」「海东」的人、小名和软件同名的（「小米」「豆包」「Kimi」）照换；
    三个字以上的外国城市的中文名（「曼彻斯特」）没有人叫，不换。"""
    if category in PERSONS:
        return _made_of(key(v), KIN_KEYS) or len(v) >= 3 and v in _TOWN_EN
    return key(v) in PUBLIC_KEYS


COMMON_KEYS = {key(w) for w in COMMON_WORDS}
ONE_WORD = COMMON_KEYS | {key(w) for w in TRADE_WORDS}
_BITS = re.compile(r"[0-9]+(?:[.,][0-9]+)+|[A-Za-z0-9]+(?:['’][A-Za-z]+)?|[一-鿿]|\S")
_HOSTNAME = re.compile(r"(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,24}")
_FILE_EXT = set("pdf doc docx xls xlsx csv txt md ppt pptx key pages numbers jpg jpeg png heic gif mov mp4 mp3 m4a zip".split())
_KIND_TAILS = "科课"          # 「心内科」「游泳课」：说的是一类东西
_UNIT_TYPES = ("公司", "机构", "项目")          # 这几类只认整个名字：几个公开的词、平常的词拼得出来，也可能是一家店、他的项目
_LOCAL_TYPES = ("地点", "地址", "机构")          # 这几类里和本地的镇、区同名的城市（LOCAL_TOO）照换


def _free(units: list[str], i: int) -> bool:
    """拼名字时可以跳过的一小块：标点、符号，年份，金额（前面是货币符号），文件扩展名，中文商品词后面的型号（「按摩椅 A60」，只在最后；
    「Tesco Express M20」的 M20 是邮编，不跳）。"""
    u, last = units[i], i == len(units) - 1
    return (not (u[0].isalnum() or _han(u[0])) or bool(re.fullmatch(r"(?:19|20)[0-9]{2}", u))
            or i > 0 and units[i - 1] in "£$€¥￥" and u[0].isdigit()
            or last and i > 0 and units[i - 1] == "." and u.lower() in _FILE_EXT
            or last and i > 0 and _han(units[i - 1]) and bool(re.fullmatch(r"[A-Z]{1,3}[0-9]{1,4}[A-Z]?", u))
            and any(key("".join(units[k:i])) in COMMON_KEYS for k in range(max(0, i - 4), i)))


@lru_cache(maxsize=1 << 14)
def common(v: str, category: str = "") -> bool:
    """不是名字的东西，不换：整个是一个普通的词（COMMON_WORDS、TRADE_WORDS），常用词表里一个以「科」「课」结尾的词（「心内科」），
    一类班（「奥数班」「三年级重点班」），公开网站的域名（visas-immigration.service.gov.uk）。类别不是公司、机构、项目的，由最多一个公开的名字和普通的词
    拼成的也不换（「英国签证网站」「荣泰按摩椅 A60」「£12.50 代金券」「budget-2027.xlsx」）；列成地点、地址的看 _placed。人名不算。"""
    if category in PERSONS or category == ME:
        return False
    v = normalize(v).strip()
    if (key(v) in ONE_WORD or _HOSTNAME.fullmatch(v) and _public(v) or v[-1:] in _KIND_TAILS and v in _words() or _A_KIND_OF_CLASS.fullmatch(v)):
        return True
    return category not in (*_UNIT_TYPES, "地点", "地址") and _spelled(v, lambda x: False)


def _spelled(v: str, known: Callable[[str], bool]) -> bool:
    """v 能不能整个拆成普通的词（COMMON_WORDS）和最多一个公开的、known 认得的名字。"""
    bits = list(_BITS.finditer(v))
    units = [m.group() for m in bits]
    least = [0] + [2] * len(units)               # 前 i 块拼得出来的话，最少用几个名字；2：拼不出来
    for i in range(len(units)):
        if least[i] > 1:
            continue
        if _free(units, i) or i == len(units) - 1 and units[i] in _KIND_TAILS:
            least[i + 1] = min(least[i + 1], least[i])
        for j in range(i + 1, min(len(units), i + 24) + 1):
            if (k := key("".join(units[i:j]))) in COMMON_KEYS:
                least[j] = min(least[j], least[i])
            elif not least[i] and least[j] > 1 and (k in PUBLIC_KEYS or known(v[bits[i].start():bits[j - 1].end()])):
                least[j] = 1
    return least[-1] < 2 and len(units) > 0


def _placed(v: str, sure: bool = True) -> bool:
    """整个由公开的地名拼成（「浙江省杭州市」「Manchester, UK」「曼彻斯特飞上海」）；和本地的镇、区同名的（LOCAL_TOO）不算。
    两个地名直接连着的，有一个要是国家、省、州：「安康大同」是一家店。
    sure：已经知道列的是地点；不知道的，和人名同形的城市（Phoenix）不算。"""
    bits = list(_BITS.finditer(v))
    ends: list[set[str]] = [{"-"}] + [set() for _ in bits]          # 前 i 块拼得出来的话，最后一块是：隔开的（-）、国家省州（大）、城市（小）
    for i in range(len(bits)):
        if not ends[i]:
            continue
        if not (bits[i][0][0].isalnum() or _han(bits[i][0][0])) or bits[i][0] in "飞到至":
            ends[i + 1].add("-")
        for j in range(i + 1, min(len(bits), i + 24) + 1):
            x = v[bits[i].start():bits[j - 1].end()]
            if (key(x) in (CITY_KEYS if sure else PUBLIC_KEYS) or open_names.place(x, sure)) and (p := open_names.plain(x)) not in open_names.LOCAL:
                if p in open_names.WIDE or x[-1] in "省市":
                    ends[j].add("大")
                elif ends[i] & {"-", "大"}:
                    ends[j].add("小")
    return bool(ends[-1]) and re.search(r"[^\W_]", v) is not None


_RULE_TYPES = ("", OTHER, "公司", "机构", "项目", "证件", "号码", "单号", "编号")
_RULE_KEYS = {key(n) for n in RULES}
_RULE_WORDS = r"(?:[A-Za-z][A-Za-z'’-]*|&|\([A-Za-z ]+\))"
# 「Consumer Rights Act 2015」「Immigration Rules」；尾巴是一般的证书、签证、命令、费用的（_RULE_PAPER），单位不算：可能是一家公司
_RULE_NAME = re.compile(rf"(?:[Tt]he[ ])?(?P<words>{_RULE_WORDS}(?:,?[ ]{_RULE_WORDS}){{0,9}})[ ](?P<tail>Acts?|Regulations?|Rules|Code(?:[ ]of[ ]Practice)?|Byelaws|Directive|Convention|Treaty|Protocol"
                        r"|(?P<paper>Certificate|Licen[cs]e|Permit|[Vv]isa|Route|Test|Document|Declaration|Assessment|Wage|Allowance|Charge|Orders?|Notice|Scheme|Conditions|Requirements?))(?P<year>[ ](?:19|20)[0-9]{2})?")
# 「Section 21」「paragraph 39B」「Appendix FM-SE」「Form N1」；前面可以写着是哪部规定（「UKVI Appendix FM」「GDPR Article 6(1)(f)」）
_RULE_PART = (r"(?:(?i:section|sect\.|s\.|article|art\.)[ ]?(?:[A-Z]{0,2}[0-9]{1,3}[A-Z]{0,2}|[0-9]{4})|(?i:schedule|paragraph|para\.?|clause|regulation|rule|part)[ ]?[0-9]{1,3}[A-Z]{0,3}|(?i:reg\.)[ ]?[0-9]{1,3})"
              r"(?:\.[0-9]{1,3}){0,2}(?:[ ]?\([0-9a-z]{1,4}\))*|(?i:form)[ ](?:[A-Z]{1,2}-?[0-9]{1,3}[A-Z]{0,2}|[0-9]{2,4}(?:-?[A-Z]{1,3})?)"
              r"|(?i:appendix|annex)[ ](?:[A-Z]{1,3}(?:-[A-Z]{1,3})?|[0-9]{1,2})(?:[ ][0-9]+(?:\.[0-9]+)*)?")
_RULE_REF = re.compile(rf"(?:(?P<of>.+?),?[ ])?(?:{_RULE_PART})(?:[ ](?:of[ ])?(?:the[ ])?(?P<under>.+))?")
_RULE_APPENDIX = re.compile(rf"(?i:appendix|annex)[ ](?P<words>{_RULE_WORDS}(?:[ ]{_RULE_WORDS}){{0,5}})")
_RULE_CAPS = re.compile(r"(?P<w>[A-Z][A-Za-z]{1,5}2?)(?P<n>[ -]?[0-9]{1,2})?(?:[ ](?:19|20)[0-9]{2})?")
_RULE_OURS = re.compile(r"(?:ISO|IEC|IEEE|BS|RFC|NIST)(?![A-Za-z]).*|EN[ ]?[0-9]{2,3}(?:-[0-9]{1,2})?|.*[-:](?:19|20)[0-9]{2}")     # 列成号码的，这样的才是标准
_RULE_STANDARD = re.compile(r"(?:BS|EN|ISO|IEC|IEEE|DIN|JIS|ASTM|ANSI|GB|GB/[TZ]|QB|JJG|YY|UL|RFC|NIST|PAS)(?:[ /](?:EN|IEC|ISO|T))*[ -]?(?:SP[ ])?[0-9]{2,5}(?:[-.][0-9]{1,3})*(?:[-:](?:19|20)[0-9]{2})?")
_RULE_ZH = re.compile(r"(?:中华人民共和国)?(?P<words>[一-鿿]{1,30}?)(?:法典|法?(?:实施)?(?:条例|细则)|暂行办法|(?<![办方做书看说想用语句无合违非设魔戏手土])法|(?P<pact>公约))(?P<no>第[零一二三四五六七八九十百千0-9 ]+条(?:第[一二三四五六七八九十0-9]+[款项])?)?")
_ZH_UNIT = re.compile(r"公司|计划|项目|集团|学校|小学|中学|大学|学院|医院|诊所|小区|物业|业主|家长|俱乐部|幼儿园|花园|科技")
_PACT = re.compile(r"国际|联合国|欧洲|海牙|日内瓦|维也纳|巴黎|伯尔尼|申根|华沙|蒙特利尔")


def _rule_zh(v: str) -> bool:
    """「劳动合同法」「工伤保险条例」「反家庭暴力法」：前面全是词表里的词，才是公布的法律（「青栎工作法」「李守法」不是）；公约要是国际的（「兰亭苑管理公约」不是）。"""
    if not (m := _RULE_ZH.fullmatch(v)) or _ZH_UNIT.search(v) or len(v) == 3 and v[0] in _SURNAMES and v not in _words():
        return False
    if m["pact"]:
        return bool(_PACT.search(m["words"]))
    if (law := v[:m.start("no") if m["no"] else None]) in _words() or key(law) in _RULE_KEYS:
        return True
    w = m["words"]
    ok = [True] + [False] * len(w)
    for i in range(1, len(w) + 1):
        ok[i] = ok[i - 1] and w[i - 1] in "反和与及法" or any(ok[j] and w[j:i] in _words() for j in range(max(0, i - 6), i - 1))
    return ok[-1]


@lru_cache(maxsize=1 << 14)
def _rulebook(v: str, category: str = "") -> bool:
    """谁都查得到的法律、规定、条款、标准、官方表格、证书、考试、签证身份（「Consumer Rights Act 2015」「Appendix FM」「GDPR」「ISO 8601」「《民法典》第 577 条」），
    换掉了云端就不知道说的是哪一条。名字里要全是平常的词、公开的名字（「Larkfield School Admissions Code」照换）；后面跟着他自己的号码的（「BRP RZ1234567」）照换。
    列成项目的只认名单里有的、写着年份的法律：「Copper Mountain Route」多半是他自己的项目。"""
    if _han(v.lstrip("《")[:1]):
        return key(v) in _RULE_KEYS or _rule_zh(re.sub(r"[《》 ]", "", v))
    if v[:4] in ("the ", "The "):
        v = v[4:]
    his = category in ("单号", "号码", "编号", "证件")
    if (key(v) in _RULE_KEYS or public(v) or _PUBLIC_ID.fullmatch(v) or _RULE_STANDARD.fullmatch(v) and not (his and not _RULE_OURS.fullmatch(v))
            or (m := _RULE_CAPS.fullmatch(v)) and m["w"] in RULES_CAPS and not (his and m["n"])):
        return True
    if m := _RULE_NAME.fullmatch(v):                       # 写着年份的 Act、Regulations、Directive 是公布的法律；别的，名字里的词都要认得，也不是一家公司
        return bool(m["year"] and re.match("Act|Regulation|Directive", m["tail"])) or category not in ("公司", "项目") and _rule_words(m["words"])
    if (m := _RULE_APPENDIX.fullmatch(v)) and category != "项目" and _rule_words(m["words"]):
        return True
    return bool(m := _RULE_REF.fullmatch(v)) and all(not x or _rulebook(x, category if category == "项目" else "") for x in (m["of"], m["under"]))


def _rule_words(v: str) -> bool:
    return all(w == "&" or w.lower() not in PLAIN_NAMES and (w in RULES_CAPS or w.lower() in RULE_WORDS or public(w) or _en_common(w) or open_names.place(w, True)) for w in re.findall(r"[A-Za-z][A-Za-z'’]*|&", v))


_OPEN_TYPES = ("", OTHER, "公司", "机构", "项目", "地点", "地址")


@lru_cache(maxsize=1 << 16)
def open_name(v: str, category: str = "") -> bool:
    """这个名字不换：整个是人人都知道的名字（public、open_names.py 的大名单：国家、城市、机关、部门、亲属称呼、药名）、法律标准（_rulebook）、不是名字的东西（common）。
    整个对得上才算；几个公开的词拼得出来的，只有两样例外：地点、地址由几个公开的地名拼成（_placed），类别说不准的（其他）由一个公开的名字加普通的词拼成（「波兰签证」）。
    列成人物的只多放行英文的亲属称呼、药名（Qwen 会把一整页药名列成人物）；账号、设备、号码不看大名单（账号「weifang」是他的）。
    和英国的镇、中国的区同名的城市（Kingston、「朝阳」），列成地点、地址、机构的照换。"""
    v = simplified(normalize(v)).strip()
    if category in PERSONS:
        return public(v, category) or open_names.kin(v) or v.isascii() and open_names.drug(v)
    if category in _LOCAL_TYPES and open_names.plain(v) in open_names.LOCAL:
        return False
    if public(v) or common(v, category) or category in _RULE_TYPES and _rulebook(v, category):
        return True
    if category in ("地点", "地址"):
        return _placed(v) or open_names.listed(v, True)
    return category in _OPEN_TYPES and (open_names.listed(v) or category not in _UNIT_TYPES and (_placed(v, False) or _spelled(v, open_names.listed)))


# ───────────── 词典 ─────────────

TEMPLATE = """# 词典

秘书网关把要发给云端的文字换成代号时，先按这里换。一行一个人或一样东西：`- 真名 | 别名 | 别名`，同一行的换成同一个代号。
节名就是代号的类别，用中文（人物、公司、机构、地点、地址、电话、邮箱、账号、设备……）；「你」这一节写你自己的名字、昵称、用户名，都换成「你」；自己起的节名也行，都算「其他」。
「不换」里的词永远不换。「待确认」里的词出现了就换（记成「其他」）。
名字由秘书自己判断、自己往这里记，拿不准的记在「待确认」，用到的时候在对话里问你一句；你写的、改过的、挪过的行它不动，删掉的不再加。
它判成隐私、拿不准的名字，从这里删掉也照样换；不想换的写进「不换」。
名字后面可以写说明：`- 张三（大学同学）`，说明不换；分不清是名字还是说明的都换。整个名字用反引号括起来就原样算一个。
行尾的（N 次）是它记的那个名字见过几次，不用删。只写名、姓加称呼（「三丰」「张总」「老张」「Mr Zhang」）会自动认；小名、外号要加在那一行的别名里，一个字的用不上，它会在后面写明。存盘就生效。

## 你

## 人物

## 公司

## 地点

## 不换
"""

_COUNT = re.compile(r"\s*[（(][0-9]+ ?次[)）]\s*$")      # 程序写进「待确认」的名字后面的（N 次）
_SHORT = re.compile(r"\s*[（(](?:「[^「」]*」)*只有一个字，没用上[)）]\s*$")      # 程序写在一个字的别名后面的（mark_short）
_ITEM = re.compile(r"^\s*(?:[-*+]|[0-9]+[.)])[ \t]+(?P<v>.+?)\s*$")
_BAR = re.compile(r"[|｜]")
_QUOTED = re.compile(r"`([^`]+)`")
_TITLES = {ME, KEEP, PENDING, OTHER, *ENTITY_TYPES, *GLOBAL}
_AROUND = " \t\u3000：:。.、，,；;！!？?—-*_#`'\"「」『』【】“”‘’"      # 节名两头不算数的标点

# 一格里的名字和说明怎么拆：分三种节。ALIKE：隔开几个写法，算同一行的别名；APART：隔开名字和说明
_ORGS = ("公司", "机构", "项目", "地点")                   # 名字里常有括号、逗号、斜线
_BRACKET = re.compile(r"[（(【\[]([^（()）【】\[\]]*)[)）】\]]")
_TRAILING = re.compile(r"(?P<name>.*[^（(【\[\s])\s*[（(【\[](?P<note>[^（()）【】\[\]]*)[)）】\]]")
_ALIKE = {"人": re.compile(r"[、，,；;/／]"), "单位": re.compile(r"[、，；;]"), "号码": re.compile(r"[、；]")}
_APART = {"人": re.compile(r"[：:]|\s+[-–]+\s+|\s*—+\s*|\s+(?=#)|(?<=\S\S)\s+(?=[㐀-鿿]{2})|(?<=[㐀-鿿]{2})\s+(?=\S\S)"),
          "单位": re.compile(r"：|:\s+|\s+[-–]+\s+|\s*——\s*"), "号码": re.compile(r"：|:\s+|\s+[-–]+\s+|\s*——\s*")}
_MIXED = re.compile(r"[（()）【】\[\]：:—#]|\s[-–]")      # 有说明的写法
_BEFORE = ("外号|小名|昵称|绰号|花名|英文名|中文名|本名|真名|原名|曾用名|全名|简称|缩写|旧称|别名|又名|也叫|又叫|叫", "微信名|微信号|微信|手机号|手机|电话|座机|邮箱|账号|用户名|网名|住址|地址|QQ")
_CALLED, _REACHED = (re.compile(rf"(?:{x})(?:是|叫)?\s*(?P<v>\S.*)") for x in _BEFORE)
# 说明里的词：一段全由这些拼成的（「我以前的大学同学」）是说明，不是名字。只由单个的字拼成的（「家家」）不算
_NOTES = sorted({
    *"我 他 她 的 是 在 前 老 家 没 我家 他家 她家 老家 我的 他的 她的 家里 自己 公开 以前 之前 从前 现在 大学 高中 初中 中学 小学 幼儿园 本科 硕士 博士 研究生 公司 单位 学校 医院 诊所 部门 团队 项目 工作 生意".split(),
    *"同学 同事 朋友 好友 闺蜜 室友 舍友 邻居 网友 群友 校友 战友 队友 客户 房东 房客 租客 中介 老师 导师 教授 学生 老板 领导 上司 下属 经理 主管 同行".split(),
    *"合伙人 医生 牙医 护士 律师 会计 顾问 教练 司机 保姆 亲戚 亲人 家人 家长 男朋友 女朋友 男友 女友 对象 前任 前妻 前夫 同乡 老乡".split(),
    *"软件 工具 网站 品牌 应用 游戏 乐队 歌手 书 电影 店 餐厅 超市 银行 咖啡店 健身房".split(), *"|".join(_BEFORE).split("|"), *(k for k in KIN if not k.isascii()),
    *"friend colleague classmate roommate flatmate neighbour landlord client boss manager doctor dentist teacher tutor cousin school work home mobile".split(),
    "GP", "old", "my", "ex", "from", "at", " ", "-"}, key=len, reverse=True)
_NOTE = re.compile("(?=.*(?:" + "|".join(x for x in _NOTES if len(x) > 1) + "))(?:" + "|".join(sorted(open_names.simplest(_NOTES), key=len, reverse=True)) + ")+", re.IGNORECASE)
_MARKUP = re.compile(r"\[\[|\]\]|\*\*|==|~~")            # Obsidian 的链接、粗体、高亮、删除线


def _cell(cell: str, title: str) -> tuple[list[str], list[list[str]]]:
    """一格 → （名字和别名，[另算的名字…]）。写了说明的（「张三（大学同学）」「张三：大学同学」）去掉说明；一个写法包着另一个的（「张晓明、晓明」）
    算别名。说不清哪一段是名字的、写着两个人的（「张三、李四」）：整格原样算一个，每一段又各算一个，各有各的代号，换回来还是原来的字。
    反引号括起来的原样。"""
    if m := _QUOTED.fullmatch(cell):
        return [m[1].strip()], []
    how = "号码" if re.search(r"://|\w@\w", cell) else "单位" if title in _ORGS else "人" if title in (ME, OTHER, PENDING, *PERSONS) else "号码"
    if how == "人":
        outer, notes = re.sub(r"\s+", " ", _BRACKET.sub(" ", cell)).strip(), _BRACKET.findall(cell)
    else:
        m = _TRAILING.fullmatch(cell)
        outer, notes = (m["name"], [m["note"]]) if m else (cell, [])
    parts = [[x for v in _ALIKE[how].split(part) if key(x := v.strip().lstrip("#").strip())] for part in [*_APART[how].split(outer), *notes]]
    parts = [part for part in parts if part]
    called = _CALLED.fullmatch(cell) or _REACHED.fullmatch(cell)
    if parts == [[cell]]:                                  # 没有可拆的：「妈妈」也照写的算；「外号田鼠」里的田鼠另算一个
        return [cell], [[called["v"]]] if called else []

    def note(x: str, part: list[str]) -> bool:
        """说明，不是名字：说明里的词；单独一段的公开地方（「张三（北京）」）、公开的名字（「GitHub：zhou_hang88」）。"""
        return x in _NOTES or len(x) <= 20 and bool(_NOTE.fullmatch(x)) or len(parts) > 1 and len(part) == 1 and (
            public(x) if how != "人" else open_names.place(x) and key(cell).count(key(x)) < 2)
    groups, alias = [], []
    for part in parts:
        names: list[list[str]] = []
        for x in part:
            if note(x, part):
                continue
            if m := _CALLED.fullmatch(x):
                alias.append(m["v"])
            elif how != "号码" and (m := _REACHED.fullmatch(x)):
                names.append([m["v"]])
            elif same := next((g for g in names if key(x) in key(g[0]) or key(g[0]) in key(x)), None):
                same.append(x)
            else:
                names.append([x])
        groups += names
    if len(groups) != 1:
        return [cell], ([*groups, *([v] for v in alias)] or [[x] for part in parts for x in part if not _NOTE.fullmatch(x)]
                        or [[x] for part in parts for x in part])
    names = groups[0]
    if how == "单位" and _BRACKET.search(names[0]):         # 「青石科技（深圳）有限公司」：不带括号的写法也算
        names = [*names, _BRACKET.sub("", names[0]).strip()]
    return [v for v in (*names, *alias) if v], []


def _row(row: str, title: str) -> tuple[list[str], list[list[str]]]:
    """一行（去掉列表记号）→ （真名和别名，[另算的名字…]）。行尾有（N 次）的是程序写的，原样一格一个名字。"""
    cells = [x for v in _BAR.split(row) if (x := _unmarked(v if "`" in v else _MARKUP.sub("", v)))]
    got = [([x], []) if _counted(row) else _cell(x, title) for x in cells]
    return list(dict.fromkeys(v for names, _ in got for v in names)), [g for _, others in got for g in others]


def _values(row: str, title: str) -> list[str]:
    """一行里全部要换的写法。"""
    values, others = _row(row, title)
    return [*values, *(v for g in others for v in g)]


def _unmarked(cell: str) -> str:
    """一格去掉程序写在后面的（N 次）、（只有一个字，没用上）。"""
    return _COUNT.sub("", _SHORT.sub("", cell)).strip()


def _counted(row: str) -> bool:
    return any(_COUNT.search(_SHORT.sub("", v)) for v in _BAR.split(row))


def _title(line: str) -> str | None:
    """这一行是节名：归成哪一节（「不换：」「 不换 」是「不换」；不在固定的类别里的都算「其他」，代号里的类别只有那几种）；不是节名：None。"""
    s = line.strip()
    if not s.startswith("## "):
        return None
    name = s[3:].strip(_AROUND)
    return name if name in _TITLES else OTHER


class DictionaryError(ValueError):
    """词典文件不在、没存完整、有认不出的行。"""


@dataclass
class Dictionary:
    """docs/词典.md：长期词典。
    entries：[(节名, [真名, 别名…])]，「不换」「待确认」两节除外；keep：「不换」里的词；pending：「待确认」里的词；
    counted：「待确认」里程序写的那几行（行尾有（N 次））的词；kept：「不换」里程序自己判成公开写进去的词（也在 keep 里，dictionary.load 照总账填）。
    要换代号发出去的地方读 dictionary.load：再加上总账里判过的。"""
    entries: list[tuple[str, list[str]]] = field(default_factory=list)
    keep: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    counted: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> "Dictionary":
        _, text = read_dictionary(path)
        if not text.strip():
            raise DictionaryError(f"词典 {path} 是空的")
        return cls.parse(text, path)

    @classmethod
    def parse(cls, text: str, path: Path) -> "Dictionary":
        """严格读：第一个「## 」节之前只能有标题和说明文字；节里只能是列表行（- * + 或 1.）。认不出就报错。"""
        d = cls()
        section = None
        for n, line in enumerate(handfile.bare(text).split("\n"), 1):
            s = line.strip()
            if not s:
                continue
            if (title := _title(line)) is not None:
                section = title
                continue
            m = _ITEM.match(line)
            if section is None:
                if m or (s.startswith("#") and not s.startswith("# ")):
                    raise DictionaryError(f"{path} 第 {n} 行：第一个「## 」节之前只能写标题和说明")
                continue
            if not m or re.match(r"\[[ xX]\]", m["v"]):
                raise DictionaryError(f"{path} 第 {n} 行认不出：节里每行写 `- 名字 | 别名`")
            values, others = _row(m["v"], section)
            if not values:
                raise DictionaryError(f"{path} 第 {n} 行是空的")
            if section == KEEP:                          # 「灰雁、白鹭」几个都放行；分不清名字和说明的，只放行原样那一整格
                names = values if _MIXED.search(m["v"]) else _values(m["v"], section)
                d.keep += {key(v): v for v in [*map(_unmarked, _BAR.split(m["v"])), *names] if v}.values()
            elif section == PENDING:
                d.pending += _values(m["v"], section)
                d.counted += values if _counted(m["v"]) else []
            else:
                d.entries += [(section, values), *((section, g) for g in others)]
        return d


def read_dictionary(path: Path) -> tuple[str, str]:
    """词典文件的全文：（原样，换行统一成 \\n 的）。"""
    try:
        raw = handfile.read(path)
    except handfile.Unreadable as e:
        raise DictionaryError(f"词典 {e}") from None
    return raw, raw.replace("\r\n", "\n").replace("\r", "\n")


def dictionary_rows(text: str) -> list[tuple[int, str, str, list[str]]]:
    """词典里的每一行：（第几行，哪一节，这一行的字，里面全部的写法）。"""
    out, at = [], None
    for i, line in enumerate(text.split("\n")):
        if (title := _title(line)) is not None:
            at = title
        elif at and (m := _ITEM.match(line)):
            out.append((i, at, m["v"], _values(m["v"], at)))
    return out


@dataclass(eq=False)
class _Line:
    section: str
    row: str                                         # 去掉列表记号的一行
    values: list[str]
    at: int | None                                   # 在原文第几行；None：新加的


class DictionaryText:
    """词典的全文，往里加、挪名字。只读一遍，记下每个名字在哪几行；改的都先记着，text() 一起写出来：几千个名字也只读这一遍。"""

    def __init__(self, text: str):
        self._was, self._lines = text, text.rstrip("\n").split("\n")
        self._out: set[int] = set()                  # 拿掉了的原文的行
        self._new: dict[str, list[_Line]] = {}       # 节 → 加在它末尾的行
        self._rows: dict[str, list[_Line]] = {}      # key(写法) → 有它的行，照先后
        for at, section, row, values in dictionary_rows(text):
            self._know(_Line(section, row, values, at))

    def __contains__(self, value: str) -> bool:
        return key(value) in self._rows

    def _know(self, x: _Line) -> None:
        for k in dict.fromkeys(map(key, x.values)):
            self._rows.setdefault(k, []).append(x)

    def add(self, section: str, row: str) -> None:
        """在 section 这一节末尾加一行，没有这一节就在最后新建。"""
        x = _Line(section, row, _values(row, section), None)
        self._new.setdefault(section, []).append(x)
        self._know(x)

    def _drop(self, x: _Line) -> None:
        for k in dict.fromkeys(map(key, x.values)):
            self._rows[k].remove(x)
            if not self._rows[k]:
                del self._rows[k]
        self._new[x.section].remove(x) if x.at is None else self._out.add(x.at)

    def place(self, name: str, section: str | None, *, movable: tuple[str, ...] = (PENDING,), count: int | None = None) -> None:
        """记一个名字，放进 section 这一节（None：只拿掉）。它已经在 movable 的节里：整行连别名、说明挪过去；在别的节里：那是用户写的、
        挪过的，不动。名字里的「|」换成「/」、换行一类的字换成空格；会被拆开的写法用反引号括起来。写出来的一定读得回：开头的「[x]」（像待办）
        换成全角的括号，没有一个字的不写。count：行尾写（N 次）。"""
        one = re.sub(r"\s+", " ", "".join(" " if unicodedata.category(c)[0] in "CZ" else c for c in name)).replace("`", "").strip()
        one = re.sub(r"^\[([ xX])\]", r"［\1］", _BAR.sub("/", one))
        rows = list(dict.fromkeys(x for k in (key(name), key(one)) for x in self._rows.get(k, ())))
        if not key(one) or any(x.section == section or x.section not in movable for x in rows):
            return
        for x in rows:
            self._drop(x)
        if section is None:
            return
        row = " | ".join(" | ".join(map(_unmarked, _BAR.split(x.row))) for x in rows)
        if key(name) not in map(key, _values(row, section)):
            one = one if count is not None or _row(one, section) == ([one], []) else f"`{one}`"
            row = f"{one} | {row}" if rows else one
        self.add(section, row + (f"（{count} 次）" if count is not None else ""))

    def text(self) -> str:
        new = {section: [f"- {x.row}" for x in xs] for section, xs in self._new.items() if xs}
        if not new and not self._out:
            return self._was
        lines = [x for n, x in enumerate(self._lines) if n not in self._out]
        titles = [(n, title) for n, x in enumerate(lines) if (title := _title(x)) is not None]
        for (start, title), (stop, _) in reversed(list(zip(titles, [*titles[1:], (len(lines), None)]))):      # 从后往前插，前面的行号不变
            if title in new and title not in [x for n, x in titles if n < start]:                             # 同名的几节：加在头一个
                end = next(n for n in range(stop, start, -1) if lines[n - 1].strip())                         # 这一节最后一行有字的后面
                lines[end:end] = [*([""] if end == start + 1 else []), *new.pop(title)]
        for section, rows in new.items():
            lines += ["", f"## {section}", "", *rows]
        return "\n".join(lines) + "\n"


def mark_short(text: str) -> str:
    """一个字、一个字母的写法不换（到处都是这个字）：在它后面写明没用上，改长了的去掉。"""
    def cell(v: str, title: str) -> str:
        bare, end = _SHORT.sub("", v), v[len(v.rstrip()):]
        name = _unmarked(bare)
        short = [x for x in dict.fromkeys(_values(name, title)) if len(key(x)) < 2] if name else []
        if not short:
            return v if bare == v else bare + end
        return bare.rstrip() + ("（只有一个字，没用上）" if short == [name] else f"（{''.join(f'「{x}」' for x in short)}只有一个字，没用上）") + end
    lines, at = text.split("\n"), None
    for i, line in enumerate(lines):
        if (title := _title(line)) is not None:
            at = title
        elif at and (m := _ITEM.match(line)):
            lines[i] = line[:m.start("v")] + "".join(v if _BAR.fullmatch(v) else cell(v, at) for v in re.split(r"([|｜])", m["v"])) + line[m.end("v"):]
    return "\n".join(lines)


# ───────────── 代号对照 ─────────────

_MARKED = ("邮箱", "账号", "单号", "编号", "证件", "号码", "设备", "路径", "日期")          # 标点也是号码的一部分的几类
_ONE_NUMBER = ("银行卡", "银行账户", "尾号", "邮编", "车牌")          # 分隔只是写法的几类


@lru_cache(maxsize=1 << 17)
def identity(category: str, v: str) -> str:
    """两个写法是不是同一个真值：一样才是。比 key 严：两个不同的人、不同的号，永远不许并成一个；拿不准就算两个。
    电话、卡号、证件只看数字和字母；邮箱、账号、单号只去掉大小写和空格，标点留着（zhang.san@ 和 zhangsan@ 是两个人），数字之间的空格也留着；
    名字、地址只有大小写、繁简、音标、用什么隔开（空格、换行、标点）算写法，在哪儿隔开留着（「Li Na」和「Lina」是两个人，「Flat 1, 23」和「Flat 12, 3」
    是两个地方）；挨着汉字的不算隔开。"""
    v = normalize(v).strip()
    if category in STRUCTURAL:
        return "\0" + v
    flat = _flat(v)
    bare = re.sub(r"[^0-9A-Za-z一-鿿]", "", flat).upper()
    if category == "电话" or _number_like(v) and re.fullmatch(r"1[3-9][0-9]{9}|0[1-9][0-9]{8,9}", national(bare)):
        return "\1" + national(bare)
    if category == "银行卡" or _CARD.fullmatch(flat) and luhn_ok(flat):
        return "\1卡" + bare
    if category in _ONE_NUMBER:
        return f"\1{category}{bare}"
    if any(rx.fullmatch(flat) for rx in (_ID, _PASSPORT, _NI)):
        return "\1" + bare
    if category in _MARKED:
        return "\2" + re.sub(r"(?<![0-9])[ ]+|[ ]+(?![0-9])", "", re.sub(r"\s+", " ", simplified(flat if category not in ("邮箱", "账号", "路径") else v))).casefold()
    v = "".join(_fold_char(c) or (" " if c not in "'’" else "") for c in v)
    return re.sub(r"(?<=[一-鿿]) | (?=[一-鿿])", "", re.sub(" +", " ", v).strip())


def _spaced(v: str) -> str:
    """「LiNa」→「Li Na」：连着写的，大写字母是下一个词的开头。"""
    return re.sub("(?<=[a-z])(?=[A-Z])", " ", v)


def same_name(category: str, a: str, b: str) -> bool:
    """两个写法是同一个名字：identity 一样，或者有一个是连着写的（「LiNa」）、一个字母一个字母拼出来的（「T-o-m」），隔开、合上以后一样。"""
    ways = [{identity(category, x) for x in (v, _spaced(v), re.sub(r"(?<![A-Za-z])([A-Za-z])[^\sA-Za-z0-9](?=[A-Za-z](?![A-Za-z]))", r"\1", v))} for v in (a, b)]
    return bool(ways[0] & ways[1])


class Codebook:
    """一个对话的代号对照。codes：[{code, category, value, turn}]，turn 是第几轮起用的；
    留了主机的网址另有 host（换回时只在这个主机后面换回）。一个代号只有一个真值（identity），换回来的就是它。"""

    def __init__(self, codes: Iterable[dict] = ()):
        self.codes: list[dict] = []
        self._by_code: dict[str, dict] = {}
        self._by_value: dict[str, str] = {}
        for c in codes:
            self._add(dict(c))

    @staticmethod
    def _k(category: str, v: str, host: str | None = None) -> str:
        return identity(category, v) + (f"\0{host}" if host else "")

    def _add(self, c: dict) -> None:
        self.codes.append(c)
        self._by_code[c["code"]] = c
        self._by_value.setdefault(self._k(c["category"], c["value"], c.get("host")), c["code"])

    def code(self, category: str, value: str, turn: int, also: Iterable[str] = (), host: str | None = None) -> str:
        """value 的代号；这个对话里还没有它，有它别的写法（also：只属于它的别名）的，用那一个。都没有就在这个类别里编下一个号。"""
        code = next((c for v in (value, *also) if (c := self._by_value.get(self._k(category, v, host)))), None)
        if code is None:
            n = 1 + max((int(c["code"][len(category) + 1:-1]) for c in self.codes if c["category"] == category), default=0)
            code = f"<{category}{n}>"
            self._add({"code": code, "category": category, "value": value, "turn": turn, **({"host": host} if host else {})})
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
    # 命令行里跟在选项后面的密码：mysql -pLarch88
    ("密码", r"(?<![\w.-])(?:(?:mysql(?:dump|admin|import|check|show|slap|sh)?|mariadb(?:-[a-z]+)?|7z[az]?|rar|unrar)(?:\.exe)?[ \t](?:[^\n;|]|\\\n){0,300}?(?<=\s)-p"
     r"|(?:sshpass|mongo[a-z]*|docker login|podman login)[ \t](?:[^\n;|]|\\\n){0,300}?(?<=\s)-p[ =]?|redis-cli[ \t](?:[^\n;|]|\\\n){0,300}?(?<=\s)-a[ ]?|(?:un)?zip[ \t](?:[^\n;|]|\\\n){0,300}?(?<=\s)-P[ ]?)"
     r"(?:\"(?P<v>[^\"\n]+)\"|'(?P<v2>[^'\n]+)'|(?P<v3>(?!-|[0-9]+:[0-9]+(?![0-9A-Za-z]))[^\s\"'`;|&<>)，。；、）]+))"),
    ("密码", r"(?<![A-Za-z0-9])WIFI:(?:(?:\\[^\n]|[^;\\\n]){0,120};){0,6}?P:(?P<v>(?:\\[^\n]|[^;\\\n]){1,120})"),          # WiFi 二维码里的字
    # 拆成两段（换行、空格）的 key：前缀 + 一段，后面跟着带数字的一段
    ("拆开的 key", _L + _PREFIX + r"[A-Za-z0-9_-]{4}(?:[A-Za-z0-9_-]*+(?:(?:[ \t]++\n?|\n)[ \t]*+(?=[A-Za-z0-9_-]*[0-9])[A-Za-z0-9_-]{6,}+)++|(?=[A-Za-z0-9_-]*[0-9])[A-Za-z0-9_-]{6,}+)"),
    ("Bearer 令牌", r"(?i:bearer)[ \t]*:?[ \t]+(?P<v>[A-Za-z0-9._~+/=-]{12,})"),
    ("Basic 认证", r"(?i:basic)[ \t]+(?P<v>(?=[A-Za-z0-9+/]*[0-9+/=])[A-Za-z0-9+/]{12,}={0,2})"),
)]
_SECRET_GROUPS = ("v", "v2", "v3")

# 写明是密码、口令、验证码的（_password_spans）：叫法在下面，在换成简体的文字上找。英文的 pass、token、secret、my code 平常的意思多，后面写着值才算
# 「密码管理器」「密码框」「密码强度」「密码箱」「口令红包」和管密码的软件（1Password）不是密码的名称，它们旁边带数字、符号的一串还是当密码（_PW_WEAK）
# 命令行里的「$PWD」是现在这个目录，不是名称；「$PWD = "…"」是赋值，还算
_PW_WEAK = re.compile(r"密[ ]{0,4}码(?:管理(?:器|软件)|(?:输入)?框|强度|箱|本(?![ ]*[:=]?[ ]*(?:\n|$)))|口令红包|(?i:pass ?words?[ ]managers?(?![A-Za-z])|(?<![A-Za-z0-9])(?:"
                      + "|".join(sorted((re.escape(n) for n in NAMES if re.search("(?i)pass", n)), key=len, reverse=True)) + "))")
_PW_NAME = (r"密[ ]{0,4}码(?![学子])[锁箱牌本]?|(?<!绕)口令|暗号|助记词|[密秘][钥匙]|令牌"
            r"|(?:密保|安全|提示)问题的?答案|密保的?答案|(?:授权|验证|动态|校验|门禁|门锁|柜门|单元门|取件|取货|提货|开锁|解锁|开门|提取|安全|通行|激活|邀请|解压|登录|登陆|配对|锁屏|访问|兑换|短信|备用|恢复)码"
            r"|(?i:pass ?words?|passwd|(?!(?-i:(?<=\$|\{)PWD(?!\w|[ \t]*=)))pwd|pass ?codes?|pass ?phrases?)(?:(?![A-Za-z])|(?=[!-~]*[0-9]))"
            r"|(?:パスワード|暗[証证]番[号號])(?=(?:[ ]?(?:は|が|[:=]))?[ ]{0,2}[\n「『\"'(]{0,3}[!-~])|비밀번호|(?<![A-Za-z])(?i:(?:pass|kenn)wort|mots?[ ]de[ ]passe|contrase[ñn]as?|senha|wachtwoord)(?![A-Za-z])"
            r"|(?<![A-Za-z0-9])(?i:pin(?:[ -]?(?:码|codes?|numbers?)|s)?|pw|otp|cvv2?|cvc2?|pass ?key|(?:seed|recovery)[ ]phrase"
            r"|(?:verification|security|login|sign-in|one-time|access|door|entry|gate|unlock|auth|authentication|alarm|safe|lock|key|activation|invite|backup|recovery|pairing|wi-?fi|sms)[ ]codes?"
            r"|(?:wi-?fi|wlan|wpa[23]?|wep|network|encryption|recovery)[ _-]?key|(?:licen[cs]e|product|activation)[ ]key|(?:wpa[23]?[ _-]?)?psk"
            r"|(?:(?:secret|security)[ _])(?:question[ _])?answer"
            r"|codes?[ ]for[ ](?:the|my|our)[ ](?:(?:front|back|main|side)[ ])?(?:gate|door|shed|garage|alarm|safe|lock|lift|locker|building|entrance|gym|bike|key[ ]?box|wi-?fi))(?![A-Za-z])"
            r"|(?i:(?:api|access|private|secret)[_ -]?key|client[_-]?secret)(?![A-Za-z])")
_PW_LABEL = re.compile(_PW_NAME + r"|(?<![A-Za-z])(?i:pass|(?:your|the|my|our|this|new)[ ]code)(?=[\"']?[ ]?(?:[:=(\"`“‘「]|[-=]>|[→–—])|[ ](?i:is|was|(?:should|will|would|must)[ ]be)[ ]|[ ]?[是为]|'s[ ](?=[!-~]*[\d#$%^&*+=~@\\|_]))|(?<![A-Za-z])(?i:(?:your|the|my|our|this|new)[ ]code)(?=,[ ](?=[!-~]*[\d#$%^&*+=~@\\|_])[!-~]{4})"
                       r"|(?<=[a-z0-9])(?:Pass|Pin|PIN|Pw|PW|Otp|OTP)(?=[\"']?[ ]?(?:[:=]|->))"          # dbPass、adminPin
                       r"|(?i:secret|token)(?=[\"']?[ ]?(?:[:=(\"“‘「]|[-=]>|[→–—])|[ ](?i:is|was|(?:should|will|must)[ ]be)[ ]|[ ]?[是为]|[ ](?=[!-~]*[0-9])(?=[!-~]*[A-Za-z])[!-~]{6})")
# 名称后面直接连着的字，再后面就是值：「密码改成了 …」「password was changed to …」
_PW_PUT = "(?:设置?|用|填|写|定|取)的"          # 「密码设的春江花月夜」「密码用的是 …」：和「密码是」一样
_PW_CALLED = "叫[做作]?"
# 「密码设的太简单了」「密码用的软件是 …」「密码填的对吗」：说的是密码怎么样、是哪一种，后面不是值。认不出的（「太阳当空照」「人山人海」）是值
_PW_HOW = (r"(?![ ]?(?:(?:(?:太|很|真|挺|蛮|最|更|越来?越?|极|超|好|够|过于|过|比较|非常|特别|有[点些]|相当|十分|不?算)[一-鿿]{0,2}?)?(?:久|长|短|难[记输打]?|多|少|简单|复杂|乱|随[便意]|早|晚|好[记输打]?|差|烂|[强弱]|安全|麻烦|不错|熟|顺手?|普通|奇怪|糟|勤|频繁)"
           r"(?:一?点儿?|一?些)?(?:了|啊|呀|吧|吗|呢|的)*(?![一-鿿])"
           r"|(?:[那这]个)?(?:人|地方|地儿|时候|时间|次数|频率|方法|方式|办法|规则|位数|长度|字符|字母|数字|符号|字|软件|工具|算法|格式|键盘|场景|场合|设备|网站|系统|服务|东西|邮箱|手机号?)(?:[^一-鿿]|$|太|很|不|多|少|是|有|也|都|比|要|会|能|可以|得|还|越|挺|最|里|上|和|跟)"
           r"|[那这]个(?![一-鿿])|对(?:不对|吗|的|了|吧)|多(?:少|长|久|复杂)))")
_PW_IS = re.compile(r"[ ]?(?:(?:我|我们|你|他|她)?(?:记得|觉得|猜)?(?:也|都|就|还|又|一直|现在|目前|仍|仍然|依然|已|已经|统一|好像|应该|可能|大概|原来|之前)*"
                    r"(?:是|为|" + _PW_CALLED + r"|(?:改|换|设|变|重置|设置|更新|修改)(?:成(?!功)|为|回(?![来去到答复]))了?|" + _PW_PUT + _PW_HOW + r")[ ]?)+"
                    r"|(?:[ ](?i:is|was|are|has been|(?:should|will|must|may|might|could)[ ]be|now|still|(?:set|changed|reset|updated)[ ]to)(?![A-Za-z]))+[ ]?")
_PW_TIE = re.compile(r"是|为|成了?|回|" + _PW_CALLED + "|" + _PW_PUT + r"|填|输入?|(?i:(?<![A-Za-z])(?:is|was|be|to|now)(?![A-Za-z]))")          # 值和它前面的话在这里分开（「改成了小满2580」）
_PW_SAID_ZH = re.compile(r"(?:是|为|" + _PW_CALLED + "|" + _PW_PUT + r"|(?:改|换|设|变|重置|设置|更新|修改)成了?)[ ]?[\"'“‘「『《(【]?$")          # 光是汉字的值前面是这些：是他说出来的
_PW_TIED = re.compile(f"(?:{_PW_TIE.pattern})$")
# 当密码删掉的一个英文名字，说的是人、地方（「密码问 Priya 要」「密码是 Priya 设的」「密码写在 Larkfield 的本子上」）：只删那一处，别处再出现不当密码（_note）
_PW_WHOSE = re.compile(r"(?:[问找跟让请给由帮向]|告诉|(?i:(?<![A-Za-z])(?:ask|tell|from|with|by)))[ ]?$")
_PW_WHERE = re.compile(r"(?:[在进]|(?<![改换变设])到|(?i:(?<![A-Za-z])(?:in|at|on)))[ ]?$")
_PW_IN_NAME = re.compile(r"(?i:get|set|is|has|check|verify|hash|confirm|new|old|current|user|reset|update|change|forgot|invalid|wrong|missing|expired)(?:Passw|Pwd|Secret|Token|Credential)|^[\w.$]*[a-z][A-Z][\w$]*\(")          # 「getPassword」「InvalidCredentials」「useState(」是程序里的名字
_PW_WHO_DID = re.compile(r"[ ]?[一-鿿]{1,5}的(?![一-鿿])")
_PW_WHO_DOES = re.compile(r"[ ]?(?:的|知道|会|说|要|来|发|改|帮|给|记|管|有|定|设|忘|换)")
# 后面的分句里的值（_pw_after）。分句的开头是一串，前面最多是这些连着的词：「就是」「新的是」「改成」「or」「new one」
_PW_JOIN = (r"(?:(?i:(?:(?:or|and|now|new|old|other|one|the|an?|no|nope|not|wait|sorry|actually|maybe|probably|perhaps|possibly|previously|formerly|i\.e\.?|e\.g\.?|aka|meaning|namely|then|also|just|like|say|so|well|ok|okay|oh|u[mh]+|hm+"
            r"|yes|yeah|ah|second|backup|spare|currently|correction|try|use|type|enter|press|dial|it's|it|its|that's|that|is|was|be|to|changed|set|reset|updated|switched|i|we|think|believe|guess)(?![A-Za-z]),?[ ]?){1,6})"
            r"|(?:(?:也就|就|即|便|或者?|要不|要么|不然|还有|另外一?个?|另一个|以及|然后|后来|现在|目前|原来|原先|之前|以前|本来|应该|可能|大概|好像|估计|似乎|不对|不|对了?|哦|噢|嗯++|呃|额|啊|诶|喏|才|又|再|已经?|刚刚?|刚才"
            r"|(?:新|旧|老|备用|第[一二三两]|前一|后一|上一|别)的?(?:那?个)?|真正?的|比如说?|例如|像|完整的?|具体|记住|记得|记着|记一下|注意|等于|我们?|你|他|她|它"
            r"|改|换|设|变|重置|写|填|输入?|按|敲|试|念|读|叫[做作]?|说|是|为|成|作)(?:了|过|着|回|一下|的)?[ ]?){0,6})")
_PW_LEAD = r"[ ]?[:=]?[ ]?[\"'“‘「『(\[]*"
_PW_AGAIN = re.compile(rf"[ ]*{_PW_JOIN}{_PW_LEAD}(?P<han>[一-鿿]{{0,3}}?)(?=[^\s一-鿿、。])")
_PW_JOINED = re.compile(rf"[ ]*{_PW_JOIN}{_PW_LEAD}")
_PW_SAID = re.compile(rf"(?:{_PW_TIE.pattern}|(?:说|写|贴|标|印|刻|记|用|试|按|敲)[着了过的]?|(?i:(?<![A-Za-z])(?:it's|says?|said|try|use|type|enter|press|think|believe)(?![A-Za-z])))[ ]?[:=]?[ ]?[\"'“‘「(]?$")
# 密码那个分句里没有值的，紧跟着的一个分句前面还可以有两三个别的字：「密码？前台说的 4821」
_PW_NEAR = re.compile(rf"[ ]?(?:[一-鿿]{{0,4}}(?:是|为|{_PW_CALLED}|成|的|按|输|填|用|敲|试|说)|(?i:(?:[a-z']+[ ]){{0,3}}(?:it's|is|was|in|use|try|type|enter|press|dial|with))(?![A-Za-z]))?{_PW_LEAD}(?P<han>[一-鿿]{{0,3}})(?=[^\s一-鿿、。])")
# 换个说法再说一遍、说新的那一个：后面只有字母的一个词也是值（「就是 larch」「新的是 birch」）
_PW_SAME = re.compile(r"[ ]*(?:(?:也?就是|即|(?:我|后来|现在|刚|已经|昨天|今天|又)*(?:改|换|设|变)(?:成|为|回)了?|(?:新|旧|老|原来|以前|之前|现在|备用|另一个)的?(?:那个)?(?:[是为]|叫[做作]?)|或者?是?)[ ]?[\"'“‘「]?(?=[A-Za-z])"
                      r"|(?i:(?:the[ ])?(?:new|old|other|backup)[ ]one(?:[ ]is|[ ]was|'s|:)[ ][\"'“‘]?)(?=[A-Za-z]+[\"'”’]?[ ]*(?:$|[,;.!?\n])))")
_PW_NEW = re.compile(r"[ ]*(?:这回|这次|现在)?(?:新|旧|老)(?:的|密码)?(?:是|叫[做作]?)[ ]?[\"“‘「『]?(?=[一-鿿])|[ ]*(?:这回|这次|现在|新的?|旧的?)*(?:是|叫[做作]?|改成|换成)[ ]?[\"“‘「『](?=[一-鿿])")          # 「新的叫春江花月」「这回是「春江花月」」
_PW_RENEWED = re.compile(r"(?:就是|即|(?:改|换|设|变)(?:成|为|回)了?|[新旧老](?:的|密码)?(?:是|叫[做作]?))[ ]?[\"“‘「『]?$")          # 「新的是 08:21」：紧跟着的单独一个时间也是值
# 名称那个分句里没有别的，后面跟着的只有语气的字：「密码嘛，…」；前面有这些动词的，说的是改密码、找密码这件事
_PW_MOOD = re.compile(r"[\"'”’」)]?(?:[ .~]|么|嘛|吗|呢|的话|啊|呀|哦|喔|噢|哎|诶|欸|吧|哈|啦|哇|来着|这个|这块|(?i:[ ](?:thing|again|though|btw|u[mh]+|hm+)(?![A-Za-z])))*")
_PW_MANY = re.compile(r"[ ]?(?:一共|总共|现在|我)?(?:有|分|是|存了?)(?:成|了|为)?[两俩三四几2-4][个串组条段套]?(?:了|呢|的)?")          # 「密码有两个，一个 …，一个 …」
_PW_DOES = re.compile(r"改|换|忘|输|填|设(?!备)|重置|找|问|给|发|记|查|看|试|加(?!密)|要|想|需|没|不|别|存|丢|告诉|更新|创建|生成|猜|请|帮|说|有|怎|什么|啥|哪|为|传|放|弄|搞|带|读|抄|进|泄|分享|共享|同步|备份|管|(?i:(?<![A-Za-z])(?:chang(?:e|ed|ing)|(?:re)?set(?:ting)?|forg[eo]t(?:ten)?|updat(?:e|ed|ing)|enter(?:ed)?|typed?"
                      r"|sen[dt]|shared?|stored?|saved?|used?|using|needs?|needed|los[et]|remember|check(?:ed)?|ma[dk]e|created?|add(?:ed)?|g[ai]ve|wants?|tr(?:y|ied)|asks?|asked|tell|told|has|have|had|no|not)(?![A-Za-z]))")
_PW_FILLER = re.compile(r"[ ]*(?:嗯|呃|额|啊|哦|噢|诶|那个|这个|等等|等一下|等下|稍等|(?:你?让|容)?我(?:想想|看看|找找|查查|想一下|看一下|找一下|查一下|记得)|(?i:h+m+|u(?:[mh]+(?=hang on)|[mh]++)|well|so|ok|okay|let me (?:see|think|check)|hang on|one sec(?:ond)?|wait))*[ .~]*")
_PW_STEP = re.compile(r"[0-9]{1,2}[.、)](?![0-9])")          # 「怎么改密码？1. 打开设置」
_PW_MARK = re.compile(r"[:=]|[-=]+>|→")          # 后面一整段就是值
_PW_DASH = re.compile(r"[–—]+|-+(?=[ ])")
_PW_NEXT = re.compile(r"[ ]*+(?:[-–—·/.、|&+,][ ]*+)?(?=[^\s一-鿿、。]*\d)")          # 一组一组的（「4 8 2 1」「8888-6666」「4、8、2、1」）是一个值
_PW_CLOSE = {"(": ")", "[": "]", "【": "】", "「": "」", "『": "』", "“": "”", "‘": "’", '"': '"', "'": "'", "`": "`"}
_PW_GAP = "、。「」『』《》【】〈〉“”‘’…·→–—"          # 和空白、汉字一样，把一串字隔开
_PW_HAN_NUMBER = re.compile("[〇零一二三四五六七八九幺两]{3,}(?![〇零一二三四五六七八九幺两年])")
_PW_FUNCTION = re.compile("[了的着过是在和与就也都还又把被给让吗呢吧啊么这那我你他她它们不错对已没有后前]")
# 后面这些不是值：带单位的数量、日期、时间、版本号、手机号，整个对得上才算
_PW_UNIT = (r"(?:位|次|天|秒|分|小时|个|遍|楼|层|页|行|章|节|条|年|月|日|号|周|星期|岁|人|台|张|种|类|组|套|份|步|级|元|块|英?镑|[美欧日]元|万|倍|折|届|季|代|款|家|间|户|单元|栋|幢|字符"
            r"|-?(?i:px|pt|r?em|digits?|characters?|chars?|letters?|numbers?|symbols?|words?|times|tries|attempts?|seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?|months?|years?|pages?|floors?|users?|devices?|accounts?|people)(?![A-Za-z]))")
_PW_THEN = r"(?=$|[^\w]|[以之内后前就都的才吧吗了有会可没不要过还也])"          # 三位数以上，单位后面是这些才算（「731 天天用」的不算）
_PW_AMOUNT = re.compile(rf"[ ]?(?:{_PW_UNIT}|分钟|[千毫厘]?米|公里|[千公]?[克斤]|字节|字|步|件|(?i:[kc]?m|k?g|[kmgt]b|kcal|steps?|miles?)(?![A-Za-z])){_PW_THEN}")          # 数的后面是单位：「7719 步」
_PW_NTH = r"[0-9]{1,4}[ ]?[页章节行条次位个步题天周层版期届栏列格张遍关集段封项组排轮名部]"
_MONTH_EN = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
_PW_YEAR, _PW_MONTH, _PW_DAY = r"(?:19|20)[0-9]{2}", r"(?:0?[1-9]|1[0-2])", r"(?:0?[1-9]|[12][0-9]|3[01])"
_PW_VERSION = r"[0-9]{1,3}(?:\.[0-9]{1,3}){1,3}(?!\.?[0-9A-Za-z])"
_PW_OTHER = [re.compile(p) for p in (
    r"(?:(?:\+|00)?86[ -]?)?1[3-9][0-9](?:[ -]?[0-9]{4}){2}(?![ -]?[0-9])", r"(?:0|(?:\+|00)44[ -]?(?:\(0\))?)7[0-9]{3}[ -]?[0-9]{3}[ -]?[0-9]{3}(?![ -]?[0-9])", r"\+[1-9](?:[ -]?[0-9]){7,14}(?![ -]?[0-9])",
    rf"(?:{_PW_YEAR}[ ]?年[ ]?)?{_PW_MONTH}[ ]?月(?:[ ]?{_PW_DAY}[ ]?[日号])?", rf"{_PW_YEAR}[ ]?[年款届]", r"[0-9]{1,2}[ ]?点(?:[ ]?(?:半|一刻|三刻|[0-5]?[0-9][ ]?分))?",
    rf"(?i:{_PW_DAY}(?:st|nd|rd|th)?[ ]{_MONTH_EN}(?:[ ]{_PW_YEAR})?|{_MONTH_EN}[ ]{_PW_DAY}(?:st|nd|rd|th)?(?:,?[ ]{_PW_YEAR})?|[0-9]{{1,2}}(?::[0-5][0-9])?[ ]?[ap]m)(?![A-Za-z0-9])",
    rf"(?i:v|(?:ios|ipados|macos|android|version|版本)[ ]?){_PW_VERSION}", rf"(?i:ios|ipados|macos|android|windows)[ ]?[0-9]{{1,2}}(?!\.?[0-9A-Za-z])", rf"(?<=版本){_PW_VERSION}", rf"{_PW_VERSION}(?=[ ]?版)",
    rf"[0-9]{{1,2}}\+?(?:[ ]?(?:[-–~至到]|to|and|or)[ ]?[0-9]{{1,3}})?[ ]?{_PW_UNIT}", rf"[0-9]{{3}}[ ]?{_PW_UNIT}{_PW_THEN}", rf"[0-9]{{4,6}}[ ]?(?:元|块钱|英?镑|[美欧日]元|毫秒){_PW_THEN}",
    rf"(?<=第){_PW_NTH}", rf"(?<=第[ ]){_PW_NTH}", r"[0-9]{1,2}(?:st|nd|rd|th)(?![A-Za-z])",
    r"(?:128|192|256|1024|2048|3072|4096)[ -]?(?:位|(?i:bits?)(?![A-Za-z]))", r"[0-9]{4}px(?![0-9A-Za-z])", r"[A-Z]{1,2}[0-9]{1,4}[ ]?(?:次(?!元)|航班)")]
# 整串是这些的也不是值：算法，格式和协议
_PW_TERM = re.compile(r"(?i:(?:rsa|dsa|ecdsa|aes)(?:-?(?:128|192|256|1024|2048|3072|4096))?|ed25519|md5|sha-?(?:1|224|256|384|512)|scram-sha-(?:1|256)|bcrypt|scrypt|argon2(?:id?|d)?|base64"
                      r"|csv|pdf|json|xml|html|css|ssh|ssl|tls|vpn|usb|nfc|sms|url|https?|http/[123]|dns|oauth[12]?|wi-?fi|utf-?8|ipv[46]|python3|localhost(?::[0-9]{2,5})?|id_(?:rsa|ed25519)(?:\.pub)?)")
_PW_FILE = re.compile(r"(?i:(?:[\w.~-]*/)*(?:[\w.~-]*\.(?:env|conf|json|ya?ml|toml|ini|txt|csv|py|js|css|html|md|sh|pem|pub)))")
# 后面是年份的。in 前面的词要在这里面，或者是一句话的开头：「get in 2026」「check in 1987」是照着按的
_PW_SINCE = re.compile(r"(?i:(?<![A-Za-z])(?:since|by|before|after)|(?:^|[\n.!?][ ]*|(?<![A-Za-z])(?:changed|created|updated|expired?|expires|leaked|introduced|released|launched|published|stopped|started|moved|renamed|replaced|removed|deprecated"
                       r"|recommended|breached|hacked|reused|registered|opened|closed|issued|added|happened|discontinued|retired|adopted|approved|required|rotated|used|saved|needed|allowed|born|enough|again|still|works?|worked|working|set|made|built|bought"
                       r"|sold|written|policy|policies|rules|advice|guidelines|standards?|practices?|security|managers?|passwords|popular|common|safe|secure|best)[ ])in)[ ]$")
_PW_KEY_SIZE = re.compile(r"(?:128|192|256|1024|2048|3072|4096)(?![0-9A-Za-z.])")          # 密钥的长度，前面要写着（_PW_KEY_LONG）
_PW_KEY_LONG = re.compile(r"(?i:[密秘][钥匙]|key)[^\n。,;]{0,12}(?i:长度|位数|length|size)[^\n。,;]{0,20}$")
# 这些紧跟在「是」、名称后面的当成值（_pw_other）
_PW_BARE = re.compile(rf"(?:[0-9]{{1,3}}(?:s|min|h)|{_PW_YEAR}([-/.]){_PW_MONTH}\1{_PW_DAY}|{_PW_MONTH}/{_PW_DAY}|(?:[01]?[0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9]|[-~](?:[01]?[0-9]|2[0-4]):[0-5][0-9])?|[0-9]{{3,4}}x[0-9]{{3,4}}|[0-9]{{1,3}}%|12306|1688|[¥£€][0-9][0-9,]*(?:\.[0-9]{{1,2}})?)(?!\.?[0-9A-Za-z]|[:/#*@$%&_-])")
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{0,20}://")
_PW_APPS = {w for n in NAMES for w in n.split() if w.isascii() and re.search("[A-Z]", w)}
_PW_NUMBERED = re.compile(r"(?i:(?<![A-Za-z])(?:iso|rfc|error|errno|port|http|line|page|section|chapter|issue|build)|错误码|端口)[ ]?#?$")          # 「RFC 6749」「端口 5432」
_PW_APP_VERSION = re.compile(r"[0-9]{1,3}(?:\.[0-9]{1,3}){1,2}(?!\.?[0-9A-Za-z])")          # 软件名后面的版本号（「Ubuntu 24.04」）
# 有字母、有符号，还是平常的写法：缩略、所有格，带连字符的常见的词，命令行的选项，网页的标签，函数，几个词用斜杠隔开的
_PW_PLAIN = re.compile(r"(?i:[a-z]+'(?:s|t|re|ll|ve|d|m)|[a-z]+s'|[od]'[a-z]+(?:'s)?|[a-z](?:\.[a-z])+\.?|-{1,2}[a-z][a-z-]*|</?[a-z][a-z0-9-]*/?>?|[a-z_][\w.]*\([a-z_.]*\)?"
                       r"|(?:non|multi|two|one|three|re|pre|self|auto|e|co|end-to|built|well)-[a-z-]+|[a-z]+(?:/[a-z]+)+|(?:,[a-z_]+)+|[a-z]+_(?:ids?|name|at|by|type|count|status|email|role|url|hash|salt)"
                       r"|[a-z]+-(?:[a-z]{3,}ed|in|up|on|off|out|only|based|free|level|factor|time|term|party|side|wide|end|hosted|source|text|line|platform|protected|related|specific|friendly|less|like|style))")
_PW_TOUCH = re.compile(r"(?:(?<![!-~])|(?<=[,;:=/&|?(\[{<\"'`]))(?:[A-Za-z_-]+=(?=[\"']))?[A-Za-z_.$\[\]\"'(-]+$")          # 英文的名称连在别的字后面：一个变量名的前半截（DB_PASSWORD、self.password、type="password"）
# 前面的一串后面紧跟着这些、前面紧挨着这些，说的就是它（「19:47 是我的密码」「把 19:47 设成密码」）
_PW_IT_IS = re.compile(r"[ ]?[\"'”’」)]?[ ]?(?:就是|是|为|作为|当|做|作|设|这|那|[:=(–—-]|(?i:is|was|as)(?![A-Za-z]))")
_PW_TAKE = re.compile(r"(?:[把用拿将]|(?i:(?<![A-Za-z])(?:use|set|is|try|make)[ ]))[ ]?[\"'“‘「(]?$")
_PW_STOP = re.compile(f"{_PW_TIE.pattern}|{_PW_FUNCTION.pattern}|[用拿以将当改换设写记]")
_PW_THIS = re.compile(r"[这那此]|(?<![A-Za-z])(?i:this|that|these|those|it)(?![A-Za-z])")
# 分句一开头就是「是、就是、都是、为」，没有主语：说的是前面。「都」说的是前面的每一串
_PW_SAYS = re.compile(r"[ ]*(?:(?:[这那]?(?:[两俩三四几2-4][个串组条]?|些)|他们|它们)?(?P<all>(?:也|就|还)*(?:都|全)|[这那]些(?:就|也)?(?=是))(?:[是为算]|(?=[ ]?(?:[我你他她它家的]|密码)))|(?P<one>(?:总有|其中|里面有)一?个|第[一二三][个串条]?|[前后上]一?个|[前后]面(?:那|这)?[个串条]?)是)|[ ]*(?:(?:我们?|他|她)?(?:说|指|写|发)的)?(?:也|就|又|还|才|正|其实|应该|好像|大概|可能)*(?:是(?![不否要该想得])(?!因为|说|时候|应该)|为(?![了什何此]))"
                      r"|(?i:[ ]*(?:(?P<both>(?:both|all|one|either|each|some)[ ]of[ ](?:them|these|those|which)|both|all(?:[ ]three)?|these|those|they|the[ ](?:two|first|second|last|former|latter)(?:[ ]one)?)(?:'re|[ ](?:are|were|is|was|my|our|the|his|her))(?![A-Za-z])|which[ ](?:is|was)[ ]))")
_PW_SAYS_EN = re.compile(r"(?i:[ ]*(?:is|was|are|were)[ ](?:(?:the|my|our|your|his|her|their|a)[ ])(?:[a-z0-9-]+[ ]){0,3})")          # 「is my wifi password」后面就完了的；还有话的是在问
_PW_COUNT = re.compile(r"[ ]*[这那]?(?:[两俩三四几2-4][个串组条]?|(?i:(?:two|three|both)(?![A-Za-z])))[^,;。]{0,12}$")          # 「…，两个密码」
_PW_DONE = re.compile(r"(?:改|换|输入?|重置|忘记?|找回|填|设置?)(?:了|过|一下|个|下)*$")          # 「是忘了密码」
_PW_BLAME = re.compile(r"[ ]?(?:的(?:问题|事|原因|锅)|闹的|导致|搞的|过期|太|没|被|忘|找回|重置)")          # 「都是密码的问题」
_PW_NOTHING = re.compile(r"[ \"')\]*]*+(?:又?错误?|(?:又|还是)?不(?:对|行)|对不?对?|无效|(?i:(?:is|was)[ ])?(?i:wrong|right|incorrect|correct|invalid)|来的|来着)?[吗呢吧哦啊了]?[ ]*$")
_PW_ITS_CODE = re.compile(r"(?:(?<=is |as |be |'s |’s )|(?<=was |are ))(?i:the|your|my|our|his|her|a)(?:[ ][A-Za-z0-9-]{1,12}){0,3}[ ](?i:code)(?![A-Za-z])|(?<=as )(?i:code)(?![A-Za-z])")          # 「482913 is your Amazon code」：只看前面
# 名称后面连着「是」，再后面是这些，说的是密码这件事，不是值（「密码是什么」「password is wrong」）；有冒号、括号、引号的不看这个
_PW_TALK_ZH = re.compile("(?:[新旧老]|原来|以前|之前|默认)的(?![一-鿿])|啥|什么|多少|哪|几(?![位次])|谁|怎|错|对的|不|没|无|空|必|可|要|需|应|自己|自动|随机|过期|发|通过|用|由|否|在|一样|同一|正确|你|您|我|他|她|它|有|请|区分|至少|最少")
# 说的是哪一种密码（「数字加字母的」「六位的」「指纹解锁行不行」）：整句都由这些拼成才算，剩一个认不出的字就是值（「三位一体」「数字人生」）
_PW_KIND = "[〇零一二两三四五六七八九十百几]{1,3}[ ]?[位次]|[〇零一二三四五六七八九]{4}年|数字|字母|大写|小写|大小写|符号|指纹|面容|人脸"
_PW_KIND_ZH = re.compile(f"(?=.{{0,12}}?(?:{_PW_KIND}))(?:{_PW_KIND}|的|了|和|加|或|跟|与|都|有|要|混着|混合|组合|开头|结尾|数(?!字)|解锁|登录|识别|支付|那个|这个|行不行|好不好|可以|行吗|吗|呢|吧|还是|比较|怎么[弄改设]|多少钱)+(?![一-鿿])")
_PW_TALK_EN = frozenset("""wrong not incorrect correct missing required invalid valid expired the a an in on at too very still now always never being set stored saved sent used needed
optional empty blank ok okay fine safe secure strong weak case your my our what same different shown hidden encrypted reset changed updated broken written below above here there going is was are be works work worked working
about to for it that this only already also longer shorter so just visible hashed unknown gone locked sensitive good bad important and or but if when out up by of from with""".split())

# 紧跟在 password 后面，说的是密码的哪一样东西，不是值（「password autofill 怎么关」「password vault」）
_PW_NOUNS = frozenset("""autofill autocomplete manager managers rotation hashing hash hashes hashed salt salts salted salting vault vaults hint hints prompt prompts strength policy policies field fields placeholder keychain keyring
dropdown checkbox textbox dialog popup modal login logins logon signin authentication authorization encryption encrypted decryption complexity expiry expiration generator generators generation recovery protected protection
sharing spraying cracking cracker mismatch plaintext sync synced less length rule rules requirement requirements change changes input inputs box page screen form forms error errors storage store security attack attacks breach
breaches leak leaks reuse history entropy list lists database file files column table brute bruteforce regex validation validator verification confirmation format management app apps tool tools extension plugin setting settings
toggle button icon visibility guess guessing notification notifications email emails link links request requests provider providers service services library package module function parameter param variable option options feature
retry retries attempt attempts lockout reminder backup export import holder admin admins owner keeper person guy expert poster sticker note notebook card sign slip regain reactivate reauthenticate relogin
expire expires expired expiring leaked unchanged unset undefined mistyped retype resend stolen hacked hijacked phishing guessed autofilled autosave autosaved passwordless whitelist blacklist
vergessen ändern zurücksetzen falsch ungültig oublié modifier changer réinitialiser olvidada olvidé cambiar restablecer incorrecta esquecida esqueci alterar redefinir vergeten wijzigen herstellen""".split())
# 光是字母的一个词（_pw_rare），前后这样说着密码的名称，就是值（_pw_lettered）
_PW_LETTERS = re.compile(r"(?<![^\W_一-鿿]|[@.$/\\_-])[^\W\d_一-鿿]+(?:[-.&+/'][^\W\d_一-鿿]+)*(?![^\W一-鿿]|[@$/\\-]|\(\))")
_PW_THE = r"(?:the|my|our|your|his|her|their|its|a|an|this|that|[A-Za-z]{1,20}'s)"
_PW_LIKE = (r"(?:[ ](?!(?:with|for|to|of|in|on|at|by|who|whose|that|which|one|person|guy|the|a|an|my|our|your|his|her|their|and|or|but|not|about|where|when|what|if)[ ])[A-Za-z0-9'-]{1,16}){0,3}[ ]")
_PW_BE = r"(?:is|was|are|(?:will|should|would|must|might|may|could|can|used[ ]to|has[ ]to)[ ]be|has[ ]been|becomes?|became|remains?|stays?|equals?|reads?|goes)(?:[ ](?:still|now|also|actually|probably|currently|already|just|only|really))*"
_PW_VALUE_FIRST = re.compile(r"[\"'”’」』]?(?:" + "|".join((
    rf"(?i:[ ]{_PW_BE}(?:[ ]{_PW_THE})?{_PW_LIKE})", rf"(?i:'s[ ](?:the|my|our|your|his|her|their)(?![A-Za-z]){_PW_LIKE})", rf"(?i:(?:[ ](?:back[ ]|over[ ])?in(?:[ ]there)?)?[ ]as(?:[ ]{_PW_THE})?{_PW_LIKE})", rf"(?i:[ ](?:is|was)[ ]what(?:[ ][A-Za-z0-9'-]{{1,16}}){{1,5}}[ ](?:as|for)(?:[ ]{_PW_THE})?{_PW_LIKE})",          # 「X is my wifi password」「use X as the password」
    rf"(?i:[ ]?(?:[,;(]|[ ][-–—]+)[ ]*(?:(?:that|this|it|which)(?:'s|[ ]is|[ ]was))(?:[ ]{_PW_THE})?{_PW_LIKE})", rf"(?P<dash>(?i:[ ][-–—]+(?:[ ]{_PW_THE})?{_PW_LIKE}))",          # 「X, that's the password」
    r"(?:[ ]?[,;:])?[ ]*(?:(?:来|去|就|也|还|都|才|又|仍然?|一直|现在|可以|能|会|应该|可能|好像|大概|其实|继续)*(?:是(?:不是)?|(?P<no>(?:已经|早就?)?不是)|为(?!了)|当(?![时天然初年场])(?:成|作|做|了)*|[做作](?!了)|[设改换定用做作](?:了|来)?[成为作做]了?)|[这那]个?(?:就?是)?)(?P<zh>[^\n,;。:!?()]{0,16})",          # 「用 X 当 wifi 密码」「X，这是密码」
    r"[ ]?(?:=|[-=]+>|→)[ ]?(?P<eq>[^\n,;。:!?()]{0,16})")) + ")")
_PW_VERB_X = re.compile(rf"(?i:(?<![A-Za-z])(?:(?P<use>use|try|enter|put|pick|choose|go[ ]with|went[ ]with)|(?P<its>(?:it|that)(?:'s|[ ]is|[ ]was))|(?P<make>make|made|set)|(?P<ask>is|was)|type|key[ ]in|punch[ ]in|input)(?:[ ]in)?[ ](?:in[ ])?)[\"'“‘「]?$")
_PW_FOR_IT = {"use": re.compile(rf"(?i:[\"'”’]?[ ]for(?:[ ]{_PW_THE})?{_PW_LIKE})"), "make": re.compile(rf"(?i:[\"'”’]?[ ]{_PW_THE}{_PW_LIKE})"),
              "its": re.compile(rf"(?i:[\"'”’]?[ ]for(?:[ ]{_PW_THE})?{_PW_LIKE})"),          # 「it's X for the wifi password」
              "ask": re.compile(rf"(?i:[\"'”’]?(?:[ ](?:still|now|really))?[ ]{_PW_THE}{_PW_LIKE})"), None: re.compile(r"(?i:[\"'”’]?[ ](?:when|if|where|at|in|into)(?:[ ][A-Za-z0-9'-]{1,16}){0,8}[ ])")}          # 「type X when it asks for the password」
_PW_BUSY = re.compile("管|忘|问|找|查|负责|要|想|需|没|不|给|发|告诉|帮|说|知道|记|存|泄|破解|猜|重置|输|填|用|改|换|设|登")          # 「Priya 是告诉我密码的」：说的是人；「X 是她给我的密码」不是
_PW_MINE = re.compile("的(?:(?:账号|帐号|账户|用户名)(?:和|跟|与|及|、|/)?)?$")          # 「X 是她给我的密码」「fern / X 是登录的账号密码」
_PW_NOT_IT = re.compile(r"[ ]?(?:的?(?:管理|工具|软件|生成|破解|字段|策略|算法|哈希|加密|重置|库|服务|系统|平台|公司|产品|插件|项目|模块|函数|变量|类|表|框)|的(?:人|那个人|地方)|的$)")
_PW_RESET = re.compile(r"(?i:(?<![A-Za-z])(?:chang|set|reset|updat|switch|mak|made|rotat)[a-z]{0,4}(?![A-Za-z]))")
_PW_WORDS = r"(?:[ ][A-Za-z0-9'-]{1,20})"
_PW_NEXT_TO = re.compile(r"(?i:'s)?[ ][\"'“‘(]?")          # 「pw X」「the password's X」
_PW_VALUE_LAST = [re.compile(p) for p in (
    rf"(?i:{_PW_WORDS}{{0,8}}?(?:'s(?:[ ](?:still|now|also|actually|probably|just))?|[ ]{_PW_BE})(?:[ ](?:always|simply|called|set[ ]to))?[ ][\"'“‘]?)",          # 「the password we use is X」
    rf"(?i:{_PW_WORDS}{{0,4}}?[ ](?:begin|start|end)(?:s|ning|ing)?[ ](?:with|in)[ ][\"'“‘]?)", r"(?i:[ ](?:(?:was|is|has[ ]been|been|got)[ ])?(?:changed|reset|updated|switched)[ ]from[ ][\"'“‘]?)")]
_PW_FROM_ZH = re.compile(r"[ ]?[是已经刚都就]{0,4}从[ ]?[\"'“‘「]?"), re.compile(r"[\"'”’」]?[ ]?(?:改|换|变)(?:[成为掉了过]|$)")          # 「密码从 X 改成别的了」
_PW_TO = re.compile(rf"(?i:{_PW_WORDS}{{0,4}}?(?:[ ](?:over|back))?[ ](?:(?P<to>to|into)(?:[ ]be)?|as|(?P<from>from))[ ][\"'“‘]?)")          # 「changed the passcode to X」
_PW_IN_ORDER = re.compile(r"[ ](?i:the|an?|my|your|our|his|her|its|their|it|them|him|us|me|this|that|these|those|all|any|every)(?![A-Za-z])")          # 「reset the password to troubleshoot the sync」：to 后面是动词
_PW_TAIL = re.compile(r"[\"'”’)]?(?:[ ]*(?:$|[\n.,;:!?。)…–—]|-[ ]|[一-鿿])|[ ](?i:please|thanks|thx|pls|now|again|today|yesterday|tonight|ok|okay|btw|cheers|and|but|works?|worked|stopped|expired|fail(?:s|ed)|no[ ]longer|won't|isn't|doesn't|didn't|to[ ]get[ ]in)(?![A-Za-z]))")          # 紧挨着的值到这里完了：后面还连着英文词的是一句话
_PW_UNCHANGED = re.compile(r"一样|没有?[变改换动]|不用[变改换动]|不变|未变|相同|老样子|照旧|还是(?:那|原|老|上)|(?i:(?<![A-Za-z])(?:same|still[ ](?:the|my|our)|unchanged|(?:has|did)(?:n't|[ ]not)[ ]changed?|not[ ]changed|as[ ](?:before|usual|always))(?![A-Za-z]))")
_PW_ASKED = re.compile(r"多少|什么|啥|哪|谁|怎|吗|呢|(?i:(?<![A-Za-z])(?:what|who|which|how|can|could|would|do|does|did|please|thanks|thank)(?![A-Za-z]))")
_PW_ALONE = re.compile(r"[\"'”’」)]*(?:[ ]?(?:那个|这个|就[行好]|就?可以|即可|没错|啊|呀|吧|哦|呢|啦|了|哈|哟|~|(?i:please|thanks|now|still|again)))*[ .!]*")          # 一个分句除了它没有别的
_PW_BOX_X = re.compile(r"[^\n,;。!?A-Za-z]{0,8}(?:输入?|填|写|敲|打|键入|是)(?:上|了|的是|的|着)?[ ]?[\"'“‘「]?")          # 「密码框里输 X」


def _pw_quantity(text: str, i: int) -> int:
    """text[i:] 开头是带单位的数量、日期、时间、版本号、手机号（_PW_OTHER）的到哪里为止；不是的 0。"""
    return next((m.end() for rx in _PW_OTHER if (m := rx.match(text, i))), 0)


def _pw_other(text: str, i: int, tight: str = "") -> int:
    """text[i:] 开头是一个说得清的别的东西：_PW_OTHER、_PW_TERM 那些，文件名，密钥的长度，软件的版本号，介词后面的年份，邮箱和网址（它们自己的规则换）。到哪里为止；不是的 0。
    「1990-03-15」「08:21」「60s」「tiger.sh」这种单独写着就可能是密码的，紧跟在「是」后面（tight："是"）、紧跟在名称后面又没有下文的（tight："名称"）当成值。"""
    if m := _SCHEME.match(text, i):
        return re.compile(r"[^\s一-鿿]*").match(text, m.end()).end()
    if end := _pw_quantity(text, i):
        return end
    end = _pw_run(text, i)
    bare = i + len(text[i:end].rstrip("?"))
    if _PW_TERM.fullmatch(text, i, bare):
        return bare
    if (m := _PW_BARE.match(text, i)) or (m := _PW_FILE.fullmatch(text, i, bare)):
        return m.end() if not tight or tight == "名称" and re.match(r"[ ]?[A-Za-z一-鿿]", text[m.end():m.end() + 2]) else 0
    if re.fullmatch(_PW_YEAR, text[i:bare]) and _PW_SINCE.search(text, max(0, i - 40), i):
        return bare
    if re.fullmatch("[0-9]+|0x[0-9A-Fa-f]+", text[i:bare]) and _PW_NUMBERED.search(text, max(0, i - 12), i):
        return bare
    if m := _PW_APP_VERSION.match(text, i):
        if text[max(0, i - 24):i].endswith(" ") and text[max(0, i - 24):i].split(" ")[-2] in _PW_APPS:
            return m.end()
    if (m := _PW_KEY_SIZE.match(text, i)) and _PW_KEY_LONG.search(text, max(0, i - 40), i):
        return m.end()
    return end if _EMAIL.fullmatch(text, i, end) or (m := _BARE_URL.fullmatch(text, i, end)) and _bare_host(m) else 0


def _pw_odd(word: str) -> bool:
    """说不清是什么的一串字像不像密码：带数字或者符号。平常写法里的符号（what's、sign-in、--user）、排版用的横线星号不算；软件名、协议名不算。"""
    if word in _PW_APPS:
        return False
    if re.search(r"\d", word):
        return True
    if not re.search(r"\w", word):
        return len(word) >= 3 and not re.fullmatch(r"[-=_.~*•#|/\\]+", word)
    return bool(re.search(r"[!-/:-@\[-`{-~]", word)) and not _PW_PLAIN.fullmatch(word)


def _pw_edge(text: str, k: int) -> bool:
    """text[k] 是 , 或 ;：分句是不是到这里完了。夹在值里的（「Ab1,xK9;z7」「4, 8, 2, 1」）不是。"""
    before, after, there = text[k - 1:k], text[k + 1:k + 2], k + 1 + (text[k + 1:k + 2] == " ")
    if before.isdigit() and not text[k - 2:k - 1].isdigit() and re.match(r"[0-9](?![0-9])", text[there:there + 2]) and not _pw_quantity(text, there):
        return False
    return (not after or after.isspace() or _han(after) or after in _PW_GAP + "\"'" or not before or before.isspace() or _han(before) or before in _PW_GAP + ")]}\"'"
            or bool(_SCHEME.match(text, k + 1) or _pw_quantity(text, k + 1)))


def _pw_trim(text: str, i: int, j: int) -> int:
    """text[i:j] 句尾的标点、后面还有话的冒号、只有一半的括号引号不算它的：到哪里为止。"""
    while j > i + 1 and (text[j - 1] in ".:," or text[j - 1] in "\"'`" and text.count(text[j - 1], i, j) % 2
                         or text[j - 1] in ")]}" and text.count(text[j - 1], i, j) > text.count("([{"[")]}".index(text[j - 1])], i, j)):
        j -= 1
    return j


@lru_cache(maxsize=8)
def _pw_runs(text: str) -> dict[bool, tuple[int, int]]:
    """text 里上一次看过的那一串从哪里起、到哪里为止（_pw_run）：一长串中间的每一处不用从头再走一遍。"""
    return {}


def _pw_run(text: str, i: int, han: bool = False) -> int:
    """从 i 起一串没有空白、没有汉字的字（han：汉字也算）到哪里为止。"""
    runs = _pw_runs(text)
    start, j = runs.get(han, (0, 0))
    if not (seen := start <= i < j):
        j = i
    while j < len(text) and not (text[j].isspace() or not han and _han(text[j]) or text[j] in _PW_GAP or text[j] in ",;" and _pw_edge(text, j)
                                 or text[j] == "(" and re.match(r"\([^()\n]*[一-鿿]", text[j:j + 40]) or j > i and not text[j - 1].isalnum() and _SCHEME.match(text, j)):
        j += 1
    if not seen:
        runs[han] = i, j
    return max(i + 1, _pw_trim(text, i, j))


def _pw_tail(text: str, end: int) -> int:
    """带数字的一串到 end 为止，后面粘着的两三个汉字也是值的（「2580小满」「2580小满是密码」）：到哪里为止。"""
    m = re.match("[一-鿿]{1,3}?(?![一-鿿]|$)|[一-鿿]{1,3}?(?=$|[是这那的当做作])", text[end:end + 4])
    return end + (m.end() if m and not _PW_FUNCTION.search(m.group()) else 0)


def _pw_opens(text: str, i: int) -> bool:
    """text[i] 是一个开着的括号、引号。"""
    c, before, after = text[i], text[max(0, i - 1):i], text[i + 1:i + 2]
    if c not in _PW_CLOSE or _PW_CLOSE[c] != c:
        return c in _PW_CLOSE
    if not after or after.isspace() or after in ":,;.)]}" or c == "'" and before.isalnum():
        return False
    return not before or before.isspace() or before in ":=([{," or text.count(c, text.rfind("\n", 0, i) + 1, i) % 2 == 0


def _pw_value(text: str, i: int) -> int:
    """冒号、等号、箭头后面从 i 起的一整段到哪里为止：到空白；全是汉字的到分句完；助记词那样隔着空格的几个英文词一起。"""
    end = _pw_run(text, i, True)
    if not re.search(r"[!-~]", text[i:end]):
        while end < len(text) and text[end] not in "\n。)]}」』】”’" and not (text[end] in ",;" and _pw_edge(text, end)):
            end += 1
    elif text[i:end].isascii():
        while (m := re.compile(r"[ ]+(?=[!-~])").match(text, end)) and not _PW_LABEL.match(text, m.end()) and not _SCHEME.match(text, m.end()):
            stop = _pw_run(text, m.end(), True)
            if text[stop:stop + 1] == ":" or not text[m.end():stop].isascii():
                break
            end = stop
    return end


def _pw_line(text: str, i: int, marked: bool) -> tuple[int, int] | None:
    """名称和值上下两行：下一行头一个分句整个是一个值的，在哪里。marked：名称后面有冒号，下一行不是另一个名称就是值。"""
    a = i + len(re.match(r"(?:[ \t]*\n){0,2}[ \t]*", text[i:]).group())
    b = next((k for k in range(a, len(text)) if text[k] in "\n。" or text[k] in ",;" and _pw_edge(text, k)), len(text))
    v = text[a:b].rstrip()
    if not v or _PW_LABEL.search(v) or v[-1] == ":" or v in _PW_APPS or (m := _PW_DEVICE.match(v)) and _PW_MODEL.fullmatch(v, m.end()) or _pw_other(text, a, "" if marked else "名称") >= a + len(v):
        return None
    if marked or len(v) >= 3 and re.fullmatch(r"[一-鿿]{0,6}[^\s一-鿿]+(?:[ ]+[^\s一-鿿]*\d[^\s一-鿿]*)*[一-鿿]{0,3}", v) and re.search(r"\d", v) or re.fullmatch(r"(?=.*[^\w:])[!-~]{4,}", v):
        return a, a + len(v)
    return None


def _pw_clauses(text: str) -> list[tuple[int, int, int]]:
    """text 分成一个一个分句：（往前看从哪里起，从哪里起，到哪里为止）。「Tiger9! 是密码」的 ! 是不是句尾说不清：那一串两边的分句都算。"""
    out: list[tuple[int, int, int]] = []
    low = start = i = 0
    chunk = last = 0          # 一串没有空白、没有汉字的到 chunk 为止，它最后一个字母、数字后面是 last
    while i < len(text):
        if i >= chunk:
            m = re.compile(r"[!-~]+|[^!-~]").match(text, i)
            head, chunk, last = i, m.end(), i + len(m.group().rstrip(string.punctuation))
            if last == head and len(m.group()) >= 4 and _pw_odd(m.group()):          # 「!!## 是密码」
                i = chunk
                continue
        c = text[i]
        dots = re.compile(r"[!?.]*").match(text, i).end()
        if text.startswith("..", i):
            i = dots
        elif c in "\n。" or c in ",;" and _pw_edge(text, i) or c in "!?." and (i >= last or _PW_STEP.match(text, i + 1)):
            out.append((low, start, i))
            low = head if c in "!?" and i > head else max(dots, i + 1)
            i = start = max(dots, i + 1)
        else:
            i += 1
    return [*out, (low, start, len(text))]


def _pw_owned(text: str) -> list[tuple[int, int]]:
    """自己有名字、有自己的规则换成代号的号码（「订单 482100」「尾号 4417」「账号 lilei01」、门牌、IP、证件号）在哪几处：在密码前面也不当密码。"""
    flat = _flat(text)
    out = [m.span("v") for rx in (_TAIL, _HIS_VALUE, _HIS_LOGIN, _QQ, _POSTCODE_CN, _SORT_CODE) for m in rx.finditer(text)]
    out += [m.span("v") for m in _LABELLED_NUM.finditer(flat)] + [m.span(m.lastgroup) for rx in (_ROOM_NO, _REFERENCE) for m in rx.finditer(text)]
    out += [m.span("v" if m["v"] else "w") for m in _WECHAT.finditer(text)]
    out += [m.span() for rx in (_IP, _ID, _DEVICE, _PHONE_CN_LAND, _PHONE_US) for m in rx.finditer(text)] + [m.span() for m in _PLATE.finditer(text) if not m["low"]]
    out += [m.span() for m in _HANDLE.finditer(text) if m.group()[1:].lower() not in _NOT_HANDLES]
    return out + [m.span() for rx, ok in ((_CARD, luhn_ok), (_PHONE_UK, _uk_ok), (_PHONE_INTL, _intl)) for m in rx.finditer(flat) if ok(m.group())]


def _pw_strings(text: str, a: int, b: int, least: int, owned: list[tuple[int, int]], tie: str = "") -> list[tuple[int, int]]:
    """text[a:b] 里带数字、符号的（_pw_odd）、least 个字以上、说不清是别的东西的每一串在哪几处，连着它前后粘着的汉字；一组一组的数字算一串。
    密码的名称前面，密码框、密码强度这些的前后都用它。tie："是" 是说这一串后面就接着密码的名称（「19:47，这是密码」），看前后的字也看得出来。"""
    out: list[tuple[int, int]] = []
    ends = {}
    for x, y in owned:
        ends[x] = max(y, ends.get(x, 0))
    i = a
    while i < b:
        if i in ends:
            i = ends[i]
        elif text[i] == "〇" or _han(text[i]):
            m = _PW_HAN_NUMBER.match(text, i, b)
            if m and len(m.group()) >= least:
                out.append(m.span())
            i = m.end() if m else i + 1
        elif text.startswith("..", i):
            i = re.compile(r"\.+").match(text, i).end()
        elif text[i].isspace() or text[i] in _PW_GAP or text[i] in "\"'`()[]{}<>,;:":
            i += 1
        else:
            end = min(_pw_run(text, i), b)
            tight = "是" if tie and not text[end:b].strip() or _PW_IT_IS.match(text, end) or _PW_TAKE.search(text, max(a, i - 8), i) else ""
            if (x := next((x for x in range(i, end) if x in ends), 0)) and not re.search(r"\w", text[i:x]):          # 「订单 #482100」
                i = x
                continue
            if stop := _pw_other(text, i, tight):
                i = min(max(stop, i + 1), b)
                continue
            digits = text[i:end].isdigit()
            while digits and (g := re.compile(r"[ ](?=[0-9]+(?![0-9A-Za-z]))").match(text, end)) and g.end() < b and g.end() not in ends and not _pw_other(text, g.end()):
                end = min(_pw_run(text, g.end()), b)
            word = text[i:end] if tight else text[i:end].rstrip("!?.,:")
            if len(word.replace(" ", "")) >= least and _pw_odd(word):
                han = i
                while han > max(a, i - 8) and _han(text[han - 1]):
                    han -= 1
                out.append((max((m.end() for m in _PW_STOP.finditer(text, han, i)), default=han), min(_pw_tail(text, end), b)))
            i = end
    return out


def _pw_first(text: str, a: int, b: int, owned: list[tuple[int, int]], near: bool) -> list[tuple[int, int]]:
    """分句 text[a:b] 一开头就是一串（前面最多是连着的词）的，在哪几处：带数字、符号的，一组一组的数字算一串；「就是」「新的是」后面只有字母的词也算。
    near：密码那个分句里没有值、这是紧跟着的一个：前面还可以有几个别的字，短的也算。"""
    if _PW_STEP.match(text, a + (text[a:a + 1] == " ")):
        return []
    for rx in (_PW_AGAIN, _PW_NEAR)[:1 + near]:
        if not (m := rx.match(text, a, b)):
            continue
        at, i = m.start("han"), m.end("han")
        if any(x <= i < y or x == at for x, y in owned) or _pw_other(text, i, "是" if _PW_RENEWED.search(text, a, at) else ""):
            continue
        end = min(_pw_run(text, i), b)
        word = text[i:end].rstrip("!?.,")
        if not _pw_odd(word or text[i:end]) or _PW_LABEL.match(text, i) or not re.search(r"[\d#$%^&*+=~@\\|_]", word or text[i:end]) and not text[a:at].strip():
            continue
        if not near and len(word) < (4 if at < i else 3):
            continue
        while (g := _PW_NEXT.match(text, end, b)) and not _pw_other(text, g.end()) and not any(x <= g.end() < y for x, y in owned):
            end = min(_pw_run(text, g.end()), b)
        return [(at, min(_pw_tail(text, end), b))]
    if (m := _PW_HAN_NUMBER.match(text, _PW_JOINED.match(text, a, b).end(), b)) and text[m.end():m.end() + 1] not in tuple("楼层位个月号天班线次"):
        return [m.span()]
    if m := _PW_SAME.match(text, a, b):
        end = min(_pw_run(text, m.end()), b)
        word = text[m.end():end].rstrip("!?.,")
        if word.lower() not in _PW_TALK_EN and word not in _PW_APPS and not _PW_LABEL.match(text, m.end()) and not _pw_other(text, m.end()):
            return [(m.end(), m.end() + len(word))]
    if (m := _PW_NEW.match(text, a, b)) and not _PW_TALK_ZH.match(text, m.end()) and not _PW_KIND_ZH.match(text, m.end()) and not _pw_quantity(text, m.end()):
        return [(m.end(), min(_pw_run(text, m.end(), True), b))]
    return []


def _pw_topic(text: str, name: str, at: int, i: int, clauses: list[tuple[int, int, int]]) -> str:
    """密码的名称（到 at 为止）那个分句到 i 完了，除了它没有别的话：「密码嘛，…」是 "topic"，「密码有两个，…」是 "many"；别的是空的。"""
    start = clauses[bisect_right(clauses, max(at - 1, 0), key=lambda c: c[1]) - 1][1]
    head = text[start:max(start, text.rfind(name, start, at))]
    if not at or _PW_DOES.search(head):
        return ""
    return "topic" if _PW_MOOD.fullmatch(text, at, i) else "many" if _PW_MANY.fullmatch(text, at, i) else ""


def _pw_after(text: str, i: int, clauses: list[tuple[int, int, int]], owned: list[tuple[int, int]],
              found: Iterable[tuple[int, int]] = (), topic: str = "") -> list[tuple[int, int]]:
    """密码那个分句到 text[i] 这个标点完了，后面的分句里的值在哪几处。found：那个分句里已经找到的值，有了后面的也照看：前一个常常是认错的（「密码是前台给的，纸上写着 …」），或者后面是新的那一个。
    看紧跟着的一个，同一句话里再看两个；是值的后面接着看，那几个分句里别的串也算。topic（_pw_topic）：紧跟着的那个分句里最先的一串不在开头也算；说了别的话的，
    紧跟着「是、写着、试」这些字的才算（「密码换过了，我记得纸上写的是 …」）。"""
    out: list[tuple[int, int]] = []
    sure = any(_pw_odd(text[a:b]) for a, b in found)
    topic = "many" if sure else "asked" if found or not topic else topic
    k = bisect_right(clauses, i, key=lambda c: c[1])
    far = 0
    for n in range(k, min(k + 8, len(clauses))):
        _, a, b = clauses[n]
        cut = clauses[n - 1][2]
        if far and (far > 2 or text[cut] not in ",;" and not (out and out[-1][1] == cut)):          # 「Tiger9! 和 …」的 ! 不是句尾
            break
        if not text[a:b].strip():
            if text[b:b + 1] == "\n":
                break
            continue
        if topic and _PW_FILLER.fullmatch(text, a, b):
            continue
        hit = _pw_first(text, a, b, owned, not sure and not far)
        if hit or topic:
            rest = _pw_strings(text, hit[-1][1] if hit else a, b, 3, owned)
            hit += [(x, y) for x, y in rest if y - x >= 4 and (hit or topic != "asked") or _PW_SAID.search(text, max(a, x - 12), x) and not _pw_other(text, x)][:1 if topic == "topic" and not hit else None]
        out += hit
        sure, far, topic = sure or bool(hit), 1 if hit else far + 1, "many" if hit and topic != "topic" or topic == "many" else ""
    return out


def _pw_before(text: str, m: re.Match[str], low: int, clauses: list[tuple[int, int, int]], k: int, owned: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """密码的名称 m 前面的值在哪几处：同一个分句（第 k 个）里的每一串，low 以前的归前一个名称看。
    这个分句说的是前面的（一开头就是「是、就是」，写着「这」，或者除了名称没有别的动作）：前面两个分句里最近的那一串也算；「都是」「两个密码」：前面三个分句里的每一串。"""
    least = 3 if re.search("(?i)cv[vc]|安全码|security", m.group()) else 4          # 卡背面的安全码是三位
    at, (first, start, stop) = m.start(), clauses[k]
    if m.group()[0].isascii() and (part := _PW_TOUCH.search(text, max(start, at - 60), at)):
        at = part.start()
    out = _pw_strings(text, max(first, low), at, least, owned)
    if start < low:
        return out
    ends = _PW_NOTHING.match(text[m.end():stop])
    says = _PW_SAYS.match(text, start, at)
    if says and (_PW_BLAME.match(text, m.end()) or _PW_DONE.search(text, start, at)):
        says = None
    if says and (says["all"] or says["one"] or says["both"]) or ends and _PW_COUNT.match(text, start, at):
        return out + [x for a, _, b in clauses[max(0, k - 3):k] for x in _pw_strings(text, max(a, low), b, least, owned, "是")]
    if says or _PW_THIS.search(text, start, at) or ends and (_PW_SAYS_EN.fullmatch(text, start, at) or at - start <= (16 if re.search("[一-鿿]", text[start:at]) else 48) and not _PW_DOES.search(text, start, at)):
        out += next((x[-1:] for a, _, b in reversed(clauses[max(0, k - 2):k]) if (x := _pw_strings(text, max(a, low), b, least, owned, "是"))), [])
    return out


def _password_spans(text: str, at: int, stop: int, name: str, clauses: list[tuple[int, int, int]], owned: list[tuple[int, int]]) -> tuple[list[tuple[int, int]], str | None]:
    """text（换成简体的）在 at 前面写着一个密码的名称（name）：同一个分句里它后面的值在哪几处；stop：下一个名称在哪里，后面的归它看。
    说不清是什么的都算值：带数字、符号的每一串，连着它前面的汉字；中文句子里的英文词（人人都知道的软件名除外）；冒号、等号、箭头、括号、引号
    后面的一整段。说得清是别的东西的（_pw_other）不算。返回（几处，到 stop 分句都没完的：name，给后面接着的一段用）。"""
    out: list[tuple[int, int]] = []
    zh = bool(re.search("[一-鿿]", name + re.split("[\n。,;!?]", text[max(0, at - 60):at])[-1]) or re.match(r"[^\n。,;!?一-鿿]*[一-鿿]", text[at:at + 200]))
    said, i, mark, lead = _PW_IS.match(text, at), at, "", at + len(re.match("[ \t\"'“”‘’「」():=]*", text[at:at + 40]).group())
    while i < stop:
        c = text[i]
        tight = "名称" if i <= lead else "是" if _PW_TIED.search(text[max(at, i - 12):i].rstrip(" \t\"'“”‘’「」()")) else ""
        if c == "\n":
            blank = not text[max(at, said.end() if said else at):i].strip(" \t:=\"'“”")
            if at and (blank or mark == ":" or not out) and (v := _pw_line(text, i + 1, blank and mark == ":")) and (blank or mark == ":" or v[1] - v[0] >= 4 and not _pw_other(text, v[0])):
                return [*out, v], None
            return out + (_pw_after(text, i, clauses, owned, out, topic) if text[at:i].strip() and (topic := _pw_topic(text, name, at, i, clauses)) else []), None
        if m := re.compile(r"\.{2,}").match(text, i):
            i = m.end()
            continue
        if c == "。" or c in ",;" and _pw_edge(text, i) or c in "!?." and not (mark == ":" and _pw_odd(text[i:_pw_run(text, i)])) and (not re.match(r"[!-~]*[0-9A-Za-z]", text[i + 1:]) or _PW_STEP.match(text, i + 1)):
            return out + _pw_after(text, i, clauses, owned, out, _pw_topic(text, name, at, i, clauses)), None
        if c.isspace():
            i += 1
        elif _pw_opens(text, i) and not (c in "([" and i > at and _ascii_alnum(text[i - 1])):
            line = text.find("\n", i)
            end = text.find(_PW_CLOSE[c], i + 1, line if line >= 0 else len(text))
            inside = text[i + 1:end].strip() if end >= 0 else ""
            if inside and not any(rx.fullmatch(inside) for rx in _PW_OTHER) and not re.fullmatch(_SCHEME.pattern + r"\S+", inside):
                out.append((i + 1, end))
            i, mark = (end + 1, "") if end >= 0 else (i + 1, ":")
        elif m := _PW_MARK.match(text, i):
            i, mark = m.end(), ":"
        elif m := _PW_DASH.match(text, i):
            i, mark = m.end(), mark or ("-" if tight else "")
        elif c in _PW_GAP or c in ")]}\"'`/":
            i += 1
        elif mark == ":":
            end = _pw_other(text, i) if _SCHEME.match(text, i) else _pw_value(text, i)
            if not _SCHEME.match(text, i):
                out.append((i, end))
            i, mark = end, ""
        elif _han(c) or c == "〇":
            end = i + 1
            if m := _PW_HAN_NUMBER.match(text, i):
                end = m.end()
                out.append((i, end))
            elif said and i == said.end() and not _PW_TALK_ZH.match(text, i) and not _PW_KIND_ZH.match(text, i):
                end = i + len(re.match("[一-鿿]+", text[i:]).group())
                end = end if _pw_other(text, end) else _pw_run(text, i, True)
                out.append((i, end))
            i = end
        else:
            last = text[slice(*out[-1])] if out and re.fullmatch("[ -]{1,3}", text[out[-1][1]:i][:4]) else ""
            one = last.isdigit() and len(last) == len(re.match("[0-9]*", text[i:]).group())          # 「4 8 2 1 位」的「1 位」是值的一截
            if not one and (end := _pw_other(text, i, tight)):
                i = end
                continue
            end = _pw_run(text, i)
            word, digit = text[i:end].rstrip("!?.,"), bool(re.search(r"\d", text[i:end]))
            if _PW_LABEL.match(text, i) or not tight and word in _PW_APPS:
                hit = False
            elif _pw_odd(word or text[i:end]):
                hit = True
            elif not re.search(r"\w", word):
                hit = False
            elif zh:
                hit = bool(re.search("[一-鿿]", name)) or word.lower() not in _PW_TALK_EN and not (tight == "名称" and word.lower() in _PW_NOUNS)
            else:          # 英文句子里的平常词：紧跟在「is」、破折号后面的才是值
                hit = (mark == "-" or bool(said) and i == said.end()) and word.lower() not in _PW_TALK_EN and not re.search("(?i)key|secret|token", name)
            if not hit:
                if text[end - 1] in "!?":
                    return out + _pw_after(text, end - 1, clauses, owned, out, _pw_topic(text, name, at, end - 1, clauses)), None
                i, mark = end, ""
                continue
            han = i
            while han > max(at, out[-1][1] if out else at, i - 8) and _han(text[han - 1]):
                han -= 1
            tie = max((m.end() for m in _PW_TIE.finditer(text, han, i)), default=0)
            i = tie or (han if digit else i)
            out.append((i, _pw_tail(text, end) if digit else end))
            i, mark = out[-1][1], ""
    return out, name


def _pw_near_box(text: str, at: int, stop: int, clauses: list[tuple[int, int, int]], owned: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """「密码框」「密码强度」「1Password」后面（到 at 为止是它，分句到 stop 完）的值在哪几处：带数字、符号的每一串；紧跟着冒号、等号、箭头、引号的一整段。"""
    m = re.compile(r"[ ]?(?:(?:[:=]|[-=]+>|→)[ ]*|[ ]?(?=[\"“‘「『]))").match(text, at)
    if m and (v := text[m.end():_pw_run(text, m.end())].rstrip("?")) not in _PW_APPS and m.end() < stop and not (text[at - 1:at] in tuple("箱本包") and re.fullmatch("[一-鿿]+", v)):
        return _password_spans(text, at, stop, "密码", clauses, owned)[0]
    here = _pw_strings(text, at, stop, 4, owned)
    after = [v] if text[stop:stop + 1] == "\n" and not text[at:stop].strip() and (v := _pw_line(text, stop + 1, False)) else _pw_after(text, stop, clauses, owned, here) if text[stop:stop + 1] in tuple(",;!?.。") else []
    return here + [(a, b) for a, b in after if b - a >= 4 and _pw_odd(text[a:b])]


def _pw_rare(v: str) -> bool:
    """光是字母的一串（「wu/qing」这样几截的也算）里有不是英文常用词（rules/english.txt）的。"""
    return bool(re.fullmatch(rf"[{_AZ}]+(?:[^\w\s][{_AZ}]+)*", v)) and any(len(w) > 2 and not _en_common(w.translate(_BARE)) for w in re.findall(f"[{_AZ}]+", v))


def _pw_rares(text: str) -> list[tuple[int, int]]:
    """text 里哪几个光是字母的词可以是密码（_pw_lettered）：4 个字以上，不是英文常用词、公开的名字、密码的名称、程序里的名字、说密码的哪一样东西的词（_PW_NOUNS）。"""
    out = []
    for w in _PW_LETTERS.finditer(text):
        v = re.sub(r"'s$", "", w.group())
        if len(v) >= 4 and v.lower() not in _PW_NOUNS and v.lower() not in _PW_TALK_EN and _pw_rare(v) and not public(v) and v not in _PW_APPS and not _PW_LABEL.fullmatch(v) and not _PW_IN_NAME.search(v):
            out.append((w.start(), w.start() + len(v)))
    return out


def _pw_lettered(text: str, m: re.Match[str], clauses: list[tuple[int, int, int]], rare: list[tuple[int, int]], box: bool = False) -> list[tuple[int, int, bool]]:
    """密码的名称 m 旁边光是字母的值在哪几处：（开始，结束，说法上是不是就是值）。_pw_strings、_password_spans 只认带数字、符号的，和紧跟在「是」后面、中文句子里的词；
    这里照说法认：动词在前（「changed the passcode to X」）、值在前（「用 X 当密码」）、紧挨着（「pw X」）、隔着一个分句（「密码跟上次一样，X」）。
    rare：X 可以是哪几个词（_pw_rares）。box：m 是密码框，只看「密码框里输 X」。
    紧挨着的、隔一个分句的，说的可能是人（「password Priya」），记的时候照 _note 看；别的说法上就是值。"""
    k = bisect_right(clauses, m.start(), key=lambda c: c[1]) - 1
    (_, start, stop), (at, end) = clauses[k], m.span()
    out: list[tuple[int, int, bool]] = []
    words = lambda a, b: rare[bisect_left(rare, (a, 0)):bisect_left(rare, (b, 0))]                     # noqa: E731
    if box:
        return [(a, b, False) for a, b in words(end, min(stop, end + 60)) if _PW_BOX_X.fullmatch(text, end, a)][:1]
    noun = (n := re.compile(r"[ ]([A-Za-z]+)").match(text, end)) and n[1].lower() in _PW_NOUNS
    if not noun and not _PW_NOT_IT.match(text[end:end + 8]):
        for a, b in words(max(at - 100, text.rfind("\n", 0, at) + 1), at):          # 值在前
            if x := _PW_VALUE_FIRST.fullmatch(text, b, at):
                rest = (x["zh"] or x["eq"] or "").strip()
                last = re.match(r"[ ]*(?:了|[\n.,;!?。]|$)", text[end:end + 4])
                hit = (not x["no"] or last and "了" in last.group()) and (not x["dash"] or last) and (not _PW_BUSY.search(rest) or _PW_MINE.search(rest)) and (x["eq"] is None or rest or _han(m.group()[0]))          # 「hashed = password」是程序
            else:
                verb = _PW_VERB_X.search(text, max(0, a - 16), a)
                hit = verb and (_PW_FOR_IT[verb.lastgroup].fullmatch(text, b, at) or verb["use"] and _PW_FOR_IT[None].fullmatch(text, b, at)) and not (verb["use"] and m.group()[-1] in "sS" or verb["its"] and re.match("(?i:s|[ ](?:reset|change|side|part|stuff|thing|question|issue|problem)s?(?![a-z]))", text[end:end + 10])) or re.fullmatch(r"[ ]?\([一-鿿A-Za-z0-9 -]{0,16}", text[b:at]) and re.match(r"[ ]?\)", text[end:]) and (text[b] == " " or _han(m.group()[0]))
            if hit:
                out.append((a, b, True))
    many = m.group()[-1] in "sS"          # 「passwords changed from Larkfield to Vaultwarden」：说的是放在哪
    near, before = words(end, min(stop, end + 160)), text[max(start, at - 60):at]
    for a, b in near:
        there, mine = text[end:a], text[b:b + 2] != "'s"
        if not mine or noun and there != " ":
            continue
        to = _PW_RESET.search(before) and _PW_TO.fullmatch(there)
        if any(rx.fullmatch(there) for rx in _PW_VALUE_LAST[:2 if many else 3]) or _PW_FROM_ZH[0].fullmatch(there) and _PW_FROM_ZH[1].match(text, b) or to and (to["to"] and not _PW_IN_ORDER.match(text, b) or to["from"] and re.match(r"[ ](?:in)?to[ ]", text[b:b + 6])):
            out.append((a, b, True))
        elif _PW_TAIL.match(text, b) and (_PW_NEXT_TO.fullmatch(there) or to and not to["from"]) or _PW_UNCHANGED.search(there) and re.search(r"[ ][-–—]+[ ][\"'“‘]?$", there):
            out.append((a, b, False))
    if out or stop - end > 80 or near and not text[end:near[0][0]].strip(" :="):
        return out
    same, asked = _PW_UNCHANGED.search(text, max(start, at - 60), stop), text[stop:stop + 1] == "?" or _PW_ASKED.search(text, max(start, at - 60), stop)          # 隔一个分句
    topic = _PW_MOOD.fullmatch(text, end, stop) and re.fullmatch(rf"[ ]*(?i:{_PW_THE}(?:[ ][a-z-]{{1,10}})?)?[ ]*", text[max(start, at - 60):at])          # 「password, X」「密码嘛，X」
    for n in range(k + 1, min(k + 3, len(clauses))):
        _, a, b = clauses[n]
        cut = text[clauses[n - 1][2]:clauses[n - 1][2] + 1]
        if n > k + 1 and cut not in tuple(",;"):
            break
        lead = _PW_JOINED.match(text, re.compile("[ ]*(?:还|仍|依?然|照样|用|which[ ])*").match(text, a, b).end(), b).end()
        if not (w := next((w for w in words(lead, b) if w[0] == lead), None)):
            continue
        name = text[slice(*w)].istitle()
        if text[stop - 1] in "\"'" and text[lead - 1] in "\"'":          # 程序、JSON 里的一串：「"密码换了", "reword"」
            break
        done = _PW_ALONE.fullmatch(text, w[1], b)
        if done or same and not name and re.match(r"[ ]?[一-鿿]", text[w[1]:b]):
            if name and not topic and (asked or not same and (cut == "\n" or not re.search("[一-鿿]", text[max(start, at - 60):stop]))):          # 「密码多少，Priya？」「Thanks for the password, Priya」：叫的是人
                continue
            return [(*w, False)]
    return out


# ───────────── 密码列成一串的：标题下面一行一个、表格、一句里几个、JSON 和配置 ─────────────
# 先看整段文字的样子（_PwLists），给出值在哪几处、名称在哪几处；名称留着，上面的规则也不删它。
# 留着的只有认得出的：名称（_PW_THINGS、软件名）、界面上的字（_PW_SCREEN）、平常的配置项（_PW_FIELDS）；拆不开、认不出的整个算值

# 清单里写在值前面的名称由这些词拼成（「家里的路由器」「back door」）
_PW_THINGS = frozenset("""微信 支付宝 淘宝 京东 微博 抖音 银行 银行卡 卡 网银 信用卡 社保 公积金 医保 学信网 教务 邮箱 邮件 企业 企业邮 门户 论坛 游戏 会员 网站 官网 后台 管理 管理员 数据库 服务器 远程 桌面 系统 开机 锁屏 登录 登陆 支付 交易 查询 取款 解压 打开
路由器 光猫 猫 网关 无线 无线网 宽带 网络 热点 访客 电视 机顶盒 投影 投影仪 打印机 摄像头 监控 音箱 平板 手机 电脑 笔记本 台式机 主机 硬盘 U盘 备份 备份盘 云盘 网盘 相册 门铃
单元门 入户门 大门 房门 后门 前门 铁门 小区 楼下 楼上 楼道 门禁 门锁 门 车库 车位 车 保险柜 保险箱 柜子 柜 箱子 箱 行李箱 信箱 快递柜 储物柜 抽屉 自行车 锁 闸机 电梯 仓库 机房 阁楼 地下室
家里 家 公司 单位 学校 办公室 会议室 实验室 宿舍 出租屋 老家 新家 店 店里 爸妈 爸 爸爸 妈 妈妈 老公 老婆 孩子 儿子 女儿 爷爷 奶奶 外公 外婆 哥 哥哥 姐 姐姐 弟 弟弟 妹 妹妹 室友 朋友
地窖 谷仓 车棚 主 副 大 小 旧 新 老 原来 现在 当前 备用 默认 初始 临时 第一 第二 第三 第四 第五 一个 另一个 另一 另个 其他 其它 别的 个人 工作 私人 常用 一般 统一 共用 测试 正式 生产 账号 账户 用户名 用户 名称 名字
安全问题 密保 提示问题 答案 恢复 前台 客厅 卧室 书房 厨房 阳台 东边 南边 西边 北边 左边 右边 前边 后边 上面 下面 的 里 里的 用 用的 和 与 及 号 楼 层 室 单元 栋
wi fi wifi wlan ssid router gateway modem network guest main front back side door gate garage garden house home flat room office work school bank card mail e email phone mobile laptop desktop computer pc mac tablet tv
server nas vpn vps ssh ftp smtp imap db database admin root user account login app site web cloud backup recovery old new spare temp default safe locker suitcase bike car alarm lock printer camera dev test prod staging local remote my the mum dad kid kids family shed loft cellar""".lower().split())
# 「密码」单独占一行、下一行整个是这些的，是登录页、设置页的字，不是清单
_PW_SCREEN = frozenset("""登录 登陆 登入 登出 注册 注销 退出 忘记 忘了 找回 重置 修改 更改 变更 设置 设定 确定 确认 取消 完成 保存 提交 继续 返回 下一步 上一步 跳过 关闭 打开 开启 启用 停用 显示 隐藏 查看 编辑 添加 新增 新建 创建 删除 移除 清除 清空 复制 粘贴 分享 导出 导入 搜索 查找 刷新 更多 全部 其他 其它 帮助
反馈 客服 联系 关于 首页 主页 我的 个人 中心 消息 通知 声音 提醒 通用 外观 显示器 亮度 墙纸 壁纸 键盘 鼠标 触控板 触控 打印机 扫描仪 蓝牙 网络 无线局域网 无线 局域网 蜂窝 蜂窝网络 移动数据 热点 个人热点 飞行模式 勿扰 专注 专注模式 模式 屏幕 使用 时间 锁定 锁屏 桌面 程序坞 控制中心 菜单栏 聚焦 辅助功能 隐私 安全 安全性 用户 群组 家人 共享
互联网 账户 账号 钱包 支付 电池 电源 节能 存储 空间 软件 系统 更新 升级 备份 还原 日期 语言 地区 输入法 输入 启动磁盘 关于本机 本机 面容 指纹 触控ID 面容ID 手势 通行密钥 钥匙串 密钥 密码 口令 验证码 验证 短信 获取 发送 重新 再次 重复 新 旧 原 当前 老 管理 管理器 强度 弱 中 强 错误 正确 无效 有效 提示 规则 长度 保护 加密 策略 自动 填充 填写 记住 记住我 保持 状态
免 一周 七天 内 手机 手机号 邮箱 邮件 用户名 昵称 姓名 头像 资料 微信 支付宝 扫码 扫一扫 二维码 第三方 方式 切换 没有 还没有 已有 已经 立即 马上 去 用 以 或 或者 和 与 及 的 请 您 你 不能 不可 为空 为 空 必填 选填 可选 至少 最少 最多 位 字符 字母 数字 大写 小写 大小写 符号 特殊 包含 同意 阅读 协议 用户协议 服务条款 条款 政策 隐私政策 需要 必须 由 组成 不 一致 两次 太 短 长 简单
所有 项目 分组 类别 收藏 收藏夹 最近 历史 记录 列表 标签 备注 网站 应用 程序 扩展 插件 浏览器 相机 照片 音乐 地图 日历 备忘录 提醒事项 电话 信息 通讯录 健康 天气 时钟 文件 已删除 回收站 废纸篓 开 关 是 否 吗 了 被 已 泄露 建议 监控 服务 功能 高级 基本 设备 在线 离线 连接 断开 成功 失败 重试 登录页 会员 积分 订单 购物车 优惠券 地址 发票 退款 售后 设为 默认
log in login sign up signin signup out logout register forgot forgotten reset change set setting settings preferences ok okay cancel done save submit continue back next skip close open show hide view edit add new old current delete remove clear copy paste share export import search refresh more all other help support contact us about
home profile general appearance notifications notification sound sounds display privacy security network bluetooth wi fi wifi vpn keyboard mouse trackpad printer printers scanners user users group groups account accounts wallet battery storage software update updates backup date time language region passkey passkeys password passwords code codes remember me keep signed username name email e mail phone number address create an a your the my
or and with to for of don't have no not yes is are required optional invalid incorrect wrong strength weak strong must at least contain include characters character letters letter numbers symbols symbol uppercase lowercase confirm enter type repeat again manager google apple facebook github microsoft terms conditions policy agree i on off enable disable generate suggested autofill deleted recent favourites favorites two factor authentication verification verify send resend get
focus screen wallpaper accessibility siri spotlight touch face id internet sharing energy""".lower().split())
_PW_LISTING = re.compile("以下|下面|下列|这[些几]|各|所有|全部|汇总|清单|大全|一览|合集|密码[本表单]|(?i:(?<![A-Za-z])(?:all|list|following|these|passwords|passcodes)(?![A-Za-z]))")          # 说的是一串密码
_PW_BOOK = re.compile("[本表单]$|清单|汇总|大全|备忘|一览|合集|各|所有|全部|们的|我的|我家|家里|全家|(?i:(?<![A-Za-z])(?:list|all|my|our|passwords|passcodes)(?![A-Za-z]))")          # 「密码本」「我的密码」：没有冒号，也隔着空行往下列
_PW_ABOVE = re.compile(rf"[ \t(\[【]*(?:以上|上面|上述|(?i:(?:all[ ])?(?:the[ ])?above|these[ ]are))[^\n,;。:=!?]{{0,12}}?(?:{_PW_NAME})[ \t)\]】。.]*")          # 清单下面写着「（以上是密码）」
_PW_TWO = re.compile(r"[ \t|]*(?P<l>[^:=|,;\s](?:[^:=|,;\n]{0,19}?[^\s:=|,;])?)(?:[ ]*(?:[:=]|[-=]+>|→|\t+|\||[-–—]+)[ ]*|[ ]+)(?P<v>[^\s|]+)[ \t|]*")
# 清单的标题里，除了密码的名称还可以有的字
_PW_HEADING = frozenset("""的 本 表 单 清单 汇总 大全 合集 列表 备忘 备忘录 记录 一览 笔记 各处 各种 各个 各 所有 全部 常用 重要 一些 几个 我 我们 你 你们 他 他们 她 家 家里 家人 家庭 全家 公司 单位 个人 账号 账户 用户名 网站 软件 和 与 及 以及 新 旧 最新 现在 目前 当前 存 存一下 记 记一下 放这 放这儿 在这 在这儿 如下 下面 以下 是 都 了 有 这些 几 个
么 嘛 吗 呢 啊 呀 哦 吧 哈 嗯 年 月 版 整理 更新 手机 电脑 路由器 wifi 门锁 门禁 备用 保存 用 里 里的 重置 后 a an my our all the list of and for home house family work office various important saved useful account accounts login logins username usernames user users notes note here are is to site sites web old new current master""".split()) - {"重置"}
# 单独写着平常意思多的，同一段里有密码的名称时才算密码的名称：「门禁：」「备用：」「auth = 」
_PW_NEARBY = (r"(?:门禁|门锁|大门|单元门|入户门|保险[柜箱]|备用|另一?个|[新旧老]的|安全问题|密保|提示问题|答案|路由器|网关|光猫"
              r"|(?i:(?<![A-Za-z])(?:wi-?fi|router|gateway|key|auth|door|gate|garage|safe|backup|recovery|answer|spare|alarm|lock|(?:secret|security)[ _]question)(?![A-Za-z])))(?:的?答案|的)?")
_PW_DOOR = re.compile(r"(?:门禁|门锁|大门|单元门|入户门|保险[柜箱])(?!的?(?:型号|牌子|编号))|(?i:(?<![A-Za-z])(?:door|gate|garage|safe)(?![A-Za-z]))")
_PW_CUT = r"\n,;:=、|/(){}\[\]\"'<>。!?"
_PW_NEARBY_IS = re.compile(rf"(?P<l>[^{_PW_CUT}0-9]{{0,12}}?(?P<n>{_PW_NEARBY})(?:[ ]?\([^()\n]{{1,10}}\)|[ ]?[0-9一二三]{{1,2}}|号)?)(?:[ \t]*(?:[:=](?!//)|[-=]+>|→|\||\t)[ \t]*|[ ]?是(?:[ ]?(?=[^\s一-鿿]+[ ]*(?:$|[\n,;。]))|[ ](?=[^\s,;。]+[ ]*(?:$|[\n,;。]))))(?=\S)")
_PW_NEARBY_ROW = re.compile(rf"(?P<l>[^{_PW_CUT}0-9]{{0,12}}?(?P<n>{_PW_NEARBY}))[ ]+(?P<v>(?!(?i:name|ssid|id|user))(?:[^\s,;。:=]|(?<=[!-~])[:=](?=\S))+(?:[ ][!-~]+){{0,2}})[ \t]*$")
_PW_SAYING = re.compile(r"[放贴写存记挂装抄印刻]?在|见|找|问|去|告诉|发给|[是的和或与及跟已被忘改换丢]")          # 名称后面的汉字以这些开头的是一句话，不是值：「路由器：在客厅柜子里」「密码 见备注」
_PW_MARKED = re.compile(r"^[^\n]*?[*_~`]{1,3}[ ]?[:=][ ]?")          # 「**密码**：`X`」：名称外面的 Markdown 记号和冒号跟值一起删了，值自己另记
_PW_TOLD = re.compile("的|生日|纪念日|年月日|号|电话|地址|名字|姓名|拼音|首字母|缩写|[一二两三四五六八0-9]位|一样|相同|知道|自己|当天|那天")          # 说密码是什么的话，不是密码本身
_PW_MODEL = re.compile(r"(?i:TP-?Link|小米|红米|华为|荣耀|中兴|水星|腾达|华硕|H3C|ASUS|Netgear|Linksys|Tenda|Huawei|ZTE|Xiaomi|Aqara|绿米|德施曼|凯迪仕|鹿客|萤石|飞利浦|三星|Philips|Samsung|Yale|耶鲁|得力)[ ]?[A-Z]{1,4}-?[0-9]{1,4}[A-Za-z]{0,3}(?![0-9A-Za-z])")          # 「路由器：TP-Link AX3000」是型号
_PW_DEVICE = re.compile("(?:路由器|门锁|网关|光猫|保险[柜箱]|(?i:router|lock|safe|gateway))[ ]?[:=]?[ ]?")
_PW_SPOKEN = re.compile(rf"(?:{_PW_TALK_ZH.pattern}|还)[^\n]*|[^\n]*(?:周|星期|礼拜)[一二三四五六日天末][^\n]*|[^\n]*[一-鿿](?:的|了|吗|呢)|[^\n]*(?<![A-Za-z])(?i:the|an?|at|in|on|to|of|for|by|is|are|every|when|after|before|from|with|and|or|not)(?![A-Za-z])[^\n]*[ ][^\n]*")          # 单独写着平常意思多的名称后面是一句话：「路由器：还没买」「Gate: closes at dusk」
_PW_VOID = re.compile(rf"(?:{re.escape(SECRET)}|无|没有|没设|未设置|未填|空的?|同上|略|见上|待补|(?i:none|null|nil|n/?a|true|false|yes|no|empty|same)|[\s\-–—_.…•●·*|:=+#/~`\"'])+")          # 不是值：空着的、横线、一排点、已经删掉的
_PW_BULLET = re.compile(r"[ \t>]*(?:(?:[-*•●○▪◦·+–—✓✔☐☑✅]+(?=[ \t一-鿿])[ \t]*|\[[ xX]?\][ \t]*|\(?[0-9]{1,2}[.、)](?![0-9])[ \t]*|[①-⑳][ \t]*)*)")
_PW_HARD = re.compile(r"(?<![ \t])[ \t]*(?:[:=](?!//)|(?<![-=])[-=]+>|→|\t+|\|)[ \t]*")          # 前面肯定是名称的分隔
_PW_SOFT = re.compile(r"(?<![ ])(?:[ ]*(?:[,;、]|[–—]+)[ ]*|[ ]+-[ ]+)")
_PW_RULE = re.compile(r"(?=[^\n]*[-=+])[ \t|:+=-]{3,}")          # 表头下面的横线
_PW_HOWTO = re.compile(r"如何|怎|重置|改|找回|忘|设|输|换|验证|确认|(?i:(?<![A-Za-z])(?:how|reset|chang|forg|enter|set|confirm|verify|creat|updat|hash|check))")
_PW_SECTION = re.compile(r"[ \t]*(?:#{1,6}[ ]|\[[^\[\]\n]+\][ \t]*$)")          # 「## 别的」「[cache]」
_PW_NOT_LIST = frozenset("地址 电话 联系人 联系方式 待办 待办事项 购物清单 采购清单 购物 备注 说明 注意 注意事项 日程 行程 会议 步骤 账单 菜单 目录 todo to-do notes address addresses shopping steps contacts agenda meeting".split())
# 表头里密码旁边的几格。表头只用空格隔开的，每一格都是这些才算表
_PW_COLUMNS = frozenset("""账号 账户 账户名 用户名 用户 登录名 平台 网站 网址 链接 名称 名字 应用 软件 服务 系统 备注 说明 用途 邮箱 手机 手机号 日期 更新时间 时间 类别 类型 分类 序号 编号 项目 地点 位置 哪里 东西 设备 wifi 人 谁 银行 卡号
no id name site website url link user username account login email phone service app application system platform note notes remark remarks comment comments type category item where what device date updated group title folder owner bank""".split())
# 「微信密码：…」下面写着「账号：…」「手机：…」的不是密码
_PW_ABOUT = frozenset("账号 账户 用户 用户名 名称 名字 手机 手机号 日期 时间 user username account login name phone mobile date time".split())
# 一句话里列着的一个：「微信 larch」「邮箱是 moor」「wifi=春江花月」
_PW_LISTED = re.compile(r"[ ]*[\"']?(?P<l>[^:=,;、|\"'()\n]{1,20}?(?=[ ](?i:is|was)[ ])|[^\s:=,;、|\"'()]{1,12}?|[^:=,;、|\"'()\n]{1,20}?(?=[ ]?[:=]))[\"']?(?P<s>[ ]?(?:[:=](?!//)|[-=]+>|→)[ ]?|[ ]?(?:[是为]|叫[做作]?)[ ]?|[ ](?i:is|was)[ ]|[ ]|(?<=[一-鿿])(?=[!-~]))(?=\S)")
_PW_OPENING = re.compile(r"[ ]?(?:(?:一共|总共|现在|分别)?(?P<has>有|是|分|如下|包括|存了)[两俩三四几2-9]?[个串条]?[ ]?,?)?[ ]?(?P<mark>[:=]|[-–—]+(?=[ ])|[–—]+|\()?[ ]*")
_PW_FAR = re.compile(r"[^\n,;。:=!?()\"']{1,12}(?P<mark>:)[ ]*")          # 「这几个密码别忘：微信 larch，邮箱 moor」
_PW_FIRST = re.compile(r"[ ]?(?:[:=是为]|叫[做作]?|[-=]+>|→|(?i:is|was)(?=[ ]))?[ ]?(?P<v>[^\n,;、。]{1,60}?)(?=[ ]and[ ]|[\n,;、。]|$)")
_PW_FROM = re.compile(r"从[ ]?(?P<v>[^\s,;。]{1,20}?)[ ]?[改换变](?:成|为|到|回)了?[ ]?(?P<w>[^\s,;。]{1,20})")          # 「密码从 larch 改成 moor」
_PW_XML = re.compile(r"<(?P<k>[A-Za-z][\w:.-]{0,39})>(?P<v>[^<>\n]{1,200})</(?P=k)>")
_PW_PLIST = re.compile(r"<key>(?P<k>[^<>\n]{1,60})</key>\s{0,40}<string>(?P<v>[^<>\n]{1,200})</string>")
_PW_TAGGED = re.compile(rf"(?<![^\s,;:=/|()])(?P<v>[^\s,;:=/|()]{{1,64}})[ ]?\((?P<t>[^()\n:=\"'`]{{1,20}})\)")          # 「admin / larch（wifi 密码）」；「check(password)」是调用
_PW_ROW = re.compile(rf"(?P<l>[^\n:=,;。!?|]{{0,12}}?(?:{_PW_NAME})[0-9一二三四五]?)(?:(?:[ ]?\([^()\n]{{1,8}}\)[ \t]*|[ \t]+)(?P<v>[一-鿿]{{2,16}})(?=[ \t]*(?:$|→|[-=]+>)|[ \t]+[^\s:=]{{0,8}}(?:{_PW_NAME}))|[ ]/[ ](?P<w>[^\s/,;|]+)[ \t]*$)")          # 「wifi 密码 / larch」
_PW_HOLDER = re.compile(rf"[ ]*+(?P<l>[^{_PW_CUT} ][^{_PW_CUT}]{{0,15}}?)(?:{_PW_NAME})")          # 「微信密码 …」：后面「支付宝 …」说的也是密码
# 键：JSON 里带引号的，配置、环境变量、网址参数里的
_PW_KEY = re.compile(r"(?P<q>[\"'])(?P<k>[^\"'\n:={}\[\]]{1,40})(?P=q)[ \t]*[:=](?!=)[ \t]*|(?<![\w.$/@%-])(?P<u>[A-Za-z_][\w.-]{0,60})(?:(?P<eq>=)(?![=> \t\n])|[ \t]*[:=](?:[ \t]+(?!=)|(?=\n|$)))")
_PW_KEY_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+|[一-鿿]+")
_PW_KEY_SECRET = frozenset("pass passwd password passwords pwd passphrase passcode pin secret secrets token psk otp credential credentials creds 密码 口令 密钥".split())
# 这一段是程序，不是配置：里面有这样的一行。程序里等号后面多半是变量名，只有引号里的、带数字符号的 4 个字以上的才算值（_PwLists._literal）
_PW_CODE = re.compile(r"""^[ \t]*(?:[+-][ \t]*)?(?:(?:(?:async|export|private|public|static|final|override|internal|default)[ ])*(?:(?:def|class|func|fn|function|struct|enum|extension|protocol|interface|impl)[ ][A-Za-z_]\w*[^\n]*[({:]|(?:let|var|const|val)[ ][\w\[{(][^\n]*=)
|(?:if|for|while|with|elif|except)[ ][^\n]*[(=.\[_][^\n]*:[ \t]*$|(?:else|try|finally):[ \t]*$|return[ ][^\n]*(?:\w\(|["'\[=])|raise[ ][A-Z]\w*|(?:from[ ][\w.]+[ ])?import[ ][\w.{*, }]+;?$
|[A-Za-z_][\w.]*[ ]?[+|-]?=[ ]?(?:await[ ]|try[ ]|new[ ])?[A-Za-z_][\w.]*\(|(?:SELECT|INSERT|UPDATE|CREATE|ALTER|DELETE)[ ][^\n]*|[ -~]*(?:[)\]}"']|[ ]=[ ][^\n]*[^\s;]);[ \t]*$)|[\w)\]>][ ]?\{[ \t]*$|\)[ ]?->""", re.M | re.X)
_PW_CALL = re.compile(r"(?:await[ ]|new[ ])?[A-Za-z_$][\w.$]*[(\[{]|[{\[(]")          # 值是一个函数、对象
# 平常的配置项：键的每一个词都在这里面，它的值才留。能装下一段话、一个值的（value、data、text、note）不在里面
_PW_REMARK = frozenset("note notes remark remarks comment comments description desc memo summary message title label 备注 说明 描述 标题 摘要".split())
_PW_FIELDS = frozenset("""port ports host hosts hostname user users username usr login name names first last full nick nickname display id ids uid gid uuid guid url uri urls href path paths dir directory folder file files filename src source sources dst dest destination target
count counts total totals num number size sizes length len width height depth max min maximum minimum limit limits offset page pages per index idx order sort rank level levels priority weight score rate ratio percent
timeout timeouts interval delay duration ttl ms sec secs seconds minute minutes hour hours day days week month year date time datetime timestamp timezone tz created updated modified deleted expires expired expiry expire expiration at on by from to since until start started end ended finished
retention retry retries attempts attempt enabled enable disabled disable active is has can should use using used allow allowed required optional visible hidden readonly read write scope scopes status state stage phase version versions ver v rev revision build release
site sites website region regions zone zones country city language lang locale currency type types kind category categories class classes group groups role roles tag tags email emails mail phone mobile tel log logs logger debug verbose level env environment mode modes profile
param params parameters method methods action actions event events db database databases schema table tables column columns row rows field fields driver dialect engine adapter pool charset encoding collation format mime extension ssl tls https http proxy protocol scheme domain domains dns ip ipv4 ipv6 mac network ssid
server servers service services client clients app apps application module package packages plugin plugins image images icon color colour font style theme background border margin padding align position top bottom left right x y z
for cache queue worker workers thread threads process job jobs task tasks cron schedule memory mem cpu disk storage bucket cluster node nodes replica replicas instance container namespace pod model models device devices os platform arch browser agent vendor product products item items sku price amount quantity qty
placeholder autocomplete autofocus maxlength minlength pattern onclick onchange onsubmit rel charset viewport stylesheet disabled checked selected tabindex algorithm alg iterations rounds cost bits issued issuer audience grant pretty timeoutms
spring datasource jdbc redis mysql postgres postgresql sqlite mongodb mongo rabbitmq kafka elastic elasticsearch nginx docker compose django flask rails smtp imap ftp hikari
用户名 用户 账号 名称 名字 姓名 昵称 网站 网址 地址 端口 主机 邮箱 类型 状态 版本 日期 时间 创建时间 更新时间 语言 地区 平台 应用 大小 数量 路径 编号 序号""".split())


def _pw_made(text: str, words: frozenset[str], numbers: bool = False) -> bool:
    """text 整个由 words 里的词拼成，中间只有空白和标点。numbers：带单位的数量也算（「至少 8 位」）。"""
    low, at = text.lower(), {0}
    for i, c in enumerate(low):
        if i not in at:
            continue
        if _han(c):
            at |= {i + n for n in range(1, 7) if low[i:i + n] in words}
        elif c.isascii() and c.isalpha():
            m = re.compile(r"[a-z]+(?:'[a-z]+)?").match(low, i)
            at |= {m.end()} if m.group() in words else {i + 2} if low[i:i + 2] in words else set()
        elif not c.isalnum():
            at.add(i + 1)
        elif numbers and (m := re.compile(rf"[0-9]{{1,3}}(?:[ ]?[-–~至到][ ]?[0-9]{{1,3}})?[ ]?{_PW_UNIT}").match(text, i)):
            at.add(m.end())
    return len(text) in at and bool(re.search(r"\w", text))


def _pw_screen(row: str) -> bool:
    """整行都是界面上的字（「登录」「忘记密码？」「At least 8 characters」）。"""
    return len(row) <= 60 and _pw_made(row, _PW_SCREEN, True)


def _pw_spoken(v: str) -> bool:
    """「路由器：」「备用：」后面是一句话，不是值。里面写着时间、数量的也是（「大门：晚上 11 点锁」）。"""
    return len(v) <= 60 and bool(_PW_SPOKEN.fullmatch(v) or re.search(r"[一-鿿]|[A-Za-z][ ]", v) and any(_pw_other(v, m.start()) for m in re.finditer(r"(?<![!-~])[0-9]", v)))


def _pw_known(label: str) -> bool:
    """清单里值前面的这几个字认得出是名称：由有密码的东西拼成的、软件名、网址、邮箱，或者自己就写着密码。"""
    label = label.strip(" \t*_「」【】\"'`")
    return 0 < len(label) <= 60 and bool(_pw_made(re.sub(r"(?<![0-9A-Za-z])(?:[0-9]{1,3}(?=[ ]?[号楼层室栋单])|(?:2\.4|5|6)[ ]?[Gg](?![0-9A-Za-z]))", " ", label), _PW_THINGS) or public(label) or public(label.removesuffix("的")) or label in _PW_APPS or _pw_title(label, _PW_THINGS)
                                         or _EMAIL.fullmatch(label) or _HOSTNAME.fullmatch(label) or _SCHEME.match(label) and " " not in label)


def _pw_title(row: str, words: frozenset[str] = _PW_HEADING, names: bool = False) -> bool:
    """row 里写着密码的名称，别的字都是 words 里的。names：别的是一个软件名也算（「豆瓣密码」）。"""
    return len(row) <= 60 and bool(_PW_LABEL.search(row)) and (not re.search(r"\w", rest := re.sub(r"(?i:2fa)|(?<![0-9])20[0-9]{2}(?=[ ]?年)", " ", _PW_LABEL.sub(" ", row))) or _pw_made(rest, words) or names and public(rest.strip()))


def _pw_pair(row: str) -> int:
    """清单里的一条：值从哪里起，前面的是名称。拆不开的整条是值（0）。"""
    hard = _PW_HARD.search(row)
    for m in (hard, _PW_SOFT.search(row)):
        if m and _pw_known(row[:m.start()]):
            return m.end()
    words = [w.end() for w in re.finditer(r"\S+", row)]
    if n := next((n for n in reversed(words[:-1]) if _pw_known(row[:n])), 0):
        return n
    if (m := re.match(r"[一-鿿]+(?=[!-~])|[A-Za-z-]+(?=[一-鿿])", row)) and _pw_known(m.group()):
        return m.end()
    if m := re.match(r"[一-鿿]+(?:[ ][一-鿿]+)?[ ]+(?=[!-~]+$)", row):          # 「我的小号 ab:cd9」
        return m.end()
    label = row[:hard.start()].strip() if hard else ""
    named = len(label) <= 30 and re.fullmatch("[一-鿿]+(?:[ ][一-鿿]+)*|[A-Za-z][A-Za-z' ]*", label) and not _PW_LABEL.search(label) and not _pw_known(row[hard.end():]) and (re.search("[一-鿿]", label) or re.search(r"\s", hard.group()))          # 「ab:cd9」整个是值
    return hard.end() if named else 0


def _pw_cells(text: str, a: int, b: int, sep: re.Pattern[str], first: bool = True, last: bool = True) -> list[tuple[int, int]]:
    """一行 text[a:b] 按 sep 分成一格一格，两头的空白、两头的竖线不算。first、last：表头的头上、末尾有没有竖线，没有的话最后一格空着也是一格。"""
    if sep.pattern == r"\|":
        a, b = a + (re.match(r"[ \t]*\|?", text[a:b]).end() if first else 0), b - (len(re.search(r"(?:\|[ \t]*)?$", text[a:b]).group()) if last else 0)
    cuts = list(sep.finditer(text, a, b))
    return [(x + len(t) - len(t.lstrip()), max(x + len(t) - len(t.lstrip()), x + len(t.rstrip())))
            for x, y in zip([a, *(m.end() for m in cuts)], [*(m.start() for m in cuts), b]) for t in (text[x:y],)]


_PW_HEAD = re.compile(r"(?i:[,|\t][ ]*pass[ ]*(?=[,|\t\n]|$))")          # 表头里的一格「PASS」
_PW_COLUMN = [re.compile(p) for p in (r"\|", r"\t+", r"(?<![ ])[ ]*,[ ]*", r"[ ]{2,}", r"[ ]+")]


class _PwLists:
    """整段文字 text（换成简体的）里列成一串的密码。values：值在哪几处；kept：名称、结构、平常的配置项在哪几处。"""

    def __init__(self, text: str):
        self.text, self.values, self.kept, self.owned = text, [], [], []
        if _PW_LABEL.search(text) or _PW_HEAD.search(text):
            rows, at = [], 0
            for m in [*re.finditer("\n", text), None]:
                rows.append((at, m.start() if m else len(text)))
                at = m.end() if m else at
            self.nested = self._nested()
            i = 0
            while i < len(rows):
                end = next((k for k in range(i, len(rows)) if not text[slice(*rows[k])].strip()), len(rows))
                if end > i and (_PW_LABEL.search(text, rows[i][0], rows[end - 1][1]) or _PW_HEAD.search(text, *rows[i])):
                    end = self._paragraph(rows, i, end)
                i = end + (end == len(rows) or not text[slice(*rows[end])].strip())
        self.values, self.kept = self._joined(self.values), self._joined(self.kept)

    @staticmethod
    def _joined(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
        out: list[tuple[int, int]] = []
        for a, b in sorted(spans):
            if out and a <= out[-1][1]:
                out[-1] = out[-1][0], max(b, out[-1][1])
            elif a < b:
                out.append((a, b))
        return out

    def settle(self, text: str, spans: list[tuple[int, int]], base: int) -> list[tuple[int, int]]:
        """text（在整段里从 base 起的一截）该删的几处：spans 是上面的规则找到的，去掉名称，加上这里的值；挨着的并成一处。"""
        end, cut = base + len(text), []
        for a, b in self._joined(spans):
            left, k = [], max(0, bisect_right(self.kept, a + base, key=lambda x: x[0]) - 1)
            while k < len(self.kept) and self.kept[k][0] < b + base:
                x, y = self.kept[k][0] - base, self.kept[k][1] - base
                if y > a:
                    left.append((a, x))
                    a = y
                k += 1
            for x, y in (*left, (a, b)):          # 名称旁边剩下的标点不是值
                t = text[x:y]
                if not left or re.search(r"\w", t):
                    cut.append((x + len(t) - len(t.lstrip(" \t\n=:,;&|\"'" if left else None)), x + len(t.rstrip(None if (x, y) == (a, b) else " \t\n,;&|\"'"))))
        out: list[tuple[int, int]] = []
        mine = self.values[max(0, bisect_right(self.values, base, key=lambda x: x[0]) - 1):bisect_left(self.values, (end, 0))]
        for a, b in sorted(cut + [(max(a, base) - base, min(b, end) - base) for a, b in mine if b > base]):
            if out and (a <= out[-1][1] or re.fullmatch(r"[ ]*[-–—·/.、|&+,]?[ ]*", text[out[-1][1]:a])):
                out[-1] = out[-1][0], max(b, out[-1][1])
            elif a < b:
                out.append((a, b))
        return out

    def _put(self, a: int, b: int) -> None:
        """text[a:b] 是一个值，两头的空白、引号不算。"""
        v = self.text[a:b]
        a, b = a + len(v) - len(v.lstrip()), a + len(v.rstrip())
        if b - a > 2 and self.text[a] in "\"'" and self.text[b - 1] == self.text[a]:
            a, b = a + 1, b - 1
        if a < b and not _PW_VOID.fullmatch(self.text, a, b):
            self.values.append((a, b))

    def _keep(self, a: int, b: int) -> None:
        """text[a:b] 是名称、平常的项：留着。里面又写着密码、后面还有别的字的不算（备注那一格写着「旧密码 …」）。"""
        if not _PW_LABEL.search(self.text, a, b) or _pw_title(self.text[a:b], _PW_THINGS | _PW_HEADING | _PW_COLUMNS):
            self.kept.append((a, b))

    def _paragraph(self, rows: list[tuple[int, int]], i: int, end: int) -> int:
        """一段（rows[i:end]，中间没有空行，写着密码的名称）。看到第几行为止：标题下面隔着空行接着列的也算进来。"""
        a, last = rows[i][0], rows[end - 1][1]
        holder, near, self.code = "", True, bool(_PW_CODE.search(self.text, a, last))
        above = next((n for n in range(i + 1, end) if rows[n][1] - rows[n][0] <= 30 and _PW_ABOVE.fullmatch(self.text, *rows[n]) and not _PW_HOWTO.search(self.text, *rows[n])), 0)
        while i < end:
            x, y = rows[i]
            k = bisect_right(self.nested, x, key=lambda s: s[0]) - 1
            if k >= 0 and self.nested[k][0] < x < self.nested[k][1]:
                i += 1
            elif n := self._table(rows, i, end) or self._block(rows, i, end):
                i += n
            elif i < above:          # 下面写着「（以上是密码）」
                self._item(rows, i)
                i += 1
            else:
                mine = self._row(x, y, holder, near)
                holder, near = mine or holder, bool(mine)
                self._nearby(x, y)
                i += 1
        self._config(a, last)
        return max(i, end)

    def _nested(self) -> list[tuple[int, int]]:
        """键是密码的名称、值是一个对象或数组的（「"passwords": {…}」）：到配对的括号为止，里面的键和括号留着，值都删。"""
        text, out, at, unclosed = self.text, [], 0, False
        opening = re.compile(r"(?:[^\W\d]|[ -]){0,20}[\"']?[ \t]*[:=]\s*(?=[{\[])")
        token = re.compile(rf"{re.escape(SECRET)}|[{{\[]|[}}\]]|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|[,:=\s]+|[^\s,:={{}}\[\]\"']+|[\"']")
        for m in _PW_LABEL.finditer(text):
            if m.start() < at or not (o := opening.match(text, m.end())):
                continue
            i, depth, blank = o.end(), 0, None
            self.kept.append((m.start(), i))
            while t := token.match(text, i):
                s, i = t.group(), t.end()
                key = bool(re.compile(r"\s*[:=]").match(text, i))
                if s in "{[":
                    depth += 1
                elif s in "}]":
                    depth -= 1
                if s[0] in "\"'" and len(s) > 1 and (not key or _pw_odd(s[1:-1]) and not _pw_known(s[1:-1])):
                    self.kept += [(i - len(s), i - len(s) + 1), (i - 1, i)]
                    self._put(i - len(s) + 1, i - 1)
                elif key or s == SECRET or not re.search(r"\w", s) and s[0] in "{}[],:=\"' \t\n":
                    self.kept.append((i - len(s), i))
                else:
                    self._put(i - len(s), i)
                if not depth:
                    break
                if s.count("\n") > 1 and not blank:
                    blank = i, len(self.kept), len(self.values)
                    if unclosed:
                        break
            if depth:          # 没有配对的括号：到空行为止
                unclosed = True
                if blank:
                    i = blank[0]
                    del self.kept[blank[1]:], self.values[blank[2]:]
            out.append((m.start(), i))
            at = i
        return out

    def _literal(self, a: int, b: int) -> bool:
        """程序里的 text[a:b] 是写死的值，不是变量名、式子。"""
        return self.text[a - 1:a] in tuple("\"'`") or b - a >= 4 and bool(re.fullmatch(r"[0-9]+|(?=[^\s()\[\]{}]*[0-9@#$%^&!])[^\s()\[\]{}.\"'`]+", self.text[a:b]))

    def _table(self, rows: list[tuple[int, int]], i: int, end: int) -> int:
        """rows[i] 是表头、有一格是密码的名称：下面每一行同一列那一格是值；认不出是什么的一列里单独一串带数字、符号的也是；格数对不上的整行是值。用了几行，不是表头 0。
        看不出是表头还是一行一条的（「微信密码,larch」下面「门禁,moor」）：写着名称的那一列（在头一列的，它右边），认不出的每一格都是值。"""
        text = self.text
        if i + 1 >= end or not (_PW_LABEL.search(text, *rows[i]) or _PW_HEAD.search(text, *rows[i])) or rows[i][1] - rows[i][0] > 300:
            return 0
        edges = [bool(re.compile(p).search(text[slice(*rows[i])].strip())) for p in (r"^\|", r"\|$")]
        for sep in _PW_COLUMN:
            heads = _pw_cells(text, *rows[i], sep, *edges)
            words = [text[x:y].strip("*_ ") for x, y in heads]
            cols = {k for k, w in enumerate(words) if _pw_title(w, _PW_THINGS | _PW_HEADING, True) or w.lower() == "pass"}
            if len(heads) < 2 or not cols or min(cols) and any(_pw_odd(w) for k, w in enumerate(words) if k not in cols):
                continue
            ruled = bool(_PW_RULE.fullmatch(text, *rows[i + 1]))
            known = all(k in cols or _pw_made(w, _PW_COLUMNS) for k, w in enumerate(words))
            first = i + 1 + ruled
            if not known and len(heads) > 2 and min(cols) and not self.code and sep in _PW_COLUMN[:3]:          # 「标签|归谁|密码|怎么回事」：有一格就是「密码」，下面两行格数都一样，那一格又不是名称
                below = [_pw_cells(text, *r, sep, *edges) for r in rows[first:min(end, first + 2)]]
                known = any(_PW_LABEL.fullmatch(words[k]) for k in cols) and all(len(c) == len(heads) and not any(_PW_LABEL.search(text, *c[k]) for k in cols) for c in below)
            if first >= end or not known and " " in sep.pattern and not ruled and "," not in sep.pattern:
                continue
            if not ruled and (len(_pw_cells(text, *rows[first], sep, *edges)) != len(heads) or _pw_screen(text[slice(*rows[first])])):
                continue
            cols |= {k for k, w in enumerate(words) if re.fullmatch(_PW_NEARBY, w)}
            sure, odd = ruled or known, {k for k, w in enumerate(words) if not _pw_made(w, _PW_COLUMNS)}
            if not sure and self.code or not sure and not (re.search(rf"(?:{_PW_NAME})$", words[min(cols)]) and all(_PW_LABEL.search(w) or not re.search("[一-鿿]", w) or not (_PW_SAYING.match(w) or _PW_TALK_ZH.match(w) or _pw_screen(w)) for w in words)):          # 「密码登录 | 已上线」
                continue
            at = min(cols)
            if sure or at:
                self._keep(*rows[i])
            for x, y in rows[i + (sure or at > 0):end]:
                cells = _pw_cells(text, x, y, sep, *edges)
                if _PW_RULE.fullmatch(text, x, y) or len(cells) != len(heads) and _pw_screen(text[x:y]):
                    self.kept.append((x, y))
                    continue
                if len(cells) != len(heads):
                    self._put(x, y)
                    continue
                for k, (p, q) in enumerate(cells):
                    if (k in cols or k in odd and self._alone((p, q))) if sure else (k > at or k == at > 0) and not _pw_known(text[p:q]) or _pw_odd(text[p:q]):
                        self._put(p, q)
                    else:
                        self._keep(p, q)
                        self._nearby(p, q)
            return end - i
        return 0

    def _block(self, rows: list[tuple[int, int]], i: int, end: int) -> int:
        """rows[i] 是一份清单的标题：下面到空行、下一个标题为止，一行一条。用了几行，不是标题 0。标题带 #、冒号的，中间可以隔着空行。"""
        text, (a, b) = self.text, rows[i]
        row = text[a:b].strip()
        body, colon, head = _PW_BULLET.sub("", row, count=1).rstrip(":*_ 】]」"), bool(re.search(r":[*_ ]*$", row)), row.startswith("#")
        if not body or len(row) > 60 or re.search(r"[={}\[]", row.strip("[]")) or not (m := next(reversed(list(_PW_LABEL.finditer(body))), None)):
            return 0
        plain = re.sub(r"[ ]?\([^()\n]*\)$", "", body)          # 「Passwords (updated Nov)」：括号里的不留
        loose = not _pw_title(body) and not _pw_title(plain) and not ((colon or head) and m.end() == len(body) and not _PW_HOWTO.search(body) and not re.search(r"[,;。!?0-9]", re.sub("(?i:2fa)", "", body)) and not any(map(_pw_odd, _PW_LABEL.sub(" ", body).split())))
        alone = i + 1 >= end and len(body) <= 20 and _PW_BOOK.search(plain) and not _PW_HOWTO.search(body) and not re.search(r"[,;。!?=]", body)          # 「孩子们的密码」单独一行，下面隔着空行
        if loose and not alone and not self._under(rows, i, end, body, colon):
            return 0
        n = i + 1
        while n < len(rows) and not text[slice(*rows[n])].strip():
            n += 1
        if n > i + 1 and not (colon or head):          # 「密码本」下面空一行再列
            if n >= len(rows) or not _PW_BOOK.search(plain) or not self._entry(rows, n):
                return 0
            colon = True
        level = len(re.match("#*", row).group())
        if n >= len(rows) or n >= end and not self._entry(rows, n, level):
            return 0
        below = text[slice(*rows[n])]
        if not (colon or head) and (_pw_screen(below) and not (n + 1 < end and (self._alone(rows[n + 1]) or self._listed(rows[n + 1]) == 2)) or i and _pw_screen(text[slice(*rows[i - 1])]) and not self._entry(rows, n)):
            return 0
        if re.fullmatch(r"[a-z_.-]+", body) and (key := _PW_KEY.match(below)) and self._field(key):          # YAML 里空着的「password:」，下面是别的配置项
            return 0
        yaml = bool(re.fullmatch(r"[A-Za-z0-9_.-]+:", row))          # 「passwords:」下面缩进着的，退回来就完了
        deep = [len(re.match(r"[ \t]*", text[slice(*r)]).group()) for r in (rows[i], rows[n])]
        if loose:
            self._row(a, b)
            self._nearby(a, b)
        else:
            self.kept.append((a, b if _pw_title(body) or plain == body else a + text[a:b].rindex("(")))
        while n < len(rows):
            x, y = rows[n]
            line = text[x:y].strip()
            if not line:
                if not (colon or head) or n + 1 >= len(rows) or not self._entry(rows, n + 1, level):
                    break
            elif level and re.match(r"#{%d,6}[ ]" % (level + 1), line):
                self.kept.append((x, y))
            elif _PW_SECTION.match(text, x, y) or yaml and deep[1] > deep[0] >= len(re.match(r"[ \t]*", text[x:y]).group()) and re.match(r"[\"']?[A-Za-z0-9_.-]+[\"']?:", line) or line.endswith(":") and _pw_made(line, _PW_NOT_LIST) or n > i + 1 and _pw_title(line.rstrip(":")) and line.endswith(":"):
                break
            else:
                self._item(rows, n)
            n += 1
        return n - i

    def _item(self, rows: list[tuple[int, int]], n: int) -> None:
        """清单里的一行 rows[n]：行首的记号、名称留着，别的是值；横线、界面上的字留着。"""
        text, (x, y) = self.text, rows[n]
        line = text[x:y].strip()
        if _PW_RULE.fullmatch(text, x, y) or _pw_screen(line) and not _pw_known(line):
            self.kept.append((x, y))
            return
        p, q = _PW_BULLET.match(text, x, y).end(), x + len(text[x:y].rstrip(" \t|"))
        p = min(q, p + len(re.match(r"\|?[ \t]*", text[p:q]).group()))
        title = re.fullmatch("[一-鿿]+:?", text[p:q]) and _pw_known(text[p:q].rstrip(":")) and self._group(rows, n)
        v = q - p if title or self._name_alone(rows, n, p, q) else _pw_pair(text[p:q])
        self.kept.append((x, p + v))
        self._put(p + v, q)

    def _listed(self, r: tuple[int, int]) -> int:
        """这一行是不是「名称 值」两截：1 像，2 肯定像（值带数字、符号，或者名称认得出、值是字母）。"""
        text, (a, b) = self.text, r
        m = _PW_TWO.fullmatch(text, _PW_BULLET.match(text, a, b).end(), b)
        if not m or not ((known := _pw_known(m["l"])) or re.fullmatch("[一-鿿]{1,8}", m["l"])) or m["v"][-1] == ":" or _pw_other(text, m.start("v")) or _pw_screen(m["v"]):
            return 0
        return 2 if _pw_odd(m["v"]) or known and m["v"].isascii() else int(m["v"].isascii() or self._value(*m.span("v")))

    def _under(self, rows: list[tuple[int, int]], i: int, end: int, body: str, colon: bool) -> bool:
        """rows[i] 写着密码，别的字认不出（「各平台密码汇总」「以下密码仅限家人」）：下面几行都是「名称 值」的，是标题。"""
        sure = bool(_PW_LISTING.search(body) or re.search(rf"(?:{_PW_NAME})\([^()]*\)$", body.replace(" (", "(")))
        if len(body) > 30 or self.code or _PW_HOWTO.search(re.sub("[别勿]忘", "", body)) or re.search(r"[:;。!?=]", body) or "," in body and not colon or not sure and re.search("[在贴问找见是没了有]", body):
            return False
        marks = [self._listed(r) for r in rows[i + 1:min(end, i + 4)]]
        return bool(marks) and (bool(marks[0]) if sure else all(marks) and 2 in marks)

    def _name_alone(self, rows: list[tuple[int, int]], n: int, p: int, q: int) -> bool:
        """清单里的这一行 text[p:q] 只有一个名称，值在下一行（「豆瓣」下面一行「4821」）。下一行也是「名称：值」、没有下一行的，它自己是值（「密码：」下面「admin」）。"""
        below = self.text[slice(*rows[n + 1])].strip() if n + 1 < len(rows) else ""
        return _pw_known(self.text[p:q]) and bool(below) and not _PW_HARD.search(below) and not _pw_pair(below) and not _PW_SECTION.match(below)

    def _alone(self, r: tuple[int, int]) -> bool:
        """这一行单独是一个值：一串带数字、符号的，说不清是别的东西。"""
        v = self.text[slice(*r)].strip()
        return bool(v) and not re.search(r"\s", v) and _pw_odd(v) and not _pw_other(v, 0)

    @staticmethod
    def _field(m: re.Match[str]) -> bool:
        """这个键（_PW_KEY）是平常的配置项：每一个词都在 _PW_FIELDS 里。"""
        return _PwLists._plain(m["k"] or m["u"])

    @staticmethod
    def _plain(k: str) -> bool:
        return all(w.lower() in _PW_FIELDS or w.isdigit() for w in _PW_KEY_WORD.findall(k))

    @staticmethod
    def _remark(k: str, v: str) -> bool:
        """键是备注、说明的，值是平常的一句话（「"note": "call before noon"」）：几个词或者六个字以上的汉字，没有带数字、符号的一串、没有冒号等号，也没提密码、备用的。"""
        return (bool(_PW_REMARK & {w.lower() for w in _PW_KEY_WORD.findall(k)}) and (" " in v.strip() or bool(re.search("[一-鿿]{6}", v)))
                and not any(map(_pw_odd, re.split(r"[\s,;。、!?()]+", v))) and not _PW_LABEL.search(v) and not re.search(rf"[:=]|{_PW_NEARBY}", v))

    def _group(self, rows: list[tuple[int, int]], n: int) -> bool:
        """清单里的一行小标题（「家里」「公司」）：认得出是名称，下一行像一条；名称认不出的，下一行要肯定是一条。"""
        row = self.text[slice(*rows[n])].strip().rstrip(":")
        if n + 1 >= len(rows) or not (known := _pw_known(row)) and not re.fullmatch("[一-鿿]{1,8}", row) or _pw_made(row, _PW_NOT_LIST) or _pw_screen(row) and not known:
            return False
        a, b = rows[n + 1]
        return self._listed((a, b)) == 2 or known and (self._listed((a, b)) == 1 or self._alone((a, b)) or _pw_pair(self.text[_PW_BULLET.match(self.text, a, b).end():b].rstrip()) > 0)

    def _entry(self, rows: list[tuple[int, int]], n: int, level: int = 0) -> bool:
        """这一行像清单里的一条：带着 -、1. 的，「名称：值」「名称 值」，单独一个值；level：清单的标题有几个 #，更小的标题也算。"""
        text, (a, b) = self.text, rows[n]
        if level and re.match(r"#{%d,6}[ ]" % (level + 1), text[a:b]):
            return True
        p = _PW_BULLET.match(text, a, b).end()
        m = _PW_HARD.search(text, p, b)
        return bool(text[p:b].strip()) and not _PW_SECTION.match(text, a, b) and (bool(text[a:p].strip()) or bool(m and _pw_known(text[p:m.start()])) or _pw_pair(text[p:b].rstrip()) > 0 or self._alone(rows[n]) or self._group(rows, n))

    def _row(self, a: int, b: int, holder: str = "", near: bool = True) -> str:
        """一行里写着密码的名称的：后面列着几个（「密码：微信 …，邮箱 …」「微信密码 …，支付宝 …」）；整行就是「名称 空格 值」的，值是汉字也算；「larch（密码）」。
        holder：同一段前面有一行是「微信密码：…」的，这一行「支付宝：…」说的也是密码；near：就在上一行，隔着别的行的只算带字母、数字、符号的值。返回这一行的。"""
        text = self.text
        names, here = list(_PW_LABEL.finditer(text, a, b)), ""
        for m, stop in zip(names, [*(x.start() for x in names[1:]), b]):
            o, far = _PW_OPENING.match(text, m.end(), stop), None
            if not o["mark"] and (far := _PW_FAR.match(text, m.end(), stop)):
                o = far
            stop = next((k for k in range(o.end(), stop) if text[k] == "。" or o["mark"] == "(" and text[k] == ")"), stop)
            cuts = list(re.compile(r"[,;、|&][ ]*|[ ]/[ ]|(?<![ ])[ ]+(?=[^\s:=,;、/|&]{1,12}[:=](?!//))").finditer(text, o.end(), stop))
            pieces = zip(["", *(c.group().strip() for c in cuts)], [o.end(), *(c.end() for c in cuts)], [*(c.start() for c in cuts), stop])
            parts: list[tuple[int, int, str]] = []
            for sep, x, y in pieces:
                if not sep and parts and not re.search("[:=]", text[slice(*parts[-1][:2])]):          # 「豆瓣 ab:cd9」是一个
                    parts[-1] = parts[-1][0], y, parts[-1][2]
                elif text[x:y].strip():
                    parts.append((x, y, sep))
            first = _PW_LISTED.match(text, *parts[0][:2]) if parts else None
            begun = bool(o["mark"] or not far and o["has"])
            tags = [re.compile(r"[ ]?([^()\n]{1,40}?)[ ]?\([^()\n]{1,20}\)[ ]?").fullmatch(text, x, y) for x, y, _ in parts] if o["mark"] and not far else []
            if len(tags) > 1 and all(tags):          # 「密码：larch（微信），moor（邮箱）」
                for t in tags:
                    self._put(*t.span(1))
                continue
            if not (first and self._value(first.end(), parts[0][1]) and (_pw_known(first["l"]) or begun and re.fullmatch("[一-鿿]+", first["l"]))):
                if o["mark"] and not far and len(parts) > 1:          # 「密码：maple77 / oak / 山高水长」
                    for x, y, sep in parts:
                        if (sep in tuple("、/|&") or x == o.end()) and self._value(x, y) and not _pw_known(text[x:y]) and not _PW_KEY.match(text, x, y):
                            self._put(x, y)
                continue
            here = first["l"] if o["mark"] else here
            if len(parts) < 2 or not begun and (not first["s"].strip() or not all((p := _PW_LISTED.match(text, x, y)) and self._value(p.end(), y) for x, y, _ in parts)):
                continue
            for x, y, _ in parts:
                p = _PW_LISTED.match(text, x, y)
                if p and _pw_known(p["l"]):
                    self._keep(*p.span("l"))
                    self._put(p.end(), y)
                elif p or not _pw_known(text[x:y]):
                    self._put(x, y)
        for m in filter(None, (_PW_FROM.match(text, x.end(), b) for x in names)):
            for v in ("v", "w"):
                if self._value(*m.span(v)):
                    self._put(*m.span(v))
        for m in _PW_TAGGED.finditer(text, a, b):
            if _pw_title(m["t"], _PW_THINGS | _PW_HEADING) and not re.fullmatch(r"[A-Za-z_.]+\([A-Za-z_ ]+\)", m.group()) and self._value(*m.span("v")) and not _pw_known(m["v"]):
                self._put(*m.span("v"))
        at = _PW_BULLET.match(text, a, b).end()
        end = at
        while m := _PW_ROW.match(text, end, b):          # 「微信密码 春江花月 邮箱密码 山高水长」
            end = m.end()
            if not (_pw_screen(v := m["v"] or m["w"]) or _PW_TALK_ZH.match(v) or _PW_SAYING.match(v) or _PW_KIND_ZH.fullmatch(v) or _PW_DOES.search(m["l"])
                    or m["w"] and (_pw_known(v) or _pw_other(text, m.start("w")) or _PW_LABEL.search(v) or v.lower() in _PW_KEY_SECRET)):
                self._put(*m.span("v" if m["v"] else "w"))
        mine = _PW_HOLDER.match(text, at, b)
        said = bool(here) or not mine or any(self._value(*v.span("v")) or v["v"].startswith(SECRET) or _pw_odd(v["v"]) for v in [_PW_FIRST.match(text, mine.end(), b)] if v)          # 「微信密码换了」没有值：下一行的「支付宝：…」不算
        his = bool(mine and re.fullmatch("[^ ]{1,8}的", mine["l"]) and not _pw_known(mine["l"]))          # 「小满的密码是 …，飞书的是 …」：名称认不出，后面的要写着「是」、冒号
        mine = mine["l"] if mine and (his or _pw_known(mine["l"])) else here
        if mine or holder:
            first, *rest = self._clauses(at, b) if mine else [(at, at), *self._clauses(at, b)]
            for x, y in [*rest, *((m.end(), y) for x, y in ([first] if mine and said else []) + rest for m in re.compile("[ ]and[ ]").finditer(text, x, y))]:          # 「…, and the alarm is moor」
                p = _PW_LISTED.match(text, x, y)
                if p and _pw_known(p["l"]) and not _pw_made(p["l"], _PW_ABOUT) and (not his or p["s"].strip()) and (mine or near or re.search("[!-~]", text[p.end():y])) and self._value(p.end(), y):
                    self._put(p.end(), y)
                    mine = mine or holder
                    if (m := _PW_ROW.fullmatch(text, *first)) and m["v"]:
                        self._put(*m.span("v"))
        return mine if said else ""

    def _value(self, a: int, b: int) -> bool:
        """认得出的名称后面的 text[a:b] 像不像一个值：几个字的汉字、几串字母符号，不是一句话、说得清是别的东西的。"""
        v = self.text[a:b].strip()
        return bool(re.fullmatch(r"[一-鿿]{2,8}[!-~]*|[!-~]+(?:[ ][!-~]+){0,5}[一-鿿]{0,2}", v)) and v not in _PW_APPS and not (
            _PW_MODEL.fullmatch(v) or _pw_other(self.text, self.text.index(v, a)) or " " in v and _pw_spoken(v) or _PW_SAYING.match(v) or _PW_TALK_ZH.match(v) or _PW_KIND_ZH.match(v) or _pw_screen(v) or _PW_LABEL.search(v))

    def _clauses(self, a: int, b: int) -> list[tuple[int, int]]:
        """一行按逗号、分号、顿号、句号分开。"""
        text = self.text
        cuts = [k for k in range(a, b) if text[k] in "。、" or text[k] in ",;" and _pw_edge(text, k)]
        return list(zip([a, *(k + 1 for k in cuts)], [*cuts, b]))

    def _nearby(self, a: int, b: int) -> None:
        """同一段里有密码的名称时才算的名称（_PW_NEARBY）后面的值。「wifi：…」紧跟着的一项是「密码」的，写的是网络的名字。"""
        text, at = self.text, re.compile(rf"(?:[ \t]*\|)?{_PW_BULLET.pattern}").match(self.text, a, b).end()
        if not self.code and (m := _PW_NEARBY_ROW.match(text, at, b)) and not _PW_LABEL.search(m["l"]) and not _PW_LABEL.search(m["v"]) and not _pw_screen(text[at:b]) and not _PW_SAYING.match(m["v"]) and not _pw_spoken(m["v"]) and m["v"] not in _PW_APPS \
                and (" " not in m["v"] and re.search("[一-鿿]", m["l"] + m["v"]) or any(_pw_odd(w) and not _pw_other(w, 0) for w in m["v"].split())):
            self._keep(*m.span("n"))
            self._put(*m.span("v"))
            return
        begun = b
        for x, y in self._clauses(at, b):
            x += len(text[x:y]) - len(text[x:y].lstrip())
            m = _PW_NEARBY_IS.match(text, x, y)
            if not m and (m := _PW_NEARBY_ROW.match(text, x, y)) and (" " in m["v"] or not _pw_odd(m["v"]) or _pw_other(text, m.start("v"))):
                m = None
            if not m and not self.code and (door := _PW_DOOR.search(text, x, y)):          # 「大门按 4821」
                self._strings(door.end(), y)
            if m and (d := _PW_DEVICE.match(text, m.start("n"))) and _PW_MODEL.match(text, d.end()):
                self._strings(begun, x)
                begun = b
            elif m and not _PW_LABEL.search(m["l"]):
                self._strings(begun, x)
                net = re.search(r"(?i:wi-?fi)$", m["l"].strip()) and re.compile(r"[ \t\n,;、|]*(?i:密码|password|pass|pw|key)(?![A-Za-z])").match(text, y)
                i = m.start("v") if "v" in m.groupdict() else m.end()
                v, begun = text[i:y].strip(" \t|"), b if net or self.code else i
                if not net and not (len(v) > 12 and re.search("[一-鿿]", v)) and not (self.code and not self._literal(i, i + len(v))) and not (_PW_SAYING.match(v) or _pw_spoken(v) or _PW_LABEL.search(v) or _pw_screen(v)):
                    self._keep(*m.span("n"))
                    self._put(i, i + len(text[i:y].rstrip(" \t|")))
        self._strings(begun, b)

    def _strings(self, a: int, b: int) -> None:
        """text[a:b] 是「门禁：」这样的名称后面的一句话：里面带数字、符号、4 个字以上、说不清是别的东西的每一串是值（「门禁：先按星号再按 4821」）。"""
        if b - a >= 4:
            self.owned = self.owned or [(0, 0), *sorted(_pw_owned(self.text))]
            self.values += _pw_strings(self.text, a, b, 4, self.owned[bisect_left(self.owned, (a, 0)):bisect_left(self.owned, (b, 0))])

    def _config(self, a: int, b: int) -> None:
        """JSON、配置、环境变量、网址参数：平常的键（_PW_FIELDS）和它的值留着。有一项的键、一项的值是密码的名称的，别的项的键认不出就删它的值；
        一行话里先说了密码、后面接着写的项也一样（「密码换过了，"backup": "…"」）。值是 true、false、null 的留。"""
        text = self.text
        for m in _PW_PLIST.finditer(text, a, b):
            if _PW_LABEL.search(m["k"] + "=") or _PW_KEY_SECRET & {w.lower() for w in _PW_KEY_WORD.findall(m["k"])}:
                self.kept += [(m.start(), m.start("v")), (m.end("v"), m.end())]
                self._put(*m.span("v"))
        for m in _PW_XML.finditer(text, a, b):
            if _PW_LABEL.search(m["k"] + "=") or _PW_KEY_SECRET & {w.lower() for w in _PW_KEY_WORD.findall(m["k"])} or m["k"] != "key" and re.fullmatch(_PW_NEARBY, m["k"]):
                self.kept += [(m.start(), m.start("v")), (m.end("v"), m.end())]
                self._put(*m.span("v"))
            elif self._plain(m["k"]):
                self._keep(*m.span())
        keys = [(m, m["k"] or m["u"], [w.lower() for w in _PW_KEY_WORD.findall(m["k"] or m["u"])]) for m in _PW_KEY.finditer(text, a, b)]
        if not keys:
            return
        items, line, seen, last, before = [], a, a, None, a          # （键，它的值，是不是密码，在不在一行、一项的开头，这一行从哪里起，是不是接在密码的键后面当值的）
        for (m, k, words), n in zip(keys, [*(m.start() for m, _, _ in keys[1:]), b]):
            if items and m.start() < items[-1][1][1]:          # 在上一项引号里的（「"hint": "old: oak elm"」）
                continue
            line, seen = max(line, text.rfind("\n", seen, m.start()) + 1), m.start()
            opens = not re.search(r"[^\s\-*{\[(\"',;]", re.sub(r"\b(?:export|set|let|const|var)[ ]", "", text[max(line, m.start() - 80):m.start()]))
            joins = opens or text[max(line, m.start() - 4):m.start()].rstrip()[-1:] in tuple(",;{(") or line <= before and not text[before:m.start()].strip()
            i, end = m.end(), min(x for x in (n, text.find("\n", m.end(), n)) if x >= 0)
            secret = bool(_PW_LABEL.search(k) or _PW_KEY_SECRET & set(words))
            if text[i:i + 1] in ('"', "'"):
                quoted = re.compile(rf"(?:\\.|[^\\\n{text[i]}])*")
                whole = quoted.match(text, i + 1, b).end()
                v = (i + 1, whole if not secret and not self._field(m) and text[whole:whole + 1] == text[i] else min(whole, end))
            else:
                bare = re.match(r"[^\s&]*" if m["k"] or m["eq"] or not opens else r"(?:(?![ \t]+[#;]|[,;](?:\s|$))[^\n])*", text[i:end]).group().rstrip(",; \t")
                v = (i, i + len(bare) if len(bare) < 2 else _pw_trim(text, i, i + len(bare)))
            items.append((m, v, secret, joins, line, last is not None and last == m.start()))
            last, before = m.end() if secret else None, v[1] + (text[v[1]:v[1] + 1] in ('"', "'"))
        spans = self._joined([(m.start(), v[1]) for m, v, *_ in items])
        free = [m.start() for m in _PW_LABEL.finditer(text, a, b) if not (k := bisect_right(spans, m.start(), key=lambda x: x[0])) or spans[k - 1][1] <= m.start()]
        sure = any(secret for _, _, secret, *_ in items) or any(_pw_title(text[slice(*v)].strip(), _PW_THINGS) for _, v, *_ in items)
        for n, (m, v, secret, joins, line, value) in enumerate(items):
            k = m["k"] or m["u"]
            if secret or value or _PW_CALL.match(text, m.end(), b) and text[m.end()] not in "\"'":
                if secret and text[v[0] - 1] not in "\"'" and text[slice(*v)] in ("true", "false", "null", "True", "False", "None"):
                    self.kept.append(v)
                if secret and not value and not re.search("[0-9]", k):
                    self.kept.append(m.span("k" if m["k"] else "u"))
                continue
            plain = self._field(m) or self._remark(k, text[slice(*v)])
            if self.code and not plain and not self._literal(*v) or _SCHEME.match(text, v[0]) or _EMAIL.fullmatch(text, *v):
                continue
            loose = m["u"] and not m["eq"] and not re.search(r"[_.]|[a-z][A-Z]", k)          # 「landlord: wang」：可能只是一句话
            said = bool(bisect_right(free, m.start()) - bisect_right(free, line - 1))
            if re.fullmatch(r"(?i:wi-?fi|wlan)", k) and items[n + 1:] and re.fullmatch(r"(?i:password|passwd|pass|pwd?|key|psk|密码)", items[n + 1][0]["k"] or items[n + 1][0]["u"]) and not (n and items[n - 1][2]):
                plain = True          # 「wifi: …, password: …」：前一项写的是网络的名字
            if plain and not (loose and not joins and not sure):
                self._keep(m.start(), v[1])
            elif not plain and (sure and (not loose or joins and not (k[0].isupper() and not k.isupper()))
                                or said and (not loose or re.fullmatch(r"[!-~]+", text[slice(*v)]) and not _pw_other(text, v[0]))):
                if _pw_known(k) or not re.search("[0-9]", k) and (sure or m["k"]):          # 「密码换过了，oak=77」的 oak 说不清是名称
                    self._keep(*m.span("k" if m["k"] else "u"))
                self._put(*v)


_HAN_TLD = "中国|公司|网络|网址|中文网|在线|集团"
# 网址主机后面那一段：紧跟在 / = ? & 这些后面的汉字也算（「github.com/陈小鱼/日记」），别处的汉字是下一句话
_URL_REST = r"[/?#](?:[!-~]|(?<=[/=?&_#+-])[一-鿿]+)*"
_HOST = r"(?:\[[0-9A-Fa-f:.]+\]|(?:[A-Za-z0-9_一-鿿-]+\.)+(?:[A-Za-z][A-Za-z0-9-]{1,23}|" + _HAN_TLD + r")(?![A-Za-z0-9-])|[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*)"
# 「用户:密码@主机」：密码里有 # ? / 的（没有按规矩转写），冒号后面到最后一个 @ 都是密码；冒号后面是端口号的（「nas:8080/a@b」）不是
_SCHEME_URL = re.compile(r"(?<![A-Za-z0-9@.])(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)(?:(?P<user>[^\s/?#@<>\"':]*"
                         r"(?::(?![0-9]{1,5}(?:/|[,;.)\]}>\"'`]*(?![!-~])))(?:[^\s/?#@<>\"']*(?=@" + _HOST + r"(?::[0-9]{1,5})?(?:[/?#,;.)\]}>\"'`]|(?![!-~])))|[^\s<>\"']{0,200}(?=@)))?)@)?"
                         r"(?P<host>" + _HOST + r")"
                         r"(?P<port>:[0-9]{1,5})?(?P<rest>" + _URL_REST + ")?")
# 不带协议的网址：有路径的，顶级域在 _TLD 里；只有主机的，要么是 www. 开头，要么顶级域在 _BARE_TLD 里（排除像文件后缀、代码里属性名的）
_TLD = ("com|net|org|edu|gov|mil|int|io|ai|dev|app|co|me|info|biz|xyz|top|site|online|tech|cloud|page|link|store|shop|blog|"
        "news|live|life|world|today|space|fun|icu|vip|club|pro|mobi|asia|tv|so|cn|uk|de|fr|jp|kr|hk|tw|sg|au|ca|us|in|ru|"
        "br|nl|se|no|fi|dk|ch|at|be|es|it|pt|ie|nz|za|mx|ar|tr|il|ae|sa|th|vn|my|ph|eu|ly|gg|to|fm|im|ms|sh|md|cc|ws")
_BARE_TLD = {"com", "net", "org", "edu", "gov", "io", "ai", "co", "cn", "uk", "jp", "kr", "hk", "tw", "sg", "de", "fr",
             "au", "ca", "us", "eu", "me", "xyz", "top", "vip", "tech", "site", "online", "blog"}
_BARE_URL = re.compile(rf"(?<![A-Za-z0-9@./_-])(?P<host>(?:[A-Za-z0-9](?:[A-Za-z0-9-]{{0,61}}[A-Za-z0-9])?\.)+(?P<tld>{_TLD}))"
                       rf"(?P<port>:[0-9]{{1,5}})?(?P<rest>{_URL_REST})?(?![A-Za-z0-9-])", re.IGNORECASE)
def _bare_host(m: re.Match[str]) -> bool:
    """_BARE_URL 对上的算不算网址：有路径的，www. 开头的，顶级域不像文件后缀的。"""
    return bool(m["rest"]) or m["host"].lower().startswith("www.") or m["tld"].lower() in _BARE_TLD


_HAN_URL = re.compile(rf"(?<![A-Za-z0-9@./_-])(?:www\.)?(?:[A-Za-z0-9-]+\.)*[A-Za-z0-9-]*[一-鿿]{{1,12}}[A-Za-z0-9-]*\.(?:com|cn|net|org|top|xyz|{_HAN_TLD})(?:\.cn)?(?::[0-9]{{1,5}})?(?:{_URL_REST})?(?![A-Za-z0-9-])")
_EMAIL = re.compile(r"(?:(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+|(?<![一-鿿])[一-鿿]{1,4})(?:@|[ ]@[ ]?|@[ ])"
                    r"(?:[A-Za-z0-9一-鿿-]+(?:\.[A-Za-z0-9一-鿿-]+)*\.(?:[A-Za-z]{2,24}|" + _HAN_TLD + r")|localhost)(?![A-Za-z0-9-])")
# git 的 SSH 地址（git@github.com:用户/仓库.git）：整个是一个代号，不当邮箱
_GIT_SSH = re.compile(r"(?<![A-Za-z0-9._%+\-@/])[A-Za-z0-9._-]{1,32}@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,24}:(?!//)[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*")
_AT = r"(?:[\[({][ \t]*(?i:at)[ \t]*[\])}]|[ \t]+(?i:at)[ \t]+)"
_DOT = r"(?:[ \t]*\.[ \t]*|[ \t]*[\[({][ \t]*(?i:dot)[ \t]*[\])}][ \t]*|[ \t]+(?i:dot)[ \t]+)"
_EMAIL_AT = re.compile(rf"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+[ \t]*{_AT}[ \t]*[A-Za-z0-9-]+(?:{_DOT}[A-Za-z0-9-]+)+"
                       r"(?![A-Za-z0-9-])")
# 用户目录：用户名里可以有空格。Windows 的到下一个斜杠为止是一整段；后面没有斜杠的，空格后面大写开头的词还算，到行尾只剩一两个词的也算
_HOME = re.compile(r"""[A-Za-z]:(?P<s>[\\/]{1,2})(?i:Users|Documents\ and\ Settings)(?P=s)(?:[^\\/"<>|:*?\n]+(?=(?P=s))|[^\\/\s"'<>|:*?]+(?:(?:[ ][A-Z][^\\/\s"'<>|:*?]*)+|(?:[ ][a-z]+){1,2}(?=[ ]*(?:\n|$)))?)"""
                   r"""|(?i:/Users|/home)/(?:\\[ ]|[^/\s"'<>])+(?:(?:[ ][A-Z][^/\s"'<>]*)+(?=/))?""")
_VOLUME = re.compile(r"(?<=/Volumes/)[^/\s\"'<>]+")
_TOKEN = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/=_-]{20,}(?![A-Za-z0-9+/=_-])")
# 下面的号码都在 _flat 过的文字上找：横线、下划线、长划线都是 -，各种点都是 .，全角和别的文字的数字都是 0–9
_G = r"(?:[ ]?[-./][ ]?|[ ]{1,2}|,)?"          # 号码的两截中间
_S = r"(?:[ ]?[-./][ ]?|[ ])"                  # 一定要有分隔的
# 名称和号码中间连着的字：「QQ 就是 86421」「微信（备用）：…」「sort code is …」
_IS = r"[ ]*(?:\([^()\n]{1,12}\)[ ]*)?(?:(?:就是|还是|是|为|填|(?i:is|was)(?![A-Za-z])|[:=#])[ ]*){0,2}"
# 中国身份证：18 位（生日那几位要是日期；怎么分组都认：「1101 0519 4912 3100 2X」）、15 位
_ID = re.compile(r"(?<![0-9A-Za-z])" + _G.join(["[1-9]", *["[0-9]"] * 5, "(?:1" + _G + "[89]|2" + _G + "0)", "[0-9]", "[0-9]", "(?:0" + _G + "[1-9]|1" + _G + "[0-2])",
                                                "(?:0" + _G + "[1-9]|[12]" + _G + "[0-9]|3" + _G + "[01])", *["[0-9]"] * 3, "[0-9Xx]"]) + r"(?![0-9A-Za-z])"
                 r"|(?<![0-9A-Za-z])[1-9][0-9]{7}(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])[0-9]{3}(?![0-9A-Za-z])")
_PASSPORT = re.compile(r"(?<![0-9A-Za-z])(?:[EGDSPHM][A-Z]?[0-9]{7,8}|[egdsphm][a-z]?[0-9]{7,8}|[A-Z]{1,2}[0-9]{6}[ ]?\(?[0-9A]\)?"
                       r"|[A-Z][12][0-9]{8})(?![0-9A-Za-z])")
# 英国 NI 号：两个字母、三组两位数、一个字母；字母不分大小写（「in 12 34 56 a」不算）
_NI = re.compile(r"(?<![0-9A-Za-z])(?!(?:in|is|at|to|on|of|by|no|am|pm|an|as|be|do|go|he|if|it|me|my|or|so|up|us|we|id)[ -])(?i:[A-Z]{2}[ -]?[0-9]{2}[ -]?[0-9]{2}[ -]?[0-9]{2}[ -]?[A-D])(?![0-9A-Za-z])")
_IBAN = re.compile(r"(?<![0-9A-Za-z])[A-Za-z]{2}[0-9]{2}(?:[ -]?[A-Za-z0-9]{4}){2,7}(?:[ -]?[A-Za-z0-9]{1,3})?(?![0-9A-Za-z])")
_SORT_CODE = re.compile(r"(?i:sort[ ]*code)" + _IS + r"(?P<v>[0-9]{2}[- ]?[0-9]{2}[- ]?[0-9]{2})(?![0-9])")
_CARD = re.compile(r"(?<![0-9])(?:[2-6][0-9]{12,18}|[2-6][0-9]{3}(?:" + _S + r"[0-9]{4}){2,3}(?:" + _S + r"[0-9]{1,4})?"
                   r"|3[47][0-9]{2}" + _S + r"[0-9]{6}" + _S + r"[0-9]{5})(?![0-9])")
# 尾号：卡号、手机号的后几位（「尾号 0128」「Visa ending 4417」）。换成代号不耽误云端回答，回来在本机换回。
# 日期不算（「year ending 2024-03-31」）
_TAIL = re.compile(r"(?:尾号|后四位|末四位|后4位|末4位|(?i:(?<!year )(?<!month )(?<!quarter )(?<!week )ending(?:[ ]+in)?|last[ ]+(?:four|4)(?:[ ]+digits)?(?:[ ]+of)?))"
                   + _IS + r"(?P<v>[0-9]{3,6})(?![0-9]|[-/.年][0-9])")
# 日期、金额、版本号、小数：不是号码，原样留着（兜底的长数字不拿走它们）。逗号只认千分位；单位后面接着别的字、是另一个词的不算（万一、元旦、块头）；
# 位数太多的不是金额
_MONEY = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,%d})(?:\.[0-9]{1,6})?"
# 一样一条：（写法，后面不能紧跟着的字）
_KEEP = (
    (r"(?<![0-9])(?:19|20)[0-9]{2}[-/.年](?:0?[1-9]|1[0-2])[-/.月](?:[12][0-9]|3[01]|0?[1-9])日?", "0-9"),
    (r"(?<![0-9])(?:0?[1-9]|[12][0-9]|3[01])[-/.](?:0?[1-9]|1[0-2])[-/.](?:19|20)[0-9]{2}", "0-9"),
    (r"(?<![0-9])(?:19|20)[0-9]{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])", "0-9"),
    (r"(?<![0-9])(?:19|20)[0-9]{2}[ ]?[-–~至到][ ]?(?:19|20)[0-9]{2}", "0-9"),
    (r"(?:[¥￥$£€]|(?:RMB|CNY|USD|GBP|EUR|HKD)[ ]?)[ ]?" + _MONEY % 9, "0-9"),
    *((r"(?<![0-9.,])" + _MONEY % 8 + r"[ ]?" + unit, after) for unit, after in (
        ("元", "旦宝宵首气老件音凶"), ("块", "头状"), ("(?:美元|英镑|欧元|港币)", ""), ("(?:USD|GBP|RMB|CNY|EUR)", "A-Za-z"))),
    *((r"(?<![0-9.,])" + _MONEY % 6 + r"[ ]?" + unit, after) for unit, after in (("万", "一能事科达物户圣福象幸里州宁恶全"), ("亿", "联达"))),
    (r"(?<![0-9,.])[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?", "0-9,"),
    (r"(?<![0-9.])[0-9]{1,6}\.[0-9]{1,6}", "0-9."),
    (r"(?i:v|version|版本)[ ]?[0-9]{1,6}(?:\.[0-9]{1,6})+", "0-9"),
)
_KEEP_NUM = re.compile("|".join(rx + (f"(?![{after}])" if after else "") for rx, after in _KEEP))
_PHONE_INTL = re.compile(r"\(?(?<![0-9A-Za-z+])(?:\+|(?<![0-9][-./ ])(?<![0-9] - )00)[1-9][0-9]{0,2}\)?(?:[ ]?[-./]?[ ]?\(?[0-9]{1,4}\)?){2,6}(?![0-9])")
_PHONE_CN = re.compile(r"(?<![0-9])(?:86" + _G + r")?1[3-9][0-9](?:" + _G + "[0-9]{4}" + _G + "[0-9]{4}|[0-9]" + _G + "[0-9]{3}" + _G + "[0-9]{4}|" + _G + "[0-9]{3}" + _G + r"[0-9]{5})(?![0-9])")
_PHONE_CN_LAND = re.compile(r"(?<![0-9])(?:\(0[1-9][0-9]{1,2}\)|0[1-9][0-9]{1,2})[ ]?[-./]?[ ]?(?:[0-9]{7,8}|[0-9]{3,4}" + _S + r"[0-9]{4})"
                            r"(?:[ ]?(?:转|分机|(?i:ext)\.?|x|-)[ ]?[0-9]{1,5})?(?![0-9])")
_PHONE_UK = re.compile(r"(?<![0-9])(?:0[1-9][0-9]{8,9}|\(?0[1-9][0-9]{1,3}\)?" + _G + r"[0-9]{3,6}(?:" + _G + r"[0-9]{3,4})?|0[1-9](?:" + _S + r"[0-9]{3}){3})(?![0-9])")   # 0 开头共 10–11 位
_IN_RUN = re.compile(r"[0-9][ -]$")        # 前面紧挨着「数字、空格或横杠」：是一串分组的数字中间（「罚单号 4402 1188 3021 7765」）
_PHONE_US = re.compile(r"(?<![0-9])(?:1" + _G + r")?\(?[2-9][0-9]{2}\)?" + _G + r"[2-9][0-9]{2}" + _S + r"[0-9]{4}(?![0-9])")
# 经纬度：两个 3 位以上小数、范围对的数挨着（_coordinates），度分秒，前面写着坐标、纬度的一个数
_DEGREES = r"[-+]?(?<![0-9.])[0-9]{1,3}\.[0-9]{3,}(?![0-9.])[ ]?[°度]?[ ]?(?:[NSEWnsew](?![A-Za-z]))?"
_LAT_LNG = r"(?:东经|西经|北纬|南纬|经度|纬度|(?i:latitude|longitude|lat|lng|lon|long)(?![A-Za-z]))"
_COORDS = re.compile(r"(?P<a>" + _DEGREES + r")(?:[ ]?[,;/、][ ]?|[ ])(?:" + _LAT_LNG + r"[ ]?[:=是为]?[ ]?)?(?P<b>" + _DEGREES + ")")
_DMS_ONE = r"(?<![0-9])[0-9]{1,3}[ ]?[°度][ ]?[0-9]{1,2}(?:\.[0-9]+)?[ ]?['′’分](?:[ ]?[0-9]{1,2}(?:\.[0-9]+)?[ ]?(?:[\"″”秒]|''|′′))?[ ]?(?:[NSEWnsew](?![A-Za-z]))?"
_DMS = re.compile(_DMS_ONE + r"(?:[ ]?[,;/、]?[ ]?(?:" + _LAT_LNG + ")?[ ]?" + _DMS_ONE + ")?")
_ONE_COORD = re.compile(r"(?:坐标|经纬度|定位|(?i:gps|coordinates?)(?![A-Za-z])|" + _LAT_LNG + r")[^0-9\n+-]{0,8}(?P<v>" + _DEGREES + ")")
_OCT = r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])"
_IP = re.compile(rf"(?<![0-9A-Za-z.])(?<!版本)(?<!版本 )(?<!版本号)(?<!版本号 )(?<!(?i:version ))(?<!(?i:ver )){_OCT}(?:\.{_OCT}){{3}}(?::[0-9]{{1,5}})?(?![0-9]|\.[0-9])")
_QQ = re.compile(r"(?i:qq)(?:号码|号)?" + _IS + r"(?P<v>[1-9][0-9]{4,11})(?![0-9])")
_WECHAT = re.compile(r"(?:微信号|微信|(?i:wechat)(?:[ ]?(?i:id))?|(?i:weixin))" + _IS + r"(?P<v>[A-Za-z][-_A-Za-z0-9]{5,19})"
                     r"(?![-_A-Za-z0-9])|(?<![A-Za-z0-9])(?P<w>wxid_[a-z0-9]{8,})")
_HANDLE = re.compile(r"(?<![A-Za-z0-9._%+\-@])@[A-Za-z0-9_](?:[A-Za-z0-9_.-]{0,38}[A-Za-z0-9_])?(?![A-Za-z0-9_@(-])")
# npm 上人人都用的包的组织名（「@types/node」）；别的「@名字/包」里的名字可能是他的
_NPM_SCOPES = set("""types angular angular-devkit babel vue react-native nestjs mui emotion testing-library eslint typescript-eslint storybook anthropic-ai openai aws-sdk google-cloud
azure microsoft octokit sveltejs tanstack reduxjs apollo prisma vitejs vitest jest rollup swc nuxt next fortawesome tailwindcss supabase sentry stripe docusaurus expo remix-run trpc
hookform radix-ui headlessui heroicons fontsource electron popperjs floating-ui parcel nrwl nx vercel cloudflare opentelemetry modelcontextprotocol langchain playwright""".split())
_NOT_HANDLES = {"property", "staticmethod", "classmethod", "dataclass", "abstractmethod", "override", "test", "before",
                "after", "autowired", "component", "service", "bean", "entity", "inject", "media", "import", "keyframes",
                "supports", "tailwind", "apply", "layer", "echo", "param", "return", "returns", "throws", "see", "since",
                "deprecated", "todo", "app", "router", "pytest", "fixture", "mark", "cache", "wraps", "main", "state",
                "published", "observable", "objc", "available", "escaping", "mainactor", "environment", "binding",
                "everyone", "here", "channel", "all", "font-face", "counter-style", "font-feature-values", "container", "page", "charset", "namespace", "property-read",
                "property-write", "main-actor", "viewport", "starting-style", "custom-media", "custom-variant", "theme", "utility", "source", "plugin", "config"}
_USER_AT_HOST = re.compile(r"(?<![A-Za-z0-9._%+\-@])[A-Za-z0-9._-]{1,32}@[A-Za-z0-9][A-Za-z0-9.-]{0,62}(?![A-Za-z0-9-])")
_DEVICE = re.compile(
    _L + r"[A-Z][A-Za-z0-9]*(?:[ -][A-Z][A-Za-z0-9]*)?(?:'s|’s) ?(?:MacBook(?: Pro| Air)?|Mac ?mini|Mac Studio"
         r"|Mac Pro|iMac|iPhone|iPad(?: Pro| Air| mini)?|Apple Watch|AirPods(?: Pro| Max)?)"
    r"|(?<![A-Za-z0-9-])[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*-(?:MacBook-Pro|MacBook-Air|MacBook|Mac-mini|Mac-Studio|Mac-Pro"
    r"|iMac|iPhone|iPad)(?:-[0-9]+)?(?:\.(?:local|lan))?(?![A-Za-z0-9-])"
    r"|(?<![A-Za-z0-9-])(?:DESKTOP|LAPTOP)-[A-Z0-9]{5,8}" + _R +
    r"|(?<![A-Za-z0-9.-])[A-Za-z0-9][A-Za-z0-9-]*\.(?:local|lan)(?![A-Za-z0-9-])")
# 终端里的主机名把空格写成横杠（「张四的MacBook-Pro」）：不认的话，剩一截「-Pro」露着
_DEVICE_ZH = re.compile(r"的 ?(?:iPhone|iPad(?:[ -](?:Pro|Air|mini))?|MacBook(?:[ -](?:Pro|Air))?|Mac[ -]?mini|Mac[ -]Studio|Mac[ -]Pro|iMac"
                        r"|Apple Watch|AirPods(?: Pro| Max)?)")
_PRONOUNS = {"我", "你", "他", "她", "它", "我们", "你们", "他们", "她们", "自己", "大家", "别人"}
_PLATE = re.compile(r"[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼使领][A-Za-z][·• -]?(?=[A-Za-z]{0,3}[0-9])[A-HJ-NP-Za-hj-np-z0-9]{5,6}"
                    r"[挂学警港澳]?(?![A-Za-z0-9])"
                    r"|(?<![A-Za-z0-9])[A-Z]{2}[0-9]{2} ?[A-Z]{3}(?![A-Za-z0-9])|(?<![A-Za-z0-9])[A-Za-z]{2}[0-9]{2}[ ]?(?P<low>[a-z]{3})(?![A-Za-z0-9])")
# 小写的英国邮编中间要有空格（「m14 5tp」）；最后两个字母是单位的不算（「v2 3gb」「a4 2nd」）
_POSTCODE = re.compile(r"(?<![A-Za-z0-9])(?:[A-Z]{1,2}[0-9][A-Z0-9]? ?[0-9][A-Z]{2}|[A-Za-z]{1,2}[0-9][A-Za-z0-9]? [0-9](?!(?i:gb|mb|kb|tb|px|pm|am|st|nd|rd|th|kg|km|cm|mm|ms|hz|ft|in|xl|pt|ml|mg))[A-Za-z]{2})(?![A-Za-z0-9])")
_POSTCODE_CN = re.compile(r"(?:邮编|邮政编码)" + _IS + r"(?P<v>[0-9]{6})(?![0-9])")     # 中国邮编：前面写着「邮编」才认
# 门牌：「某某路 88 号（3 号楼 2 单元 501 室）」从「路」往左找路名；「3 号楼 2 单元 501」；英文「221B Baker Street」
# 房号：3、4 位数（501、1101），或者带「室」；后面跟着「页」「题」「层」这类量词的不是房号（「第 3 单元 12 题」「3 栋 12 层」）
_ROOM_DASHED = (r"(?!(?:19|20)[0-9]{2}[-–—‑−][01]?[0-9](?![0-9])(?![ ]?室))(?:[A-Za-z][ ]?[-–—‑−]?[ ]?[0-9]{2,4}|[0-9]{1,4}(?:[ ]?[-–—‑−#][ ]?[0-9]{1,4}){1,2})(?![0-9A-Za-z]|[ ]?[-–—‑−:/][ ]?[0-9]|\.[0-9])"
                r"(?:[ ]?室|(?![ ]?(?:[页题课分个次人元块天点时楼层号月日年周折岁位米级%]|小时)))")          # 「3-01 室」「2-301」「3-2-501」「A-1204」；日期、「3-5 天」不是
_ROOM = r"(?:" + _ROOM_DASHED + r"|[0-9]{1,5}[ ]?室|[0-9]{3,4}(?![0-9]|-[0-9])(?![ ]?(?:[页题课分个次人元块道条篇张层名期届年月日号万千百平米套户台辆家间所位岁斤多余]|楼(?![下上道]))))"
_UNIT = r"(?:[ ]?[0-9]{1,3}[ ]?单元)"
_FLOOR = r"(?:[ ]?[0-9]{1,2}[ ]?[楼层](?![长梯道]))"
_ADDR_ZH = re.compile(r"(?P<road>路|街|大街|大道|巷|弄|胡同)[ ]?[0-9]{1,5}[ ]?(?:号(?![ ]?(?:线|出口|入口|出入口|收费站|服务区))|弄(?:[ ]?[0-9]{1,4}[ ]?号(?!楼))?)(?:院)?"
                      r"(?:[ ]?(?:[0-9]{1,4}[ ]?(?:号楼|栋|幢|座)|[A-Z][ ]?[座栋幢]))?" + _UNIT + "?" + _FLOOR + "?(?:[ ]?" + _ROOM + ")?"
                      r"|(?<![0-9])[0-9]{1,4}[ ]?(?:号楼|[栋幢](?!楼))" + _UNIT + r"?[ ]?(?P<room>" + _ROOM + ")"
                      r"|(?P<named>(?:(?<![0-9])[0-9]{1,4}[ ]?(?:号楼|[栋幢](?!楼))|(?<![A-Za-z0-9])[A-Z][ ]?(?:[座栋幢]|号楼))" + _UNIT + "?(?:[ ]?" + _ROOM + ")?)"
                      r"|(?<![0-9])[0-9]{1,3}[ ]?单元[ ]?" + _ROOM +
                      r"|(?P<dashed>(?<![0-9A-Za-z./:-])(?=[0-9])" + _ROOM_DASHED + ")")
# 小区、大楼名的结尾：「枫林花园 3 幢」「星河公寓 A 座」前面要有这样一个名字才算（_addresses）
_ESTATE = re.compile(r"(?:花园|小区|苑|公寓|新村|家园|嘉园|大厦|广场|华庭|豪庭|花城|新城|山庄|公馆|别墅|雅居|府邸|名邸)"
                     r"(?P<part>(?:[ ]?(?:[一二三四五六七八九十]|[0-9]{1,2})[ ]?期|[东西南北中]区)?)$")
# 英文门牌连着前后的「Flat 2」「Unit 5」：「Flat 2, 157 Burton Road」「157 Burton Road, Flat 2」「Unit 5, Westinghouse Road」
_STREET_EN = (r"(?:Street|St|Road|Rd|Avenue|Ave|Lane|Ln|Close|Drive|Dr|Way|Place|Pl|Court|Ct|Gardens|Square|Sq|Crescent|Terrace"
              r"|Grove|Hill|Row|Mews|Walk)")
_FLAT = r"(?i:Flat|Apt\.?|Apartment|Unit|Suite|Room) ?[0-9]{1,4}[A-Za-z]?"
# 路名不分大小写；小写的（「12 burton road」）看 _a_street
_ADDR_EN = re.compile(r"(?<![A-Za-z0-9])(?:" + _FLAT + r",? (?=[0-9]))?(?:(?i:Flat|Apt\.?|Apartment|Unit|Suite|Room) ?)?"
                      r"[0-9]{1,4}[A-Za-z]?(?:[ ]?[-–][ ]?[0-9]{1,4}[A-Za-z]?)?,? (?P<words>(?:[A-Za-z][A-Za-z'’.-]* ){1,3}?)(?P<kind>(?i:" + _STREET_EN + r"))"
                      r"(?![A-Za-z])\.?(?:,? " + _FLAT + r"(?![A-Za-z0-9]))?")
# 不是路名的词（「10 minute walk」「2 main road closures」）：小写的一串里有它就不是地址
_NOT_STREET = set("""the a an this that these those same one two way ways minute minutes min mins mile miles hour hours day days week weeks month months year years side back down up on of in at for
busy long new old big small quiet narrow wide dirt country to from and or per cross off main more other next last each every good bad is are was were my your his her our their""".split())
_SURE_STREETS = {"street", "road", "avenue", "lane", "crescent", "terrace", "rd", "ave"}          # 别的（way、place、close、hill）也是平常的词：前面要有一个不平常的词
# 紧挨着地址、地点代号的门牌零头：「<地址1>, Flat 2」「<地点1>, outside no. 212」「Unit 5, <地址2>」
_DOOR_AFTER = re.compile(r"[ \t]*+(?:,[ \t]*+)?(?:(?i:outside|opposite|near|at)[ \t]+)?(?i:flat|apt\.?|apartment|unit|suite|room|no\.|number)"
                         r"[ \t]?[0-9]{1,4}[A-Za-z]?(?![A-Za-z0-9])")
_DOOR_BEFORE = re.compile(r"(?i:flat|apt\.?|apartment|unit|suite|room)[ \t]?[0-9]{1,4}[A-Za-z]?[ \t]*+(?:,[ \t]*+)?\n?\Z")          # 门牌写在上一行的，换行一起进代号，换回来还是两行
# 年级、班级：「三年级 2 班」「初二(3)班」「Year 3, Class 2B」整个换；年级后面、「班」前面紧挨着代号的并进那个代号（_grades）
_GRADE = r"(?:(?<![A-Za-z])(?i:year|grade)[ ]?[0-9]{1,2}|(?:[一二三四五六七八九]|(?<![0-9])[1-9])年级)"
# 一种班，不是班名（「三年级重点班」）
_CLASS_KINDS = ("(?:重点|实验|尖子|火箭|奥数|竞赛|国际|普通|平行|补习|培训|兴趣|特长|提高|精英|强化|基础|创新|英语|数学|语文|物理|化学|美术|音乐"
                "|体育|舞蹈|钢琴|书法|编程|毕业|寒假|暑假|课外|课后|托管|晚托|午托|衔接|快|慢)")
_A_KIND_OF_CLASS = re.compile("(?:" + _GRADE + "[ ]?)?" + _CLASS_KINDS + "班")
_CLASS = re.compile(r"(?:" + _GRADE + r"|[初高][一二三])[ ]?\(?[ ]?(?:[0-9]{1,2}|[一二三四五六七八九十]{1,3})[ ]?\)?[ ]?班"
                    r"|" + _GRADE + r",?[ ]?(?i:class)[ ]?[0-9A-Z]{1,2}(?![0-9A-Za-z])"
                    r"|" + _GRADE + r"[ ]?(?:[A-Z][a-z]+(?:[ ][A-Z][a-z]+)?[ ]?(?:班|[Cc]lass(?![A-Za-z]))|(?!" + _CLASS_KINDS + r"班)"
                    r"(?:(?![的了在是和与及每全各这那哪几个一两同上下本])[一-鿿]){1,3}班)(?!主任|级|车|组)")
_GRADE_BEFORE = re.compile(_GRADE + r"[ ]?$")
# 班、群的名字里，学校、班名后面的那一截（「<明德小学>三(2)班家长群」「<Fallowmere> Year 3 Parents」）：并进前面的代号（_grades）
_LEVEL_ZH = r"(?:(?:19|20)?[0-9]{2}[ ]?[级届][ ]?)?(?:(?:[一二三四五六七八九]|(?<![0-9])[1-9])年级|[初高][一二三])?[ ]?"
_GROUP_ZH = r"(?:家委会群?|(?:家长|家校|学生|同学|校友|班级|年级|老师|教师|全体|业主|宝妈|妈妈|爸爸)?群(?:聊)?(?!众))"
_CLASS_AFTER = re.compile(r"[ ]?" + _LEVEL_ZH + r"(?:(?:[一二三四五六七八九1-9][ ]?(?=\())?(?:\(?[ ]?(?:[0-9]{1,2}|[一二三四五六七八九十]{1,3})[ ]?\)?[ ]?)?"
                          r"班(?!主任|级|车|组|长|干部)[ ]?)?(?:" + _GROUP_ZH + r")?(?:(?<=[班群聊会级届])|(?<=[初高][一二三]))"
                          r"|[ ]?(?:(?i:year|grade|class)[ ]?[0-9]{1,2}[A-Z]?(?![A-Za-z0-9])[ ]?)?(?:(?:Parents?|PTA|PTFA|PTO|Families|Mums|Dads)['’]?"
                          r"(?:[ ](?:Group|Chat|Forum|Association|WhatsApp))?|(?:WhatsApp[ ])?(?:Group|Chat))?(?<=[A-Za-z0-9’'])(?![A-Za-z])")
_CLASS_CATS = ("机构", "公司", "项目", "地点", "账号", OTHER)        # 本地模型把班名、群名列成的类别
# 公司名的法律后缀（「<Kessler Logistik> GmbH」「<启岚科技>（杭州）有限公司」）：并进前面的代号
_LEGAL_AFTER = re.compile(r"(?:,?[ ](?:GmbH(?:[ ]&[ ]Co\.?[ ]KG)?|&[ ]Co\.?[ ]KG|AG|KG|SE|S\.A\.S\.?|SAS|S\.?A\.?|SARL|S\.r\.l\.?|Srl|S\.p\.A\.?|SpA|B\.V\.?|BV"
                          r"|N\.V\.?|NV|Ltd\.?|Limited|LLC|L\.L\.C\.|LLP|PLC|plc|Inc\.?|Corp\.?|Corporation|Co\.,?[ ]Ltd\.?|Pty\.?(?:[ ]Ltd\.?)?|K\.K\.?|Oy|AB|A/S|ApS"
                          r"|Sp\.[ ]z[ ]o\.o\.|e\.V\.)(?![A-Za-z])"
                          r"|[ ]?[（(][一-鿿]{2,6}[)）][ ]?(?:股份)?有限(?:责任)?公司|(?:股份)?有限(?:责任)?公司)")
# 英文的公司名后面的行业（「<Brightwave> Technologies」「<青梧> Technology Ltd」）：连同后面的法律后缀并进前面的代号
_INDUSTRY_EN = (r"(?:[ ](?:Technologies|Technology|Tech|Systems|Solutions|Services|Capital|Consulting|Consultants|Software|Digital|Media|Design"
                r"|Marketing|Logistics|Engineering|Construction|Investments?|Financial|Finance|Insurance|Trading|Supplies|Foods|Labs?|Ventures"
                r"|Management|Analytics|Networks|Properties|Developments?|Interiors|Decoration|Decorating|Removals|Cleaning|Plumbing|Builders"
                r"|Motors|Energy|Healthcare|Pharma|Partners|Holdings|Group|International|Global))")
_ORG_AFTER = re.compile(rf"{_INDUSTRY_EN}+(?![A-Za-z])(?:{_LEGAL_AFTER.pattern})?|{_LEGAL_AFTER.pattern}")
# 英文的单位名被代号切开（列的只是「Rivoli」「Shicheng」，文里是「Hotel Rivoli Vienna」「Shicheng Lanting Hotel」）：代号落在一串
# 首字母大写的词中间、这串词里有表示单位的词，整串并成一个代号（Pseudonymizer._units）
_UNIT_EN = {w.lower() for w in """Hotel Hotels Inn Hostel Lodge Motel Resort Guesthouse Restaurant Café Cafe Bistro Brasserie Bar Pub Kitchen Bakery
Takeaway Clinic Hospital Surgery Practice Pharmacy Dental Dentist Dentists Medical School Academy College University Nursery Kindergarten Preschool
Institute Centre Center Studio Studios Gym Salon Spa Club Ltd Limited LLP PLC Inc LLC Group Holdings Partners Associates Solicitors Agency
Lettings Estates Trust Charity Foundation Infirmary Hospice Chemist""".split()}
_UNIT_CATS = ("公司", "机构", "地点", OTHER)
_CAP_WORD = r"(?P<w>[A-Z][A-Za-zÀ-ÖØ-öø-ÿ'’-]*)"
_CAP_BEFORE = re.compile(r"(?<![A-Za-zÀ-ÖØ-öø-ÿ0-9'’&.-])" + _CAP_WORD + r"[ ]$")
_CAP_AFTER = re.compile(r"[ ]" + _CAP_WORD + r"(?![A-Za-zÀ-ÖØ-öø-ÿ0-9'’&-])")
_LOWER_NEXT = re.compile(r"[ ](?P<w>[a-z][a-z'’-]*)(?![A-Za-z])")
_SENTENCE_START = re.compile(r"(?:^|[\n.!?。！？:：])[ \t]*$")
# 中文的单位名后面跟着部门、小组、产品的叫法（「<青藤>后端组」「<青藤>云」「<青藤>研发部」）：并进代号（Pseudonymizer._tails）
_DEPT = set("部门 中心 团队 小组 事业部 事业群 研究院 研究所 实验室 工作室 事务所 分公司 子公司 总部 办事处 分部 分行 支行 分店 门店 "
            "旗舰店 集团 控股 科技 传媒 教育 咨询 物流 实业 置业 有限公司 股份有限公司 有限责任公司 "
            "客服 官网 云 网盘 商城 平台 系统 钱包 地图 音乐 视频 浏览器 输入法 邮箱 小程序 公众号".split())
_DEPT_CHARS = "部组处科"
_DEPT_ENDS = _DEPT | set(_DEPT_CHARS)
# 部门的叫法前面能有的修饰词（「<青藤>研发中心」「<青藤>技术支持团队」「<青藤>华东分公司」），另加城市；别的（「<青藤>加入团队」「<青藤>昨天系统」）不并
_DEPT_FIELDS = set("研发 技术 产品 市场 营销 销售 运营 财务 人事 人力 行政 法务 设计 数据 客服 售后 后端 前端 测试 算法 安全 采购 质量 品牌 公关 "
                   "战略 投资 风控 合规 审计 培训 工程 生产 物流 商务 渠道 国际 海外 华东 华南 华北 华中 西南 西北 东北 用户 研究 信息 网络 "
                   "移动 支付 广告 内容 创新 业务 开发 交付 实施 服务 体检 医疗 护理".split())
_NOT_MODIFIERS = set("最近 刚刚 刚才 马上 一直 也是 都是 可能 应该 一起 全体 每天 每周 今晚 明早 不是 只是 真是 还有 总是".split())
# 地名后面的县、区、乡、镇、村（「<临桂>县」「<Shicheng> County」）：并进代号
_ADMIN_ZH = set("县 区 乡 镇 村 自治县 新区 开发区 高新区 街道 社区".split())         # 市不算：「<义乌>市」是城市
_ADMIN_EN = re.compile(r"[ ](?:County|District|Township|Village)(?![A-Za-z])")
# 程序自己认的单位名（Pseudonymizer._orgs）：认尾巴，尾巴前面那一截是名字。尾巴 → 类别
_ORG_TAILS_ZH = {**dict.fromkeys("股份有限公司 有限责任公司 集团有限公司 有限公司 集团 公司 科技 工作室 律师事务所 会计师事务所 事务所 律所 酒店 宾馆 "
                                 "民宿 客栈 餐厅 饭店 酒楼 咖啡馆 咖啡店 面馆 超市 便利店 大药房 药房 药店 书店 花店 理发店 美容院 健身房 琴行 画室 物业".split(), "公司"),
                 **dict.fromkeys("医院 诊所 卫生院 卫生服务中心 门诊部 保健院 小学 中学 初中 高中 大学 学院 幼儿园 托儿所 学校 培训学校 培训中心 "
                                 "培训机构 早教中心 托育中心 研究院 研究所 业主群".split(), "机构"),
                 # 政府部门、基层单位（「岚溪县农业农村局」「岚溪县新村建设办公室」）
                 **dict.fromkeys("公安局 公安分局 税务局 教育局 民政局 人社局 卫健局 卫生健康局 文旅局 文化旅游局 文化和旅游局 文广旅局 文化广电旅游局 "
                                 "农业农村局 乡村振兴局 自然资源局 生态环境局 住建局 市场监管局 市场监督管理局 交通运输局 交通局 水利局 商务局 统计局 "
                                 "财政局 审计局 应急管理局 医保局 医疗保障局 城管局 城市管理局 林业局 气象局 司法局 科技局 体育局 规划局 退役军人事务局 "
                                 "委员会 居委会 村委会 管委会 发改委 卫健委 教委 管理处 办事处 街道办 派出所 人民法院 法院 人民检察院 检察院 "
                                 "人民政府 镇政府 乡政府 县政府 区政府 服务中心 服务站".split(), "机构"),
                 # 学校的简称（「宁湖实小」「栎溪一中」）
                 **dict.fromkeys(["实小", "实中", "附小", "附中", *(n + k for k in "中小" for n in "一二三四五六七八九十")], "机构")}
# 名字和尾巴中间的行业、种类（「<启岚>网络科技有限公司」「<仁和>口腔医院」「杭州第一人民医院」）：并进尾巴，不算名字
_ORG_KINDS_ZH = set("""科技 网络 信息 技术 数码 电子 软件 智能 数据 文化 传媒 影视 广告 设计 教育 咨询 贸易 商贸 实业 投资 管理 服务 发展 建设 工程 物流
健康 医疗 医药 生物 食品 餐饮 置业 地产 房地产 装饰 装修 金融 国际 控股 环保 能源 汽车 机械 制造 农业 旅游 家政 保险 人力资源 酒店管理
私立 公立 民办 公办 社区 三甲 综合 专科 中医 西医 中西医结合 妇幼 儿童 妇产 妇女儿童 口腔 牙科 眼科 骨科 皮肤 整形 美容 宠物 康复 体检 月子
早教 托育 双语 外国语 外语 寄宿 实验 重点 示范 职业 职业技术 技工 艺术 音乐 美术 舞蹈 体育 英语 少儿 幼儿 民营 外资 连锁 快捷 精品 主题 商务
人民 中心 附属 联合 心理 精神 肿瘤 男科 妇科 儿科 外贸 互联网 游戏 快递 搬家 中介 房产 猎头 五星级 四星级 三星级 星级 经济型 豪华 高档 平价 特色
老字号 正宗 网红 亲子 情侣 度假 温泉 海景 江景 湖景 山景 农家 私房 自助 西式 中式 日式 韩式 泰式 法式 意式 粤式 素食 清真 纯素 师范 理工 交通 医科 财经
政法 工业 商业 林业 海洋 石油 邮电 航空 航天 民族 农林 中医药 医学 药科 电影 戏剧 科学技术 区块链 人工智能 新能源 量子
半导体 芯片 云计算 大数据 物联网 机器人 光电 新材料 假日 唱片 分 总 子 母 大""".split())
# 小店、中介常拿来跟在名字后面的行业（「远帆留学」「青禾月嫂」「云舟签证中心」）：只用来从列的单位名里推简称（_org_bare），程序自己认单位名不看它
_TRADES_ZH = "(?:" + "|".join(sorted(open_names.simplest({*(k for k in _ORG_KINDS_ZH if len(k) > 1), *"""出国 留学 游学 移民 签证 护照 租赁 租车 租房 装潢 软装 家装 搬运 搬迁 拉货 货运 月嫂 保洁
保姆 育儿嫂 育婴 陪护 护工 护理 养老 驾校 驾培 陪练 代驾 齿科 正畸 美发 美甲 美睫 纹绣 医美 护肤 养生 推拿 按摩 足浴 足疗 理疗 针灸 正骨 减肥 婚庆 婚礼 婚纱 婚介 摄影 照相 跟拍
化妆 代办 代购 代账 代写 财税 财务 记账 会计 税务 审计 法律 法务 律师 翻译 公证 认证 贷款 理财 信贷 担保 典当 拍卖 招聘 劳务 外包 培训 辅导 补习 家教 托管 托班 幼教 考研 考公
雅思 托福 日语 韩语 法语 德语 编程 书法 钢琴 琴行 健身 瑜伽 普拉提 游泳 武术 跆拳道 击剑 旅行 旅行社 票务 民宿 外卖 烘焙 蛋糕 甜品 茶饮 奶茶 咖啡 火锅 烧烤 小吃 水果 生鲜 花艺 鲜花 兽医
宠物店 眼镜 配镜 验光 母婴 童装 服饰 服装 家居 家具 建材 门窗 橱柜 地板 瓷砖 灯饰 电器 家电 维修 开锁 换锁 疏通 管道 空调 洗衣 干洗 改衣 裁缝 汽修 汽配 洗车 修车 二手车 车行 车务 快运 速运 速递
速达 仓储 集运 印刷 图文 打印 策划 直播 电商 安保 保安 园林 绿化 检测 殡葬 回收 典藏 古玩 珠宝 钟表 乐器 棋牌 证券 银行 基金 期货 信托 资本 药业 影业 饼店 茶馆""".split()}), key=len, reverse=True)) + ")+"
_TRADE_ENDS = "(?:机构|中心|顾问|公司|门店|店铺|店|馆|行|社|部|网|平台|服务部|工作室|事务所|学校|集团|有限公司|有限责任公司|股份有限公司)?"
# 跟这些行业连着说的修饰词，不是名字（「配偶签证」「长途搬家」「全屋装修」）
_NOT_TRADE_NAMES = set("""配偶 家属 探亲 雇主 出境 入境 过境 落地 加急 长途 短途 同城 异地 跨省 全屋 整屋 半包 全包 旧房 老房 毛坯 精装 二手 无痛 隐形 金牌 王牌 住家 不住家 黑心 良心 无良
一站式 上门 到家 户外 旅拍 新娘 新郎 跟妆 自动挡 手动挡 科目 商铺 写字楼 厂房 卫生间 墙面 硕士 本科 博士 研究生 英联邦 一对一 小班 线上 线下 网上 名校 高考 中考 学前 英文 中文
陌生 骗子 熟人 街边 路边 路口 门口 小区 老牌 连锁 平价 豪华 深度 海淘 高仿 大件 小件 冷链 废品 旧衣 实木 真丝 纯棉 羊绒 进口 国产 手工 现磨 手冲 美式 冰美式 巧克力 港式 台式 川味
术后 产后 产前 居家 核酸 人脸 指纹 实名 学历 学位 同声 异步 校园 岗前 暑期 暑假 寒假 周末 夜间""".split())
_NOT_TRADE_EN = set("dependant dependent skilled worker payday schengen graduate biryani sourdough labs".split())
# 种类最多连着 30 个，同 _PLACE
_ORG_TAIL_ZH = re.compile("(?P<kinds>(?:第[一二三四五六七八九十0-9]{1,3}|" + "|".join(sorted(open_names.simplest(_ORG_KINDS_ZH), key=len, reverse=True)) + "){0,30})"
                          "(?P<tail>" + "|".join(sorted(_ORG_TAILS_ZH, key=len, reverse=True)) + r")(?![路街道巷])")
# 尾巴前面不是名字的词：泛称、指代、动词（「附近的医院」「一家公司」「那所小学」「联系学校」）
_ORG_NOT_NAME = set("""附近 旁边 对面 隔壁 楼下 楼上 周边 周围 本地 当地 本市 全市 全国 国内 国外 海外 这家 那家 一家 两家 几家 好几家 哪家 某家 每家 各家
别家 这所 那所 一所 哪所 某所 每所 我们 你们 他们 她们 咱们 大家 自己 孩子 女儿 儿子 家里 老家 正规 知名 著名 有名 靠谱 高端 平价 便宜 大型
小型 中小 普通 高科技 联系 预约 挂号 投诉 咨询 报名 申请 注册 入职 离职 跳槽 应聘 面试 起诉 收购 合并 加盟 投资 参观 拜访 转学 上学 放学 接送 住院
出院 就诊 看病 复查 退房 入住 预订 打电话 通知 推荐 外包 上市 跨国 国企 央企 私企 外企 合资 独资 五百强 世界五百强 百强 龙头 头部 新开 新建
更改 修改 登入 登录 登出 搜寻 搜索 查找 寻找 参访 访问 分享 显示 选择 添加 删除 打开 关闭 进入 离开 前往 返回 加入 退出 设置 设定 编辑 查看
浏览 联络 收藏 订阅 关注 取消 确认 提交 上传 下载 保存 切换 绑定 认证 验证 授权 支持 使用 创建 管理 友善 温馨 舒适 安静 干净 实惠 优质 专业
热门 人气""".split())
_ORG_STOP_CHARS = set("的地得了着过在去到从回上下进出和跟与及或是有我你他她它们这那每某哪个家所位一二两几把被给让向往对为于由自至将就都也还又"
                      "再才很太最更不没别请叫说问找打开关接送带买卖吃住看等要想会能可该应当只刚先后前内外中间旁边呢吗吧啊哦嗯呀啦比像用以而但并且"
                      "约挂订选换报考转搬签陪离交付退寄收拿取办租")
_ORG_EDGE_CHARS = set("的地得了着过个们把被给让在去到从向往对为于吗呢吧啊哦嗯呀啦这那哪每某几些")     # 名字里的一个词不会以这些字开头、结尾
_ORG_POS = ("r", "p", "q", "u", "c", "d", "f", "m", "t", "v", "vi")      # 词性：代词、介词、量词、助词、连词、副词、方位词、数词、时间词、动词
_STOP_CLASS ="在住到于去从是的和与及家我你他她们了"
_ADDR_STOP = set(_STOP_CLASS)
_ADMIN = set("区县市镇乡省")
# 城市以下的区、县和它下面的镇、乡、街道、村（「余杭区瓶窑镇」「桐庐县富春江镇芦茨村」），市后面直接跟着的镇（「昆山市周庄镇」）：
# 没有门牌也换。单独一个「XX区」前面是「市」「省」才算；「小区」「社区」「园区」「地区」这类、「各乡镇」「农村」「新村」「古村」「渔村」不是地名。
# 区县名两个字（「浦东新区」连「新区」）
_ZH_NAME = r"(?:(?![" + _STOP_CLASS + r"])[一-鿿])"
_TOWN_HEAD = r"(?![区县省市镇乡村街路]|农村|城[镇乡]|[新古渔乡山旧老本邻外小大]村)"
_TOWN_CHAR = r"(?:(?![有个各每几某这那该全])" + _ZH_NAME + ")"
_TOWN = _TOWN_HEAD + _TOWN_CHAR + r"{1,4}?(?:街道|社区|[镇乡村])(?![镇乡村市]|街道|社区)"
_VILLAGE_NO = re.compile(r"(?:[ ]?[0-9]{1,3}[ ]?组)?[ ]?[0-9]{1,4}[ ]?号(?!楼)")       # 村里的门牌没有路名：「芦茨村 37 号」
_PLACE = re.compile(r"(?P<area>(?P<base>(?<=市)(?:(?![区县市镇乡])[一-鿿]){3}|[一-鿿]{2})(?:高新区|开发区|新区|[区县]))(?P<towns>(?>的?" + _TOWN + r")*+)|(?<=市)(?>" + _TOWN + r")++"
                    # 门牌前面的几个村镇一直连到这一串汉字的末尾：每一个取最短的、后面还能接着起一个的，就不会漏。最多 30 个：不然几万字全是「一村一村」的，每个字都要从头看到尾
                    r"|(?P<village>(?>" + _TOWN + "(?=" + _TOWN_HEAD + _TOWN_CHAR + r"|(?![一-鿿]))){2,30}+(?<=村))(?=" + _VILLAGE_NO.pattern + ")")
_NOT_DISTRICT = set("小社园校郊景市片专辖街营禁灾分战老地个该这那本全各每某区县")
_MAYBE_DISTRICT = set("山城")                        # 「南山区」「东城区」是，「贫困山区」「老城区」不是：要么前面是市、省，要么后面跟着镇、门牌
_NOT_CITY = set("城超上都夜菜股楼门集本全我该各级辖街米")      # 「超市」「城市」「上市」「米市巷」：不是「昆山市」那样的市
# 连着区县、乡镇的路名、小区名（「西湖区文三路」「钱塘区金沙湖畔花园」）：至少两个字，不跨「的」「在」这类字
_STREET = re.compile(r"(?:" + _ZH_NAME + r"){2,6}?(?:路|街|大道|巷|弄|胡同|花园|小区|苑|公寓|新村|家园|大厦|广场)")
# 隔着「的」的只认路名（「滨江区的江南大道」），「的主要道路」「的商业街」不是
_STREET_OF = re.compile(r"的(?P<v>(?:" + _ZH_NAME + r"){2,6}?(?:路|街|大道)(?<!道路)(?<!公路)(?<!马路)(?<!线路)(?<!铁路)(?<!小路)(?<!条路)"
                        r"(?<!段路)(?<!高架路)(?<!条街)(?<!业街)(?<!行街)(?<!食街)(?<!老街)(?<!小街))")
_NUM = re.compile(r"(?<![0-9A-Za-z])(?<![A-Za-z0-9]-)\(?[0-9](?:[ .\-/()]{0,2}[0-9])+\)?(?![0-9A-Za-z])(?!-[A-Za-z0-9])")
_ZH_NUM = re.compile(r"[零〇一二三四五六七八九幺](?:[ -]?[零〇一二三四五六七八九幺]){6,}")
# 前面写着是号码、账号、编号的一串数字：写得像日期、金额也是号码（「学号 20240917」）。型号、版本号、标准号不是
_LABELLED_NUM = re.compile(r"(?:(?<![0-9一二三四五六七八九十几第型本准讯订月])(?<![0-9] )号码?|(?<!漏洞)(?<!标准)(?<!错误)编号|账户|帐户|(?<![A-Za-z])(?i:number|no\.|id|account|acct|passport)(?![A-Za-z])"
                           r"|(?:订单|运单|快递|包裹|工单|保单|(?:电话|(?<![A-Za-z])(?i:tel|phone)(?![A-Za-z]))(?!" + _IS + r"(?:1[0-2][0-9]{3}|9[56][0-9]{3})(?![0-9]))"          # 10086、12345、95588 是人人都知道的热线
                           r"|(?<![A-Za-z])(?i:order|parcel|ticket|booking|invoice)(?![A-Za-z]))(?=" + _IS + r"[0-9]+(?![0-9]|[ ]?(?:[多余来个件元块万单笔条张份台部%]|(?i:items?|units?|people|orders?|users?|times)(?![A-Za-z])))))"
                           + _IS + r"(?P<v>[0-9]{5,20})(?![0-9]|[-/.][0-9])")
# 写着是账号、用户名的
_HIS_LOGIN = re.compile(r"(?:账号|帐号|用户名|登录名|(?<![A-Za-z])(?i:username|(?:user|login)[ ](?:name|id))(?![A-Za-z]))" + _IS + r"(?P<v>(?=[A-Za-z0-9._-]*[A-Za-z])(?=[A-Za-z0-9._-]*[0-9])[A-Za-z0-9][A-Za-z0-9._-]{2,}[A-Za-z0-9])(?![A-Za-z0-9@_-])")
# 公司、机构的简称：去掉这些尾巴（「合一律师事务所」也写成「合一律所」，「青石科技有限公司」也写成「青石科技」）
_ORG_TAILS = (("律师事务所", "律所"), ("股份有限公司", ""), ("有限责任公司", ""), ("有限公司", ""), (" Limited", ""),
              (" Ltd", ""), (" LLC", ""), (" Inc", ""), (" PLC", ""), (" GmbH", ""))
_ZH_DIGITS = str.maketrans("零〇一二三四五六七八九幺", "001234567891", " -")
# 日期、时间、金额、百分数：本地模型列成号码也不换
_DATED = [(re.compile(rx), re.compile(f"[{after}]") if after else None) for rx, after in (
    (r"[¥￥$£€]?[0-9][0-9,]*\.[0-9]{1,2}", ""), *_KEEP,
    (r"(?:[0-9]{2,4}[ ]?年[ ]?)?[0-9]{1,2}[ ]?月(?:[ ]?[0-9]{1,2}[ ]?[日号])?", ""), (r"(?:19|20)?[0-9]{2}[ ]?年[初底前]?", ""), (r"[0-9]{1,2}[ ]?日", ""),
    (r"[0-9]{1,2}(?:st|nd|rd|th)?[ ]" + _MONTH_EN, ""), (_MONTH_EN + r"[ ][0-9]{1,2}(?:st|nd|rd|th)?", "0-9"), (r"(?<=[a-z.,][ ])(?:19|20)[0-9]{2}", "0-9"),
    (r"[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?(?:[ ]?[AaPp][Mm])?", ""), (r"[0-9]{1,2}[ ]?点(?:半|[ ]?[0-9]{1,2}[ ]?分?)?", ""),
    (r"[0-9]+(?:\.[0-9]+)?[ ]?(?:%|个月|小时|分钟|[期天次个人])", ""))]
_DATED_GAP = re.compile("[ ,~至到–-]*")


def _only_dates(v: str) -> bool:
    """整个是日期、时间、金额、百分数，一个接一个、中间只隔着逗号空格、「至」的，数字和数字要隔开。一处可以有几种切法（「12年3月」），每个位置只往后看一次：
    写成一个式子，几十个字就算不完。"""
    seen, todo = {0}, [0]
    while todo:
        a = todo.pop()
        for rx, after in _DATED:
            b = len(v)
            while m := rx.match(v, a, b):          # 从最长的到最短的，每一种长短都试
                b = m.end() - 1
                if after and after.match(v, m.end()):
                    continue
                end = _DATED_GAP.match(v, m.end()).end()
                if end == len(v):
                    return True
                if end == m.end() and v[end - 1].isdigit() and v[end] in "0123456789.":          # 「20.45.67」不是两个金额接着写
                    continue
                if end not in seen:
                    seen.add(end)
                    todo.append(end)
    return False


_HOLD = ("主目录", "卷名", "高熵串")     # 这几样规则不是换成代号：列的整段碰到它们照规则的来
# 依据的编号：记住的事的编号（secretary/memory.py：关于你 f1、你的习惯 h1），资料里写成「关于我的 f10」「“关于我”里的 f3」「你的习惯 h2」。
# 本地模型把它列成账号、名字也不换，不当名字判断
_EVIDENCE_ID = re.compile(r"(?:(?:[“\"「]?关于(?:我|你|他)[”\"」]?(?:里)?的?|(?:我|你|他)?的?习惯(?:里)?的?)[ ]?)?[fh][0-9]{1,4}")
_LABEL = (r"(?i:(?:(?:[一-鿿]|sort code|account|a/c|national insurance|driving|number|no\.?|nhs|ni|utr|pcn|brp|iban|vat|id|ref(?:erence)?\.?"
          r"|order|booking|invoice|ticket|tracking|container|passport|licen[cs]e|policy|member(?:ship)?|student|customer|card|tel\.?|phone"
          r"|mobile)[ :#]*){1,12})")      # 列的号码前面带着的说明（「尾号 0128」「NI 号 …」）：不算号码的一部分
# 说明里会用的词：全由它们（和人人都知道的名字：「招行卡号」）拼成的才留在外面，夹着别的字的可能是名字（「青石科技工号」）
_LABEL_ZH = set("""会员 学生 学籍 学 员工 职工 工作 工 座位 座 餐桌 桌 取餐 取件 取票 取货 叫 排队 排 预约 预订 预定 订票 订单 订 挂 就诊 门诊 住院
病历 病案 病床 床位 床 检查 化验 报告 样本 保单 保险 合同 协议 发票 收据 车票 机票 客票 电子 票 交易 流水 支付 付款 退款 退货 售后 服务 运单 快递
快件 物流 包裹 邮件 提单 提货 货 批次 批 集装箱 箱 储物柜 柜 护照 身份证 身份 证件 证 驾驶证 驾照 签证 居住证 通行证 户口 社保 医保 公积金
纳税人 税 识别 统一 社会 信用 代码 信用卡 借记卡 储蓄卡 银行卡 银行 卡 账户 账 帐户 帐 户 客户 用户 商户 编 序列 序 设备 产品 型 机身 固件 资产
车牌 牌照 牌 车架 发动机 车次 车厢 车位 车 航班 登机口 登机 行李 房间 房 门牌 室 案件 案 受理 申请 档案 文件 报名 准考证 考生 考场 考 席位 参考 确认
查询 追踪 跟踪 凭证 记录 罚单 工单 任务 兑换 优惠 券 礼品 推荐 邀请 宽带 燃气 水表 电表 煤气 表 手机 电话 座机 尾号 后四位 末四位 后4位 末4位
报案 回执 寄存 存包 注册 登记 备案 许可 执照 营业 缴费 用电 用水 用气 贷款 借款 理赔 赔案 就医 诊疗 处方 样品 商品 仓库 库位 货架 站台 检票口
舱位 工位 会籍 会议 抽奖 中奖 抽签 签到 包间 包厢 停车位 停车 泊位 宿舍 教室 门票 门禁 保修 维修 质保 序号 出厂 生产 房产证 不动产 学生证 图书 借书 借阅 专利 商标 罚款
违章 违停 决定书 通知书 学位 毕业 资格 合约 号码 编号 号 码 单号 单 是 为 的 我 本人""".split())
_LABEL_EN = set("""sort code account acct ac a c national insurance driving number no nhs ni utr pcn brp gwf uan ihs iban vat id ref reference order booking
reservation confirmation invoice ticket tracking container passport licence license policy member membership student staff employee customer
client card loyalty tel telephone phone mobile room table seat locker gate bay desk case claim application receipt parcel shipment
consignment serial platform bed ward file meter tax pupil badge library payroll imei crn mot model
patient appointment queue permit penalty charge notice plate registration reg vehicle my your the is""".split())
# 号码的零头（_number_bits）：几个大写字母（不是说明、不是公开的名字：NHS、ID、UK）连着横线、空格的数字（「KF – 0183」）
_DASH = "[-‐‑‒–—―−]"
_SHORT_LABELS = "|".join(sorted({w for w in _LABEL_EN | {k for k in PUBLIC_KEYS if k.isascii()} if w.isalpha() and len(w) <= 4},
                                key=len, reverse=True))
_CAPS = r"(?<![A-Za-z0-9])(?!(?i:" + _SHORT_LABELS + r")(?![A-Za-z]))[A-Z]{1,4}"
_NUM_BEFORE = re.compile(_CAPS + r"(?:[ ]?" + _DASH + r"[ ]?)?\Z")          # \Z：$ 在末尾的换行前面也算，换行会丢
_NUM_AFTER = re.compile(r"[ ]?" + _DASH + r"[ ]?(?:[0-9]{3,8}|[A-Z]{1,4}[0-9]{1,6})(?![0-9A-Za-z])")
_CAPS_BEFORE, _DIGITS_AFTER = re.compile(_CAPS + r"[ ]\Z"), re.compile(r"[ ][0-9]{2,8}(?![0-9A-Za-z])")
_CAPS_ONLY, _DIGITS_ONLY = re.compile(_CAPS), re.compile(r"[0-9]{2,8}")
_LABEL_BIT = re.compile(r"[ \t:#./,'\"()_-]*(?:(?P<zh>[一-鿿]+)|(?P<en>[A-Za-z]+)(?![A-Za-z0-9]))")
# 很短的号码（「桌号 12」的 12）：前面写着是号的才换，数人、数钱、说几点的那个 12 不换（_numbered）
_NO_END = (r"(?:[ \t:.#=|]|是|为|变成了?|变为|改成了?|改为|换成了?|(?:现在|应该|可能|好像)[是为]|(?i:(?<![A-Za-z])(?:is|was|are|(?:will|should|would|must|might|may|could)[ ]be|has[ ]been|now|still|(?:changed|set|switched|updated)[ ]to)(?![A-Za-z])))*"
           r"[\"'」”]?[ ]?[:=]?[ ]?[\"'「“(]?$")
_IS_NUMBER = re.compile(r"(?:(?<![0-9])(?<![0-9] )(?:号码|编号|号|码)|(?<![A-Za-z])(?i:number|no|id|ref|reference|code))" + _NO_END + r"|#[ ]*$")
_NAMES_NUMBER = re.compile(r"(?:" + "|".join(sorted(_LABEL_ZH - {"的", "我", "是", "为", "本人", "工作", "检查", "报告", "服务", "报名", "确认", "申请", "推荐"},
                                                      key=len, reverse=True)) +
                           r"|(?<![A-Za-z])(?i:room|table|seat|locker|gate|bay|desk|ticket|order|card|ext|extension))" + _NO_END)
_COUNTED = re.compile(r"[ ]?(?:[个人位名次元块万千百亿条张本件套只台辆家间所份杯瓶盒包斤页题章节课道篇段句字岁天周年月日号分秒时度米层楼栋幢折倍成期届班级起]|小时"
                      r"|公里|公斤|厘米|毫米|英镑|美元|点(?![菜单餐了])|航站楼|单元|多|%|(?i:kg|km|cm|mm|gb|mb|am|pm|people|days?|hours?|minutes?|mins?|years?|months?|weeks?)(?![A-Za-z]))")
# 官方表格的编号（「P85 表」「SA100」）：人人都用同一个号，换掉了云端就不知道说的是哪张表（Pseudonymizer._form_names）。
# 单写着也认的（_FORM_NAMES）：英国的税表、签证表、别的政府表，美国的税表、签证表。和伦敦邮区、楼层、柜号撞的短的（P2、SA1、W2、1040）不在里面，
# 要紧挨着「表」「表格」「form」才算（_FORM_LIKE：字母加几个数字的，和 _FORM_DIGITS 里那几个光是数字的）
_FORM_NAMES = (r"P(?:45|46|50|53|55|60|85|86|87|800|810|11D)|PA1[AP]|C88|CN2[23]|SA(?:10[0-9]|110|200|30[23]|316|[789]00|970)|CWF1|CT600[A-Z]?|VAT(?:100|484|65[02])"
               r"|IHT(?:100|205|4[0-3][0-9])|SDLT1|CA(?:3916|5403|8421)|VAF[0-9]{1,2}[A-K]?|(?:FLR|SET) ?\((?:M|FP|IR|HRO|LR|O|F|DV)\)|SU07|MATB1|SSP1"
               r"|V5C(?:/[0-9])?|V11|V62|V888|FW8|FP92A|BR19|N244|D81|C100A?|LP1[FH]"
               r"|W-(?:2|4|7|8BEN(?:-E)?|8ECI|9)|10(?:40|42|95|98|99)-?(?:NR|SR|X|ES|S|A|B|C|T|E|INT|DIV|MISC|NEC|K|R|G)|SS-[458]"
               r"|DS-?(?:11|82|156|157|160|26[01]|2019|5535|7002)|I-(?:9|20|90|94|102|129F?|13[014]|140|360|485|539|589|60[01]A?|693|751|765|797[A-F]?|821D|824"
               r"|864(?:EZ)?|90[17]|912)|N-(?:336|400|565|600)|G-(?:28|325A|1145|1450)|AR-11|ETA-90(?:35|89)")
_FORM_DIGITS = "1040|1042|1095|1098|1099|1116|2555|2848|4868|8233|8833|8840|8843|8938|8949|94[01]|64-8"
_FORM_WORD = r"(?:表格|(?<![水电气手钟仪油代列课外秒])表|(?<![A-Za-z])(?i:forms?))"
_FORM_AFTER = re.compile(r"[」”\"')]?[ ]?(?:(?:这|那)?[张份]?(?:税|申请|申报|登记)?表(?![示面明达哥弟姐妹嫂叔姑姨舅情演现扬态决述白彰率])|(?i:forms?)(?![A-Za-z]))")
_FORM_BEFORE = re.compile(_FORM_WORD + r"[ ]?[「“\"'(]?$")
_FORM_NAME = re.compile(r"(?<![A-Za-z0-9_-])(?:(?P<known>(?i:" + _FORM_NAMES + r"))|(?P<like>[A-Z]{1,4}-?[0-9]{1,3}[A-Z]{0,2}|" + _FORM_DIGITS
                        + r"))(?![A-Za-z0-9_]|-[A-Za-z0-9])")
# 前后写着是门牌、柜子、分机、单号的（「储物柜 P60」「P85 室」）：不是表
_NOT_FORM_BEFORE = re.compile(r"(?:(?<![A-Za-z])(?i:flat|unit|apt|apartment|house|suite|door|plot|level|floor|zone|row|extension)[ ]|(?:分机|内线)[ ]?)$")
_NOT_FORM_AFTER = re.compile(r"[ ]?(?:号(?!表)|室|房|栋|楼|幢|单元|层|座|柜|桌|床|车位|门)")
_FAMILY = {"人物": "人物", "公司": "机构", "机构": "机构", "项目": "项目", "地点": "地点", "地址": "地点"}   # 再看一遍列的简称认同一类
_CODE_TOKEN = re.compile(r"(?<![A-Za-z0-9])(?=[A-Za-z0-9-]*[A-Za-z])[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?![A-Za-z0-9])")          # 在 _flat 过的文字上找
# 分段的编号（「KJT-26-11873」「LRN/2026/0417」）：横杠、斜杠隔开的几段，每一段都可以很短；数字打头的（「2026/LRN/0417」）要旁边写着是编号（Pseudonymizer._segmented）
_SEGMENTED = re.compile(r"(?<![A-Za-z0-9/\\~@])(?<![A-Za-z0-9]" + _DASH + r")(?P<head>[A-Za-z]{1,8}|(?=[0-9/-]*[A-Z]))(?P<glued>[0-9]{0,5})"
                        r"(?P<rest>(?:(?:" + _DASH + r"|/)[A-Za-z0-9]{1,8}){1,7})(?![A-Za-z0-9@]|(?:" + _DASH + r"|[/\\])[A-Za-z0-9]|\.[0-9])")
# 人人都用同一个号的：漏洞、标准、协议、算法、编码、模型和硬件的型号、尺寸。前面写着「编号」也不换
_PUBLIC_CODE = re.compile(
    r"(?i:CVE|CWE|CNVD|CNNVD|CAPEC|GHSA|RFC|PEP|KB|ISO|IEC|IEEE|ANSI|ASTM|NIST|FIPS|ECMA|OWASP|MIL|GB[/-]T|POSIX|MPEG|IATA|COVID|ICD|DSM|EPSG|WGS|UTC|GMT|UTF|GBK|RGB|RGBA|HSL"
    r"|SHA|AES|RSA|HMAC|ECDSA|TCP|UDP|HTTPS?|TLS|SSL|IPV|USB|HDMI|PCIE|NVME|L?P?DDR|GDDR|LGA|UHD|FHD|QHD"
    r"|GPT|LLAMA|QWEN|GLM|CLAUDE|GEMINI|GEMMA|MISTRAL|DEEPSEEK|WHISPER|BERT|SDXL|RTX|GTX|EPYC|XEON|RYZEN|THREADRIPPER|XPS|IPHONE|IPAD|MACBOOK|WWDC)"
    r"(?![A-Za-z])|SM-[A-Z][0-9]{3}|[AB][0-9]-[0-9]{2,3}-[0-9]{2,3}(?![0-9A-Za-z])|M[1-9]-[0-9]{1,2}-[0-9]{3,4}(?![0-9A-Za-z])")
# 漏洞、补丁、带年份的标准号（「GB/T 7714-2015」）、欧盟和英国的法规号（「(EU) 2016/679」「SI 2020/1187」），数字够 6 位的也不换；补丁号（「KB5034441」）和证件号一个样子，旁边说到补丁、系统的才算
_PUBLIC_ID = re.compile(r"(?<![A-Za-z0-9_-])(?i:CVE-[0-9]{4}-[0-9]{4,7}|CNVD-[0-9]{4}-[0-9]{4,6}|CNNVD-[0-9]{6}-[0-9]{3,5}|(?P<kb>KB-?[2-9][0-9]{6}))(?![A-Za-z0-9_-])"
                        r"|(?<![A-Za-z0-9])(?:GB(?:/[TZ])?|(?:BS[ ])?EN(?:[ ]ISO)?|BS|DIN|ISO(?:/IEC)?|IEC|IEEE|JIS)[ ][0-9]{3,5}(?:[-.][0-9]{1,2})?[-:](?:19|20)[0-9]{2}(?![0-9])"
                        r"|(?<![A-Za-z0-9])(?:(?:Regulation|Directive|Decision)[ ])?(?:\((?:EU|EC|EEC)\)|EU|EC|Directive)(?:[ ]No\.?)?[ /][0-9]{1,4}/[0-9]{1,4}(?:/(?:EU|EC|EEC))?(?![0-9/])"
                        r"|(?<![A-Za-z0-9])SI[ ](?:19|20)[0-9]{2}/[0-9]{1,4}(?![0-9/])")
_VULNERABILITY = re.compile(r"(?i:CVE-[0-9]{4}-[0-9]{4,7}|CNVD-[0-9]{4}-[0-9]{4,6}|CNNVD-[0-9]{6}-[0-9]{3,5}|GHSA(?:-[0-9a-z]{4}){3})")
# 列成单号、证件、号码的，前面写着编号、订单的：整个是这几种公开的编号才放行
_PUBLIC_WHOLE = re.compile(r"(?i:(?:RFC|CWE|PEP|CAPEC)[ /-]?[0-9]{1,5}|(?:ISO(?:/IEC)?|IEC|IEEE|ECMA|FIPS|ASTM|ANSI)[ /-]?[0-9]{2,5}(?:[-.:/][0-9]{1,4}){0,3}"
                           r"|BS[ -]EN(?:[ -]ISO)?[ -][0-9]{3,5}(?:-[0-9]{1,2})?(?:[-:](?:19|20)[0-9]{2})?|EN[ ][0-9]{2,5}-[0-9]{1,2}(?:[-:](?:19|20)[0-9]{2})?"
                           r"|GB/[TZ][ -]?[0-9]{3,5}(?:\.[0-9]{1,2})?|GB(?:[/-]T)?[ -][0-9]{3,5}(?:\.[0-9]{1,2})?-(?:(?:19|20)[0-9]{2}|[89][0-9])|SHA-?(?:1|224|256|384|512)|AES-?(?:128|192|256)|UTF-?(?:8|16|32)"
                           r"|(?:RTX|GTX)[ -]?[0-9]{4}(?:[ -]?Ti)?)")
# 前面写着这是他自己的单号、证件号：长得像标准号的也换（漏洞号除外）
_HIS_LABEL = (r"(?:(?:[订运快递保工罚回传货]?单|案件|报案|受理|申请|证件|护照|身份证|合同|会员|客户|学|工|卡|账|帐|病历|预约|参考|流水|票|档案|学籍|社保|医保|准考证)(?:编号|号码|号)|案号"
              r"|(?<![A-Za-z])(?i:(?:case|order|booking|policy|claim|reference|account|customer|membership|member|passport|application|invoice|ticket)[ ](?:number|no\.?|id|ref)(?![A-Za-z])))")
_HIS_NUMBER = re.compile(_HIS_LABEL + _IS + r"[\"'「“(]?$")
_PATCH = re.compile(r"更新|补丁|安装|装不上|卸载|微软|(?i:windows|microsoft|update|patch|hotfix|install|rollup)")
# 英国的 share code（九个字，三个一组）、签证申请的 GWF 号，订座码：→ 编号（_references）
_REFERENCE = re.compile(r"(?:(?i:share[ -]?codes?)|分享码|共享码)" + _IS + r"(?P<share>(?=[A-Za-z0-9 -]*[0-9])[A-Za-z0-9]{3}[ -]?[A-Za-z0-9]{3}[ -]?[A-Za-z0-9]{3})(?![A-Za-z0-9])"
                        r"|(?<![A-Za-z0-9-])(?P<alone>(?=[WRS][A-Z0-9]{2} [A-Z0-9]{3} )(?=[A-Z0-9 ]*[0-9][A-Z0-9 ]*[0-9])[WRS][A-Z0-9]{2} [A-Z0-9]{3} [A-Z0-9]{3})(?![A-Za-z0-9-])"
                        r"|(?<![A-Za-z0-9])(?P<gwf>(?i:gwf)[ -]?[0-9]{6,12})(?![A-Za-z0-9])"
                        r"|(?:订座码|订座号|订座编码|预订[号码]|确认号|PNR|(?i:(?:booking|reservation)[ ](?:reference|ref|code|number)|confirmation[ ](?:number|code)|record[ ]locator))" + _IS
                        + r"(?P<seat>(?=[A-Za-z0-9]*[0-9]|[A-Z]{5,8}(?![A-Za-z]))[A-Za-z0-9]{5,8})(?![A-Za-z0-9-])")
# 旁边写着房间、室、门牌的：→ 地址
_ROOM_NO = re.compile(r"(?:房间号?|房号|室号|门牌号?|(?<![A-Za-z])(?i:room|rm|flat|unit|apt)\.?)" + _IS + r"(?P<v>[A-Za-z]-?[0-9]{2,4}[A-Za-z]?|[0-9]{1,2}-[0-9]{2,4})(?![A-Za-z0-9-])"
                      r"|(?<![A-Za-z0-9-])(?P<w>[A-Za-z]-?[0-9]{2,4}|[0-9]{1,2}-[0-9]{2,4})(?=[ ]?(?:室|房(?![间子])))")
# 前面写着是他的单号的（_HIS_LABEL），后面的一整个（「单号 GB 4471-2019」）
_HIS_VALUE = re.compile(_HIS_LABEL + _IS + r"(?P<v>(?:[A-Za-z]{1,6}(?:[ ]|-|/)?)?(?=[A-Za-z0-9/-]*[0-9]{3})[A-Za-z0-9]+(?:[/-][A-Za-z0-9]+)*(?:[ ][0-9]{2,8}(?![0-9A-Za-z/年月日-]|[.,][0-9]|[ ]?(?:[元块万个件天分号位]|小时)))*)(?![A-Za-z0-9])")
_NUM_REST = re.compile(r"(?<=[0-9])(?:\.[0-9]+|(?<![0-9]{4}),[0-9]{3}(?![0-9]))+")          # 一个数的后半截：小数点、千分号后面的
# 单位名的缩写也可能是这几个字母（BS、EN、SP）：前后写着是编号的照换；不然要长得像标准号（「BS-EN-12464-1」「GB-2312-80」）
_STANDARD = re.compile(r"(?:(?:BS|EN|DIN|GB|SP|UL|JIS)(?:" + _DASH + r"|/|(?=[0-9])))+[0-9]{3,5}(?:" + _DASH + r"[0-9]{1,2})?(?:[-:]" + r"(?:19|20)[0-9]{2})?")
_NOT_CODE_BEFORE = re.compile(r"(?:型号|机型|版本号?|固件|标准号?|规范|漏洞(?:编号)?|错误(?:编号|码)|(?<![A-Za-z])(?i:model|version|standard|release|build|branch|error|chapter|figure|table)"
                              r"(?:[ ](?i:number|no\.?|code))?)[ \t:=#是为(「“\"'\[]*$")
# 前面、后面写着这是一个编号
_CODE_LABEL_ZH = (r"编号|编码|单号|号码|案号|文号|案件号?|案子|受理号|申请号|参考号?|订单号?|工单号?|保单号?|合同号?|档案号?|学号|工号|卡号|证号|票号|报案号?|赔案号?|理赔号?"
                  r"|回执号?|凭证号?|批次号?|流水号|会员号|客户号|病历号|预约号|登记号|备案号|许可证?号?|罚单号?")
_CODE_LABEL_EN = (r"ref(?:erence|s)?|case|application|claim|policy|booking|invoice|ticket|permit|licen[cs]e|certificate|account|appointment|patient|enquiry|complaint"
                  r"|membership|customer|student|tenancy|contract|receipt|docket|dossier|matter|order|consignment")
_CODE_BEFORE = re.compile(r"(?:(?:" + _CODE_LABEL_ZH + r")|(?<![A-Za-z])(?<![Ii]n )(?<![Uu]se )(?<![Tt]est )(?<![Ss]pecial )(?i:" + _CODE_LABEL_EN + r")(?:['’]s)?|(?<![A-Za-z])(?i:no\.|number|nr\.)|№)"
                          r"(?:[ \t]*(?:(?i:number|numbers|no|id|code|is|was|ref(?:erence)?)(?![A-Za-z])|编号|号码?|是|为|填|写)|[ \t]*[:.=#(「“\"'\[*|)」]|[ \t]*\n)*[ \t]*$")
_CODE_AFTER = re.compile(r"[ ]?[)」”\"'\]]?[ ]?(?:[(（][ ]?)?(?:这|那)?[个张份笔件]?[ ]?(?:的)?(?:号?案件|案子|编号|单号|参考号|受理号|案号|保单|报案|赔案"
                         r"|(?i:(?:is|was|as)[ ](?:your|our|the|my)[ ](?:" + _CODE_LABEL_EN + r")|ref(?:erence)?)(?![A-Za-z]))")
_CODE_HEADS = set("ref inv case clm pol ord tkt pcn".split())          # 打头的几个字母自己就写着是编号（「REF-4471」「INV-0386」）
_MONTHS = set("jan feb mar apr may jun jul aug sep sept oct nov dec mon tue wed thu fri sat sun fy ay q h".split())


def _date_like(nums: list[str]) -> bool:
    """一串数字段是年、年月、月年、学年、年月日、日月年：不当编号。"""
    year = lambda n: len(n) == 4 and n[:2] in ("19", "20")      # noqa: E731
    small = lambda n, most: len(n) <= 2 and 1 <= int(n) <= most      # noqa: E731
    if len(nums) == 3:
        return year(nums[0]) and small(nums[1], 12) and small(nums[2], 31) or year(nums[2]) and small(nums[0], 31) and small(nums[1], 31)
    if len(nums) == 2:
        a, b = nums
        return year(a) and (small(b, 12) or len(b) == 2 and int(b) == (int(a) + 1) % 100 or year(b)) or small(a, 12) and year(b)
    return len(nums) == 1 and year(nums[0])


# ── 一句没有空格的话里，地名从哪个字开始（Pseudonymizer._name_start）──

# 碰到就停的词：动词、介词、代词、说明。宁可多带上前面一两个字，不许把名字切开
_STOP_WORDS = set("""快递 包裹 外卖 地址 住址 公司 朋友 同事 同学 家里 麻烦 今天 昨天 明天 前天 后天 上午 下午 晚上 早上 中午 现在 去年 今年 明年 上周 下周
收件人 收货人 寄件人 收货 收件 寄件 送货 附近 旁边 对面 隔壁 客户 房子 老家 老板 房东 中介 我们 你们 他们 她们 咱们 自己 大家 这个 那个 这些 那些 哪个 每个
整个 几个 一个 两个 这里 那里 就是 还是 或者 可以 已经 没有 因为 所以 如果 但是 时候 老小区 新小区 买了 大小 青年 单身 学生 职工 员工 人才 住宅 安置 普通
高档 新建 在建 同一 其他 别的 有些 一些 全部 所有 正在 开始 准备 打算 需要 学校 酒店 商务 商业 办公 宿舍 物业 通知 业主 保安 师傅 司机""".split())
_STOP_CHARS = set("在住到的了是我你他她它们这那哪给把放寄送搬拿取找说问看逛买卖该本每各某至")       # 紧挨着「路」「花园」也停
_STOP_LATER = set("和与及同家于从去往来回进出过就也都又还有没让叫请租借收发约隔离见向对跟为被将经")       # 名字里有的（「和平路」「颐和花园」）：名字已经有两个字了才停
_STOP_ENDS = set("在住到的了是给至往去进于过")       # 「放在」「家住」「搬进」「位于」
_AFTER_PLACE = set("在到于是往址了")             # 这些字后面紧跟着的「来」「放」是名字的头一个字：「在来广营西路」「在放鹤洲路」
_STREET_PART = re.compile(r"[东西南北中环][一二三四五六七八九十]?$|^[一二三四五六七八九十]+$")       # 「中山东一路」的「东一」：不算名字本身
_NOT_NAMES = re.compile(r"(?:" + "|".join(sorted(open_names.simplest({*"大小老新旧本该同各全整", *_STOP_WORDS}), key=len, reverse=True)) + ")*")       # 「学生公寓」「老小区」：不是小区名
_NOT_ROADS = re.compile(r"(?:[这那哪一两几每整半]条小?|高速公)[路街巷]$")


@lru_cache(maxsize=1)
def _words() -> dict[str, float]:
    """jionlp 自带的词频表（27 万词，idf：越常用越小）。直接读文件，不加载 jionlp。"""
    path = Path(importlib.util.find_spec("jionlp").submodule_search_locations[0]) / "dictionary" / "idf.txt"
    with path.open(encoding="utf-8") as f:
        rows = (line.rstrip("\n").split("\t") for line in f)
        return {w: float(v) for w, v in rows if len(w) <= 8 and all(map(_han, w))}


@lru_cache(maxsize=4096)
def _parse(run: str) -> tuple[float, tuple[str, ...]]:
    """一串汉字分成词：各个词的 idf 加起来最小的分法（不认识的单个字算 20），和这个和。"""
    words, best = _words(), [(0.0, 0)]
    for i in range(1, len(run) + 1):
        best.append(min((best[j][0] + words.get(run[j:i], 20.0), j) for j in range(max(0, i - 8), i)
                        if i - j == 1 or run[j:i] in words))
    out, i = [], len(run)
    while i:
        out.append(run[best[i][1]:i])
        i = best[i][1]
    return best[-1][0], tuple(reversed(out))


def _segment(run: str) -> tuple[str, ...]:
    return _parse(run)[1]


@lru_cache(maxsize=1)
def _dept_unlisted() -> list[str]:
    """分词的词典里没有的部门、产品的叫法（「小程序」），长的在前。"""
    return sorted(_DEPT - _words().keys(), key=len, reverse=True)


def _dept(text: str) -> int:
    """text 开头（紧挨着公司、机构的代号）是部门、小组、产品的叫法（_DEPT）：几个字；不是：0。按分词看，最多看三个词：
    叫法自己成一段（「客服中心」可以连着几个），或者是一段的尾、前面是一个词（「研发部」「测试组」「心内科」「体检中心」「眼科」）；单个字的
    「部组处科」前面要有修饰的词（「后端」「组」分开的、「后端」「组组长」）。别的修饰的词只能是城市和部门常用的字眼
    （_DEPT_FIELDS，「杭州分公司」「研发中心」「技术支持团队」）：「挂号心内科」「最近部门调整」「加入团队」不并。词典里没有的叫法（「小程序」）照字头认。「科学家」「部署」「组织」这样一个词的一部分不算。"""
    m = _HAN_RUN.match(text)
    if not m:
        return 0
    run, words = m.group()[:12], _words()
    if e := next((e for e in _dept_unlisted() if run.startswith(e)), None):
        return len(e)
    at = best = 0
    mods: list[str] = []                 # 还没接上叫法的修饰词
    for w in _segment(run)[:3]:
        if w in _DEPT or len(w) == 2 and w[1] == "科" or any(w.endswith(e) and len(w) - len(e) >= 2 and w[:-len(e)] in words for e in _DEPT_ENDS):
            if any(key(x) not in CITY_KEYS and not any(x.startswith(f) or x.endswith(f) for f in _DEPT_FIELDS) for x in mods):
                break
            best, mods = at + len(w), []
        elif w in _DEPT_CHARS or mods and w[0] in _DEPT_CHARS and w[1:] in words:
            if not mods:
                break
            if len(w) > 1:
                return at + 1
            best, mods = at + 1, []
        elif len(w) < 2 or w not in words or w in _STOP_WORDS or w in _NOT_MODIFIERS:
            break
        else:
            mods.append(w)
        at += len(w)
    return best


def _admin(text: str) -> int:
    """text 开头（紧挨着地名的代号）是县、区、乡、镇、村这些（_ADMIN_ZH）：几个字；不是：0。只看第一个词：自己成一段，
    或者是这一段的头、剩下的是一个常用的词（「县政府」）；「县城」「区别」「镇上」「村民」这样一个词的一部分不算，「村委会」
    （剩下的「委会」不是常用的词）也不拆。"""
    m = _HAN_RUN.match(text)
    if not m:
        return 0
    w = _segment(m.group()[:12])[0]
    if w in _ADMIN_ZH:
        return len(w)
    return next((len(e) for e in _ADMIN_ZH if w.startswith(e) and len(w) - len(e) >= 2 and _words().get(w[len(e):], 99) < 9.5), 0)


_COMMON_IDF = 8.5             # 词频表里比这常用的词（idf 更小：「和平」6.7、「新华」7.4）是普通的词，不当地名的简称


def _place_short(v: str) -> list[str]:
    """列的地名去掉县、乡、镇、村、街道、小区、花园这些（「临桂县」→「临桂」、「龙潭乡」→「龙潭」、「青山湖街道」→「青山湖」、
    「晨曦花园」→「晨曦」）；剩下不到两个字的、是常用词（「和平乡」的「和平」）、公开的名字（「新华镇」的「新华」）不要。"""
    m = re.fullmatch(r"(?P<x>[一-鿿]{2,4})(?:[县乡镇村苑]|街道|社区|小区|花园|家园|新村|公寓|大厦)", normalize(v).strip())
    return [m["x"]] if m and _words().get(m["x"], 99) >= _COMMON_IDF and not public(m["x"]) and not common(m["x"]) else []


def _han_pinyin(x: str, least: int) -> list[str]:
    """几个汉字的拼音（连写、小写，多音字各种读法，最多 16 种），至少 least 个字母；公开的名字没有。"""
    if public(x):
        return []
    return [s for s in dict.fromkeys("".join(c) for c in islice(product(*map(_syllables, x)), 16)) if len(s) >= least]


def _place_pinyin(v: str) -> list[str]:
    """汉字地名的拼音（「石城县」→ shicheng，「临桂」→ lingui）：县、区、市、乡、镇、村不算；2–4 个字，不是公开的名字。"""
    m = re.fullmatch(r"(?P<x>[一-鿿]{2,4}?)[县区市乡镇村]?", key(v))
    return _han_pinyin(m["x"], 4) if m else []


@lru_cache(maxsize=1)
def _pos() -> dict[str, str]:
    """jiojio 自带的词性词表（dictionary/<词性>.txt，每行「词 tab 概率 tab 次数」），只读 _ORG_POS 那几类：词 → 词性。不加载 jiojio 的模型。"""
    base = Path(importlib.util.find_spec("jiojio").submodule_search_locations[0]) / "dictionary"
    out: dict[str, str] = {}
    for tag in _ORG_POS:
        with (base / f"{tag}.txt").open(encoding="utf-8") as f:
            for line in f:
                out.setdefault(line.split("\t")[0], tag)
    return out


def _org_word(w: str, first: bool) -> bool:
    """单位名里的一段（多字的词）：泛称、指代、动词这些不是名字（_ORG_NOT_NAME、_STOP_WORDS、词性）。挨着尾巴的那一段（first）可以是常用的词
    （「阳光幼儿园」的「阳光」），动词只有不常用的才算（「启航」）；再往前的要是不常用的词（idf 不小于 _COMMON_IDF）或者城市（「杭州启岚」）。"""
    words, tag = _words(), _pos().get(w)
    if (w in _ORG_NOT_NAME or w in _STOP_WORDS or w in _NOT_MODIFIERS or w[0] in _ORG_EDGE_CHARS or w[-1] in _ORG_EDGE_CHARS
            or tag and not (first and tag in ("v", "vi") and words.get(w, 99) >= 9.5)):
        return False                       # 「订个」「去过」：头尾是虚字（_ORG_EDGE_CHARS）
    return first or words.get(w, 99) >= _COMMON_IDF or key(w) in CITY_KEYS


def _org_core(units: list[str]) -> bool:
    """名字那一截里有没有不常用、不是公开名字的一段（「青藤」「启岚」）：都是常用词、城市的（「阳光」「杭州」）不算单位名。"""
    return any(_words().get(u, 99) >= _COMMON_IDF and not public(u) and not common(u) for u in units)


_IN_EN_WORD = frozenset(string.ascii_letters + string.digits + "'’&._-")


def _back(text: str, end: int, words: int = 1, glued: bool = False) -> int:
    """text[:end] 末尾的几个英文词（中间、最后各有一个空格，再后面可以断一行）从哪里开始；末尾没有空格的是 end，glued 的不要求。
    往回看的式子（末尾是 $ 的）从这里找起，不从整段的开头找：一段里有几千处的时候，每一处都从头找就太慢。"""
    i = end - (text[end - 1:end] == "\n")
    if not glued and text[i - 1:i] != " ":
        return end
    for _ in range(words):
        i -= text[i - 1:i] == " "
        while i and text[i - 1] in _IN_EN_WORD:
            i -= 1
    return i


def _zh_org_name(text: str, end: int) -> int:
    """text[:end] 末尾的单位名的名字那一截从哪里开始（_orgs）：往前按分词一段一段看（_org_word），连着的几个单字合成一段（不认识的名字被分成
    单字：「启」「岚」「新」「蕾」「爱」「福」），碰到虚字（_ORG_STOP_CHARS：「约」「仁和」）就停，最多 8 个字。
    挨着尾巴的「和」只在和前面一个字单独成名字时算（「安和」，前面是虚字或者句首）。名字里要有 _org_core 认的一段；名字本身是带尾巴的单位名的，照它自己的名字算。没有名字返回 end。"""
    last = end - (text[end - 1:end] == "\n")          # 名字和尾巴中间断了行（「青藤\n诊所」）
    a = last
    while a > max(0, last - 12) and _han(text[a - 1]):
        a -= 1
    if a == last:
        return end
    units: list[str] = []
    single = False                       # units[0] 是不是几个单字合成的
    segs = _segment(text[a:last])
    for w in reversed(segs):
        if sum(map(len, units)) + len(w) > 8:
            break
        if len(w) == 1:
            if w in _ORG_STOP_CHARS and not (w == "和" and not units):
                break
            if single:
                units[0] = w + units[0]
            else:
                units.insert(0, w)
            single = True
            continue
        if units == ["和"] or not _org_word(w, not units):
            break                          # 「电影院和健身房」：一个词后面单独的「和」是连词
        units.insert(0, w)
        single = False
    if single and (cut := max((k for k in range(2, len(units[0]) + 1) if units[0][:k] in _ORG_NOT_NAME), default=0)):
        units[0] = units[0][cut:]          # 单字拼成的一段打头是动词（「登」「入」「学校」）：去掉
        units = [u for u in units if u]
    name = "".join(units)
    if segs[-1] == "和" and (len(name) != 2 or last > 2 and _han(text[last - 3]) and text[last - 3] not in _ORG_STOP_CHARS):
        return end                         # 「会员号和健身房」的「和」是连词；「约安和诊所」的「安和」是名字
    if (inner := _ORG_TAIL_ZH.search(name)) and inner.end() == len(name) and _zh_org_name(name, inner.start()) == inner.start():
        return end                         # 名字本身是一个单位，它的名字不算（「浙江大学附属医院」的「浙江大学」）
    return last - len(name) if len(name) >= 2 and _org_core(units) else end


_HAN_RUN = re.compile(r"[一-鿿]+")
_CITY_ZH = re.compile("|".join(sorted((c for c in CITIES if _HAN_RUN.fullmatch(c) and c not in LOCAL_TOO), key=len, reverse=True)))
_CITY_COUNTY = re.compile(r"(?:(?![区县市镇乡省])[一-鿿]){2,3}市(?![场民政口集区中立一二三第医])|[一-鿿]{2,9}自治州")     # 「昆山市」
# 省市后面剩下的只是「东路」「花园」「大学」「东站」这样的：省市是名字的一部分，不分开
_NO_NAME = re.compile(r"(?:[东西南北中环一二三四五六七八九十]{0,3}|[一-鿿])(?:路|街(?![口道])|大街|大道|道|巷|弄|胡同|花园|小区|苑|公寓|新村|家园|大厦|广场|公园|大学|学院|中学|小学|医院|银行|饭店"
                      r"|酒店|宾馆|车站|火车站|高铁站|机场|新?区|县|(?:里|站|镇|乡|村|湾|山|湖|桥|港)(?![一-鿿]))|[一-鿿](?![一-鿿])")
_AREA_NEXT = re.compile(r"[一-鿿]{1,2}([一-鿿])[区县]")


def _city_prefix(v: str) -> int:
    """一个中文地址开头的省、市（「浙江省杭州市」「上海」）到第几个字为止；没有是 0。路名、楼名里的不算（「南京东路」「苏州花园」）。"""
    at = 0
    while m := _CITY_ZH.match(v, at) or _CITY_COUNTY.match(v, at):
        city, rest = m.group(), _HAN_RUN.match(v, m.end())
        if not _CITY_ZH.fullmatch(city) and city[-1] == "市" and (city[-2] in _NOT_CITY or any(c in _ADDR_STOP for c in city)):
            break
        if rest and city[-1] not in "市省":
            area = _AREA_NEXT.match(rest.group())
            if not (area and area[1] not in _NOT_DISTRICT) and _NO_NAME.match(rest.group()):
                break
            word = _segment(city + rest.group()[:8])[0]
            if 0 < len(word) - len(city) < 3 and word[len(city):] not in CITIES:         # 「朝阳门外」「大理石」：不是城市
                break
        at = m.end() + len(v[m.end():]) - len(v[m.end():].lstrip(" "))
    return at


_POSTCODE_OUT = r"[A-Z]{1,2}[0-9][A-Z0-9]?(?:[ ]?[0-9][A-Z]{2})?"
_CITY_EN = re.compile(r"(?P<whole>^(?:[0-9]{4,6}[ ])?)?(?<![A-Za-zÀ-ɏ])(?P<city>[A-Za-zÀ-ɏ][A-Za-zÀ-ɏ '’-]*[A-Za-zÀ-ɏ])(?=(?:[ ]+(?:" + _POSTCODE_OUT + r"|[0-9]{4,6}))?[ ]*$)")
_STREET_END = re.compile(r"(?:(?<![A-Za-z])" + _STREET_EN + r"|" + _FLAT + r")\.?[ ]+$")


def _cities(v: str) -> list[tuple[int, int]]:
    """列的地址里哪几处是省、市、国家：逗号隔开的一段一段看，中文的在开头，英文的占一整段（后面可以有邮编）、或者跟在路名后面。"""
    out = []
    for part in re.finditer(r"[^,;\n、|/()]+", v):
        a, b = part.span()
        if n := _city_prefix(part.group()):
            out.append((a, a + n))
            a += n
        while a < b and v[a] == " ":
            a += 1
        if not (m := _CITY_EN.search(v[a:b])):
            continue
        words = [a + m.start("city") + w.start() for w in re.finditer(r"[A-Za-zÀ-ɏ]+(?:['’-][A-Za-zÀ-ɏ]+)*", m["city"])]
        for at in words:
            city = v[at:a + m.end("city")]
            # 打头的一段可能是收件人（「Victoria, 14 Alder Lane」）：和人名同一个写法的不算城市
            if (_made_of(key(city), _OPEN_CITIES) or open_names.place(city, sure=part.start() > 0) and open_names.plain(city) not in open_names.LOCAL) and (m["whole"] is not None and at == words[0] or _STREET_END.search(v[a:at])):
                out.append((at, a + m.end("city")))
                break
    return out


def _label_end(v: str) -> int:
    """列的号码前面的说明到第几个字为止（「会员卡号 6021」「Policy no. HX 4471」）。没有是 0；说明里夹着可能是名字的字
    （「青石科技工号 GX-2214」）、光是一个公开的名字（「LEGO 60107」）也是 0：整个换。"""
    at = end = 0                                    # end：到这里为止，最后一个词是说明
    while m := _LABEL_BIT.match(v, at):
        at = m.end()
        if m["en"]:
            if m["en"].lower() in _LABEL_EN:
                end = at
            elif key(m["en"]) not in PUBLIC_KEYS:
                break
            continue
        run, i = m["zh"], 0
        while i < len(run) and not _PLATE.match(v, m.start("zh") + i):
            n = next((n for n in range(min(8, len(run) - i), 0, -1)
                      if run[i:i + n] in _LABEL_ZH or n > 1 and key(run[i:i + n]) in NOT_CITIES), 0)
            if not n:
                return 0
            if run[i:i + n] in _LABEL_ZH:
                end = m.start("zh") + i + n
            i += n
        if i < len(run):
            break
    while end and end < len(v) and v[end] in " \t:#./,'\"-":
        end += 1
    return end if end < len(v) else 0


_ADDR_LABEL = re.compile(r"(?:(?:收货|收件|寄件|退货|家庭|公司|单位|通讯|联系|详细|办公|注册|户籍|现)*(?:地址|住址|地点)"
                         r"|(?i:(?:(?:home|delivery|shipping|billing|postal)[ ])?address|location))[ ]*:?[ ]*")


def _pieces(cat: str, v: str) -> list[tuple[str, int, int]]:
    """本地模型列的一处里要换代号的是哪几截：（类别，开始，结束）。地址、地点：省市、前面的「收货地址：」留在外面，前后各是一截；号码：前面的说明留在外面。"""
    if cat in NUMBERS:
        return [(cat, _label_end(v), len(v))]
    if cat not in WHOLE:
        return [(cat, 0, len(v))]
    start = m.end() if (m := _ADDR_LABEL.match(v)) and m.end() < len(v) else 0
    cities, out = [(start + x, start + y) for x, y in _cities(v[start:])], []
    for a, b in zip([start, *(y for _, y in cities)], [*(x for x, _ in cities), len(v)]):
        while a < b and v[a] in " \t\n,;、|/·.-":
            a += 1
        while a < b and v[b - 1] in " \t\n,;、|/·-":
            b -= 1
        if key(v[a:b]):
            out.append(("邮编" if _POSTCODE.fullmatch(v[a:b]) else cat, a, b))
    return out


def _beside_codes(cat: str, v: str) -> list[str]:
    """再看一遍列的名字里夹着代号的（「<公司1>塔城分部」「Maisie <人物1>」）：露着的那几截，当同一类的名字再列一次。太短的、
    本身是一个平常的词的（「<公司1>的会议室」）不列；是说明、公开的名字的，_listing 会去掉。"""
    bits = (re.sub(r"^(?:[^\w]|[的和与跟及])+|[^\w]+$", "", b) for b in CODE_RE.sub("\n", v).split("\n"))
    return [b for b in bits if len(key(b)) >= (2 if _han(b[:1]) else 3) and re.search(r"[^\W\d_]", b) and _words().get(b, 99) >= 9.5 and not (b.isascii() and _en_common(b.lower()) and b.islower())]


def _short(v: str) -> bool:
    """很短的号码（「12」「A07」），或者写得像日期的（20240917）：只看它自己分不出是不是号码，要看前后的字（_numbered）。"""
    k = key(v)
    return bool(re.fullmatch(r"[0-9]{1,4}|[0-9a-z]{1,3}|(?:19|20)[0-9]{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])", k))


def _numbered(text: str, a: int, b: int) -> bool:
    """text[a:b] 这个很短的号码，这一处是不是真的当号码用：「桌号 12」是，「一共 12 个人」「12 点」「12-12」不是。"""
    k, before, after = key(text[a:b]), text[max(0, a - 40):a], text[b:b + 10]
    if _IS_NUMBER.search(before):
        return not re.match(r":[0-9]|[-/][0-9]{1,2}[-/]", after)
    if re.fullmatch("[0-9]{3,4}", k):          # 和 2041 一样看：认不出是数量、金额的都换；「197.40」里的一截不算
        return not (re.search(r"[0-9][.:,]$", before) or re.match(r"[.:,][0-9]", after)) and _number_here(text, a, b)
    return not _COUNTED.match(after) and bool(_NAMES_NUMBER.search(before) or not k.isdigit())


# 本机模型列成号码、又像日期、金额、年份的一串（只有数字和 . , : / -）。模型说了是号码：这一处认得出是年份、数量、金额的才留（_number_here）；
# 整个是一个日期、时刻的（_WHOLE_DATE）反过来，前面写明是号的才换：_NO_SURE
_LOOSE_NUM = re.compile(r"[0-9]+(?:[.,:/-][0-9]+)*")
_NO_SURE = re.compile(r"(?:(?<![0-9一二三四五六七八九十几每哪第讯月挂信])(?<![0-9] )号码?|编号|(?:订座|取[件票货]|预约|确认|会员|参考|识别|核销)码|分机|内线|尾号"
                      r"|(?<![A-Za-z])(?i:sort[ -]?code|s/c|ref(?:erence)?|(?:number|numbers)|no\.|a/c|acct|extn?|extension|id)|(?<=[_-])(?i:no|num|nr|code))" + _NO_END)
_ONE_TIME = (r"(?:(?:19|20)[0-9]{2}[-/.](?:1[0-2]|0?[1-9])[-/.](?:3[01]|[12][0-9]|0?[1-9])|(?:3[01]|[12][0-9]|0?[1-9])[-/.](?:1[0-2]|0?[1-9])[-/.](?:19|20)[0-9]{2}"
             r"|(?:1[0-2]|0?[1-9])[./](?:3[01]|[12][0-9]|0?[1-9])|(?:2[0-3]|[01]?[0-9]):[0-5][0-9](?::[0-5][0-9])?)")
_WHOLE_DATE = re.compile(f"{_ONE_TIME}(?:-{_ONE_TIME})?")
_YEARS = re.compile(r"(?:19|20)[0-9]{2}(?:[-/](?:(?:19|20)[0-9]{2}|[0-9]{2}))?")
_YEAR_AFTER = re.compile(r"[ ]?(?:年|届|级|学年|款|s(?![A-Za-z])|(?i:season|edition|election|olympics|world[ ]cup|census|tax[ ]year|financial[ ]year|fiscal[ ]year)(?![A-Za-z])|[-–—~至到][ ]?(?:19|20)[0-9]{2}[ ]?(?:年|届|级|学年))")
_SAID_IS = r"(?:[ \t:=|\"'「“(]|是|为|了|(?i:(?<![A-Za-z])(?:is|was|were|are|of|about|around|only)(?![A-Za-z])))*$"          # 年份、金额的名称和数之间
_YEAR_BEFORE = re.compile(r"(?:(?:年份|年度|年级|生于|建于|成立于|始于|写于|出版于|毕业于)|(?<![A-Za-z])(?i:years?|born|founded|established|est\.|copyright|vintage|fy)|©)" + _SAID_IS
                          + r"|(?<![A-Za-z])(?i:since|as[ ]of|between|by|until|till|before|after|during|circa|(?<!call )(?<!calls )(?<!text )(?<!texts )(?<!message )(?<!sms )from|(?:early|late|mid|end[ ]of|start[ ]of|beginning[ ]of|class[ ]of|spring|summer|autumn|fall|winter|q[1-4])"
                          r"|(?<!type )(?<!typed )(?<!key )(?<!keyed )(?<!punch )(?<!punched )(?<!put )(?<!dial )(?<!enter )(?<!tap )in"
                          r"|(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?,?(?:[ ][0-9]{1,2}(?:st|nd|rd|th)?,?)?|(?:19|20)[0-9]{2}[ ](?:to|and|or))[ ]$|(?:19|20)[0-9]{2}[ ]?[-–—~至到/][ ]?$|(?<![0-9A-Za-z/-])(?:1[0-2]|0?[1-9])/$")
_AT_DOOR = re.compile(r"[门柜房室箱桌床]|车位|分机|内线|(?<![A-Za-z])(?i:lockers?|rooms?|gates?|doors?|units?|flats?|box|bay|desk|seat|table|extension|ext|parcels?|packages?|keys?|cupboards?|cabinets?|drawers?|shelf|bin)(?![A-Za-z])")          # 「locker in 2041」：说的是柜子
_MEASURED = re.compile(r"[ ]?(?:个(?!性)|元(?![旦宵])|块|万(?![达一能])|[亿岁倍]|千(?!万别)|百(?!度)|辆|份(?!额)|瓶|杯|盒(?!马)|斤|吨|页|篇|股(?!东)|亩|[镑刀欧]|厘米|毫米|公[里斤]|英[镑尺里寸]|美元|港币|[日韩]元|卢比|[大千]卡(?!车)|卡路里|平[米方]|小时|分钟|人次|字节|粉丝|播放|阅读(?!室)|评论|%"
                       r"|(?:人|位|条|件|张|本|套|只|台|间|所|包|题|章|节|课|道|段|句|字|步|次|天|周|月|日|分|秒|时|度|米|克|成|期|起|票|笔|通|封|头|升|平|点|折|多)(?:(?![一-鿿])|(?=左右|以[上下内外]))"
                       r"|位(?=用户|客人|同学|老师|员工|顾客|读者)|条(?=记录|消息|评论|数据|信息|新闻|短信)|件(?=商品|衣服|事)|张(?=票|纸|图|照片|截图|海报|发票|表)|本(?=书|册|杂志)|台(?=电脑|手机|机器|设备|服务器)|间(?=房|屋|办公室|教室)|家(?=店|公司|企业|门店|餐厅|银行|医院)"
                       r"|所(?=学校|大学|医院)|人(?=参加|报名|到场|来|在|的)|次(?=播放|访问|点击|下载|登录)|天(?=[前后内里了没])|笔(?=交易|账|钱|订单|转账)|户(?=人家|居民|家庭)|门(?=课|考试|语言)|字(?=的|左右|以[内上])|米(?=[高长宽深远]|障碍|跑|赛)|度(?=转弯|角|旋转)|多(?=[个人元块条次年万名家])"
                       r"|(?i:kg|grams?|mg|ml|km|cm|mm|gb|mb|tb|kb|ms|mah|kw|hz|khz|mhz|ghz|px|fps|rpm|mph|ft|lbs?|sq|pcs|usd|gbp|eur|rmb|cny|hkd|pounds?|quid|dollars?|euros?|bucks|pence|people|days?|hours?|minutes?|mins?|years?|months?|weeks?|seconds?|secs?|users?|views?|messages|emails|tests|rows?|records?|items?|times|steps"
                       r"|words|characters|chars|bytes|tokens|downloads|followers|students|copies|lines|files|pages|points|shares|likes|votes|visitors|kcal|calories|metres|meters|(?-i:miles)|feet|litres|square|pieces|percent)(?![A-Za-z]))|(?i:[mgwv])(?![A-Za-z])")          # 「200g」；「locker 2041 W」的 W 不是
# 后面写着它是一个号、一间房、一个柜子
_NUMBER_AFTER = re.compile(r"[ ]?(?:号(?![召称])|室(?![内外])|房(?![价产贷租])|柜|桌|床|单元|车位|分机|包[间厢]|门[口禁]|[楼层栋幢班组](?!数))")
_AMOUNT_SAID = re.compile(r"(?:金额|[单总原售现均]?价格?|[合小总]计|[应实]付|(?<![托对])付|(?<![棉雪])花|(?<!折)扣|罚款?|(?<![公提上递移转])交|(?<![签验查回接代没])收|转[账了给]|(?<!词)汇|欠|(?<!理)赔|充值|报销|消费|收入|支出|预算|成本|利润|营收|存款|费用?|[押定订奖佣]金|余额|[房租]租|租金|工资|薪水|月薪|年薪|税额?"
                          r"|到期日?|日期|时间|评分|分数|得分|汇率|利率|比例|平均|便宜|[还只就]剩|[涨降]到|销量|数量|人数|次数|总数|体重|身高|体温|温度"
                          r"|(?<![A-Za-z])(?i:amount|total|subtotal|sum|price|paid|pay|costs?(?:[ ](?:me|us|him|her|them))?|fee|fees|salary|rent|deposit|balance|budget|spent|spend|charged|refunded|bill(?=[ ](?:is|was|of|comes))|tax|income|revenue|worth|earned|owes?|owed|due|date"
                          r"|count|quantity|qty|score|rate|ratio|rating|averaged?|avg|weight|height|temperature|population))" + _SAID_IS)
_COUNT_BEFORE = re.compile(r"(?:[¥￥$£€]|一共|总共|(?<!公)共|(?<![预签合])约|大概|满|超过?|(?<!附)近|[¥￥$£€][ ]?[0-9][0-9.,]*[ ]?(?:和|跟|与|及|或|、|到|至|[-–—~+/]|(?i:and|or|to)))[ ]?$|(?i:(?<![A-Za-z])(?:about|over|under|nearly|almost|roughly|approximately|approx\.?|total[ ]of|up[ ]to|at[ ]least|more[ ]than|less[ ]than|fewer[ ]than|exactly|usd|gbp|eur|rmb|cny|hkd))[ ]?$")


def _number_here(text: str, a: int, b: int) -> bool:
    """本机模型列成号码的 text[a:b] 像日期、金额、年份，这一处是不是当号码换。它已经说了是号码：这一处认得出是年份（「2041 年」「since 2041」，前面没有门、柜、房）、
    数量（后面有量词、单位）、金额（有币种、写着价格）的才留，别的都换（「| 会员 | 2041 |」「拨 2041 转人工」）。多换一个年份，回答差一点；少换一个号，号就出去了。
    整个是日期、时刻的（「2026-12-31」「14:22」）：写明是号的才换（「The gate number is 18:05」）。「版本号」「型号」后面的不是他的号。"""
    v, before, after = text[a:b], text[max(0, a - 40):a], text[b:b + 24]
    if (public := _NOT_CODE_BEFORE.search(before)) and not public.group().lower().startswith("table") or _MEASURED.match(after):
        return False
    if _WHOLE_DATE.fullmatch(v):
        return bool(_NO_SURE.search(before))
    if _NUMBER_AFTER.match(after):
        return True
    here = re.split(r"[\n,;。!?]", before)[-1]
    if _YEARS.fullmatch(v) and (_YEAR_AFTER.match(after) or _YEAR_BEFORE.search(before) and not _AT_DOOR.search(here)):
        return False
    return not (_COUNT_BEFORE.search(before) or _AMOUNT_SAID.search(before))


def luhn_ok(s: str) -> bool:
    digits = [int(c) for c in s if c in "0123456789"]
    total = sum(d if i % 2 == 0 else (d * 2 - 9 if d > 4 else d * 2) for i, d in enumerate(reversed(digits)))
    return total % 10 == 0


def iban_ok(s: str) -> bool:
    s = re.sub("[ -]", "", s)
    n = "".join(str(int(c, 36)) for c in s[4:] + s[:4])
    return int(n) % 97 == 1


def _digits(s: str) -> str:
    return re.sub(r"[^0-9]", "", s)


def _a_street(m: re.Match) -> bool:
    """_ADDR_EN 认出来的是不是一条路：每个词都大写开头的是；小写的，不能有 _NOT_STREET 里的词，路的叫法是平常的词的（way、hill）还要有一个不平常的词。"""
    words = m["words"].split()
    if all(w[0].isupper() for w in words) and m["kind"][0].isupper():
        return True
    low = [w.lower().strip("'’.-") for w in words]
    return not _NOT_STREET.intersection(low) and (m["kind"].lower() in _SURE_STREETS or not all(map(_en_common, low)))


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


_GROUPED = ("证件", "银行卡", "银行账户", "电话")


@lru_cache(maxsize=4)
def _num_runs(text: str) -> Callable[[int, int], list[tuple[int, int]]]:
    return _near([m.span() for m in _NUM.finditer(text)])


def _cut_run(text: str, a: int, b: int) -> bool:
    """text[a:b] 是一串分组的数字（中间隔着空格、横杠）里的几组：卡号、电话的规则不认它，整串留给「长数字」换成一个代号（「长数字」也认得出那一串才让）。"""
    return ((bool(_IN_RUN.search(text, max(0, a - 2), a)) or bool(re.match(r"[ -][0-9]", text[b:b + 2])))
            and any(x <= a and b <= y for x, y in _num_runs(text)(a, b)))


def _unwrap(s: str) -> tuple[int, str]:
    """号码外面的括号不算号码：「(+44 7911 223344)」整个括着的、只有一半的去掉；「(021)12345678」留着。返回（去掉了前面几个字，号码）。"""
    if s.count(")") > s.count("("):
        return 0, s.removesuffix(")")
    if s[0] == "(" and (s.count("(") > s.count(")") or s.find(")") == len(s) - 1):
        return 1, s[1:].removesuffix(")") if s.count("(") == s.count(")") else s[1:]
    return 0, s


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
    """公开的网站：整个主机对得上，或者它前面只加了网站自己起的那几段（SITE_PARTS）。别的子域名可能是哪个人哪家单位的。"""
    h = host.lower()
    if h.removeprefix("www.") in PUBLIC_HOSTS or any(h == z or h.endswith("." + z) for z in OWN_ZONES):
        return True
    parts = h.split(".")
    return any(".".join(parts[i:]) in PUBLIC_DOMAINS and all(x in SITE_PARTS for x in parts[:i]) for i in range(len(parts) - 1))


# ───────────── 换的办法 ─────────────

Piece = tuple[str, bool]                              # （文字，换过了、不再动）
Finder = Callable[[str], Iterator[tuple[int, int, str]]]


class _Coded(str):
    """换上去的一个代号；was：它换掉的那几个字。旁边的零头并进来时（_absorb、_units、_tails、_longer）照这几个字拼，不照代号的真值：
    「Kingston」用的是「Kingston Council」的代号，「Kingston College」是 Kingston 加 College。"""
    was: str

    def __new__(cls, code: str, was: str):
        self = super().__new__(cls, code)
        self.was = was
        return self


def _sub(ps: list[Piece], find: Finder) -> list[Piece]:
    out: list[Piece] = []
    for text, done in ps:
        if done:
            out.append((text, True))
            continue
        at = 0
        for start, end, new in find(text):
            out += [(text[at:start], False), (_Coded(new, text[start:end]), True)]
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
    said: str = ""            # 折叠以前的写法：文里的一处和它是不是同一个真值，照 identity 比（空的：就是 s）
    exact: tuple[tuple[str, _Form], ...] = ()      # shared 的：照原样写着的几种写法各是谁：「Li Na」「Lina」是两个人
    shared: bool = False      # 几个人、几家单位都有的写法（两个人都叫「小张」）：不知道说的是谁，自己一个代号，换回原来的写法（exact 里有的照它）
    digits: bool = False      # 号码：只看数字，两边不能再是数字
    short: bool = False       # 很短的号码：看前后的字，真当号码用的那几处才算（_numbered）
    loose: bool = False       # 像日期、金额、年份的号码：看这一处是不是（_number_here）
    first: bool = False       # 词典里写的：和别的名字抢同一个地方时先给它
    part: bool = False        # 认得的人的名（明远、mingyuan、sarah）：是不是他、占到哪里看前后的字（_own_word、_whole_en）
    family: frozenset[str] = frozenset()      # part 的：认得的人的英文、拼音的姓
    cased: bool = False       # 首字母大写的英文的公司、机构、地方名（Willow、Green Lane）：小写的英文句子里的小写写法不算（_in_prose）
    word: bool = False        # 地名去掉县乡镇村、单位名去掉尾巴的简称（临桂、明德）：在它那串汉字里自己成一段才算（_own_word；「龙潭虎穴」里的不算）
    gaps: dict[int, set[str]] = field(default_factory=dict)    # 这个写法自己带的分隔符：第几个字前面，哪几个
    derived: bool = False     # 从一家单位、一个地方、一个项目的名字推出来的（简称、拼音、别的叫法），他和模型都没写过
    capital: bool = False     # 整个由平常的词拼成的英文人名（Will Young、Rich Page）：小写的平常话（「the will young people make」）不算
    asked: bool = False       # 和平常的词同形的人名（_two_ways）：独立成词的那几处（_a_word）不在这里换，一处一处问（Pseudonymizer.spots）；
                              # 后面粘着数字的用户名（like88）、中间有大写的（LiKe）不是平常的词，照换


class _Forms(list):
    """一组写法，按头两个字建索引：_hits 只试折叠后的文字里出现了头两个字的那些（词典有几千条时不用每段都试一遍），次序和原来一样。
    建好以后不再往里加。"""

    def candidates(self, f: str) -> list[_Form]:
        if "_index" not in self.__dict__:
            self._index: dict[str, list[tuple[int, _Form]]] = {}
            for i, form in enumerate(self):
                self._index.setdefault(form.s[:2], []).append((i, form))
        grams = {f[k:k + 2] for k in range(len(f) - 1)} | set(f)
        found = [x for g in grams if g in self._index for x in self._index[g]]
        return [form for _, form in sorted(found, key=lambda t: t[0])]

    def hits(self, text: str) -> list[tuple[int, int, _Form]]:
        """_hits 在 text 里找到的几处。规则一处一处地问同一段文字：记着上一段的，不重找。"""
        if "_last" not in self.__dict__ or self._last[0] != text:
            found = _search(text, self)
            self._last = (text, found, _near(found))
        return self._last[1]

    def around(self, text: str, a: int, b: int) -> list[tuple[int, int, _Form]]:
        """hits(text) 里和 text[a:b] 搭着、挨着的那几处。"""
        self.hits(text)
        return self._last[2](a, b)

    def places(self) -> set:
        if "_places" not in self.__dict__:
            self._places = _places_of(self)
        return self._places


_SURNAMES = set("赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜戚谢邹喻柏水窦章云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳"
                "唐罗薛伍余米贝姚孟顾尹江钟傅邓邱熊谭贾夏石田史龙叶黎易武戴莫汪毛程丁宋郭林高梁崔段侯邵万覃赖龚洪温翁耿关焦庄卢董杜阮纪舒屈项祝"
                "徐胡黄曾萧肖汤白刘廖雷康牛樊邢路安常乐倪殷毕郝齐伏"
                "蔡陆贺闫庞颜翟申欧柯童凌霍涂盛祁蒙鲍滕饶牟缪娄岑晏臧卞姬栾隋佘邝鞠荆郁胥谌冼蔺阚")
_NAME_STARTS = _SURNAMES | set("小老阿")
_ALL_SURNAMES = _SURNAMES | set("于时佟阎单查辛简尚车聂岳燕冉桑桂苟仇甄裴蒲敖冷卓蓝闵柴瞿阳骆游艾景詹解应宗宣邬包左吉乔符封芮储靳巫班仲伊宫宁"
                                 "付文兰甘梅季谷曲管房穆芦麦党卜席边商刁沙荣寇丛虞巩池麻苑迟谈匡惠冀原栗楚鄢粟楼屠漆")       # 连不常见的：标签、词典已经说了是人名


def _joined(text: str, at: list[int], form: _Form) -> bool:
    """折叠时丢掉了分隔符，隔着分隔符的两个汉字算不算连着（at：这个写法每个字在原文里的位置）。写法自己带的分隔符算。
    隔着空格的算（认字认出来的「张 薇」）；两个字的名字，空格前那个字左边连着姓、「小」「老」的不算：那是另一个名字的结尾
    （「陈静 静安寺」里没有静静）。隔着标点的，左边还连着汉字的看 _spelled_out（「张薇（薇薇）」里的「薇（薇」、「李雷、雷军」里的「雷、雷」不算，
    「面试官是张/薇」里的算）。英文、数字两边不能连着同一类字（见 _hits），不会从词中间劈开，隔着什么都算。"""
    before = text[at[0] - 1] if at[0] else ""
    for k in range(1, len(at)):
        gap = set(text[at[k - 1] + 1:at[k]]) - form.gaps.get(k, set())
        if not gap or not (_han(form.s[k - 1]) and _han(form.s[k])):
            continue
        if gap <= set(" \t·・•") or (len(form.s) > 2 and gap <= set(" \t\n-_")):
            if len(form.s) == 2 and before in _NAME_STARTS:
                return False
        elif _han(before) and not _spelled_out(text, at):
            return False
    return True


def _spelled_out(text: str, at: list[int]) -> bool:
    """左边连着汉字、中间夹着标点的名字，是不是一个名字拆开写的（资料里有话叫模型「每个字中间加斜杠」，它照做就写成「面试官是张/薇」）：
    三个字以上、每个字中间都夹着的是；不然看分词，头一段从它左边那串汉字的一个词开头起，末一段到右边那串的一个词末尾为止
    （「平安/静音」里没有安静），两个字的左边还不能连着姓、「小」「老」。"""
    if len(at) > 2 and all(b - a > 1 for a, b in zip(at, at[1:])):
        return True
    if len(at) == 2 and text[at[0] - 1] in _NAME_STARTS:
        return False
    a, b = at[0], at[-1] + 1
    first, last = a + 1, b - 1                        # 头一段的末尾、末一段的开头
    while first in at:
        first += 1
    while last - 1 in at:
        last -= 1
    x, y = a, b
    while x > max(0, a - 8) and _han(text[x - 1]):
        x -= 1
    while y < min(len(text), b + 8) and _han(text[y]):
        y += 1
    return a - x in accumulate(map(len, _segment(key(text[x:first])))) and b - last in accumulate(map(len, _segment(key(text[last:y]))))


def _han(c: str) -> bool:
    return "一" <= c <= "鿿"


def _ascii_alnum(c: str) -> bool:
    return c.isascii() and c.isalnum()


def _in_word(c: str) -> bool:
    return _ascii_alnum(c) or c == "_"


def _clash(edge: str, neighbor: str) -> bool:
    """边上的字和旁边的字连在一起（都是英文字母，或者都是数字）：不算这个词。"""
    return (edge.isdigit() and neighbor.isdigit()) or (edge.isascii() and edge.isalpha()
                                                       and neighbor.isascii() and neighbor.isalpha())


def _camel(text: str, i: int) -> bool:
    """text[i-1] 和 text[i] 中间是一个词的边界：小写字母后面紧跟着大写字母（认字时两个名字连在一起：「NairTom」「StreetLarkfield」）。"""
    return text[i - 1].islower() and text[i].isupper()


def _split_words(v: str) -> bool:
    """一个词的英文名字在文里被空白隔开，隔开的每一截都是英文常用词（「Fernhill」对「Fern hills」、「Roundhay」对「Round hay」）：
    是平常的几个词，不是这个名字。拼音写的名字（「Zhang San」）不看这个。"""
    parts = v.split()
    return len(parts) > 1 and all(_en_common(w) for w in parts)


def _plural(text: str, a: int, b: int, form: _Form) -> bool:
    """英文名字后面紧跟着复数的 s（「the Whitcombes」「Kestrels sprint」）：首字母大写、至少 4 个字母的名字才算，s 留在代号外面。"""
    return (text[b] == "s" and (b + 1 == len(text) or not text[b + 1].isalpha()) and len(form.s) >= 4 and form.s[-1].isalpha()
            and form.s[-1] != "s" and text[a].isupper())


def _same_kind(a: str, b: str) -> bool:
    return a == b or {a, b} == {"公司", "机构"}              # 本地模型分不清这两类


_PLACE_EN = {"town": "古镇 镇", "oldtown": "古镇", "village": "村", "county": "县", "district": "区", "township": "乡", "road": "路",
             "street": "街", "lake": "湖"}


@lru_cache(maxsize=4096)
def _pinyin_place(v: str) -> tuple[str, tuple[str, ...]] | None:
    """列的拼音写法的地名（「Xizhou Town」「Shaxi」）：（连写的拼音，汉字的后缀「古镇」「镇」）。不像拼音的（Didsbury）不算。"""
    words = normalize(v).split()
    if not words or not all(w.isascii() and w.isalpha() for w in words):
        return None
    tail = ()
    for n in (2, 1):
        if len(words) > n and key("".join(words[-n:])) in _PLACE_EN:
            tail, words = tuple(_PLACE_EN[key("".join(words[-n:]))].split()), words[:-n]
            break
    s = key("".join(words))
    return (s, tail) if len(s) >= 4 and _syllabled(s) else None


def _syllabled(s: str) -> bool:
    """整个是两个以上的拼音音节连着写的。一串有许多种切法（「zhua」「zhu a」），每个位置只往后看一次；一个音节最多 6 个字母。"""
    ends: set[int] = set()
    for i in range(len(s)):
        if not i or i in ends:
            ends |= {j for j in range(i + 1, min(i + 6, len(s) if i else len(s) - 1) + 1) if _SYLLABLE.fullmatch(s, i, j)}
    return len(s) in ends


def _sounds_like(run: str, i: int, s: str) -> int:
    """run[i:] 开头几个字的读音连起来正好是 s：到第几个字为止；对不上是 0。"""
    def go(k: int, at: int) -> int:
        if at == len(s):
            return k
        return next((r for p in (_syllables(run[k]) if k < len(run) else ()) if s.startswith(p, at) and (r := go(k + 1, at + len(p)))), 0)
    return go(i, 0)


_GLUE = set("了的着过是在和与就也都还又把被给让吗呢吧啊么个这那我你他她它们")


def _places_of(forms: list[_Form]) -> set:
    return {(p, f.cat, f.name, f.also) for f in forms if f.cat in ("地点", "地址") and (p := _pinyin_place(f.name))}


def _sounds(text: str, forms: list[_Form]) -> list[_Form]:
    """拼音写的地名（列的是「Xizhou Town」）在文里写成汉字（「喜洲」「喜洲镇」）：按读音找出来，当成它的一种写法。城市、带虚字的
    （列了 Sale，「撒了」）不算。"""
    places = forms.places() if isinstance(forms, _Forms) else _places_of(forms)
    out = {}
    for m in re.finditer(r"[一-鿿]{2,}", text) if places else ():
        run = m.group()
        for (s, tail), cat, name, also in places:
            for i in range(len(run) - 1):
                if (j := _sounds_like(run, i, s)) - i >= 2 and not _GLUE.intersection(run[i:j]):
                    j += next((len(t) for t in tail if run.startswith(t, j)), 0)
                    if (run[i:j], name) not in out:
                        out[run[i:j], name] = None if public(run[i:j]) else _Form(key(run[i:j]), cat, name, also)
    return [f for f in out.values() if f]


_LOWER_BEFORE, _LOWER_AFTER = re.compile(r"(?<![A-Za-z])[A-Za-z]+ $"), re.compile(r" [a-z]+(?![A-Za-z])")
_LOWER_START, _LOWER_AFTER2 = re.compile(r"(?:^|[\n.!?] ?)$"), re.compile(r" [a-z]+ [a-z]+(?![A-Za-z])")


def _in_prose(text: str, a: int, b: int) -> bool:
    """text[a:b] 夹在小写的英文句子里：前面一个英文词、后面一个小写的词（「the willow tree」），或者在句首、后面两个小写的词
    （「willow tree in the garden」）。"""
    if _LOWER_BEFORE.search(text, _back(text, a), a):
        return bool(_LOWER_AFTER.match(text, b))
    return bool(_LOWER_START.search(text, max(0, a - 3), a) and _LOWER_AFTER2.match(text, b))


# 和英文名字粘在一起的字母、数字：下划线（项目名还有横线）后面接着字母、数字的才算粘着，「Emma_事例.pdf」的下划线不是名字的
_STUCK = {False: re.compile("(?:_*[A-Za-z0-9])*"), True: re.compile("(?:(?:_*|-)[A-Za-z0-9])*")}
_THINGS = ("公司", "机构", "地点", "地址", "项目", "账号", OTHER)     # 单位、地方、项目、群的名字：把词典里的名字包在里面的，长的赢


def _finds(text: str, forms: list[_Form]) -> list[tuple[int, int, _Form]]:
    """各种写法出现在哪几处，抢同一个地方的都在（_hits）。英文、数字开头结尾的写法，旁边不能再连着同一类字（小写字母紧跟着大写字母的地方算隔开，见 _camel；
    名字后面复数的 s 留在外面，见 _plural）；英文名字嵌在用户名里（zhangsan88、limingzhou_1990），整个词换掉。不跨过标点去配（见 _joined）。"""
    f, idx = fold(text)
    found = []
    for form in [*(forms.candidates(f) if isinstance(forms, _Forms) else forms), *_sounds(text, forms)]:
        at = f.find(form.s)
        while at >= 0:
            chars = idx[at:at + len(form.s)]
            a, b = chars[0], chars[-1] + 1
            at = f.find(form.s, at + 1)
            if text[b:b + 1] == ")" and text.count("(", a, b) > text.count(")", a, b):
                b += 1                     # 写法里的括号只开没合（「青栎发货群(8)」）：右括号一起
            if not form.digits and not _joined(text, chars, form):
                continue
            camel_a = a > 0 and _ascii_alnum(form.s[0]) and _clash(form.s[0], text[a - 1])
            camel_b = b < len(text) and _ascii_alnum(form.s[-1]) and _clash(form.s[-1], text[b])
            if camel_a and not _camel(text, a) or camel_b and not (_camel(text, b) or _plural(text, a, b, form)):
                continue
            if not _number_here(text, a, b) if form.loose else form.short and not _numbered(text, a, b):
                continue
            if not form.gaps and not _han(form.name[:1]) and _ascii_alnum(form.s[0]) and _split_words(text[a:b]):
                continue
            if form.cased and text[a].islower() and _in_prose(text, a, b):
                continue
            if form.word and not _own_word(text, a, b):
                continue
            if form.capital and text[a].islower() and (" " in text[a:b] or form.s in NAME_WORDS) or form.asked and _a_word(text, a, b) and not _LOGIN.match(text, b) and not re.search("[a-z][A-Z]", text[a:b]):
                continue
            if form.part and _han(form.s[0]):
                if b - a != len(form.s) or not _own_word(text, a, b, 8):
                    continue
                if (y := _kind_after(text, a, b)) > b:
                    form = replace(form, cat=OTHER, part=False, derived=True, shared=True)           # noqa: PLW2901
                a, b = _surname_before(text, a), y
            if form.digits and a > 0 and text[a - 1] == "+":
                a -= 1
            if form.cat == KEEP and (_ascii_alnum(form.s[0]) and a > 0 and _in_word(text[a - 1]) or _ascii_alnum(form.s[-1]) and b < len(text) and _in_word(text[b])):
                continue                          # 「不换」只管这几个字自己：「zotero_lihua88」整个是一个账号
            dash = form.cat == "项目"                 # 项目名、仓库名连着横线写（proj-larch、larch-api）：整个换
            if not form.digits and _ascii_alnum(form.s[0]) and not camel_a:
                a -= len(_STUCK[dash].match(text[:a][::-1]).group())
            if not form.digits and _ascii_alnum(form.s[-1]) and not camel_b:
                b = _STUCK[dash].match(text, b).end()
            if (form.part or form.cat in (ME, *PERSONS)) and _ascii_alnum(form.s[0]) and not form.digits:
                if form.part and _TITLED_BEFORE.search(text, max(0, a - 16), a):
                    form = replace(form, shared=True)           # noqa: PLW2901
                a, b = _whole_en(text, a, b, form.family, form.part or (form.first or not form.said) and text[a].isupper() and text[a:b].isalpha(), form.first)
            if form.derived and (span := _other_org(text, a, b, form)) != (a, b):
                (a, b), form = span, replace(form, cat=form.cat if _ANOTHER.search(text[a:span[1]]) else OTHER, shared=True, exact=())           # noqa: PLW2901
            found.append((a, b, form))
    return found


class _Room:
    """占了的地方，互不重叠，按先后排着：问一处占没占，只看它前后那两段。"""

    def __init__(self) -> None:
        self.at: list[tuple[int, int]] = []

    def take(self, a: int, b: int) -> bool:
        """[a, b) 还空着就占下。"""
        i = bisect_right(self.at, (a, b))
        if i and self.at[i - 1][1] > a or i < len(self.at) and self.at[i][0] < b:
            return False
        self.at.insert(i, (a, b))
        return True


def _near(spans: list[tuple]) -> Callable[[int, int], list[tuple]]:
    """spans（开始，结束，…）里和 [a, b] 搭着、挨着的那几段，次序不变：一段话里有几千处名字的时候，不用为每一处从头看到尾。"""
    order = sorted(range(len(spans)), key=lambda i: spans[i][0])
    starts, ends = [spans[i][0] for i in order], list(accumulate((spans[i][1] for i in order), max))          # ends：到这一段为止，最远的结束
    return lambda a, b: [spans[i] for i in sorted(order[bisect_left(ends, a):bisect_right(starts, b)]) if spans[i][1] >= a]


def _hits(text: str, forms: list[_Form]) -> list[tuple[int, int, _Form]]:
    """forms 里的写法在 text 里有哪几处（_search）。"""
    return forms.hits(text) if isinstance(forms, _Forms) else _search(text, forms)


def _search(text: str, forms: list[_Form]) -> list[tuple[int, int, _Form]]:
    """在折叠过的文字里找各种写法，映射回原文，不重叠：抢同一个地方时词典的先，其次长的先；长的把词典的整个包在里面的，长的先，
    用它自己的代号：单位、地方、项目、群的名字（_THINGS）不管里面是词典哪一节的、有几个（「<青栎>发货群」「<岚溪县>文化旅游局」都整个换），
    人名要里面只有一个、又不是「你」（「张薇薇」对词典的「薇薇」、「欧阳青梧」对词典里公司的「青梧」；「张薇李雷」各换各的，「老<你>」）。字咬在一起的，见 _bitten。"""
    found = _finds(text, forms)
    his = sorted((x, i) for i, (x, _, g) in enumerate(found) if g.first)          # 词典里写的在哪几处：（开始，第几个）
    for i, (a, b, form) in enumerate(found):
        if not form.first and not form.part:
            inside = [found[j][2] for j in sorted(j for _, j in his[bisect_left(his, (a, 0)):bisect_left(his, (b, 0))]) if found[j][1] <= b]
            if inside and (form.cat in _THINGS or len({g.name for g in inside}) == 1 and (inside[0].cat != ME or form.cat == ME)):
                found[i] = (a, b, replace(form, first=True))
                insort(his, (a, i))
    room = _Room()
    taken = [h for h in sorted(found, key=lambda h: (not h[2].first, -len(h[2].s), h[1] - h[0], h[0])) if room.take(h[0], h[1])]
    return _bitten(text, found, sorted(taken, key=lambda h: h[0]))


def _bitten(text: str, found: list[tuple[int, int, _Form]], taken: list[tuple[int, int, _Form]]) -> list[tuple[int, int, _Form]]:
    """两个名字的字咬在一起（「张明月饼店」里的张明月和明月饼店）：不知道说的是哪一个，从头到尾是一段，自己一个代号，不留露着的一截。
    「不换」的不并：放行只认整个对得上。taken 按先后排着。并成一段以后，和它搭着的那几个再看一遍，照 found 的次序。"""
    spans = {(a, b) for a, b, _ in taken}
    left = [h for h in found if h[2].cat != KEEP and h[:2] not in spans]
    starts, near = [t[0] for t in taken], _near([(a, b, i) for i, (a, b, _) in enumerate(left)])
    todo = list(range(len(left)))          # 还要看的是第几个：一个堆，每次拿最前的；waiting：在不在里面
    waiting = [True] * len(left)
    while todo:
        waiting[n := heappop(todo)] = False
        a, b, form = left[n]
        i, j = max(bisect_right(starts, a) - 1, 0), bisect_left(starts, b)
        i += i < j and taken[i][1] <= a
        over = taken[i:j]
        if any(x < a < y or x < b < y for x, y, _ in over) and any(c.isalnum() and not any(x <= k < y for x, y, _ in over) for k, c in enumerate(text[a:b], a)):
            forms = [form, *(t[2] for t in over)]
            cat = next((f.cat for f in forms if f.cat in _THINGS), next((f.cat for f in forms if f.cat not in ("", ME)), "姓名"))
            a, b = min(a, over[0][0]), max(b, over[-1][1])
            taken[i:j], starts[i:j] = [(a, b, _Form("", cat, "", (), shared=True, first=any(f.first for f in forms)))], [a]
            for *_, k in near(a, b):
                if not waiting[k]:
                    waiting[k] = True
                    heappush(todo, k)
    return taken


# 名、单位名的简称后面紧跟着这些：是另一家、另一个地方（「明远中学」，「启明证券」对「启明小学」的「启明」）
_ANOTHER = re.compile(r"(?:科技|教育|文化|奖|杯|湖|村|楼|站|市|中学|大学|小学|学校|学院|幼儿园|驾校|集团|公司|医院|诊所|口腔|牙科|齿科|眼科|大厦|花园|小区|广场|公园|酒店|宾馆|客栈|民宿|旅行社|餐厅|餐饮|食品|火锅|烧烤"
                      r"|烘焙|蛋糕|奶茶|茶馆|饼店|水果|生鲜|超市|书店|花店|花艺|琴行|瑜伽|健身|美发|美甲|医美|摄影|婚庆|宠物|眼镜|服饰|家居|家具|建材|橱柜|电器|家电|汽车|汽修|汽配|装饰|物业"
                      r"|药房|药业|医疗|生物|能源|控股|证券|银行|基金|期货|信托|保险|资本|地产|置业|房产|中介|传媒|影视|影业|印刷|图文|仓储|物流|速运|快运|速递|路|街|镇|县|桥)")


_ANOTHER_EN = set("house court hall road street lane park gardens square bridge cottage farm tower towers place wharf mill manor villa library museum church station arms tavern market arcade".split())


def _kind_after(text: str, a: int, b: int) -> int:
    """text[a:b]（名、单位名的简称）后面连着写的是另一家、另一个地方的（_ANOTHER），到哪里为止；不是的话是 b。照分词看：「明远路上说」的「路」不算。"""
    if not (m := _ANOTHER.match(text, b)):
        return b
    y = b
    while y < min(len(text), b + 8) and _han(text[y]):
        y += 1
    return m.end() if m.end() - b in accumulate(map(len, _segment(key(text[b:y])))) else b


def _other_org(text: str, a: int, b: int, form: _Form) -> tuple[int, int]:
    """推出来的简称（text[a:b]）旁边连着写的，说明说的是另一家、另一个人（「启明证券」对「启明小学」的「启明」，「何思远」对「思远物业」的「思远」，
    「Angela Fenwick」对「Fenwick Hotel」的「Fenwick」）：连着的一起，占到哪里；不是的话就是 (a, b)。"""
    if _han(form.s[0]):
        y = _kind_after(text, a, b)
        return (_surname_before(text, a) if b - a == 2 else a), (b if key(form.name).startswith(key(text[a:y])) else y)
    if text[a].isupper():
        x = _name_before(text, a, b)
        a = x if x < a and not public(text[x:a].strip()) and not ((m := _TWO_BEFORE.search(text, max(0, a - 40), a)) and public(m["w"])) else a          # 「Kwik Fit Didsbury」：前面是一个牌子
        if (m := _NEXT_WORD.match(text, b)) and (m["w"].lower() in _ANOTHER_EN or _nameish(m["w"].lower()) and not public(m["w"])) and not key(form.name).startswith(key(text[a:m.end()])):
            b = m.end()
    return a, b


_COMPOUND = {"欧阳", "司马", "上官", "诸葛", "东方", "皇甫", "尉迟", "公孙", "慕容", "长孙", "宇文", "司徒", "夏侯", "令狐", "端木",
             "独孤", "南宫", "西门", "申屠", "轩辕", "澹台", "呼延", "百里", "东郭", "太史", "闻人", "赫连", "万俟", "钟离", "宗政",
             "濮阳", "淳于", "单于", "太叔", "仲孙", "司空", "司寇", "左丘", "拓跋", "第五"}


@lru_cache(maxsize=1 << 14)
def _syllables(ch: str) -> tuple[str, ...]:
    out = []
    for s in pinyin(ch, style=Style.NORMAL, heteronym=True)[0]:
        out.append(s)
        if "v" in s:                                    # 吕：lv、lu、lyu（Lü 折叠后是 lu）
            out += [s.replace("v", "u"), s.replace("v", "yu")]
    return tuple(dict.fromkeys(out))


@lru_cache(maxsize=1 << 14)
def pinyin_forms(name: str) -> tuple[str, ...]:
    """2–4 个汉字的名字的拼音：每个字的各种读音、姓在前和姓在后两种顺序（复姓算一个姓），连写、小写。"""
    chars = key(name)
    if not (2 <= len(chars) <= 4 and all("一" <= c <= "鿿" for c in chars)):
        return ()
    sur = 2 if len(chars) >= 3 and chars[:2] in _COMPOUND else 1
    out = []
    for combo in islice(product(*map(_syllables, chars)), 64):
        s, g = "".join(combo[:sur]), "".join(combo[sur:])
        out += [s + g, g + s]
    return tuple(dict.fromkeys(out))


_TITLE_EN, _TITLE_ZH = ("|".join(t for t in TITLES if t.isascii() is en) for en in (True, False))
_TITLED_EN = re.compile(r"(?i:" + _TITLE_EN + r")(?:\.[ ]?|[ ])(?P<v>.+)")
_TITLED_ZH = re.compile(r"(?:" + _TITLE_ZH + r")[ ]?(?P<v>.+)|(?P<w>.+?)[ ]?(?:" + _TITLE_ZH + r")")


@lru_cache(maxsize=1 << 15)
def _untitled(v: str) -> str | None:
    """去掉连着的称呼（「Mrs Grace Okafor」「李雷老师」「教练Tom」「Amy姐」）；没有称呼、去掉只剩一个姓的（「王老师」「Mrs Okafor」）返回 None。"""
    if m := _TITLED_EN.fullmatch(v):
        return m["v"] if " " in m["v"] else None
    if m := _TITLED_ZH.fullmatch(v) or _SUFFIXED_EN.fullmatch(v):
        rest = m["v"] or m["w"]
        return None if len(rest) == 1 or rest in _COMPOUND else rest
    return None


# 名字后面连着的家里人、身份的称呼（「子轩爸爸」「小萌外婆」「Tom的舅舅」）
_KIN_AFTER = re.compile(r"(?P<v>.+?)的?[ ]?(?:" + "|".join(sorted(
    {t for t in (*TITLES, *KIN) if len(t) > 1 and not t.isascii()} - {"我妈", "我爸", "老妈", "老爸"}, key=len, reverse=True)) + ")")


def _named_by(v: str) -> str | None:
    """列的人连着称呼：名字那一截（_untitled，再认名字后面的家里人、身份）；去掉只剩一个姓的（「Mr Y Jiang」也是）、
    没有称呼的：None。"""
    if bare := _untitled(v):
        return None if re.fullmatch(r"(?:[A-Z]\.?[ ])+[^ ]+", bare) else bare
    if m := _KIN_AFTER.fullmatch(v):
        rest = m["v"].strip()
        return None if len(key(rest)) < 2 or rest in _COMPOUND else rest
    return None


# 名字后面是这些：说的是他的家里人，是另一个人
_OF_SOMEONE = re.compile("(?:妈|爸|妈妈|爸爸|父亲|母亲|爷爷|奶奶|外公|外婆|姥姥|姥爷|公公|婆婆|岳父|岳母|老公|老婆|丈夫|妻子|太太|儿子|女儿|孩子|哥哥|姐姐|弟弟|妹妹|舅舅|舅妈|姑姑|姑父|表[哥姐弟妹]|堂[哥姐弟妹]|家人|家长)$")


def _title_off(cat: str, v: str) -> str | None:
    """词典里、记住的一个人连着称呼（「Amy老师」）：那个名字（_named_by）；剩下的是平常的词、公开的名字的（「数学老师」「楼下阿姨」「房东阿姨」）：None，整个算一个名字。"""
    bare = _named_by(normalize(v).strip()) if cat == ME or cat in PERSONS else None
    if not bare or open_name(bare, PERSONS[0]):
        return None
    common = _words().get(key(bare), 99) < 9.5 if _han(bare[0]) else " " not in bare and _en_common(bare.lower()) and bare.lower() not in PLAIN_NAMES | NAME_WORDS
    return None if common else bare


def _himself(cat: str, v: str) -> str:
    """词典里、记住的一个写法，去掉连着的称呼（_title_off）；说的是谁的家里人的不动。"""
    return v if _OF_SOMEONE.search(v) else _title_off(cat, v) or v


# ── 认得的人只写了一部分：只写名、姓加称呼（_parts、_calls）──

_ROLE_ZH = "|".join(sorted({t for t in (*TITLES, *KIN) if len(t) > 1 and not t.isascii()}
                           | set("主任 教授 校长 院长 处长 科长 局长 部长 博士 大夫 队长 店长 馆长 班长 组长 董事长 总经理 总监 主管 老板 老板娘 工程师 警官 法官 秘书 顾问 嫂子 大嫂 大伯 大哥 大姐 大叔 大妈 大爷 伯伯 伯父 伯母".split()),
                           key=len, reverse=True))
_SUFFIX_ZH = "总工哥姐叔姨伯嫂董导"           # 一个字的称呼：「张总」「桂芳姐」
_SYLLABLE = re.compile(r"(?:[zcs]h|[bpmfdtnlgkhjqxrzcsyw])?(?:i?[ao]ng|uang|[eiu]ng?|[iu]?ang?|u?en|iao|ao|ou|u?ai|[eu]i|iu|[iuv]e|ia|u[ao]|er|[aoeiuv])")
# 英文名后面接着一个大写开头的词：多半是姓（「Sarah Jones」是另一个人），连它一起换；这些词除外
_NOT_SURNAMES = set("""i i'm i'll i've i'd thanks thank you your you're we we're our us the this that these those there here please can could would will
shall should is are am was were do does did don't have has had it it's its just hope hoping how what when where why who which my me on in at if and or
but for to from with not no yes hi hello hey dear re fwd as by of so any all one a an he she they his her their let let's looking sorry see great good
monday tuesday wednesday thursday friday saturday sunday january february march april may june july august september october november december
online offline away busy edit profile settings reply forward send sent call message messages chat today yesterday tomorrow now new view open share
joined left added changed updated shared liked commented invited accepted declined pm gmt bst mr mrs ms miss dr prof""".split())
_FUNCTION = _NOT_SURNAMES - NAME_WORDS        # 太常见，没法一处一处问的：拼音的姓和它们同形（He、She、You、An）时，只在称呼、落款这种位置上认（_calls）
_LATIN = [chr(c) for c in (*range(0xC0, 0x250), *range(0x1E00, 0x1F00)) if chr(c).isalpha()]          # 带音标的字母
_BARE = str.maketrans({c: b.upper() if c.isupper() else b for c in _LATIN if len(b := _fold_char(c)) == 1})          # 去掉音标，大小写、长度不变（æ、ß 不动）
_UP, _LO = "A-Z" + "".join(c for c in _LATIN if c.isupper()), "a-z" + "".join(c for c in _LATIN if not c.isupper())
_AZ = _UP + _LO
_PARTICLES = "de|da|di|del|della|dos|das|du|van|von|der|den|la|le|al|el|bin|ibn|binti|ten|ter|thi"          # 姓前面的小词（「de Souza」）：不单独当名字
_FAMILY_FIRST = set("nguyen tran pham hoang huynh phan dang bui ngo duong truong trinh dinh".split())          # 越南人的姓，写在最前面
_NEXT_WORD = re.compile(rf"[ ](?:[A-HJ-Z]\.?[ ])?(?P<w>(?:(?:{_PARTICLES})[ ]){{0,3}}(?:(?:Mc|Mac|O['’]|D['’])?[{_UP}][{_LO}'’-]+|[{_UP}]{{2,}}))(?![{_AZ}0-9@])")
# 和平常的词同形的英文姓：跟在名后面、大写开头的才算（「Sarah Brown」）
_SURNAMES_EN = set("""brown green white black hall hill wood woods cook turner wright fox price khan ali campbell evans robinson thompson moore field fields rice ross cox day best little small
short sharp bush banks waters rivers brooks parks moss burns wells cole carr ford webb hunt gill mills barnes watts lamb wise power hughes singh bird boyle cross farmer gardner parsons""".split())
_LOW_NEXT = re.compile(r"[ ](?P<w>[a-z]+)(?![A-Za-z0-9@'’-])")
_HYPHEN_NEXT, _HYPHEN_BEFORE = re.compile(rf"-(?P<w>[{_AZ}][{_AZ}'’]+)(?![0-9@])"), re.compile(rf"(?<![{_AZ}0-9'’.@-])(?P<w>[{_AZ}][{_AZ}'’]+)-$")
_WORD_BEFORE = re.compile(rf"(?<![{_AZ}0-9'’.@-])(?P<w>[{_AZ}][{_AZ}'’]+)[ ]$")
_TWO_BEFORE = re.compile(rf"(?<![{_AZ}0-9'’.@-])(?P<w>[{_UP}][{_AZ}'’]+[ ][{_UP}][{_AZ}'’]+)[ ]$")
# 名字前面大写开头、却不是名字的词：打招呼的、叫家里人的、身份
_NOT_GIVEN = _NOT_SURNAMES - NAME_WORDS | set("""hiya heya howdy cheerio ciao hola bonjour hallo apologies oi goodnight xoxo congrats greetings btw fyi asap attn sadly luckily
fortunately emailing texting manager director boss coach teacher tutor agent chef host ceo cto cfo coo vp hr president chairman engineer uncle aunt auntie granny grandma grandpa nanny grandad mummy daddy cousin nephew niece landlord landlady""".split())
# 一句开头的 Will、May 后面跟着名字：再后面是汉字、标点、变了形的动词的，是一个人的名（「Will Lee is …」），不是「Will Lee come?」
_FINITE_NEXT = re.compile(r"(?:['’]s)?(?:[ ]?[一-鿿]|[ ](?:is|was|has|had|does|did|said|will|would|can|could|should|[a-z]+ed|[a-z]+s)(?![a-z])|[ ]?(?:[,.;:)]|\n|$))")
_WHEN_BEFORE = re.compile(r"(?:(?<![A-Za-z])(?i:in|on|since|last|next|this|by|until|till|from|of|during|early|late|mid)|[0-9](?:st|nd|rd|th)?)[ ]$")
# 单写的名前面有这些：说的是姓这个的另一个人（「Mr Lee」对 Lee Marsden）
_TITLED_BEFORE = re.compile(r"(?<![A-Za-z])(?:(?i:mr|mrs|dr|prof|mx|professor|doctor)|M[sS]|Miss|MISS|Sir|Madam|Lord|Lady|Judge|Captain|Officer|Sergeant|Detective"
                            r"|Inspector|Reverend|Rev)(?:\.[ ]?|[ ])(?:[A-Z]\.?[ ])?$")
_FAMILY_BEFORE = re.compile(rf"(?<![{_AZ}'’-])(?P<w>[{_AZ}][{_AZ}'’-]+)(?:,[ ]?|[ /])$")
_SUFFIXED_EN = re.compile(rf"(?P<v>[{_AZ}][{_AZ}'’. -]*[{_AZ}])[ ]?[{_SUFFIX_ZH}]")          # 「Amy姐」
_INITIAL = re.compile(r"[ ][A-HJ-Z](?![A-Za-z'’])\.?")


def _surname_len(v: str) -> int:
    """汉字的名字里姓占几个字；打头的不是姓：0。"""
    return 2 if v[:2] in _COMPOUND and len(v) > 2 else int(v[0] in _ALL_SURNAMES)


@lru_cache(maxsize=1)
def _pinyin_surnames() -> set[str]:
    return {"".join(c) for s in (*_ALL_SURNAMES, *_COMPOUND) for c in product(*map(_syllables, s))}


def _surname_titled(v: str) -> str | None:
    """「张总」「欧阳老师」这样姓连着称呼的：那个姓；不是：None。"""
    n = _surname_len(v)
    return v[:n] if n and re.fullmatch(f"{_ROLE_ZH}|[{_SUFFIX_ZH}]", v[n:]) else None


def _halves(w: str) -> list[str]:
    """名、姓用横线连着的（emma-jane、dubois-laurent）：整个和每一半。"""
    return [w, *(x for x in w.split("-") if len(x) > 1)] if "-" in w else [w]


def _parts(v: str) -> tuple[list[str], list[str]]:
    """一个人名拆成（姓的写法，名的写法），小写、去掉音标：张明远 → ([张, zhang], [明远, mingyuan])，Zoë J. Whitfield → ([whitfield], [zoe])，
    David 张 → ([张, zhang], [david])。姓后面接着写中间的名（Ana Lucia Moura → ([moura, lucia], [ana])）：单写的时候和姓一样，不知道说的是谁。
    名、姓用横线连着的，头一半的名也是他（Emma-Jane Smith → ([smith, jane], [emma-jane, emma])），别的半截和姓一样。
    「Tony 张总」和「Tony 张」一样。「Mr Stone」「J. Stone」只有姓；不像人名的、张总这样的都是空的。"""
    v = normalize(v).translate(_BARE).strip()
    if (m := _TITLED_EN.fullmatch(v)) and re.fullmatch(rf"[{_AZ}][{_AZ}'’-]+", m["v"]):
        return [m["v"].lower()], []
    v = _untitled(v) or v
    if re.fullmatch(r"[一-鿿]{2,4}", v):
        v = key(v)
        n = _surname_len(v)
        if not n or _surname_titled(v):
            return [], []
        return tuple([x, *dict.fromkeys("".join(c) for c in islice(product(*map(_syllables, x)), 64))] for x in (v[:n], v[n:]))
    if m := re.fullmatch(rf"(?P<en>[{_AZ}][{_AZ}'’-]+)[ ]?(?P<zh>[一-鿿]{{1,6}})|(?P<zh2>[一-鿿]{{1,6}})[ ]?(?P<en2>[{_AZ}][{_AZ}'’-]+)", v):
        (en, *half), zh = _halves((m["en"] or m["en2"]).lower()), key(m["zh"] or m["zh2"])          # 「David 张」「David 张明远」
        zh = _surname_titled(zh) or zh
        if zh in _ALL_SURNAMES or zh in _COMPOUND:
            return [zh, *dict.fromkeys("".join(c) for c in product(*map(_syllables, zh))), *half[1:]], [en, *half[:1]]
        family, names = _parts(zh)
        return ([*family, *half[1:]], [en, *half[:1], *names]) if family else ([], [])
    if not re.fullmatch(rf"[{_AZ}][{_AZ}'’-]*(?:(?:[ ]|\.[ ]?)[{_AZ}][{_AZ}'’-]*){{1,5}}", v):
        return [], []
    words, small = [w for w in _words_en(v) if len(w) > 1], _PARTICLES.split("|")                # 缩写的名（J.）不算
    if not words or re.fullmatch(_TITLE_EN, words[0], re.I) or len(words) > 4 and any(w[0].islower() and w not in small for w in v.split()):          # 「the lady at the front desk」
        return [], []
    if len(words) == 1:
        return words, []
    if words[0] in _pinyin_surnames() and all(map(_pinyin, words[1:])) and (len(words) > 2 or words[1] not in _pinyin_surnames()):
        return [words[0]], ["".join(words[1:])]                # ZHANG MINGYUAN
    first, last = (words[-1], words[0]) if words[0] in _FAMILY_FIRST else (words[0], words[-1])
    (first, *half), last = _halves(first), _halves(last)
    return [*last, *(x for w in words[1:-1] if w not in small for x in _halves(w)), *half[1:]], [first, *half[:1]]


def _pinyin(w: str) -> bool:
    return bool(re.fullmatch(f"(?:{_SYLLABLE.pattern}){{1,3}}", w))


def _ordinary(name: str, surnames: list[str]) -> bool:
    """名本身是平常的词（建国、文明）、只有一个音节的拼音（Lei、Ming；Ben Smith 的 Ben 不是拼音）、he、you 这样的词：只在称呼、落款这种位置上
    才算是他。和平常的英文词同形的（May、Will）不在这里认，一处一处问（_two_ways）。"""
    if _han(name[0]):
        return len(name) < 2 or public(name) or _words().get(name, 99) < 9.5
    return len(name) < 3 or name in _FUNCTION or public(name) or bool(_SYLLABLE.fullmatch(name) and _pinyin(surnames[-1]))


def _two_ways(w: str) -> bool:
    """这个英文词（小写的）既能当人名、又是平常的词：全文里每一处是不是人，都问本机模型（Pseudonymizer.spots）。"""
    return w in NAME_WORDS or w.isalpha() and len(w) > 2 and _en_common(w) and w not in _FUNCTION and w not in PLAIN_NAMES


def _own_word(text: str, a: int, b: int, most: float = 99) -> bool:
    """text[a:b] 在它那串汉字里是不是自己成一段：「找明远吃饭」里的明远是，「光明远大」里的、「提高老师待遇」里的高老师不是。
    most：它自己最多算多少（_parse 的数），越小越容易算。"""
    x, y = a, b
    while x > max(0, a - 8) and _han(text[x - 1]):
        x -= 1
    while y < min(len(text), b + 8) and _han(text[y]):
        y += 1
    left, own, right, run = (_parse(key(t))[0] for t in (text[x:a], text[a:b], text[b:y], text[x:y]))
    return left + min(own, most) + right <= run + 0.01


def _surname_before(text: str, a: int) -> int:
    """名的前面单独一个字是姓：是同名的另一个人（「李明远」对张明远），连姓一起。"""
    run = re.search(r"[一-鿿]*$", text[max(0, a - 8):a]).group()
    last = _segment(key(run))[-1] if run else ""
    return a - len(last) if last in _COMPOUND or (last in _SURNAMES and last != "祝") else a


def _words_en(v: str) -> list[str]:
    """里面的英文词，小写、去掉音标。"""
    return [_bare_en(w) for w in re.findall(rf"[{_AZ}][{_AZ}'’-]*", v)]


def _bare_en(w: str) -> str:
    """一个英文词拿去对名单的样子：小写、去掉音标。"""
    return w.translate(_BARE).lower().replace("’", "'")


def _nameish(w: str) -> bool:
    """连在认得的人旁边的一个词（小写的）像不像名字：不是常用词，或者常拿来当名字、是拼音的姓。"""
    return w not in _NOT_GIVEN and (not _en_common(w) and (not public(w) or key(w) in CITY_KEYS) or w in PLAIN_NAMES or w in NAME_WORDS or w in _pinyin_surnames())


def _name_before(text: str, a: int, b: int) -> int:
    """认得的人单写的名、姓（text[a:b]）前面连着的别的名字从哪里开始（「Kim Lee」）；没有就是 a。句首大写的平常词（「Dear Lee」「Thanks Lee」）不算；
    前面还有小写的英文词的，不是句首，大写就算。小写的只认常见的名（「kim lee」）。"""
    m = _WORD_BEFORE.search(text, max(0, a - 24), a)
    if not m or (w := m["w"].lower()) in _NOT_GIVEN or w in _EN_LEAD:
        return a
    if m["w"][0].islower():
        return m.start() if w in PLAIN_NAMES and text[a].islower() else a
    if w in _NOT_SURNAMES:                                                   # May、Will、April
        return m.start() if _FINITE_NEXT.match(text, b) and not _WHEN_BEFORE.search(text, max(0, m.start() - 8), m.start()) else a
    return m.start() if _nameish(w) or not public(w) and re.search(r"[a-z][ ]$", text[max(0, m.start() - 2):m.start()]) else a


def _namesakes(text: str, forms: _Forms) -> Iterator[tuple[str, str]]:
    """汉字的名、简称前面连着一个姓的：（名，连着姓的），「陈晓月」对「李晓月」的「晓月」、对「晓月科技」的「晓月」。只拿来看这个名是不是还有别人也有，
    所以不管它在那串汉字里是不是自己成一段。"""
    text = simplified(text)
    for form in forms.candidates(fold(text)[0]):
        if (form.part or form.derived) and len(form.s) > 1 and _han(form.s[0]):
            at = text.find(form.s)
            while at >= 0:
                if (x := _surname_before(text, at)) < at:
                    yield form.s, text[x:at + len(form.s)]
                at = text.find(form.s, at + 1)


def _whole_en(text: str, a: int, b: int, family: frozenset[str], single: bool = True, sure: bool = False) -> tuple[int, int]:
    """英文、拼音的名、姓（text[a:b]）旁边还连着别的名字：是另一个人，连着的一起（「Sarah Jones」「Kim Lee」「LINA CHEN」「Lee-Ann」「Li Mingyuan」）。
    姓在前的（「Thornton, Emma J.」）只认 family 里的姓。single 是假的（名和姓都写全了）：只看用横线连着的（「Angela Chen-Wu」）。
    sure：他在词典里就只写了这一个词，后面的平常词（「Claude Code」）不算。"""
    joined = lambda m: m and (_nameish(w := m["w"].lower()) and m["w"][0].isupper() and text[a].isupper() or w in PLAIN_NAMES)      # noqa: E731
    if joined(m := _HYPHEN_NEXT.match(text, b)):
        b = m.end()
    if joined(m := _HYPHEN_BEFORE.search(text, max(0, a - 24), a)):
        a = m.start()
    if not single:
        return a, b
    for _ in range(2):
        if (m := _NEXT_WORD.match(text, b)) and (w := m["w"].lower()) not in _NOT_SURNAMES and (not sure or _nameish(w)) or text[a].islower() and (m := _LOW_NEXT.match(text, b)) and m["w"] in PLAIN_NAMES:
            b = m.end()
    if (m := _WORD_BEFORE.search(text, max(0, a - 20), a)) and m["w"][0].isupper() and m["w"].lower() in _pinyin_surnames() and _pinyin(key(text[a:b])):
        a = m.start()
    elif (m := _FAMILY_BEFORE.search(text, max(0, a - 24), a)) and (w := _bare_en(m["w"])) in family and (m["w"][0].isupper() or not _en_common(w)):
        a = m.start()
        if m := _INITIAL.match(text, b):
            b = m.end()
    else:
        for _ in range(2):
            a = _name_before(text, a, b)
    return a, b


_HELLO = r"(?:(?<![A-Za-z])(?i:dear|hi|hello|hey|good[ ](?:morning|afternoon|evening)|attn:?)|亲爱的|尊敬的|[你您]好|嗨|哈喽|谢谢|感谢|@)[ ]?"
_THANKS = r"(?<![A-Za-z])(?i:hi|hello|hey|morning|afternoon|evening|thanks|thank[ ]you|cheers|sorry|congratulations|welcome(?:[ ]back)?|bye|love(?=,))[ ,]+"
_KISS = r"(?:[xX]{1,6}|xoxo)"                                                   # 英国人落款爱加的「Grace x」
_SIGN = (r"(?:(?:(?i:regards|wishes|best|sincerely|faithfully|truly|(?:thanks|thank[ ]you)(?:[ ](?:so[ ]much|very[ ]much|again|a[ ]lot))?|cheers|love|yours"
         r"|take[ ]care|(?:speak|talk|see[ ]you)[ ]soon|(?:see|miss|love)[ ]you)|祝好|此致|敬礼|谢谢|敬上|[爱想]你的?)[ ]*[,.!]*[ ]*\n\s*"
         r"|(?:^|\n)[ ]*[-—–]{1,2}[ ]*)")
_TO_YOU = r"(?=[ ]?(?:[你您请]|[,:!][ ]?(?:[你您请]|麻烦|(?i:you|your|can|could|please|would|are|do|did|have)(?![a-z]))))"
_TITLE = r"(?<![A-Za-z])(?i:" + _TITLE_EN + r")\.?[ ]"


def _any(words: Iterable[str]) -> str:
    return "(?:" + ("|".join(re.escape(w).replace("'", "['’]") for w in sorted(set(words), key=len, reverse=True)) or "(?!)") + ")"


@lru_cache(maxsize=1024)
def _calls(given: tuple[str, ...], surnames: tuple[str, ...]) -> list[re.Pattern]:
    """称呼、落款这种位置上的名和姓：v 是换掉的那一段（「陈阿姨」「小张」「M. Zhang」连称呼一起；Mr、Dr 留在外面）。
    和平常的英文词同形的不在这里认（_two_ways）。"""
    given, surnames = (tuple(w for w in ws if not _two_ways(w)) for ws in (given, surnames))
    zh, zh_sur = [w for w in given if _han(w[0]) and len(w) > 1], [w for w in surnames if _han(w[0])]
    en, en_sur = [w for w in (*given, *surnames) if not _han(w[0])], [w for w in surnames if not _han(w[0])]
    short = [w for w in (*given, *surnames) if _han(w[0]) and len(w) == 1]
    name = rf"(?:(?i:{_any(en)})(?![A-Za-z])|{_any(zh)}(?=[你您]|[^一-鿿]|$))"
    v = f"(?P<v>{name})"
    return [re.compile(p) for p in (
        rf"{_HELLO}(?:{_TITLE})?{v}",
        rf"{_THANKS}(?:{_TITLE})?{v}(?=[ ]*(?:[,.!?:;]|\n|$|-[ ]|{_KISS}(?![A-Za-z])))",
        rf"{_SIGN}{v}(?=[ ]*(?:{_KISS}|[A-Z]\.?|[^\w\s]{{1,5}})?[ ]*(?:\n|$))",
        rf"(?:^|\n|[,.!?:][ ])[ ]*{v}(?=[ ]+{_KISS}[ ]*(?:\n|$))",
        rf"(?<![A-Za-z]){v}(?=[ ](?:&|and)[ ](?:$|{name}))",                    # 「Lei & Sarah」，另一个可能已经换成代号了
        rf"(?:^|(?<![A-Za-z]){name})[ ](?:&|and)[ ]{v}",
        rf"(?<![A-Za-z])(?P<v>(?i:{_any(en_sur)})(?:,?[ ][A-Z]\.|,[ ][A-HJ-Z](?![A-Za-z'’])))",
        rf"(?:^|(?<=\n))[ ]*{v}{_TO_YOU}",
        rf"{_TITLE}(?:[A-Z]\.?[ ])?(?P<v>(?i:{_any(en_sur)}))(?![A-Za-z])",
        rf"(?<![A-Za-z])(?P<v>[A-Z]\.[ ]?(?i:{_any(en_sur)})|[B-HJ-Z][ ](?i:{_any(w for w in en_sur if w not in _FUNCTION)}))(?![A-Za-z])",
        rf"(?<![A-Za-z])(?P<v>(?i:{_any(w for w in given if not _han(w[0]) and w not in _FUNCTION)}))(?=['’]s(?![A-Za-z]))",
        rf"(?P<v>{_any(zh)})(?=[哥姐叔姨伯嫂]|{_ROLE_ZH})",
        rf"(?P<v>{_any(zh_sur)}(?:{_ROLE_ZH}))",                              # 长的称呼先：「黄叔叔」不是「黄叔」
        rf"(?P<v>[小老阿]{_any(short)}|{_any(zh_sur)}[{_SUFFIX_ZH}])",
        rf"(?P<v>姓{_any(zh_sur)}的)")]                                     # 「那个姓王的」


@dataclass(frozen=True)
class _Known:
    """认得的人（词典「你」「人物」、记住的、代号表里的、本地模型列的）。"""
    forms: list[_Form]                              # 各种写法，连同他们的名
    given: dict[str, dict[str, _Form]]              # {名: {真名: 哪个人}}
    family: dict[str, set[str]]                     # {真名: 姓的写法}
    every: frozenset[str]                           # 所有人的姓
    last: list[_Form]                               # 认得出来的英文的姓（Pseudonymizer._last）

    @cached_property
    def _heads(self) -> dict[str, list[tuple[str, str, bool]]]:
        """名和姓按小写的头两个字分组：（写法，小写的写法，是不是姓）。"""
        out: dict[str, list[tuple[str, str, bool]]] = {}
        for names, family in ((self.given, False), (self.every, True)):
            for w in names:
                low = w.lower().replace("’", "'")
                out.setdefault(low[:2], []).append((w, low, family))
        return out

    def calls(self, text: str) -> list[re.Pattern]:
        """_calls，只拿这段文字里有的名和姓：词典大了，整份名字拼成的正则每轮现编要几百毫秒。汉字的名照原样找，英文的不分大小写。"""
        low = text.lower().replace("’", "'")
        given, every = set(), set()
        for head in {low[i:i + 2] for i in range(len(low) - 1)} | set(low):
            for w, lw, family in self._heads.get(head, ()):
                if (w in text) if _han(w[0]) else (lw in low):
                    (every if family else given).add(w)
        return _calls(tuple(sorted(given)), tuple(sorted(every))) if given or every else []


# ── 和平常的词同形的英文名：每一处是不是人，问本机模型（Pseudonymizer.spots、settle；gateway.worded）──

_EN_WORD = re.compile(rf"(?<![{_AZ}])(?<![{_AZ}]['’])[{_AZ}]+(?![{_AZ}])")


_MONTH = r"(?:April|May|June|July|August|Spring|Summer|Autumn|Winter)(?![A-Za-z])"


def _a_word(text: str, a: int, b: int) -> bool:
    """text[a:b] 是独立成词的一个英文词，可以带着复数、少了撇号的所有格的 s（「Graces email」「the Bakers」）：spots 会给它编号。"""
    m = _EN_WORD.match(text, a)
    return bool(m) and (m.end() == b or m.end() == b + 1 and text[b] == "s" and text[a].isupper() and b - a > 3)


_TITLE_BEFORE = re.compile(r"(?<![A-Za-z])(?:Mr|Mrs|Ms|Miss|Dr|Prof)\.?[ ](?:[A-Z]\.?[ ])?$")
# 后面连着写的姓：「Okafor」「McCarthy」「O'Connor」「de Souza」「Müller」
_NAME_AFTER = re.compile(rf"(?:[ ]{{1,2}}|-)(?:[A-HJ-Z]\.?[ ])?(?P<w>(?:(?:{_PARTICLES})[ ]){{0,3}}"
                         rf"(?:[{_UP}](?=[{_AZ}]*[{_LO}])[{_AZ}]+(?:['’-][{_AZ}]{{2,}})*|[{_UP}]['’][{_UP}][{_AZ}]+|[{_UP}]{{2,}}))(?![{_AZ}@])")
_LOW_AFTER = re.compile(r"[ ](?P<w>[a-z]{4,})(?![A-Za-z0-9@])")                # 都小写的：「grace okafor」
_NAME_BEFORE = re.compile(rf"(?<![{_AZ}'’.-])(?:(?P<w>[{_UP}][{_LO}'’-]+)[ -]|[A-Z]\.[ ]?)$")                                       # 前面连着写的名、缩写
# 写法像名字：大写开头，后面不是小写的英文词（「Dean of Research」「Will you come」）；月份、季节旁边还不能是数字（「3 May」「Summer 2026」）
_LIKE_NAME = re.compile(r"(?!(?:(?<=[0-9])|(?<=[0-9][ ])|(?<=[0-9](?:st|nd|rd|th)[ ])){0})(?!{0}[ ]?[0-9])[A-Z][A-Za-z]*(?![A-Za-z]|[ ][a-z])".format(_MONTH))
_LOGIN = re.compile(rf"(?<!(?i:april))(?<!(?i:august))(?<!(?i:june|july))(?<!(?i:may))(?<!(?i:spring|summer|autumn|winter))[0-9]")      # 「like88」「grace2」是用户名；「May2026」不是
# 不管大小写：自成一小句（「its real, honey」「thanks,\nwill x」）
_ALONE = re.compile(r"(?<!\w)(?<!\w )[A-Za-z]+(?=[ ]?(?:x{1,4}(?![A-Za-z])[ ]?)?(?:[^\w\s]|\n|$))")
# 带着称呼、身份的，紧跟在人的代号后面的
_WHO_ZH = (rf"(?:{_ROLE_ZH}|上司|下属|负责人|联系人|经办人|接待员|前台|客服|客户|会计|中介|房东|室友|邻居|司机|助理|销售|实习生|新人|房客|租客|名叫|[那一]个叫"
           r"|(?:接手|负责|对接|管事|值班|新来|带我|面试我?|联系我?|公司|部门|组里|隔壁|团队|学校|诊所|银行|店里|[那这]边)的(?:那个|那位|人)?)(?:是|叫)?")
_BY_TITLE = re.compile(rf"(?:{_TITLE}(?:[A-Z]\.?[ ])?|{_WHO_ZH}[ ]?|<(?:人物|姓名)[0-9]+>[ ])(?P<v>[A-Z][a-z]+)(?![A-Za-z])|(?<![A-Za-z])(?P<w>[A-Z][a-z]+)[ ]?(?:{_ROLE_ZH})")


@dataclass(frozen=True)
class _Spot:
    """第几段里的一处（开始，结束），问的时候的编号（0：带着称呼，不用问），写法像不像名字（_LIKE_NAME、_ALONE）。"""
    text: int
    a: int
    b: int
    n: int
    proper: bool


def _span(text: str, a: int, b: int, low: int, high: int, family: frozenset[str], people: dict[int, int]) -> tuple[int, int]:
    """text[a:b] 是人名里的一个词，整个名字占到哪里（不出 low、high）：嵌在用户名、文件名里的一整截（will_harding2），后面大写开头的词
    （「Grace Okafor」，最多两个，中间可以有缩写的名），前面的名、缩写（「Sarah Bell」「M. Stone」）、写在前面的姓（「Harding, Will」）。
    people：别的几处人名（开始 → 结束）。"""
    def whole(b: int) -> int:
        if _a_word(text, a, b) and text[b:b + 1] == "s":
            return b                                                       # 「Graces email」：s 留在外面
        while b < high and re.match(r"[A-Za-z0-9_]", text[b]):
            b += 1
        return b

    def known(w: str, end: int) -> bool:
        """不是姓：公开的名字、句子的下一个词。和城市同名的姓（York、Washington）算姓；拼音的姓（He、You）后面不是英文句子的也算。"""
        if (low_w := w.lower()) in _NOT_SURNAMES:
            return low_w not in _pinyin_surnames() or bool(re.match(r"[ ][a-z]", text[end:]))
        return public(w) and key(w) not in CITY_KEYS
    while a > low and re.match(r"[A-Za-z0-9_]", text[a - 1]):
        a -= 1
    b = whole(b)
    for _ in range(2):
        if b + 1 in people and text[b] in " -":
            b = people[b + 1]
        elif b + 2 in people and text[b:b + 2] == ", " and _bare_en(text[a:b]) in family:
            b = people[b + 2]
        elif (m := _NAME_AFTER.match(text, b, high)) and not known(m["w"], m.end()) and (not m["w"].isupper() or text[a:b].isupper()):
            b = whole(m.end())
        elif text[a:b].islower() and (m := _LOW_AFTER.match(text, b, high)) and not public(m["w"]) and (not _en_common(m["w"]) or m["w"] in PLAIN_NAMES):
            b = m.end()
    if (m := _NAME_BEFORE.search(text, max(low, a - 24), a)) and (not m["w"] or not known(m["w"], a) and (not _en_common(m["w"]) or m["w"].lower() in PLAIN_NAMES)):
        a = m.start()
    elif (m := _FAMILY_BEFORE.search(text, max(low, a - 24), a)) and _bare_en(m["w"]) in family and m["w"][0].isupper():
        a = m.start()
    return a, b


# ── 标签说了是人名、生日的（Pseudonymizer._labelled）──

# 表单上的身份，中英文两张单子对着列
_WHO_EN = (r"emergency contact|next of kin|card ?holder|account holder|policy ?holder|passenger|patient|(?:co-|joint )?applicant|recipient|guardian|beneficiary"
            r"|guarantor|referee|witness|sponsor|interpreter|translator|solicitor|lawyer|director|trustee|executor|signatory|representative|claimant|candidate"
            r"|employee|supervisor|line manager|tenant|landlord|landlady|lodger|occupant|occupier|attendee|travell?er|visitor|driver|carer"
            r"|mother|father|parent|spouse|partner|husband|wife|son|daughter|child|brother|sister")
_PERSON_ZH = (r"(?:紧急联系|联系|收件|收货|寄件|发件|申请|投保|被?保险|受益|监护|持卡|开户|乘机|乘车|入住|同行|预订|预约|承租|负责|经办|签收|就诊|担保|推荐|介绍|代理"
                  r"|见?证|赞助|资助|翻译|签字|委托|法定代表|法)人|乘客|旅客|租客|患者|病人|户主|车主|房东|员工|母亲|父亲|家长|配偶|丈夫|妻子|儿子|女儿")
_WHOSE = r"(?:" + _WHO_EN + r"|customer|guest|student|pupil|contact|sender|your|his|her)(?:['’]s)?(?:[ ]?[0-9]{1,2})?"
_PART_LABEL = (r"(?<![A-Za-z])(?i:(?:" + _WHOSE + r"[ _])?(?:first|last|given|family|middle|maiden|previous|former)[ _]?names?(?:\(s\))?|surnames?|forenames?)(?![A-Za-z])"
               r"|姓氏|(?<![一-鿿])[姓名]|(?<=的)姓|姓(?=先?填|写|[ ]?[A-Z])")
_NAME_LABEL = (r"(?<![A-Za-z])(?i:(?:" + _WHOSE + r"[ _]){0,2}(?:full|preferred|legal|real|chinese|english)[ _]name|" + _WHOSE + r"[ _](?:full[ _])?name)(?![A-Za-z])"
               r"|(?P<whose>[一-鿿]{0,8}?)(?:姓名|名字|全名|曾用名|中文名|英文名|户名)")
_ROLE_LABEL = (r"(?<![A-Za-z])(?i:(?<![A-Za-z][ _-])name|contact person|(?:signed|witnessed) by|" + _WHO_EN + r")(?![A-Za-z])|" + _PERSON_ZH)
_LABEL_END = r"(?:[ ]?[0-9]{1,2}(?![0-9]))?(?:拼音|汉字|[及和、/](?:联系)?电话)?(?:[ ](?i:of)[ ][A-Za-z' ]{3,30}?)?(?:[ ]?\([^()\n]{0,40}\))?"
_NAME_LABELS = rf"(?:(?P<part>{_PART_LABEL})|(?P<full>{_NAME_LABEL})|(?P<role>{_ROLE_LABEL})){_LABEL_END}"
_WORD_EN = r"(?:[A-Za-z]\.|[A-Za-z][A-Za-z'’-]*)"
_FILLED = r"(?:先?填(?:的是|[的了写成过为])?|写(?:的是|成了|[的了成为])?|[是为叫])"         # 「姓填的是 ZHANG」「紧急联系人是陈桂芳」：本地模型挑资料时改写的
_NAMED = re.compile(_NAME_LABELS + rf"(?:(?P<colon>[\"'”」』]?[ \t]*(?:[:=]|(?:{_FILLED}[ \t]*)?(?=[「“]))[ \t]*[「\"'“]?)|[」』\"'”]?[ \t]*(?P<filled>{_FILLED})[ \t]*"
                    r"|[ \t*:]*(?P<line>\n)\s*|[ \t]+|(?<=\))|(?<=[姓名])(?=[A-Z]))"
                    r"(?P<v>(?:[一-鿿](?:[ ][一-鿿]){1,2}|[一-鿿]{1,6}(?:[·•・][一-鿿]{1,10}){0,3})(?![一-鿿]|[ ]?[:=])"
                    rf"|{_WORD_EN},[ ]{_WORD_EN}(?:[ ]{_WORD_EN})?|{_WORD_EN}(?:[ /]{_WORD_EN}){{0,3}})")
_NAME_CELL = re.compile(rf"(?:.*/)?[ ]*+(?:{_NAME_LABELS})[ *:]*")
# 「组 / 格」填「值」（办过的事，projections/errand.py），和同一格「先填过「值」」的
_CELL = re.compile(r"「(?P<l>[^「」\n]+)」填「(?P<v>[^「」\n]+)」(?P<rest>[^\n]*)")
_CELL_WAS = re.compile(r"先填过「(?P<v>[^「」\n]+)」")
_NOT_PERSON = re.compile(r"公司|单位|雇主|学校|银行|酒店|项目|文件|产品|商品|品牌|店|用户|账号|群|书|课程|域|猫|狗|宠物|设备|网站|团队|部门|活动|会议"
                         r"|(?i:company|employer|business|school|bank|hotel|project|file|product|brand|shop|store|user|account name|team|event|pet|device|site|host|domain)")
_NO_VALUE = set("必填 选填 可选 没有 未填 未填写 请输入 请填写 请选择 未知 不详 待定 同上 如下 暂无 保密 未签 匿名 无 空 略 男 女 拼音 汉字 名词 动词 N/A".split())
# 表单上的词：名字到这里为止，打头就是这样一个词的不是名字
_FORM_WORDS = set("""name names first last given family middle surname surnames forename forenames full maiden preferred title date dob birth day month year age sex
gender male female nationality citizenship country region state county city town street address line postcode zip postal code email mail e-mail phone
telephone tel mobile number no contact emergency relationship relation occupation job employer company organisation organization school passport document
type issue issued expiry expiration visa id identity marital status single married divorced place language religion education income salary reason purpose
details information info personal your my the a an and or of as shown on in is are for to required optional mandatory enter select choose please upload browse
file next back previous continue submit save cancel close search help edit change update add remove delete yes none null n/a unknown other same above below
see show hide more less menu home account password username login log sign register confirm verify terms privacy policy cookie accept reject room table order
booking reference ref payment card amount total price quantity notes note comments message subject from cc bcc sent received today view print download share
copy page section step part question answer rights missing signature signed type version tbc tba tbd pending
a-z string str text varchar char int true false undefined""".split())
_PLAIN_EN = (_NOT_SURNAMES | _FORM_WORDS) - _UNIT_EN         # 英文的单位名到这些词为止（Pseudonymizer._units）
# 程序自己认单位名时，往前收词收到这些也停：句首常见的动词、副词（「Meet Kestrel Group」「Booked Marigold Hotel」）
_EN_LEAD = set("""meet met meeting ask asked tell told text texted ring rang phone phoned called emailed book booked booking visit visited visiting pay paid
pick picked drop dropped collect collected cancel cancelled remind check checked confirm confirmed go going went got saw try tried join joining leave
leaving love loved order ordered bought need needs about after before since until also then maybe still only even ok okay congrats welcome""".split())


def _branded(words: list[str]) -> bool:
    """几个词里有人人都知道的牌子（「Premier Inn」）：城市不算，光是一个表示单位的词不算。"""
    return any(key(" ".join(words[a:b])) in NOT_CITIES and not (b - a == 1 and words[a].lower() in _UNIT_EN)
               for a in range(len(words)) for b in range(a + 1, len(words) + 1))

# 程序自己认的英文单位名（Pseudonymizer._orgs）：尾巴 → 类别；名字是尾巴前面 1–4 个首字母大写的词
_ORG_TAILS_EN = {**dict.fromkeys("""Ltd LTD Limited Inc LLC PLC plc LLP Group Holdings Partners Associates Solicitors Agency Lettings Estates Hotel Hotels
Inn Hostel Lodge Motel Resort Guesthouse Café Cafe Restaurant Bistro Brasserie Pub Bakery Pharmacy Chemist Studio Studios Gym Salon Spa""".split(), "公司"),
                 **dict.fromkeys("""School Academy College University Nursery Kindergarten Preschool Institute Clinic Surgery Practice Hospital Infirmary
Hospice Centre Center Dental Dentists Club Trust Charity Foundation Primary Infants Juniors""".split(), "机构")}
# 名字和尾巴中间的种类（「<Fernhill> Primary School」「<Moorgate> Medical Centre」「<Kestrel> Logistics Ltd」）：并进尾巴，不算名字
_ORG_KINDS_EN = {w.lower() for w in """Primary Junior Infant Infants Secondary High Grammar Prep Preparatory Medical Health Community General Children's
Childrens Women's Veterinary Vets Vet Pet Day Language Dance Ballet Music Art Arts Sports Sport Fitness Yoga Swim Swimming Tennis Golf Football Cricket
Rugby Boxing Family Private Independent State Catholic Christian Care Nursing Business International National Law Legal Accounting Property Letting
Estate Travel Logistics Consulting Software Digital Media Design Marketing Construction Engineering Cleaning Removals Plumbing Insurance Financial
Capital Investment Investments Tech Technology Technologies Systems Solutions Services Supplies Trading Foods Coffee Tea Pizza Beauty Hair Nail Barbers
Dental Hotel GP NHS Local Boutique Leisure Sixth Form Walk-in Food Bank Garden Shopping Job Visitor Country House Spa Student Union Further Higher
Education Adult Night Sunday Summer Holiday Breakfast After Youth Kids Baby Toddler Driving Recording Photography Thai Indian Italian Chinese Japanese
French Mexican Turkish Greek Vegan""".split()} | {w.lower() for w in _ORG_TAILS_EN}
# 只用来推简称的行业（「Brightpath Visas」→「Brightpath」），单写也不算名字；程序自己认单位名不看它（「Swift Visas Ltd」的「Visas」要算进名字）
_TRADES_EN = _ORG_KINDS_EN | {w.lower() for w in """Visa Visas Immigration Migration Emigration Relocation Relocations Abroad Overseas Admissions Tutors Tutoring Tuition Coaching Lets Rentals
Rental Realty Homes Housing Properties Mortgage Mortgages Loans Lending Movers Moving Haulage Storage Couriers Courier Freight Shipping Cars Car Taxis Taxi Cabs Chauffeurs Autos Auto Motors Garage
Tyres Mechanics Repairs Repair Locksmiths Locksmith Plumbers Electricians Electrical Heating Gas Roofing Roofers Builders Building Joinery Carpentry Flooring Carpets Kitchens Bathrooms Windows
Interiors Decorators Decorating Decor Renovations Scaffolding Landscaping Gardens Gardeners Cleaners Cleaning Laundry Launderette Tailors Tailoring Alterations Nannies Nanny Childminding Childcare
Carers Homecare Orthodontics Dentistry Dentist Implants Opticians Optometrists Eyecare Physio Physiotherapy Osteopathy Chiropractic Podiatry Therapy Therapies Counselling Massage Aesthetics Skincare
Cosmetics Lashes Brows Nails Tattoo Tattoos Grooming Kennels Cattery Weddings Wedding Bridal Events Catering Caterers Florist Florists Flowers Photos Films Productions Printing Printers Print Signs
Accountants Accountancy Bookkeeping Tax Payroll Recruitment Staffing Recruiters Translations Translation Interpreting Notary Notaries Conveyancing Lawyers Advisers Advisors Consultants Consultancy
Butchers Bakers Fishmongers Grocers Groceries Kebabs Noodles Sushi Grill Diner Deli Cakes Desserts Jewellers Jewellery Opticals Cycles Bikes Furniture Appliances Computers Electronics Mobiles""".split()}
_ORG_FIRST_EN = ("Hotel", "Café", "Cafe", "Restaurant", "Hostel", "Bistro")      # 尾巴在前：「Hotel Rivoli」
_ORG_OF_EN = ("University", "College", "Academy", "School", "Institute")        # 「University of Northbridge」
_EN_NAME_WORD = r"(?:[A-Z][a-z]*(?:['’-][A-Za-z]+)*(?:['’]s)?|[A-Z]{2,}|St\.?|Mc[A-Z][a-z]+)"
_EN_NAME_BEFORE = re.compile(r"(?<![A-Za-z0-9'’&.-])(?P<w>" + _EN_NAME_WORD + r"|&)[ ]$")
_EN_NAME_AFTER = re.compile(r"[ ](?P<w>" + _EN_NAME_WORD + r")(?![A-Za-z0-9'’&-])")
_ORG_TAIL_EN = re.compile(r"(?<![A-Za-z'’-])(?P<tail>" + "|".join(sorted(_ORG_TAILS_EN, key=len, reverse=True)) + r")(?![A-Za-z'’-])")


@lru_cache(maxsize=1)
def _english() -> frozenset[str]:
    """英文常用词（rules/english.txt，scripts/english_words.py 从本机向量模型的分词表生成）。"""
    path = Path(__file__).parent / "rules" / "english.txt"
    return frozenset(w for w in path.read_text(encoding="utf-8").split("\n")[1:] if w)


def _en_common(w: str) -> bool:
    return re.sub(r"['’]s$", "", w).lower() in _english()


def _en_org_name(words: list[str]) -> bool:
    """尾巴前面这几个词能不能当单位的名字：不全是表单上的词、虚词、种类，不是公开的名字（城市：「Hotel Vienna」）；只有一个词的，
    不是英文常用词（「Park」「Royal」不算，「Marigold」「Fernhill」算），几个大写字母的（「ABC」）算。"""
    content = [w for w in words if w != "&" and w.lower() not in _PLAIN_EN and w.lower() not in _ORG_KINDS_EN and w.lower() not in _NOT_TRADE_EN]
    if not content or public(" ".join(content)):
        return False
    return len(content) > 1 or content[0].isupper() and len(content[0]) >= 2 or not _en_common(content[0]) and len(content[0]) >= 3


_BIRTH = re.compile(r"生日|出生(?:日期|年月日?|时间|日)|(?:出生|生)于|(?<![A-Za-z])(?i:d\.?o\.?b\.?|date[ _]of[ _]birth|birth[ _]?da(?:te|y)|born(?:[ ]on)?)(?![A-Za-z])")
_DATE_EN = r"(?:[0-9]{1,2}(?:st|nd|rd|th)?[ ](?:of[ ])?" + _MONTH_EN + "|" + _MONTH_EN + r"[ ][0-9]{1,2}(?:st|nd|rd|th)?)"
_FULL_DATE = (r"(?:(?:(?:19|20)[0-9]{2}[ ]?[-/.年]|[0-9]{2}[ ]?年)[ ]?[0-9]{1,2}[ ]?[-/.月][ ]?[0-9]{1,2}(?:[ ]?[日号])?|(?:19|20)[0-9]{6}"
              r"|[0-9]{1,2}[-/.][0-9]{1,2}[-/.](?:19|20)[0-9]{2}|" + _DATE_EN + r",?[ ](?:19|20)[0-9]{2})")
_SHORT_DATE = (r"(?:(?:19|20)[0-9]{2}(?:[ ]?[-/.年][ ]?[0-9]{1,2}(?:[ ]?月)?|[ ]?年)?|[0-9]{1,2}[ ]?月[ ]?[0-9]{1,2}(?:[ ]?[日号])?|[0-9]{1,2}[-/.][0-9]{1,2}(?:[-/.][0-9]{2})?|"
               + _DATE_EN + ")")
_BIRTHDAY = re.compile(rf"(?:{_BIRTH.pattern})" r"(?:[ ]?\([^()\n]{0,30}\))?(?:[\"'”」』]?[ \t]*(?:[:=在]|(?i:is|was)(?=[ ])|" + _FILLED + r")?[ \t]*[「\"'“(]?|[ \t*:]*\n\s*)"
                       rf"(?P<v>(?P<full>{_FULL_DATE})|{_SHORT_DATE})(?![0-9])|(?<![0-9])(?P<before>{_FULL_DATE})(?=[ ]?出生)")


def _named_zh(v: str) -> bool:
    """一串汉字像不像一个人的姓名：姓打头、2–4 个字、本身不是平常的词，或者姓加称呼（何小姐）。"""
    k = key(v)
    if "·" in v or "・" in v or "•" in v:
        return True
    n = _surname_len(k)
    return bool(n and (re.fullmatch(_ROLE_ZH, k[n:]) or (2 <= len(k) <= 4 and _words().get(k, 99) >= 9.5 and len(_segment(k)[0]) <= n)))


# 中文单位名常见的简称：尾巴那一截怎么缩（「宁湖实验小学」也写成「宁湖实小」，「岚溪县文化旅游局」写成「岚溪县文旅局」）
_ZH_ABBR = (("师范大学附属小学", "师大附小"), ("师范大学附属中学", "师大附中"), ("师范大学", "师大"), ("附属小学", "附小"), ("附属中学", "附中"),
            ("实验小学", "实小"), ("实验中学", "实中"), ("外国语学校", "外校"), ("人民法院", "法院"), ("人民检察院", "检察院"),
            ("人民政府", "政府"), ("文化和旅游局", "文旅局"), ("文化旅游局", "文旅局"), ("文化广电旅游局", "文广旅局"), ("卫生健康局", "卫健局"),
            ("市场监督管理局", "市场监管局"), ("医疗保障局", "医保局"), ("城市管理局", "城管局"), ("卫生健康委员会", "卫健委"))
_ZH_NTH = re.compile(r"第([一二三四五六七八九十]{1,2})(中学|小学)")
_ORG_FIRST_KIND = re.compile("(?:" + "|".join(sorted(_ORG_KINDS_ZH - set("人民 中心 附属 联合 综合 私立 公立 民办 公办 分 总 子 母 大 三甲 重点 示范"
                                                                     .split()), key=len, reverse=True)) + ")")


def _org_abbr(v: str) -> list[str]:
    """中文单位名的简称：照 _ZH_ABBR 缩（「宁湖实小」「岚溪县文旅局」「启岚师大附小」），「第一中学」写成「一中」，「人民医院」写成「医院」「人医」，
    只有「小学」「中学」「幼儿园」的缩成一个字（「枫林湾小」）；
    名字加一个行业（「青梧网络科技有限公司」→「青梧网络」「星图双语幼儿园」→「星图双语」「禾芸文化传媒有限公司」→「禾芸传媒」）。
    名字要是 _zh_org_name 认得的；名字是区县的，也去掉「区」「县」（「宁湖区人民法院」→「宁湖法院」）。"""
    v = normalize(v).strip()
    if not ((m := re.fullmatch(r"(?P<n>[一-鿿]{2,8}?)" + _ORG_TAIL_ZH.pattern, v)) and _zh_org_name(m["n"], len(m["n"])) == 0):
        return []
    n, out, short = m["n"], [], v
    for full, ab in _ZH_ABBR:
        short = short[:2] + short[2:].replace(full, ab)
    short = short[:2] + _ZH_NTH.sub(lambda t: t[1] + t[2][0], short[2:])
    shorts = [short] if short != v else []
    if v.endswith("人民医院"):
        shorts += [v[:-4] + "医院", v[:-4] + "人医"]
    if (t := re.fullmatch("(?:小学|中学|幼儿园)", v[len(n):])) and len(n) >= 2:
        shorts.append(n + t.group()[0])                   # 「枫林湾小」「海燕幼」：只在自己成一个词时算（_target_forms 的 word）
    out += [x for s in shorts for x in (s, *([n[:-1] + s[len(n):]] if n[-1] in "区县" and len(n) >= 3 else []))]
    kinds = m["kinds"]
    for k in _ORG_FIRST_KIND.finditer(kinds):
        out.append(n + k.group())
    return [x for x in dict.fromkeys(out) if x != v and len(key(x)) >= 3 and not public(x)]


def _org_bare(v: str) -> list[str]:
    """单位名去掉尾巴、种类以后剩下的名字（「Fernhill Primary School」→「Fernhill」、「Hotel Rivoli」→「Rivoli」、「明德实验小学」→「明德」、
    「杭州启岚科技有限公司」→「杭州启岚」「启岚」、「Fernhill小学」→「Fernhill」）。中文的要是 _zh_org_name 认得的名字；英文的照 _en_org_name（「Park Hotel」的「Park」
    是常用词，不要）；公开的、常用词拼成的不要。"""
    v, out = normalize(v).strip(), []
    for tail, plain in ((_ORG_TAIL_ZH.pattern, ()), (_TRADES_ZH + _TRADE_ENDS, _NOT_TRADE_NAMES)):      # 后一种：「远帆留学」「青禾月嫂服务有限公司」「杭州云舟签证中心」
        if (m := re.fullmatch(r"(?P<n>[一-鿿]{2,8}?)(?:" + tail + ")", v)) and _zh_org_name(n := m["n"], len(n)) == 0 and n not in plain:
            c = (city := _CITY_ZH.match(n)) and city.end() + (n[city.end():city.end() + 1] in ("省", "市"))
            out += [n, *([n[c:]] if c and _zh_org_name(n[c:], len(n) - c) == 0 and n[c:] not in plain else [])]
    if (m := re.fullmatch(r"(?P<n>[A-Z][A-Za-z'’&. -]*?)[ ]?(?:" + _ORG_TAIL_ZH.pattern + "|" + _TRADES_ZH + _TRADE_ENDS + ")", v)) and _en_org_name(m["n"].split(" ")):
        out.append(m["n"])                 # 「PureGym健身房」→「PureGym」
    words = v.split(" ")
    if len(words) > 1 and words[0] in _ORG_FIRST_EN:
        stages = [words[1:]]
    elif m := re.fullmatch(r"(?:The )?(?:" + "|".join(_ORG_OF_EN) + r") of (?P<n>.+)", v):
        stages = [m["n"].split(" ")]
    else:                                  # 一个一个去掉尾巴、种类，每一步都算（「Fernhill Capital LLP」→「Fernhill Capital」「Fernhill」）
        stages = [words]
        while len(stages[-1]) > 1 and stages[-1][-1].lower() in _TRADES_EN:
            stages.append(stages[-1][:-1])
        stages = [w[1:] if w[0] == "The" and len(w) > 1 else w for w in stages]
    for words in stages:
        if words != v.split(" ") and len(words) <= 4 and all(re.fullmatch(_EN_NAME_WORD + "|&", w) for w in words) and _en_org_name(words):
            out.append(" ".join(words))
    return list(dict.fromkeys(x for x in out if x != v and not public(x) and not common(x)))


def _en_words(v: str) -> list[str]:
    """英文的单位、地方、项目名里自己就认得出来的词（「Ashgrove Running Club」的「Ashgrove」、「Roundhay Park」的「Roundhay」、
    「Albion Street」的「Albion」）：首字母大写、至少 4 个字母、不是英文常用词、不是表示单位和种类的词、不是公开的名字，也不在一个公开的名字里。"""
    words = normalize(v).strip().split()
    branded = {k for a in range(len(words)) for b in range(a + 2, len(words) + 1) if key(" ".join(words[a:b])) in PUBLIC_KEYS
               for k in range(a, b)}                # 人人都知道的牌子里的词（「Kwik Fit Didsbury」的「Kwik」）不算
    return [w for i, w in enumerate(words) if len(words) > 1 and i not in branded and re.fullmatch(r"[A-Z][a-z]{3,}", w) and not _en_common(w)
            and w.lower() not in _TRADES_EN | _NOT_TRADE_EN and w.lower() not in _PLAIN_EN and not public(w) and not common(w)]


def _org_short(v: str) -> list[str]:
    """公司、机构名的简称（去掉「有限公司」「Ltd」这类尾巴，「律师事务所」写成「律所」）；剩下不到两个字、是常见公司名的不要。"""
    out = []
    for tail, short in _ORG_TAILS:
        if v.endswith(tail) and len(key(s := v[:-len(tail)].rstrip(" ,.") + short)) >= 2 and key(s) not in PUBLIC_KEYS:
            out.append(s)
    return out


# 英文的学校、医院、公司名和中文的叫法：「University of Northbridge」「Northbridge University」「Northbridge大学」是同一个
_ORG_KINDS = (("大学", r"(?:The[ ])?University[ ]of[ ](?P<x>.+)|(?P<y>.+?)[ ]University"), ("学院", r"(?P<y>.+?)[ ]College"),
              ("小学", r"(?P<y>.+?)[ ](?:Primary|Infants?|Junior|Elementary)(?:[ ]School)?"), ("中学", r"(?P<y>.+?)[ ](?:High|Secondary|Grammar|Middle)[ ]School|(?P<z>.+?)[ ]Academy"),
              ("学校", r"(?P<y>.+?)[ ]School"), ("医院", r"(?P<y>.+?)[ ](?:Hospital|Infirmary)"),
              ("诊所", r"(?P<y>.+?)[ ](?:Medical[ ]Cent(?:re|er)|Health[ ]Cent(?:re|er)|Surgery|Clinic|Practice)"), ("牙科", r"(?P<y>.+?)[ ]Dental(?:[ ].+)?"),
              ("幼儿园", r"(?P<y>.+?)[ ](?:Nursery|Kindergarten|Pre-?school)"), ("律所", r"(?P<y>.+?)[ ](?:Solicitors|Law|Legal)"))
_ORG_EN = {"大学": ("University of {}", "{} University"), "学院": ("{} College",), "小学": ("{} Primary School", "{} Primary"),
           "中学": ("{} High School", "{} Academy"), "医院": ("{} Hospital",), "诊所": ("{} Clinic", "{} Medical Centre", "{} Surgery"),
           "牙科": ("{} Dental",), "幼儿园": ("{} Nursery",), "律所": ("{} Solicitors",)}


def _town_names() -> dict[str, list[str]]:
    """公开名单里外国城市的中英文名（「爱丁堡、Edinburgh」挨着写）：英文 → 中文。"""
    out, han = {}, []
    for n in _WORLD[:_WORLD.index("中国")]:
        if re.search(r"[一-鿿]", n):
            han.append(n)
            continue
        if han:
            out[n] = han
        han = []
    return out


_TOWN_ZH = _town_names()
_TOWN_EN = {zh: en for en, zhs in _TOWN_ZH.items() for zh in zhs}


def _org_variants(v: str) -> list[str]:
    """英文的机构名换成中文的叫法（「University of Northbridge」→「Northbridge大学」「Northbridge University」，城市名也译：
    「University of Edinburgh」→「爱丁堡大学」），英文名、城市的中文名加中文后缀的换成英文的叫法（「Northbridge大学」「爱丁堡大学」→
    「University of …」）。名字本身至少三个字母。"""
    v, out = normalize(v).strip(), []
    for zh, rx in _ORG_KINDS:
        if (m := re.fullmatch(rx, v)) and (x := next(g for g in m.groups() if g)) and re.fullmatch(r"[A-Z][A-Za-z'’&. -]{2,}", x):
            out += [x + zh, *(c + zh for c in _TOWN_ZH.get(x, ())), *(f.format(x) for f in _ORG_EN.get(zh, ()) if f.format(x) != v)]
            break
    if m := re.fullmatch(r"(?P<x>[A-Z][A-Za-z'’&. -]{2,}?)[ ]?(?P<zh>" + "|".join(_ORG_EN) + ")", v):
        out += [f.format(m["x"]) for f in _ORG_EN[m["zh"]]]
    if (m := re.fullmatch(r"(?P<x>[一-鿿]{2,5}?)(?P<zh>" + "|".join(_ORG_EN) + ")", v)) and (x := _TOWN_EN.get(m["x"])):
        out += [f.format(x) for f in _ORG_EN[m["zh"]]]
    return out


_GROUP_TAIL = re.compile(r"(?:[ ]?" + _GROUP_ZH + r"|[ ](?:Parents?|PTA|Group|Chat)(?:[ ](?:Group|Chat))?)$")


def _class_short(v: str) -> list[str]:
    """班、群的名字去掉「家长群」「班」这些尾巴、打头的年级（「三年级 Willow 班家长群」→「三年级 Willow 班」「三年级 Willow」「Willow 班」
    「Willow」）；剩下不到四个字的不要。"""
    v = normalize(v).strip()
    out = [v]
    if m := _GROUP_TAIL.search(v):
        out.append(v[:m.start()].rstrip())
    out += [x[:m.start()].rstrip() for x in list(out) if (m := re.search(r"[ ]?(?:班|[Cc]lass)$", x))]
    if len(out) > 1 or re.fullmatch(_GRADE + r",?[ ]?[A-Z][a-z]+", v):
        out += [x[m.end():].lstrip(" ,") for x in list(out) if (m := re.match(_GRADE + r"|[初高][一二三]", x))]
    bare = lambda x: re.sub(_GROUP_TAIL.pattern[:-1] + r"|班|[Cc]lass|" + _GRADE + r"|[初高][一二三]", "", x)      # noqa: E731
    return [x for x in dict.fromkeys(out[1:]) if len(key(x)) >= 4 and not public(x) and x != v and re.search(r"[A-Za-z]{3}|[一-鿿]{2}", bare(x))]


def _project_core(v: str) -> list[str]:
    """项目名去掉「Project」「项目」「计划」（「Project Larch」→「Larch」、「灰雁项目」→「灰雁」）；剩下太短、是公开的不要。"""
    v = normalize(v).strip()
    core = re.sub(r"^(?i:project|proj)[ _-]?|^项目|[ _-]?(?i:project)$|项目$|计划$", "", v).strip(" _-")
    return [core] if core != v and len(key(core)) >= (2 if _han(core[:1]) else 3) and not public(core) and not common(core) else []


@lru_cache(maxsize=1 << 15)
def _aliases(cat: str, v: str) -> tuple[str, ...]:
    """同一个机构、班、群、项目、地方的别的写法：简称（_org_short、_org_abbr）、中英文的叫法、单位名去掉尾巴剩下的名字、去掉尾巴的班名群名、项目名去掉「Project」、
    地名去掉县乡镇村街道小区，英文名里自己就认得出来的词（_en_words）。"""
    return (*(_org_short(v) + _org_variants(v) + _org_abbr(v) if cat in ("公司", "机构") else ()), *(_org_bare(v) if cat in ("公司", "机构", OTHER) else ()),
            *(_class_short(v) if cat in _CLASS_CATS else ()),
            *(_project_core(v) if cat == "项目" else ()), *(_place_short(v) if cat in ("地点", "地址") else ()),
            *(_en_words(v) if cat in ("公司", "机构", "地点", "项目", OTHER) else ()))


_MEMBERS = re.compile(r"[ ]?\([0-9]{1,4}\)$")


def _symbol(c: str) -> bool:
    return unicodedata.category(c)[0] in "PSZCM"


def tidy(cat: str, v: str) -> str:
    """列的名字去掉两头的标点、符号、表情（「「王芳」」「王芳🌸」「@王芳」「灰雁计划。」；配对的括号留着：「Fernhill (Leeds)」）和后面带的人数
    （窗口标题上的群名「青栎发货群(6)」「青栎发货群（12）」）：和文里不带这些的写法是一个名字。号码、地址不动；去掉以后不到两个字的不动。"""
    if not (cat in _THINGS and cat != "地址" or cat in PERSONS):
        return v
    s = normalize(v)
    a, b = 0, len(s)
    codes = {i for m in CODE_RE.finditer(s) for i in range(m.start(), m.end())}      # 夹着的代号不动（「Oakfield House, <地点1>」）
    while a < b and _symbol(s[a]) and a not in codes and not (s[a] == "(" and ")" in s[a + 1:b - 1]):
        a += 1
    while b > a and _symbol(s[b - 1]) and b - 1 not in codes and not (s[b - 1] == ")" and "(" in s[a:b - 1]):
        b -= 1
    if m := _MEMBERS.search(s, a, b):
        b = m.start()
    return s[a:b] if (a, b) != (0, len(s)) and len(key(s[a:b])) >= 2 else v


_NAME_PARTS = re.compile(r"[ ]?\(([^()]+)\)$|[ ]?[/|][ ]?|(?<=[一-鿿])[ ]?[-_ ][ ]?|[ ]?[-_ ][ ]?(?=[一-鿿])")


def name_parts(v: str) -> list[str]:
    """列成人物的一个写法里写着几个名字（「王芳（Fiona）」「Fiona Wang (王芳)」「王芳/Fiona」「王芳 | 设计部」）：像名字的那几截；
    写的只是一个名字的，返回空；英文名加一个姓的（「Tony 张」「Tony 张总」）是一个名字。"""
    if m := re.fullmatch(rf"[{_AZ}'’-]+[ ]?([一-鿿]+)|([一-鿿]+)[ ]?[{_AZ}'’-]+", normalize(v).strip()):
        zh = key(m[1] or m[2])
        if zh in _ALL_SURNAMES or zh in _COMPOUND or _surname_titled(zh):
            return []
    parts = [x.strip() for x in _NAME_PARTS.split(normalize(v)) if x and x.strip()]
    names = [x for x in parts if re.fullmatch(r"[一-鿿]{2,4}", x) and (_surname_len(x) or _named_zh(x))
             or re.fullmatch(r"[A-Z][a-z'’-]+(?: [A-Z][a-z'’-]+){0,2}", x) and not (" " not in x and _en_common(x) and x.lower() not in PLAIN_NAMES | NAME_WORDS)]
    return names if len(parts) > 1 and names else []


def _unlabeled(cat: str, v: str) -> str:
    """列的号码去掉前面的说明：「尾号 0128」→「0128」。地址不动。"""
    v = normalize(v).strip()
    return re.sub(rf"^{_LABEL}(?=\+?[0-9])", "", v) if cat in NUMBERS else v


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


@lru_cache(maxsize=1 << 16)
def _target_forms(cat: str, name: str, also: tuple[str, ...], v: str, person: bool, short: bool, named: bool,
                  remembered: bool) -> tuple[tuple[_Form, bool], ...]:
    """Pseudonymizer._forms 里一个目标的各种写法：（写法，带的分隔符要不要并进先到的同一个写法）。词典每轮都一样，记下来不用每轮重算
    （词典几千条时每轮要多花上百毫秒）；返回的写法大家共用，不许改。named、remembered：折叠后的写法在不在词典里、记住的事里。"""
    if _number_like(v):
        return tuple((_Form(s, cat, name, also, said=v, digits=True, short=short), False) for s in _number_forms(v))
    s, idx = fold(v := normalize(v))
    out: list[tuple[_Form, bool]] = []
    if len(s) >= 2 or short:
        cased = (cat in ("公司", "机构", "地点") and bool(re.fullmatch(r"[A-Z][a-z]++(?: ?[A-Z][a-z]++)*", v)) and not named
                 and not remembered)
        word = not named and (cat in ("地点", "地址") and v in _place_short(name)
                              or cat in ("公司", "机构", OTHER) and _han(v[:1]) and (v in _org_bare(name) or v in _org_abbr(name))
                              or cat == "项目" and _han(v[:1]) and v in _project_core(name))
        gaps: dict[int, set[str]] = {}
        for k in range(1, len(s)):
            if gap := v[idx[k - 1] + 1:idx[k]] or " " * _camel(v, idx[k]):          # 「GreenLeaf」也写成「Green Leaf」
                gaps.setdefault(k, set()).update(gap)
        capital = cat in (ME, *PERSONS) and " " in v and all(_two_ways(w) or w in _FUNCTION for w in v.lower().split())
        out.append((_Form(s, cat, name, also, said=v, short=short, first=named, cased=cased, word=word, gaps=gaps, capital=capital,
                          derived=cat in _THINGS and not named and s not in map(key, (name, *also))), True))
    if person or cat == ME:              # 拼音本身是公开的名字的不要（「小米」的 xiaomi）
        out += [(_Form(p, cat, name, also), False) for p in pinyin_forms(v) if p not in PUBLIC_KEYS]
    elif cat in ("地点", "地址"):                 # 汉字的地名，文里写成拼音（「Shicheng Lanting Hotel」）
        out += [(_Form(p, cat, name, also, derived=True), False) for p in _place_pinyin(v)]
    elif cat in ("公司", "机构", "项目", OTHER) and re.fullmatch(r"[一-鿿]{2,4}", s):      # 单位名、项目名写成拼音（「Qingwu Technology」）
        out += [(_Form(p, cat, name, also, derived=True), False) for p in _han_pinyin(s, 5)]
    return tuple(out)


_EN_BEFORE_ZH = re.compile(r"(?<![A-Za-z0-9'’&-])((?:[A-Z][A-Za-z'’-]+[ ]){0,3}[A-Z][A-Za-z'’-]+)[ ]?$")          # 「Fernhill小学」


@lru_cache(maxsize=512)
def _org_spans(text: str) -> tuple[tuple[int, int, str], ...]:
    """按尾巴认出的单位名占的地方：（开始，结束，类别），可能重叠（_orgs）。"""
    found, orig, text = [], text, simplified(text)        # 繁体按简体认（「離開公司」「相關公司」），位置不变
    for m in _ORG_TAIL_ZH.finditer(text):
        x, y = m.start(), m.end()
        while x > max(0, m.start() - 12) and _han(text[x - 1]):
            x -= 1
        while y < min(len(text), m.end() + 4) and _han(text[y]):
            y += 1
        cuts = set(accumulate(map(len, _segment(text[x:y])), initial=x))
        if m.end() not in cuts and not (text[m.end()] == "里" and {m.end() - 1, m.end() + 1} <= cuts):
            continue                   # 「大学生」「高中文」；分成「局里」「所里」的算
        start = m.start("tail") if m.start() not in cuts and m.start("tail") in cuts else m.start()
        # 「高科技公司」：名字从「公司」前面往前找；「博爱医院」「北京师范大学」分词是一段：从种类前面找
        a = _zh_org_name(text, start)
        if a == start and (n := _EN_BEFORE_ZH.search(text, _back(text, a, 4, True), a)):
            words = n[1].split(" ")
            k = max((i + 1 for i, w in enumerate(words) if w.lower() in _PLAIN_EN | _EN_LEAD), default=0)
            if words[k:] and _en_org_name(words[k:]):
                a = n.start(1) + sum(len(w) + 1 for w in words[:k])   # 「Call Whitcombe诊所」：从「Call」后面算
        if a < start and not public(text[a:start]):     # 「字节跳动科技有限公司」
            found.append((a, m.end(), _ORG_TAILS_ZH[m["tail"]]))
    text = orig
    for m in _ORG_TAIL_EN.finditer(text):
        if span := _en_org(text, m):
            found.append((*span, _ORG_TAILS_EN[m["tail"]]))
    return tuple(found)

def _en_org(text: str, m: re.Match) -> tuple[int, int] | None:
    """英文单位名占的地方（_orgs）。尾巴在后：往前收首字母大写的词（种类并进尾巴，名字最多 4 个词），碰到表单上的词、虚词就停；
    名字只有一个英文常用词的不算（「Royal Hotel」「Cheap Hotel deals」）。尾巴在前（「Hotel Rivoli Vienna」「University of Northbridge」）：往后收。"""
    tail = m["tail"]
    if tail in _ORG_FIRST_EN or tail in _ORG_OF_EN:
        at = m.end() + (3 if tail in _ORG_OF_EN and text.startswith(" of", m.end()) else 0)
        words, ends = [], [at]
        while len(words) < 4 and (n := _EN_NAME_AFTER.match(text, ends[-1])) and n["w"].lower() not in _PLAIN_EN:
            words.append(n["w"])
            ends.append(n.end())
        if (tail in _ORG_FIRST_EN or at > m.end()) and words and _en_org_name(words) and not _branded([tail, *words]):
            return m.start(), ends[-1]
    words, starts = [], [m.start()]
    while len(words) < 7 and (n := _EN_NAME_BEFORE.search(text, _back(text, starts[0]), starts[0])):
        if n["w"] != "&" and n["w"].lower() in _PLAIN_EN | _EN_LEAD and n["w"].lower() not in _ORG_KINDS_EN:
            break
        words.insert(0, n["w"])
        starts.insert(0, n.start())
    while words and words[0] == "&":
        words, starts = words[1:], starts[1:]
    names = list(words)
    while names and names[-1].lower() in _ORG_KINDS_EN:
        names.pop()
    if not names or len(names) > 4 or not _en_org_name(names) or _branded([*words, tail]):
        return None                    # 「Didsbury Premier Inn」：带着人人都知道的牌子
    return starts[0], m.end()


class Pseudonymizer:
    """一轮对话里换代号：apply() 换要发的每一段，final_check() 在发出前把整段外发内容再查一遍。

    entities：本地模型列的（类别，原文）；seen：查到的屏幕描述、总结里认出的专有名词（只在最后一查里用）。
    heard：口述备忘里听着像词典里名字的写法（原文的写法，词典的写法）（homophones.py）：换成词典里那个名字的代号，
    对照表里只记词典的写法；词典的写法现在已经不在词典里（或挪到了「不换」）的不换。
    memory：秘书记住的事里要换代号的值（类别，原文）（secretary/memory.py）：换的时候最先认（在认日期、号码、地址那些
    写法之前，生日这类日期也换），最后一查也认；词典里有的照词典的类别和写法。
    removed：删掉的密钥（类型、几个字，不留原文）；caught：最后一查拦下的（真值、换成的代号、原文里的写法）；
    scanned：发出前再看一遍换掉的（scan），和平常的词同形的、本机模型说是人的那几处（settle）；guessed：程序自己认出来的单位名（_orgs，（类别，原文），词典里没有的）。"""

    def __init__(self, book: Codebook, dictionary: Dictionary, turn: int, entities: Iterable[tuple[str, str]] = (),
                 seen: Iterable[str] = (), heard: Iterable[tuple[str, str]] = (),
                 memory: Iterable[tuple[str, str]] = ()):
        self.book, self.dictionary, self.turn, entities = book, dictionary, turn, list(entities)
        self.removed: list[dict] = []
        self.caught: list[dict] = []
        self.scanned: list[dict] = []
        self.guessed: list[tuple[str, str]] = []
        self._guessed_at, self._guessed_forms = 0, []
        self._rivals: dict[str, set[str]] = {}                                # 程序在要发的字里认出来的单位（notice）：写法（全称、简称）→ 有它的几家的全称
        self._again: dict[str, dict[int, set[str]]] = {}                      # 规则删过的值（_note）：头 4 个字 → 多长 → 哪几个，别处再出现也删（_repeated）
        self._wiped: list[str] = []                                           # 再看一遍列出来的密码：哪一条消息里有都删
        self._unsure: dict[str, tuple[str, str, tuple[str, ...]]] = {}      # 和平常的词同形的人名（小写）：是谁（_forms）
        self._shared: set[str] = set()                                       # 不止一个人、一家单位有的写法（折叠过的）
        # 两头的符号、群名后面的人数不算名字的一部分（tidy）：「青栎发货群(6)」和「青栎发货群」是一个。节名不是固定的那几类的，记成其他：节名自己会说出是谁
        entries = [(cat if cat in (ME, *CATEGORIES) else OTHER, values) for cat, values in dictionary.entries]
        entries = [(cat, values, list(dict.fromkeys(tidy(cat, v) for v in values))) for cat, values in entries]
        # 「Amy老师」：名字是 Amy；「子轩妈妈」是另一个人，词典里没有子轩的，另算一个
        kin = dict.fromkeys(bare for cat, _, new in entries for v in new if _OF_SOMEONE.search(v) and (bare := _title_off(cat, v)))
        entries = [(cat, old, list(dict.fromkeys(_himself(cat, v) for v in new))) for cat, old, new in entries]
        there = {key(v) for _, _, new in entries for v in new}
        entries += [(PERSONS[0], [v], [v]) for v in kin if key(v) not in there]
        pending = list(dict.fromkeys(tidy(OTHER, v) for v in dictionary.pending))
        self._named = {key(v) for _, old, new in entries for v in [*old, *new]}
        keep = [v for v in dictionary.keep if key(v) not in self._named and len(key(v)) >= 2]
        program = {key(v) for v in dictionary.kept}
        self._kept = {(key(v), key(v) in program): v for v in keep}          # （折叠后的词，是不是程序写的）→ 词
        lines = Counter(k for _, old, new in entries for k in {key(v) for v in [*old, *new]})
        self._dict = {}                              # 只有一行有的写法 → 那一行是谁
        for i, (cat, old, new) in enumerate(entries):
            # 真名和别的行一样的（两个张伟）：拿只有他有的那个写法当真名，「张伟」自己不知道是哪一个
            name = next((v for v in new if lines[key(v)] < 2), new[0]) if cat != ME else new[0]
            entries[i] = (cat, old, [name, *(v for v in new if v != name)])
            self._dict |= {key(v): (cat, name, tuple(entries[i][2])) for v in [*old, *new] if lines[key(v)] < 2}
        self._rows = {(cat, new[0]) for cat, _, new in entries}
        rows = {**{key(v): (OTHER, v, (v,)) for v in pending if not self._let(OTHER, v)}, **self._dict}
        # 词典 > 记住的事 > 备忘里的同音写法 > 这个对话已有的代号 > 本地模型列的实体 > 词典「待确认」；同一个写法归谁看 _owner_of
        targets = [(cat, new[0], tuple(new), v, True) for cat, _, new in entries for v in new]
        told = [(cat, _himself(cat, v)) for cat, v in self._split(memory)]
        self._remembered = {key(v) for _, v in told}
        mem = [(*d, v, d[0] in PERSONS) for cat, v in told if not self._let(cat, v)
               for d in [self._dict.get(key(v), (cat, v, (v,)))]]
        targets += mem
        targets += [(*rows[key(name)], h, True) for h, name in heard if key(name) in rows]
        targets += self._coded()
        targets += self._listing(entities)
        targets += [(OTHER, v, (v,), v, True) for v in pending if not self._public(v, OTHER)]
        self._targets = self._with_aliases(targets)
        # 屏幕上认出的没有类别：这一轮列成了地点、没列成人物的，和人名同一个写法的地名（「Georgia」）也按地点看
        kinds = {c: {key(v) for cat, v in entities if cat in c} for c in (PERSONS, ("地点", "地址"))}
        spots = kinds["地点", "地址"] - kinds[PERSONS]
        self._seen = [(OTHER, v, (v,), v, False) for v in seen if key(v) not in NAME_WORDS and not self._public(v, "地点" if key(v) in spots else "")]
        self._know()
        self._memory_forms = _Forms(self._forms(mem))
        whole = [(cat, name, also, v) if key(v) in self._named else (cat, (u := _unlabeled(cat, v)), (u,), u)
                 for cat, name, also, v, _ in self._targets if cat in WHOLE]
        self._whole_forms = _Forms(self._forms([(*t, False) for t in whole if not self._not_number(t[0], t[3])]))
        self._keep_forms = _Forms(form for v in dict.fromkeys(self._kept.values()) for form, _ in _target_forms(KEEP, v, (v,), v, False, False, True, False))

    def _know(self) -> None:
        self._known = self._people(self._targets)
        self._apply_forms = self._known.forms
        self._name_forms = _Forms(f for f in self._apply_forms if f.cat not in WHOLE)
        self._listed_keys = {f.s for f in self._apply_forms}

    def _let(self, category: str, v: str) -> bool:
        """「不换」里写了这个词，整个相等。列成人物的只认他自己写的：程序写进去的压不过「列成人物」。"""
        k = key(v)
        return any(w and identity(category, w) == identity(category, v)
                   for w in (self._kept.get((k, False)), self._kept.get((k, True)) if category not in (ME, *PERSONS) else None))

    def _public(self, v: str, category: str = "") -> bool:
        """人人都知道的名字、城市，不是名字的东西（open_name），或者整个就是「不换」里的一个词；词典里写了的除外。"""
        return key(v) not in self._named and (self._let(category, v) or open_name(v, category))

    def _coded(self) -> list[tuple]:
        """这个对话里已经有代号的值：一直换，公开名单压不过它；「不换」里写了的除外。"""
        return [(c["category"], c["value"], (c["value"],), c["value"], c["category"] in PERSONS) for c in self.book.codes
                if c["category"] not in STRUCTURAL and not self._let(c["category"], c["value"])]

    def _listing(self, items: Iterable[tuple[str, str]]) -> list[tuple]:
        """本地模型列的（换的时候、再看一遍的时候）→ 要找的目标。整个是公开的名字、日期金额的不要（像日期金额的号码除外，_loose）；地址、号码里夹着代号的由 _around_codes 换。
        一个写法里写着几个名字的人（「王芳（Fiona）」）：每个名字都认，用头一个名字的代号；只有一个名字、别的是身份部门的
        （「王秀兰（妈妈）」「王芳 | 设计部」）：只换名字。"""
        out = []
        for cat, v in self._bare(self._split((c, tidy(c, normalize(v).strip())) for c, v in items)):
            if len(key(v)) < (1 if cat in NUMBERS else 2) or CODE_RE.search(v) or not self._loose(cat, v) and (self._public(v, cat) or self._not_number(cat, v)):
                continue
            ns = name_parts(v) if cat in PERSONS else []
            if len(ns) > 1:
                out += [(cat, ns[0], (*ns, v), x, True) for x in (v, *ns)]
            else:
                u = ns[0] if ns else v
                out.append((cat, u, (u,), u, cat in PERSONS))
        return out

    def _with_aliases(self, targets: list[tuple]) -> list[tuple]:
        """加上推出来的别的写法（_aliases）。公开的、不是名字的（「三年级重点班」）没有别的写法要换；推出来的写法自己是公开的名字的不要。"""
        return targets + [(cat, name, also, s, False) for cat, name, also, v, _ in targets if not self._public(v, cat)
                          for s in _aliases(cat, v) if key(s) in self._named or not self._public(s, cat)]

    def _split(self, items: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
        """列的地址、地点、号码只留要换代号的那几截（_pieces）；别的类别、词典里写了的、「不换」里的、人人都知道的不拆。号码是不是平常的词，去掉前面的说明再看。"""
        out = []
        for cat, v in items:
            n = normalize(v).strip()
            labelled = cat in NUMBERS and (end := _label_end(n)) and not _NOT_CODE_BEFORE.search(n[:end])          # 「订单 A1203」看的是 A1203；「型号 A60」整个看
            if cat not in WHOLE or key(v) in self._named or not labelled and self._public(v, cat):
                out.append((cat, v))
                continue
            v = n
            out += [(c, v[a:b]) for c, a, b in _pieces(cat, v)]
        return out

    def _bare(self, items: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """列的人名连着称呼（「子轩爸爸」「Lily妈妈」）：换名字那一截，称呼留在外面（「<人物3>爸爸」），别处只写名字的
        （「子轩去！」）用同一个代号。名字那一截是人人都知道的词（「房东阿姨」的「房东」）：照原样整个换。"""
        out = []
        for cat, v in items:
            bare = _named_by(normalize(v).strip()) if cat in PERSONS else None
            out.append((cat, bare if bare and not self._public(bare, cat) else v))
        return out

    def _dated(self, cat: str, v: str) -> bool:
        """列成地址、号码的日期、时间、金额（「2026-12-20」「有效期至 2027-03-01」「保费 2680 元」）：不换；记住的事里的照换。"""
        v = normalize(v).strip()
        if cat in NUMBERS:
            v = re.sub(rf"^{_LABEL}(?=[¥￥$£€]?[0-9])", "", v)
        return (cat in WHOLE and _only_dates(v) and not re.fullmatch(r"[0-9]{8}|[-+]?[0-9]{1,3}\.[0-9]{3,}", v)      # 20240917 也可能是学号：看前后的字；30.2741 是经纬度
                and not {key(v)} & (self._named | self._remembered))

    def _loose(self, cat: str, v: str) -> bool:
        """列成号码的只有数字和 . , : / -，又像日期、金额、年份：一处一处看（_number_here）。"""
        v = normalize(v).strip()
        return cat in NUMBERS and bool(_LOOSE_NUM.fullmatch(v)) and not {key(v)} & (self._named | self._remembered) and not self._let(cat, v) and (open_name(v, cat) or self._dated(cat, v))

    def _not_number(self, cat: str, v: str) -> bool:
        """列成号码却没有数字的（「学号」「NHS号」是名称，「LEGO City Fire Station」是商品），金额、日期，依据的编号（「关于我的 f10」），
        整个是漏洞、标准的编号的（_PUBLIC_ID、_PUBLIC_WHOLE）：不换。
        几个大写字母的（「KF」）是号码的开头：照换，后面连着的数字一起并进去（_number_bits）。"""
        n = normalize(v).strip()
        if cat in NUMBERS and ((m := _PUBLIC_ID.fullmatch(n)) and not m["kb"] or _PUBLIC_WHOLE.fullmatch(n)):
            return True
        return (self._dated(cat, v) or bool(_EVIDENCE_ID.fullmatch(n))
                or (cat in NUMBERS and not re.search(r"[0-9]", v) and not _CAPS_ONLY.fullmatch(n)))

    def _forms(self, targets) -> list[_Form]:
        """各种写法；人名（targets 里 person 是真的）也认拼音。同一个写法几个目标都有的，归谁看 _owner_of。
        人名和平常的词同形的（_two_ways）：记进 _unsure，独立成词的地方一处一处问（spots），别的写法（「Li Ke」「graceCV」「willyoung88」）照换。
        「你」那一节里小写的是账号，直接换。本机模型列成「其他」的（「May」）：大写开头的才换，小写的也问。"""
        claims: dict[str, list[tuple[_Form, bool, bool, str, bool]]] = {}      # 折叠后的写法 → 谁有它：（写法，分隔符要不要并进去，是不是它自己写着的，从哪个写法来的，是不是词典里的）
        for cat, name, also, v, person in targets:
            loose = self._loose(cat, v)
            short = not loose and cat in NUMBERS and _short(v) and key(v) not in self._named and key(v) not in self._remembered
            s = key(nv := normalize(v))
            if cat in PERSONS and not _number_like(v) and s not in self._named and (bare := _untitled(nv)) and key(bare) in self._named:
                continue                           # 去掉称呼词典里有：由词典那个来认，称呼留在外面
            own = s in self._named or s in map(key, (name, *also))
            for form, merge in _target_forms(cat, name, also, v, person, short or loose, s in self._named, s in self._remembered):
                if loose:
                    form = replace(form, short=False, loose=True)
                if (cat in PERSONS or cat == ME and not v.islower()) and _two_ways(form.s):
                    self._unsure.setdefault(form.s, (cat, name, also))
                    form = replace(form, asked=True)
                elif cat == OTHER and form.s in NAME_WORDS and not person:
                    form = replace(form, capital=True)
                claims.setdefault(form.s, []).append((form, merge, own and (merge or form.digits), s, (cat, name) in self._rows))
        found = {k: self._owner_of(rows) for k, rows in claims.items()}
        for k, rows in claims.items():
            if found[k].shared:                   # 列的「Zhang Wei」就是词典里的张伟：从它推出来的「Wei Zhang」也是他，不算两个人
                roots = [found.get(r[3]) for r in rows]
                found[k] = self._owner_of([(replace(r[0], cat=o.cat, name=o.name, also=o.also) if r[3] != k and o and not o.shared else r[0], *r[1:]) for r, o in zip(rows, roots)])
        for k in self._rivals.keys() & found.keys():          # 推出来的简称，要发的字里还有另一家也是它
            form = found[k]
            if form.derived and self._another(k, form.name):
                found[k] = replace(form, name=form.said or k, also=(), shared=True, exact=())
        self._shared |= {k for k, form in found.items() if form.shared}
        return list(found.values())

    def _another(self, k: str, name: str) -> bool:
        """写法 k 是不是还有别家也有：不是 name，也不是它的全称、简称、别的叫法。"""
        name = key(name)
        return any(other != k and name not in other and other not in name and other not in self._rivals.get(name, ()) for other in self._rivals.get(k, ()))

    def notice(self, texts: list[str]) -> None:
        """换以前先把要发的每一段看一遍（和先换哪一段没有关系）：里面的密码记下来，别的几段里单写也删；程序照尾巴认出来的单位，见 _name_rivals。"""
        for text in texts:
            self.recall(text)
        self._name_rivals(texts)

    def _name_rivals(self, texts: Iterable[str]) -> None:
        """记下程序照尾巴认得出的单位（_org_spans），和简称后面连着说明是另一家的（_other_org）。一个简称两家都有的，
        哪家的代号都不用。"""
        before = {k: set(v) for k, v in self._rivals.items()}
        for text in map(normalize, texts):
            orgs = [(cat, text[a:b]) for a, b, cat in _org_spans(text)]
            orgs = [(cat, v) for cat, v in dict.fromkeys(orgs) if not self._public(v, cat)]
            for cat, v in orgs:
                for w in (v, *_aliases(cat, v)):
                    for form, _ in _target_forms(cat, v, (v,), w, False, False, False, False):
                        self._rivals.setdefault(form.s, set()).add(key(v))
            for forms in (self._name_forms, _Forms(self._forms(self._short_targets(orgs)))):
                for w, v in _namesakes(text, forms):
                    if key(v) not in self._listed_keys:
                        self._rivals.setdefault(w, set()).add(key(v))
                for a, b, form in _finds(text, forms):
                    v = text[a:b]
                    if form.part and key(v) != form.s and not re.search("[0-9_]", v):          # 同名的另一个人（「Zoe Chen」对 Zoe Holt）
                        words = _words_en(v)
                        if not (len(words) > 1 and (self._who(words, "," in v, self._known) or not all(w == form.s or _nameish(w) or w in _SURNAMES_EN for w in words))):
                            self._rivals.setdefault(form.s, set()).add(key(v))
                    elif form.derived and form.shared and key(v) != form.s:                       # 简称后面、前面连着别的（_other_org）
                        self._rivals.setdefault(form.s, set()).add(key(v))
        if new := {k for k, v in self._rivals.items() if v != before.get(k)}:
            self._guessed_at = -1
            if new & (self._listed_keys | {key(w) for w in self._known.given}):
                self._know()

    @staticmethod
    def _short_targets(orgs: Iterable[tuple[str, str]]) -> list[tuple]:
        """程序认出来的单位名和它们的简称。"""
        return [(cat, v, (v,), w, False) for cat, v in orgs for w in (v, *_aliases(cat, v))]

    @staticmethod
    def _owner_of(rows: list[tuple[_Form, bool, bool, str, bool]]) -> _Form:
        """同一个写法有几个目标：只属于一个的归它；属于两个人、两家单位的谁也不归（shared），自己一个代号：不许把两个人并成一个。
        自己写着的（词典里的别名、列出来的写法）压过推出来的（拼音、简称），词典里写着的压过列出来的；真名就是它的压过拿它当别名的。
        在哪儿隔开不一样的（「Li Na」「Lina」）：照原样写着的那一种是谁，记在 exact。只是列出来、没有别的写法的一个名字（「小远」「Zhang Wei」），
        正好是认得的一个人的别名、拼音，就是他。"""
        who = lambda r: ME if r[0].cat == ME else identity(r[0].cat, _spaced(r[0].name))          # noqa: E731
        human = lambda r: r[0].cat in (ME, *PERSONS)          # noqa: E731
        named = lambda rs: [r for r in rs if r[0].cat != ME and key(r[0].name) == r[0].s] or rs          # noqa: E731

        def owners(rs: list) -> dict:
            found = {who(r): r for r in reversed(rs)}
            if len(found) > 1 and not all(map(human, found.values())):
                names = sorted((key(r[0].name) for r in found.values()), key=len)
                if all(a in b for a, b in zip(names, names[1:])):          # 「青梧科技」和「青梧科技有限公司」：是一家
                    return {who(rs[0]): rs[0]}
            return found

        best, exact, several = rows, {}, False
        if len({*map(who, rows)}) > 1:
            if mine := [r for r in rows if r[4] and r[2]]:
                best, several = mine, len(owners([r for r in rows if r[4]])) > 1
            else:
                if known := [r for r in rows if human(r) and (r[0].first or key(r[0].name) != r[0].s)]:
                    best = [r for r in rows if r in known or not human(r)]
                best = [r for r in best if r[2]] or best
            spelled: dict[str, list] = {}
            for r in best:
                if r[2]:
                    spelled.setdefault(identity(r[0].cat, _spaced(r[0].said or r[0].s)), []).append(r)
            exact = {(f := named(rs)[0][0]).said or f.s: f for rs in spelled.values() if len(owners(named(rs))) == 1}
            best = best if len(spelled) > 1 else named(best)
        of = owners(best)
        form = next((r[0] for r in best if not r[0].asked and who(r) in of), best[0][0])
        if len(of) > 1 or several:
            form = replace(form, cat="姓名" if all(map(human, of.values())) else next(r[0].cat for r in best if not human(r)), name=form.said or form.s, also=(), shared=True, exact=tuple(exact.items()))
        gaps = dict(form.gaps)
        for f, merge, *_ in rows:                 # 别的几个的分隔符也认
            for k, g in f.gaps.items() if merge else ():
                gaps[k] = gaps.get(k, set()) | g
        first = any(r[0].first for r in best)
        return form if gaps == form.gaps and first == form.first else replace(form, gaps=gaps, first=first)

    def _people(self, targets) -> _Known:
        """认得的人。他的名和一家单位、一个地方、一个项目推出来的简称一样（「何思远」和「思远文化」的「思远」）：不知道说的是谁，自己一个代号；
        连着姓的（「王思远」）还是一个人。"""
        forms, given, surnames, free, last, unsure = self._forms(targets), {}, {}, {}, {}, set()
        whole = {f.s: f for f in forms}
        for cat, name, also, v, _ in targets:
            if (cat == ME or cat in PERSONS) and (f := whole.get(key(v))):      # 同一个人的拼音写法（ZHANG MINGYUAN）算词典里那个
                if f.shared or f.cat != ME and f.cat not in PERSONS:
                    f = _Form(key(v), cat, name, also)
                family, names = _parts(v)
                surnames.setdefault(f.name, set()).update(family)
                for w in names:
                    given.setdefault(w, {})[f.name] = f
                    if (key(w) not in whole or whole[key(w)].derived) and not _ordinary(w, family) and not _two_ways(w):
                        free[w] = _Form(key(w), "", w, (), part=True, shared=key(w) in whole or key(w) in self._rivals)
                    elif key(w) in whole and whole[key(w)].derived:          # 不当名来认的（和平常的词同形：Rowan）：照样不知道说的是谁
                        unsure.add(key(w))
                for w in family:                   # 认得出来的英文的姓（_last）
                    if (not _han(w[0]) and key(w) not in whole and len(w) >= 4 and w not in _pinyin_surnames() and (not _en_common(w) or w in PLAIN_NAMES)
                            and not _two_ways(w) and not public(w)):
                        last[w] = _Form(key(w), "姓名", w, ())
        every, mine = frozenset().union(*surnames.values()), {f.s for f in free.values()}
        return _Known(_Forms([*(replace(f, shared=True) if f.s in unsure else f for f in forms if f.s not in mine), *(replace(f, family=every) for f in free.values())]), given, surnames, every,
                      _Forms(last.values()))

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
        「不换」里他自己写了、整个相等的原样留着。"""
        if self._let(ME, value):
            return value
        cat, name, also = self._dict.get(key(value), (ME, "", ()))
        if cat == ME or identity(category, value) not in {identity(category, v) for v in (name, *also)}:
            return self.book.code(category, value, self.turn, host=host)
        return self._target(cat, name, also)

    def _target(self, cat: str, name: str, also: tuple[str, ...]) -> str:
        """认得的人、单位的代号。also 里几个人都有的写法（_shared）不拿来找代号。"""
        return ME if cat == ME else self.book.code(cat, name, self.turn, [v for v in also if key(v) not in self._shared])

    def _found(self, form: _Form, v: str, known: _Known) -> str:
        """找到的一处（v：原文里占的那一段）写成什么。v 和这个写法是同一个名字、同一个号的（same_name），用它的代号；词典里写了的名字，
        在哪儿隔开都认（「JackMa」「Jack Ma」）。占得更宽的（名字嵌在用户名里：zhangsan88、zotero_lihua88；larch-api）、隔开的地方不一样的
        （「Lina」对「Li Na」）、几个人都有的写法：自己一个代号，换回来还是原来的写法。"""
        if form.part or form.cat in (ME, *PERSONS) and key(v) != form.s and re.search("[ -]", v):          # 后一种：旁边还连着别的名字（「LINA CHEN」）
            return self._whole(v, known) if key(v) != form.s else self._part(form.name, v, known, form.shared)
        if form.shared:
            f = next((f for k, f in form.exact if same_name(f.cat, k, v)), None)
            return self._target(f.cat, f.name, f.also) if f else self.book.code(form.cat, v, self.turn)
        same = key(v) == form.s
        if not form.said and _han(form.name[0]) and re.fullmatch("[A-Z]([a-z]+|[A-Z]+)", v):          # 「Lina」「LINA」对「李娜」：读音一样，没有词的边界，不当成一个人
            return self.book.code(form.cat if form.cat != ME else "姓名", v, self.turn)
        if same and (form.digits and form.cat not in _MARKED or same_name(form.cat, v, form.said or form.s)
                     or not re.search("[0-9]", v) and (not form.said or form.s in self._named)):
            return self._target(form.cat, form.name, form.also)
        return self.book.code(form.cat if form.cat not in (ME, *PERSONS) else "姓名" if same else "账号", v, self.turn)

    @contextmanager
    def _peek(self):
        """只看位置：里面编的号、删的密码不算数。"""
        book, removed, self.book, self.removed = self.book, self.removed, Codebook(), []
        try:
            yield
        finally:
            self.book, self.removed = book, removed

    # 每一类一个 Finder：在一段还没换过的文字里，给出（开始，结束，换成什么），按位置排好、不重叠

    def _drop(self, kind: str, a: int, b: int) -> tuple[int, int, str]:
        self.removed.append({"type": kind, "chars": b - a})
        return a, b, SECRET

    def _secrets(self, rx: re.Pattern, kind: str) -> Finder:
        def find(text):
            for m in rx.finditer(text):
                g = next((g for g in _SECRET_GROUPS if g in rx.groupindex and m.group(g)), 0)
                self._note(text, *m.span(g))
                yield self._drop(kind, m.start(g), m.end(g))
        return find

    def _passwords(self, whole: str) -> Finder:
        """写明是密码、口令、验证码、令牌的：删掉值（_password_spans）。前面删过、换过一截的，后一截接着看（「密码 <删掉的 key> 和 4821」）。
        列成一串的（标题下面一行一个、表格、JSON）按整段文字 whole 的样子看（_PwLists）：每一截在 whole 里找得到自己的位置。"""
        name, base, lists = None, 0, None

        def find(text: str) -> Iterator[tuple[int, int, str]]:
            nonlocal name, base, lists
            lists = lists or _PwLists(simplified(whole))
            base = whole.index(text, base)
            plain, spans, lettered = simplified(text), [], []
            weak = {m.start(): m for m in _PW_WEAK.finditer(plain)}
            covered = {i for m in weak.values() for i in range(*m.span())}
            strong = [m for m in _PW_LABEL.finditer(plain) if m.start() not in covered]
            stops = [*(m.start() for m in strong), len(plain)]
            names = sorted([*strong, *weak.values(), *_PW_ITS_CODE.finditer(plain)], key=lambda m: m.start())
            clauses, owned = (_pw_clauses(plain), _pw_owned(plain)) if names or name is not None else ([], [])
            rare = _pw_rares(plain) if names else []
            if name is not None:
                spans, name = _password_spans(plain, 0, stops[0], name, clauses, owned)
            ends = {m.start(): m.end() + len(re.match(r"(?:(?:_[A-Za-z]+)+(?![!-~]*[0-9]))?", plain[m.end():m.end() + 60]).group()) for m in strong}          # 代码里的变量名：password_hash
            for m, stop in zip(strong, stops[1:]):
                more, name = _password_spans(plain, ends[m.start()], stop, m.group(), clauses, owned)
                spans += more
                lettered += _pw_lettered(plain, m, clauses, rare)
            k = low = 0
            for n, m in enumerate(names):
                while clauses[k][2] < m.start():
                    k += 1
                spans += _pw_before(plain, m, low, clauses, k, owned)
                if weak.get(m.start()) is m:
                    lettered += _pw_lettered(plain, m, clauses, rare, True)
                    spans += _pw_near_box(plain, m.end(), min([clauses[k][2], *(x.start() for x in names[n + 1:n + 2])]), clauses, owned)
                low = max(low, ends.get(m.start(), m.end()))
            lettered.sort()
            for a, b in lists.settle(text, [*spans, *(x[:2] for x in lettered)], base):
                self._note(text, a, b)
                for x, y, sure in lettered[bisect_left(lettered, (a,)):bisect_left(lettered, (b,))]:
                    self._note(text, x, y, sure)
                yield self._drop(PASSWORD, a, b)
            base += len(text)
        return find

    def _login_urls(self, text: str) -> Iterator[tuple[int, int, str]]:
        """网址里写着「用户:密码@」的：照别的网址换（_url），冒号到 @ 的那一段是密码，别处再出现也删。"""
        for m in _SCHEME_URL.finditer(text):
            if ":" in (m["user"] or ""):
                user, _, word = re.compile(r"[^\s<>\"']*").match(text, m.start("user")).group().partition(":")
                words = {word[:x.start()] for x in re.finditer("@", word)}          # 密码里也有 @ 的，到哪一个 @ 为止说不清：每一种都记
                for v in {x for w in words for x in (w, unquote(w))} - {user}:          # 和用户名一样的：别处写的是用户名、项目名
                    self._note(v)
                yield self._url(text, m, m["scheme"])

    def recall(self, text: str) -> None:
        """他在这个对话里说过的话（原文，只在本机看）：里面当密码删的（_secret_rules），要发的字里再出现也删。"""
        ps = self._protected(text := normalize(text))          # 前几轮发出去的那一份里，换过的、删掉的不看
        with self._peek():
            for _, find in self._secret_rules(text):
                ps = _sub(ps, find)

    def _note(self, text: str, a: int = 0, b: int | None = None, sure: bool = False) -> None:
        """记下规则删掉的一处（text[a:b]），一处里列着几个的一个一个记：带字母又带数字、带符号的 4 个字以上，光是数字的 4 位以上、不像年份；
        光是汉字的 4 个字以上，要原文是用「是」「改成」「叫」说出来的（_PW_SAID_ZH）：冒号、换行后面的多半是说明（「密码：手机验证」）。
        光是字母的（「wu/qing」这样几截的也算）4 个字以上，不是英文常用词（rules/english.txt）、说的不是人和地方（_PW_WHOSE）、不是程序里的名字。说密码是什么的话（「我的生日」「手机号后六位」）不记，别处说的
        多半就是生日、手机号。程序里的变量名（$DB_PASS）不是值。sure：说法上就是值（「use X as the password」），不看像不像人和地方。"""
        value, before = text[a:b], simplified(text[max(0, a - 12):a])
        said = bool(_PW_SAID_ZH.search(before))
        after = "" if b is None else text[b:b + 8]
        other = not sure and _PW_WHERE.search(before) or _PW_IN_NAME.search(value) or not sure and value.istitle() and (_PW_WHOSE.search(before) or _PW_WHO_DID.match(after) or not said and _PW_WHO_DOES.match(after))
        parts = [m.group() for m in re.finditer(r"[^\s、,/|&]+", value) if not _pw_other(value[m.start():m.end() + 8], 0)]
        parts = [value, *parts, *(re.sub("[了啊呀吧哦呢啦]$", "", x) for x in (value, *parts))]
        marks = " <>()[]{}\"'`:;,"
        for v in {x.lstrip(" !?").strip(marks) for x in parts} | {_PW_MARKED.sub("", x).strip(marks + "*_~|") for x in parts}:
            han, digits, letters = re.fullmatch("[一-鿿]+", v), re.fullmatch("[0-9]+", v), re.fullmatch(rf"[{_AZ}]+", v)
            if (len(v) < 4 or v in SECRET or public(v) or _PW_TOLD.search(v) and not re.search(r"[!-~]{4}", v) or re.fullmatch(r"(?:19|20)[0-9]{2}", v)
                    or not re.search(r"[^\W_]", v) or re.fullmatch(r"\$(?:\{\w+\}?|[A-Z]+(?:_[A-Z]+)+)", v) or not (said if han else digits or _pw_odd(v) or _pw_rare(v) and not other)):
                continue
            k = key(v)
            k = v if not letters and (len(k) < 4 or k.isascii() and k.isalpha()) else k          # 「oak!」「wu#qing」去掉符号就是平常的词：照原样找
            self._again.setdefault(k[:4], {}).setdefault(len(k), set()).add(k)

    def _repeated(self, text: str) -> Iterator[tuple[int, int, str]]:
        """规则在这一次要发的任何一处删过的值（_again）又出现：也删，不分大小写、全角半角、中间的横线空格。夹在更长的词、更长的数里的不算
        （6 个字以上、带字母又带别的算）；光是字母的只认整个的词；没有字母汉字的，那一处说得清是钱、时间、数量的（_pw_other）不算。"""
        if not self._again:
            return
        plain, last = simplified(text), 0
        found = []
        for f, idx in (fold(text), (text, range(len(text)))):
            i = 0
            while i < len(f) - 3:
                here = self._again.get(f[i:i + 4], {})
                v = f[i:i + max((n for n in here if f[i:i + n] in here[n]), default=0)]
                if v:
                    a, b = idx[i], idx[i + len(v) - 1] + 1
                    words, letters = re.search(r"[^\W\d_]", v), re.fullmatch(rf"[{_AZ}]+", v)
                    inside = a and _clash(text[a], text[a - 1]) or b < len(text) and _clash(text[b - 1], text[b])
                    if letters and (b - a != len(v) or a and re.match(f"[{_AZ}]", text[a - 1]) or re.match(f"[{_AZ}]", text[b:b + 1])):
                        i += 1
                        continue
                    if "\n" not in text[a:b] and not (inside and (len(v) < 6 or not words)) and (words or not (_pw_other(plain, a) or _PW_AMOUNT.match(plain, b))):
                        found.append((a, b + len(re.match(r"[!#$%^&*+=?~_-]*", text[b:]).group())))
                        i += len(v) - 1
                i += 1
        for a, b in sorted(found):
            if a >= last:
                yield self._drop(PASSWORD, a, b)
                last = b

    def _wipe(self, text: str) -> Iterator[tuple[int, int, str]]:
        """再看一遍列出来的密码（_wiped）：照原文找，也不分大小写、全角半角地找，后面紧跟着的符号一起删。
        不到 6 个字的，夹在一个更长的词、更长的数里的不算（「2580」对「12580 元」）。跨着行的一行删一截：行数不变，彻底删除按第几行找备注（gateway.scrub）。"""
        f, idx = fold(text) if self._wiped else ("", [])
        found = [m.span() for v in self._wiped for m in re.finditer(re.escape(v), text)]
        for k in {key(v) for v in self._wiped} - {""}:
            at = f.find(k)
            while at >= 0:
                b = idx[at + len(k) - 1] + 1
                found.append((idx[at], b + len(re.match(r"[!#$%^&*+=?~_-]*", text[b:]).group())))
                at = f.find(k, at + 1)
        found = [(a, b) for a, b in found if b - a >= 6 or not (a and _clash(text[a], text[a - 1]) or b < len(text) and _clash(text[b - 1], text[b]))]
        last = 0
        for a, b in sorted(found, key=lambda x: (x[0], -x[1])):
            if a >= last:
                yield from (self._drop(PASSWORD, *m.span()) for m in re.compile(r"\S[^\n]*").finditer(text, a, b))
                last = b

    def _gitleaks(self, rule) -> Finder:
        def find(text):
            for a, b in secret_rules.matches(rule, text):
                self._note(text, a, b)
                if rule.id == "curl-auth-user":                  # 「用户:密码」
                    self._note(text[a:b].partition(":")[2])
                yield self._drop(f"gitleaks:{rule.id}", a, b)
        return find

    def _form_names(self, text: str, forms: list[_Form]) -> list[tuple[int, int]]:
        """官方表格的编号在哪几处（_FORM_NAME）。词典里写了的、前后写着是门牌单号的（「储物柜 P60」「分机 P85」）不算；
        是一个更长的名字、还带着别的数字的号码的一部分的（「P85 2231」；「P45/P60」是两张表）也不算。"""
        out = []
        for m in _FORM_NAME.finditer(text):
            (a, b), before = m.span(), text[max(0, m.start() - 24):m.start()]
            named = bool(_FORM_BEFORE.search(before))
            if (not (m["known"] or named or _FORM_AFTER.match(text, b)) or key(m.group()) in self._named or key(m.group()) in self._remembered
                    or not named and (_IS_NUMBER.search(before) or _NAMES_NUMBER.search(before)) or _NOT_FORM_BEFORE.search(before)
                    or _NOT_FORM_AFTER.match(text, b) or _POSTCODE.match(text, a)):
                continue
            if not any(x <= a and b <= y and (x, y) != (a, b) and (f.cat not in NUMBERS or re.search("[0-9]", _FORM_NAME.sub("", text[x:y]))) for x, y, f in forms.around(text, a, b)):
                out.append((a, b))
        return out

    def _private(self, text: str, forms: list[_Form], known: _Known) -> list[tuple[int, int, bool]]:
        """知道是隐私的有哪几处：（开始，结束，是不是认得的人）。名字（词典、记住的事、代号表、列的）、称呼和姓、按写法认的号码和地址、
        按尾巴认的单位名。放行的规则（_release）都压不过它们。"""
        with self._peek():
            return [*((a, b, f.cat in (ME, "姓名", *PERSONS)) for a, b, f in _hits(text, forms)),
                    *((a, b, False) for a, b, _ in _hits(text, self._guesses())),
                    *((a, b, True) for find in (self._called, self._last) for a, b, _ in find(text, known)),
                    *((a, b, False) for a, b, _ in [*self._ruled(text), *self._his_numbers(text)]),
                    *((a, b, False) for a, b, cat in _org_spans(text) if not self._public(text[a:b], cat))]

    def _release(self, text: str, forms: list[_Form], known: _Known) -> Iterator[tuple[int, int, str]]:
        """放行：「不换」里的词、官方表格的编号（_form_names）、漏洞和标准的编号（_public_ids）原样留着，后面的都不动它。
        换、最后一查、再看一遍都用它。锁住的只是那几个字本身；碰着一处知道是隐私的（_private），就不放：「不换」有「阳光」，「阳光诊所」
        「阳光路 8 号」照换。唯一的例外是他自己写在「不换」里的、和那一处整个相等的词。"""
        out = [*self._form_names(text, forms), *self._public_ids(text, forms)]
        hits = _hits(text, self._keep_forms)
        private = _near(self._private(text, forms, known) if hits else [])
        for a, b, form in hits:
            if all((x, y) == (a, b) and self._let(ME if person else OTHER, text[a:b]) for x, y, person in private(a, b) if x < b and a < y):
                out.append((a, b))
        last = 0
        for a, b in sorted(out):
            if a >= last:
                yield a, b, text[a:b]
                last = b

    def _ruled(self, text: str) -> list[tuple[int, int, str]]:
        """光用规则（_shapes）的话这段文字会动哪几处：（开始，结束，哪一样规则）。只看位置，不编号、不记删了什么。"""
        left, out = [(0, len(text))], []
        with self._peek():
            for name, find in self._shapes():
                rest = []
                for a, b in left:
                    at = a
                    for x, y, _ in find(text[a:b]):
                        out.append((a + x, a + y, name))
                        rest.append((at, a + x))
                        at = a + y
                    rest.append((at, b))
                left = [p for p in rest if p[0] < p[1]]
        return out

    def _listed(self, text: str) -> Iterator[tuple[int, int, str]]:
        """列的整段地址、地点、号码（_whole_forms）：规则会把它切开、只换掉其中一截的，整段换成一个代号；和规则认的一段搭着边的
        并成一段。规则自己能整个换掉的留给规则（类别更准，列的也可能只是半截），规则碰不到的留给「名字」那一步；
        在一段日期、金额里面的，碰着要删的高熵串的，是一个更长的人名、公司名的一部分的（「Didsbury」对「Kwik Fit Didsbury」），不动。"""
        hits = _hits(text, self._whole_forms)
        if not hits:
            return
        ruled, last = _near(self._ruled(text)), 0
        for a, b, form in hits:
            if any(x <= a and b <= y and (x, y) != (a, b) for x, y, _ in self._name_forms.around(text, a, b)):
                continue
            over = [(x, y, name) for x, y, name in ruled(a, b) if x < b and a < y]
            cut = [(x, y) for x, y, name in over if name not in _HOLD]
            if not cut or any(x <= a and b <= y or name == "高熵串" for x, y, name in over):
                continue
            start, end = max(last, min(a, *(x for x, _ in cut))), max(b, *(y for _, y in cut))
            yield start, end, self._found(form, text[a:b], self._known) if (start, end) == (a, b) else self._code(form.cat, text[start:end])
            last = end

    def _url(self, text: str, m: re.Match, scheme: str) -> tuple[int, int, str]:
        rest = (m["rest"] or "").rstrip(".,;:!?)]}'\"")
        end = m.end("port") if m["port"] else m.end("host")
        end += len(rest)
        if m.groupdict().get("user") == "git":           # ssh://git@主机：git 是登录用的名字，不是账号密码
            scheme += "git@"
        elif m.groupdict().get("user") is not None:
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
            if _bare_host(m):
                yield self._url(text, m, "")

    def _han_urls(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _HAN_URL.finditer(text):
            yield m.start(), m.end(), self._code("网址", m.group())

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
            if not (public(m.group()) or common(m.group())):           # 「/Volumes/team」是共享盘，不是谁的名字
                yield m.start(), m.end(), self._code("路径", m.group())

    def _random(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _TOKEN.finditer(text):
            if is_random(m.group()):
                yield self._drop("高熵串", m.start(), m.end())

    def _regex(self, rx: re.Pattern, category: str, ok: Callable[[str], bool] = lambda s: True,
               group: str | int = 0) -> Finder:
        """在 _flat 过的文字上找，值照原文。"""
        def find(text):
            flat = _flat(text)
            for m in rx.finditer(flat):
                g = group if isinstance(group, int) or m.group(group) else 0
                a, b = m.span(g)
                if b > a and ok(m.group(g)) and not (category in _GROUPED and re.search(r"[0-9][^0-9A-Za-z]+[0-9]", m.group(g)) and _cut_run(flat, a, b)):
                    yield a, b, self._code(category, text[a:b])
        return find

    def _streets(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _ADDR_EN.finditer(text):
            if _a_street(m):
                yield m.start(), m.end(), self._code("地址", m.group())

    def _plates(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _PLATE.finditer(text):
            if not (m["low"] and (_en_common(m["low"]) or m["low"] in _FUNCTION)):          # 「fy25 was」
                yield m.start(), m.end(), self._code("车牌", m.group())

    def _ibans(self, text: str) -> Iterator[tuple[int, int, str]]:
        """校验位对的才是；后面连着别的词的（「… 1332 for me」），一截一截去掉再看。"""
        for m in _IBAN.finditer(_flat(text)):
            v = m.group()
            while v and not iban_ok(v):
                v = v.rpartition(" ")[0]
            if len(v) >= 15:
                yield m.start(), m.start() + len(v), self._code("银行账户", text[m.start():m.start() + len(v)])

    def _coordinates(self, text: str) -> Iterator[tuple[int, int, str]]:
        """经纬度：两个数一个到 90、一个到 180；一个 10 以上，或者都有 4 位以上小数、不都比 1 小（「loss 0.2341 0.1987」不是）。"""
        flat, out = _flat(text), []
        for m in _COORDS.finditer(flat):
            nums = [re.search(r"([0-9]+)\.([0-9]+)", m[g]) for g in "ab"]
            low, high = sorted(float(n.group()) for n in nums)
            if low <= 90 and high <= 180 and (high >= 10 or high >= 1 and all(len(n[2]) >= 4 for n in nums)):
                out.append(m.span())
        out += [m.span() for m in _DMS.finditer(text)] + [m.span("v") for m in _ONE_COORD.finditer(flat)]
        last = 0
        for a, b in sorted(out, key=lambda x: (x[0], -x[1])):
            if a >= last:
                b -= len(text[a:b]) - len(text[a:b].rstrip())
                yield a, b, self._code("地址", text[a:b])
                last = b

    def _references(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _REFERENCE.finditer(text):
            yield *m.span(m.lastgroup), self._code("编号", m[m.lastgroup])

    def _rooms(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _ROOM_NO.finditer(text):
            if key(m[m.lastgroup]) not in self._listed_keys:          # 本地模型列了的，留给「名字」那一步，类别照它的
                yield *m.span(m.lastgroup), self._code("地址", m[m.lastgroup])

    def _his_numbers(self, text: str) -> Iterator[tuple[int, int, str]]:
        """前面写着是他的单号、证件号的一整个（漏洞号除外）；写着是号码、订单、账号的一串数字；写着是账号、用户名的。"""
        found = [(m.span("v"), "单号") for m in _HIS_VALUE.finditer(text) if not _VULNERABILITY.fullmatch(m["v"]) and not _only_dates(m["v"])]
        found = [((a, m.end()), cat) if (m := _NUM_REST.match(text, b)) else ((a, b), cat) for (a, b), cat in found]          # 「取票号 482,913」「学号 2013.4417」：整个是一个号
        found = [((a, b), cat) for (a, b), cat in found if not ("." in text[a:b] and _only_dates(text[a:b]) and _COUNTED.match(text, b))]          # 「单号 2680.50 元」
        found += [(m.span("v"), "号码") for m in _LABELLED_NUM.finditer(_flat(text))] + [(m.span("v"), "账号") for m in _HIS_LOGIN.finditer(text)]
        last = 0
        for (a, b), cat in sorted(found):
            if a >= last:
                yield a, b, self._code("号码" if re.fullmatch("[0-9 ]+", text[a:b]) else cat, text[a:b])
                last = b

    def _wechat(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _WECHAT.finditer(text):
            g = "v" if m["v"] else "w"
            if any(x <= m.start(g) and m.end(g) <= y and (x, y) != m.span(g) for x, y, _ in self._name_forms.around(text, *m.span(g))):          # 「微信 <Larchmere Labs>」
                continue
            if re.search("(?i:is|was)[ ]*$", text[m.start():m.start(g)]) and not re.search("[0-9_-]", m[g]):          # 「WeChat is available」
                continue
            yield m.start(g), m.end(g), self._code("账号", m.group(g))

    def _handles(self, text: str) -> Iterator[tuple[int, int, str]]:
        b = 0
        for m in _HANDLE.finditer(text):
            if m.start() >= b and m.group()[1:].lower() not in (_NPM_SCOPES if text[m.end():m.end() + 1] == "/" else _NOT_HANDLES):
                b = self._name_end(text, m.end())
                yield m.start(), b, self._code("账号", text[m.start():b])

    def _user_at_host(self, text: str) -> Iterator[tuple[int, int, str]]:
        b = 0
        for m in _USER_AT_HOST.finditer(text):
            if m.start() < b or self._splits_name(text, m.start()):
                continue
            b = self._name_end(text, m.end())
            yield m.start(), b, self._code("邮箱" if m.group().lower().endswith("@localhost") else "账号", text[m.start():b])

    def _phones_intl(self, text: str) -> Iterator[tuple[int, int, str]]:
        flat = _flat(text)
        for m in _PHONE_INTL.finditer(flat):
            s = _intl(m.group())
            if s:
                x, s = _unwrap(s)
                a, b = m.start() + x, m.start() + x + len(s)
                if not _cut_run(flat, a, b):
                    yield a, b, self._code("电话", text[a:b])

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

    def _places(self, text: str) -> Iterator[tuple[int, int, int]]:
        """城市以下的区县、乡镇、村：（开始，结束，把握）。把握 2：算；1：单独一个「XX区」，后面跟着路名才算；0：跟着门牌才算。"""
        for m in _PLACE.finditer(text):
            if area := m["area"]:
                a, last = m.start(), m["base"][-1]
                if _ESTATE.search(text, max(0, m.end("area") - 12), m.end("area")):
                    continue                                     # 「丽景花园东区」
                if last in _NOT_DISTRICT or any(c in _ADDR_STOP for c in m["base"]) and m["base"] + "区" not in _words():
                    continue
                maybe = last in _MAYBE_DISTRICT
                sure = m["towns"] or (text[a - 1:a] in ("市", "省") and not (maybe and area[0] in "老新主旧中古市"))
                if a and text[a - 1:m.end("area")] in _words():          # 前面没有「市」的三个字的区：「北京石景山区」
                    a, maybe = a - 1, False
                yield a, m.end(), 2 if sure else 0 if maybe else 1
            elif m["village"]:
                yield m.start(), m.end(), 2
            else:
                name = text[max(0, m.start() - 3):m.start() - 1]
                if public(name + "市") or (len(name) == 2 and all(map(_han, name)) and name[1] not in _NOT_CITY
                                          and not any(c in _ADDR_STOP or c in "区县镇省" for c in name)):
                    yield m.start(), m.end(), 2

    def _name_start(self, text: str, end: int, suffix: int, floor: int, road: bool) -> int:
        """text[:end] 末尾的路名、小区名从哪个字开始（末尾 suffix 个字是「路」「花园」，不算名字本身）。往左一个词一个词看：
        到不是汉字的、已经换了的人名公司名、「住在」「送到」「地址」这类词为止；不往名字中间切，拿不准的多带上。没有名字返回 end - suffix。"""
        a = end
        while a > floor and end - a < 16 and _han(text[a - 1]):
            a -= 1
        a += max((y for _, y, _ in _hits(text[a:end], self._name_forms)
                  if a + y <= end - (suffix and suffix + 1)), default=0)
        name, at = end - suffix, end
        for w in reversed(_segment(text[a:end])):
            if at > name:                                  # 「路」「花园」自己
                at -= len(w)
                continue
            own = len(_STREET_PART.sub("", re.sub(_ESTATE.pattern, "", text[at:name])))       # 名字本身有几个字了
            ends = w[-1] in _STOP_ENDS
            if road and own == 0:                          # 「学校路」「过街楼路」：路名总得有个名字
                stop = w in _STOP_ENDS or w in _PRONOUNS
            else:
                stop = w in _STOP_WORDS or ends and (len(w) > 1 or own == 1) or own == 0 and w in _STOP_CHARS
            if stop:
                at -= own == 1 and w[-1] in "去往进于过"          # 「去过于家胡同」：切成「过于、家」，是「于家」
                break
            if own >= 2 and (w[-1] in _STOP_CHARS | _STOP_LATER | _ADMIN or len(w) + name - at > 12
                             or w in CITIES and _city_prefix(text[at - len(w):end]) >= len(w)):
                at -= len(w) == 1 and w not in _STOP_ENDS | _ADMIN and text[at - 2:at - 1] in _AFTER_PLACE      # 「在来广营西路」
                break
            at -= len(w)
        return min(at, end - suffix)

    def _addresses(self, text: str) -> Iterator[tuple[int, int, str]]:
        places = {b: a for a, b, _ in self._places(text)}
        found = [(m.start(), m.end(), m) for m in _ADDR_ZH.finditer(text)]
        found += [(b, m.end(), None) for b in places if text[b - 1] == "村" and (m := _VILLAGE_NO.match(text, b))]
        last = 0
        for at, end, m in sorted(found, key=lambda f: f[:2]):
            floor = max([last, *(b for b in places if b <= at)])
            if m is None:
                a = at
            elif road := m["road"]:
                a = self._name_start(text, at + len(road), len(road), floor, True)
                if a == at and a not in places or _NOT_ROADS.search(text[max(0, a - 1):at + len(road)]):
                    continue                                       # 没有路名：不像门牌
            else:
                name = at - 1 if text[at - 1:at] == " " else at     # 前面的小区、大楼名，隔不隔空格一样：「金沙湖畔花园 7 幢」一起换
                estate = _ESTATE.search(text, max(0, name - 12), name)
                core = estate.start("part") if estate and re.search("[0-9 ]", estate["part"]) else name          # 「花园 3 期」的「 3 期」不在名字里
                a = name if name in places else self._name_start(text, core, core - estate.start() if estate else 0, floor, False)
                # 「花园」前面真有个名字，不是「隔壁小区」「学生公寓」
                good = estate and (name in places or a in places or not _NOT_NAMES.fullmatch(text[a:estate.start()]))
                if (m["named"] or m["dashed"]) and not good:
                    continue                                       # 光是「5 号楼」「A 座」「7-2-301」：前面有小区名才算
                if estate and not good:
                    a = self._owner(text, name, 6, _ADMIN)         # 「隔壁小区 5 号楼 2 单元 301」
                elif a == name and name not in places:
                    a = at
            if a in places:
                a = places[a]                                      # 前面连着的区县、乡镇一起换
            elif a > 0 and text[a - 1] in "镇乡村":
                a = self._owner(text, a - 1, 3, _ADMIN)            # 前面只有镇：「瓶窑镇凤都路88号」
            elif text[a - 1:a] == "的" and a - 1 in places and places[a - 1] >= last:
                yield places[a - 1], a - 1, self._code("地点", text[places[a - 1]:a - 1])      # 「滨江区的江南大道 1288 号」
            a = max(a, last)
            a += _city_prefix(text[a:end])
            last = end
            yield a, end, self._code("地址", text[a:end])

    def _absorb(self, ps: list[Piece], cats: tuple[str, ...], category: str, before: re.Pattern, after: re.Pattern,
                both: tuple[str, ...] = (), fit: re.Pattern | None = None) -> list[Piece]:
        """紧挨着 cats 这几类代号的零头（前面的 before、后面的 after）并进去：连同那个代号换成一个新的代号，换回还是原来的写法；
        category 是空的，新代号和原来的同一类。both 这几类的代号要前后都有零头才并。给了 fit 的，只并真值整个合 fit 的代号。"""
        out = list(ps)
        for i, (t, done) in enumerate(out):
            c = self.book.get(t) if isinstance(t, _Coded) else None          # 上一遍换的代号，那一遍已经并过
            if not c or c["category"] not in (*cats, *both):
                continue
            value = t.was
            if fit and not fit.fullmatch(value):
                continue
            m = after.match(out[i + 1][0]) if i + 1 < len(out) and not out[i + 1][1] else None
            n = before.search(out[i - 1][0]) if i > 0 and not out[i - 1][1] else None
            if c["category"] not in cats and not (m and n):
                continue
            if m:
                value += m.group()
                out[i + 1] = (out[i + 1][0][m.end():], False)
            if n:
                value = n.group() + value
                out[i - 1] = (out[i - 1][0][:n.start()], False)
            if m or n:
                out[i] = (_Coded(self._code(category or c["category"], value), value), True)
        return [p for p in out if p[0]]

    def _longer(self, ps: list[Piece], forms: list[_Form], known: _Known) -> list[Piece]:
        """长的名字赢：把代号换回真名再找 forms，找到的一段里有整个的代号、也有露着的字（「<Willow> 合唱团」对「Willow 合唱团」），
        连代号一起换成这个名字的代号。只切开露着的字，不切开代号、删掉的密钥；认得的人只写了名的（part）不算。"""
        spans, s = [], ""
        for t, done in ps:
            c = self.book.get(t) if done else None
            r = (t.was if isinstance(t, _Coded) else c["value"]) if c else t
            spans.append((len(s), len(s) + len(r), t, done, bool(c)))
            s += r
        if not any(code for *_, code in spans):
            return ps
        hits, near = [], _near(spans)
        for a, b, form in _hits(s, _Forms(f for f in forms if not f.part)):
            inside = [(x, y, done, code) for x, y, _, done, code in near(a, b) if x < b and a < y]
            if (any(code for *_, code in inside) and all(code and a <= x and y <= b or not done for x, y, done, code in inside)
                    and re.search(r"[^\W_]", "".join(s[max(a, x):min(b, y)] for x, y, done, code in inside if not done))):
                hits.append((a, b, self._found(form, s[a:b], known)))
        if not hits:
            return ps
        out: list[Piece] = []

        def keep(lo: int, hi: int) -> None:
            for x, y, t, done, code in near(lo, hi):
                if x < hi and lo < y:
                    out.append((t, done) if done else (s[max(lo, x):min(hi, y)], False))
        at = 0
        for a, b, new in hits:
            keep(at, a)
            out.append((new, True))
            at = b
        keep(at, len(s))
        return [p for p in out if p[0]]

    def _doors(self, ps: list[Piece]) -> list[Piece]:
        """门牌零头（「Flat 2」「no. 212」「Unit 5」）并进地址、地点的代号。"""
        return self._absorb(ps, ("地址", "地点"), "地址", _DOOR_BEFORE, _DOOR_AFTER)

    def _number_bits(self, ps: list[Piece]) -> list[Piece]:
        """号码、编号的代号连着横线（各种横线，两边可以有空格）的字母、数字（列的只是「KF」或「0183」，原文是「KF – 0183」），
        只有字母或只有数字、中间隔着空格的另一半（「KF 0183」）：并进去，整个是一个代号。说明、公开的名字（「NHS 485…」）不并。"""
        cats, never = (*NUMBERS, "编号"), re.compile("(?!)")
        ps = self._absorb(ps, cats, "", _NUM_BEFORE, _NUM_AFTER)
        ps = self._absorb(ps, cats, "", never, _DIGITS_AFTER, fit=_CAPS_ONLY)
        return self._absorb(ps, cats, "", _CAPS_BEFORE, never, fit=_DIGITS_ONLY)

    def _grades(self, ps: list[Piece]) -> list[Piece]:
        """年级、班、群并进班级、学校的代号：「Year 3 <Willow 班>」「<Year 3 Willow>班」「<明德小学>三(2)班家长群」整个是一个代号；
        夹在年级和「班」中间的人名也是班名（「Year 3 <Willow> 班」）。公司名的行业、法律后缀并进公司的代号（「<Kessler Logistik> GmbH」
        「<Brightwave> Technologies」）。"""
        ps = self._absorb(ps, _CLASS_CATS, "机构", _GRADE_BEFORE, _CLASS_AFTER, both=PERSONS)
        return self._absorb(ps, ("公司", "机构", OTHER), "公司", re.compile("(?!)"), _ORG_AFTER)

    def _units(self, ps: list[Piece]) -> list[Piece]:
        """英文的单位名被代号切开（列的只是「Rivoli」「Shicheng」，文里是「Hotel Rivoli Vienna」「Shicheng Lanting Hotel」）：公司、机构、
        地点、其他的代号两边紧挨着的首字母大写的词（每边最多三个，中间只隔一个空格），连同代号的真值里，有表示单位的词（_UNIT_EN）：
        整串换成一个代号。不算：句首的词、平常的词（Meet、Monday、The；表示单位的词除外，后面那一边表单上的词紧跟着表示单位的词的也算：
        「<Brindle> Street Café」）、另一个代号；后面跟着小写的词时，
        末尾那几个不表示单位的词说的是那个词（「<公司1> London office」）；一边是人人都知道的牌子，那一边不并（「<地点1> Premier Inn」）。"""
        out = list(ps)
        for i, (t, done) in enumerate(out):
            c = self.book.get(t) if isinstance(t, _Coded) else None
            if not c or c["category"] not in _UNIT_CATS:
                continue
            left = out[i - 1][0] if i > 0 and not out[i - 1][1] else ""
            right = out[i + 1][0] if i + 1 < len(out) and not out[i + 1][1] else ""
            lw, start = [], len(left)
            while len(lw) < 3 and (m := _CAP_BEFORE.search(left, 0, start)):
                if m["w"].lower() not in _UNIT_EN and (m["w"].lower() in _PLAIN_EN or _SENTENCE_START.search(left, 0, m.start())):
                    break
                lw.insert(0, m["w"])
                start = m.start()
            rw, ends = [], [0]
            while len(rw) < 3 and (m := _CAP_AFTER.match(right, ends[-1])):
                w = m["w"].lower()
                if w in _PLAIN_EN and w not in _UNIT_EN:      # 表单上的词（Street、Booking）：紧跟着表示单位的词才算（「Street Café」）
                    if w in _NOT_SURNAMES or len(rw) == 2 or not ((n := _CAP_AFTER.match(right, m.end())) and n["w"].lower() in _UNIT_EN):
                        break
                    rw.append(m["w"])
                    ends.append(m.end())
                    m = n
                rw.append(m["w"])
                ends.append(m.end())
            if rw and (n := _LOWER_NEXT.match(right, ends[-1])) and n["w"] not in _NOT_SURNAMES:
                while rw and rw[-1].lower() not in _UNIT_EN:
                    rw.pop()
                    ends.pop()
            if _branded(lw):
                lw, start = [], len(left)
            if _branded(rw):
                rw, ends = [], [0]
            said = t.was
            value = left[start:] + said + right[:ends[-1]]
            if not (lw or rw) or not any(w.lower() in _UNIT_EN for w in [*lw, *said.split(), *c["value"].split(), *rw]) or key(value) in PUBLIC_KEYS:
                continue
            if lw:
                out[i - 1] = (left[:start], False)
            if rw:
                out[i + 1] = (right[ends[-1]:], False)
            out[i] = (_Coded(self._code(c["category"] if c["category"] in ("公司", "机构") else "机构", value), value), True)
        return [p for p in out if p[0]]

    def _tails(self, ps: list[Piece]) -> list[Piece]:
        """代号后面紧挨着的叫法并进去：公司、机构的种类和尾巴（「<明德>实验小学」「<启岚>网络科技有限公司」），部门、小组、产品
        （「<青藤>后端组」「<青藤>云」「<青藤>研发部」），地名的县、区、乡、
        镇、村和 County、District 这些（「<临桂>县」「<Shicheng> County」）。中文的按分词看（_dept、_admin）：「<青藤>的」「<青藤>部署了」
        「<青藤>组织的活动」「<临桂>县城」不并。"""
        out = list(ps)
        for i, (t, done) in enumerate(out):
            c = self.book.get(t) if isinstance(t, _Coded) else None
            if not c or i + 1 >= len(out) or out[i + 1][1]:
                continue
            after, n, cat, said = out[i + 1][0], 0, "", t.was
            if (c["category"] in ("公司", "机构", OTHER) and (t := _ORG_TAIL_ZH.match(after))
                    and not (t["tail"] == "科技" and re.match(r"[园城馆局厅部]", after[t.end():t.end() + 1]))):
                n, cat = t.end(), _ORG_TAILS_ZH[t["tail"]] if c["category"] == OTHER else c["category"]
            elif c["category"] in ("公司", "机构", OTHER) and (n := _dept(after)):
                cat = "公司" if c["category"] == OTHER else c["category"]
            elif (c["category"] in ("地点", OTHER) and not re.search(r"[县区市乡镇村道]$", said)        # 「<大坪村>村委会」不再并
                  and (n := _admin(after) or ((m := _ADMIN_EN.match(after)) and m.end()))):
                cat = "地点"
            if n:
                out[i] = (_Coded(self._code(cat, said + after[:n]), said + after[:n]), True)
                out[i + 1] = (after[n:], False)
        return [p for p in out if p[0]]

    def _glue(self, ps: list[Piece]) -> list[Piece]:
        """代号旁边的零头并进代号：号码的另一半（_number_bits）、英文单位名的其余几个词（_units）、部门产品和县区乡镇村（_tails）、
        年级和班、公司的法律后缀（_grades）。"""
        return self._grades(self._tails(self._units(self._number_bits(ps))))

    def _orgs(self, text: str) -> Iterator[tuple[int, int, str]]:
        """程序自己认的单位名，不靠本地模型列：认尾巴，尾巴前面那一截是名字。中文的尾巴见 _ORG_TAIL_ZH，名字见 _zh_org_name（前面也可以是
        英文名：「Fernhill小学」）；英文的尾巴见 _ORG_TAIL_EN，名字是尾巴前面 1–4 个首字母大写的词（_en_org），「Hotel Rivoli」
        「University of Northbridge」尾巴在前。人人都知道的、常用词拼成的、「不换」里的不换。认出来的当拿不准一样先换掉，记进 guessed，
        以后和本地模型列的一样交给 secretary/names.py 判断。词典、列的名字正好是它的，照那个的类别；把它包在里面、和它交叉的，
        里面有人名的，让给那个名字（_names），代号旁边的零头再由 _glue 并进去；里面是地方、单位、项目的名字（「<岚溪县>文化旅游局」），
        整个换成一个单位。尾巴要在分词的一段的末尾：「大学生」「科技园」不算。"""
        found = _org_spans(text)
        last = 0
        for a, b, cat in sorted(found, key=lambda f: (f[0], -f[1])):
            v = text[a:b]
            if a < last or self._public(v, cat):
                continue
            names = self._apply_forms.around(text, a, b)
            same = next((f for x, y, f in names if (x, y) == (a, b) and not (f.shared and f.s != key(v))), None)
            if not same and any(x < b and a < y and not (a <= x and y <= b)
                                or a <= x and y <= b and f.cat not in _THINGS and not _same_kind(f.cat, cat) for x, y, f in names):
                continue                   # 词典、列的名字把它包在里面或者交叉；里面有人名（「<薇薇>花店」「<Sarah> Rivoli Hotel」）
            if not same and any(x == a and text[y:y + 1] == " " and _han(text[y + 1:y + 2]) for x, y, f in names):
                continue                   # 「<PureGym> 健身房」：列的英文名后面隔着空格的中文叫法留在外面，和别处的 <PureGym> 是一个代号
            if not same and any(x == a and y < b and _same_kind(f.cat, cat) and _dept(text[y:b]) == b - y
                                and not ((t := _ORG_TAIL_ZH.match(text, y)) and t.end() == b) for x, y, f in names):
                continue                   # 「<青藤>客服中心」：同一类的名字后面只是部门，由 _tails 并进它的代号
            if same:
                yield a, b, self._found(same, v, self._known)
            else:
                if key(v) not in self._named and (cat, v) not in self.guessed:
                    self.guessed.append((cat, v))
                yield a, b, self._code(cat, v)
            last = b

    def _org_shorts(self, text: str) -> Iterator[tuple[int, int, str]]:
        """程序认出来的单位名的简称（_org_bare：「Fernhill」「明德」）：用那个单位名的代号。只在名字、称呼、姓都换过以后剩下的字里找。"""
        for a, b, form in _hits(text, self._guesses()):
            yield a, b, self._found(form, text[a:b], self._known)

    def _guesses(self) -> list[_Form]:
        """guessed 里的单位名和它们的简称的写法（最后一查也用）。"""
        if self._guessed_at != len(self.guessed):
            given = {key(w) for w in self._known.given}          # 也是认得的人的名：不知道说的是谁
            self._guessed_forms = _Forms(replace(f, shared=True) if f.derived and f.s in given else f for f in self._forms(self._short_targets(self.guessed)))
            self._guessed_at = len(self.guessed)
        return self._guessed_forms

    def _districts(self, text: str) -> Iterator[tuple[int, int, str]]:
        """区县、乡镇、村（_places）。是一个更长的单位名（按尾巴认的、词典里的、列的）的一截的不换（「岚溪县农业农村局」「岚溪县新村小学」），
        留给 _orgs、_names 整个换。"""
        longer = None
        for a, b, sure in self._places(text):
            of = None
            if m := _STREET.match(text, b):
                b = m.end()
            else:
                of = _STREET_OF.match(text, b)
            if sure + bool(m or of) < 2:
                continue
            if longer is None:
                longer = _near([*_org_spans(text), *_hits(text, self._name_forms)])
            if any(x <= a and b <= y and (x, y) != (a, b) for x, y, _ in longer(a, b)):
                continue
            yield a, b, self._code("地点", text[a:b])
            if of:
                yield of.start("v"), of.end("v"), self._code("地点", of["v"])

    def _keep_numbers(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _KEEP_NUM.finditer(text):
            yield m.start(), m.end(), m.group()

    def _numbers(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _NUM.finditer(_flat(text)):
            x, s = _unwrap(m.group())
            if len(_digits(s)) >= 7:
                yield m.start() + x, m.start() + x + len(s), self._code("号码", text[m.start() + x:m.start() + x + len(s)])

    def _zh_numbers(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _ZH_NUM.finditer(text):
            d = m.group().translate(_ZH_DIGITS)
            yield m.start(), m.end(), self._code("电话" if re.fullmatch(r"1[3-9][0-9]{9}", d) else "号码", d)

    def _splits_name(self, text: str, at: int) -> bool:
        """从 at 开始换会把一个名字从中间切开（「<Tobias Kestrelton>-4402118830217765」）：留给「名字」那一步，剩下的号码由「长数字」换。"""
        return self._name_end(text, at) > at

    def _name_end(self, text: str, at: int) -> int:
        """换到 at 为止会把一个名字从中间切开的（「bob@Larchmere Labs」）：连着换到名字的结尾。"""
        return max((y for x, y, _ in self._name_forms.around(text, at, at) if x < at < y), default=at)

    def _code_tokens(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _CODE_TOKEN.finditer(_flat(text)):
            if any(len(_digits(part)) >= 6 for part in m.group().split("-")) and not self._splits_name(text, m.start()):
                yield m.start(), m.end(), self._code("编号", text[m.start():m.end()])

    def _segmented(self, text: str) -> Iterator[tuple[int, int, str]]:
        """每一段数字都不到 6 位的分段编号（_SEGMENTED）。全是大写、两段以上有数字、加起来至少 5 位、不是日期的，自己就算；
        前后写着是编号的（_CODE_BEFORE、_CODE_AFTER），一段数字、小写的也算。漏洞、标准、型号（_PUBLIC_CODE、_STANDARD）不算；
        词典里有的、本地模型列了的，留给「名字」那一步。前面写着是他的单号的（_HIS_NUMBER），长得像标准号也算；写着「编号」「订单」的，
        只有整个是一种公开的编号（_PUBLIC_WHOLE）才不算。"""
        for m in _SEGMENTED.finditer(text):
            (a, b), v, head = m.span(), m.group(), m["head"].lower()
            his = bool(_HIS_NUMBER.search(text, max(0, a - 40), a))
            labelled = his or bool(_CODE_BEFORE.search(text, max(0, a - 60), a))
            everyones = _PUBLIC_WHOLE.fullmatch(v) if labelled else _PUBLIC_CODE.match(v)
            if _VULNERABILITY.fullmatch(v) or not his and everyones or _NOT_CODE_BEFORE.search(text, max(0, a - 30), a) or key(v) in self._listed_keys:
                continue
            segments = re.split(_DASH + "|/", m["rest"])[1:]
            nums, letters = [n for x in segments if (n := _digits(x))], [w for x in (head, *segments) for w in re.findall("[a-z]+", x)]
            total, upper = sum(map(len, nums)), v == v.upper()
            labelled = labelled or bool(_CODE_AFTER.match(text, b)) and len(nums) > 1
            if not head and not (labelled and upper) or not labelled and len(head) >= 4 and public(head):
                continue                       # 「XIAOMI-14-512」：牌子打头的是型号
            if labelled or head in _CODE_HEADS and v[0].isupper() and max(map(len, nums), default=0) >= 3 and not _date_like(nums):
                digits = total + len(m["glued"])
                sure = (digits >= (3 if upper else 4) or upper and digits == 2 and len(key(v)) >= 6) and (upper or not any(len(w) > 5 or len(w) > 2 and _en_common(w) and w not in _CODE_HEADS for w in letters))
            else:
                sure = (upper and len(nums) > 1 and total >= 5 and any(x.isdigit() for x in segments) and not _date_like(nums) and head not in _MONTHS
                        and not _STANDARD.fullmatch(v))
            if sure:
                yield a, b, self._code("编号", v)

    def _public_ids(self, text: str, forms: list[_Form]) -> Iterator[tuple[int, int]]:
        """漏洞、补丁、标准的编号（_PUBLIC_ID）在哪几处。前面写着是他的单号的（_HIS_NUMBER，漏洞号除外）、碰着一个知道的名字、号码的不算。"""
        for m in _PUBLIC_ID.finditer(text):
            (a, b), sure = m.span(), _VULNERABILITY.fullmatch(m.group())
            if ((sure or not _HIS_NUMBER.search(text, max(0, a - 30), a)) and (not m["kb"] or _PATCH.search(text[max(0, a - 40):b + 40]))
                    and not any(x < b and a < y for x, y, _ in forms.around(text, a, b))):
                yield a, b

    def _names(self, text: str, forms: list[_Form], known: _Known) -> Iterator[tuple[int, int, str]]:
        """名字：词典、记住的事、代号表、列的，和认得的人的名。尾号碰巧是一个日期、金额的一截的（「尾号 2680」对「12680 元」）不算。"""
        hits = _hits(text, forms)
        amounts = _near([(*m.span(), 0) for m in _KEEP_NUM.finditer(text)] if any(f.cat == "尾号" for _, _, f in hits) else [])
        for a, b, form in hits:
            if form.cat != "尾号" or not any(x <= a < y and (x, y) != (a, b) for x, y, _ in amounts(a, b)):
                yield a, b, self._found(form, text[a:b], known)

    def _name_rules(self, forms: list[_Form], known: _Known, log: list[dict] | None = None) -> list[tuple[str, Finder]]:
        """找名字的四步：名字、称呼、姓，程序认出来的单位名的简称。换、最后一查、再看一遍都用它；查到的记进 log。"""
        def noted(find: Finder) -> Finder:
            def run(text):
                for a, b, new in find(text):
                    if log is not None:
                        log.append({"value": (self.book.get(new) or {"value": text[a:b]})["value"], "code": new, "found": text[a:b]})
                    yield a, b, new
            return run
        return [("名字", noted(lambda t: self._names(t, forms, known))), ("称呼", noted(lambda t: self._called(t, known))), ("姓", noted(lambda t: self._last(t, known))),
                ("单位名的简称", noted(self._org_shorts))]

    def _look(self, ps: list[Piece], forms: list[_Form], known: _Known, log: list[dict]) -> str:
        """换过一遍以后再找一遍名字（最后一查、再看一遍）：放行的先锁住，再照 _name_rules 找，长的名字赢，零头并进代号。"""
        for _, find in [("不换", lambda t: self._release(t, forms, known)), *self._name_rules(forms, known, log)]:
            ps = _sub(ps, find)
        return _join(self._glue(self._longer(ps, _Forms([*forms, *self._guesses()]), known)))

    def _whole(self, v: str, known: _Known) -> str:
        """英文的名连着姓（_whole_en）：名和姓都对得上认得的一个人（「Thornton, Emma J.」），用他的代号；不然是另一个人（「Sarah Jones」「Kim Lee」）。
        中间夹着他没有的名的（「Lee Ann Marsden」），也是另一个人。嵌在用户名里的（mingyuan88）是一个账号。"""
        if re.search("[0-9_]", v):
            return self.book.code("账号", v, self.turn)
        words = _words_en(v)
        if len(words) < 2:                               # 「李明远」对张明远
            return self.book.code("人物", v, self.turn)
        f = self._who(words, "," in v, known)
        return self._target(f.cat, f.name, f.also) if f else self.book.code("人物", v, self.turn)

    @staticmethod
    def _who(words: list[str], turned: bool, known: _Known) -> _Form | None:
        """英文的一串名和姓（小写的；turned：姓在前面）是认得的哪一个人。"""
        first, last = (words[1], words[0]) if turned else (words[0], words[-1])
        rest = [w for w in words if w not in (first, last)]
        who = {f.name: f for g, s in ((first, last), (last, first)) for f in known.given.get(g, {}).values() if s in known.family[f.name]}
        if len(who) != 1:
            return None
        f = next(iter(who.values()))
        his = {w for x in (f.name, *f.also) for w in _words_en(normalize(x))}
        return f if all(w in his or len(w) == 1 and (len(his) < 3 or w in {x[0] for x in his}) for w in rest) else None

    def _part(self, w: str, v: str, known: _Known, unsure: bool = False) -> str:
        """认得的人只写了一部分。只写名、对得上的只有一个人：他的代号。只写姓（「张总」「陈阿姨」「Mr Zhang」）、几个人同名、unsure（名前面是 Mr，说的是
        姓这个的；和一家单位的简称一样）：不知道是谁，另给一个代号，换回原来的写法。"""
        who = [*known.given.get(w, {}).values()]
        return self._target(who[0].cat, who[0].name, who[0].also) if len(who) == 1 and not unsure else self.book.code("姓名", v, self.turn)

    def _called(self, text: str, known: _Known) -> Iterator[tuple[int, int, str]]:
        """称呼、落款这种位置上认得的人的名和姓（_calls）：「Hi Lei」「Dear Mr Zhang」「陈阿姨」「小张」「祝好\n建国」。"""
        out: list[tuple[int, int, str]] = []
        room = _Room()
        for rx in known.calls(bare := simplified(text.translate(_BARE))):
            for m in rx.finditer(bare):
                (a, b), w = m.span("v"), m["v"].lower().replace("’", "'")          # w：去掉音标，拿去对是谁；换回来的是原文那几个字
                v = text[a:b]
                if (v[0] != "姓" and not _own_word(text, a, b)) if _han(v[0]) else w in _FUNCTION and not v[0].isupper():
                    continue
                x, y = (a, b) if _han(v[0]) else _whole_en(text, a, b, known.every)
                if room.take(x, y):
                    out.append((x, y, self._part(w, v, known, not _han(v[0]) and bool(_TITLED_BEFORE.search(text, max(0, a - 16), a)))
                                if (x, y) == (a, b) else self._whole(text[x:y], known)))
        yield from sorted(out)

    def _last(self, text: str, known: _Known) -> Iterator[tuple[int, int, str]]:
        """认得的人的英文的姓单独写（「Whitcombe 一家」「the Nairs」「Nair 回邮件了」）：首字母大写的才算（「the turner」不算）；不是英文常用词、
        不是拼音的姓。不知道说的是谁（家里人、同姓的几个人），另给一个代号（「姓名」），换回原来的写法；旁边还连着别的名字的（「Kim Whitcombe」）一起换。
        称呼、落款里的（「Mr Nair」「Nair, P.」）由「称呼」那一步先认。"""
        at = 0
        for a, b, _ in _hits(text, known.last):
            if text[a].isupper() and a >= at:
                x, y = _whole_en(text, a, b, frozenset())
                x = max(x, at)
                yield x, y, self.book.code("姓名", text[a:b], self.turn) if (x, y) == (a, b) else self._whole(text[x:y], known)
                at = y

    def _everyone(self) -> _Known:
        """认得的人，加上这一轮到现在代号表里新有的。"""
        return self._people([*self._targets, *self._coded()])

    def spots(self, texts: list[str]) -> list[_Spot]:
        """要发的几段（别的都换过代号了）里，每一处既能当人名、又是平常的词的英文词：NAME_WORDS，和认得的人的名和姓里、带着称呼写的姓
        （「Mr Stone」）、紧跟在人的代号后面的（「<人物1> Bell」）里 _two_ways 的；写着身份的（「同事 Priya」「老师 Austin」），不是平常的词也问。
        「不换」里的、公开网站的网址里的不算。认得的人的名、姓后面多一个 s 的（「Graces email」「the Bakers」）也算，s 不算进去。"""
        known, n, out = self._everyone(), 0, []
        mine = {*self._unsure, *known.given, *known.every, *(w for c in self.book.codes if c["category"] == "姓名" for w in _words_en(c["value"]))}
        titled = {m[m.lastgroup].lower() for t in texts for m in _BY_TITLE.finditer(t.translate(_BARE))}
        ours = {w for w in mine if _two_ways(w)}
        kept = {k for k, program in self._kept if not (program and k in self._unsure)}
        words = (NAME_WORDS | ours | {w for w in titled if _two_ways(w)}
                 | {w for w in titled if len(w) > 2 and w not in _FUNCTION and (w in CITY_KEYS or not public(w))}) - kept
        for i, text in enumerate(texts):
            links = [m.span() for rx in (_SCHEME_URL, _BARE_URL) for m in rx.finditer(text) if _public(m["host"])]
            for m in _EN_WORD.finditer(text):
                a, b = m.span()
                w = key(m.group())
                if w not in words and w[-1:] == "s" and w[:-1] in ours - kept and _a_word(text, a, b - 1):
                    w, b = w[:-1], b - 1
                if w in words and not re.match(r"['’][tT](?![A-Za-z])", text[b:]) and not any(x <= a < y for x, y in links):      # don't 不是 Don
                    sure = bool(_TITLE_BEFORE.search(text, max(0, a - 16), a))
                    n += not sure
                    out.append(_Spot(i, a, b, 0 if sure else n, bool(_LIKE_NAME.match(text, a) or _ALONE.match(text, a))))
        return out

    def rows(self, texts: list[str], spots: list[_Spot]) -> list[tuple[str, list[int]]]:
        """给本机模型看的几行，每一行里有哪几个编号：只给有 spots 的那几行，代号写成真名，每一处写成【编号 词】（原文里的【】换成 []，仿不出编号）。"""
        out = []
        for i, text in enumerate(texts):
            plain = lambda x, y: CODE_RE.sub(lambda m: self.book.value(canonical(m)) or m.group(), text[x:y]).replace("【", "[").replace("】", "]")      # noqa: E731,B023
            for line in re.finditer(r"[^\n]+", text):
                if here := [s for s in spots if s.text == i and line.start() <= s.a < line.end()]:
                    row = "".join(plain(x, s.a) + f"【{s.n} {text[s.a:s.b]}】" for x, s in zip([line.start(), *(s.b for s in here)], here))
                    out.append((row + plain(here[-1].b, line.end()), [s.n for s in here]))
        return out

    def settle(self, texts: list[str], spots: list[_Spot], ordinary: set[int]) -> list[str]:
        """spots 里除了 ordinary（本机模型说是平常的词的那几个编号），每一处都是人：连着写的姓、名、用户名一起（_span）换成代号，记进 scanned；
        平常的词原样留着；只是同一个词别处有一处是人，这一处也大写开头、写法像名字的（_LIKE_NAME、_ALONE：「Chase 给我的案件号」「its real, honey」），也当人。
        认得的人用他的代号；不知道是谁的记成「姓名」，同一个词不管大小写是一个代号，别的地方不跟着换。"""
        known, out = self._everyone(), []
        word = lambda s: key(texts[s.text][s.a:s.b])                     # noqa: E731
        people = {word(s) for s in spots if s.n not in ordinary}
        ordinary = {s.n for s in spots if s.n in ordinary and not (s.proper and word(s) in people)}
        alone = {}                                                       # 只知道称呼和姓的人（「Mr Stone」）：姓 → 他
        for cat, name, also, v, _ in self._targets:
            if cat in PERSONS and (p := _parts(v)) and p[0] and not p[1]:
                alone.setdefault(p[0][0], (cat, name, also))
        found: list[list[tuple[int, int, int]]] = []                     # 每一段里的人名：（开始，结束，编号）
        for i, text in enumerate(texts):
            here = [s for s in spots if s.text == i]
            people, stops, at = [s for s in here if s.n not in ordinary], [s.a for s in here if s.n in ordinary], 0
            found.append([])
            for s in people:
                if s.a >= at:                                            # 「Will Stone」：前一个的姓
                    a, at = _span(text, s.a, s.b, at, next((x for x in stops if x > s.a), len(text)), known.every, {x.a: x.b for x in people})
                    found[-1].append((a, at, s.n))
        namesakes = {w for text, spans in zip(texts, found) for a, b, _ in spans if len(ws := _words_en(text[a:b])) > 1 and not self._who(ws, "," in text[a:b], known) for w in ws}
        for text, spans in zip(texts, found):
            done, at = "", 0
            for a, b, n in spans:
                v, w = text[a:b], key(text[a:b])
                if w in self._shared:
                    new = self.book.code("姓名", v, self.turn)
                elif w in self._dict:
                    new = self._target(*self._dict[w])
                elif not v.isalpha():
                    new = self._whole(v, known)
                elif len(who := [*known.given.get(w, {}).values()]) == 1:
                    # 前面是 Mr 的（n 是 0）、别处有同名的另一个人的：不知道是不是他
                    new = self._target(who[0].cat, who[0].name, who[0].also) if n and w not in namesakes else self.book.code("姓名", v, self.turn)
                elif who := self._unsure.get(w) or alone.get(w):
                    new = self._target(*who)
                else:
                    new = self.book.code("姓名" if _two_ways(w) or public(w) else "人物", v, self.turn, (v.lower(), v.title(), v.upper()))
                self.scanned.append({"value": v, "code": new, "found": v})
                done += text[at:a] + new
                at = b
            out.append(done + text[at:])
        return out

    def settle_unasked(self, texts: list[str], asked: Iterable[str]) -> list[str]:
        """换过代号、要发的那一刻再查一遍的时候（gateway.rechecked）：那时本机模型问不了。asked 是换的时候问过的词（那几处还留着，就是说了不是人）：
        照那时说的，认得的人的名字、又写得像名字的除外（他多半就是看见它露着才写进词典的）。没问过的词一律当人名换。"""
        known, asked = self._everyone(), {key(w) for w in asked}
        spots, his = self.spots(texts), {*self._unsure, *known.given, *known.every}
        word = lambda s: key(texts[s.text][s.a:s.b])                     # noqa: E731
        return self.settle(texts, spots, {s.n for s in spots if s.n and word(s) in asked and not (s.proper and word(s) in his)})

    def _labelled(self, text: str) -> Iterator[tuple[int, int, str]]:
        """标签说了是人名、生日的：「姓（拼音）」填「ZHANG」，姓名：林雨辰，标签和值上下两行。拆开的姓和名、不带年的生日各记各的
        （姓名、生日），只在标签后面换；整的记成人物、日期，别处出现也换。词典、记住的事里有的整名、日期留给后面的步骤。"""
        out: list[tuple[int, int, str]] = []
        room = _Room()

        def add(cat: str, a: int, b: int) -> None:
            if room.take(a, b):
                out.append((a, b, self._code(cat, text[a:b]) if cat == "日期" else self.book.code(cat, text[a:b], self.turn)))

        def name(m: re.Match, a: int, v: str, part: bool) -> None:
            whole = not part and (_named_zh(v) if _han(v[0]) else " " in v)
            if not (whole and any((x, y) == (0, len(v)) and not f.part for x, y, f in _hits(v, self._apply_forms))):
                add("人物" if whole else "姓名", a, a + len(v))

        for c in _CELL.finditer(text):
            for m in (c, *_CELL_WAS.finditer(text, c.start("rest"), c.end("rest"))):
                if _BIRTH.search(c["l"]) and re.search(r"[0-9]", m["v"]):
                    if not {key(m["v"])} & (self._named | self._remembered):
                        add("日期" if re.fullmatch(_FULL_DATE, m["v"]) else "生日", *m.span("v"))
                elif (n := _NAME_CELL.fullmatch(c["l"])) and not _NOT_PERSON.search(c["l"]) and m["v"] not in _NO_VALUE and re.search(r"[^\W\d_]", m["v"]):
                    name(m, m.start("v"), m["v"], bool(n["part"]))
        for m in _BIRTHDAY.finditer(text):
            g = "v" if m["v"] else "before"
            if not {key(m[g])} & (self._named | self._remembered):
                add("日期" if m["full"] or m["before"] else "生日", *m.span(g))
        at = 0
        while m := _NAMED.search(text, at):
            at = max((m.end(g) for g in ("part", "full", "role") if m[g]))
            if v := self._value(text, m):
                name(m, m.start("v"), v, bool(m["part"]))
                at = m.start("v") + len(v)
        yield from sorted(out)

    @staticmethod
    def _value(text: str, m: re.Match) -> str:
        """标签后面的名字（_NAMED 认出来的）；不像名字、是另一个标签的是空的。有冒号、又写明了是姓名的（sure）放宽，别的要长得像名字；
        「联系人」「Patient」这些（role）和名字之间还不能只隔着空格。"""
        v, sure = m["v"], bool(m["colon"]) and not m["role"]
        if (v in _NO_VALUE or _NOT_PERSON.search(m["whose"] or "") or (m["role"] and not (m["colon"] or m["filled"] or m["line"]))
                or (m["line"] and not re.match(r"[ \t]*(?:\n|$)", text[m.end("v"):]))
                or (m["part"] == "名" and "姓" not in text[max(0, m.start() - 80):m.start()])):      # 「名」一个字：和「姓」一起才是标签
            return ""
        if _han(v[0]):
            if sure:
                good = len(v) <= 4 or _named_zh(v)
            elif not m["part"]:
                good = _named_zh(v)
            elif "姓" in m["part"]:
                good = key(v) in _ALL_SURNAMES | _COMPOUND
            else:
                good = bool(m["line"]) and len(v) <= 3 and _words().get(key(v), 99) >= 9.5
            return v if good else ""
        words = re.split(r"(?<=[ /])", v)
        n = next((i for i, w in enumerate(words) if w.strip(" /,").lower() in _FORM_WORDS and w.strip(" /,") not in ("A", "I")), len(words))
        v = "".join(words[:n]).rstrip(" /,")
        one = m["role"] and (m["line"] or m["role"].lower() == "name") and not re.search(r"[ ,/]", v)        # 「Name: Untitled」「Passenger\nSeat\nMeal」
        return v if len(v) > 1 and not one and (sure or all(w[0].isupper() for w in words[:n])) else ""

    def _memory(self, text: str) -> Iterator[tuple[int, int, str]]:
        for a, b, form in _hits(text, self._memory_forms):
            yield a, b, self._found(form, text[a:b], self._known)

    def rules(self, text: str, guess: bool = True) -> list[tuple[str, Finder]]:
        """apply 按这个次序一样一样换：（名字，找法）。scripts/pseudonym_stats.py 按名字数每一样换了几处。
        guess：程序自己认单位名（_orgs）；plain_name 不用它（认出来的单位名要留给 names.py 判断）。"""
        return [*self._secret_rules(text), ("密钥:又出现的密码", self._repeated),
                ("网址", self._scheme_urls), ("git 地址", self._regex(_GIT_SSH, "网址")), ("邮箱", self._regex(_EMAIL, "邮箱")), ("邮箱 at 写法", self._emails_at),
                ("不带协议的网址", self._bare_urls), ("中文网址", self._han_urls), ("不换", lambda t: self._release(t, self._apply_forms, self._known)), ("列的整段", self._listed), ("标签", self._labelled),
                *self._shapes(), *([("单位名", self._orgs)] if guess else []), *self._name_rules(self._apply_forms, self._known),
                ("班级", self._regex(_CLASS, "机构")), ("写明的号码", self._his_numbers), ("留着的数（日期、金额、版本号）", self._keep_numbers), ("中文数字", self._zh_numbers), ("长数字", self._numbers)]

    def _secret_rules(self, text: str) -> list[tuple[str, Finder]]:
        """删密钥、密码的规则（recall 也走这几样）：删掉的都记下（_note），别处再出现也删（_repeated）。"""
        return [*[(f"密钥:{kind}", self._secrets(rx, kind)) for kind, rx in _SECRETS[:2]],
                *[("密钥:gitleaks", self._gitleaks(rule)) for rule in secret_rules.rules_for(text)],
                *[(f"密钥:{kind}", self._secrets(rx, kind)) for kind, rx in _SECRETS[2:]], ("密钥:密码", self._passwords(text)), ("网址里的密码", self._login_urls)]

    def _shapes(self) -> list[tuple[str, Finder]]:
        """名字以前的那些规则：记住的事，和按写法认的号码、设备、地址。"""
        return [("记住的事", self._memory), ("主目录", self._home),
                ("卷名", self._volumes), ("高熵串", self._random), ("经纬度", self._coordinates), ("身份证", self._regex(_ID, "证件")),
                ("护照", self._regex(_PASSPORT, "证件")), ("NI 号", self._regex(_NI, "证件")),
                ("IBAN", self._ibans), ("sort code", self._regex(_SORT_CODE, "银行账户", group="v")),
                ("银行卡", self._regex(_CARD, "银行卡", luhn_ok)), ("尾号", self._regex(_TAIL, "尾号", group="v")),
                ("国际电话", self._phones_intl), ("中国手机", self._regex(_PHONE_CN, "电话")),
                ("中国座机", self._regex(_PHONE_CN_LAND, "电话")), ("英国电话", self._regex(_PHONE_UK, "电话", _uk_ok)),
                ("美国电话", self._regex(_PHONE_US, "电话")), ("share code、订座码", self._references), ("中文门牌", self._addresses), ("房间号", self._rooms),
                ("代码里的编号", self._code_tokens), ("分段的编号", self._segmented),
                ("IP", self._regex(_IP, "IP")),
                ("QQ", self._regex(_QQ, "账号", group="v")), ("微信号", self._wechat), ("@用户名", self._handles),
                ("用户@主机", self._user_at_host), ("设备名", self._regex(_DEVICE, "设备")), ("某某的设备", self._devices_zh),
                ("车牌", self._plates), ("英国邮编", self._regex(_POSTCODE, "邮编")),
                ("中国邮编", self._regex(_POSTCODE_CN, "邮编", group="v")),
                ("区县", self._districts), ("英文门牌", self._streets)]

    def apply(self, text: str, guess: bool = True, coded: bool = False) -> str:
        """换成代号。coded：历史里已经换过的几段，这个对话的代号照认；不是的，原文里长得像代号的写法（网页上写着「<人物1>」）换成〈人物1〉，
        换回的时候不会当成代号。"""
        text = CODE_RE.sub(lambda m: m.group() if coded and self.book.get(canonical(m)) else f"〈{m['cat']}{m['n']}〉", normalize(text))
        if guess:
            self._name_rivals([text])
        ps = self._protected(text)
        for _, find in self.rules(text, guess):
            ps = _sub(ps, find)
        return _join(self._glue(self._doors(ps)))

    def final_check(self, text: str, others: Iterable[tuple[str, str]] = ()) -> str:
        """发出前最后一查：词典、这个对话的对照表、这一轮本地模型列的实体、词典「待确认」、屏幕上认出的专有名词、程序认出来的单位名和简称、
        others（别的对话的对照表里的（类别，真值），只用 GLOBAL 那几类）；名字也认拼音。查到就换成代号，记进 caught。
        和城市同名的人只在列了他的那个对话里换：本地模型把城市列成过人物（「寄件人曼彻斯特」），带到别的对话里城市就都换掉了。"""
        known = self._everyone()
        others = [(cat, v) for cat, v in others if cat in GLOBAL and not self._public(v, "" if cat in PERSONS else cat)]
        forms = _Forms(known.forms + self._forms([*self._seen, *[(cat, v, (v,), s, cat in PERSONS and s == v) for cat, v in others
                                                                  for s in (v, *_aliases(cat, v))]]))
        ps = [q for t, done in _sub([(normalize(text), False)], self._wipe) for q in ([(t, True)] if done else self._protected(t))]
        return self._look(_sub(ps, self._repeated), forms, known, self.caught)

    def scan(self, text: str, items: Iterable[tuple[str, str]]) -> str:
        """发出前再看一遍（gateway.py 第 7 步：本地模型只看要发的这一段，列出还剩的名字、号码、密码）：密码删掉；别的和一开始就列了的一样，
        当成这一轮列的，照最后一查的办法（_look）再找一遍，记进 scanned。列的是认得的一家单位、一个项目、一个地方的简称的（_short_for）：用它的代号。
        人人都知道的、「不换」里的不换。"""
        items = [(cat, tidy(cat, normalize(v).strip())) for cat, v in items]
        self._wiped += [v for cat, v in items if cat == PASSWORD and re.search(r"\S", _PW_LABEL.sub("", _PW_WEAK.sub("", simplified(v))))]          # 光是「密码」「密码框」的不是值
        ps = _sub([(normalize(text), False)], self._wipe)
        items = [(cat, b) for cat, v in items if cat != PASSWORD for b in (_beside_codes(cat, v) if cat not in WHOLE and CODE_RE.search(v) else [v])]
        listed = self._listing(items)
        known = {(cat, name): (cat, name, also) for cat, name, also, *_ in [*self._targets, *self._coded(), *listed]}
        self._targets = [*self._targets, *self._with_aliases([(*long, t[3], False) if (long := self._short_for(t[0], t[3], known.values())) else t for t in listed])]
        ps = _sub(ps, lambda t: self._around_codes(t, [x for x in items if x[0] in WHOLE]))
        ps = [q for t, done in ps for q in ([(t, True)] if done else self._protected(t))]
        known = self._everyone()
        return self._look(ps, known.forms, known, self.scanned)

    @staticmethod
    def _short_for(cat: str, v: str, known: Iterable[tuple[str, str, tuple[str, ...]]]) -> tuple[str, str, tuple[str, ...]] | None:
        """列的 v 是不是认得的（known：类别，真名，别的写法）里一家的简称：同一类，那个名字去掉尾巴正好就是它（_aliases），别的名字里也没有一个有它
        （英文看整个词；「青石科技研发部」包着「青石科技」，不算别的）。认不准的返回 None，它自己一个代号：认成两家，云端只是看不出是一家；
        认成一家，回答就是错的。"""
        if cat not in _FAMILY or cat in PERSONS or re.search("[0-9]", v):
            return None
        k, word = key(v), re.compile(rf"(?<![{_AZ}0-9]){re.escape(normalize(v))}(?![{_AZ}0-9])", re.I)
        has = [t for t in known if key(t[1]) != k and any(k in key(x) if _han(v[0]) else word.search(normalize(x)) for x in (t[1], *t[2]))]
        same = [t for t in has if _FAMILY.get(t[0]) == _FAMILY[cat] and k in {key(s) for x in (t[1], *t[2]) for s in _aliases(t[0], x)}]
        long = min(same, key=lambda t: len(key(t[1])), default=None)
        return long if long and all(key(long[1]) in key(t[1]) for t in has) else None

    def _around_codes(self, text: str, items: list[tuple[str, str]]) -> Iterator[tuple[int, int, str]]:
        """再看一遍列的整段地址、号码里夹着换好的代号的（「Unit 5, <地址1>」）：露着的是门牌、号码的一截，连代号换成一个新代号。
        露着的只是城市、说明（「杭州市<地址1>」「尾号 <尾号1>」）的不动；碰着「不换」里的词、又没把它整个包在里面的不动。"""
        found, kept = [], [(x, y) for x, y, _ in _hits(text, self._keep_forms)]
        for cat, whole in items:
            for c, x, y in _pieces(cat, whole) if CODE_RE.search(whole) else ():
                v = whole[x:y]
                bits = [b.strip() for b in CODE_RE.sub("\0", v).split("\0") if key(b)]
                if not CODE_RE.search(v) or all(open_name(b) or cat in NUMBERS and re.fullmatch(_LABEL, b) for b in bits):
                    continue
                at = text.find(whole)
                while at >= 0:
                    a, b = at + x, at + y
                    if not any(k < b and a < z and not (a <= k and z <= b) for k, z in kept):
                        found.append((a, b, c, v))
                    at = text.find(whole, at + len(whole))
        last = 0
        for a, b, cat, v in sorted(found, key=lambda f: (f[0], -f[1])):
            if a < last:
                continue
            value = CODE_RE.sub(lambda m: self.book.value(canonical(m)) or m.group(), v)
            new = self._code(cat, value)
            self.scanned.append({"value": value, "code": new, "found": v})
            yield a, b, new
            last = b


def plain_name(v: str, person: bool = False) -> bool:
    """值得记进词典的名字：至少两个字、有字母或汉字；号码、网址、门牌、日期、金额这些正则自己认得出来的不算（程序自己认的单位名算），人人都知道的不算，
    夹着代号的、写进词典会让它读不了的写法（换行、行首的方括号）不算。person：本地模型列成过人物：和软件、牌子同名的算（「小米」「豆包」是小名），
    称呼、城市不算（叫「朝阳」的人只在列了他的那个对话里换）。"""
    flat, cat = normalize(v), PERSONS[0] if person else ""
    return (len(key(v)) >= 2 and bool(re.search(r"[^\W\d_]", flat)) and not re.search(r"[\n\r]|^\s*\[", v)
            and not open_name(v, cat) and not (person and cities(v))
            and not CODE_RE.search(v) and not _only_dates(flat.strip()) and not _EVIDENCE_ID.fullmatch(flat.strip())
            and Pseudonymizer(Codebook(), Dictionary(), 0).apply(flat, False) == flat)


# ───────────── 换回 ─────────────

# 一串没有空白的字里有这些，就是网址、会被打开的地址（代号记成 \0，换回了的网址记成 \x01）。认不清的算
_LINK_RUN = re.compile(r"//|(?i:www\.)|(?<![A-Za-z])(?i:mailto|tel|sms|facetime|javascript|vbscript|data|file|blob|intent|whatsapp|weixin|alipays|shortcuts):"
                       r"|\.(?:[A-Za-z][A-Za-z0-9-]+|" + _HAN_TLD + r")(?::[0-9]+)?[/?#]|[0-9]{1,3}(?:\.[0-9]{1,3}){3}(?::[0-9]+)?[/?#]|[A-Za-z][A-Za-z0-9.-]*:[0-9]{2,5}[/?#]"
                       r"|[?&][A-Za-z0-9_.%\[\]-]+=|\x01[!-~\0]*[/=&#%]")
_ZH_POINTS = "，。；：！？、…—（）【】「」『』《》〈〉“”‘’"          # 中文标点：网址到此为止
_AUTO_LINK = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{1,31}:[!-;=?-~]*>")          # 「<https://…>」：到右尖括号为止
_LINK_CHAR = re.compile(r"[A-Za-z0-9_%+.@:-]")
_FILE_NAME = re.compile(r"[A-Za-z0-9_\0-]*\.(?:pdf|docx?|xlsx?|csv|txt|md|pptx?|pages|numbers|key|jpe?g|png|heic|gif|webp|mov|mp4|mp3|m4a|wav|zip|json|html?|ics|vcf|eml|bib|tex)")


def _starts_link(t: str, then: str) -> bool:
    """代号后面连着的 t（再后面一个字是 then）说明代号自己是网址的一截：「<人物1>.evil.example」「<人物1>@evil.example」「<人物1>:8080/x」。文件名（<人物1>.pdf）不是。"""
    if "@" in t or re.match(r"[^:]*:[0-9]{2,5}$", t) and then in "/?#" and then:
        return True
    return bool(re.search(r"\.[A-Za-z][A-Za-z0-9\0-]*(?::[0-9]*)?[.:]?$", t)) and (then != "" and then in "/?#" or not _FILE_NAME.fullmatch(t.rstrip(".:")))


class Restorer:
    """边收边换回真名。只换这个对话里确实发出去过的代号（sent）；对照表里没有、没发出去过的原样留着，记进 unknown。也认 <人物 1>、＜人物1＞。
    链接、网址、HTML 标签里的代号一律不换回（记进 in_links）：免得云端把真名拼进一个会被打开的地址。一个字一个字记着现在在哪里：
    [字](…) 的括号里（配对的右括号为止）、<…> 里（右尖括号为止；标签名里有中文的不是标签：「a<b，」）、一串没有空白、中文标点的字像不像网址（_LINK_RUN）；从开头到结尾都不换，不管多长。
    App 把网址一直认到下一个空白，中文标点拦不住它，「](网址)」前面的「[」少了、不算数的时候右括号也拦不住：网址后面隔着这些的代号，换回时前面加
    一个空格，真名才不在链接里。
    认不清算不算网址的，当成在网址里。例外：留了主机的网址代号（<网址N>），前面正好是原来那个主机，照常换回。
    怎么切块收，换出来的都一样：代号后面连着的字还没收全、看不出是不是网址的，先扣住。"""

    def __init__(self, book: Codebook, sent: Iterable[str]):
        self.book = book
        self.sent = set(sent)
        self.unknown: list[str] = []
        self.in_links: list[str] = []
        self.buf = ""
        self.at = ""            # 在哪里：""（正文）、"("（链接的括号里）、"(<"（括号里的尖括号里）、"<"（标签、自动链接里）
        self.run = ""           # 从这一处的开头（正文：上一个空白、中文标点）到现在的字，代号记成 \0，换回了的网址记成 \x01
        self.trail = False      # 上一个空白以后有过网址，已经到中文标点、右括号、「<」为止了
        self.depth = 0          # 链接里还没合上的括号
        self.quote = ""         # 标签里还没合上的引号
        self.last = ""          # 上一个字
        self.blank = False      # 上一个换行以后只有空白

    def feed(self, chunk: str) -> str:
        """收一块，返回现在能放出去的（已换回）。"""
        self.buf += chunk
        return self._go(False)

    def flush(self) -> str:
        return self._go(True)

    def _go(self, end: bool) -> str:
        out, i, buf = [], 0, self.buf
        while i < len(buf):
            if buf[i] in "<＜":
                if m := CODE_RE.match(buf, i):
                    if (link := self._in_link(m.end(), end)) is None:
                        break
                    out.append(real := self._one(m, link))
                    if self.trail and real != m.group():
                        out[-1], self.trail = " " + real, False
                    self.run, self.last, self.blank, i = self.run + ("\x01" if re.match(r"(?i:https?://|www\.)", real) else "\0"), "\0", False, m.end()
                    continue
                if not end and _HALF_CODE.fullmatch(buf, i):
                    break
            self._step(buf[i])
            out.append(buf[i])
            i += 1
        self.buf = buf[i:]
        return "".join(out)

    def _step(self, c: str) -> None:
        last, self.last = self.last, "" if self.at.startswith("(") and self.last == "\\" else c          # 「\\)」：反斜杠后面的字不算
        if c == "\n" and self.blank:                     # 空行：链接、标签到此为止
            self.at, self.run, self.quote = "", "", ""
        self.blank = c == "\n" or self.blank and c.isspace()
        if self.at == "":
            if last == "]" and c == "(":
                self.trail = self.trail or bool(_LINK_RUN.search(self.run))
                self.at, self.run, self.depth = "(", "", 1
            elif last == "<" and (c.isascii() and c.isalpha() or c in "/!"):
                self.trail = self.trail or bool(_LINK_RUN.search(self.run))
                self.at, self.run, self.quote = "<", c, ""
            else:
                self.trail = not c.isspace() and (self.trail or c in _ZH_POINTS and bool(_LINK_RUN.search(self.run)))
                self.run = "" if c.isspace() or c in _ZH_POINTS else self.run + c
            return
        if self.at == "<" and not c.isascii() and re.fullmatch("[A-Za-z][A-Za-z0-9]*", self.run):
            self.at, self.run = "", "" if c in _ZH_POINTS else self.run + c
            return
        self.run += c
        if self.at == "<":
            if self.quote:
                self.quote = "" if c == self.quote else self.quote
            elif c in "\"'" and last == "=":
                self.quote = c
            elif c == ">":
                *before, now = re.split(r"\s", self.run)          # 认成标签的一段里也有网址：不是真标签的（「<!https://…>」），App 照样连下去
                self.trail = not before and self.trail or bool(_LINK_RUN.search(now)) and not _AUTO_LINK.fullmatch(self.run)
                self.at = self.run = ""
        elif last == "\\":
            pass
        elif self.at == "(<":
            if c == ">":
                self.at = "("
        elif c == "<" and not self.run[:-1].strip():
            self.at = "(<"
        elif c in "()":
            self.depth += 1 if c == "(" else -1
            if not self.depth:
                self.trail = self.trail or bool(_LINK_RUN.search(self.run))
                self.at = self.run = ""

    def _in_link(self, at: int, end: bool) -> bool | None:
        """buf[at:] 前面那个代号在不在链接里；后面的字还没收全、看不出来的是 None。"""
        if self.at or _LINK_RUN.search(self.run):
            return True
        t = ""
        while at < len(self.buf):
            if m := CODE_RE.match(self.buf, at):
                t, at = t + "\0", m.end()
            elif self.buf[at] in "<＜" and not end and _HALF_CODE.fullmatch(self.buf, at):
                return None
            elif _LINK_CHAR.match(self.buf[at]):
                t, at = t + self.buf[at], at + 1
            else:
                return _starts_link(t, self.buf[at])
            if len(t) > 80:
                return True
        return _starts_link(t, "") if end else None

    def _one(self, m: re.Match, link: bool) -> str:
        code = canonical(m)
        c = self.book.get(code)
        if c is None or code not in self.sent:
            self.unknown.append(m.group())
            return m.group()
        if link and not (c.get("host") and re.fullmatch(r"[^A-Za-z0-9@./:\\-]*(?:https?://)?(?:www\.)?" + re.escape(c["host"]) + "/", self.run, re.IGNORECASE)):
            self.in_links.append(m.group())
            return m.group()
        return c["value"]
