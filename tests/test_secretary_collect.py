"""手机采集的上传（docs/秘书接口.md 第 3.6 节）：经加密层的 POST /v1/batches。真的 uvicorn + 真的数据库 + 参考客户端。
数据全是编的，坐标是公共地标（特拉法加广场、大英博物馆）。"""

from __future__ import annotations

import json

import pytest
from test_secretary import Lh

from local_helper.secretary.client import ApiError, OuterError

T = 1_796_800_000_000          # 2026-12-09 前后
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
    assert got == {"records": 8, "new": 8}
    rows = env.scalar("SELECT json_agg(json_build_object('s', source_id, 'k', kind, 'd', device_id) ORDER BY seq)"
                      " FROM records WHERE source_id LIKE 'iphone:%%'")
    assert len(rows) == 8 and {r["d"] for r in rows} == {c.device_id}           # 记在这台 App 设备名下
    assert env.scalar("SELECT count(*) FROM sources WHERE source_id LIKE 'iphone:%%'") == 4
    # 重送同一批：一条也不新；拆开、换顺序再送：按 (source, kind, ext_id) 和内容认，也不新
    assert c.upload(batch()) == {"records": 8, "new": 0}
    assert c.upload(batch()[::-1][:3]) == {"records": 3, "new": 0}
    # 删掉了（gone）、改了：追加一版
    assert c.upload([rec("iphone:health", "health.sample", "H-1", {"type": "heart_rate", "identifier": "x"},
                         gone=True)]) == {"records": 1, "new": 1}
    # 进了时间序列、检索（现有的投影器，不改它们）
    env.project()
    series = {r["series"] for r in env.scalar("SELECT json_agg(DISTINCT jsonb_build_object('series', series))"
                                              " FROM ts_points WHERE source_id LIKE 'iphone:%%'")}
    assert {"health.sleep.asleep_core", "health.workout.walking", "health.route", "location.track", "location.visit",
            "motion.activity.walking"} <= series
    assert env.scalar("SELECT count(*) FROM ts_points WHERE series = 'location.track'") == 10
    assert env.scalar("SELECT count(*) FROM search_docs WHERE kind = 'calendar.event'") >= 1


@pytest.mark.parametrize("bad, why", [
    (rec("mac:screen", "screen.frame", "x", {}), "来源 'mac:screen' 不收"),
    (rec("secretary", "chat.message", "x", {}), "来源 'secretary' 不收"),
    (rec("iphone:x", "chat.message", "x", {}), "只能由这台 Mac 自己写"),
    (rec("iphone:x", "push.sent", "x", {}), "只能由这台 Mac 自己写"),
    (rec("iphone:x", "ledger.erase", "x", {}), "只能由这台 Mac 自己写"),
    (rec("iphone:x", "audit.asked", "x", {}), "只能由这台 Mac 自己写"),
    (rec("iphone:x", "note", "x", {}, blobs=[{"sha256": "0" * 64}]), "不收文件"),
    (rec("iphone:x", "note", "x", {"text": "a\u0000b"}), "\\u0000"),
    (rec("iphone:x", "note", "x", {"text": "长" * 200_000}), "payload 太大"),
    (rec("iphone:x", "Bad Kind", "x", {}), "kind 不合法"),
    ({"source": "iphone:x", "kind": "note", "payload": {}}, "t_event_ms"),
])
def test_bad_batches_are_422_with_the_line(lh, env, bad, why):
    c = lh.client()
    with pytest.raises(ApiError) as e:
        c.upload([batch()[0], bad])
    assert (e.value.status, e.value.body["error"]) == (422, "bad_batch")
    assert e.value.body["detail"].startswith("第 2 行") and why in e.value.body["detail"]
    assert env.scalar("SELECT count(*) FROM records WHERE source_id LIKE 'iphone:%%'") == 0   # 整批不收


def test_body_shape_and_size(lh, env):
    c = lh.client()
    for body in ({"records": "x"}, {"records": [], "cursors": {}}, {}):
        with pytest.raises(ApiError) as e:
            c.call("POST", "/v1/batches", body)
        assert (e.value.status, e.value.body["error"]) == (422, "bad_batch")
    assert c.upload([]) == {"records": 0, "new": 0}
    # App 一批最多 1,000,000 字节的记录：加上信封、补齐和外层的头还在 1 MiB 以内，收
    note = "字" * 165_000                                           # 一个汉字 3 字节：一条约 495 KB
    big = [rec("iphone:calendar", "calendar.event", f"B-{i}", {"title": "长", "note": note}) for i in range(2)]
    size = sum(len(json.dumps(r, ensure_ascii=False, separators=(",", ":")).encode()) for r in big)
    assert 980_000 < size <= 1_000_000
    assert c.upload(big) == {"records": 2, "new": 2}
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
    assert c.call("POST", "/v1/batches", body) == {"records": n, "new": n}
    assert c.call("POST", "/v1/batches", body) == {"records": n, "new": 0}
    env.project()
    kinds = {r["k"] for r in env.scalar("SELECT json_agg(DISTINCT jsonb_build_object('k', kind)) FROM search_docs"
                                        " WHERE source_id LIKE 'iphone:%%'")}
    assert kinds == {"calendar.event"}                                   # 健康、位置、运动没有文字，不进检索
    series = {r["s"].split(".")[0] for r in env.scalar("SELECT json_agg(DISTINCT jsonb_build_object('s', series))"
                                                        " FROM ts_points WHERE source_id LIKE 'iphone:%%'")}
    assert series == {"health", "location", "motion"}
