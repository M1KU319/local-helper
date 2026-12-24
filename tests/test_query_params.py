"""读接口的参数（local_helper/query.py）：别人传来什么都不会变成 500。写错了的说清楚错在哪儿（422），不给空的；
看得出写法不对的在碰数据库以前就说，没见过的种类、来源要查了才知道。数据库存不下的字按存的时候那样去掉。"""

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


def wrong(env, path: str, **params) -> str:
    """422 的那句话。"""
    r = env.http.get(path, params=params, headers=env.r.headers)
    assert r.status_code == 422, (path, params, r.text[:200])
    return r.json()["detail"]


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
    for bad in ("9999999999999999", "-9999999999999999", "253402300799000", "20261224093000", "yesterday", "2026-13-01", "2026-12-01\x00", "0"):      # 数字只认 10 位的秒、11 到 13 位的毫秒
        assert code(lh, path, **{"from": bad}, **more) == code(lh, path, to=bad, **more) == 422, bad
    # 年份的两头：能表示的时间都不出错
    for a, b in (("0001-01-01", "9999-12-31T23:59:59"), ("0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00"),
                 ("-9999999999999", "9999999999999")):
        assert code(lh, path, **{"from": a, "to": b}, **more) == 200, (a, b)
    # 倒过来的、一样的，里面什么都没有：说出来，不给空的
    for a in ("2026-12-02", "2026-12-01"):
        assert "from 要早于 to" in wrong(lh, path, **{"from": a, "to": "2026-12-01"}, **more)


def test_text_the_database_cannot_hold(lh):
    """NUL、落单的代理项：存的时候去掉了，找的时候也一样。"""
    n = 1 if lh.has_data else 0
    assert len(lh.r.get("/v1/search", q="CA\x00938", mode="keyword")["results"]) == n
    for path, params in (("/v1/search", {"q": "\x00"}), ("/v1/events", {"id": "b\x00"}),
                         (f"/v1/series/{SERIES}", {"key": "a\x00"}), ("/v1/series/a%00b", {}), ("/v1/series/a%00b", {"bucket": "5m"}),
                         ("/v1/memory/facts", {"q": "a\x00"})):
        assert code(lh, path, **params) == 200, (path, params)
    for path in ("/v1/search", "/v1/records", "/v1/segments", "/v1/summaries"):
        assert code(lh, path, q="x", source="mac:screen\x00") == (200 if lh.has_data else 422), path
        assert "这个来源" in wrong(lh, path, q="x", source="a\x00")
    for path in ("/v1/search", "/v1/records"):
        assert code(lh, path, q="x", kind="screen.\x00frame") == (200 if lh.has_data else 422), path
        assert "这一种" in wrong(lh, path, q="x", kind="b\x00,c")
    assert "这一种" in wrong(lh, "/v1/events", type="a\x00")
    for bad in ("\x00", "a\x00", "对话"):                                    # 对话的编号只有这几种字符，别的不去查
        assert code(lh, "/v1/gateway/turns", conversation=bad) == 422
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


@pytest.mark.parametrize("path", ["/v1/records", "/v1/search"])
@pytest.mark.parametrize("kind", ["", ",", " , ", ",,,"])
def test_a_kind_filter_with_no_kind_in_it_does_not_give_everything(lh, path, kind):
    assert "kind 里一种都没写" in wrong(lh, path, q="CA938", kind=kind)
    assert code(lh, path, q="CA938") == 200


def test_kinds_are_separated_by_commas_with_or_without_spaces(lh):
    if not lh.has_data:
        assert "还什么都没有" in wrong(lh, "/v1/records", kind="screen.frame, calendar.event,")
        return
    assert {r["kind"] for r in lh.r.get("/v1/records", kind="screen.frame, calendar.event,")["records"]} == {"screen.frame", "calendar.event"}


@pytest.mark.parametrize("path,name", [("/v1/search", "source"), ("/v1/records", "source"), ("/v1/segments", "source"), ("/v1/summaries", "source"),
                                       ("/v1/events", "type"), ("/v1/events", "id"), ("/v1/gateway/turns", "conversation")])
def test_an_empty_filter_does_not_give_everything(lh, path, name):
    for empty in (name, "from", "to"):
        assert code(lh, path, q="CA938", **{empty: ""}) == 422
    if name in ("source", "type"):                  # 从来没有过的来源、种类：不给空的
        assert "没有 none 这" in wrong(lh, path, q="CA938", **{name: "none"})
        return
    out = lh.r.get(path, q="CA938", **{name: "none"})
    assert next(out[k] for k in ("results", "records", "segments", "summaries", "events", "points", "turns") if k in out) == []


@pytest.mark.parametrize("path", ["/v1/records", "/v1/segments", "/v1/summaries", "/v1/gateway/turns"])
def test_only_two_orders(lh, path):
    for order in ("ASC", "oldest", "", "asc ", "newest"):
        assert code(lh, path, order=order) == 422, order
    assert code(lh, path, order="asc") == code(lh, path, order="desc") == code(lh, path) == 200


@pytest.mark.parametrize("more", [{}, {"bucket": "1m"}], ids=["原始点", "分桶"])
def test_a_series_that_was_cut_says_so(lh, more):
    """正好 limit 个不算截断；多一个就算，给出来的还是 limit 个。"""
    n = 3 if lh.has_data else 0
    for limit in (1, 2, 3, 4):
        out = lh.r.get(f"/v1/series/{SERIES}", limit=limit, **more)
        assert (len(out["points"]), out["truncated"]) == (min(n, limit), n > limit), limit
    assert [p["value"] for p in lh.r.get(f"/v1/series/{SERIES}", limit=2, **more)["points"]] == ([60, 61] if n else [])
