"""话最长两万字（server.MAX_TEXT）。说时间、判断口气的那几个文件（phrase、when、plain、retime）里用局部变量现拼的式子，和从头到尾走一遍的
几步，遇到两万字的一长串也要马上有回话。放在模块里的、不用局部变量的式子在 tests/test_every_pattern.py 里试。"""

from __future__ import annotations

import ast
import contextlib
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path

import pytest
import test_every_pattern as every
import test_orders as orders

from local_helper.secretary import asked, correct, phrase, plain, remember, retime, rules, standing, when

FILES = {m.__name__.rsplit(".", 1)[1]: m for m in (phrase, when, plain, retime, correct, asked)}
DAY, NOW = date(2026, 12, 24), orders.NOW


def built() -> set[tuple[str, int]]:
    """函数里用局部变量现拼式子的那几处：（文件，第几行）。"""
    out = set()
    for name, m in FILES.items():
        for n in (n for f in ast.walk(ast.parse(Path(m.__file__).read_text(encoding="utf-8"))) if isinstance(f, ast.FunctionDef) for n in ast.walk(f)):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and getattr(n.func.value, "id", "") == "re" and n.args and n.func.attr != "escape":
                try:
                    eval(compile(ast.Expression(n.args[0]), name, "eval"), vars(m))          # noqa: S307 —— 我们自己的源码
                except (NameError, TypeError):
                    out.add((name, n.lineno))
    return out


class Watch:
    """顶替一个文件里的 re：记下它在哪一行用了什么式子。"""

    def __init__(self, name: str, seen: dict) -> None:
        self.name, self.seen = name, seen

    def __getattr__(self, what: str):
        real = getattr(re, what)
        if what not in ("search", "match", "fullmatch", "sub", "split", "findall", "finditer", "compile"):
            return real

        def call(pattern, *a, **k):
            flags = a[-1] if a and isinstance(a[-1], re.RegexFlag) else k.get("flags", 0)
            self.seen.setdefault((self.name, sys._getframe(1).f_lineno), re.compile(pattern, flags) if isinstance(pattern, str) else pattern)
            return real(pattern, *a, **k)
        return call


def go_round() -> None:
    """每一处现拼的式子都走到的几句平常话。"""
    for s in ("周一到周五", "周一、三、五", "每周一", "每天早上8点", "周二、周四", "每两周的周五", "每月1号", "周三或周四", "周一至周五每天早上七点"):
        with contextlib.suppress(phrase.Unclear):
            phrase.repeat(phrase.words(phrase.norm(s), DAY))
    when.fix_dates("12月28日（星期二）看牙，下周二 12-28，Dec 28 见", NOW, "看牙是 2026-12-28（星期一）")
    orders.run("改内容 买鸡蛋；句：鸡蛋不用买了，改成买豆浆；成：买豆浆")
    orders.run("改时间 看牙；句：看牙提前到四点，给妈妈打电话推到周日；四点；还改：改时间|给妈妈打电话|周日")
    orders.run("改时间 看牙；句：看牙改到周二，四点提前半小时提醒我；四点；还改：改时间|看牙|半小时")
    orders.run("改时间 吃药；句：这次吃药改到九点；九点；一次")
    orders.run("改时间 吃药；句：药那条，改到九点；九点")
    orders.run("改时间 例会；句：以后周二的例会改到四点；四点；哪次：周二")
    orders.run("取消 看牙；句：算了，看牙太贵了")
    orders.run("取消 看牙；句：算了，I still have to go to 看牙")
    plain.others("Al 明天来", {"Al"}), plain.refs("Al 和我妈明天来", {"Al"}), plain.persons("Al 和我妈明天来", {"Al", "苏念安"}), plain.owner("手机号是 077", "手机号", "她的手机号是 077", set())


def test_every_pattern_put_together_on_the_spot_answers_at_once(monkeypatch):
    seen: dict = {}
    phrase._split.cache_clear()                               # 别的测试拆过的句子，这里也要真的走一遍
    for name, m in FILES.items():
        monkeypatch.setattr(m, "re", Watch(name, seen))
    go_round()
    monkeypatch.undo()
    assert not (left := built() - set(seen)), f"没走到：{left}"
    assert not (bad := {k: repr(t[:40]) for k in sorted(built()) if (t := every.slow(seen[k]) or every.drags(seen[k]))}), bad


