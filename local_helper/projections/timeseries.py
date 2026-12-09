"""时间序列投影器：把带数值或坐标的记录展开成一个个采样点。

采集端不需要为新的数据种类改服务器，只要 payload 符合下面任一形式：
  1. {"samples": [{"t_ms": …, "value": …}, …]}   一条记录带很多采样点（高频数据用这种）
  2. {"metrics": {"seconds": 1260, "pickups": 4}} 一条记录带多个指标 → 序列名 = kind.指标名
  3. {"value": 62, "type": "heart_rate"}          单个数值 → 序列名 = series 或 kind.type 或 kind
  4. {"lat": 31.2, "lon": 121.5}                  坐标点 → 序列名 = series 或 kind
"key" 是维度（比如 App 标识）；其余简单字段进 attrs。
来源那边删掉了（gone，比如手机上删掉的健康样本、锻炼路线的一段）：这条记录以前的点清掉。
"""

from __future__ import annotations

from datetime import datetime
from typing import Iterator

from psycopg import Cursor
from psycopg.types.json import Jsonb

from ..ingest import ms_to_dt
from . import Ctx, Projector

_RESERVED = {"samples", "metrics", "value", "lat", "lon", "key", "series", "type", "t_ms", "t_end_ms"}
_TRIGGERS = ("samples", "metrics", "value", "lat")


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _one(rec: dict, p: dict, t: datetime, t_end: datetime | None) -> Iterator[tuple]:
    kind, key = rec["kind"], str(p.get("key") or "")
    attrs = {k: v for k, v in p.items()
             if k not in _RESERVED and isinstance(v, (str, int, float, bool))}
    if isinstance(p.get("type"), str):
        attrs["type"] = p["type"]
    attrs_json = Jsonb(attrs) if attrs else None
    tail = (t_end, attrs_json, rec["source_id"], rec["seq"])

    metrics = p.get("metrics")
    if isinstance(metrics, dict):
        for name, v in metrics.items():
            if _is_num(v):
                yield (t, f"{kind}.{name}", key, float(v), None, None, *tail)

    value = float(p["value"]) if _is_num(p.get("value")) else None
    if _is_num(p.get("lat")) and _is_num(p.get("lon")):
        yield (t, str(p.get("series") or kind), key, value, float(p["lat"]), float(p["lon"]), *tail)
    elif value is not None:
        series = p.get("series") or (f"{kind}.{p['type']}" if isinstance(p.get("type"), str) else kind)
        yield (t, str(series), key, value, None, None, *tail)


def points_of(rec: dict) -> Iterator[tuple]:
    p = rec["payload"] or {}
    samples = p.get("samples")
    if isinstance(samples, list):
        shared = {k: v for k, v in p.items() if k != "samples"}
        for s in samples:
            if isinstance(s, dict) and _is_num(s.get("t_ms")):
                t_end = ms_to_dt(s["t_end_ms"]) if _is_num(s.get("t_end_ms")) else None
                yield from _one(rec, {**shared, **s}, ms_to_dt(s["t_ms"]), t_end)
    else:
        yield from _one(rec, p, rec["t_event"], rec["t_event_end"])


class TimeseriesProjector(Projector):
    name = "timeseries"
    version = 2              # 2：gone 的记录清掉以前的点
    tables = ("ts_points",)

    def __init__(self) -> None:
        self._rows: list[tuple] = []

    def wants(self, rec: dict) -> bool:
        """gone 的那一版没有数值也要：框架按它清掉这条记录以前的点（不投它）。"""
        p = rec["payload"] or {}
        return rec["gone"] or any(k in p for k in _TRIGGERS)

    def clear(self, cur: Cursor, rec: dict, seqs: list[int]) -> None:
        self.flush(cur)
        cur.execute("DELETE FROM ts_points WHERE record_seq = ANY(%s)", (seqs,))

    def project(self, ctx: Ctx, cur: Cursor, head: dict) -> None:
        self._rows.extend(points_of(head))
        if len(self._rows) >= 5000:
            self.flush(cur)

    def flush(self, cur: Cursor, ctx: Ctx | None = None) -> None:
        if self._rows:
            cur.executemany(
                "INSERT INTO ts_points (t, series, key, value, lat, lon, t_end, attrs, source_id, record_seq)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)", self._rows)
            self._rows = []

    def discard(self) -> None:
        self._rows = []
