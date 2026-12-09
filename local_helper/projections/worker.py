"""后台活：用 Windows 上的 Qwen 原版档写看图描述、每小时总结、每天总结，并让它一直加载着。
常驻时单开一个线程（projections.watch），不挡别的投影器；挂在投影器 screen_descriptions 上。
只在配了 LOCAL_HELPER_VISION_URL 时才有这个线程。

每次 step() 最多做一件事（保持加载、唤醒模型，或者发一个请求），返回过几秒再来：
  0. 保持加载：一开始和以后每隔 50 分钟发一个极小的请求（vision.ping）。代理空闲 60 分钟就卸载模型，
     秘书网关要它随时能答（冷启动 65 秒）。
  1. 挑活：能描述的段先做（describe.todo）；都做完了，做到期的小时总结，再做到期的天总结（summary.due）。
     没活：30 秒后再看（MP4 到了、整点过了，活就来了）。
  2. 模型（这台模型优先给 local-helper 用，用户 2026-12-08 定的）：
     · 只看 /proxy/status（/metrics、/slots 会把空闲计时清零，模型就永远不卸载了，不调）。
     · 休眠，或加载着别的档：唤醒原版（/proxy/wake?tier=原版，加载着别的档时换过去）。
     · 正在换档：等下一轮再看。
     · 加载着原版：直接发请求，别人有请求在跑也照发（只有一个槽，请求自己排队）。请求里始终写明原版。
  3. 做完不卸载，代理空闲 1 小时自己卸载。做到一半被别人切走：下一轮再切回原版接着做。
  出错（连不上、代理报错）照框架的做法：记进 state.error，隔 5 秒、10 秒……最多 5 分钟再试。
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Callable

from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from ..vision import BadAnswer
from . import Ctx, Projector, describe, load_state, save_state, screen, summary, touch

log = logging.getLogger("local_helper.worker")

POLL = 30.0   # 没活可干时，隔多久再看一次
KEEP_ALIVE = timedelta(minutes=50)   # 隔多久发一个保持加载的极小请求（代理空闲 60 分钟卸载）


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
        if not (segs or hours or days):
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
            log.info("要做 %d 段描述、%d 个小时、%d 天：唤醒 %s（原来：%s）", len(segs), len(hours), len(days), orig, was)
            t0 = time.monotonic()
            self.vision.wake(orig)
            log.info("唤醒用了 %.1f 秒", time.monotonic() - t0)
            return 0
        if segs:
            self._describe(segs[0])
        else:
            self._summarize((hours or days)[0])
        return 0

    # ───────────── 描述一段 ─────────────

    def _describe(self, seg: dict) -> None:
        row = {**seg, "model": self.vision.model, "prompt": describe.PROMPT_VERSION, "width": describe.WIDTH,
               "image_seqs": [], "what": None, "details": None, "entities": None, "category": None, "error": None,
               "usage": None, "took_ms": 0}
        try:
            with self.pool.connection() as conn:
                job = describe.build(conn, self.ctx, seg)
        except Exception as e:  # noqa: BLE001 —— 这一段取不出图之类：记下来跳过，和投影器对一条记录出错的做法一样
            log.exception("描述 %s 时准备材料出错", seg["ext_id"])
            self._store_description(seg, {**row, "error": f"{type(e).__name__}: {e}"[:2000]})
            return
        self._note(f"描述 {_local(seg['t_start']):%H:%M:%S} {seg['app']}")
        row["image_seqs"] = job.image_seqs
        try:
            ans, usage, took = self.vision.describe(job.content)
        except BadAnswer as e:     # 日志里不写模型答的字（彻底删除管不到日志）：原因在 screen_descriptions.error 里
            log.warning("描述 %s 失败：%s", seg["ext_id"], type(e).__name__)
            row["error"] = str(e)[:2000]
        else:
            row.update(ans, usage=Jsonb(usage), took_ms=round(took * 1000))
            log.info("描述 %s %s–%s %s（%d 帧，%d 张图，%d 字）：%.1f 秒", seg["ext_id"],
                     f"{_local(seg['t_start']):%H:%M:%S}", f"{_local(seg['t_end']):%H:%M:%S}", seg["app"],
                     len(seg["frame_seqs"]), len(job.image_seqs), job.text_chars, took)
        self._store_description(seg, row)

    def _store_description(self, seg: dict, row: dict) -> None:
        with self.pool.connection() as conn, conn.transaction():
            if not describe.store(conn, row):
                return
            if row["error"]:
                conn.execute("INSERT INTO projection_errors (name, record_seq, error) VALUES (%s, %s, %s)"
                             " ON CONFLICT (name, record_seq) DO UPDATE SET error = EXCLUDED.error, at = now()",
                             (self.p.name, seg["frame_seqs"][0], row["error"]))
            else:
                conn.execute("DELETE FROM projection_errors WHERE name = %s AND record_seq = %s",
                             (self.p.name, seg["frame_seqs"][0]))
            touch(conn, self.after_describe, seg["source_id"], screen.bucket_of(seg["t_start"]))
            conn.execute("NOTIFY local_helper_records")

    # ───────────── 总结一小时、一天 ─────────────

    def _summarize(self, period: summary.Hour | summary.Day) -> None:
        with self.pool.connection() as conn:
            prompt, row = summary.request(conn, period, self.vision.model)
        self._note(f"总结 {period.label}")
        try:
            ans, usage, took = self.vision.ask([{"type": "text", "text": prompt}], summary.MAX_TOKENS)
            row.update(summary.check(period.level, ans), usage=usage, took_ms=round(took * 1000))
        except BadAnswer as e:
            log.warning("总结 %s 失败：%s", period.label, type(e).__name__)
            row["error"] = str(e)[:2000]
        else:
            log.info("总结 %s（提示 %s token）：%.1f 秒", period.label, (usage or {}).get("prompt_tokens"), took)
        with self.pool.connection() as conn:
            with conn.transaction():
                if not summary.store(conn, row):
                    log.info("总结 %s 时资料变了，不存，下一轮重做", period.label)
                    return
                touch(conn, self.after_summary, row["source_id"], screen.bucket_of(row["t_start"]))
                conn.execute("NOTIFY local_helper_records")
            summary.write_diary(conn, self.ctx.diary, row["day"])
