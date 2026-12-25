"""一格在问什么：看标签和组名认字。gate.py 用。

  piece(i, value)  值是单独一个数，这一格要的是日期里的月还是日；看不出是哪一样的，两样都算
  notes(i)         选填的备注框：备注、留言、补充说明、Notes、Comments……
"""

from __future__ import annotations

import re
import unicodedata

from same import MON

YES_NO = re.compile(r"是|否|有|无|没有|yes|no|true|false", re.I)
CALENDAR = re.compile(r"日期|日子|生日|出生(?!证|地|国|城市|省|顺序|体重|医院)|\bdate\b|\bbirth\b|\bd\.?o\.?b\b")
PIECE = {"m": re.compile(r"(?<![几每个半年])月份?$|\b(?:month|mm)\b"), "d": re.compile(r"(?:(?<=出生)|(?<![几每半整生作节假月]))日$|\b(?:day|dd)\b"), "y": re.compile(r"年份?$|\b(?:year|y{2,4})\b")}
NOTES = re.compile(r"备注(?!名)|留言|附言|补充(说明|信息|内容)?$|[其][他它](说明|信息|补充|备注)|附加说明|告诉我们|对我们说|意见|建议|反馈"
                   r"|(?<!please )\bnotes?\b(?! (that|your|the))|\bcomments?\b|\bremarks?\b|\bfeedback\b|\bsuggestions?\b|\bmessage\b|\b(additional|other|further) (information|info|details)\b|\banything else\b|\b(tell|let) us\b")


def plain(s: str) -> str:
    """全角当半角、小写；去掉括号里的、汉字中间的空格、两头的标点。"""
    s = re.sub(r"\([^()]*\)", " ", unicodedata.normalize("NFKC", s)).casefold().replace("’", "'")
    s = re.sub(r"(?<=[一-鿿]) +(?=[一-鿿\d])", "", re.sub(r"\s+", " ", s))
    return re.sub(r"(?<=[a-z]) ?/ ?(?=[a-z])", " or ", s.strip(" *:?.,-_/"))


def free(i: dict) -> bool:
    """自己打字的一格，不是从几样里选。"""
    return i["choice"] is None and not i["options"] and i["role"] not in ("checkbox", "switch", "menuitemcheckbox")


def piece(i: dict, value: str) -> set[str]:
    """年月日拆成几格的：值是单独一个数（11、11月、2日、November），这一格要的是月（m）还是日（d）。看值自己带的字，再看标签，标签没说的看组名；
    是问日期的、哪儿都没说的，两样都算（要两样都对得上）。不是拆开的日期：空的。年是四位的，不会和月、日弄混，不归这里。"""
    v = plain(value).replace(" ", "")
    if not (m := re.fullmatch(r"(\d{1,2})(?:(月份?)|([日号]))?", v)) and not re.fullmatch(MON, v):
        return set()
    calendar = CALENDAR.search(plain(f"{i['label']} {i['group']}"))
    own = {"m"} if not m or m[2] else {"d"} if m[3] == "日" or m[3] and calendar else set()      # 11号：不是问日期的，多半是门牌
    asks = next((got for s in (i["label"], i["group"]) if len(got := {k for k, p in PIECE.items() if p.search(plain(s))}) == 1), set())
    if own or asks:
        return own | asks - {"y"}
    if not calendar:
        return set()
    return {"d"} if i["role"] == "gridcell" or int(m[1]) > 12 else {"m", "d"}      # gridcell：日历里的一天


def notes(i: dict) -> bool:
    return free(i) and not i["required"] and bool(NOTES.search(plain(i["label"])))
