"""local_helper、collectors、errand 里每一个式子（re）对着一长串它认得的词、末尾一个它不认的字，都要马上有回话。

一段话有许多种切法、每一种都去试的式子，几十个字就算不完；Python 匹配式子时不放手，算不完的那一个让整个程序都不回话。
search、match、fullmatch 三种用法都试，不管现在用的是哪一种。"""

from __future__ import annotations

import ast
import importlib
import os
import re
import signal
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
P, C = re._parser, re._constants
MODULES = [".".join(f.relative_to(ROOT).with_suffix("").parts) for d in ("local_helper", "collectors") for f in sorted((ROOT / d).rglob("*.py"))
           if not f.stem.startswith("__")] + [f.stem for f in sorted((ROOT / "errand").glob("*.py"))]
sys.path.insert(0, str(ROOT / "errand"))
ENDS = ("鬱", "~x", "\n鬱", "0鬱", " 鬱")
NOTHING = (C.AT, C.ASSERT, C.ASSERT_NOT, C.GROUPREF, C.GROUPREF_EXISTS, C.FAILURE)          # 不占字的
A = {C.CATEGORY_DIGIT: ("1", r"\d"), C.CATEGORY_SPACE: (" ", r"\s"), C.CATEGORY_WORD: ("a", r"\w"), C.CATEGORY_NOT_WORD: ("，", r"\W"),
     C.CATEGORY_NOT_DIGIT: ("a", r"\D"), C.CATEGORY_NOT_SPACE: ("a", r"\S")}


def patterns(module: str) -> dict[str, re.Pattern]:
    """编好放在模块里的（列表、字典里的也算），和写在函数里、不用局部变量就拼得出来的。"""
    os.environ.setdefault("ERRAND_RUN", "/var/empty/errand_patterns")          # gate.py、expert.py 一装进来就要它
    m = importlib.import_module(module)

    def inside(name: str, v) -> list:
        return ([(name, v)] if isinstance(v, re.Pattern) else [x for k, y in v.items() for x in inside(f"{name}[{k}]", y)] if isinstance(v, dict)
                else [x for k, y in enumerate(v) for x in inside(f"{name}[{k}]", y)] if isinstance(v, (list, tuple)) else [])
    out = dict(x for k, v in vars(m).items() for x in inside(k, v))
    for n in ast.walk(ast.parse(Path(m.__file__).read_text(encoding="utf-8"))):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and getattr(n.func.value, "id", "") == "re" and n.args and n.func.attr != "escape":
            try:
                p = eval(compile(ast.Expression(n.args[0]), module, "eval"), vars(m))          # noqa: S307 —— 我们自己的源码
            except (NameError, TypeError):
                continue                   # 用了局部变量
            if not isinstance(p, re.Pattern) and p not in {q.pattern for q in out.values()}:
                out[f"第 {n.lineno} 行"] = re.compile(p, re.I)
    return out


def one(op, arg) -> str:
    """认得的一个字。"""
    if op is C.LITERAL:
        return chr(arg)
    if op is C.NOT_LITERAL:
        return "a" if arg != ord("a") else "b"
    if op is C.ANY:
        return "a"
    if op is C.RANGE:
        return chr(arg[0])
    if op is C.CATEGORY:
        return A[arg][0]
    if arg[0][0] is C.NEGATE:
        return next(c for c in "a1的 ，-" if not any(hit(x, c) for x in arg[1:]))
    return one(*arg[0])


def hit(x, c: str) -> bool:
    op, arg = x
    return ord(c) == arg if op is C.LITERAL else arg[0] <= ord(c) <= arg[1] if op is C.RANGE else bool(re.match(A[arg][1], c))


def words(tree) -> list[str]:
    """这一段认得的几种写法：每个岔口一种，别处取头一种。"""
    out = [""]
    for op, arg in tree:
        if op is C.BRANCH:
            got = [w for t in arg[1] for w in words(t)]
        elif op is C.SUBPATTERN:
            got = words(arg[3])
        elif op in (C.MAX_REPEAT, C.MIN_REPEAT, C.POSSESSIVE_REPEAT):
            got = [w * max(arg[0], 1) for w in words(arg[2])] + [""] * (not arg[0])
        elif op in NOTHING:
            got = [""]
        elif op is C.ATOMIC_GROUP:
            got = words(arg)
        else:
            got = [one(op, arg)]
            if op is C.IN and arg[0][0] is not C.NEGATE:
                got += [one(*x) for x in arg[1:8]]
        out = [a + got[0] for a in out] + [out[0] + g for g in got[1:]]
    return list(dict.fromkeys(out))[:400]


def loops(tree, ahead: str = ""):
    """每一处重复：前面要先有的字、重复的那一段认得的几种写法。"""
    for op, arg in tree:
        if op is C.BRANCH:
            for t in arg[1]:
                yield from loops(t, ahead)
            got = words(arg[1][0])[0]
        elif op is C.SUBPATTERN:
            yield from loops(arg[3], ahead)
            got = words(arg[3])[0]
        elif op in (C.MAX_REPEAT, C.MIN_REPEAT):
            yield from loops(arg[2], ahead)
            got = words(arg[2])[0] * max(arg[0], 1)
            if arg[1] > 8:
                yield ahead, [w for w in words(arg[2]) if w]
        elif op in (C.ASSERT, C.ASSERT_NOT):
            yield from loops(arg[1], ahead)
            got = ""
        else:
            got = words([(op, arg)])[0]
        ahead += got


class Slow(BaseException):
    pass


def slow(p: re.Pattern, limit: float = 0.5) -> str | None:
    """让它超过半秒的一段字。"""
    def ring(*_):
        raise Slow
    tree = P.parse(p.pattern, p.flags & ~re.UNICODE)
    texts = {a + w * (400 if len(w) == 1 else 40) for a, ws in [*loops(tree), ("", words(tree))] for w in ws}
    texts |= {a + (x + y) * 25 for a, ws in loops(tree) for x, y in zip(ws, ws[1:] + ws[:1])}
    old = signal.signal(signal.SIGALRM, ring)
    try:
        for t in (t + end for t in texts for end in ENDS):
            for f in (p.search, p.match, p.fullmatch):
                signal.setitimer(signal.ITIMER_REAL, limit)
                try:
                    f(t.encode() if isinstance(p.pattern, bytes) else t)
                except Slow:
                    return t
                finally:
                    signal.setitimer(signal.ITIMER_REAL, 0)
        return None
    finally:
        signal.signal(signal.SIGALRM, old)


@pytest.mark.parametrize("module", MODULES)
def test_every_pattern_answers_at_once(module: str) -> None:
    assert not (bad := {k: t[:80] for k, p in patterns(module).items() if (t := slow(p))}), bad


def test_the_check_itself_finds_one() -> None:
    assert slow(re.compile("(?:没有|没|有)+")) and slow(re.compile(r"(?:\d+|个)+")) and slow(re.compile(rb"(?:a|aa)+"))
    assert not slow(re.compile("(?:没有|是)+")) and not slow(re.compile("(?:没有|没|有)++"))
