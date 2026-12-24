"""填过的格子现在还是不是那样。gate.py 用。网页会把填好的清空、改掉：退回前一页、换了上面一格的时候。只比字，不叫模型。

  turned(ours, seen, said)   不是那样了的，分两种：没了的、改成别的了的（看不出还是不是一回事的也在这里）；键 → 填的那一次
  holes(ours, st, said)      现在这一页上该有值、却没有的：必填的空着的，和填过又没了的；键 → 填的那一次，没填过的是 None
  tell(seen, gaps)           写成话：「就诊科室」原来填的「内科」，现在空着
said 是他有出处的话（gate.vouched）：中途插进来的不算他叫清空、不算他填好了。ours 是 gate.done：每一格最后一次填的。was 是填以前的值，read 是填完在网页上读出来的（browser.mjs 记的）。
没了：现在空着，或者变回了填以前的样子。填完就读不出的（blind，网页自己画的下拉）看不出还在不在，不算。用户叫清空的不算。是不是一回事照 same.py。
"""

from __future__ import annotations

import re

import check
from orders import common, flat
from same import same

EMPTY = re.compile(r"清空|清掉|删掉|删了|去掉|拿掉|不要?填|别填|留空|(先|就|让它)空着|空着(吧|就行|就好|不管|不填)|\b(clear|remove|delete|leave .*(blank|empty))\b", re.I)      # 他叫清空一格
NOT_TOLD = re.compile(r"(别|不要|不用|不能|不许|无需|没有?)[^，,。；;]{0,4}(清|删|去掉|拿掉|空着|留空)|被|怎么|为什么|为啥|是不是|吗|呢|[?？]|\b(don['’]?t|do not|not|why|was|were|got)\b", re.I)      # 不要清空、怎么清空了、是不是被删掉了：不是叫清空


def emptied(ours: list[dict], said: list[dict]) -> set[str]:
    """他叫清空的格：填了以后说的，那一小句里有「清空」这样的字，又有这一格的名字或填的值（一样的两个字以上，先认最长的）。"""
    out = set()
    for r in said:
        mine = [(f["key"], flat(x)) for f in ours if f["t"] < r["t_ms"] for x in (f["label"], f["value"])]
        for c in (flat(x) for x in re.split(r"(?<=[，,。；;！!？?\n])", r["text"]) if EMPTY.search(x) and not NOT_TOLD.search(x)):
            while hit := max((common(x, c, 2) for _, x in mine), key=len, default=""):
                out |= {k for k, x in mine if hit in x}
                c = c.replace(hit, "|")
    return out


def turned(ours: list[dict], seen: dict[str, dict], said: list[dict]) -> tuple[dict[str, dict], dict[str, dict]]:
    lost, other, told = {}, {}, emptied(ours, said)
    for f in ours:
        s = seen.get(f["key"])
        if not s or s.get("blind") or f["key"] in told:
            continue
        want, now = "" if f["value"] == "不勾" else f["value"].strip(), s["value"].strip()
        name = f"{s['group']} {s['label']}"
        if now != want and not (now and any(x and same(now, x, name, name) for x in (want, f["read"]))):      # 看不出是不是一回事的，也列出来给他看
            (lost if not now or flat(now) == flat(f["was"]) else other)[f["key"]] = f
    return lost, other


def holes(ours: list[dict], st: dict, said: list[dict]) -> dict[str, dict | None]:
    """密码、验证码：上次看过以后他说过话，多半是他自己填好了，不算空着。银行卡的格子不归它填：付钱的框叫他填。"""
    spoke = any(r["t_ms"] > st["at"] for r in said)
    here, lost = {k: s for k, s in st["seen"].items() if s["look"] == st["look"] and s["secret"] != "银行卡" and not (s["secret"] and spoke)}, turned(ours, st["seen"], said)[0]
    return {k: lost.get(k) for k in here if k in lost or k in check.blank(here)}


def tell(seen: dict[str, dict], gaps: dict[str, dict | None]) -> str:
    name = lambda s: "「" + (f"{s['group']} / " if s["group"] else "") + s["label"] + s.get("nth", "") + "」"      # noqa: E731
    how = {"密码": "，用 password 填", "验证码": "，他说过的、查得到的就填，没有就请他填"}
    now = lambda s: f"现在是「{s['value']}」" if s["value"].strip() else "现在空着"          # noqa: E731
    return "；".join(f"{name(seen[k])}原来填的「{f['value']}」，{now(seen[k])}" if f else f"{name(seen[k])}必填，还空着" + how.get(seen[k]["secret"], "") for k, f in gaps.items())
