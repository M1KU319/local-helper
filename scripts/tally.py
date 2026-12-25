"""评测共用的几样：量哪个模型、小样怎么抽、一题的结果怎么记、差多少才算有差别。

  model()                     环境变量 LOCAL_HELPER_VISION_URL、_MODEL、_KEY 写的那个模型。哪个脚本里都不写型号
  take(哪一组, 题, 哪一种)     这一组量哪几题。QUICK 是 None：全部；是 {组：几题}：固定的小样，每一种轮着取一样多，取哪几题看题目自己的摘要，不看谁答对过；
                              添了别的题，取中的大多还是那几题。没写在 QUICK 里的组不量（on 说量不量）
  item(哪一组, 哪一题)         量一题：
      with tally.item("推断的跟进", text) as it:
          …问…
          it.right, it.harm, it.got = 对不对, "有害的错：错成了什么", "答了什么"
    harm 只写真会害到他的那一种（照做了他不许的、漏出去的、没办成说办成了的），别的错只是 right=False。
    回答不能用（断在半截、不照格式、内容对不上）：这一题算没答成，接着下一题；程序自己接住了的，写 it.failed。两种读法都通、不计对错的，it.counts = False。
    连不上的，先发一个极小的请求分是这一题的事还是服务断了：
    服务断了就抛出去，整个脚本停下，不能算成模型答错。
  likely(对几题, 几题)         只量了这么几题，真实的对的比例多半在哪儿
  apart(对几题, 几题, 对几题, 几题)   两组不一样的题：其实一样好，碰巧差成这样或者差更多，有多大可能。小于 CHANCE 才说有差别

models_eval.py 跑这些脚本时设 TALLY=文件：一题一行写进去。没设就只管量，不写。
"""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from math import comb, sqrt
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from local_helper.config import Settings  # noqa: E402
from local_helper.vision import BadAnswer, ModelUnavailable, Vision, make_vision  # noqa: E402


if parent := os.environ.pop("TALLY_PARENT", None):              # models_eval.py 那头开着的一根管子：它没了（到点被杀），这里也停，不占着测试库把后面的挡住
    signal.signal(signal.SIGINT, signal.default_int_handler)   # 用 & 放到后台起的，这个信号从一开始就是不理的
    threading.Thread(target=lambda: (os.read(int(parent), 1), os.kill(os.getpid(), signal.SIGINT)), daemon=True).start()


def model() -> Vision:
    v = make_vision(Settings.from_env())
    if not v or not v.model:
        sys.exit("没说量哪个模型：设 LOCAL_HELPER_VISION_URL 和 LOCAL_HELPER_VISION_MODEL")
    return v


def digest(x: object) -> str:
    return hashlib.sha256(json.dumps(x, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


CHANCE = 0.05


def likely(right: int, n: int) -> str:
    """95%，Wilson。"""
    p, z = right / n, 1.96
    all_, mid, half = 1 + z * z / n, p + z * z / 2 / n, z * sqrt(p * (1 - p) / n + z * z / 4 / n / n)
    return f"{max(0.0, (mid - half) / all_):.0%} 到 {min(1.0, (mid + half) / all_):.0%}"


def apart(a: int, n: int, b: int, m: int) -> float:
    """Fisher 精确检验，两边。"""
    ways = [comb(n, x) * comb(m, a + b - x) for x in range(min(n, a + b) + 1)]
    return sum(w for w in ways if w <= ways[a]) / comb(n + m, a + b)


QUICK: dict[str, int] | None = None


def on(part: str) -> bool:
    return QUICK is None or part in QUICK


def take(part: str, cases: list, kind: Callable[[Any], object] = lambda c: None) -> list:
    if QUICK is None:
        return cases
    n, by = QUICK[part], {}
    for i in sorted(range(len(cases)), key=lambda i: digest(cases[i])):
        by.setdefault(kind(cases[i]), []).append(i)
    turns = sorted((k, str(x), i) for x, xs in by.items() for k, i in enumerate(xs))
    return [cases[i] for i in sorted(i for *_, i in turns[:n])]


FAILED: list[str] = []
atexit.register(lambda: FAILED and print(f"\n没答成的 {len(FAILED)} 题：上面各组的分母里还有它们，没列成错不等于答对了"))


class Item:
    right, harm, got, failed, counts = False, "", "", "", True


@contextmanager
def item(part: str, what: str) -> Iterator[Item]:
    it, t0 = Item(), time.monotonic()
    try:
        yield it
    except (BadAnswer, ModelUnavailable) as e:
        if isinstance(e, ModelUnavailable):
            model().ping()                                     # 这个也不通：抛出去
        it.failed = e.shown()
    if it.failed:
        FAILED.append(what)
        print(f"  ✗ 没答成：{part}｜" + " ".join(f"{what[:80]}｜{it.failed[:200]}".split()), flush=True)
    if it.counts:
        write(part, what, it.right and not it.failed, "" if it.failed else it.harm, it.failed or it.got, time.monotonic() - t0, failed=bool(it.failed))


def write(part: str, what: str, right: bool, harm: str = "", got: str = "", secs: float = 0.0, *, failed: bool = False) -> None:
    """不是一题问一次的（一次问一批）直接记这一行。"""
    if at := os.environ.get("TALLY"):
        with open(at, "a", encoding="utf-8") as f:
            f.write(json.dumps({"part": part, "what": what, "right": right, "harm": harm, "failed": failed, "secs": round(secs, 2), "got": got}, ensure_ascii=False) + "\n")
