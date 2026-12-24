"""手机采集的上传（docs/秘书接口.md 第 3.6 节）：经加密层的 POST /v1/batches。真的 uvicorn + 真的数据库 + 参考客户端。
数据全是编的，坐标是公共地标（特拉法加广场、大英博物馆）。"""

from __future__ import annotations

import json

import pytest
from test_secretary import Lh

from local_helper.secretary.client import ApiError, OuterError

T = 1_796_800_000_000          # 2026-12-09 前后
OK = {"records": 0, "new": 0, "same": 0, "refused": 0}
TRAFALGAR, MUSEUM = (51.5080, -0.1281), (51.5194, -0.1270)


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    yield h
    h.stop()


def rec(source: str, kind: str, ext_id: str, payload: dict, t: int = T, **extra) -> dict:
    return {"source": source, "kind": kind, "ext_id": ext_id, "t_event_ms": t, "t_captured_ms": t + 60_000,
            "payload": payload, **extra}


def batch() -> list[dict]:
    """四类各几条，照 App 的 SecretaryCollect/Mapping.swift 拼的样子。"""
    point = lambda i, at: {"t_ms": T + i * 1000, "lat": at[0] + i * 1e-5, "lon": at[1], "accuracy_m": 5,  # noqa: E731
                           "altitude": 20, "vertical_accuracy_m": 3, "speed": 1.2, "course": 90, "floor": 0}
    return [
        rec("iphone:health", "health.sample", "H-1", {"type": "heart_rate", "value": 62, "unit": "count/min",
                                                     "identifier": "HKQuantityTypeIdentifierHeartRate",
                                                     "harmonized": {"value": 62, "unit": "count/min"}}),
        rec("iphone:health", "health.sleep", "H-2", {"type": "asleep_core", "value": 60, "unit": "min"},
            t_event_end_ms=T + 3_600_000),
        rec("iphone:health", "health.workout", "H-3", {"type": "walking", "value": 30, "unit": "min"},
            t_event_end_ms=T + 1_800_000),
        rec("iphone:health", "health.route", f"H-3|{T}", {"type": "workout_route", "route": "H-3",
                                                         "samples": [point(i, TRAFALGAR) for i in range(5)]}),
        rec("iphone:location", "location.track", str(T), {"samples": [point(i, MUSEUM) for i in range(10)]},
            t_event_end_ms=T + 9000, tz_offset_min=0),
        rec("iphone:location", "location.visit", str(T), {"lat": MUSEUM[0], "lon": MUSEUM[1], "accuracy_m": 30,
                                                          "arrival_ms": T}, t_event_end_ms=T + 7_200_000),
        rec("iphone:motion", "motion.activity", str(T), {"type": "walking", "value": 2, "confidence": "high",
                                                         "walking": True, "stationary": False}),
        rec("iphone:calendar", "calendar.event", "E-1", {"title": "牙医复查", "place": "大英博物馆门口", "note": "带上预约单",
                                                         "calendar": "个人", "attendees": [{"name": "王医生", "me": False}]},
            t_event_end_ms=T + 3_600_000),
    ]


