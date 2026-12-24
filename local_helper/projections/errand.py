"""办事（./do，errand/gate.py 记的，docs/protocol.md「办事」）：一件事在检索里是一篇。

标题是哪个网站、那张表叫什么；正文是他说的话（回它停下来问的，带上它问的；它干活时插进来的一句标明没当依据）、办完了没有（最后一次判的结论和逐条的判定，errand/check.py）、每一格填了什么和依据
（填过几次的写最后一次，带上以前填的）、停下来问他的和他的回答、难题问 Gemini 的问话和回答（真名的；换了代号的那两份不放）。
存下来的网页（errand.page）不进这一篇。
种类写 errand.doc，ext_id 是这件事的编号，seq 是它最后一条记录（get_record 按它取回整篇）。全文、向量、扫名字三个投影器碰到它的
任何一条记录就把这一篇重做一遍。
有一条记录写不出来（缺一样、类型不对）：这一篇里没有它，别的照写；错记在它自己上（indexed）。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from psycopg import Connection, Cursor

from . import note_error

SOURCE, SAID, STEP, RUN, DOC = "mac:errand", "errand.said", "errand.step", "errand.run", "errand.doc"
PAGE, NEEDS, VERDICT, CONSULT = "errand.page", "errand.needs", "errand.verdict", "errand.ask"
STATUS = {"satisfied": "办到了", "unmet": "没办到", "unknown": "看不出"}
PASTE = re.compile(r"\[Pasted Content \d+ chars\](?: #\d+)?")      # 他贴进来的一大段，在 typed 里只剩这个占位


def id_of(ext_id: str) -> str:
    """一条记录属于哪件事。"""
    return ext_id.split("/", 1)[0]


def name(p: dict) -> str:
    """一格的名字：「行程 / 职业」。"""
    return f"{p['group']} / {p['on']}" if p.get("group") else p["on"] or "（没写字的按钮）"


def did(p: dict) -> str:
    """打开、填、点的这一下，一句。"""
    half = "（做成没有不知道）" * bool(p.get("late")) + "（填完网页自己走了）" * bool(p.get("left"))
    if p["do"] == "open":
        return f"打开 {p['url']}{half}"
    if p["do"] == "click":
        return (f"按「{p['on']}」" if p["on"] else "按那个没写字的按钮") + half
    return {"勾上": f"勾上「{name(p)}」", "不勾": f"不勾「{name(p)}」"}.get(p["value"], f"「{name(p)}」填「{p['value']}」") + half


def place(kind: str, p: dict) -> str:
    """一条记录是这件事的哪一处，给人看的（不写填的是什么）。"""
    if kind == STEP:
        p = {"do": None, "on": None, "url": None, "value": None, **p}
        return f"填「{name(p)}」" if p["do"] == "fill" else did(p)
    return {SAID: "你说的话", PAGE: "存下的网页", NEEDS: "从你的话里拆出的要求", VERDICT: "办完了没有的判定", CONSULT: "问 Gemini 的难题"}.get(kind, kind)


def basis(p: dict, offset_min: int) -> str:
    """这一格的值取自哪里，说的是别人的写上是谁，推的写上怎么推的，网页改过的写上填的是什么。offset_min：这条记录的 tz_offset_min，“几点”照它写。"""
    cut = f"；填的是「{p['typed']}」，网页改成了这样" if p.get("typed") else ""
    if p["basis"] == "guess":
        return ("照 Gemini 的说法：" if p.get("gemini") else "没找到依据，我猜的：") + p["source"] + cut
    how = f"；推出来的：{p['how']}" if p.get("how") else "" if p["exact"] or cut else "；那里没有一模一样的字，是推出来的"
    return "、".join(dict.fromkeys(cited(c, offset_min) for c in p["cites"])) + (f"；说的是{p['whose']}" if p.get("whose") else "") + how + cut


def cited(c: dict, offset_min: int) -> str:
    """关卡找到的一处原文。"""
    if "id" in c:
        return ("“关于我”里的 " if c["id"].startswith("f") else "你的习惯 ") + f"{c['id']}「{c['line']}」"
    if "t_ms" in c:
        return f"你 {datetime.fromtimestamp(c['t_ms'] / 1000, timezone(timedelta(minutes=offset_min))):%H:%M} {'贴进来的' if c['pasted'] else '说的'}「{c['line']}」"
    return f"网页上写的「{c['line']}」"


def answered(p: dict) -> str:
    """停下来问他的，他怎么答的。"""
    if p["state"] == "refused":
        return "你没点头" + (f"，说「{p['answer']}」" if p.get("answer") else "")
    return "你点了头" + (f"，没做成：{p['error']}" if p["state"] == "failed" else "")


def consulted(p: dict) -> str:
    """难题问 Gemini 的一次（errand.ask），后来怎样了，一句。"""
    return {"done": "答了", "refused": "要发以前停下来问你，你没点头" + (f"，说「{p['answered']}」" if p.get("answered") else "") + "，没有发",
            "denied": f"没有发：{p.get('why')}", "failed": ("发出去了，没等到回答：" if p.get("sent") else "没有发：") + str(p.get("error"))}.get(p["state"], "还没有回答")


def verdict(p: dict) -> dict:
    """办完了没有（errand.verdict 的一版）给人看的那几样。"""
    return {"verdict": p["verdict"], "missing": p["missing"], "why": p["why"],
            "requirements": [{k: r[k] for k in ("id", "text", "status", "reason")} for r in p["requirements"]]}


def gist(v: dict) -> str:
    """结论一句：办完了；没办完，差：…；要你看：…。"""
    return {"办完了": "办完了", "没办完": "没办完，差：" + "；".join(v["missing"])}.get(v["verdict"], "要你看：" + "；".join(v["missing"] + v["why"]))


def docs(cur: Cursor | Connection, ids: list[str]) -> list[tuple[dict, str, str]]:
    """这几件事各写成一篇：（像一条记录的头，标题，正文）。记录全删了的没有；来源说删了的（gone）、写不出来的不写进去。"""
    return _docs(cur, ids)[0]


def indexed(cur: Cursor, projector: str, ids: list[str]) -> list[tuple[dict, str, str]]:
    """给投影器用的 docs：写不出来的那几条，错记在它们自己上。"""
    out, bad = _docs(cur, ids)
    for seq, why in bad:
        note_error(cur, projector, seq, why)
    return out


def _docs(cur: Cursor | Connection, ids: list[str]) -> tuple[list[tuple[dict, str, str]], list[tuple[int, str]]]:
    """（各篇，写不出来的记录：（编号，原因））。一条写不写得出来，单拿它写一篇试。"""
    by: dict[str, list[dict]] = {}
    bad: list[tuple[int, str]] = []
    for r in cur.execute(
            "SELECT * FROM (SELECT DISTINCT ON (kind, ext_id) seq, kind, ext_id, t_event, tz_offset_min, gone, payload FROM records WHERE source_id = %s"
            " AND kind = ANY(%s) AND split_part(ext_id, '/', 1) = ANY(%s) AND erased_by IS NULL ORDER BY kind, ext_id, t_captured DESC, seq DESC) r"
            " WHERE NOT gone ORDER BY t_event, seq", (SOURCE, [SAID, STEP, RUN, VERDICT, CONSULT], sorted(ids))):
        try:
            _write([r])
        except Exception as e:  # noqa: BLE001 —— 只算字，不碰别的：出什么错都是这条的内容不对
            bad.append((r["seq"], f"{type(e).__name__}: {e}"))
        else:
            by.setdefault(id_of(r["ext_id"]), []).append(r)
    return [({"source_id": SOURCE, "kind": DOC, "ext_id": i, "seq": max(r["seq"] for r in rs), "t_event": rs[0]["t_event"]}, *_write(rs))
            for i, rs in sorted(by.items())], bad


def _write(rs: list[dict]) -> tuple[str, str]:
    steps = [r["payload"] for r in rs if r["kind"] == STEP]
    uniq = lambda key: "、".join(dict.fromkeys(p[key] for p in steps if p.get(key) and p["state"] == "done"))      # noqa: E731
    cells: dict[str, list[dict]] = {}
    for r in rs:
        if r["kind"] == STEP and r["payload"]["do"] == "fill" and r["payload"]["state"] == "done":
            cells.setdefault(r["payload"]["cell"], []).append(r)
    filled = [did(p) + f"（{basis(p, c[-1]['tz_offset_min'])}" + "".join(f"；先填过「{r['payload']['value']}」" for r in c[:-1] if r["payload"]["value"] != p["value"]) + "）"
              for c in cells.values() for p in [c[-1]["payload"]]]
    said = [(f"（它问：{p['asked']}）" if p.get("asked") else "") + p["said"] + "（它干活时插进来的，没当依据）" * bool(p.get("loose")) for r in rs if r["kind"] == SAID for p in [r["payload"]]]
    asked = [f"{did(p)}：{answered(p)}" for p in steps if p["why"] and p["state"] in ("done", "refused", "failed")]
    gemini = [f"问：{p['question']}\n" + (f"答：{p['answer']}" if p["state"] == "done" else consulted(p)) for r in rs if r["kind"] == CONSULT for p in [r["payload"]]]
    last = next((r["payload"] for r in rs if r["kind"] == VERDICT), None)
    judged = [f"{gist(verdict(last))}（做了 {last['upto']['steps']} 步以后判的）",
              *(f"{x['id']} {x['text']}：{STATUS[x['status']]}，{x['reason']}" for x in last["requirements"])] if last else []
    out = [(head, lines) for head, lines in (("你说的：", said), ("办完了没有：", judged), ("填的：", filled),
                                            ("停下来问过你的：", asked), ("难题问过 Gemini 的：", gemini)) if lines]
    return " ".join(x for x in ("办事", uniq("site"), uniq("title")) if x), "\n".join("\n".join([head, *lines]) for head, lines in out)


class Touched:
    """这一批里碰到了哪几件事。"""

    def __init__(self) -> None:
        self.ids: set[str] = set()

    def add(self, rec: dict) -> bool:
        """是办事的记录就记下，回 True。"""
        if rec["source_id"] == SOURCE:
            self.ids.add(id_of(rec["ext_id"]))
        return rec["source_id"] == SOURCE

    def take(self) -> list[str]:
        out, self.ids = sorted(self.ids), set()
        return out
