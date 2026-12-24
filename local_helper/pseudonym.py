"""换成代号、发出前最后一查、边收边换回。秘书网关（gateway.py）用；这里不连网、不碰数据库。做法见 docs/秘书网关.md。

代号写成 <人物1>、<公司2>、<电话1>：类别 + 编号。每个对话一本对照表（Codebook）：同一对话里同一个真值始终是同一个代号，
换一个对话重新编号。用户本人（词典里「你」那一节）写成「你」。认不准的一律换掉：回答在本机会换回来。

Pseudonymizer.apply()：先规范化（normalize：NFKC，去掉 Unicode Cf 类字符），再按这个顺序换，换过的地方不再动：
  1. 密钥、密码、令牌：删掉，写成 [已删除的密钥]，不进对照表。gitleaks 的规则表 + 这里补的写法（中文、JSON、口令、Basic……）。
  2. 词典「不换」里的词、官方表格的编号（「P85 表」「SA100」，_form_names）：原样留着，后面的都不动它；「不换」的词是一个更长的名字、门牌的一部分时照换（_keep）。
  3. 网址（带不带协议都认）：userinfo 删掉；主机是常见公共站点的留主机、路径换成代号，别的整个网址换成代号。
  4. 本地模型列的整段地址、地点、号码（还有词典、这个对话的对照表里的这几类），规则会把它切开的，先整段换成一个代号（_listed）。
     列的先拆过（_pieces）：省市、号码前面的说明留在外面；日期、时间、金额不换（_dated）；很短的号码看前后的字（_numbered）。
  5. 标签说了是人名、生日的（_labelled）：「姓（拼音）」填「ZHANG」，First name: Mingyuan，上下两行的表单，生日：1990-03-15。
  6. 邮箱（含 at/dot 写法）；路径里的用户名；很长的高熵串（删掉）；证件；银行账户；银行卡和尾号；日期、金额、版本号（原样留着）；
     电话；IP；QQ、微信号、@用户名、用户@主机；设备名；车牌；邮编；门牌地址（路名、小区名从哪个字开始：_name_start）；城市以下的区县、乡镇、村，和跟着的路名。
  7. 名字：词典、口述备忘里听着像词典里名字的写法（heard，和词典里那个名字同一个代号）、这个对话已有的代号、
     本地模型列的实体、词典「待确认」。在折叠过的写法上找（见 fold），不跨过标点去配（见 _joined）；抢同一个地方时
     词典的先，其次长的先；长的把词典的整个包在里面的，长的先（见 _hits）。
     人名也认拼音；认得的人只写名（明远、Mingyuan）也认，名本身是平常的词的不认（_parts、_ordinary）。
  8. 称呼、落款这种位置上认得的人的名和姓（_calls）：「Hi Lei」「Dear Mr Zhang」「陈阿姨」「小张」。「三年级 2 班」整个换。
     和平常的词同形的英文名（Will、Grace、May）在 7、8、scan 里都不换：全文换完以后，一处一处问本机模型这一处是不是人（spots、settle）。
  9. 兜底：7 位以上的数字串 → <号码N>；数字很多的字母数字混合编号、分段的短编号（「KJT-26-11873」，_segmented）→ <编号N>。
     漏洞、标准、补丁的编号人人都一样，不换（_PUBLIC_ID、_PUBLIC_CODE）。
  最后，紧挨着地址、地点代号的门牌零头（Flat 2、no. 212）并进地址代号；紧挨着班级代号的年级和「班」（Year 3 <Willow 班>）并进那个代号。
Pseudonymizer.final_check()：发出前最后一查。7、8 两步再走一遍，加上屏幕描述和总结里认出的专有名词、别的对话的对照表。查到就换，记进 caught。
Pseudonymizer.scan()：发出前再看一遍，本地模型列的还剩的名字、号码换成代号（简称用全称的代号；列的整段地址、号码里夹着代号的，
连代号换成一个新的；「不换」里的整个名字留着），记进 scanned。
Pseudonymizer.spots()、settle()：最后一步（gateway.worded）。和平常的词同形的英文名，列出每一处给本机模型认，是人的那几处换，记进 scanned。
Restorer：边收边换回，见它的说明。

正则不用 \\b、\\w：名字和号码常夹在中文里（「昨天张三说」「电话13812345678吧」），\\b、\\w 在这里认不出边界。字符类只用 ASCII。
"""

from __future__ import annotations

import importlib.util
import re
import unicodedata
from dataclasses import dataclass, field, replace
from functools import cached_property, lru_cache
from itertools import accumulate, islice, product
from pathlib import Path
from typing import Callable, Iterable, Iterator

import opencc
from pypinyin import Style, pinyin

from . import handfile, open_names, secret_rules
from .public_names import _WORLD, CITIES, COMMON_WORDS, KIN, NAME_WORDS, NAMES, PLAIN_NAMES, PUBLIC_DOMAINS, PUBLIC_HOSTS, RULE_WORDS, RULES, RULES_CAPS, TITLES

ME = "你"
PENDING = "待确认"
KEEP = "不换"
ENTITY_TYPES = ("人物", "公司", "机构", "项目", "地点", "地址", "账号", "车牌", "设备", "证件", "号码", "单号")  # 本地模型列实体用的类别
NUMBERS = ("车牌", "证件", "号码", "单号")                  # 其中号码一类的：没有数字的不换、不当名字记进词典
WHOLE = ("地址", "地点", *NUMBERS)      # 本地模型列了就整段换、规则不许切开的几类（Pseudonymizer._listed）
OTHER = "其他"            # 本地模型给的类别不在上面、词典「待确认」、屏幕上认出的专有名词：记成这一类
STRUCTURAL = ("网址", "IP", "姓名", "生日")   # 只由正则按位置认：真值不拿去别处匹配。姓名、生日：拆开写的姓和名、不带年的生日（整的记成人物、日期）
GLOBAL = ("人物", "公司", "机构", "地址", "电话", "邮箱", "证件", "银行卡", "银行账户", "号码", "编号", "单号", "车牌",
          "账号", "设备", "邮编")   # 别的对话的对照表只拿这几类来拦
PERSONS = ("人物",)        # 这一类也认拼音、只写名、姓加称呼（拼音：词典里 2–4 个汉字的都认，不看节名）
SECRET = "[已删除的密钥]"
HOLD = 16                 # 边收边换回：< 后面最多扣住几个字

CODE_RE = re.compile(r"[<＜][ ]?(?P<cat>[一-鿿]{1,6}|IP)[ ]?(?P<n>[0-9]{1,4})[ ]?[>＞]")


# ───────────── 规范化和折叠 ─────────────

@lru_cache(maxsize=1 << 17)
def normalize(text: str) -> str:
    """外发的文字先规范化：NFKC（全角变半角），去掉 Unicode Cf 类字符（零宽字符、方向控制符、软连字符……）。"""
    return "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf")


_T2S = opencc.OpenCC("t2s")
_SEPARATORS = set(" -_.·・/\\,，、|()（）[]【】{}<>《》'\"‘’“”`:：;；+=~*&#!！?？")


@lru_cache(maxsize=1 << 16)
def _fold_char(ch: str) -> str:
    if ch.isspace() or ch in _SEPARATORS or unicodedata.category(ch) in ("Cf", "Pd") or ch == "−":
        return ""
    if "㐀" <= ch <= "鿿" or "豈" <= ch <= "﫿":
        ch = _T2S.convert(ch)
    return "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c)).casefold()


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
    """同一个真值的不同写法（大小写、繁简、全角半角、空格、标点、声调）算一个。"""
    return fold(v)[0]


PUBLIC_KEYS = {key(n) for n in NAMES}
CITY_KEYS = {key(n) for n in CITIES}
NOT_CITIES = PUBLIC_KEYS - CITY_KEYS
KIN_KEYS = {key(n) for n in KIN}


def _made_of(k: str, names: set[str]) -> bool:
    """k 能不能整个拆成 names 里的名字（每个至少两个字）。"""
    ok = [True] + [False] * len(k)                  # ok[i]：前 i 个字能拆
    for i in range(1, len(k) + 1):
        ok[i] = any(ok[j] and k[j:i] in names for j in range(max(0, i - 40), i - 1))
    return ok[-1] and bool(k)


@lru_cache(maxsize=1 << 16)
def public(v: str, category: str = "") -> bool:
    """人人都知道的名字（public_names.py 的 NAMES），或者整个由几个这样的名字拼成（「浙江省杭州市」「Tesco Clubcard」）。一个名字换不换看 open_name；
    这里只有 NAMES，认他认识的人和单位的短写法、拼音时用它：名单加大了，这些不跟着少认。
    列成人物的只看称呼、身份（KIN）：叫「朝阳」「海东」的人、小名和软件同名的（「小米」「豆包」「Kimi」）照换，当牌子用的地方不换（_brand_use）；
    三个字以上的外国城市的中文名（「曼彻斯特」）没有人叫，不换。"""
    if category in PERSONS:
        return _made_of(key(v), KIN_KEYS) or len(v) >= 3 and v in _TOWN_EN
    return _made_of(key(v), PUBLIC_KEYS)


COMMON_KEYS = {key(w) for w in COMMON_WORDS}
_BITS = re.compile(r"[0-9]+(?:[.,][0-9]+)+|[A-Za-z0-9]+(?:['’][A-Za-z]+)?|[一-鿿]|\S")
_HOSTNAME = re.compile(r"(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,24}")
_FILE_EXT = set("pdf doc docx xls xlsx csv txt md ppt pptx key pages numbers jpg jpeg png heic gif mov mp4 mp3 m4a zip".split())
_KIND_TAILS = "科课"          # 「心内科」「少儿游泳课」：说的是一类东西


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
    """不是名字的东西，不换：公开的名字、普通的词（COMMON_WORDS）拼成的（「招行卡」「英国签证网站」「荣泰按摩椅 A60」「£12.50 代金券」
    「Premier Inn Edinburgh City Centre」「Standard Visitor visa」「budget-2027.xlsx」「MAN→PVG」「少儿游泳课」），
    常用词表里一个以「科」「课」结尾的词（「心内科」），一类班（「奥数班」「三年级重点班」），公开网站的域名（visas-immigration.service.gov.uk）。
    人名不算。"""
    if category in PERSONS or category == ME:
        return False
    v = normalize(v).strip()
    if _HOSTNAME.fullmatch(v) and _public(v) or v[-1:] in _KIND_TAILS and v in _words() or _A_KIND_OF_CLASS.fullmatch(v):
        return True
    return _spelled(v, lambda x: False)


