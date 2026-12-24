"""公开名字的大名单：国家、城市、州省、政府机关、国家一级的部门、英文的亲属称呼、药名（名单在 public_names.py，国家和地区在 rules/regions.tsv，另读 JioNLP 自带的世界地名表）。
这些换成代号以后云端答不准，又认不出是谁，所以不换（pseudonym.py 的 open_name）。

只认整个名字：不去掉空格、不几个拼在一起认（「Lin Yi」不是 Linyi，「Ma Li」不是 Mali）；全大写的缩写（ICO、NICE）要大写才算。
和人名同一个写法的地名（Georgia、Chester、Kaifeng），类别是地点、地址时才算；和英国的镇、中国的区同名的（Kingston、「朝阳」），类别是地点、地址、机构时不算。列成人物的只放行亲属称呼、英文的药名。

机关是一条规矩的两边，用同一张行政区划表：公开的地名（地级以上）加机关的叫法（「杭州市公安局」「Leeds City Council」）是公开（office）；
市以下的地方和那里的机关（「西湖区」「桐庐县公安局」）是隐私（secretary/names.py 的 below_city）。
"""

from __future__ import annotations

import importlib.util
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

from pypinyin import lazy_pinyin

from .public_names import (_CN_CITIES, _CN_PROVINCES, _CN_REGIONS, AGENCIES, CITIES, CN_LATIN, CN_OFFICES, DRUG_ENDS_EN, DRUG_ENDS_ZH, DRUGS, EN_OFFICES, KIN_EN,
                           LOCAL_TOO, PEOPLE_TOO, PINYIN_PLAIN, REGION_SHORT, STATES, UK_CITIES, UK_COUNTIES, WORLD_CITIES)


@lru_cache(maxsize=1 << 16)
def plain(v: str) -> str:
    """比名字用的写法：不分大小写，去掉声调、撇号、句点、打头的 the、末尾的 's，连字符、斜杠算空格，& 算 and；有汉字的去掉空格。"""
    v = "".join(c for c in unicodedata.normalize("NFKD", v) if not unicodedata.combining(c)).casefold().replace("ł", "l").replace("ø", "o").replace("ß", "ss")
    v = re.sub(r"['’`]s\s*$", "", v).replace("&", " and ")
    v = " ".join(re.sub(r"[-‐-―/,()（）·]", " ", re.sub(r"['’`ʼ.]", "", v)).split()).removeprefix("the ")
    return v.replace(" ", "") if re.search(r"[一-鿿]", v) else v


def _jionlp(name: str) -> Path:
    """JioNLP 自带的一份词典（直接读文件，不加载 jionlp）。"""
    return Path(importlib.util.find_spec("jionlp").submodule_search_locations[0]) / "dictionary" / name


def _regions() -> list[str]:
    path = Path(__file__).parent / "rules" / "regions.tsv"
    return [n for line in path.read_text(encoding="utf-8").splitlines() if not line.startswith("#") for col in line.split("\t")[1:] for n in col.split("|")]


def _world() -> list[str]:
    """JioNLP 自带的世界地名表：国家的简称、全称，首都，大城市（中文）。"""
    rows = [line.split("\t") for line in _jionlp("world_location.txt").read_text(encoding="utf-8").splitlines() if "\t" in line]
    return [n for row in rows for col in row for n in col.split("/") if n]


def _latin(zh: str) -> list[str]:
    """汉字的城市、省的拼音写法。"""
    return CN_LATIN.get(zh) or ["".join(lazy_pinyin(zh))]


