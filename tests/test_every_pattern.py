"""local_helper、collectors、errand 里每一个式子（re）对着一长串它认得的词、末尾一个它不认的字，都要马上有回话。Python 匹配式子时不放手，算不完的那一个让整个程序都不回话。

  slow      短的一串：一段话有许多种切法、每一种都去试的式子，几十个字就算不完
  drags     两万字的一串（一条消息最长这么多，网页、信更长）：从每一个位置起都要一直看到头的式子，字数翻一倍、时间翻四倍
不管现在用的是 search、match 还是 fullmatch，都试。两样只试短的一串：换代号的式子有五百多个，多半只在认好的一个位置上用，长的拿整段换一遍来量；
errand/ 的关卡每一步单独起一个进程，慢了只慢那一步，到点停掉、不放行。他说的话除外：他贴进来的一大段没认完，那一句就没了。读他的话的几份（HEARS）另拿两万字没空格的中文量。"""

from __future__ import annotations

import ast
import importlib
import os
import re
import signal
import sys
import time
from pathlib import Path

import pytest

from local_helper.pseudonym import Codebook, Dictionary, Pseudonymizer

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


def loops(tree, ahead: str = "", kept: bool = False):
    """每一处重复：前面要先有的字、重复的那一段认得的几种写法。kept：占有的（*+、(?>…)）也算，它不回头，可每个位置都能重新开始。"""
    for op, arg in tree:
        if op is C.BRANCH:
            for t in arg[1]:
                yield from loops(t, ahead, kept)
            got = words(arg[1][0])[0]
        elif op is C.SUBPATTERN:
            yield from loops(arg[3], ahead, kept)
            got = words(arg[3])[0]
        elif op is C.ATOMIC_GROUP and kept:
            yield from loops(arg, ahead, kept)
            got = words(arg)[0]
        elif op in (C.MAX_REPEAT, C.MIN_REPEAT) or op is C.POSSESSIVE_REPEAT and kept:
            yield from loops(arg[2], ahead, kept)
            got = words(arg[2])[0] * max(arg[0], 1)
            if arg[1] > (60 if kept else 8):
                yield ahead, [w for w in words(arg[2]) if w]
        elif op in (C.ASSERT, C.ASSERT_NOT):
            yield from loops(arg[1], ahead, kept)
            got = ""
        else:
            got = words([(op, arg)])[0]
        ahead += got


class Slow(BaseException):
    pass


def over(p: re.Pattern, texts, limit: float) -> str | None:
    """让它超过 limit 秒的一段字：连着三次都超才算。按这个进程用掉的处理器时间算；机器忙的时候分到慢的核上，一次两次会超。"""
    def ring(*_):
        raise Slow

    def rings(f, t: str) -> bool:
        try:
            signal.setitimer(signal.ITIMER_VIRTUAL, limit)
            try:
                f(t.encode() if isinstance(p.pattern, bytes) else t)
            finally:
                signal.setitimer(signal.ITIMER_VIRTUAL, 0)          # 信号送得晚的时候，在这一句里才响
        except Slow:
            signal.setitimer(signal.ITIMER_VIRTUAL, 0)
            return True
        return False
    old = signal.signal(signal.SIGVTALRM, ring)
    try:
        return next((t for t in texts for f in (p.search, p.match, p.fullmatch) if all(rings(f, t) for _ in range(3))), None)
    finally:
        signal.signal(signal.SIGVTALRM, old)


def parsed(p: re.Pattern):
    return P.parse(p.pattern, p.flags & ~re.UNICODE)


def slow(p: re.Pattern) -> str | None:
    tree = parsed(p)
    texts = {a + w * (400 if len(w) == 1 else 40) for a, ws in [*loops(tree), ("", words(tree))] for w in ws}
    texts |= {a + (x + y) * 25 for a, ws in loops(tree) for x, y in zip(ws, ws[1:] + ws[:1])}
    return over(p, (t + end for t in texts for end in ENDS), 0.5)


def drags(p: re.Pattern) -> str | None:
    return over(p, dict.fromkeys(a + w * (20_000 // len(w)) + "鬱" for ahead, ws in loops(parsed(p), kept=True) for w in ws[:4] for a in (ahead, "")), 0.25)


@pytest.mark.parametrize("module", MODULES)
def test_every_pattern_answers_at_once(module: str) -> None:
    long = "." in module and module != "local_helper.pseudonym"
    assert not (bad := {k: repr(t[:40]) for k, p in patterns(module).items() if (t := slow(p) or long and drags(p))}), bad


HEARS = ("gate", "orders")
ANYWHERE = ("search", "finditer", "findall", "sub", "split")          # 从每一个位置都试一遍的


@pytest.mark.parametrize("module", HEARS)
def test_a_long_chinese_paste_is_read_at_once(module: str) -> None:
    """只拿来对整个一串的（fullmatch）不算。"""
    source = "".join(f.read_text(encoding="utf-8") for f in (ROOT / "errand").glob("*.py"))
    names = set(re.findall(rf"\b([A-Z_]+)\.(?:{'|'.join(ANYWHERE)})\(", source))
    lines = {f"第 {n.lineno} 行" for n in ast.walk(ast.parse((ROOT / f"errand/{module}.py").read_text(encoding="utf-8"))) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ANYWHERE}
    used = {k: p for k, p in patterns(module).items() if (k in names or k in lines) and isinstance(p.pattern, str)}
    assert used and not (bad := {k: t[:6] for k, p in used.items() if (t := over(p, ("中" * 20_000, "中a1" * 6_667, "a1" * 10_000), 0.25))}), bad


@pytest.mark.parametrize("bit", [" ", "\n", "-", "- ", "_", "=", "0", "12 ", "1.", "a", "A", "Aa", "The ", "一", "嗯", "也", "收货", "公司", "一村", "密码", "密码：", "password ", "- a: b\n", "| a | b |\n", "http://a", "<人物1>"])
def test_a_long_run_of_the_same_is_replaced_in_seconds(bit: str) -> None:
    t = bit * (10_000 // len(bit))
    began = time.process_time()
    Pseudonymizer(Codebook(), Dictionary(), 1).apply(t)
    assert time.process_time() - began < 6


def test_the_check_itself_finds_one() -> None:
    assert slow(re.compile("(?:没有|没|有)+")) and slow(re.compile(r"(?:\d+|个)+")) and slow(re.compile(rb"(?:a|aa)+"))
    assert not slow(re.compile("(?:没有|是)+")) and not slow(re.compile("(?:没有|没|有)++"))
    assert drags(re.compile(r"\s*，")) and drags(re.compile(r"\s*+，")) and drags(re.compile(r"\d+点")) and drags(re.compile(r"(?>\s*)，"))
    assert not drags(re.compile(r"(?<!\s)\s*+，")) and not drags(re.compile(r"\d{1,12}点")) and not drags(re.compile(r"\s+"))


def test_execution_boundaries():
    """The project-wide offline pattern audit also checks the zero-regex decision boundary."""
    from scripts.check_boundaries import inspect
    errors, _, _, _ = inspect(ROOT)
    assert not errors, "\n" + "\n".join(map(str, errors))