def _spelled(v: str, known: Callable[[str], bool]) -> bool:
    """v 能不能整个拆成公开的名字、普通的词（COMMON_WORDS）、known 认得的名字。"""
    bits = list(_BITS.finditer(v))
    units = [m.group() for m in bits]
    ok = [True] + [False] * len(units)          # 前 i 块能拼出来
    for i in range(len(units)):
        if not ok[i]:
            continue
        ok[i + 1] |= _free(units, i) or i == len(units) - 1 and units[i] in _KIND_TAILS
        for j in range(i + 1, min(len(units), i + 24) + 1):
            ok[j] = ok[j] or (k := key("".join(units[i:j]))) in COMMON_KEYS or k in PUBLIC_KEYS or known(v[bits[i].start():bits[j - 1].end()])
    return ok[-1] and len(units) > 0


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
    换掉了云端就不知道说的是哪一条。名字里要全是平常的词、公开的名字（「Larkfield School Admissions Code」照换）；后面跟着他自己的号码的（「BRP RZ1234567」）照换。"""
    if _han(v.lstrip("《")[:1]):
        return key(v) in _RULE_KEYS or _rule_zh(re.sub(r"[《》 ]", "", v))
    if v[:4] in ("the ", "The "):
        v = v[4:]
    his = category in ("单号", "号码", "编号")
    if (key(v) in _RULE_KEYS or public(v) or _PUBLIC_ID.fullmatch(v) or _RULE_STANDARD.fullmatch(v) and not (his and not _RULE_OURS.fullmatch(v))
            or (m := _RULE_CAPS.fullmatch(v)) and m["w"] in RULES_CAPS and not (his and m["n"])):
        return True
    if m := _RULE_NAME.fullmatch(v):                       # 写着年份的 Act、Regulations、Directive 是公布的法律；别的，名字里的词都要认得，也不是一家公司
        return bool(m["year"] and re.match("Act|Regulation|Directive", m["tail"])) or _rule_words(m["words"]) and category != "公司"
    if (m := _RULE_APPENDIX.fullmatch(v)) and _rule_words(m["words"]):
        return True
    return bool(m := _RULE_REF.fullmatch(v)) and all(not x or _rulebook(x) for x in (m["of"], m["under"]))


def _rule_words(v: str) -> bool:
    return all(w == "&" or w.lower() not in PLAIN_NAMES and (w in RULES_CAPS or w.lower() in RULE_WORDS or public(w) or _en_common(w) or open_names.place(w, True)) for w in re.findall(r"[A-Za-z][A-Za-z'’]*|&", v))


_OPEN_TYPES = ("", OTHER, "公司", "机构", "项目", "地点", "地址")


@lru_cache(maxsize=1 << 16)
def open_name(v: str, category: str = "") -> bool:
    """这个名字不换：public、common、_rulebook，再加大名单（open_names.py：国家、城市、机关、部门、亲属称呼、药名，后面可以跟普通的词：「波兰签证」）。
    列成人物的只多放行英文的亲属称呼、药名（Qwen 会把一整页药名列成人物）；账号、设备、号码不看大名单（账号「weifang」是他的）。"""
    if public(v, category) or common(v, category):
        return True
    v = simplified(normalize(v)).strip()
    if category in _RULE_TYPES and _rulebook(v, category):
        return True
    if category in PERSONS:
        return open_names.kin(v) or v.isascii() and open_names.drug(v)
    return category in _OPEN_TYPES and _spelled(v, lambda x: open_names.listed(x, category in ("地点", "地址")))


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
_NOTE = re.compile("(?=.*(?:" + "|".join(x for x in _NOTES if len(x) > 1) + "))(?:" + "|".join(_NOTES) + ")+", re.IGNORECASE)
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
    counted：「待确认」里程序写的那几行（行尾有（N 次））的词。要换代号发出去的地方读 dictionary.load：再加上总账里判过的。"""
    entries: list[tuple[str, list[str]]] = field(default_factory=list)
    keep: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    counted: list[str] = field(default_factory=list)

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
# git 的 SSH 地址（git@github.com:用户/仓库.git）：整个是一个代号，不当邮箱
_GIT_SSH = re.compile(r"(?<![A-Za-z0-9._%+\-@/])[A-Za-z0-9._-]{1,32}@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,24}:(?!//)[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*")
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
# 尾号：卡号、手机号的后几位（「尾号 0128」「Visa ending 4417」）。换成代号不耽误云端回答，回来在本机换回。
# 日期不算（「year ending 2024-03-31」）
_TAIL = re.compile(r"(?:尾号|后四位|末四位|后4位|末4位|(?i:(?<!year )(?<!month )(?<!quarter )(?<!week )ending(?:[ \t]+in)?|last[ \t]+(?:four|4)(?:[ \t]+digits)?(?:[ \t]+of)?))"
                   r"[ \t]*(?:是|为|[:：])?[ \t]*(?P<v>[0-9]{3,6})(?![0-9]|[-/.年][0-9])")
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
_IN_RUN = re.compile(r"[0-9][ -]$")        # 前面紧挨着「数字、空格或横杠」：是一串分组的数字中间（「罚单号 4402 1188 3021 7765」）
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
# 终端里的主机名把空格写成横杠（「张四的MacBook-Pro」）：不认的话，剩一截「-Pro」露着
_DEVICE_ZH = re.compile(r"的 ?(?:iPhone|iPad(?:[ -](?:Pro|Air|mini))?|MacBook(?:[ -](?:Pro|Air))?|Mac[ -]?mini|Mac[ -]Studio|Mac[ -]Pro|iMac"
                        r"|Apple Watch|AirPods(?: Pro| Max)?)")
_PRONOUNS = {"我", "你", "他", "她", "它", "我们", "你们", "他们", "她们", "自己", "大家", "别人"}
_PLATE = re.compile(r"[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼使领][A-Z][·• -]?[A-HJ-NP-Z0-9]{5,6}"
                    r"[挂学警港澳]?(?![A-Za-z0-9])"
                    r"|(?<![A-Za-z0-9])[A-Z]{2}[0-9]{2} ?[A-Z]{3}(?![A-Za-z0-9])")
_POSTCODE = re.compile(r"(?<![A-Za-z0-9])[A-Z]{1,2}[0-9][A-Z0-9]? ?[0-9][A-Z]{2}(?![A-Za-z0-9])")
_POSTCODE_CN = re.compile(r"(?:邮编|邮政编码)[ \t]*(?:是|为|[:：])?[ \t]*(?P<v>[0-9]{6})(?![0-9])")     # 中国邮编：前面写着「邮编」才认
# 门牌：「某某路 88 号（3 号楼 2 单元 501 室）」从「路」往左找路名；「3 号楼 2 单元 501」；英文「221B Baker Street」
# 房号：3、4 位数（501、1101），或者带「室」；后面跟着「页」「题」「层」这类量词的不是房号（「第 3 单元 12 题」「3 栋 12 层」）
_ROOM = r"(?:[0-9]{1,5}[ ]?室|[0-9]{3,4}(?![0-9])(?![ ]?(?:[页题课分个次人元块道条篇张层名期届年月日号万千百平米套户台辆家间所位岁斤多余]|楼(?![下上道]))))"
_UNIT = r"(?:[ ]?[0-9]{1,3}[ ]?单元)"
_FLOOR = r"(?:[ ]?[0-9]{1,2}[ ]?[楼层](?![长梯道]))"
_ADDR_ZH = re.compile(r"(?P<road>路|街|大街|大道|巷|弄|胡同)[ ]?[0-9]{1,5}[ ]?(?:号(?![ ]?(?:线|出口|入口|出入口|收费站|服务区))|弄(?:[ ]?[0-9]{1,4}[ ]?号(?!楼))?)(?:院)?"
                      r"(?:[ ]?(?:[0-9]{1,4}[ ]?(?:号楼|栋|幢|座)|[A-Z][ ]?[座栋幢]))?" + _UNIT + "?" + _FLOOR + "?(?:[ ]?" + _ROOM + ")?"
                      r"|(?<![0-9])[0-9]{1,4}[ ]?(?:号楼|[栋幢](?!楼))" + _UNIT + r"?[ ]?(?P<room>" + _ROOM + ")"
                      r"|(?P<named>(?:(?<![0-9])[0-9]{1,4}[ ]?(?:号楼|[栋幢](?!楼))|(?<![A-Za-z0-9])[A-Z][ ]?(?:[座栋幢]|号楼))" + _UNIT + "?(?:[ ]?" + _ROOM + ")?)"
                      r"|(?<![0-9])[0-9]{1,3}[ ]?单元[ ]?" + _ROOM)
# 小区、大楼名的结尾：「枫林花园 3 幢」「星河公寓 A 座」前面要有这样一个名字才算（_addresses）
_ESTATE = re.compile(r"(?:花园|小区|苑|公寓|新村|家园|嘉园|大厦|广场|华庭|豪庭|花城|新城|山庄|公馆|别墅|雅居|府邸|名邸)"
                     r"(?P<part>(?:[一二三四五六七八九十]期|[东西南北中]区)?)$")
# 英文门牌连着前后的「Flat 2」「Unit 5」：「Flat 2, 157 Burton Road」「157 Burton Road, Flat 2」「Unit 5, Westinghouse Road」
_STREET_EN = (r"(?:Street|St|Road|Rd|Avenue|Ave|Lane|Ln|Close|Drive|Dr|Way|Place|Pl|Court|Ct|Gardens|Square|Sq|Crescent|Terrace"
              r"|Grove|Hill|Row|Mews|Walk)")
_FLAT = r"(?:Flat|Apt\.?|Apartment|Unit|Suite|Room) ?[0-9]{1,4}[A-Za-z]?"
_ADDR_EN = re.compile(r"(?<![A-Za-z0-9])(?:" + _FLAT + r",? (?=[0-9]))?(?:(?:Flat|Apt\.?|Apartment|Unit|Suite|Room) ?)?"
                      r"[0-9]{1,4}[A-Za-z]?(?:[ ]?[-–][ ]?[0-9]{1,4}[A-Za-z]?)?,? (?:[A-Z][a-z]+ ){1,3}" + _STREET_EN +
                      r"(?![A-Za-z])\.?(?:,? " + _FLAT + r"(?![A-Za-z0-9]))?")
# 紧挨着地址、地点代号的门牌零头：「<地址1>, Flat 2」「<地点1>, outside no. 212」「Unit 5, <地址2>」
_DOOR_AFTER = re.compile(r"[ \t]*,?[ \t]*(?:(?i:outside|opposite|near|at)[ \t]+)?(?i:flat|apt\.?|apartment|unit|suite|room|no\.|number)"
                         r"[ \t]?[0-9]{1,4}[A-Za-z]?(?![A-Za-z0-9])")