def test_upload_a_batch(lh, env):
    c = lh.client()
    got = c.upload(batch())
    assert got == {**OK, "records": 8, "new": 8}
    rows = env.scalar("SELECT json_agg(json_build_object('s', source_id, 'k', kind, 'd', device_id) ORDER BY seq)"
                      " FROM records WHERE source_id LIKE 'iphone:%%'")
    assert len(rows) == 8 and {r["d"] for r in rows} == {c.device_id}           # 记在这台 App 设备名下
    assert env.scalar("SELECT count(*) FROM sources WHERE source_id LIKE 'iphone:%%'") == 4
    # 重送同一批：一条也不新；拆开、换顺序再送：按 (source, kind, ext_id) 和内容认，也不新
    assert c.upload(batch()) == {**OK, "records": 8, "new": 8}                    # 和第一次的回答一样
    assert c.upload(batch()[::-1][:3]) == {**OK, "records": 3, "same": 3}
    assert env.scalar("SELECT count(*) FROM records WHERE source_id LIKE 'iphone:%%'") == 8
    # 进了时间序列、检索、事件
    env.project()
    series = {r["series"] for r in env.scalar("SELECT json_agg(DISTINCT jsonb_build_object('series', series))"
                                              " FROM ts_points WHERE source_id LIKE 'iphone:%%'")}
    assert {"health.sample.heart_rate", "health.sleep.asleep_core", "health.workout.walking", "health.route",
            "location.track", "location.visit", "motion.activity.walking"} <= series
    assert env.scalar("SELECT count(*) FROM ts_points WHERE series = 'location.track'") == 10
    assert env.scalar("SELECT count(*) FROM search_docs WHERE kind = 'calendar.event'") >= 1
    # 删掉了（gone）：追加一版，时间序列里它以前的点清掉。锻炼路线按每一段自己的编号送
    gone = [rec("iphone:health", "health.sample", "H-1", {"type": "heart_rate", "identifier": "x"}, gone=True),
            rec("iphone:health", "health.route", f"H-3|{T}", {"type": "workout_route", "route": "H-3"}, gone=True)]
    assert c.upload(gone) == {**OK, "records": 2, "new": 2}
    env.project()
    assert env.scalar("SELECT count(*) FROM ts_points WHERE series IN ('health.sample.heart_rate', 'health.route')") == 0
    assert env.scalar("SELECT count(*) FROM ts_points WHERE series = 'location.track'") == 10      # 别的不动


def test_calendar_goes_into_events_and_search(lh, env):
    """日历：一个日程一行进 events（type calendar），参与人、组织者的名字搜得到；改了换掉，删了（gone）清掉。
    锻炼、到访不进 events。"""
    c = lh.client()
    ev = rec("iphone:calendar", "calendar.event", "E-1|0",
             {"title": "牙医复查", "place": "大英博物馆门口", "note": "带上预约单", "calendar": "个人", "all_day": False,
              "event_id": "E-1", "external_id": "X-1", "status": "confirmed",
              "organizer": {"name": "李护士", "url": "mailto:nurse@example.com", "me": False},
              "attendees": [{"name": "王医生", "status": "accepted", "me": False}, {"name": "", "me": True}],
              "alarms": [{"before_s": -900}]},
             t_event_end_ms=T + 3_600_000)
    assert c.upload(batch()[:7] + [ev]) == {**OK, "records": 8, "new": 8}
    env.project()
    (row,) = env.scalar("SELECT json_agg(x) FROM (SELECT type, title, identifiers, data, extract(epoch FROM t_start) * 1000"
                        " AS s, extract(epoch FROM t_end) * 1000 AS e, extractor FROM events) x")
    assert (row["type"], row["title"], row["s"], row["e"], row["extractor"]) == (
        "calendar", "牙医复查", T, T + 3_600_000, "events_calendar")
    assert row["identifiers"] == ["E-1", "X-1", "E-1|0"]
    assert row["data"]["place"] == "大英博物馆门口" and row["data"]["attendees"][0]["name"] == "王医生"
    for who in ("王医生", "李护士"):                                  # 参与人、组织者
        hits = env.r.get("/v1/search", q=who, mode="keyword")["results"]
        assert [h["kind"] for h in hits] == ["calendar.event"]
    # 改了：换掉；删了：清掉
    moved = {**ev, "t_event_ms": T + 86_400_000, "t_event_end_ms": T + 90_000_000, "t_captured_ms": T + 120_000}
    c.upload([moved])
    env.project()
    assert env.scalar("SELECT count(*) FROM events") == 1
    assert env.scalar("SELECT extract(epoch FROM t_start) * 1000 FROM events") == T + 86_400_000
    c.upload([{**ev, "payload": {"event_id": "E-1"}, "gone": True, "t_captured_ms": T + 180_000}])
    env.project()
    assert env.scalar("SELECT count(*) FROM events") == 0
    assert env.r.get("/v1/search", q="王医生", mode="keyword")["results"] == []