_CN = [*_CN_CITIES, *_CN_PROVINCES, *_CN_REGIONS[:5]]
_CAPS = re.compile(r"[A-Z][A-Z.&]{1,6}")
REGIONS = [*_regions(), *_world()]
CAPS = {n for n in [*REGIONS, *REGION_SHORT, *CITIES, *WORLD_CITIES, *STATES, *AGENCIES] if _CAPS.fullmatch(n)}          # 全大写的缩写
PLACES = {plain(n) for n in [*REGIONS, *REGION_SHORT, *CITIES, *UK_CITIES, *UK_COUNTIES, *(f"{c} County" for c in UK_COUNTIES), "County Durham", *WORLD_CITIES, *STATES, *(p for zh in _CN for p in _latin(zh))] if not _CAPS.fullmatch(n)}
SAME = {plain(n) for n in PEOPLE_TOO} | {plain(p) for zh in _CN if len(zh) == 2 and zh not in PINYIN_PLAIN for p in _latin(zh)}      # 和人名同一个写法的
LOCAL = {plain(n) for n in LOCAL_TOO}
WIDE = {plain(n) for n in [*_regions(), *REGION_SHORT, *STATES, *_CN_PROVINCES, *(p + "省" for p in _CN_PROVINCES), *_CN_REGIONS, "中国", "China"]}          # 国家、省、州：后面、前面可以直接连着城市
BODIES = {plain(n) for n in AGENCIES if not _CAPS.fullmatch(n)}
KINSHIP = {plain(n) for n in KIN_EN}
_CITY_TAIL = re.compile(r" (?:city|province|municipality|prefecture)$|(?<=[一-鿿]{2})[省市州府]$")


def place(v: str, sure: bool = True) -> bool:
    """公开的地名。sure：已经知道它是个地方；不知道的，和人名同一个写法的不算（「Hangzhou City」这样带着 City 的算）。「安大略省」「慕尼黑市」去掉尾字再看。"""
    p = plain(v)
    return v in CAPS or p in PLACES and (sure or p not in SAME) or (short := _CITY_TAIL.sub("", p)) != p and short in PLACES


# ───────────── 机关 ─────────────

@lru_cache(maxsize=1)
def below() -> tuple[frozenset[str], frozenset[str]]:
    """JioNLP 自带的行政区划表里市以下的：县（县级市、县、区、旗）、乡镇、街道的全名（「昆山市」「瓶窑镇」），和县不带尾字的（「昆山」）。"""
    with _jionlp("china_location.txt").open(encoding="utf-8") as f:                 # 省顶格，市缩进一格，县两格，乡镇、街道三格，村四格
        rows = [m.groups() for line in f if (m := re.match(r"(\t{2,3})([一-鿿]{2,}(?:[县区市旗镇乡]|街道|苏木))(?:\t|$)", line)) and len(m[2]) > 2]
    county = {x for tabs, x in rows if len(tabs) == 2}
    return frozenset(county | {x for _, x in rows if x[-1] not in "县区市旗"}), frozenset(x[:-1] for x in county)


def simplest(words) -> set[str]:
    """去掉由别的几个接起来就是它的词（「大数据」是「大」「数据」）。放在「一个接一个」的式子里，认得的不变，切法少一种：
    切法一多，后面对不上时每一种都去试，几十个字就算不完。"""
    words, out = set(words), set()
    for w in words:
        ends = {0}
        for i in range(len(w)):
            if i in ends:
                ends |= {j for j in range(i + 1, len(w) + 1) if w[i:j] in words and j - i < len(w)}
        if len(w) not in ends:
            out.add(w)
    return out


_any = lambda names: "|".join(sorted(map(re.escape, names), key=len, reverse=True))      # noqa: E731
_ZH_PLACE = _any({p for p in PLACES if re.fullmatch(r"[一-鿿]+", p)})
_EN_PLACE = _any({p for p in PLACES if not re.search(r"[一-鿿]", p)} | {"uk", "us", "uae", "eu"})
_EN_CITY = _any({p for p in PLACES if not re.search(r"[一-鿿]", p) and p not in LOCAL} | {"uk", "us", "uae", "eu"})          # 说是哪里的市政府、警察：和本地的镇同名的不算
_NATION = ("british|chinese|american|french|german|italian|spanish|portuguese|dutch|belgian|swiss|austrian|swedish|norwegian|danish|finnish|polish|czech|hungarian|romanian|greek|turkish"
           "|russian|ukrainian|irish|indian|pakistani|bangladeshi|japanese|korean|south korean|vietnamese|thai|philippine|malaysian|singapore|indonesian|egyptian|saudi|nigerian|kenyan"
           "|south african|canadian|australian|new zealand|mexican|brazilian")
