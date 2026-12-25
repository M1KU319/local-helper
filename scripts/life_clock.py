"""拨过的钟：scripts/life_eval.py 让程序一天一天往前过，不用真的等。

一个小文件里三个数（拨到的那一刻、那时真的几点、走得多快），几处都照它算“现在”：
  · 这个进程和它起的 Python：install() 换掉 time.time 和 datetime.now；起子进程时带上 env() 里的几样，它们一起来就照着拨。
  · 数据库：schema life 里一个同名的 now()，连接的 search_path 把它排在系统的前面（dsn()），表的默认值、查询里的 now() 都是它。
  · Qwen Code（node）：--require 一个换掉 Date 的小文件。shell 里的 date：换成 DATE 那个小程序。
秘书干活的时候钟走得很慢（SLOW）：模型前面排多久的队，他那边都只过了一会儿；只有拨钟（set）才往前走。文件的修改时刻还是真的。
"""
from __future__ import annotations

import ctypes
import datetime
import gc
import os
import shutil
import sys
import time
from pathlib import Path

SLOW = 0.05                      # 排队 10 分钟，他那边过 30 秒
FILE = "LIFE_CLOCK"              # 环境变量：那个小文件在哪
real = time.time                 # 装上以前的，真的钟

SQL = """CREATE SCHEMA IF NOT EXISTS life;
CREATE TABLE IF NOT EXISTS life.clock (at float8, was float8, rate float8);
TRUNCATE life.clock;
INSERT INTO life.clock VALUES (0, 0, 1);
CREATE OR REPLACE FUNCTION life.now() RETURNS timestamptz LANGUAGE sql STABLE AS
 'SELECT pg_catalog.to_timestamp(at + (extract(epoch FROM pg_catalog.now()) - was) * rate) FROM life.clock'"""

JS = """const fs = require('fs'), D = Date, at = process.env.LIFE_CLOCK;
const now = () => { const [v, r, k] = fs.readFileSync(at, 'utf8').split(' ').map(Number); return Math.floor((v + (D.now() / 1000 - r) * k) * 1000); };
globalThis.Date = new Proxy(D, { construct: (t, a, n) => Reflect.construct(t, a.length ? a : [now()], n === globalThis.Date ? t : n), apply: () => new D(now()).toString(),
  get: (t, k) => k === 'now' ? now : Reflect.get(t, k) });
"""

DATE = """#!/bin/sh
exec /bin/date -r $(/usr/bin/awk -v r=$(/bin/date +%s) '{{ printf "%d", $1 + (r - $2) * $3 }}' {clock}) "$@"
"""


def _now(at: Path) -> float:
    v, r, k = map(float, at.read_text().split())
    return v + (real() - r) * k


def install(at: Path) -> None:
    """这个进程的钟照 at 走。datetime 是 C 写的，别处 from datetime import datetime 拿走的也是它：换的是它自己身上的 now。"""
    time.time = lambda: _now(at)
    inside = gc.get_referents(datetime.datetime.__dict__)[0]
    inside["now"] = classmethod(lambda cls, tz=None: cls.fromtimestamp(_now(at), tz))
    ctypes.pythonapi.PyType_Modified(ctypes.py_object(datetime.datetime))


def dsn(plain: str) -> str:
    """同一个库，now() 是拨过的那一个。"""
    return f"{plain}?options=-csearch_path%3Dpublic,life,pg_catalog,extensions"


class Clock:
    """拨钟的人：整个进程里只有一个，别的都只看。"""

    def __init__(self, folder: Path, conn) -> None:
        """conn：库上一条自动提交的连接（life.clock 已经建好）。"""
        self.at, self.conn, self.folder = folder / "clock", conn, folder
        shutil.copy(__file__, folder)                           # 办事的沙箱里读不到这边的代码
        (folder / "sitecustomize.py").write_text(f"import life_clock, os, pathlib\nlife_clock.install(pathlib.Path(os.environ['{FILE}']))\n")
        (folder / "clock.js").write_text(JS)

    def set(self, seconds: float, rate: float = SLOW) -> None:
        was = real()
        new = self.at.with_suffix(".new")
        new.write_text(f"{seconds!r} {was!r} {rate!r}")
        os.replace(new, self.at)
        self.conn.execute("UPDATE life.clock SET at = %s, was = %s, rate = %s", (seconds, was, rate))

    def pace(self, rate: float) -> None:
        """换一个快慢，从现在接着走：办一件事的时候照真的走（网页、关卡都在量过了几秒）。"""
        self.set(_now(self.at), rate)

    def env(self, had: dict[str, str]) -> dict[str, str]:
        """子进程多要的几个环境变量（had：它本来有的）：它起的 Python、node 都照这个钟。"""
        return {FILE: str(self.at), "PYTHONPATH": f"{self.folder}:{had.get('PYTHONPATH', '')}", "NODE_OPTIONS": f"--require {self.folder}/clock.js"}


if __name__ == "__main__":
    sys.exit(__doc__)
