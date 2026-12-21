"""后台活：用 Windows 上的 Qwen 原版档写看图描述、每小时总结、每天总结，并让它一直加载着。
常驻时单开一个线程（projections.watch），不挡别的投影器；挂在投影器 screen_descriptions 上。
只在配了 LOCAL_HELPER_VISION_URL 时才有这个线程。

每次 step() 最多做一件事（保持加载、唤醒模型，或者发一个请求），返回过几秒再来：
  0. 保持加载：一开始和以后每隔 50 分钟发一个极小的请求（vision.ping）。代理空闲 60 分钟就卸载模型，
     秘书网关要它随时能答（冷启动 65 秒）。
  1. 挑活：能描述的段先做（describe.todo）；都做完了，做到期的小时总结，再做到期的天总结（summary.due）；再没有，扫名字
     （name_scan.todo，一次一段）。没活：30 秒后再看（MP4 到了、整点过了，活就来了）。
  2. 模型（这台模型优先给 local-helper 用，用户 2026-12-08 定的）：
     · 只看 /proxy/status（/metrics、/slots 会把空闲计时清零，模型就永远不卸载了，不调）。
     · 休眠，或加载着别的档：唤醒原版（/proxy/wake?tier=原版，加载着别的档时换过去）。
     · 正在换档：等下一轮再看。
     · 加载着原版：直接发请求，别人有请求在跑也照发（只有一个槽，请求自己排队）。请求里始终写明原版。
       扫名字例外：/proxy/status 说有请求在跑（in_flight）就不发，5 秒后再看，不挤掉问答和判断名字。
  3. 做完不卸载，代理空闲 1 小时自己卸载。做到一半被别人切走：下一轮再切回原版接着做。
  回答不能用（代理说结构化输出失败、不是 JSON、缺字段）：当场再问，一共最多问 3 次；3 次都不行才记下错、往下走。
  记下错的，`local-helper retry 名字` 重做一遍（retry）。
  出错（连不上、代理报错）照框架的做法：记进 state.error，隔 5 秒、10 秒……最多 5 分钟再试。
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, TypeVar

from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from ..vision import BadAnswer
from . import Ctx, Projector, describe, load_state, save_state, name_scan, screen, summary, touch

log = logging.getLogger("local_helper.worker")

POLL = 30.0   # 没活可干时，隔多久再看一次
BUSY = 5.0    # 只剩扫名字、模型正忙着：隔多久再看
KEEP_ALIVE = timedelta(minutes=50)   # 隔多久发一个保持加载的极小请求（代理空闲 60 分钟卸载）
TRIES = 3     # 回答不能用时，一共最多问几次

T = TypeVar("T")


def _local(t: datetime) -> datetime:
    return t.astimezone()


def _tries(call: Callable[[], T], what: str) -> T:
    """调一次模型（call）。回答不能用（BadAnswer）就当场再问，一共最多 TRIES 次，第 TRIES 次的 BadAnswer 照样抛出。
    连不上模型（ModelUnavailable）不在这里再问。日志里不写模型答的字。"""
    for i in range(1, TRIES):
        try:
            return call()
        except BadAnswer as e:
            log.warning("%s：第 %d 次的回答不能用（%s），再问", what, i, type(e).__name__)
    return call()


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
        # 写好一条总结：检索、向量收进去；投影器 screen_summaries 也看一遍那 10 分钟
        # （重做成一个没写成的小时，那一天已经有的总结资料就变了，要删掉重做）
        self.after_summary = [n for n in (*summary.INDEXERS, summary.ScreenSummariesProjector.name) if n in enabled]
        self.scan = name_scan.NameScanProjector.name in enabled
        self.note: str | None = None
        self.pinged: datetime | None = None   # 上一次发保持加载的请求

    def _note(self, note: str) -> None:
        if note != self.note:
            self.note = note
            with self.pool.connection() as conn:
                save_state(conn, self.p, {**load_state(conn, self.p.name), "note": note,
                                          "note_at": self.clock().isoformat()})

    def step(self) -> float:
        now = self.clock()
        if self.pinged is None or now - self.pinged >= KEEP_ALIVE:
            self._note("保持加载：发一个极小的请求")
            t0 = time.monotonic()
            self.vision.ping()
            log.info("保持加载：极小的请求用了 %.1f 秒", time.monotonic() - t0)
            self.pinged = now
            return 0
        with self.pool.connection() as conn:
            segs = describe.todo(conn, now)
            hours, days = ([], []) if segs else summary.due(conn, now)
            lines = name_scan.todo(conn) if self.scan and not (segs or hours or days) else []
        if not (segs or hours or days or lines):
            self._note("没有要做的")
            return POLL
        st = self.vision.status()
        orig = self.vision.tier(st)
        if st["switching_to"]:
            self._note(f"等模型：正在换到 {st['switching_to']}")
            return POLL
        if not (st["loaded"] and st["loaded_tier"] == orig):
            was = st["loaded_tier"] or "休眠"
            self._note(f"唤醒 {orig}（原来：{was}）")
            log.info("要做 %d 段描述、%d 个小时、%d 天、扫 %d 行名字：唤醒 %s（原来：%s）", len(segs), len(hours), len(days),
                     len(lines), orig, was)
            t0 = time.monotonic()
            self.vision.wake(orig)
            log.info("唤醒用了 %.1f 秒", time.monotonic() - t0)
            return 0
        if segs:
            self._note(f"描述 {_local(segs[0]['t_start']):%H:%M:%S} {segs[0]['app']}")
            self._describe(segs[0])
        elif hours or days:
            period = (hours or days)[0]
            self._note(f"总结 {period.label}")
            self._summarize(period)
        elif st.get("in_flight"):           # 扫名字只在模型空着时做：别人的请求（问答、判断名字）先跑
            self._note("扫名字：等模型空下来")
            return BUSY
        else:
            self._note(f"扫名字：{len(lines)} 行")
            self._scan(lines)
        return 0

    # ───────────── 描述一段 ─────────────

    def _describe(self, seg: dict) -> bool:
        """描述一段，存下来（没做成也存，带着原因）。返回做成了没有。"""
        row = {**seg, "model": self.vision.model, "prompt": describe.PROMPT_VERSION, "width": describe.WIDTH,
               "image_seqs": [], "what": None, "details": None, "entities": None, "category": None, "error": None,
               "usage": None, "took_ms": 0}
        try:
            with self.pool.connection() as conn:
                job = describe.build(conn, self.ctx, seg)
        except Exception as e:  # noqa: BLE001 —— 这一段取不出图之类：记下来跳过，和投影器对一条记录出错的做法一样
            log.exception("描述 %s 时准备材料出错", seg["ext_id"])
            self._store_description(seg, {**row, "error": f"{type(e).__name__}: {e}"[:2000]})
            return False
        row["image_seqs"] = job.image_seqs
        try:
            ans, usage, took = _tries(lambda: self.vision.describe(job.content), f"描述 {seg['ext_id']}")
        except BadAnswer as e:     # 日志里不写模型答的字（彻底删除管不到日志）：原因在 screen_descriptions.error 里
            log.warning("描述 %s 失败：%s", seg["ext_id"], type(e).__name__)
            row["error"] = str(e)[:2000]
        else:
            row.update(ans, usage=Jsonb(usage), took_ms=round(took * 1000))
            log.info("描述 %s %s–%s %s（%d 帧，%d 张图，%d 字）：%.1f 秒", seg["ext_id"],
                     f"{_local(seg['t_start']):%H:%M:%S}", f"{_local(seg['t_end']):%H:%M:%S}", seg["app"],
                     len(seg["frame_seqs"]), len(job.image_seqs), job.text_chars, took)
        return self._store_description(seg, row) and row["error"] is None

    def _store_description(self, seg: dict, row: dict) -> bool:
        """存下来，返回存了没有（这段在描述的时候变了：不存）。"""
        with self.pool.connection() as conn, conn.transaction():
            if not describe.store(conn, row):
                return False
            if row["error"]:
                conn.execute("INSERT INTO projection_errors (name, record_seq, error) VALUES (%s, %s, %s)"
                             " ON CONFLICT (name, record_seq) DO UPDATE SET error = EXCLUDED.error, at = now()",
                             (self.p.name, seg["frame_seqs"][0], row["error"]))
            else:
                conn.execute("DELETE FROM projection_errors WHERE name = %s AND record_seq = %s",
                             (self.p.name, seg["frame_seqs"][0]))
            touch(conn, self.after_describe, seg["source_id"], screen.bucket_of(seg["t_start"]))
            conn.execute("NOTIFY local_helper_records")
        return True

    # ───────────── 总结一小时、一天 ─────────────

    def _summarize(self, period: summary.Hour | summary.Day) -> bool:
        """总结一小时或一天，存下来（没做成也存，带着原因），日记跟着重写。返回做成了没有。"""
        with self.pool.connection() as conn:
            prompt, row = summary.request(conn, period, self.vision.model)

        def once() -> tuple[dict, dict | None, float]:
            ans, usage, took = self.vision.ask([{"type": "text", "text": prompt}], summary.MAX_TOKENS)
            return summary.check(period.level, ans), usage, took

        try:
            ans, usage, took = _tries(once, f"总结 {period.label}")
        except BadAnswer as e:
            log.warning("总结 %s 失败：%s", period.label, type(e).__name__)
            row["error"] = str(e)[:2000]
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
            summary.write_diary(conn, self.ctx.diary, row["day"])
        return row["error"] is None

    # ───────────── 扫一段字里的名字 ─────────────

    def _scan(self, lines: list[dict]) -> None:
        """一次请求：这几行里的名字（name_scan.py），记下来；回答 3 次都不能用，记下原因。日志里不写字和名字。"""
        def once() -> tuple[list[list[dict]], dict | None, float]:
            ans, usage, took = self.vision.ask([{"type": "text", "text": name_scan.prompt(lines)}], name_scan.MAX_TOKENS)
            return name_scan.found(lines, ans), usage, took

        try:
            names, usage, took = _tries(once, f"扫名字 {len(lines)} 行")
        except BadAnswer as e:
            log.warning("扫名字 %d 行失败：%s", len(lines), type(e).__name__)
            with self.pool.connection() as conn:
                name_scan.store(conn, lines, None, self.vision.model, str(e)[:2000])
            return
        with self.pool.connection() as conn:
            name_scan.store(conn, lines, names, self.vision.model)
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
            if segs:
                self._wake()
            out["retried"] = len(segs)
            out["done"] = sum(self._describe(s) for s in segs)
        else:
            for level in ("hour", "day"):    # 天的资料里有小时的总结：小时重做完再取要重做的天
                with self.pool.connection() as conn:
                    periods = summary.to_retry(conn, level)
                if periods and not out["retried"]:
                    self._wake()
                out["retried"] += len(periods)
                out["done"] += sum(self._summarize(period) for period in periods)
        return {**out, "failed": out["retried"] - out["done"]}

    def _wake(self) -> None:
        """休眠、加载着别的档：唤醒原版，加载完才返回。"""
        st = self.vision.status()
        orig = self.vision.tier(st)
        if not (st["loaded"] and st["loaded_tier"] == orig):
            self.vision.wake(orig)