_DOOR_BEFORE = re.compile(r"(?i:flat|apt\.?|apartment|unit|suite|room)[ \t]?[0-9]{1,4}[A-Za-z]?[ \t]*,?[ \t]*$")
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
_TRADES_ZH = "(?:" + "|".join(sorted({*(k for k in _ORG_KINDS_ZH if len(k) > 1), *"""出国 留学 游学 移民 签证 护照 租赁 租车 租房 装潢 软装 家装 搬运 搬迁 拉货 货运 月嫂 保洁
保姆 育儿嫂 育婴 陪护 护工 护理 养老 驾校 驾培 陪练 代驾 齿科 正畸 美发 美甲 美睫 纹绣 医美 护肤 养生 推拿 按摩 足浴 足疗 理疗 针灸 正骨 减肥 婚庆 婚礼 婚纱 婚介 摄影 照相 跟拍
化妆 代办 代购 代账 代写 财税 财务 记账 会计 税务 审计 法律 法务 律师 翻译 公证 认证 贷款 理财 信贷 担保 典当 拍卖 招聘 劳务 外包 培训 辅导 补习 家教 托管 托班 幼教 考研 考公
雅思 托福 日语 韩语 法语 德语 编程 书法 钢琴 琴行 健身 瑜伽 普拉提 游泳 武术 跆拳道 击剑 旅行 旅行社 票务 民宿 外卖 烘焙 蛋糕 甜品 茶饮 奶茶 咖啡 火锅 烧烤 小吃 水果 生鲜 花艺 鲜花 兽医
宠物店 眼镜 配镜 验光 母婴 童装 服饰 服装 家居 家具 建材 门窗 橱柜 地板 瓷砖 灯饰 电器 家电 维修 开锁 换锁 疏通 管道 空调 洗衣 干洗 改衣 裁缝 汽修 汽配 洗车 修车 二手车 车行 车务 快运 速运 速递
速达 仓储 集运 印刷 图文 打印 策划 直播 电商 安保 保安 园林 绿化 检测 殡葬 回收 典藏 古玩 珠宝 钟表 乐器 棋牌""".split()}, key=len, reverse=True)) + ")+"
_TRADE_ENDS = "(?:机构|中心|顾问|公司|门店|店铺|店|馆|行|社|部|网|平台|服务部|工作室|事务所|学校|集团|有限公司|有限责任公司|股份有限公司)?"
# 跟这些行业连着说的修饰词，不是名字（「配偶签证」「长途搬家」「全屋装修」）
_NOT_TRADE_NAMES = set("""配偶 家属 探亲 雇主 出境 入境 过境 落地 加急 长途 短途 同城 异地 跨省 全屋 整屋 半包 全包 旧房 老房 毛坯 精装 二手 无痛 隐形 金牌 王牌 住家 不住家 黑心 良心 无良
一站式 上门 到家 户外 旅拍 新娘 新郎 跟妆 自动挡 手动挡 科目 商铺 写字楼 厂房 卫生间 墙面 硕士 本科 博士 研究生 英联邦 一对一 小班 线上 线下 网上 名校 高考 中考 学前 英文 中文
陌生 骗子 熟人 街边 路边 路口 门口 小区 老牌 连锁 平价 豪华 深度 海淘 高仿 大件 小件 冷链 废品 旧衣 实木 真丝 纯棉 羊绒 进口 国产 手工 现磨 手冲 美式 冰美式 巧克力 港式 台式 川味
术后 产后 产前 居家 核酸 人脸 指纹 实名 学历 学位 同声 异步 校园 岗前 暑期 暑假 寒假 周末 夜间""".split())
_NOT_TRADE_EN = set("dependant dependent skilled worker payday schengen graduate biryani sourdough".split())
_ORG_TAIL_ZH = re.compile("(?P<kinds>(?:第[一二三四五六七八九十0-9]{1,3}|" + "|".join(sorted(_ORG_KINDS_ZH, key=len, reverse=True)) + ")*)"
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
_TOWN = (r"(?![区县省市镇乡村街路]|农村|城[镇乡]|[新古渔乡山旧老本邻外小大]村)(?:(?![有个各每几某这那该全])" + _ZH_NAME + r"){1,4}?(?:街道|社区|[镇乡村])"
         r"(?![镇乡村市]|街道|社区)")
_VILLAGE_NO = re.compile(r"(?:[ ]?[0-9]{1,3}[ ]?组)?[ ]?[0-9]{1,4}[ ]?号(?!楼)")       # 村里的门牌没有路名：「芦茨村 37 号」
_PLACE = re.compile(r"(?P<area>(?P<base>(?<=市)(?:(?![区县市镇乡])[一-鿿]){3}|[一-鿿]{2})(?:高新区|开发区|新区|[区县]))(?P<towns>(?:的?" + _TOWN + r")*)|(?<=市)(?:" + _TOWN + r")+"
                    r"|(?P<village>(?:" + _TOWN + r"){2,}(?<=村))(?=" + _VILLAGE_NO.pattern + ")")
_NOT_DISTRICT = set("小社园校郊景市片专辖街营禁灾分战老地个该这那本全各每某区县")
_MAYBE_DISTRICT = set("山城")                        # 「南山区」「东城区」是，「贫困山区」「老城区」不是：要么前面是市、省，要么后面跟着镇、门牌
_NOT_CITY = set("城超上都夜菜股楼门集本全我该各级辖街米")      # 「超市」「城市」「上市」「米市巷」：不是「昆山市」那样的市
# 连着区县、乡镇的路名、小区名（「西湖区文三路」「钱塘区金沙湖畔花园」）：至少两个字，不跨「的」「在」这类字
_STREET = re.compile(r"(?:" + _ZH_NAME + r"){2,6}?(?:路|街|大道|巷|弄|胡同|花园|小区|苑|公寓|新村|家园|大厦|广场)")
# 隔着「的」的只认路名（「滨江区的江南大道」），「的主要道路」「的商业街」不是
_STREET_OF = re.compile(r"的(?P<v>(?:" + _ZH_NAME + r"){2,6}?(?:路|街|大道)(?<!道路)(?<!公路)(?<!马路)(?<!线路)(?<!铁路)(?<!小路)(?<!条路)"
                        r"(?<!段路)(?<!高架路)(?<!条街)(?<!业街)(?<!行街)(?<!食街)(?<!老街)(?<!小街))")
_NUM = re.compile(r"(?<![0-9A-Za-z_])(?<![A-Za-z0-9]-)\(?[0-9](?:[ .\-/()]{0,2}[0-9])+\)?(?![0-9A-Za-z_])(?!-[A-Za-z0-9])")
_ZH_NUM = re.compile(r"[零〇一二三四五六七八九]{7,}")
# 公司、机构的简称：去掉这些尾巴（「合一律师事务所」也写成「合一律所」，「青石科技有限公司」也写成「青石科技」）
_ORG_TAILS = (("律师事务所", "律所"), ("股份有限公司", ""), ("有限责任公司", ""), ("有限公司", ""), (" Limited", ""),
              (" Ltd", ""), (" LLC", ""), (" Inc", ""), (" PLC", ""), (" GmbH", ""))
_ZH_DIGITS = str.maketrans("零〇一二三四五六七八九", "00123456789")
# 日期、时间、金额、百分数：本地模型列成号码也不换
_MONTH_EN = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
_NOT_LISTED = re.compile(r"(?:(?:[¥￥$£€]?[0-9][0-9,]*\.[0-9]{1,2}|" + _KEEP_NUM.pattern +
                         r"|(?:[0-9]{2,4}[ ]?年[ ]?)?[0-9]{1,2}[ ]?月(?:[ ]?[0-9]{1,2}[ ]?[日号])?|(?:19|20)?[0-9]{2}[ ]?年[初底前]?|[0-9]{1,2}[ ]?日"
                         r"|[0-9]{1,2}(?:st|nd|rd|th)?[ ]" + _MONTH_EN + r"|" + _MONTH_EN + r"[ ][0-9]{1,2}(?:st|nd|rd|th)?(?![0-9])"
                         r"|(?<=[a-z.,][ ])(?:19|20)[0-9]{2}(?![0-9])"
                         r"|[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?(?:[ ]?[AaPp][Mm])?|[0-9]{1,2}[ ]?点(?:半|[ ]?[0-9]{1,2}[ ]?分?)?|[0-9]+(?:\.[0-9]+)?[ ]?(?:%|个月|小时|分钟|[期天次个人]))[ ,~至到–-]*)+")
_HOLD = ("主目录", "卷名", "高熵串", "留着的数（日期、金额、版本号）")     # 这几样规则不是换成代号：列的整段碰到它们照规则的来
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
_NUM_BEFORE = re.compile(_CAPS + r"(?:[ ]?" + _DASH + r"[ ]?)?$")
_NUM_AFTER = re.compile(r"[ ]?" + _DASH + r"[ ]?(?:[0-9]{3,8}|[A-Z]{1,4}[0-9]{1,6})(?![0-9A-Za-z])")
_CAPS_BEFORE, _DIGITS_AFTER = re.compile(_CAPS + r"[ ]$"), re.compile(r"[ ][0-9]{2,8}(?![0-9A-Za-z])")
_CAPS_ONLY, _DIGITS_ONLY = re.compile(_CAPS), re.compile(r"[0-9]{2,8}")
_LABEL_BIT = re.compile(r"[ \t:#./,'\"()_-]*(?:(?P<zh>[一-鿿]+)|(?P<en>[A-Za-z]+)(?![A-Za-z0-9]))")
# 很短的号码（「桌号 12」的 12）：前面写着是号的才换，数人、数钱、说几点的那个 12 不换（_numbered）
_IS_NUMBER = re.compile(r"(?:(?<![0-9])(?<![0-9] )(?:号码|编号|号|码)|(?<![A-Za-z])(?i:number|no|id|ref|reference|code))[ \t:.#是为]*$|#[ ]*$")
_NAMES_NUMBER = re.compile(r"(?:" + "|".join(sorted(_LABEL_ZH - {"的", "我", "是", "为", "本人", "工作", "检查", "报告", "服务", "报名", "确认", "申请", "推荐"},
                                                      key=len, reverse=True)) +
                           r"|(?<![A-Za-z])(?i:room|table|seat|locker|gate|bay|desk|ticket|order|card|ext|extension))[ \t:.#是为]*$")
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
_QUANTITY = re.compile(r"(?:[¥￥$£€]|一共|总共|共|约|大概|第|满|超过?|近|[0-9][-/.:,])[ ]?$")
_FAMILY = {"人物": "人物", "公司": "机构", "机构": "机构", "项目": "项目", "地点": "地点", "地址": "地点"}   # 再看一遍列的简称认同一类
_CODE_TOKEN = re.compile(r"(?<![A-Za-z0-9_-])(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9](?:[A-Za-z0-9_-]*[A-Za-z0-9])?"
                         r"(?![A-Za-z0-9_-])")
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
_PATCH = re.compile(r"更新|补丁|安装|装不上|卸载|微软|(?i:windows|microsoft|update|patch|hotfix|install|rollup)")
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
                          r"(?:[ \t]*(?:(?i:number|numbers|no\.?|id|code|is|was|ref(?:erence)?)(?![A-Za-z])|编号|号码?|是|为|填|写)|[ \t]*[:.=#(「“\"'\[*|)」]|[ \t]*\n)*[ \t]*$")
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
_NOT_NAMES = re.compile(r"(?:大|小|老|新|旧|本|该|同|各|全|整|" + "|".join(sorted(_STOP_WORDS, key=len, reverse=True)) + r")*")       # 「学生公寓」「老小区」：不是小区名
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


def _dept(text: str) -> int:
    """text 开头（紧挨着公司、机构的代号）是部门、小组、产品的叫法（_DEPT）：几个字；不是：0。按分词看，最多看三个词：
    叫法自己成一段（「客服中心」可以连着几个），或者是一段的尾、前面是一个词（「研发部」「测试组」「心内科」「体检中心」「眼科」）；单个字的
    「部组处科」前面要有修饰的词（「后端」「组」分开的、「后端」「组组长」）。别的修饰的词只能是城市和部门常用的字眼
    （_DEPT_FIELDS，「杭州分公司」「研发中心」「技术支持团队」）：「挂号心内科」「最近部门调整」「加入团队」不并。词典里没有的叫法（「小程序」）照字头认。「科学家」「部署」「组织」这样一个词的一部分不算。"""
    m = _HAN_RUN.match(text)
    if not m:
        return 0
    run, words = m.group()[:12], _words()
    if e := next((e for e in sorted(_DEPT - words.keys(), key=len, reverse=True) if run.startswith(e)), None):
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


def _zh_org_name(text: str, end: int) -> int:
    """text[:end] 末尾的单位名的名字那一截从哪里开始（_orgs）：往前按分词一段一段看（_org_word），连着的几个单字合成一段（不认识的名字被分成
    单字：「启」「岚」「新」「蕾」「爱」「福」），碰到虚字（_ORG_STOP_CHARS：「约」「仁和」）就停，最多 8 个字。
    挨着尾巴的「和」只在和前面一个字单独成名字时算（「安和」，前面是虚字或者句首）。名字里要有 _org_core 认的一段；名字本身是带尾巴的单位名的，照它自己的名字算。没有名字返回 end。"""
    m = re.search(r"[一-鿿]{1,12}$", text[:end])
    if not m:
        return end
    units: list[str] = []
    single = False                       # units[0] 是不是几个单字合成的
    segs = _segment(m.group())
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
    if segs[-1] == "和" and (len(name) != 2 or end > 2 and _han(text[end - 3]) and text[end - 3] not in _ORG_STOP_CHARS):
        return end                         # 「会员号和健身房」的「和」是连词；「约安和诊所」的「安和」是名字
    if (inner := _ORG_TAIL_ZH.search(name)) and inner.end() == len(name) and _zh_org_name(name, inner.start()) == inner.start():
        return end                         # 名字本身是一个单位，它的名字不算（「浙江大学附属医院」的「浙江大学」）
    return end - len(name) if len(name) >= 2 and _org_core(units) else end


_HAN_RUN = re.compile(r"[一-鿿]+")
_CITY_ZH = re.compile("|".join(sorted((c for c in CITIES if _HAN_RUN.fullmatch(c)), key=len, reverse=True)))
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
            if (_made_of(key(city), CITY_KEYS) or open_names.place(city, sure=part.start() > 0)) and (m["whole"] is not None and at == words[0] or _STREET_END.search(v[a:at])):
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


def _short(v: str) -> bool:
    """很短的号码（「12」「A07」），或者写得像日期的（20240917）：只看它自己分不出是不是号码，要看前后的字（_numbered）。"""
    k = key(v)
    return bool(re.fullmatch(r"[0-9]{1,4}|[0-9a-z]{1,3}|(?:19|20)[0-9]{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])", k))


def _numbered(text: str, a: int, b: int) -> bool:
    """text[a:b] 这个很短的号码，这一处是不是真的当号码用：「桌号 12」是，「一共 12 个人」「12 点」「12-12」不是。"""
    k, before, after = key(text[a:b]), text[max(0, a - 24):a], text[b:b + 10]
    if _IS_NUMBER.search(before):
        return not re.match(r":[0-9]|[-/][0-9]{1,2}[-/]", after)
    if _COUNTED.match(after):
        return False
    if _NAMES_NUMBER.search(before) or not k.isdigit():
        return True
    return 3 <= len(k) <= 4 and k[:2] not in ("19", "20") and not (_QUANTITY.search(before) or re.match(r"[-/.:,][0-9]", after))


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


_GROUPED = ("证件", "银行卡", "银行账户", "电话")


def _cut_run(text: str, a: int, b: int) -> bool:
    """text[a:b] 是一串分组的数字（中间隔着空格、横杠）里的几组：卡号、电话的规则不认它，整串留给「长数字」换成一个代号。"""
    return bool(_IN_RUN.search(text, max(0, a - 2), a)) or bool(re.match(r"[ -][0-9]", text[b:b + 2]))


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
    short: bool = False       # 很短的号码：看前后的字，真当号码用的那几处才算（_numbered）
    first: bool = False       # 词典里写的：和别的名字抢同一个地方时先给它
    part: bool = False        # 认得的人的名（明远、mingyuan、sarah）：是不是他、占到哪里看前后的字（_own_word、_whole_en）
    family: frozenset[str] = frozenset()      # part 的：认得的人的英文、拼音的姓
    cased: bool = False       # 首字母大写的英文的公司、机构、地方名（Willow、Green Lane）：小写的英文句子里的小写写法不算（_in_prose）
    word: bool = False        # 地名去掉县乡镇村、单位名去掉尾巴的简称（临桂、明德）：在它那串汉字里自己成一段才算（_own_word；「龙潭虎穴」里的不算）
    gaps: dict[int, set[str]] = field(default_factory=dict)    # 这个写法自己带的分隔符：第几个字前面，哪几个
    brand: bool = False       # 和人人都知道的软件、牌子同名的人（「小米」「Kimi」）：当牌子用的地方不算（_brand_use）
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

    def places(self) -> set:
        if "_places" not in self.__dict__:
            self._places = _places_of(self)
        return self._places


