"""关卡问本机模型：一问一个进程，脱开钩子去问。Qwen Code 的钩子最多活 60 秒，到点整组杀掉；模型前面有人在用时，一问可以排几分钟。

  answered(…)         同样的问题（问的是哪一样、提示词的版本、整段提示词都一样）有答案了就用它。没有的起一个进程去问，等它几秒；到点还没答：Waiting，
                      那一问接着排，下次来问的还是它。没问成的（断了、答得不对）抛出去，下次来重新问
  python asking.py    那个进程：从标准输入收问题，答案添一行进 judged.jsonl；没问成的也添一行，写着是哪一种（failed，vision.py 里类的名字）。它没有时限：能等多久由 vision.py 定
  hush()              还在问的都关掉：他又说了话，那几问是照他以前的话问的；这件事办完了

ask-<提示词的摘要>：那个进程拿着的锁，里面写着它的进程号。锁放开了又没有答案，就是它断了。
这次对话的文件（RUN）怎么读、怎么添也在这里：关卡和那个进程都用。"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import math
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from dotenv import dotenv_values

from local_helper.config import Settings
from local_helper.vision import BadAnswer, CutOff, ModelChoiceUnreadable, ModelError, ModelUnavailable, Rejected, Silent, TooLong, Vision, make_vision

RUN = Path(os.environ["ERRAND_RUN"])
FAILED = {c.__name__: c for c in (ModelUnavailable, Silent, ModelChoiceUnreadable, BadAnswer, CutOff, Rejected, TooLong)}      # 没问成的是哪一种，那个进程写下类的名字，这里照样抛


class Waiting(ModelUnavailable):
    """还没答，也没断：那一问在外面接着等。"""


def settings() -> dict:
    """项目的 .env，环境变量优先。"""
    return {**dotenv_values(Path(__file__).resolve().parent.parent / ".env"), **os.environ}


def vision() -> Vision:
    """本机模型：在用的那一个，和常驻服务一样（.env、local-helper model use）。"""
    return make_vision(Settings.from_env(settings()))


def rows(name: str) -> list[dict]:
    """一行一条。只按 \\n 分：splitlines 见了话里、网页上的 U+2028、U+0085 也切，一条就成了两截。最后没有换行的一截是写到一半断了的，不算。"""
    return [json.loads(x) for x in (RUN / name).read_bytes().split(b"\n")[:-1] if x] if (RUN / name).exists() else []


def add(name: str, row: dict) -> None:
    """添一行，一次写完。上次写到一半断了、剩下的半行先截掉；截和写在一把锁里：两个工具会一起收尾。"""
    line = (json.dumps(row, ensure_ascii=False) + "\n").encode()
    with (RUN / name).open("ab+", buffering=0) as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        if n := f.seek(0, os.SEEK_END):
            f.seek(n - 1)
            if f.read(1) != b"\n":
                f.seek(0)
                f.truncate(f.read().rfind(b"\n") + 1)
        if f.write(line) != len(line):                         # 磁盘满了，只写进去一截
            raise OSError(f"{name} 没写完")


def answered(what: str, version: str, text: str, most: int, sch: dict, seconds: float | None, think: str = "none") -> dict:
    """问本机模型一句，同样的不问第二遍。提示词、答案怎么查，各在各的文件里。seconds：在这里最多等几秒；None 是一直等（工具里，没有钩子的时限）。"""
    key = {"what": what, "version": version, "sha256": hashlib.sha256(text.encode()).hexdigest()}
    lock, end = RUN / f"ask-{hashlib.sha256(json.dumps(key).encode()).hexdigest()[:16]}", time.monotonic() + (math.inf if seconds is None else seconds)
    past = lambda: [r for r in rows("judged.jsonl") if key.items() <= r.items()]          # noqa: E731
    had = past()
    if got := next((r for r in had if "answer" in r), None):
        return got["answer"]
    with lock.open("a+") as f, contextlib.suppress(BlockingIOError):          # 拿不到锁：上次来问的那一问还在排，等它
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if len(past()) == len(had):                            # 正好这时候有了下文的，不再问一遍
            p = subprocess.Popen([sys.executable, __file__], pass_fds=[f.fileno()], start_new_session=True, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            f.truncate(0)
            f.write(str(p.pid))
            f.flush()
            p.stdin.write(json.dumps({"key": key, "text": text, "most": most, "schema": sch, "think": think}).encode())
            p.stdin.close()
    while asking(lock):
        if time.monotonic() > end:
            raise Waiting("本机模型前面还有别的在排")
        time.sleep(0.05)
    if not (new := past()[len(had):]):
        raise ModelUnavailable("这一问没问完就停了：他又说了话，或者问的那个进程断了")
    if "answer" not in new[0]:
        raise FAILED[new[0]["failed"]](new[0]["why"])
    return new[0]["answer"]


def by(what: str) -> str | None:
    """这一样最后是哪个型号答的；一次都没答上来的，写在用的那个（读不出来是 None）。"""
    return next((r["model"] for r in reversed(rows("judged.jsonl")) if r["what"] == what and "answer" in r), None) or vision().model


def asking(lock: Path) -> bool:
    """那个进程还在问。"""
    with lock.open() as f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def hush() -> None:
    """还在问的都关掉。拿着锁的就是那个进程，进程号不会是别人的。"""
    for lock in RUN.glob("ask-*"):
        if asking(lock) and (pid := lock.read_text()):
            with contextlib.suppress(ProcessLookupError):      # 正好问完了
                os.kill(int(pid), signal.SIGTERM)


if __name__ == "__main__":
    q, t = json.load(sys.stdin), time.monotonic()
    try:
        ans, usage, _ = vision().ask([{"type": "text", "text": q["text"]}], q["most"], schema=q["schema"], think=q["think"])
        got = {"model": usage["model"], "answer": ans}
    except ModelError as e:
        got = {"failed": type(e).__name__, "why": str(e)}
    add("judged.jsonl", q["key"] | {"secs": round(time.monotonic() - t, 2), **got})
