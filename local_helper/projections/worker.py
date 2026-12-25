"""后台活：写看图描述、每小时总结、每天总结，扫名字；让对话用的那个型号一直加载着。
常驻时单开一个线程（projections.watch），不挡别的投影器；挂在投影器 screen_descriptions 上。
只在配了 LOCAL_HELPER_VISION_URL 时才有这个线程。哪件活用哪个型号现读（models.Choice），换了下一件就用新的。

每次 step() 最多做一件事（一个请求），返回过几秒再来：
  0. 先看 /v1/status。正在加载、换型号：等下一轮再看。
  1. 对话的型号（_keep）：没加载就发一个极小的请求（ping）让它加载；加载着的一开始和以后每隔 50 分钟发一个，它就不会因为空闲被卸载：
     秘书要随时能答（冷加载约 112 秒）。加载着别的型号：没人用了就换回来，办事（./do）也用它的等 QUIET 秒，别的等 BACK 秒。
  2. 他在等回答（waited）：对话里有一轮还没有结果、./do 正在办事。一件都不开始，一轮的两次请求中间也不插进去，GIVE 秒后再看。
  3. 挑活：能描述的段先做（describe.todo）；都做完了，做到期的小时总结，再做到期的天总结（summary.due）；再没有，扫名字
     （name_scan.todo，一次一段）。没活：30 秒后再看（MP4 到了、整点过了，活就来了）。
     几件活用的型号不一样：加载着哪个，先把它的活都做完，不来回换；要换型号的，等别人都不用了（Asker.may）。
  4. 发请求，后台别的请求在跑也照发：一次只跑一个，排队、加载都归服务管，一直等到答完。
     扫名字例外：/v1/status 说有请求在跑、在排队就不发，5 秒后再看，不挤掉问答和判断名字。
  一件没问成（_ask），错只算在这一件上，记下错、往下走，别的接着做：
     · 回答不能用（断在半截）：当场再问，一共最多问 3 次；3 次都不行才记。
     · 模型不收这一个请求（太长、格式不对，vision.Rejected）、连不上、服务报错（5xx）：先发那个极小的请求（ping）。
       它也不成，是模型断了，或者换了参数什么都不收：不算在哪一件上，照框架的做法，记进 state.error，隔 5 秒、10 秒……最多 5 分钟再试。
       它成了，模型好着：不收这一个请求的，再问也一样，马上记；别的算这一件没问成一次，当场再问，一共 3 次。
     · 截图坏了（video.Unreadable：单独解一遍，说文件不对；或者里面没有这一帧）：再取也一样，马上记。
  准备材料时出的别的错（没有 ffmpeg、它被杀掉、出了错而文件是好的、过了时限、文件读不到、数据库断了）不算在这一段上，照框架的做法往上抛；这一段照样等着，
  先做别的，别的都做完了再做它（later）：不知道是这台 Mac 的毛病，还是这一段总是这样，两样都不挡着别的。
  记下错的，`local-helper retry 名字` 重做一遍（retry）。
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, TypeVar

from psycopg import Connection
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .. import video
from ..models import HOME, Status
from ..vision import QUIET, Asker, BadAnswer, Later, ModelUnavailable, Rejected
from . import Ctx, Projector, describe, errand, error_text, load_state, save_state, name_scan, screen, summary, touch

log = logging.getLogger("local_helper.worker")

POLL = 30.0   # 没活可干时，隔多久再看一次
GIVE = 2.0    # 他在等回答：隔多久再看
WAITING = timedelta(minutes=10)      # 一轮这么久还没有结果：不再让着它
DOING = timedelta(minutes=2)         # ./do 这么久没往总账里记一步：多半停下来问他了，不再让着它
BUSY = 5.0    # 只剩扫名字、模型正忙着：隔多久再看
KEEP_ALIVE = timedelta(minutes=50)   # 隔多久发一个保持加载的极小请求（Basalt 空闲多久卸载还不知道）
BACK = 120.0  # 加载着只有后台用的型号，服务闲了多久换回对话的
TRIES = 3     # 一件没问成，一共最多问几次

T = TypeVar("T")


def _local(t: datetime) -> datetime:
    return t.astimezone()


class Worker:
    """状态（存在 projections.state，/v1/status 里能看到）：note 现在在干什么、等什么，note_at 什么时候写的。"""

    def __init__(self, pool: ConnectionPool, ctx: Ctx, projector: Projector,
                 clock: Callable[[], datetime] | None = None):
        from .registry import REGISTRY

        assert ctx.vision is not None
        self.pool, self.ctx, self.p, self.vision = pool, ctx, projector, ctx.vision
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        enabled = {p.name for p in REGISTRY if p.enabled(ctx)}
        self.after_describe = [n for n in describe.INDEXERS if n in enabled]
        self.after_summary = [n for n in summary.INDEXERS if n in enabled]
        self.scan = name_scan.NameScanProjector.name in enabled
        self.note: str | None = None
        self.pinged: datetime | None = None   # 上一次发保持加载的请求
        self.later: set[tuple[str, str]] = set()   # 准备材料时出了错、不怪它的那几段（来源，ext_id）：先做别的

    def _note(self, note: str) -> None:
        if note != self.note:
            self.note = note
            with self.pool.connection() as conn:
                save_state(conn, self.p, {**load_state(conn, self.p.name), "note": note,
                                          "note_at": self.clock().isoformat()})

    def _keep(self, st: Status, now: datetime) -> bool:
        """对话的型号一直加载着：到时候发一个极小的请求；加载着别的，没人用了换回来。返回发了没有。"""
        chat = self.vision.on(HOME)
        if st.loaded and not chat.ready(st):
            due = self.vision.quiet(st) >= QUIET if self.vision.theirs(st) else not st.busy and st.now - st.last >= BACK
        else:
            due = not st.loaded or self.pinged is None or now - self.pinged >= KEEP_ALIVE
        if due:
            self._note("保持加载：发一个极小的请求")
            t0 = time.monotonic()
            chat.ping()
            log.info("保持加载 %s：极小的请求用了 %.1f 秒", chat.model, time.monotonic() - t0)
            self.pinged = now
        return due

    @staticmethod
    def waited(conn: Connection) -> bool:
        """他正在等：对话里有一轮还没有结果，或者 ./do 正在办事（一步一步都先记总账，最后一条不是办完）。照数据库的钟。"""
        return bool(conn.execute(
            "SELECT 1 FROM chat_turns t JOIN records r ON r.seq = t.record_seq WHERE (t.status IS NULL OR t.status = 'sent') AND r.t_received > now() - %s"
            " UNION ALL SELECT 1 FROM (SELECT kind, t_received FROM records WHERE source_id = %s AND t_event > now() - interval '1 day'"
            " ORDER BY t_received DESC, seq DESC LIMIT 1) e WHERE e.kind <> %s AND e.t_received > now() - %s LIMIT 1",
            (WAITING, errand.SOURCE, errand.RUN, DOING)).fetchone())

    def _work(self, st: Status, now: datetime) -> tuple[Asker, list] | None:
        """下一件活：（做它的，东西）。按描述、总结、扫名字的先后，加载着哪个型号先做它的。都还没轮到：（None，[]）；没有活：None。"""
        found = []
        with self.pool.connection() as conn:
            waiting = describe.todo(conn, now)
            for job, todo in (("describe", lambda: [s for s in waiting if (s["source_id"], s["ext_id"]) not in self.later]),
                              ("summary", lambda: next(filter(None, summary.due(conn, now)), [])),
                              ("scan", lambda: name_scan.todo(conn) if self.scan else [])):
                if what := todo():
                    found.append((self.vision.on(job, background=True), what))
                    if found[-1][0].ready(st):
                        return found[-1]
        if not found and waiting:
            self.later.clear()
            found = [(self.vision.on("describe", background=True), waiting)]
        return next((x for x in found if x[0].may(st)), (None, []) if found else None)

    def step(self) -> float:
        now, st = self.clock(), self.vision.status()
        if st.moving:
            self._note("等模型：正在加载")
            return POLL
        if self._keep(st, now):
            return 0
        with self.pool.connection() as conn:
            waited = self.waited(conn)
        if waited:
            self._note("他在等回答：先不做")
            return GIVE
        if (work := self._work(st, now)) is None:
            self._note("没有要做的")
            return POLL
        vision, what = work
        try:
            if vision is None:
                raise Later("没有轮到的")
            if vision.job == "describe":
                self._note(f"描述 {_local(what[0]['t_start']):%H:%M:%S} {what[0]['app']}")
                self._describe(what[0], vision)
            elif vision.job == "summary":
                self._note(f"总结 {what[0].label}")
                self._summarize(what[0], vision)
            elif st.busy:                       # 扫名字只在模型空着时做：别人的请求（问答、判断名字）先跑
                self._note("扫名字：等模型空下来")
                return BUSY
            else:
                self._note(f"扫名字：{len(what)} 行")
                self._scan(what, vision)
        except Later:                           # 看的时候轮到了，这一会儿又有人用了，也是
            self._note("要换型号的活：等对话空下来")
            return POLL
        return 0

    def _ask(self, call: Callable[[], T], what: str) -> T:
        """为一件事调一次模型（call），没问成的当场再问，一共最多 TRIES 次（见文件开头）。还不成：抛 BadAnswer，是这一件的错。
        抛 ModelUnavailable：极小的请求也不成，是模型的事，不算在这一件上。日志里不写模型答的字。"""
        for i in range(1, TRIES + 1):
            try:
                return call()
            except Later:
                raise
            except Rejected as e:
                e.asker.ping()
                raise
            except ModelUnavailable as e:
                e.asker.ping()
                failed: BadAnswer = Rejected(str(e), e.answer)
            except BadAnswer as e:
                failed = e
            log.warning("%s：第 %d 次没问成（%s）", what, i, type(failed).__name__)
        raise failed

    # ───────────── 描述一段 ─────────────

    def _describe(self, seg: dict, vision: Asker) -> bool:
        """描述一段，存下来（没做成也存，带着原因）。返回做成了没有。"""
        row = {**seg, "model": vision.model, "prompt": describe.PROMPT_VERSION, "width": describe.WIDTH,
               "image_seqs": [], "what": None, "details": None, "entities": None, "category": None, "error": None,
               "usage": None, "took_ms": 0}
        key = (seg["source_id"], seg["ext_id"])
        self.later.add(key)
        try:
            with self.pool.connection() as conn:
                job = describe.build(conn, self.ctx, seg, vision)
        except video.Unreadable as e:     # 截图坏了：记下来跳过。别的错（没有 ffmpeg、数据库断了）不怪这一段，往上抛
            log.warning("描述 %s：截图坏了", seg["ext_id"])
            self.later.discard(key)
            self._store_description(seg, {**row, "error": error_text(f"取不出图：{e}")})
            return False
        self.later.discard(key)
        row["image_seqs"] = job.image_seqs
        try:
            ans, usage, took = self._ask(lambda: vision.ask(job.content, describe.MAX_TOKENS, schema=describe.SCHEMA), f"描述 {seg['ext_id']}")
        except BadAnswer as e:     # 原因在 screen_descriptions.error 里，不带模型答的字（vision.ModelError）
            log.warning("描述 %s 失败：%s", seg["ext_id"], type(e).__name__)
            row["error"] = error_text(str(e))
        else:
            row.update(ans, usage=Jsonb(usage), took_ms=round(took * 1000))
            log.info("描述 %s %s–%s（%d 帧，%d 张图，%d 字）：%.1f 秒", seg["ext_id"],
                     f"{_local(seg['t_start']):%H:%M:%S}", f"{_local(seg['t_end']):%H:%M:%S}",
                     len(seg["frame_seqs"]), len(job.image_seqs), job.text_chars, took)
        return self._store_description(seg, row) and row["error"] is None

    def _store_description(self, seg: dict, row: dict) -> bool:
        """存下来，返回存了没有（这段在描述的时候变了：不存）。"""
        with self.pool.connection() as conn, conn.transaction():
            if not describe.store(conn, row):
                return False
            touch(conn, self.after_describe, seg["source_id"], screen.bucket_of(seg["t_start"]))
            conn.execute("NOTIFY local_helper_records")
        return True

    # ───────────── 总结一小时、一天 ─────────────

    def _summarize(self, period: summary.Hour | summary.Day, vision: Asker) -> bool:
        """总结一小时或一天，存下来（没做成也存，带着原因），日记跟着重写。返回做成了没有。"""
        with self.pool.connection() as conn:
            text, row = summary.request(conn, period, vision.model)
        prompt = summary.fitted(period, text, row["apps"], vision)
        try:
            ans, usage, took = self._ask(lambda: vision.ask([{"type": "text", "text": prompt}], summary.MAX_TOKENS,
                                                            schema=summary.SCHEMA[period.level]), f"总结 {period.label}")
        except BadAnswer as e:
            log.warning("总结 %s 失败：%s", period.label, type(e).__name__)
            row["error"] = error_text(str(e))
        else:
            row.update(ans, usage=usage, took_ms=round(took * 1000))
            log.info("总结 %s（提示 %s token）：%.1f 秒", period.label, (usage or {}).get("prompt_tokens"), took)
        with self.pool.connection() as conn:
            with conn.transaction():
                if not summary.store(conn, row):
                    log.info("总结 %s 时资料变了，不存，下一轮重做", period.label)
                    return False
                touch(conn, self.after_summary, row["source_id"], screen.bucket_of(row["t_start"]))
                conn.execute("NOTIFY local_helper_records")
            summary.write_diaries(conn, self.ctx.diary)
        return row["error"] is None

    # ───────────── 扫一段字里的名字 ─────────────

    def _scan(self, lines: list[dict], vision: Asker) -> None:
        """一次请求：这几行里的名字（name_scan.py），记下来；没问成（_ask），记下原因。日志里不写字和名字。"""
        from ..gateway import SCAN_SCHEMA

        def once() -> tuple[list[list[dict]], dict | None, float]:
            ans, usage, took = vision.ask([{"type": "text", "text": name_scan.prompt(lines)}], name_scan.MAX_TOKENS, schema=SCAN_SCHEMA)
            return name_scan.found(lines, ans), usage, took

        try:
            names, usage, took = self._ask(once, f"扫名字 {len(lines)} 行")
        except BadAnswer as e:     # 只记类型：原话里有这一批每一行的字，记在哪一行上，别的行删了都还留着
            log.warning("扫名字 %d 行失败：%s", len(lines), type(e).__name__)
            with self.pool.connection() as conn:
                name_scan.store(conn, lines, None, vision.model, type(e).__name__)
            return
        with self.pool.connection() as conn:
            name_scan.store(conn, lines, names, vision.model)
        log.info("扫名字 %d 行（%d 字，提示 %s token）：%.1f 秒", len(lines), sum(len(x["line"]) for x in lines),
                 (usage or {}).get("prompt_tokens"), took)

    # ───────────── 重做记下错的（local-helper retry） ─────────────

    def retry(self, name: str) -> dict:
        """把没做成的重做一遍，每条照样最多问 3 次。返回 {重做几条、做成几条、还是不行几条}，看图描述另有删掉几行过时的错。
          · screen_descriptions：projection_errors 里它的每一行（见 describe.to_retry）。做成了删掉这行错，没成留着。
          · screen_summaries：表里没写成的总结（error 列），先小时、后天。
        做成以后的事和平时一样：检索、向量把那 10 分钟重算；一段的描述做成了，投影器 screen_summaries 发现那一小时、
        那一天的资料变了，删掉这两条总结，后台活重做（一小时的总结重做成了，那一天的也一样）。"""
        out: dict = {"retried": 0, "done": 0}
        if name == self.p.name:
            with self.pool.connection() as conn:
                segs, out["stale"] = describe.to_retry(conn, name)
            out["retried"] = len(segs)
            out["done"] = sum(self._describe(s, self.vision.on("describe")) for s in segs)
        else:
            for level in ("hour", "day"):    # 天的资料里有小时的总结：小时重做完再取要重做的天
                with self.pool.connection() as conn:
                    periods = summary.to_retry(conn, level)
                out["retried"] += len(periods)
                out["done"] += sum(self._summarize(period, self.vision.on("summary")) for period in periods)
        return {**out, "failed": out["retried"] - out["done"]}