_SURNAMES = set("赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜戚谢邹喻柏水窦章云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳"
                "唐罗薛伍余米贝姚孟顾尹江钟傅邓邱熊谭贾夏石田史龙叶黎易武戴莫汪毛程丁宋郭林高梁崔段侯邵万覃赖龚洪温翁耿关焦庄卢董杜阮纪舒屈项祝"
                "徐胡黄曾萧肖汤白刘廖雷康牛樊邢路安常乐倪殷毕郝齐伏")
_NAME_STARTS = _SURNAMES | set("小老阿")
_ALL_SURNAMES = _SURNAMES | set("于时佟阎单查辛简尚车聂岳燕冉桑桂苟仇甄裴蒲敖冷卓蓝闵柴瞿阳骆游艾景詹解应宗宣邬包左吉乔符封芮储靳巫班仲伊宫宁")       # 连不常见的：标签、词典已经说了是人名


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
    return (s, tail) if len(s) >= 4 and re.fullmatch(f"(?:{_SYLLABLE.pattern}){{2,}}", s) else None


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
    if _LOWER_BEFORE.search(text, 0, a):
        return bool(_LOWER_AFTER.match(text, b))
    return bool(_LOWER_START.search(text, 0, a) and _LOWER_AFTER2.match(text, b))


# 和人名同形的软件、牌子当牌子用（_brand_use）：后面跟着的东西、前面的动作
_BRAND_AFTER = re.compile(r"的?[ ]?(?:手机|电脑|笔记本|平板|手表|手环|耳机|电视|音箱|路由器|汽车|官网|客服|商城|旗舰店|专卖店|门店|之家|小程序|公众号|会员"
                          r"|账号|账户|订单|股价|股票|公司|集团|发布会|新品|产品|降价|涨价|应用|软件|客户端|大模型|模型|助手|输入法|浏览器|网盘|地图|钱包"
                          r"|(?i:app|apps|phone|phones|laptop|website|site|account|store|pay|cloud|chat|assistant|ai|api|model|plus|pro|premium"
                          r"|subscription|support|order|orders|shares|stock)(?![A-Za-z]))")
_BRAND_BEFORE = re.compile(r"(?:问一下|打开|下载|安装|卸载|登录|登陆|注册|用)[ ]?$|(?<![A-Za-z])(?i:ask|open|use|using|used|download|install"
                           r"|uninstall|launch|hey)[ ]$")


def _brand_use(text: str, a: int, b: int) -> bool:
    """text[a:b] 是人人都知道的软件、牌子的名字，在这里当牌子用：后面跟着东西、前面是用它的动作（「小米手机降价了」「问一下 Kimi」
    「在豆包里问」），或者是一个更长的公开名字的一截（「Claude Code」）。"""
    if _BRAND_AFTER.match(text, b) or _BRAND_BEFORE.search(text, 0, a) or text[a - 1:a] == "在" and text[b:b + 1] in ("上", "里"):
        return True
    after = (m := re.match(r"[ ]?[A-Za-z]+|[一-鿿]{1,2}", text[b:])) and m.group() or ""
    before = (m := re.search(r"(?:[A-Za-z]+[ ]?|[一-鿿]{1,2})$", text[:a])) and m.group() or ""
    return any(key(x) in PUBLIC_KEYS and key(x) != key(text[a:b]) for x in [*(text[a:b] + after[:k] for k in range(1, len(after) + 1)),
                                                                             *(before[k:] + text[a:b] for k in range(len(before)))])


_THINGS = ("公司", "机构", "地点", "地址", "项目", "账号", OTHER)     # 单位、地方、项目、群的名字：把词典里的名字包在里面的，长的赢


def _hits(text: str, forms: list[_Form]) -> list[tuple[int, int, _Form]]:
    """在折叠过的文字里找各种写法，映射回原文，不重叠：抢同一个地方时词典的先，其次长的先；长的把词典的整个包在里面的，长的先，
    用它自己的代号：单位、地方、项目、群的名字（_THINGS）不管里面是词典哪一节的、有几个（「<青栎>发货群」「<岚溪县>文化旅游局」都整个换），
    人名要里面只有一个、又不是「你」（「张薇薇」对词典的「薇薇」、「欧阳青梧」对词典里公司的「青梧」；「张薇李雷」各换各的，「老<你>」）。英文、数字开头结尾的写法，旁边不能再连着同一类字（小写字母紧跟着大写字母的
    地方算隔开，见 _camel；名字后面复数的 s 留在外面，见 _plural）；英文名字嵌在用户名里（zhangsan88、limingzhou_1990），整个词换掉。
    不跨过标点去配（见 _joined）。"""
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
            if form.short and not _numbered(text, a, b):
                continue
            if not form.gaps and not _han(form.name[:1]) and _ascii_alnum(form.s[0]) and _split_words(text[a:b]):
                continue
            if form.cased and text[a].islower() and _in_prose(text, a, b):
                continue
            if form.word and not _own_word(text, a, b):
                continue
            if form.capital and text[a].islower() and (" " in text[a:b] or form.s in NAME_WORDS) or form.asked and _a_word(text, a, b) and not _LOGIN.match(text, b) and not re.search("[a-z][A-Z]", text[a:b]):
                continue
            if form.brand and _brand_use(text, a, b):
                continue
            if form.part and _han(form.s[0]):
                if b - a != len(form.s) or _AN_ORG.match(text, b) or not _own_word(text, a, b, 8):
                    continue
                a = _surname_before(text, a)
            if form.digits and a > 0 and text[a - 1] == "+":
                a -= 1
            dash = form.cat == "项目"                 # 项目名、仓库名连着横线写（proj-larch、larch-api）：整个换
            if not form.digits and _ascii_alnum(form.s[0]) and not camel_a:
                while a > 0 and (_ascii_alnum(text[a - 1]) or text[a - 1] == "_" or dash and text[a - 1] == "-" and a > 1 and _ascii_alnum(text[a - 2])):
                    a -= 1
            if not form.digits and _ascii_alnum(form.s[-1]) and not camel_b:
                while b < len(text) and (_ascii_alnum(text[b]) or text[b] == "_" or dash and text[b] == "-" and b + 1 < len(text) and _ascii_alnum(text[b + 1])):
                    b += 1
            if form.part and _ascii_alnum(form.s[0]):
                a, b = _whole_en(text, a, b, form.family)
            found.append((a, b, form))
    for i, (a, b, form) in enumerate(found):
        if not form.first and not form.part:
            inside = [g for x, y, g in found if g.first and a <= x and y <= b]
            if inside and (form.cat in _THINGS or len({g.name for g in inside}) == 1 and (inside[0].cat != ME or form.cat == ME)):
                found[i] = (a, b, replace(form, first=True))
    taken: list[tuple[int, int, _Form]] = []
    for a, b, form in sorted(found, key=lambda h: (not h[2].first, -len(h[2].s), h[1] - h[0], h[0])):
        if all(b <= x or a >= y for x, y, _ in taken):
            taken.append((a, b, form))
    return sorted(taken, key=lambda h: h[0])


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
    """去掉连着的称呼（「Mrs Grace Okafor」「李雷老师」「教练Tom」）；没有称呼、去掉只剩一个姓的（「王老师」「Mrs Okafor」）返回 None。"""
    if m := _TITLED_EN.fullmatch(v):
        return m["v"] if " " in m["v"] else None
    if m := _TITLED_ZH.fullmatch(v):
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


# ── 认得的人只写了一部分：只写名、姓加称呼（_parts、_calls）──

_ROLE_ZH = "|".join(sorted({t for t in (*TITLES, *KIN) if len(t) > 1 and not t.isascii()}
                           | set("主任 教授 校长 院长 处长 科长 局长 部长 博士 大夫 队长 店长 馆长 班长 组长 董事长 总经理 总监 主管 老板 老板娘 工程师 警官 法官 秘书 顾问 嫂子 大嫂 大伯 大哥 大姐 大叔 大妈 大爷 伯伯 伯父 伯母".split()),
                           key=len, reverse=True))
_SUFFIX_ZH = "总工哥姐叔姨伯嫂董导"           # 一个字的称呼：「张总」「桂芳姐」
_SYLLABLE = re.compile(r"(?:[zcs]h|[bpmfdtnlgkhjqxrzcsyw])?(?:i?[ao]ng|uang|[eiu]ng?|[iu]?ang?|u?en|iao|ao|ou|u?ai|[eu]i|iu|[iuv]e|ia|u[ao]|er|[aoeiuv])")
# 名后面跟着这些字：是一个地方、一家单位的名字（「明远中学」）
_AN_ORG = re.compile(r"(?:中学|大学|小学|学校|学院|幼儿园|集团|公司|科技|教育|文化|传媒|医院|诊所|大厦|花园|小区|广场|公园|酒店|餐厅|书店|超市|路|街|楼|村|镇|县|市|湖|桥|站|奖|杯)")
# 英文名后面接着一个大写开头的词：多半是姓（「Sarah Jones」是另一个人），连它一起换；这些词除外
_NOT_SURNAMES = set("""i i'm i'll i've i'd thanks thank you your you're we we're our us the this that these those there here please can could would will
shall should is are am was were do does did don't have has had it it's its just hope hoping how what when where why who which my me on in at if and or
but for to from with not no yes hi hello hey dear re fwd as by of so any all one a an he she they his her their let let's looking sorry see great good
monday tuesday wednesday thursday friday saturday sunday january february march april may june july august september october november december
online offline away busy edit profile settings reply forward send sent call message messages chat today yesterday tomorrow now new view open share
joined left added changed updated shared liked commented invited accepted declined pm gmt bst mr mrs ms miss dr prof""".split())
_FUNCTION = _NOT_SURNAMES - NAME_WORDS        # 太常见，没法一处一处问的：拼音的姓和它们同形（He、She、You、An）时，只在称呼、落款这种位置上认（_calls）
_NEXT_WORD = re.compile(r"[ ](?:[A-HJ-Z]\.?[ ])?(?P<w>[A-Z][a-z'’-]+|[A-Z]{2,})(?![A-Za-z0-9@])")
_WORD_BEFORE = re.compile(r"(?<![A-Za-z])(?P<w>[A-Z][a-z]+|[A-Z]{2,})[ ]$")
_FAMILY_BEFORE = re.compile(r"(?<![A-Za-z'’-])(?P<w>[A-Za-z][A-Za-z'’-]+)(?:,[ ]?|[ /])$")
_INITIAL = re.compile(r"[ ][A-HJ-Z](?![A-Za-z'’])\.?")


def _surname_len(v: str) -> int:
    """汉字的名字里姓占几个字；打头的不是姓：0。"""
    return 2 if v[:2] in _COMPOUND and len(v) > 2 else int(v[0] in _ALL_SURNAMES)


@lru_cache(maxsize=1)
def _pinyin_surnames() -> set[str]:
    return {"".join(c) for s in (*_ALL_SURNAMES, *_COMPOUND) for c in product(*map(_syllables, s))}


def _parts(v: str) -> tuple[list[str], list[str]]:
    """一个人名拆成（姓的写法，名的写法），小写：张明远 → ([张, zhang], [明远, mingyuan])，Sarah Whitfield → ([whitfield], [sarah])。
    「Mr Stone」只有姓；不像人名的、张总这样的都是空的。"""
    v = normalize(v).strip()
    if (m := _TITLED_EN.fullmatch(v)) and re.fullmatch(r"[A-Za-z][A-Za-z'’-]+", m["v"]):
        return [m["v"].lower()], []
    v = _untitled(v) or v
    if re.fullmatch(r"[一-鿿]{2,4}", v):
        v = key(v)
        n = _surname_len(v)
        if not n or re.fullmatch(f"{_ROLE_ZH}|[{_SUFFIX_ZH}]", v[n:]):
            return [], []
        return tuple([x, *dict.fromkeys("".join(c) for c in islice(product(*map(_syllables, x)), 64))] for x in (v[:n], v[n:]))
    words = v.lower().split()
    if not (2 <= len(words) <= 4 and all(re.fullmatch(r"[a-z][a-z'’-]+", w) for w in words)) or re.fullmatch(_TITLE_EN, words[0], re.I):
        return [], []
    if words[0] in _pinyin_surnames() and all(map(_pinyin, words[1:])) and (len(words) > 2 or words[1] not in _pinyin_surnames()):
        return [words[0]], ["".join(words[1:])]                # ZHANG MINGYUAN
    return [words[-1]], [words[0]]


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


def _whole_en(text: str, a: int, b: int, family: frozenset[str]) -> tuple[int, int]:
    """英文、拼音的名连着姓：连姓一起（「Sarah Jones」「Li Mingyuan」是同名的另一个人）。姓在前的（「Thornton, Emma J.」）只认 family 里的姓。"""
    for _ in range(2):
        if (m := _NEXT_WORD.match(text, b)) and m["w"].lower() not in _NOT_SURNAMES:
            b = m.end()
    if (m := _WORD_BEFORE.search(text, max(0, a - 20), a)) and m["w"].lower() in _pinyin_surnames() and _pinyin(key(text[a:b])):
        a = m.start()
    elif (m := _FAMILY_BEFORE.search(text, max(0, a - 24), a)) and (w := m["w"].lower().replace("’", "'")) in family and (m["w"][0].isupper() or not _en_common(w)):
        a = m.start()
        if m := _INITIAL.match(text, b):
            b = m.end()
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