RUNS = ["一", "1", " ", "每", "3点，", "8点提醒我看牙，", "看牙改到四点，", "看牙取消？", "明天", "提醒我", "如果", "\n", "那天", "不过，", "天热，", "我妈去取，", "就", "都", "两条", "看", "不是", "除", "都取消，", "no need ", "also ", "再加一个，", "记一下，", "记一下", "谢谢，", "“记一下", "remember ", "车停 B2？"]


def noting(text: str) -> None:
    """「记一下……」：切成几段、问、照编号拼，每一段都指上，都说已经有了。"""
    done = [remember.Had("车停 B2"), remember.Had("看牙", ["明天下午3点"], "明天下午3点")]
    assert plain.to_note(text)
    for talk in (remember.linked([], text), remember.linked([(text, "（助手问他：内容是什么，他接着说）")], text)):
        assert remember.jot_prompt(talk, done)
        for already in ([], [*range(1, len(talk.some) + 1)]):
            found, _ = remember.jots({"items": [{"parts": [*range(1, len(talk.some) + 1)], "already": already}]}, talk, done, NOW.date())
            remember.said_prompt([x.what for x in found])


def answering(text: str) -> None:
    """问了他，他答了这一句：是不是答应、是不是说不用、说的是不是他自己、光是一个号、指的是哪一条、是不是以后都这样，后面要不要写哪天说的。"""
    remember.answer_prompt([{"lack": remember.SHORTER, "piece": text}], text)
    plain.agrees(text), plain.as_written(text), plain.declines(text), plain.myself(text), plain.bare_value(text), plain.always(text), plain.restores(text), plain.picks(text, ["车停在 B2", text])
    for one, more in ((text, "看牙"), ("看牙", text)):
        plain.copied(one, more, [text]), plain.borrowed(one, more, text), plain.owner(one, one, more, {"看牙", "Al"}), plain.others(one, {"Al"}), plain.himself(one)
        plain.inside(one, more), plain.clauses_of(one, more)
    plain.others(text + " al", {"al"}), plain.owner("x", text, "她" + text, set()), plain.owner("x", "车", "她" + text, set())
    remember._rest(text, [text]), remember._rest(text, ["看牙"]), remember.unowned({"line": text, "values": []}, text, [text], {"Al"})
    remember.swap_prompt(text, text, "车停在 B2"), remember.lasting_prompt(text, text), remember.led(text), remember._name(text, None), remember._name("密码 " + "".join(text.split()), []), remember.apart(*({"line": x, "values": [{"value": "Al", "type": "人物"}]} for x in (text, "车停在 B2")))
    plain.opened(text), plain.denied(text), plain.kin(text), plain.persons(text, {"al", "看牙"}), plain.sentence(text, len(text) - 1), plain.missed(text, plain.parts(text)), plain.undated(plain.dated(text, NOW.date())), plain.near(text, "看牙"), plain.near("看牙", text)


def handed(text: str) -> None:
    """哪一截是叫助手写、改的，说没说事，是不是整句答应，和摘出来的一句是不是同一件，从第几个字起说的是它。"""
    plain.before_handed(text), plain.tells(text), remember.consents(text), remember._same_as(text, text), remember._holds([text], text), remember._begins(text, text)


def ordering(text: str) -> None:
    """叫助手以后照办的几处在哪几段，问的话怎么写，放开的是哪一条。"""
    ban = {"kind": "chat.habit", "line": "以后别给房东打电话"}
    standing.find(text, [ban, {**ban, "line": text[:200]}]), standing.hints(text), standing.prompt(text, {1}, [ban["line"], text], text, text)
    if not plain.clauses_at(text):
        return
    r = standing.Reading(text, {1}, [standing.Order((1,), (), (), standing.MAY, standing.HIS, standing.HOLDS, standing.ALWAYS)], bans=[standing.Ban(standing.FREED, frozenset({1}))])
    r.clear(), r.line(r.orders[0]), r.plain(r.orders[0]), rules.covers(text, ban["line"]), rules.touches(text, ban["line"]), plain.only_always(text)


