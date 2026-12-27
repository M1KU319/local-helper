"""填过的格子现在还是不是那样。gate.py 用。网页会把填好的清空、改掉：退回前一页、换了上面一格的时候。只比字，不叫模型。

  turned(ours, seen, empty)   不是那样了的，分两种：没了的、改成别的了的；键 → 填的那一次
  holes(ours, st, empty)      现在这一页上该有值、却没有的：必填的空着的，和填过又没了的；键 → 填的那一次，没填过的是 None
  tell(seen, gaps)           写成话：「就诊科室」原来填的「内科」，现在空着
ours 是 gate.done：每一格最后一次填的。was 是填以前的值，read 是填完在网页上读出来的（browser.mjs 记的）。
没了：现在空着，或者变回了填以前的样子。填完就读不出的（blind，网页自己画的下拉）看不出还在不在，不算。Agent 已核对为保留空白的选填项不算。
"""

from __future__ import annotations

if __package__:
    from . import check
else:
    import check


def turned(ours: list[dict], seen: dict[str, dict], empty: set[str]) -> tuple[dict[str, dict], dict[str, dict]]:
    lost, other = {}, {}
    for f in ours:
        s = seen.get(f["key"])
        if not s or s.get("blind") or (f["key"] in empty and not s["value"] and not s.get("required")):
            continue
        want, now = "" if f["value"] == "不勾" else f["value"].strip(), s["value"].strip()
        if now != want and not (now and now == f["read"].strip()):
            (lost if not now or now == f["was"].strip() else other)[f["key"]] = f
    return lost, other


def holes(ours: list[dict], st: dict, empty: set[str]) -> dict[str, dict | None]:
    """只依据当次回读判断缺项，用户发来新消息也不能证明验证码已经填好。"""
    here = {k: s for k, s in st["seen"].items() if s["look"] == st["look"]}
    lost = turned(ours, here, empty)[0]
    return {k: lost.get(k) for k in here if k in lost or k in check.blank(here)}


def tell(seen: dict[str, dict], gaps: dict[str, dict | None]) -> str:
    name = lambda s: f"「{s['group']} / {s['label']}」" if s["group"] else f"「{s['label']}」"      # noqa: E731
    now = lambda s: f"现在是「{s['value']}」" if s["value"].strip() else "现在空着"          # noqa: E731
    return "；".join(f"{name(seen[k])}原来填的「{f['value']}」，{now(seen[k])}" if f else f"{name(seen[k])}必填，还空着" + "，要用户自己填" * bool(seen[k]["secret"]) for k, f in gaps.items())
