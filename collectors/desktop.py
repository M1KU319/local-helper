"""桌面活动：哪个应用在前台、从几点到几点，以及哪一段不知道。只在写明 --opt-in 时采集，用法见 docs/desktop.md。

  读什么    每 2 秒问一次系统：锁没锁、多久没有输入、前台应用的标识（collectors/foreground.py）。不读窗口标题、网址、按键、剪贴板、屏幕，不记路径
  权限      用的系统接口按文档不要另外授权。总账要先准了这个来源的 collect 和 retain：先问，准了才看第一眼。一次准许最多管 1 分钟，
            到期前再问；问不到就不看，等问到了再接着，中间记成缺口。明说不准就退出
  回填      没有。没在跑的时候发生的事补不回来，记成缺口
  身份      每一段一个新的 UUID，写下就不再改。来源是 mac:activity 或 windows:activity，哪一台设备看令牌。发件箱只归头一次问到准许的
            那个令牌和来源，换了就不开始：重新登记是另一台设备，不能替原来那台送
  时间      UTC 毫秒，整数。换应用的时刻按看见的那一刻算，最多晚一次采样
  长短      同一个应用一直在前台，满 5 分钟后第一次看到时记下一条，从那一刻接着开下一条，首尾相接。缺口不切
  送        环境变量 LOCAL_HELPER_URL、LOCAL_HELPER_TOKEN。先写进发件箱，问到准许才送，服务器逐条有了着落才删。不用书签

前台是它，不说明是谁在操作：actor 永远是 unknown。"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import logging
import os
import re
import signal
import sqlite3
import stat
import sys
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from pathlib import Path

import httpx

from collectors.foreground import APP, GAP, Clock, Probe, Unavailable, here
from local_helper.capture import app_name
from local_helper.client import Client, UploadError, receipt_counts, temporary
from local_helper.errors import where

log = logging.getLogger("collectors.desktop")
EVERY_S = 2             # 多久看一次
LIMIT_MS = 10_000       # 两次之间超过这么久：中间没在看（睡眠、进程被挂起），不当成连着的
DRIFT_MS = 2_000        # 墙上时钟和单调时钟走得差这么多：时钟被改过。隔得久的另加千分之一，晶振本来就有误差
SPAN_MS = 300_000       # 应用的一段开满这么久，就在这一次看到时结束，再开一段。总账删一段时间，碰到的整条都删：一条越短，连累的越少
SAVE_MS = 30_000        # 没有变化时，多久存一次“看到几点”。突然断电最多少算这么久，少的那一段在 restart 缺口里
GRANT_MS = 60_000       # 一次准许最多管这么久，从问的那一刻算。断了线，最多再看这么久
ASK_MS = 50_000         # 多久问一次，准了就送。比上面短：留 10 秒等回答，连得上的时候不断
PAGE = 500


class Stopped(Exception):
    """要人来处理，不再采集。原因是我们自己写的话，不带内容。"""


# ───────────── 发件箱 ─────────────

class Spool:
    """本人指定的目录里的一个 SQLite 文件：待处理的记录，和正开着的那一段。一个目录同一时间只归一个采集器，锁跟着进程走。"""

    def __init__(self, folder: str) -> None:
        path = Path(folder)
        if not path.is_absolute():
            raise Stopped("--spool 要写绝对路径")
        try:
            path.mkdir(mode=0o700, exist_ok=True)
            found = path.lstat()
            if not stat.S_ISDIR(found.st_mode):
                raise Stopped("--spool 不能是链接，要是目录本身")
            if os.name == "posix" and (found.st_uid != os.getuid() or found.st_mode & 0o077):
                raise Stopped("--spool 的目录别人也能看。换一个只给它用的，或先 chmod 700")
            file = path / "spool.sqlite3"
            os.close(os.open(file, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600))
        except OSError as e:
            raise Stopped(f"--spool 的目录用不了：{type(e).__name__}") from None
        self.db = sqlite3.connect(file, timeout=1, isolation_level=None)
        try:
            for pragma in ("locking_mode=EXCLUSIVE", "journal_mode=TRUNCATE", "secure_delete=ON", "synchronous=FULL", "fullfsync=ON"):
                self.db.execute(f"PRAGMA {pragma}").fetchall()
            self.db.execute("BEGIN EXCLUSIVE")
            with self.db:
                self.db.execute("CREATE TABLE IF NOT EXISTS pending (n INTEGER PRIMARY KEY AUTOINCREMENT, record TEXT NOT NULL, aside INTEGER NOT NULL DEFAULT 0)")
                self.db.execute("CREATE TABLE IF NOT EXISTS state (one INTEGER PRIMARY KEY CHECK (one = 1), value TEXT NOT NULL)")
                self.db.execute("CREATE TABLE IF NOT EXISTS bound (one INTEGER PRIMARY KEY CHECK (one = 1), mark TEXT NOT NULL)")
        except sqlite3.Error as e:
            self.db.close()
            busy = getattr(e, "sqlite_errorcode", 0) & 0xFF == sqlite3.SQLITE_BUSY
            raise Stopped("另一个采集器正用着这个 --spool" if busy else f"发件箱读不了，没有动它：{type(e).__name__}") from None

    def claim(self, mark: str) -> None:
        """问、看、送以前先过这一关：发件箱归别的登记，或者里面有东西却不知道归谁，就停，里面的一样不动。空的谁都能用，这时还不归它。"""
        owner = self.db.execute("SELECT mark FROM bound").fetchone()
        if owner is None:
            if self.left() or self.db.execute("SELECT 1 FROM state").fetchone():
                raise Stopped("这个 --spool 里有东西，却没写归哪次登记，换哪个令牌都不能接着用，里面的没有动。换一个新目录，旧的留着（docs/desktop.md）")
        elif owner != (mark,):
            raise Stopped("这个 --spool 不是用这个令牌、为这个来源建的，里面的没有动。用回原来的令牌，或换一个新目录，旧的留着（docs/desktop.md）")
        self.db.execute("UPDATE pending SET aside = 0 WHERE aside")                 # 服务器不收的，每次启动再试一遍

    def bind(self, mark: str) -> None:
        """服务器准了，从此只归它。已经有主的不改。"""
        self.db.execute("INSERT OR IGNORE INTO bound VALUES (1, ?)", (mark,))

    def state(self) -> dict:
        row = self.db.execute("SELECT value FROM state").fetchone()
        return json.loads(row[0]) if row else {"last": None, "tz": None, "open": None}

    def commit(self, records: list[dict], state: dict) -> None:
        """完成的几段和新的状态一起生效，或者都没有。"""
        self.db.execute("BEGIN")
        with self.db:
            self.db.executemany("INSERT INTO pending (record) VALUES (?)", [(json.dumps(r, ensure_ascii=False),) for r in records])
            self.db.execute("INSERT OR REPLACE INTO state VALUES (1, ?)", (json.dumps(state, ensure_ascii=False),))

    def waiting(self) -> list[tuple[int, dict]]:
        return [(n, json.loads(r)) for n, r in self.db.execute("SELECT n, record FROM pending WHERE NOT aside ORDER BY n LIMIT ?", (PAGE,))]

    def left(self) -> int:
        return self.db.execute("SELECT count(*) FROM pending").fetchone()[0]

    def delete(self, numbers: list[int]) -> None:
        self._each("DELETE FROM pending WHERE n = ?", numbers)

    def set_aside(self, numbers: list[int]) -> None:
        self._each("UPDATE pending SET aside = 1 WHERE n = ?", numbers)

    def _each(self, sql: str, numbers: list[int]) -> None:
        self.db.execute("BEGIN")
        with self.db:
            self.db.executemany(sql, [(n,) for n in numbers])

    def close(self) -> None:
        self.db.close()


# ───────────── 一次次采样连成段 ─────────────

class Recorder:
    """状态：last 最后看到几点，tz 那时的时区，open 正开着的一段。先存进发件箱，再改内存里的：存不下就停，不会接着往后记。"""

    def __init__(self, probe: Probe, clock: Clock, spool: Spool) -> None:
        self.probe, self.clock, self.spool = probe, clock, spool
        self.state = spool.state()
        self.wall = self.mono = self.saved = None       # 这个进程上一次看是什么时候
        self.paused = False
        self.trouble = ""

    def tick(self) -> None:
        began = self.clock.read()[1]
        what, value = self._look()
        wall, mono = self.clock.read()
        if mono - began > LIMIT_MS:                     # 问了太久，答案不知道是哪一刻的
            what, value = GAP, "unavailable"
        tz, last, open_ = self.clock.offset(), self.state["last"], self.state["open"]
        now, done = wall, []
        if why := self._broken(wall, mono):             # 和上一次接不上：开着的一段只算到上一次
            now = max(last, wall) if why == "offline" else wall
            done = [self._ended(last, wall), self._record(GAP, why, min(last, now), max(last, now), tz if now < last else self.state["tz"], wall)]
            open_ = None
        elif last is not None:
            now = max(last, wall)                       # 校时往回拨一点点，不让时间倒着走
            if open_ and ((open_["what"], open_["value"]) != (what, value) or what == APP and now - open_["from"] >= SPAN_MS):
                done, open_ = [self._ended(now, wall)], None
        changed = open_ is None
        state = {"last": now, "tz": tz, "open": open_ or {"what": what, "value": value, "from": now, "tz": tz}}
        if changed or self.saved is None or mono - self.saved >= SAVE_MS:
            self.spool.commit([r for r in done if r], state)
            self.saved = mono
        self.state, self.wall, self.mono, self.paused = state, wall, mono, False

    def pause(self) -> None:
        """准许断了，先不看：开着的一段算到最后看到的那一刻。再看的时候，中间不论多短都是 offline，不当成连着的。"""
        if self.mono is not None and not self.paused:
            self.close()
            self.paused = True

    def close(self) -> None:
        """不看了：开着的一段算到最后看到的那一刻。以后再开，中间是 restart。"""
        if self.state["open"]:
            state = {**self.state, "open": None}
            self.spool.commit([r for r in [self._ended(self.state["last"], self.clock.read()[0])] if r], state)
            self.state = state

    def _look(self) -> tuple[str, str]:
        try:
            what, value = self.probe.sample()
            if what == APP and not app_name(value):     # 和服务器同一条规则：它不收的不记成一段，也不改名、不截短
                raise Unavailable("应用的标识不是文件名或 bundle id")
            self.trouble = ""
            return what, value
        except Exception as e:                          # 系统答不出，也是一种观察到的情况，不能停
            said = str(e) if isinstance(e, Unavailable) else where(e)
            if said != self.trouble:
                log.warning("看不到前台：%s", said)
            self.trouble = said
            return GAP, "unavailable"

    def _broken(self, wall: int, mono: int) -> str | None:
        if self.state["last"] is None:                  # 头一次用，以前没有什么可接的
            return None
        if self.mono is None:
            return "restart" if wall >= self.state["last"] else "clock"
        passed = mono - self.mono
        if abs(wall - self.wall - passed) > DRIFT_MS + passed // 1000:
            return "clock"
        return "offline" if self.paused or passed > LIMIT_MS else None

    def _ended(self, end: int, wall: int) -> dict | None:
        o = self.state["open"]
        return self._record(o["what"], o["value"], o["from"], end, o["tz"], wall) if o else None

    def _record(self, what: str, value: str, start: int, end: int, tz: int | None, wall: int) -> dict | None:
        """没有长度的一段什么也没说，不记。t_captured_ms 写死在记录里：重送多少次都是同一条。"""
        if end <= start:
            return None
        return {"source": self.probe.source, "kind": "activity.interval" if what == APP else "activity.gap", "ext_id": str(uuid.uuid4()),
                "t_event_ms": start, "t_event_end_ms": end, "t_captured_ms": wall, **({} if tz is None else {"tz_offset_min": tz}),
                "payload": {"app": value, "actor": "unknown"} if what == APP else {"reason": value}}


# ───────────── 送 ─────────────

def connect(url: str, token: str, transport: httpx.BaseTransport | None = None) -> Client:
    """只连核对证书的 https，或者本机回环地址的 http。不跟着跳转，不走代理。出错的话里不写地址：里面可能有密码。"""
    try:
        at = httpx.URL(url)
        plain = at.scheme == "http" and ipaddress.ip_address(at.host).is_loopback
    except (httpx.InvalidURL, ValueError):
        raise Stopped("LOCAL_HELPER_URL 只能是 https://，或本机的 http://127.0.0.1:端口") from None
    if not (plain or at.scheme == "https" and at.host) or at.userinfo or at.query or at.fragment:
        raise Stopped("LOCAL_HELPER_URL 只能是 https://，或本机的 http://127.0.0.1:端口，不带用户名、? 和 #")
    if not re.fullmatch(r"[!-~]+", token):
        raise Stopped("LOCAL_HELPER_TOKEN 不像一个令牌")

    def no_redirect(r: httpx.Response) -> None:         # Client 只把 400 以上当成出错
        if not r.is_success and r.status_code < 400:
            raise UploadError(r.status_code, None)
    return Client(token=token, http=httpx.Client(base_url=url, timeout=30, trust_env=False, verify=True, follow_redirects=False,
                                                 event_hooks={"response": [no_redirect]}, transport=transport))


def mark(source: str, client: Client) -> str:
    """发件箱归谁的记号：真正送出去的那个令牌和来源，加上用途一起取指纹。令牌是随机的 256 位，推不回去；也不等于服务器存的令牌指纹。
    不含地址：同一个令牌换了地址，还是那次登记。"""
    return hashlib.sha256(f"local-helper desktop spool 1\0{source}\0{client.headers['Authorization']}".encode()).hexdigest()


def ask(client: Client, source: str) -> None:
    """正常返回 = 准许采集和保留。只认一种回答：{"sources": {这个来源: null}, "denied": []}，多一项少一项都不算。
    随便哪个会把请求原样送回来的服务，不能当成准许。"""
    answer = client.exchange([source])
    denied = answer.get("denied") if isinstance(answer, dict) else None
    if not isinstance(denied, list) or answer != {"sources": {source: None}, "denied": denied} or not all(_refusal(d, source) for d in denied):
        raise Stopped("看不懂服务器的回答，不当成准许")
    if denied:
        raise UploadError(403, {"error": "not_authorized", "denied": denied})


def _refusal(d: object, source: str) -> bool:
    return isinstance(d, dict) and set(d) == {"source", "activity", "party", "reason"} and d["source"] == source \
        and all(isinstance(v, str) and v for v in d.values())


def deliver(client: Client, records: list[dict]) -> None:
    """正常返回 = 这几条都有了着落。不说明还准不准：那只听 ask 的。"""
    if receipt_counts(client.upload(records), len(records)) is None:
        raise Stopped("服务器的回执对不上送去的条数")


def final(e: Exception) -> str | None:
    """为什么不能再采集、再送。None：等会儿再试就好。"""
    if temporary(e):
        return None
    if isinstance(e, Stopped):
        return str(e)
    if isinstance(e, UploadError):
        if e.status == 403 and isinstance(e.body, dict) and e.body.get("error") == "not_authorized":
            return "本人没有准许采集或保留这个来源（docs/authorization.md）"
        return {401: "令牌无效或已作废。重新登记以后要用新的 --spool，旧的留着（docs/desktop.md）",
                403: "令牌已作废、不能写，或者登记的平台不符"}.get(e.status, f"服务器回答 HTTP {e.status}")
    return f"看不懂服务器的回答：{type(e).__name__}"


class Courier:
    """在另一个线程里问和送，采样不等它，一次只做一件。发件箱只在主线程里动。先问；准了，才送攒着的。"""

    def __init__(self, source: str, client: Client, spool: Spool, pool: Executor) -> None:
        self.source, self.client, self.spool, self.pool = source, client, spool, pool
        self.mark = mark(source, client)
        spool.claim(self.mark)
        self.asked, self.due = 0, 0
        self.until: int | None = None                   # 准许到单调时钟的几点。None：没有准许
        self.more = False                               # 问过了，还有没送的
        self.trouble = ""
        self.rows: list[tuple[int, dict]] | None = None         # 正在送的。None：正在问
        self.work: Future | None = None

    def granted(self, mono: int) -> bool:
        return self.until is not None and mono < self.until

    def step(self, mono: int) -> None:
        if self.work and self.work.done():
            self.settle()
        if self.work:
            return
        if mono >= self.due:
            self.asked, self.due, self.rows = mono, mono + ASK_MS, None
            self.work = self.pool.submit(ask, self.client, self.source)
        elif self.more and self.granted(mono):
            if rows := self.spool.waiting():
                self.rows, self.work = rows, self.pool.submit(deliver, self.client, [r for _, r in rows])
            self.more = bool(rows)

    def settle(self) -> None:
        """等到这一次的结果。要人来处理的抛 Stopped。"""
        if self.work:
            work, self.work = self.work, None
            (self._answered if self.rows is None else self._delivered)(work.exception())

    def _answered(self, e: BaseException | None) -> None:
        if e is None:
            if self.until is None:
                self.spool.bind(self.mark)                              # 先存下归谁，再算准许：存不下就不看，也不送
                log.info("服务器准许采集")
                self.trouble = ""
            self.until, self.more = self.asked + GRANT_MS, True         # 从问的那一刻算：回答在路上耽搁多久，都不多给
            return
        self.until = None                               # 没问到，上一次的准许也不再算数
        self._later(e, "问不到准不准，先不采集，过会儿再问")

    def _delivered(self, e: BaseException | None) -> None:
        """有着落的删掉，别的留着。"""
        if e is None:
            self.spool.delete([n for n, _ in self.rows])
            self.trouble, self.more = "", len(self.rows) == PAGE
        elif bad := self._bad(e):
            log.error("有 %d 条服务器不收，留在发件箱里，下次启动再试", len(bad))
            self.spool.set_aside(bad)
        else:
            self.more = False
            self._later(e, "这次没有确认，过会儿再试")

    def _later(self, e: BaseException, said: str) -> None:
        if why := final(e):
            raise Stopped(why)
        if said != self.trouble:
            log.warning("%s：%s", said, type(e).__name__)
        self.trouble = said

    def _bad(self, e: BaseException) -> list[int]:
        """整批没收，服务器点了名的那几条。第 1 行是批次头。"""
        listed = e.body.get("bad") if isinstance(e, UploadError) and e.status == 422 and isinstance(e.body, dict) else None
        lines = [b.get("line") for b in listed if isinstance(b, dict)] if isinstance(listed, list) else []
        return [n for line, (n, _) in enumerate(self.rows, 2) if line in lines]


def run(probe: Probe, clock: Clock, spool: Spool, client: Client, pool: Executor, stopping: Callable[[], bool]) -> None:
    """一直跑到 stopping，或者要人来处理（Stopped）。连不上不退出，也不接着看：攒着的留在发件箱，等再问到准许。"""
    recorder, courier = Recorder(probe, clock, spool), Courier(probe.source, client, spool, pool)
    try:
        while not stopping():
            courier.step(clock.read()[1])
            if courier.granted(clock.read()[1]):
                recorder.tick()
            else:
                recorder.pause()
            clock.sleep(EVERY_S)
    finally:
        recorder.close()
        courier.settle()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m collectors.desktop", formatter_class=argparse.RawDescriptionHelpFormatter,
                                     description=__doc__, epilog="Ctrl-C 停。返回 0：正常停下；1：要人处理，原因在最后一行；2：参数不对，什么都没做。")
    parser.add_argument("--opt-in", action="store_true", required=True, help="我同意在这台设备上记录前台应用的标识和起止时间")
    parser.add_argument("--spool", metavar="目录", required=True, help="发件箱放在哪里：绝对路径，只给它用的私人目录（没有就建一个，权限 700）")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    url, token = (os.environ.get(k, "") for k in ("LOCAL_HELPER_URL", "LOCAL_HELPER_TOKEN"))
    if not url or not token:
        parser.error("要有环境变量 LOCAL_HELPER_URL 和 LOCAL_HELPER_TOKEN")
    asked = []                                          # 信号处理里只做这一件事：不在写发件箱的半路打断
    for s in (signal.SIGINT, signal.SIGTERM):
        signal.signal(s, lambda *_: asked.append(True))
    spool = None
    try:
        client = connect(url, token)
        if (probe := here()) is None:
            raise Stopped("只支持 macOS 和 Windows")
        spool = Spool(args.spool)
        with ThreadPoolExecutor(1) as pool:
            run(probe, Clock(), spool, client, pool, lambda: bool(asked))
        log.info("停了。发件箱有 %d 条待处理记录", spool.left())
        return 0
    except Stopped as e:
        log.error("不再采集：%s%s", e, f"。发件箱有 {spool.left()} 条待处理记录" if spool else "")
    except (OSError, AttributeError, sqlite3.Error) as e:       # 系统库里没有要用的函数、磁盘满了
        log.error("不再采集：%s", where(e))
    finally:
        if spool:
            spool.close()
    return 1


if __name__ == "__main__":
    sys.exit(main())
