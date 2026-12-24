"""读接口的参数（local_helper/query.py）：别人传来什么都不会变成 500。写错了的在碰数据库以前就说清楚（422），
有没有数据都一样；数据库存不下的字按存的时候那样去掉。"""

from __future__ import annotations

from datetime import datetime, timezone

import psycopg
import pytest
from conftest import ms

from local_helper import query
from local_helper.client import UploadError

SERIES = "health.sample.heart_rate"


@pytest.fixture(params=[False, True], ids=["没有数据", "有数据"])
def lh(env, request):
    """有数据：三个心率点、一封邮件、一个日历事件、一帧屏幕。"""
    if request.param:
        env.w.upload([
            *({"source": "iphone:health", "kind": "health.sample", "ext_id": f"h{i}", "t_event_ms": ms(f"2026-12-01T10:0{i}:00"),
               "payload": {"type": "heart_rate", "value": 60 + i, "unit": "bpm"}} for i in range(3)),
            {"source": "iphone:calendar", "kind": "calendar.event", "ext_id": "c1", "t_event_ms": ms("2026-12-01T10:00:00"),
             "payload": {"title": "去机场", "start_ms": ms("2026-12-01T10:00:00"), "end_ms": ms("2026-12-01T11:00:00")}},
            {"source": "mac:screen", "kind": "screen.frame", "ext_id": "m-1", "t_event_ms": ms("2026-12-01T10:00:00"),
             "payload": {"app": "WeChat", "window": "小王", "text": "航班 CA938", "display": "m", "width": 64, "height": 48}}])
        env.project()
    env.has_data = request.param
    return env


def code(env, path: str, **params) -> int:
    return env.http.get(path, params=params, headers=env.r.headers).status_code


@pytest.mark.parametrize("bucket", ["0m", "0s", "00h", "0000d", "-5m", "5", "m", "5M", "99999d", "1.5h", "５m", "5m\n", " 5m", "5\x00m"])
def test_bad_bucket_is_the_callers_mistake(lh, bucket):
    with pytest.raises(UploadError, match="422.*bucket"):
        lh.r.get(f"/v1/series/{SERIES}", bucket=bucket)


def test_bad_bucket_never_reaches_the_database():
    class NoDatabase:
        def execute(self, *a, **kw):
            pytest.fail("碰了数据库")
    for bad in ({"bucket": "0m"}, {"bucket": "5m", "agg": "median"}, {"agg": "median"}, {"bucket": "5m", "tz_offset_min": 10**12},
                {"bucket": "5m", "tz_offset_min": -1441}):
        with pytest.raises(ValueError):
            query.query_series(NoDatabase(), SERIES, **bad)


def test_good_buckets(lh):
    for bucket, points in (("1m", 3), ("5m", 1), ("01h", 1), ("1d", 1), ("9999d", 1)):
        out = lh.r.get(f"/v1/series/{SERIES}", bucket=bucket, tz_offset_min=-720)
        assert len(out["points"]) == (points if lh.has_data else 0), bucket
    assert len(lh.r.get(f"/v1/series/{SERIES}", bucket="")["points"]) == (3 if lh.has_data else 0)      # 空的就是没给


@pytest.mark.parametrize("path", [f"/v1/series/{SERIES}", "/v1/records", "/v1/segments", "/v1/summaries", "/v1/events", "/v1/search"])
def test_strange_times(lh, path):
    more = {"q": "CA938"} if path == "/v1/search" else {}
    for bad in ("9999999999999999", "-9999999999999999", "yesterday", "2026-13-01", "2026-12-01\x00", "0"):
        assert code(lh, path, **{"from": bad}, **more) == code(lh, path, to=bad, **more) == 422, bad
    # 年份的两头：能表示的时间都不出错
    for a, b in (("0001-01-01", "9999-12-31T23:59:59"), ("0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00"),
                 ("-62135596800000", "253402300799000")):
        assert code(lh, path, **{"from": a, "to": b}, **more) == 200, (a, b)
    # 倒过来的一段里什么都没有，不是错
    out = lh.r.get(path, **{"from": "2026-12-02", "to": "2026-12-01"}, **more)
    assert next(out[k] for k in ("points", "records", "segments", "summaries", "events", "results") if k in out) == []


def test_text_the_database_cannot_hold(lh):
    """NUL、落单的代理项：存的时候去掉了，找的时候也一样。"""
    n = 1 if lh.has_data else 0
    assert len(lh.r.get("/v1/search", q="CA\x00938", mode="keyword")["results"]) == n
    for path, params in (("/v1/search", {"q": "\x00"}), ("/v1/search", {"q": "x", "source": "a\x00", "kind": "b\x00,c"}),
                         ("/v1/records", {"source": "a\x00", "kind": "b\x00"}), ("/v1/segments", {"source": "a\x00"}),
                         ("/v1/summaries", {"source": "a\x00"}), ("/v1/events", {"type": "a\x00", "id": "b\x00"}),
                         (f"/v1/series/{SERIES}", {"key": "a\x00"}), ("/v1/series/a%00b", {}), ("/v1/series/a%00b", {"bucket": "5m"})):
        assert code(lh, path, **params) == 200, (path, params)
    with lh.pool.connection() as conn:
        assert query.list_records(conn, source="a\ud800", kinds=["\ud800"]) == []
        assert query.freshness_for(conn, source="a\ud800b") == {"a\ufffdb": None}


def test_search_words_that_look_like_syntax(lh):
    for q in ("", "   ", "'", "\\", "a:*", "!", "a & | b", "<->", "((", "%s %d", "🙂", "，。！", "a" * 5000):
        assert code(lh, "/v1/search", q=q) == 200, q


def test_limits(lh):
    for path, most in ((f"/v1/series/{SERIES}", 200_000), ("/v1/records", 1000), ("/v1/segments", 1000), ("/v1/summaries", 1000),
                       ("/v1/events", 500), ("/v1/search", 200)):
        for limit, want in ((0, 422), (-1, 422), (most + 1, 422), (10**30, 422), (1, 200), (most, 200)):
            assert code(lh, path, q="CA938", limit=limit) == want, (path, limit)
    for seq in (0, -1, 2**63, 10**30):
        assert code(lh, f"/v1/records/{seq}") == code(lh, f"/v1/frames/{seq}/image") == 404
