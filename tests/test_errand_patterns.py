"""errand/ 里每一个式子（re）对着一长串它认得的词、末尾一个它不认的字，都要马上有回话：一段话有许多种切法、每一种都去试的式子，几十个字就能让关卡不回话。"""

from __future__ import annotations

import ast
import importlib
import os
import re
import signal
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent / "errand"
sys.path.insert(0, str(HERE))
P, C = re._parser, re._constants
MODULES = [f.stem for f in sorted(HERE.glob("*.py"))]
ENDS = ("鬱", "~x", "\n鬱", "0鬱", " 鬱")


def patterns(module: str) -> dict[str, re.Pattern]:
    """编好放在模块里的，和写在函数里、整个是一个字符串的。"""
    os.environ.setdefault("ERRAND_RUN", "/var/empty/errand_patterns")          # gate.py、expert.py 一装进来就要它
    out = {k: v for k, v in vars(importlib.import_module(module)).items() if isinstance(v, re.Pattern)}
    out |= {f"{k}[{x}]": p for k, v in vars(sys.modules[module]).items() if isinstance(v, dict) for x, p in v.items() if isinstance(p, re.Pattern)}
    for n in ast.walk(ast.parse((HERE / f"{module}.py").read_text())):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and getattr(n.func.value, "id", "") == "re" and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
            if n.args[0].value not in {p.pattern for p in out.values()}:
                out[f"第 {n.lineno} 行"] = re.compile(n.args[0].value, re.I)
    return out


def one(op, arg) -> str:
    """认得的一个字。"""
    if op is C.LITERAL:
        return chr(arg)
    if op is C.NOT_LITERAL:
        return "a" if arg != ord("a") else "b"
    if op is C.ANY:
        return "a"
    if op is C.CATEGORY:
        return {C.CATEGORY_DIGIT: "1", C.CATEGORY_SPACE: " ", C.CATEGORY_WORD: "a", C.CATEGORY_NOT_WORD: "，", C.CATEGORY_NOT_DIGIT: "a", C.CATEGORY_NOT_SPACE: "a"}[arg]
    if arg[0][0] is C.NEGATE:
        return next(c for c in "a1的 ，-" if re.fullmatch(f"[{c}]", c) and not any(hit(x, c) for x in arg[1:]))
    return chr(arg[0][1][0]) if arg[0][0] is C.RANGE else one(*arg[0])


def hit(x, c: str) -> bool:
    op, arg = x
    return ord(c) == arg if op is C.LITERAL else arg[0] <= ord(c) <= arg[1] if op is C.RANGE else bool(re.match({C.CATEGORY_DIGIT: r"\d", C.CATEGORY_SPACE: r"\s", C.CATEGORY_WORD: r"\w", C.CATEGORY_NOT_WORD: r"\W", C.CATEGORY_NOT_DIGIT: r"\D", C.CATEGORY_NOT_SPACE: r"\S"}[arg], c))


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
        elif op in (C.AT, C.ASSERT, C.ASSERT_NOT, C.GROUPREF, C.GROUPREF_EXISTS):
            got = [""]
        elif op is C.ATOMIC_GROUP:
            got = words(arg)
        else:
            got = [one(op, arg)]
            if op is C.IN and arg[0][0] is not C.NEGATE:
                got += [one(*x) if x[0] is not C.RANGE else chr(x[1][0]) for x in arg[1:8]]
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
            got = (words(arg[2]) or [""])[0] * max(arg[0], 1)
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
    old = signal.signal(signal.SIGALRM, ring)
    try:
        every = words(P.parse(p.pattern, p.flags & ~re.UNICODE))
        texts = {a + w * (400 if len(w) == 1 else 40) for a, ws in [*loops(P.parse(p.pattern, p.flags & ~re.UNICODE)), ("", every)] for w in ws}
        texts |= {a + (x + y) * 25 for a, ws in loops(P.parse(p.pattern, p.flags & ~re.UNICODE)) for x, y in zip(ws, ws[1:] + ws[:1])}
        for t in texts:
            for f in (p.search, p.match, p.fullmatch):
                for end in ENDS:
                    signal.setitimer(signal.ITIMER_REAL, limit)
                    try:
                        f(t + end)
                    except Slow:
                        return t + end
                    finally:
                        signal.setitimer(signal.ITIMER_REAL, 0)
        return None
    finally:
        signal.signal(signal.SIGALRM, old)


@pytest.mark.parametrize("module", MODULES)
def test_every_pattern_answers_at_once(module: str) -> None:
    assert not (bad := {k: t[:80] for k, p in patterns(module).items() if (t := slow(p))}), bad


def test_the_check_itself_finds_one() -> None:
    assert slow(re.compile("(?:没有|没|有)+")) and slow(re.compile(r"(?:\d+|个)+")) and not slow(re.compile("(?:没有|是)+")) and not slow(re.compile("(?:没有|没|有)++"))