@pytest.mark.parametrize("bad, why", [
    (rec("mac:screen", "screen.frame", "x", {}), "来源 'mac:screen' 不收"),
    (rec("secretary", "chat.message", "x", {}), "来源 'secretary' 不收"),
    (rec("iphone:x", "chat.message", "x", {}), "只能由这台 Mac 自己写"),
    (rec("iphone:x", "push.sent", "x", {}), "只能由这台 Mac 自己写"),
    (rec("iphone:x", "ledger.erase", "x", {}), "只能由这台 Mac 自己写"),
    (rec("iphone:x", "audit.asked", "x", {}), "只能由这台 Mac 自己写"),
    (rec("iphone:x", "note", "x", {}, blobs=[{"sha256": "0" * 63}]), "64 位十六进制的 sha256"),
    ({**rec("iphone:x", "note", "x", {}), "local_helper_batch": 1}, "不收批次头"),
    (rec("iphone:x", "note", "x", {"text": "a\u0000b"}), "\\u0000"),
    (rec("iphone:x", "note", "x", {"text": "长" * 200_000}), "payload 太大"),
    (rec("iphone:x", "Bad Kind", "x", {}), "kind 不合法"),
    ({"source": "iphone:x", "kind": "note", "payload": {}}, "t_event_ms"),
])
def test_bad_batches_are_422_with_the_line(lh, env, bad, why):
    c = lh.client()
    with pytest.raises(ApiError) as e:
        c.upload([batch()[0], bad, batch()[1], rec("iphone:x", "note", "x", [])])
    assert (e.value.status, e.value.body["error"]) == (422, "bad_batch")
    assert e.value.body["detail"].startswith("第 2 行") and why in e.value.body["detail"]
    assert [b["line"] for b in e.value.body["bad"]] == [2, 4]                                  # 每一条都说出来，不是碰到头一条就停
    assert env.scalar("SELECT count(*) FROM records WHERE source_id LIKE 'iphone:%%'") == 0   # 整批不收


def test_body_shape_and_size(lh, env):
    c = lh.client()
    for body in ({"records": "x"}, {"records": [], "cursors": {}}, {}):
        with pytest.raises(ApiError) as e:
            c.call("POST", "/v1/batches", body)
        assert (e.value.status, e.value.body["error"]) == (422, "bad_batch")
    assert c.upload([]) == OK
    # App 一批最多 1,000,000 字节的记录：加上信封、补齐和外层的头还在 1 MiB 以内，收
    note = "字" * 165_000                                           # 一个汉字 3 字节：一条约 495 KB
    big = [rec("iphone:calendar", "calendar.event", f"B-{i}", {"title": "长", "note": note}) for i in range(2)]
    size = sum(len(json.dumps(r, ensure_ascii=False, separators=(",", ":")).encode()) for r in big)
    assert 980_000 < size <= 1_000_000
    assert c.upload(big) == {**OK, "records": 2, "new": 2}
    # 超过外层的 1 MiB：外层 413（没加密，入口读不完正文），App 不该发这么大的
    with pytest.raises(OuterError) as e:
        c.upload(big + [rec("iphone:calendar", "calendar.event", "B-3", {"note": "字" * 30_000})])
    assert e.value.status == 413


def test_what_the_app_really_sends(lh, env):
    """tests/vectors/collect-swift.json：App（app/ 的 make vectors）拼出来的一批，原样送，都收；投影器认得出几种。"""
    from pathlib import Path
    v = json.loads((Path(__file__).parent / "vectors" / "collect-swift.json").read_text())
    body = json.loads(v["upload_body"])
    c = lh.client()
    n = len(body["records"])
    for _ in range(2):          # 回答丢了再送一遍：答的一样，总账里不多
        assert c.call("POST", "/v1/batches", body) == {**OK, "records": n, "new": n}
    assert env.scalar("SELECT count(*) FROM records WHERE source_id LIKE 'iphone:%%'") == n
    env.project()
    kinds = {r["k"] for r in env.scalar("SELECT json_agg(DISTINCT jsonb_build_object('k', kind)) FROM search_docs"
                                        " WHERE source_id LIKE 'iphone:%%'")}
    assert kinds == {"calendar.event"}                                   # 健康、位置、运动没有文字，不进检索
    series = {r["s"].split(".")[0] for r in env.scalar("SELECT json_agg(DISTINCT jsonb_build_object('s', series))"
                                                        " FROM ts_points WHERE source_id LIKE 'iphone:%%'")}
    assert series == {"health", "location", "motion"}