_ZH_OFFICE = re.compile(rf"(?P<at>(?:{_ZH_PLACE}){{1,4}})市?(?:{_any(CN_OFFICES)})|(?:{_ZH_PLACE})?驻(?:{_ZH_PLACE}|[华英美法德日韩俄加澳欧])?(?:大使馆|总领事馆|总领馆|领事馆|使馆)")
_EN_OFFICE = re.compile(rf"(?:{_EN_CITY}) (?:{_any(map(plain, EN_OFFICES))})|city of (?:{_EN_CITY})(?: (?:council|police))?|government of (?:{_EN_PLACE})"
                        rf"|(?:(?:{_NATION}|{_EN_PLACE}) (?:embassy|high commission|consulate(?: general)?)|(?:embassy|consulate(?: general)?) of (?:the )?(?:{_EN_PLACE}))(?:(?: in)? (?:{_EN_PLACE}))?")


# 光是叫法，没说是哪里的（「使馆」「市公安局」「the council」）
_KIND = re.compile(rf"(?:当地|本地|那边的?)?[省市区县镇乡]?(?:{_any(CN_OFFICES)}|大使馆|总领事馆|总领馆|领事馆|使馆|派出所|街道办事?处?|居委会|村委会)|(?:the |local )?(?:{_any(map(plain, EN_OFFICES))}|high commission)")


@lru_cache(maxsize=1 << 14)
def office(v: str) -> bool:
    """公开的地方的政府机关：地级以上的地名（「浙江省杭州市」「Leeds」）加机关的叫法，和光是一个叫法的。只写两个字、又有个同名的县区的（「朝阳公安局」）不算。"""
    p = plain(v)
    if _KIND.fullmatch(p):
        return True
    if m := _ZH_OFFICE.fullmatch(p):
        return not m["at"] or p[m.end("at")] == "市" or m["at"] in PINYIN_PLAIN or m["at"] not in below()[1]
    return bool(_EN_OFFICE.fullmatch(p))


# ───────────── 药 ─────────────

_ZH_SALT = r"(?:盐酸|硫酸|氢溴酸|马来酸|苯磺酸|甲磺酸|富马酸|琥珀酸|酒石酸|枸橼酸|磷酸|醋酸)?"
_DOSE = (r"(?:[0-9][0-9 ]*(?:mg|mcg|µg|μg|g|ml|iu|units?|%|毫克|微克|克|毫升|单位)"
         r"|(?:肠溶|缓释|控释|分散|咀嚼|泡腾|软)?(?:片|胶囊|颗粒|注射液|滴眼液|口服液|混悬液|乳膏|软膏|凝胶|喷雾剂|气雾剂|吸入剂|栓|糖浆|滴剂)|[钠钙钾]"
         r"|tablets?|capsules?|cream|ointment|gel|inhaler|injections?|drops|spray|syrup|suspension|modified release|hydrochloride|sodium|calcium|potassium|maleate|succinate|tartrate"
         r"|sulf?ph?ate|phosphate|besilate|besylate|mesilate|mesylate|citrate|fumarate)")
_DRUG = re.compile(rf"(?:{_ZH_SALT}(?:{_any(map(plain, DRUGS))}|[一-鿿]{{2,6}}(?:{_any(DRUG_ENDS_ZH)}))|[a-z]{{3,24}}(?:{_any(DRUG_ENDS_EN)}))(?: ?{_DOSE})*")


@lru_cache(maxsize=1 << 14)
def drug(v: str) -> bool:
    """药名：常见的那些，和按通用名的词尾认的（「奥希替尼」「atorvastatin」）；后面可以带剂型、剂量。"""
    return bool(_DRUG.fullmatch(plain(v)))


# ───────────── 一起 ─────────────

def kin(v: str) -> bool:
    """英文的亲属、称呼、身份（「Father」「my mother」）。「Son」也是越南人的名、韩国人的姓：小写的才算。"""
    p = re.sub(r"^(?:my|your|his|her|our|their) ", "", plain(v))
    return p in KINSHIP and (p != "son" or v.islower())


@lru_cache(maxsize=1 << 16)
def listed(v: str, sure: bool = False) -> bool:
    """整个名字在大名单里（不是人物的）。sure：类别是地点、地址。"""
    return place(v, sure) or plain(v) in BODIES or kin(v) or office(v) or drug(v)