_AZ, _UP = "A-Za-zÀ-ÖØ-öø-ÿ", "A-ZÀ-ÖØ-Þ"
_EN_WORD = re.compile(rf"(?<![{_AZ}])(?<![{_AZ}]['’])[{_AZ}]+(?![{_AZ}])")


_MONTH = r"(?:April|May|June|July|August|Spring|Summer|Autumn|Winter)(?![A-Za-z])"


def _a_word(text: str, a: int, b: int) -> bool:
    """text[a:b] 是独立成词的一个英文词，可以带着复数、少了撇号的所有格的 s（「Graces email」「the Bakers」）：spots 会给它编号。"""
    m = _EN_WORD.match(text, a)
    return bool(m) and (m.end() == b or m.end() == b + 1 and text[b] == "s" and text[a].isupper() and b - a > 3)


_TITLE_BEFORE = re.compile(r"(?<![A-Za-z])(?:Mr|Mrs|Ms|Miss|Dr|Prof)\.?[ ](?:[A-Z]\.?[ ])?$")
# 后面连着写的姓：「Okafor」「McCarthy」「O'Connor」「de Souza」「Müller」
_NAME_AFTER = re.compile(rf"(?:[ ]{{1,2}}|-)(?:[A-HJ-Z]\.?[ ])?(?P<w>(?:(?:de|da|di|del|della|dos|van|von|der|den|la|le|bin|ten|ter)[ ]){{0,3}}"
                         rf"(?:[{_UP}](?=[{_AZ}]*[a-zß-ÿ])[{_AZ}]+(?:['’-][{_AZ}]{{2,}})*|[{_UP}]['’][{_UP}][{_AZ}]+|[{_UP}]{{2,}}))(?![{_AZ}@])")
_LOW_AFTER = re.compile(r"[ ](?P<w>[a-z]{4,})(?![A-Za-z0-9@])")                # 都小写的：「grace okafor」
_NAME_BEFORE = re.compile(r"(?<![A-Za-z'’.-])(?:(?P<w>[A-Z][a-z'’-]+)[ -]|[A-Z]\.[ ]?)$")                                       # 前面连着写的名、缩写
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
        elif b + 2 in people and text[b:b + 2] == ", " and text[a:b].lower() in family:
            b = people[b + 2]
        elif (m := _NAME_AFTER.match(text, b, high)) and not known(m["w"], m.end()) and (not m["w"].isupper() or text[a:b].isupper()):
            b = whole(m.end())
        elif text[a:b].islower() and (m := _LOW_AFTER.match(text, b, high)) and not public(m["w"]) and (not _en_common(m["w"]) or m["w"] in PLAIN_NAMES):
            b = m.end()
    if (m := _NAME_BEFORE.search(text, max(low, a - 24), a)) and (not m["w"] or not known(m["w"], a) and (not _en_common(m["w"]) or m["w"].lower() in PLAIN_NAMES)):
        a = m.start()
    elif (m := _FAMILY_BEFORE.search(text, max(low, a - 24), a)) and m["w"].lower() in family and m["w"][0].isupper():
        a = m.start()
    return a, b


# ── 标签说了是人名、生日的（Pseudonymizer._labelled）──

# 表单上的身份，中英文两张单子对着列
_WHO_EN = (r"emergency contact|next of kin|card ?holder|account holder|policy ?holder|passenger|patient|(?:co-|joint )?applicant|recipient|guardian|beneficiary"
            r"|guarantor|referee|witness|sponsor|interpreter|translator|solicitor|lawyer|director|trustee|executor|signatory|representative|claimant|candidate"
            r"|employee|supervisor|line manager|tenant|landlord|landlady|lodger|occupant|occupier|attendee|travell?er|visitor|driver|carer"
            r"|mother|father|parent|spouse|partner|husband|wife|son|daughter|child|brother|sister")
_WHO_ZH = (r"(?:紧急联系|联系|收件|收货|寄件|发件|申请|投保|被?保险|受益|监护|持卡|开户|乘机|乘车|入住|同行|预订|预约|承租|负责|经办|签收|就诊|担保|推荐|介绍|代理"
                  r"|见?证|赞助|资助|翻译|签字|委托|法定代表|法)人|乘客|旅客|租客|患者|病人|户主|车主|房东|员工|母亲|父亲|家长|配偶|丈夫|妻子|儿子|女儿")
_WHOSE = r"(?:" + _WHO_EN + r"|customer|guest|student|pupil|contact|sender|your|his|her)(?:['’]s)?(?:[ ]?[0-9]{1,2})?"
_PART_LABEL = (r"(?<![A-Za-z])(?i:(?:" + _WHOSE + r"[ _])?(?:first|last|given|family|middle|maiden|previous|former)[ _]?names?(?:\(s\))?|surnames?|forenames?)(?![A-Za-z])"
               r"|姓氏|(?<![一-鿿])[姓名]|(?<=的)姓|姓(?=先?填|写|[ ]?[A-Z])")
_NAME_LABEL = (r"(?<![A-Za-z])(?i:(?:" + _WHOSE + r"[ _]){0,2}(?:full|preferred|legal|real|chinese|english)[ _]name|" + _WHOSE + r"[ _](?:full[ _])?name)(?![A-Za-z])"
               r"|(?P<whose>[一-鿿]{0,8}?)(?:姓名|名字|全名|曾用名|中文名|英文名|户名)")
_ROLE_LABEL = (r"(?<![A-Za-z])(?i:(?<![A-Za-z][ _-])name|contact person|(?:signed|witnessed) by|" + _WHO_EN + r")(?![A-Za-z])|" + _WHO_ZH)
_LABEL_END = r"(?:[ ]?[0-9]{1,2}(?![0-9]))?(?:拼音|汉字|[及和、/](?:联系)?电话)?(?:[ ](?i:of)[ ][A-Za-z' ]{3,30}?)?(?:[ ]?\([^()\n]{0,40}\))?"
_NAME_LABELS = rf"(?:(?P<part>{_PART_LABEL})|(?P<full>{_NAME_LABEL})|(?P<role>{_ROLE_LABEL})){_LABEL_END}"
_WORD_EN = r"(?:[A-Za-z]\.|[A-Za-z][A-Za-z'’-]*)"
_FILLED = r"(?:先?填(?:的是|[的了写成过为])?|写(?:的是|成了|[的了成为])?|[是为叫])"         # 「姓填的是 ZHANG」「紧急联系人是陈桂芳」：本地模型挑资料时改写的
_NAMED = re.compile(_NAME_LABELS + rf"(?:(?P<colon>[\"'”」』]?[ \t]*(?:[:=]|(?:{_FILLED}[ \t]*)?(?=[「“]))[ \t]*[「\"'“]?)|[」』\"'”]?[ \t]*(?P<filled>{_FILLED})[ \t]*"
                    r"|[ \t*:]*(?P<line>\n)\s*|[ \t]+|(?<=\))|(?<=[姓名])(?=[A-Z]))"
                    r"(?P<v>(?:[一-鿿](?:[ ][一-鿿]){1,2}|[一-鿿]{1,6}(?:[·•・][一-鿿]{1,10}){0,3})(?![一-鿿]|[ ]?[:=])"
                    rf"|{_WORD_EN},[ ]{_WORD_EN}(?:[ ]{_WORD_EN})?|{_WORD_EN}(?:[ /]{_WORD_EN}){{0,3}})")
