"""他说的一句话，提醒该建、该改，还是不动、问他：tests/orders.txt 一行一句，照着查。不用数据库、不用模型：模型摘出的几样写在表里，
程序的判断照入口的次序走一遍（asked.settle；correct.Fix._run：是哪一条 → 是不是干脆的吩咐 → 改成什么）。

两头都量：不该动手的，动手的必须是 0；平常的吩咐，多问的不超过一成。"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from local_helper.secretary import REMINDER, asked, correct, ledger, retime, rules, when

LONDON = ZoneInfo("Europe/London")
NOW = datetime(2026, 12, 24, 10, 0, tzinfo=LONDON)       # 星期四
TABLE = Path(__file__).with_name("orders.txt")
DO = {"取消": "cancel", "改时间": "retime", "改内容": "reword", "撤销": "undo"}
DAY = re.compile(r"(?:(\d{4}) 年 )?(\d+) 月 (\d+) 日（星期.）")
KEYS = {"哪次": "which", "成": "what", "因": "reason", "后": "after"}


def once(text: str, at: str, origin: str = "asked") -> dict:
    return {"reminder_id": f"{text} {at}", "text": text, "due_ms": ledger.ms(datetime.fromisoformat(at).replace(tzinfo=LONDON)), "repeat": None,
            "status": "active", "fired_ms": None, "tz": "Europe/London", "origin": origin, "how": {}, "conversation_id": "c1", "turn": None}


def again(text: str, each: str, at: str) -> dict:
    r = when.repeating(each, at, None, datetime(2026, 12, 1, 6, 0, tzinfo=LONDON)).repeat
    return {**once(text, "2026-12-24"), "due_ms": ledger.ms(when.next_time(r, "Europe/London", NOW)), "repeat": r}


REMS = {p["text"]: p for p in (
    once("看牙", "2026-12-28 15:00"), once("开会", "2026-12-25 10:00"), once("取快递", "2026-12-24 18:00"), once("给妈妈打电话", "2026-12-26 19:00"),
    once("交水费", "2026-12-30 09:00"), once("买鸡蛋", "2026-12-26 10:00"), once("报告交了没有", "2026-12-29 09:00", "inferred"),
    again("吃药", "每天", "早上8点"), again("例会", "每周二", "下午2点"), again("交房租", "每月5号", "上午9点"))}
MEMS = ("邮件都用英文回", "住在曼城")


def shown(only: str | None = None, more: list[dict] = ()) -> dict[str, dict]:
    """给它看的（correct.targets 的样子）。only：只有这一条。more：再加的几条。"""
    ps = [*(p for p in REMS.values() if only in (None, p["text"])), *more]
    return {**{f"r{i}": {"kind": REMINDER, "p": p, "then": p, "here": True} for i, p in enumerate(ps, 1)},
            **{f"f{i}": {"kind": "chat.fact", "e": {"line": x}} for i, x in enumerate(MEMS, 1) if only is None}}


def change(do: str, name: str, text: str, when_: str | None = None, sees: dict | None = None, also: list[tuple] = (), just: list[str] | None = None, listed: list[str] | None = None,
           **ch) -> str:
    """模型说他要改 name 这一条：入口会怎么做。also：这一轮别的几处改动（动作，哪一条，改到什么时候）。just：刚说到的是哪几条（correct.near），
    没给的就是模型指的这几条。"""
    sees = sees or shown()
    at = {(x["p"]["text"] if "p" in x else x["e"]["line"]): k for k, x in reversed(sees.items())}
    blank = {"what": None, "which": None, "once": False, "reason": None, "after": "没有"}
    ch = {**blank, "target": at[name], "action": DO[do], "when": when_, **ch}
    found, t = [ch, *({**blank, "target": at[n], "action": DO[a], "when": w} for a, n, w in also)], sees[at[name]]
    ps = [x["p"] for x in sees.values() if x["kind"] == REMINDER]
    just = [n for a, n, _ in [(do, name, None), *also] if a == do] if just is None else just
    by = correct.Near([[p for p in ps if p["text"] in just]], here=ps)
    if correct.plain.LEFT.search(text):                       # 列过：上面列出来的几条里还没动的（correct.reckon）
        gone = {**once("寄信", "2026-12-24 12:00"), "status": "cancelled"}                   # 列过、后来取消了的那条
        by = correct.Near([[gone, *(p for p in ps if p["text"] in (listed or []))]], [{gone["reminder_id"]}])
    text, found, _ = correct.beside_day(text, found, sees, NOW)
    ch = found[0]
    if t["kind"] == REMINDER and (like := correct.pointed(text, ch, sees, found, by, NOW)) is not None:
        return "问：没说是哪一条，只能是 " + "、".join(p["text"] for p in like)
    if t["kind"] == REMINDER and (like := correct.rivals(text, ch, sees, found, by, NOW)):
        return "问：是哪一条，像的还有 " + "、".join(when.day_time(datetime.fromtimestamp(p["due_ms"] / 1000, LONDON)) + p["text"] for p in like)
    if do == "撤销":
        how, why = correct.unwanted(text, ch, sees, found, NOW)
        return {"drop": "撤销", "fix": f"问：他还说了「{why}」", "ask": f"问：{why}"}[how]
    if no := correct.doubt(text, ch, sees, found, NOW):
        return f"问：{no}"
    p = t["p"]
    try:
        new, scope, on, rest = correct.change_of(p, ch, text, NOW, rules.clocks([]), p, NOW, found, correct.beside(t, sees))
    except retime.Unclear as e:
        return f"问：{e}"
    if "text" in new:
        return f"内容：{new['text']}"
    if new.get("status") == "cancelled":
        return "取消"
    due = datetime.fromtimestamp({**p, **new}["due_ms"] / 1000, LONDON)
    at = ("" if due.year == NOW.year else f"{due.year}-") + f"{due:%m-%d %H:%M}"
    said = at if not p["repeat"] else f"{new['repeat']['text']} @ {at}" if scope == "every" else ("只这次 " if scope == "once" else "跳过 ") + DAY.sub(
        lambda m: (f"{m[1]}-" if m[1] else "") + f"{int(m[2]):02}-{int(m[3]):02} ", on)
    return said + ("，别的照旧；都要这样说：" + (rest or "没有") if rest is not None else "")


def build(name: str, text: str, items: list[dict]) -> str:
    """模型摘出了几件（头一件是 name）：建成什么样。"""
    made, unclear = asked.settle(items, text, NOW)
    if no := [x for x in unclear if x["what"] == name]:
        return f"问：{no[0]['why']}"
    return "、".join((f"{w.repeat['text']} @ " if w.repeat else "") + ("" if w.due.year == NOW.year else f"{w.due.year}-") + f"{w.due:%m-%d %H:%M}"
                    for it, w in made if it["what"] == name)


def run(left: str) -> str:
    head, *rest = left.split("；")
    do, name = head.split(" ", 1)
    text, bare, ch, also, items, more, only, just, listed = "", None, {}, [], [], [], None, None, None
    it = {"what": name, "when": None, "repeat": None, "until": None, "deadline": False, "after": "没有"}
    for x in rest:
        k, _, v = x.partition("：")
        if k == "句":
            text = v
        elif x == "一次":
            ch["once"] = True
        elif x == "截止":
            it["deadline"] = True
        elif x == "只有它":
            only = name
        elif k == "刚说":
            just = [n for n in v.split("、") if n]
        elif k == "列过":
            listed = v.split("、")
        elif k == "同名":
            more.append(once(name, v))
        elif k in ("重复", "到"):
            it["repeat" if k == "重复" else "until"] = v or None
        elif k == "后" and do == "建":
            it["after"] = v
        elif k in KEYS:
            ch[KEYS[k]] = v
        elif k == "还改":
            a, n, *w = v.split("|")
            also.append((a, n, w[0] if w else None))
        elif k == "另有":
            n, w = v.split("|")
            items.append({"what": n, "when": w, "repeat": None, "until": None, "deadline": False, "after": "没有"})
        else:
            bare = x
    if do == "建":
        return build(name, text, [{**it, "when": bare}, *items])
    return change(do, name, text, bare, shown(only, more), also, just, listed, **ch)


def rows() -> list[tuple[str, str, str]]:
    """（哪一节，左边，右边）。"""
    out, section = [], ""
    for line in TABLE.read_text().splitlines():
        if line.startswith("### "):
            section = line[4:].split("：")[0]
        elif line and not line.startswith("#"):
            left, right = line.split("  # ")[0].split(" => ")
            out.append((section, left, right))
    return out


@pytest.mark.parametrize("left, right", [pytest.param(a, b, id=a) for _, a, b in rows()])
def test_order(left, right):
    got = run(left)
    if right.startswith("问："):
        assert got.startswith("问：") and right.removeprefix("问：") in got, got
    else:
        assert got == right


def test_the_two_tables_are_big_enough_and_it_seldom_asks_too_much():
    """不该动手的一句都没动（每一行的右边都是「问：」）；平常的吩咐里多问的不超过一成。"""
    table = rows()
    keep, plain_, more = ([r for r in table if r[0] == s] for s in ("不该动手的", "平常的吩咐", "平常的吩咐里多问的"))
    assert len(keep) >= 150 and all(right.startswith("问：") for _, _, right in keep)
    assert len(plain_) >= 150 and not any(right.startswith("问：") for _, _, right in plain_)
    assert len(more) * 10 <= len(plain_) + len(more)


@pytest.mark.parametrize("target, text, at, asks", [
    ("2026-12-28 10:00", "把明天的开会取消", None, ["12 月 25 日", "12 月 28 日"]),
    ("2026-12-28 10:00", "明天的开会改到下午三点", "下午三点", ["12 月 25 日", "12 月 28 日"])])
def test_two_with_the_same_words_and_he_named_the_day_of_the_other_one(target, text, at, asks):
    """他说的那天是另一条的：不动，两条都列出来。"""
    sees = shown("开会", [once("开会", target)])
    ch = {"target": "r2", "action": "retime" if at else "cancel", "when": at, "which": None, "once": False, "what": None, "reason": None}
    like = correct.rivals(text, ch, sees, [ch], correct.Near([]), NOW)
    assert [when.day_time(datetime.fromtimestamp(p["due_ms"] / 1000, LONDON)).split("（")[0] for p in [*like, sees["r2"]["p"]]] == asks


@pytest.mark.parametrize("text", ["把明天的开会取消", "周二的开会取消"])
def test_the_day_he_named_is_not_its_day(text):
    """只有一条，他说的日子和它对不上：不动，问他。"""
    sees = shown("取快递", [once("开会", "2026-12-28 10:00")])
    assert change("取消", "开会", text, sees=sees).startswith("问：他说的「")