def whom(text: str) -> None:
    """摘出来的一句说的是谁：认得的人名有三百个。"""
    names = {"Al", "看牙", "车", *(f"张{n}" for n in range(300))}
    who = remember.heads(text, names)
    plain.nearest(plain.refs(text, names), text), remember.mistaken("佟芷兮住 5B", None, text, (plain.clauses_at(text) or [(0, len(text))])[-1], names | {*who}, text)


@pytest.mark.parametrize("run", RUNS)
def test_a_long_run_of_the_same_is_answered_in_seconds(run):
    """平常的一句前面、后面接着一长串：建提醒、改提醒、撤销各走一遍。慢的是一个词一个词地看，那时候别的事照样有人答。"""
    long = run * (19_900 // len(run))
    text = f"{long}，看牙改到四点，明天下午3点提醒我看牙"
    steps = {
        "建": lambda: asked.settle([{"what": "看牙", "when": "明天下午3点", "repeat": None, "until": None, "deadline": False, "after": "没有"}], text, NOW),
        "建，一长串在后面": lambda: asked.settle([{"what": "看牙", "when": "明天下午3点", "repeat": None, "until": None, "deadline": False, "after": "没有"}], f"明天下午3点提醒我看牙，{long}", NOW),
        "改，一长串在后面": lambda: orders.change("改时间", "看牙", f"看牙改到四点，{long}", "四点"),
        "没说是哪一条": lambda: orders.change("取消", "看牙", f"{long}，那两条都取消，{long}"[:20_000], also=[("取消", "开会", None)]),
        "记一下，一长串在前面": lambda: noting(f"{long}，记一下车停 B2"),
        "记一下，记的是一长串": lambda: noting(f"记一下{long}"),
        "记一下，后面还有一件": lambda: noting(f"记一下{long}车停 B2"),
        "问了他，他答的": lambda: [answering(x) for x in (long, f"{long}对", f"对{long}", f"记一下{long}", f"{long}，记一下")],
        **{f"叫助手以后照办的，第 {n} 样": lambda x=x: ordering(x) for n, x in enumerate((long, f"以后别给房东打电话，{long}", f"{long}，可以给房东打电话了", f"要是{long}，就告诉我"))},
        "叫助手写的": lambda: handed(f"{long}，我爸有高血压"),
        "说的是谁，一长串在前面": lambda: whom(f"{long}，我住 5B"),
        "说的是谁，一长串在后面": lambda: whom(f"我住 5B，{long}"),
        "摘的就是一长串": lambda: asked.settle([{"what": long, "when": long, "repeat": long, "until": long, "deadline": True, "after": "没有"}], long, NOW),
        **{do + name: lambda do=do, at=at, name=name: orders.change(do, name, text, at, what="洗牙" if do == "改内容" else None)
           for do, at, name in (("取消", None, "看牙"), ("改时间", "四点", "看牙"), ("改时间", "四点", "吃药"), ("改内容", None, "看牙"), ("撤销", None, "住在曼城"))}}
    def seconds(f) -> float:
        began = time.process_time()
        with contextlib.suppress(phrase.Unclear):
            f()
        return time.process_time() - began
    for step, f in steps.items():                             # 机器忙的时候分到慢的核上，一次两次会超
        assert any(seconds(f) < 4 for _ in range(3)), f"{step}：连着三次都超过 4 秒"


def test_a_long_text_that_never_repeats_is_answered_in_seconds():
    """贴进来的一长篇，每一小句都不一样：找里面定几点、几条的规矩（rules.runs），读过的留不住，照样几秒。"""
    text = "".join(f"我{'去来买看听写读'[n % 7]}{n}{'米天点号次'[n % 5]}，" for n in range(3300))[:19_900]

    def seconds() -> float:
        began = time.process_time()
        standing.find(text, [])
        return time.process_time() - began
    assert any(seconds() < 6 for _ in range(3))