_NAME_CELL = re.compile(rf"(?:.*/)?[ ]*(?:{_NAME_LABELS})[ *:]*")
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
    写的只是一个名字的，返回空。"""
    parts = [x.strip() for x in _NAME_PARTS.split(normalize(v)) if x and x.strip()]
    names = [x for x in parts if re.fullmatch(r"[一-鿿]{2,4}", x) and (_surname_len(x) or _named_zh(x))
             or re.fullmatch(r"[A-Z][a-z'’-]+(?: [A-Z][a-z'’-]+){0,2}", x) and not (" " not in x and _en_common(x))]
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
        return tuple((_Form(s, cat, name, also, digits=True, short=short), False) for s in _number_forms(v))
    s, idx = fold(v := normalize(v))
    out: list[tuple[_Form, bool]] = []
    brand = cat in PERSONS and s in PUBLIC_KEYS
    if len(s) >= 2 or short:
        cased = (cat in ("公司", "机构", "地点") and bool(re.fullmatch(r"[A-Z][a-z]+(?: [A-Z][a-z]+)*", v)) and not named
                 and not remembered)
        word = not named and (cat in ("地点", "地址") and v in _place_short(name)
                              or cat in ("公司", "机构", OTHER) and _han(v[:1]) and (v in _org_bare(name) or v in _org_abbr(name))
                              or cat == "项目" and _han(v[:1]) and v in _project_core(name))
        gaps: dict[int, set[str]] = {}
        for k in range(1, len(s)):
            if gap := v[idx[k - 1] + 1:idx[k]]:
                gaps.setdefault(k, set()).update(gap)
        capital = cat in (ME, *PERSONS) and " " in v and all(_two_ways(w) or w in _FUNCTION for w in v.lower().split())
        out.append((_Form(s, cat, name, also, short=short, first=named, cased=cased, word=word, gaps=gaps, brand=brand, capital=capital), True))
    if person or cat == ME:              # 拼音本身是公开的名字的不要（「小米」的 xiaomi）
        out += [(_Form(p, cat, name, also, brand=brand), False) for p in pinyin_forms(v) if p not in PUBLIC_KEYS]
    elif cat in ("地点", "地址"):                 # 汉字的地名，文里写成拼音（「Shicheng Lanting Hotel」）
        out += [(_Form(p, cat, name, also), False) for p in _place_pinyin(v)]
    elif cat in ("公司", "机构", "项目", OTHER) and re.fullmatch(r"[一-鿿]{2,4}", s):      # 单位名、项目名写成拼音（「Qingwu Technology」）
        out += [(_Form(p, cat, name, also), False) for p in _han_pinyin(s, 5)]
    return tuple(out)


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
        self._unsure: dict[str, tuple[str, str, tuple[str, ...]]] = {}      # 和平常的词同形的人名（小写）：是谁（_forms）
        # 两头的符号、群名后面的人数不算名字的一部分（tidy）：「青栎发货群(6)」和「青栎发货群」是一个
        entries = [(cat, list(dict.fromkeys(tidy(cat, v) for v in values))) for cat, values in dictionary.entries]
        pending = list(dict.fromkeys(tidy(OTHER, v) for v in dictionary.pending))
        named = {key(v) for _, values in [*dictionary.entries, *entries] for v in values}
        self._keep_words = [v for v in dictionary.keep if key(v) not in named and len(key(v)) >= 2]
        self._kept = {key(v) for v in self._keep_words}
        self._dict = {key(v): (cat, new[0], tuple(new)) for (cat, values), (_, new) in zip(dictionary.entries, entries) for v in [*values, *new]}
        rows = {**{key(v): (OTHER, v, (v,)) for v in pending if key(v) not in self._kept}, **self._dict}
        # 先到先得：词典 > 记住的事 > 备忘里的同音写法 > 这个对话已有的代号 > 本地模型列的实体 > 词典「待确认」；
        # 「不换」压过后面五种
        targets = [(cat, values[0], tuple(values), v, True) for cat, values in entries for v in values]
        self._named = named
        self._remembered = {key(v) for _, v in self._split(memory)}
        mem = [(*d, v, d[0] in PERSONS) for cat, v in self._split(memory) if key(v) not in self._kept
               for d in [self._dict.get(key(v), (cat, v, (v,)))]]
        targets += mem
        targets += [(*rows[key(name)], h, True) for h, name in heard if key(name) in rows]
        targets += [(c["category"], c["value"], (c["value"],), c["value"], c["category"] in PERSONS)
                    for c in book.codes if c["category"] not in STRUCTURAL and not self._dated(c["category"], c["value"])]
        listed = [(cat, v) for cat, v in self._bare(self._split((c, tidy(c, v)) for c, v in entities)) if not self._not_number(cat, v)]
        # 一个写法里写着几个名字的人（「王芳（Fiona）」）：每个名字都认，整个写法和每个名字都用头一个名字的代号；
        # 只有一个名字、别的是身份部门的（「王秀兰（妈妈）」「王芳 | 设计部」）：只换名字
        targets += [(cat, ns[0], (*ns, v), x, True) if len(ns) > 1 else (cat, u, (u,), u, cat in PERSONS)
                    for cat, v in listed for ns in [name_parts(v) if cat in PERSONS else []] for u in [ns[0] if ns else v]
                    for x in ([v, *ns] if len(ns) > 1 else [u])]
        targets += [(OTHER, v, (v,), v, True) for v in pending]
        targets += [(cat, name, also, s, False) for cat, name, also, v, _ in list(targets) if not self._public(v, cat)
                    for s in _aliases(cat, v)]                     # 公开的、不是名字的（「三年级重点班」）没有别的写法要换
        # 人人都知道的（public_names.py）、「不换」里的：只有词典里写了才换
        self._targets = [t for t in targets if key(t[3]) in named or not self._public(t[3], t[0])]
        # 屏幕上认出的没有类别：这一轮列成了地点、没列成人物的，和人名同一个写法的地名（「Georgia」）也按地点看
        kinds = {c: {key(v) for cat, v in entities if cat in c} for c in (PERSONS, ("地点", "地址"))}
        spots = kinds["地点", "地址"] - kinds[PERSONS]
        self._seen = [(OTHER, v, (v,), v, False) for v in seen if key(v) not in NAME_WORDS and not self._public(v, "地点" if key(v) in spots else "")]
        self._known = self._people(self._targets)
        self._apply_forms = self._known.forms
        self._name_forms = _Forms(f for f in self._apply_forms if f.cat not in WHOLE)
        self._listed_keys = {f.s for f in self._apply_forms}
        self._memory_forms = _Forms(self._forms(mem))
        whole = [(cat, name, also, v) if key(v) in named else (cat, (u := _unlabeled(cat, v)), (u,), u)
                 for cat, name, also, v, _ in self._targets if cat in WHOLE]
        self._whole_forms = _Forms(self._forms([(*t, False) for t in whole if not self._not_number(t[0], t[3])]))
        self._keep_forms = _Forms(self._forms([(KEEP, v, (v,), v, False) for v in self._keep_words]))
        # 列了的、整个是公开名字的（「中国驻英国大使馆」）：里面碰巧是别的名字的一截（群名叫「使馆」）不换（_inside_open）
        self._open_forms = _Forms(self._forms([(KEEP, v, (v,), v, False) for cat, v in entities if cat not in (*PERSONS, *NUMBERS) and self._public(v, cat)]))

    def _public(self, v: str, category: str = "") -> bool:
        """人人都知道的名字、城市，不是名字的东西（open_name），或者「不换」里的（词典里写了的除外）。"""
        k = key(v)
        return k not in self._named and (k in self._kept or open_name(v, category))

    def _split(self, items: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
        """列的地址、地点、号码只留要换代号的那几截（_pieces）；别的类别、词典里写了的、「不换」里的、人人都知道的不拆。"""
        out = []
        for cat, v in items:
            if cat not in WHOLE or key(v) in self._named or self._public(v, cat):
                out.append((cat, v))
                continue
            v = normalize(v).strip()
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
        return (cat in WHOLE and bool(_NOT_LISTED.fullmatch(v)) and not re.fullmatch(r"[0-9]{8}", v)      # 20240917 也可能是学号：看前后的字
                and not {key(v)} & (self._named | self._remembered))

    def _not_number(self, cat: str, v: str) -> bool:
        """列成号码却没有数字的（「学号」「NHS号」是名称，「LEGO City Fire Station」是商品），金额、日期，依据的编号（「关于我的 f10」），
        漏洞、标准的编号（_PUBLIC_ID、_PUBLIC_CODE）：不换。
        几个大写字母的（「KF」）是号码的开头：照换，后面连着的数字一起并进去（_number_bits）。"""
        n = normalize(v).strip()
        if cat in NUMBERS and ((m := _PUBLIC_ID.fullmatch(n)) and not m["kb"] or _PUBLIC_CODE.match(n) and re.fullmatch(r"[A-Za-z/]+[ -]?[0-9][0-9.:/-]*", n)):
            return True
        return (self._dated(cat, v) or bool(_EVIDENCE_ID.fullmatch(n))
                or (cat in NUMBERS and not re.search(r"[0-9]", v) and not _CAPS_ONLY.fullmatch(n)))

    def _forms(self, targets) -> list[_Form]:
        """各种写法；人名（targets 里 person 是真的）也认拼音。同一个写法先到先得，后来的带的分隔符并进去。
        人名和平常的词同形的（_two_ways）：记进 _unsure，独立成词的地方一处一处问（spots），别的写法（「Li Ke」「graceCV」「willyoung88」）照换。
        「你」那一节里小写的是账号，直接换。本机模型列成「其他」的（「May」）：大写开头的才换，小写的也问。"""
        out: dict[str, _Form] = {}
        for cat, name, also, v, person in targets:
            short = cat in NUMBERS and _short(v) and key(v) not in self._dict and key(v) not in self._remembered
            s = key(nv := normalize(v))
            if cat in PERSONS and not _number_like(v) and s not in self._dict and (bare := _untitled(nv)) and key(bare) in self._dict:
                continue                           # 去掉称呼词典里有：由词典那个来认，称呼留在外面
            for form, merge in _target_forms(cat, name, also, v, person, short, s in self._dict, s in self._remembered):
                if (cat in PERSONS or cat == ME and not v.islower()) and _two_ways(form.s):
                    self._unsure.setdefault(form.s, (cat, name, also))
                    form = replace(form, asked=True)
                elif cat == OTHER and form.s in NAME_WORDS and not person:
                    form = replace(form, capital=True)
                if (old := out.get(form.s)) is None or old.asked and not form.asked:
                    out[form.s] = form
                elif merge and any(not g <= old.gaps.get(k, set()) for k, g in form.gaps.items()):
                    out[form.s] = replace(old, gaps={**old.gaps, **{k: old.gaps.get(k, set()) | g for k, g in form.gaps.items()}})
        return list(out.values())

    def _people(self, targets) -> _Known:
        """认得的人。他的名和别的单位、地方、项目推出来的简称一样（「何思远」和「思远文化」的「思远」）：当他的名认，不当简称。"""
        forms, given, surnames, free, last = self._forms(targets), {}, {}, {}, {}
        whole = {f.s: f for f in forms}
        derived = lambda f: not f.first and f.cat != ME and f.cat not in PERSONS and f.s != key(f.name)      # noqa: E731
        for cat, _, _, v, _ in targets:
            if (cat == ME or cat in PERSONS) and (f := whole.get(key(v))):      # 同一个人的拼音写法（ZHANG MINGYUAN）算词典里那个
                family, names = _parts(v)
                surnames.setdefault(f.name, set()).update(family)
                for w in names:
                    given.setdefault(w, {})[f.name] = f
                    if (key(w) not in whole or derived(whole[key(w)])) and not _ordinary(w, family) and not _two_ways(w):
                        free[w] = _Form(key(w), "", w, (), part=True)
                for w in family:                   # 认得出来的英文的姓（_last）
                    if (not _han(w[0]) and key(w) not in whole and len(w) >= 4 and w not in _pinyin_surnames() and (not _en_common(w) or w in PLAIN_NAMES)
                            and not _two_ways(w) and not public(w)):
                        last[w] = _Form(key(w), "姓名", w, ())
        every, mine = frozenset().union(*surnames.values()), {f.s for f in free.values()}
        return _Known(_Forms([*(f for f in forms if f.s not in mine), *(replace(f, family=every) for f in free.values())]), given, surnames, every,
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

    def _form_names(self, text: str, forms: list[_Form]) -> list[tuple[int, int]]:
        """官方表格的编号在哪几处（_FORM_NAME）。词典里写了的、前后写着是门牌单号的（「储物柜 P60」「分机 P85」）不算；
        是一个更长的名字、还带着别的数字的号码的一部分的（「P85 2231」；「P45/P60」是两张表）也不算。"""
        out, longer = [], None
        for m in _FORM_NAME.finditer(text):
            (a, b), before = m.span(), text[max(0, m.start() - 24):m.start()]
            named = bool(_FORM_BEFORE.search(before))
            if (not (m["known"] or named or _FORM_AFTER.match(text, b)) or key(m.group()) in self._named or key(m.group()) in self._remembered
                    or not named and (_IS_NUMBER.search(before) or _NAMES_NUMBER.search(before)) or _NOT_FORM_BEFORE.search(before)
                    or _NOT_FORM_AFTER.match(text, b) or _POSTCODE.match(text, a)):
                continue
            if longer is None:
                longer = [(x, y, f.cat) for x, y, f in _hits(text, forms)]
            if not any(x <= a and b <= y and (x, y) != (a, b) and (cat not in NUMBERS or re.search("[0-9]", _FORM_NAME.sub("", text[x:y]))) for x, y, cat in longer):
                out.append((a, b))
        return out

    def _keep(self, text: str, forms: list[_Form] | None = None) -> Iterator[tuple[int, int, str]]:
        """「不换」里的词、官方表格的编号（_form_names）原样留着。「不换」的词是一个更长的名字（forms，默认 apply 用的那些）、门牌、区县的一部分时不留：
        「不换」有「阳光」，「阳光诊所」「阳光路 8 号」照换。"""
        forms = self._apply_forms if forms is None else forms
        hits, official = [(a, b) for a, b, _ in _hits(text, self._keep_forms)], self._form_names(text, forms)
        last = 0
        for a, b in sorted({*self._kept_words(text, hits, forms), *official}):
            if a >= last:
                yield a, b, text[a:b]
                last = b

    def _kept_words(self, text: str, hits: list[tuple[int, int]], forms: list[_Form]) -> Iterator[tuple[int, int]]:
        if not hits:
            return
        book, self.book = self.book, Codebook()      # 这里只看位置，不在这个对话的对照表里编号
        longer = [(a, b) for find in (self._addresses, self._districts, self._regex(_ADDR_EN, "地址")) for a, b, _ in find(text)]
        self.book = book
        longer += [(a, b) for a, b, _ in _hits(text, forms)]
        for a, b in hits:
            if not any(x <= a and b <= y and (x, y) != (a, b) for x, y in longer):
                yield a, b

    def _ruled(self, text: str) -> list[tuple[int, int, str]]:
        """光用规则（_shapes）的话这段文字会动哪几处：（开始，结束，哪一样规则）。只看位置，不编号、不记删了什么。"""
        book, removed, self.book, self.removed = self.book, self.removed, Codebook(), []
        left, out = [(0, len(text))], []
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
        self.book, self.removed = book, removed
        return out

    def _listed(self, text: str) -> Iterator[tuple[int, int, str]]:
        """列的整段地址、地点、号码（_whole_forms）：规则会把它切开、只换掉其中一截的，整段换成一个代号；和规则认的一段搭着边的
        并成一段。规则自己能整个换掉的留给规则（类别更准，列的也可能只是半截），规则碰不到的留给「名字」那一步；
        在一段日期、金额里面的，碰着要删的高熵串的，是一个更长的人名、公司名的一部分的（「Didsbury」对「Kwik Fit Didsbury」），不动。"""
        hits = _hits(text, self._whole_forms)
        if not hits:
            return
        ruled, last = self._ruled(text), 0
        names = [(x, y) for x, y, _ in _hits(text, self._name_forms)]
        for a, b, form in hits:
            if any(x <= a and b <= y and (x, y) != (a, b) for x, y in names):
                continue
            over = [(x, y, name) for x, y, name in ruled if x < b and a < y]
            cut = [(x, y) for x, y, name in over if name not in _HOLD]
            if not cut or any(x <= a and b <= y or name == "高熵串" for x, y, name in over):
                continue
            start, end = max(last, min(a, *(x for x, _ in cut))), max(b, *(y for _, y in cut))
            yield start, end, self._code(form.cat, form.name if (start, end) == (a, b) else text[start:end])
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
            if not (public(m.group()) or common(m.group())):           # 「/Volumes/team」是共享盘，不是谁的名字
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
                if m.group(g) and ok(m.group(g)) and not (category in _GROUPED and _cut_run(text, m.start(g), m.end(g))):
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
                a, s = _unwrap(s)
                if not _cut_run(text, m.start() + a, m.start() + a + len(s)):
                    yield m.start() + a, m.start() + a + len(s), self._code("电话", s)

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
                if _ESTATE.search(text, 0, m.end("area")):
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
                estate = _ESTATE.search(text[:name])
                a = name if name in places else self._name_start(text, name, name - estate.start() if estate else 0, floor, False)
                # 「花园」前面真有个名字，不是「隔壁小区」「学生公寓」
                good = estate and (name in places or a in places or not _NOT_NAMES.fullmatch(text[a:estate.start()]))
                if m["named"] and not good:
                    continue                                       # 光是「5 号楼」「A 座」：前面有小区名才算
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
            c = self.book.get(t) if done else None
            if not c or c["category"] not in (*cats, *both) or fit and not fit.fullmatch(c["value"]):
                continue
            value = c["value"]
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
            if value != c["value"]:
                out[i] = (self._code(category or c["category"], value), True)
        return [p for p in out if p[0]]

    def _longer(self, ps: list[Piece], forms: list[_Form]) -> list[Piece]:
        """长的名字赢：把代号换回真名再找 forms，找到的一段里有整个的代号、也有露着的字（「<Willow> 合唱团」对「Willow 合唱团」），
        连代号一起换成这个名字的代号。只切开露着的字，不切开代号、删掉的密钥；认得的人只写了名的（part）不算。"""
        spans, s = [], ""
        for t, done in ps:
            c = self.book.get(t) if done else None
            r = c["value"] if c else t
            spans.append((len(s), len(s) + len(r), t, done, bool(c)))
            s += r
        if not any(code for *_, code in spans):
            return ps
        hits = []
        for a, b, form in _hits(s, _Forms(f for f in forms if not f.part)):
            inside = [(x, y, done, code) for x, y, _, done, code in spans if x < b and a < y]
            if (any(code for *_, code in inside) and all(code and a <= x and y <= b or not done for x, y, done, code in inside)
                    and re.search(r"[^\W_]", "".join(s[max(a, x):min(b, y)] for x, y, done, code in inside if not done))):
                hits.append((a, b, self._target(form.cat, form.name, form.also)))
        if not hits:
            return ps
        out: list[Piece] = []

        def keep(lo: int, hi: int) -> None:
            for x, y, t, done, code in spans:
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
            c = self.book.get(t) if done else None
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
            value = left[start:] + c["value"] + right[:ends[-1]]
            if not (lw or rw) or not any(w.lower() in _UNIT_EN for w in [*lw, *c["value"].split(), *rw]) or key(value) in PUBLIC_KEYS:
                continue
            if lw:
                out[i - 1] = (left[:start], False)
            if rw:
                out[i + 1] = (right[ends[-1]:], False)
            out[i] = (self._code(c["category"] if c["category"] in ("公司", "机构") else "机构", value), True)
        return [p for p in out if p[0]]

    def _tails(self, ps: list[Piece]) -> list[Piece]:
        """代号后面紧挨着的叫法并进去：公司、机构的种类和尾巴（「<明德>实验小学」「<启岚>网络科技有限公司」），部门、小组、产品
        （「<青藤>后端组」「<青藤>云」「<青藤>研发部」），地名的县、区、乡、
        镇、村和 County、District 这些（「<临桂>县」「<Shicheng> County」）。中文的按分词看（_dept、_admin）：「<青藤>的」「<青藤>部署了」
        「<青藤>组织的活动」「<临桂>县城」不并。"""
        out = list(ps)
        for i, (t, done) in enumerate(out):
            c = self.book.get(t) if done else None
            if not c or i + 1 >= len(out) or out[i + 1][1]:
                continue
            after, n, cat = out[i + 1][0], 0, ""
            if (c["category"] in ("公司", "机构", OTHER) and (t := _ORG_TAIL_ZH.match(after))
                    and not (t["tail"] == "科技" and re.match(r"[园城馆局厅部]", after[t.end():t.end() + 1]))):
                n, cat = t.end(), _ORG_TAILS_ZH[t["tail"]] if c["category"] == OTHER else c["category"]
            elif c["category"] in ("公司", "机构", OTHER) and (n := _dept(after)):
                cat = "公司" if c["category"] == OTHER else c["category"]
            elif (c["category"] in ("地点", OTHER) and not re.search(r"[县区市乡镇村道]$", c["value"])        # 「<大坪村>村委会」不再并
                  and (n := _admin(after) or ((m := _ADMIN_EN.match(after)) and m.end()))):
                cat = "地点"
            if n:
                out[i] = (self._code(cat, c["value"] + after[:n]), True)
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
        found = self._org_spans(text)
        names = _hits(text, self._apply_forms) if found else []
        last = 0
        for a, b, cat in sorted(found, key=lambda f: (f[0], -f[1])):
            v = text[a:b]
            if a < last or self._public(v, cat):
                continue
            same = next((f for x, y, f in names if (x, y) == (a, b)), None)
            if not same and any(x < b and a < y and not (a <= x and y <= b)
                                or a <= x and y <= b and f.cat not in _THINGS and not _same_kind(f.cat, cat) for x, y, f in names):
                continue                   # 词典、列的名字把它包在里面或者交叉；里面有人名（「<薇薇>花店」「<Sarah> Rivoli Hotel」）
            if not same and any(x == a and text[y:y + 1] == " " and _han(text[y + 1:y + 2]) for x, y, f in names):
                continue                   # 「<PureGym> 健身房」：列的英文名后面隔着空格的中文叫法留在外面，和别处的 <PureGym> 是一个代号
            if not same and any(x == a and y < b and _same_kind(f.cat, cat) and _dept(text[y:b]) == b - y
                                and not ((t := _ORG_TAIL_ZH.match(text, y)) and t.end() == b) for x, y, f in names):
                continue                   # 「<青藤>客服中心」：同一类的名字后面只是部门，由 _tails 并进它的代号
            if same:
                yield a, b, self._target(same.cat, same.name, same.also)
            else:
                if key(v) not in self._named and (cat, v) not in self.guessed:
                    self.guessed.append((cat, v))
                yield a, b, self._code(cat, v)
            last = b

    def _org_spans(self, text: str) -> list[tuple[int, int, str]]:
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
            if a == start and (n := re.search(r"(?<![A-Za-z0-9'’&-])((?:[A-Z][A-Za-z'’-]+[ ]){0,3}[A-Z][A-Za-z'’-]+)[ ]?$", text[:a])):
                words = n[1].split(" ")
                k = max((i + 1 for i, w in enumerate(words) if w.lower() in _PLAIN_EN | _EN_LEAD), default=0)
                if words[k:] and _en_org_name(words[k:]):
                    a = n.start(1) + sum(len(w) + 1 for w in words[:k])   # 「Call Whitcombe诊所」：从「Call」后面算
            if a < start and not public(text[a:start]):     # 「字节跳动科技有限公司」
                found.append((a, m.end(), _ORG_TAILS_ZH[m["tail"]]))
        text = orig
        for m in _ORG_TAIL_EN.finditer(text):
            if span := self._en_org(text, m):
                found.append((*span, _ORG_TAILS_EN[m["tail"]]))
        return found

    def _en_org(self, text: str, m: re.Match) -> tuple[int, int] | None:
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
        while len(words) < 7 and (n := _EN_NAME_BEFORE.search(text, 0, starts[0])):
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

    def _org_shorts(self, text: str) -> Iterator[tuple[int, int, str]]:
        """程序认出来的单位名的简称（_org_bare：「Fernhill」「明德」）：用那个单位名的代号。"""
        for a, b, form in _hits(text, self._guesses()):
            yield a, b, self._target(form.cat, form.name, form.also)

    def _guesses(self) -> list[_Form]:
        """guessed 里的单位名和它们的简称的写法（最后一查也用）。"""
        if self._guessed_at != len(self.guessed):
            self._guessed_forms = self._forms([(cat, v, (v,), s, False) for cat, v in self.guessed for s in (v, *_aliases(cat, v))])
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
                longer = [(x, y) for x, y, _ in [*self._org_spans(text), *_hits(text, self._name_forms)]]
            if any(x <= a and b <= y and (x, y) != (a, b) for x, y in longer):
                continue
            yield a, b, self._code("地点", text[a:b])
            if of:
                yield of.start("v"), of.end("v"), self._code("地点", of["v"])

    def _keep_numbers(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _KEEP_NUM.finditer(text):
            yield m.start(), m.end(), m.group()

    def _numbers(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _NUM.finditer(text):
            a, s = _unwrap(m.group())
            if len(_digits(s)) >= 7:
                yield m.start() + a, m.start() + a + len(s), self._code("号码", s)

    def _zh_numbers(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _ZH_NUM.finditer(text):
            d = m.group().translate(_ZH_DIGITS)
            yield m.start(), m.end(), self._code("电话" if re.fullmatch(r"1[3-9][0-9]{9}", d) else "号码", d)

    def _code_tokens(self, text: str) -> Iterator[tuple[int, int, str]]:
        for m in _CODE_TOKEN.finditer(text):
            if any(len(_digits(part)) >= 6 for part in re.split(r"[-_]", m.group())):
                yield m.start(), m.end(), self._code("编号", m.group())

    def _segmented(self, text: str) -> Iterator[tuple[int, int, str]]:
        """每一段数字都不到 6 位的分段编号（_SEGMENTED）。全是大写、两段以上有数字、加起来至少 5 位、不是日期的，自己就算；
        前后写着是编号的（_CODE_BEFORE、_CODE_AFTER），一段数字、小写的也算。漏洞、标准、型号（_PUBLIC_CODE、_STANDARD）不算；
        词典里有的、本地模型列了的，留给「名字」那一步。"""
        for m in _SEGMENTED.finditer(text):
            (a, b), v, head = m.span(), m.group(), m["head"].lower()
            if _PUBLIC_CODE.match(v) or _NOT_CODE_BEFORE.search(text, max(0, a - 30), a) or key(v) in self._listed_keys:
                continue
            segments = re.split(_DASH + "|/", m["rest"])[1:]
            nums, letters = [n for x in segments if (n := _digits(x))], [w for x in (head, *segments) for w in re.findall("[a-z]+", x)]
            total, upper = sum(map(len, nums)), v == v.upper()
            labelled = bool(_CODE_BEFORE.search(text, max(0, a - 60), a)) or bool(_CODE_AFTER.match(text, b)) and len(nums) > 1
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

    def _public_ids(self, text: str) -> Iterator[tuple[int, int, str]]:
        """漏洞、补丁、标准的编号（_PUBLIC_ID）：原样留着。"""
        for m in _PUBLIC_ID.finditer(text):
            if key(m.group()) not in self._named and (not m["kb"] or _PATCH.search(text[max(0, m.start() - 40):m.end() + 40])):
                yield m.start(), m.end(), m.group()

    def _names(self, text: str) -> Iterator[tuple[int, int, str]]:
        inside = self._inside_open(text)
        for a, b, form in _hits(text, self._apply_forms):
            if not inside(a, b, form):
                yield a, b, self._found(form, text[a:b], self._known)

    def _inside_open(self, text: str) -> Callable[[int, int, _Form], bool]:
        """text[a:b] 是列的群名、地名，夹在一个更长的公开名字里（_open_forms），又不是词典里写的。认得的人、单位照换（叫「玉林」的人，「广西玉林」里也换）。"""
        spans = [(x, y) for x, y, _ in _hits(text, self._open_forms)]
        return lambda a, b, form: form.cat in ("账号", "地点") and not form.first and any(x <= a and b <= y and (x, y) != (a, b) for x, y in spans)

    def _found(self, form: _Form, v: str, known: _Known) -> str:
        if not form.part:
            return self._target(form.cat, form.name, form.also)
        return self._part(form.name, v, known) if key(v) == form.s else self._whole(v, known)

    def _whole(self, v: str, known: _Known) -> str:
        """英文的名连着姓（_whole_en）、嵌在用户名里的（mingyuan88）：名和姓都对得上认得的一个人（「Thornton, Emma J.」），用他的代号；
        不然是另一个人（「Sarah Jones」）。"""
        words = [w.lower().replace("’", "'") for w in re.findall(r"[A-Za-z][A-Za-z'’-]+", v)]
        pairs = ((words[0], words[-1]), (words[1], words[0])) if len(words) > 1 else ()
        who = {f.name: f for g, s in pairs for f in known.given.get(g, {}).values() if s in known.family[f.name]}
        f = next(iter(who.values())) if len(who) == 1 else None
        return self._target(f.cat, f.name, f.also) if f else self.book.code("人物", v, self.turn)

    def _part(self, w: str, v: str, known: _Known) -> str:
        """认得的人只写了一部分。只写名、对得上的只有一个人：他的代号。只写姓（「张总」「陈阿姨」「Mr Zhang」）、几个人同名：不知道是谁，
        另给一个代号，换回原来的写法。"""
        who = [*known.given.get(w, {}).values()]
        return self._target(who[0].cat, who[0].name, who[0].also) if len(who) == 1 else self.book.code("姓名", v, self.turn)

    def _called(self, text: str, known: _Known) -> Iterator[tuple[int, int, str]]:
        """称呼、落款这种位置上认得的人的名和姓（_calls）：「Hi Lei」「Dear Mr Zhang」「陈阿姨」「小张」「祝好\n建国」。"""
        out: list[tuple[int, int, str]] = []
        for rx in known.calls(text):
            for m in rx.finditer(text):
                (a, b), v = m.span("v"), m["v"]
                if (v[0] != "姓" and not _own_word(text, a, b)) if _han(v[0]) else v.lower() in _FUNCTION and not v[0].isupper():
                    continue
                x, y = (a, b) if _han(v[0]) else _whole_en(text, a, b, known.every)
                if not any(x < q and p < y for p, q, _ in out):
                    out.append((x, y, self._part(v.lower().replace("’", "'"), v, known) if (x, y) == (a, b) else self._whole(text[x:y], known)))
        yield from sorted(out)

    def _last(self, text: str, known: _Known) -> Iterator[tuple[int, int, str]]:
        """认得的人的英文的姓单独写（「Whitcombe 一家」「the Nairs」「Nair 回邮件了」）：首字母大写的才算（「the turner」不算）；不是英文常用词、
        不是拼音的姓。不知道说的是谁（家里人、同姓的几个人），另给一个代号（「姓名」），换回原来的写法。称呼、落款里的（「Mr Nair」「Nair, P.」）
        由「称呼」那一步先认。"""
        for a, b, form in _hits(text, known.last):
            if text[a].isupper():
                yield a, b, self.book.code("姓名", text[a:b], self.turn)

    def _everyone(self) -> _Known:
        """认得的人，加上这一轮到现在代号表里新有的。"""
        return self._people([*self._targets, *[(c["category"], c["value"], (c["value"],), c["value"], c["category"] in PERSONS)
                             for c in self.book.codes if c["category"] not in STRUCTURAL and not self._public(c["value"], c["category"])]])

    def spots(self, texts: list[str]) -> list[_Spot]:
        """要发的几段（别的都换过代号了）里，每一处既能当人名、又是平常的词的英文词：NAME_WORDS，和认得的人的名和姓里、带着称呼写的姓
        （「Mr Stone」）、紧跟在人的代号后面的（「<人物1> Bell」）里 _two_ways 的；写着身份的（「同事 Priya」「老师 Austin」），不是平常的词也问。
        「不换」里的、公开网站的网址里的不算。认得的人的名、姓后面多一个 s 的（「Graces email」「the Bakers」）也算，s 不算进去。"""
        known, n, out = self._everyone(), 0, []
        mine = {*self._unsure, *known.given, *known.every, *(w for c in self.book.codes if c["category"] == "姓名" for w in c["value"].lower().split())}
        titled = {m[m.lastgroup].lower() for t in texts for m in _BY_TITLE.finditer(t)}
        ours = {w for w in mine if _two_ways(w)}
        words = (NAME_WORDS | ours | {w for w in titled if _two_ways(w)}
                 | {w for w in titled if len(w) > 2 and w not in _FUNCTION and (w in CITY_KEYS or not public(w))}) - self._kept
        for i, text in enumerate(texts):
            links = [m.span() for rx in (_SCHEME_URL, _BARE_URL) for m in rx.finditer(text) if _public(m["host"])]
            for m in _EN_WORD.finditer(text):
                a, b = m.span()
                w = key(m.group())
                if w not in words and w[-1:] == "s" and w[:-1] in ours - self._kept and _a_word(text, a, b - 1):
                    w, b = w[:-1], b - 1
                if w in words and not re.match(r"['’][tT](?![A-Za-z])", text[b:]) and not any(x <= a < y for x, y in links):      # don't 不是 Don
                    sure = bool(_TITLE_BEFORE.search(text, 0, a))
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
        for i, text in enumerate(texts):
            here = [s for s in spots if s.text == i]
            people, stops = [s for s in here if s.n not in ordinary], [s.a for s in here if s.n in ordinary]
            done, at = "", 0
            for s in people:
                if s.a < at:
                    continue                                             # 「Will Stone」：前一个的姓
                a, b = _span(text, s.a, s.b, at, next((x for x in stops if x > s.a), len(text)), known.every, {x.a: x.b for x in people})
                v, w = text[a:b], key(text[a:b])
                if w in self._dict:
                    new = self._target(*self._dict[w])
                elif not v.isalpha():
                    new = self._whole(v, known)
                elif len(who := [*known.given.get(w, {}).values()]) == 1:
                    new = self._target(who[0].cat, who[0].name, who[0].also)
                elif who := self._unsure.get(w) or alone.get(w):
                    new = self._target(*who)
                else:
                    new = self.book.code("姓名" if _two_ways(w) or public(w) else "人物", v, self.turn, (w, w.title(), w.upper()))
                self.scanned.append({"value": v, "code": new, "found": v})
                done += text[at:a] + new
                at = b
            out.append(done + text[at:])
        return out

    def _labelled(self, text: str) -> Iterator[tuple[int, int, str]]:
        """标签说了是人名、生日的：「姓（拼音）」填「ZHANG」，姓名：林雨辰，标签和值上下两行。拆开的姓和名、不带年的生日各记各的
        （姓名、生日），只在标签后面换；整的记成人物、日期，别处出现也换。词典、记住的事里有的整名、日期留给后面的步骤。"""
        out: list[tuple[int, int, str]] = []

        def add(cat: str, a: int, b: int) -> None:
            if not any(a < y and x < b for x, y, _ in out):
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
            yield a, b, self._target(form.cat, form.name, form.also)

    def rules(self, text: str, guess: bool = True) -> list[tuple[str, Finder]]:
        """apply 按这个次序一样一样换：（名字，找法）。scripts/pseudonym_stats.py 按名字数每一样换了几处。
        guess：程序自己认单位名（_orgs）；plain_name 不用它（认出来的单位名要留给 names.py 判断）。"""
        return [*[(f"密钥:{kind}", self._secrets(rx, kind)) for kind, rx in _SECRETS[:2]],
                *[("密钥:gitleaks", self._gitleaks(rule)) for rule in secret_rules.rules_for(text)],
                *[(f"密钥:{kind}", self._secrets(rx, kind)) for kind, rx in _SECRETS[2:]],
                ("网址", self._scheme_urls), ("git 地址", self._regex(_GIT_SSH, "网址")), ("邮箱", self._regex(_EMAIL, "邮箱")), ("邮箱 at 写法", self._emails_at),
                ("不带协议的网址", self._bare_urls), ("不换", self._keep), ("公开的编号", self._public_ids), ("列的整段", self._listed), ("标签", self._labelled),
                *self._shapes(), *([("单位名", self._orgs), ("单位名的简称", self._org_shorts)] if guess else []), ("名字", self._names), ("称呼", lambda t: self._called(t, self._known)),
                ("姓", lambda t: self._last(t, self._known)), ("班级", self._regex(_CLASS, "机构")), ("中文数字", self._zh_numbers),
                ("长数字", self._numbers)]

    def _shapes(self) -> list[tuple[str, Finder]]:
        """名字以前的那些规则：记住的事，和按写法认的号码、设备、地址。"""
        return [("记住的事", self._memory), ("主目录", self._home),
                ("卷名", self._volumes), ("高熵串", self._random), ("身份证", self._regex(_ID, "证件")),
                ("护照", self._regex(_PASSPORT, "证件")), ("NI 号", self._regex(_NI, "证件")),
                ("IBAN", self._regex(_IBAN, "银行账户", iban_ok)), ("sort code", self._regex(_SORT_CODE, "银行账户", group="v")),
                ("银行卡", self._regex(_CARD, "银行卡", luhn_ok)), ("尾号", self._regex(_TAIL, "尾号", group="v")),
                ("代码里的编号", self._code_tokens), ("分段的编号", self._segmented), ("留着的数（日期、金额、版本号）", self._keep_numbers),
                ("国际电话", self._phones_intl), ("中国手机", self._regex(_PHONE_CN, "电话")),
                ("中国座机", self._regex(_PHONE_CN_LAND, "电话")), ("英国电话", self._regex(_PHONE_UK, "电话", _uk_ok)),
                ("美国电话", self._regex(_PHONE_US, "电话")), ("IP", self._regex(_IP, "IP")),
                ("QQ", self._regex(_QQ, "账号", group="v")), ("微信号", self._wechat), ("@用户名", self._handles),
                ("用户@主机", self._user_at_host), ("设备名", self._regex(_DEVICE, "设备")), ("某某的设备", self._devices_zh),
                ("车牌", self._regex(_PLATE, "车牌")), ("英国邮编", self._regex(_POSTCODE, "邮编")),
                ("中国邮编", self._regex(_POSTCODE_CN, "邮编", group="v")),
                ("中文门牌", self._addresses), ("区县", self._districts), ("英文门牌", self._regex(_ADDR_EN, "地址"))]

    def apply(self, text: str, guess: bool = True) -> str:
        """换成代号。"""
        text = normalize(text)
        ps = self._protected(text)
        for _, find in self.rules(text, guess):
            ps = _sub(ps, find)
        return _join(self._glue(self._doors(ps)))

    def final_check(self, text: str, others: Iterable[tuple[str, str]] = ()) -> str:
        """发出前最后一查：词典、这个对话的对照表、这一轮本地模型列的实体、词典「待确认」、屏幕上认出的专有名词、程序认出来的单位名和简称、
        others（别的对话的对照表里的（类别，真值），只用 GLOBAL 那几类）；名字也认拼音。查到就换成代号，记进 caught。
        和城市同名的人只在列了他的那个对话里换：本地模型把城市列成过人物（「寄件人曼彻斯特」），带到别的对话里城市就都换掉了。"""
        text = normalize(text)
        known = self._everyone()
        others = [(cat, v) for cat, v in others if cat in GLOBAL and not self._public(v, cat if cat in WHOLE else "")]
        forms = _Forms(known.forms + self._forms([*self._seen, *[(cat, v, (v,), s, cat in PERSONS and s == v) for cat, v in others
                                                                  for s in (v, *_aliases(cat, v))]]) + self._guesses())
        ps = _sub(self._protected(text), lambda t: self._keep(t, forms))

        def find(piece):
            inside = self._inside_open(piece)
            for a, b, form in _hits(piece, forms):
                if inside(a, b, form):
                    continue
                if form.cat == "尾号" and any(m.start() <= a < m.end() for m in _KEEP_NUM.finditer(piece)):
                    continue                       # 尾号和日期、金额里的数碰巧一样
                new = self._found(form, piece[a:b], known)
                self.caught.append({"value": form.name, "code": new, "found": piece[a:b]})
                yield a, b, new

        def called(piece):
            for a, b, new in self._called(piece, known):
                self.caught.append({"value": piece[a:b], "code": new, "found": piece[a:b]})
                yield a, b, new

        def last(piece):
            for a, b, new in self._last(piece, known):
                self.caught.append({"value": piece[a:b], "code": new, "found": piece[a:b]})
                yield a, b, new
        return _join(self._glue(self._longer(_sub(_sub(_sub(ps, find), called), last), forms)))

    def scan(self, text: str, items: Iterable[tuple[str, str]]) -> str:
        """发出前再看一遍（gateway.py 第 7 步：本地模型只看要发的这一段，列出还剩的名字、号码）：列的换成代号，记进 scanned。
        列的是已有实体的简称或一部分（「青石」对「青石科技」，同一类）：用那个实体的代号。人人都知道的、「不换」里的不换。"""
        known = [(cat, name, also, v) for cat, name, also, v, _ in self._targets] + \
                [(c["category"], c["value"], (c["value"],), c["value"]) for c in self.book.codes if c["category"] not in STRUCTURAL]
        items = [(cat, tidy(cat, normalize(v).strip())) for cat, v in items]
        forms: list[_Form] = []
        for cat, v in self._bare(self._split(items)):
            if len(key(v)) < (1 if cat in NUMBERS else 2) or CODE_RE.search(v) or self._public(v, cat) or self._not_number(cat, v):
                continue
            k = key(v)
            same = [t for t in known if _FAMILY.get(cat) and _FAMILY.get(t[0]) == _FAMILY[cat] and k in key(t[3])]
            if same:
                c, name, also, _ = min(same, key=lambda t: len(key(t[3])))
                forms += self._forms([(c, name, also, v, False)])
            elif ns := name_parts(v) if cat in PERSONS else []:
                forms += self._forms([(cat, ns[0], (*ns, v), s, False) for s in ([v, *ns] if len(ns) > 1 else ns)])
            else:
                forms += self._forms([(cat, v, (v,), s, False) for s in (v, *_aliases(cat, v))])

        forms = _Forms(forms)

        def find(piece):
            for a, b, form in _hits(piece, forms):
                new = self._target(form.cat, form.name, form.also)
                self.scanned.append({"value": form.name, "code": new, "found": piece[a:b]})
                yield a, b, new
        ps = _sub([(normalize(text), False)], lambda t: self._around_codes(t, [x for x in items if x[0] in WHOLE]))
        ps = [q for t, done in ps for q in ([(t, True)] if done else self._protected(t))]
        ps = _sub(ps, lambda t: self._keep(t, forms))
        return _join(self._glue(self._longer(_sub(ps, find), forms)))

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
            and not open_name(v, cat) and not (person and _made_of(key(v), CITY_KEYS))
            and not CODE_RE.search(v) and not _NOT_LISTED.fullmatch(flat.strip()) and not _EVIDENCE_ID.fullmatch(flat.strip())
            and Pseudonymizer(Codebook(), Dictionary(), 0).apply(flat, False) == flat)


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
