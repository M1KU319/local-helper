"""端到端测试：经过真实的 HTTP 接口和真实的 PostgreSQL。"""

from __future__ import annotations

import hashlib
import json

import psycopg
import pytest
from conftest import email_record, frame, make_eml, ms, note

from local_helper import auth, cjk, query
from local_helper.blobstore import blob_key
from local_helper.client import UploadError
from local_helper.projections import request_replay, run_all
from local_helper.projections.search import SearchProjector


CALENDAR = {"source": "iphone:calendar", "kind": "calendar.event", "ext_id": "e", "t_event_ms": ms("2026-12-22T09:00:00"), "t_event_end_ms": ms("2026-12-22T09:30:00"),
            "payload": {"title": "组会"}}


# ───────────── 切词 ─────────────

def test_cjk_tokens_and_phrases():
    assert cjk.positioned_tokens("电子客票") == [
        ("电", 1), ("电子", 1), ("子", 2), ("子客", 2), ("客", 3), ("客票", 3), ("票", 4)]
    assert cjk.phrase_query("电子客票") == "'电子' <-> '子客' <-> '客票'"
    assert cjk.phrase_query("订单CA1234") == "'订单' <2> 'ca1234'"
    assert cjk.phrase_query("e-ticket") == "'e' <-> 'ticket'"
    assert cjk.phrase_query("票") == "'票'"
    assert cjk.build_tsquery("机票|航班 上海") == "(('机票') | ('航班')) & (('上海'))"


def test_numbers_written_in_groups_are_one_word_too():
    """号码分几组写的，连起来也是一个词；平常的英文词不连。"""
    def joined(text: str) -> set[str]:
        return {w for w, _ in cjk.positioned_tokens(text)} - {r for _, r in cjk.runs(text)}
    assert "jd012345678901" in joined("JD 0123 4567 8901") and joined("QH7 TRK") == {"qh7trk"} and "kjt2611873" in joined("KJT-26-11873")
    assert dict(cjk.positioned_tokens("我的 QH7 TRK 到了"))["qh7trk"] == 3
    for plain in ("the meeting is at 10 30 today with 5 people", "It took 3 days and 20 minutes to get to Leeds", "iPhone 15 pro max", "Room 4 is on the 2nd floor", "BA 117", "M1 2AB", "QH7  TRK", "QH7, TRK", "QH7\nTRK", "a - 5 - 600000"):
        assert joined(plain) == set(), plain
    assert cjk.build_tsquery("qh7 trk") == "(('qh7') | ('qh7trk')) & (('trk') | ('qh7trk'))" and cjk.build_tsquery("top people 2026") == "(('top')) & (('people')) & (('2026'))"
    assert cjk.numbers("单号 JD 0123 4567 8901，电话 07700 900 123") == ["jd012345678901", "07700900123"]


@pytest.mark.parametrize("wrote", ["JD 0123 4567 8901", "JD012345678901", "JD-0123-4567-8901", "JD0123 45678901"])
def test_a_number_is_found_however_it_was_grouped(env, wrote):
    """单号、电话有人分几组写、有人连着写：搜的时候怎么写都找得到，摘要围着它取。"""
    env.w.upload([note("n", f"{'垫一垫。' * 200}快递单号 {wrote}，放门口{'。再垫一垫' * 200}"), note("other", "快递单号 JD 0123 4567 8902，电话 0123 4567"), note("x", "JD 买的 0123 号柜")])
    env.project()
    for asked in ("JD 0123 4567 8901", "JD012345678901", "jd-0123-4567-8901", "jd0123 4567 8901", "单号 JD012345678901"):
        (hit,) = env.r.get("/v1/search", q=asked, mode="keyword")["results"]
        assert hit["ext_id"] == "n" and wrote in hit["snippet"], asked
    assert env.r.get("/v1/search", q="JD01234567890", mode="keyword")["results"] == []


# ───────────── 配对和权限 ─────────────

def test_pairing_and_scopes(env):
    with env.pool.connection() as conn:
        code, _ = auth.create_pair_code(conn, ["write"])
    r = env.http.post("/v1/pair", json={"code": code, "name": "我的 iPhone", "platform": "ios"})
    assert r.status_code == 200
    headers = {"Authorization": f"Bearer {r.json()['token']}"}
    assert env.http.post("/v1/exchange", json={"sources": []}, headers=headers).status_code == 200

    # 配对码只能用一次；只写的令牌不能读；没有令牌什么都不行
    assert env.http.post("/v1/pair", json={"code": code, "name": "x", "platform": "ios"}).status_code == 403
    assert env.http.get("/v1/search", params={"q": "x"}, headers=headers).status_code == 403
    assert env.http.get("/v1/status").status_code == 401
    assert env.http.get("/v1/status", headers={"Authorization": "Bearer nope"}).status_code == 401


# ───────────── 文件 ─────────────

def test_blob_fingerprint_is_checked(env):
    data = "你好，世界。".encode() * 5000
    sha = hashlib.sha256(data).hexdigest()

    headers = {**env.w.headers, "Local-Helper-Source": "mac:files"}
    bad = env.http.put(f"/v1/blobs/sha256:{'0' * 64}", content=data, headers=headers)
    assert bad.status_code == 422 and bad.json()["error"] == "hash_mismatch"
    assert env.scalar("SELECT count(*) FROM blobs") == 0

    assert env.http.put(f"/v1/blobs/sha256:{sha}", content=data, headers=headers).status_code == 201
    again = env.http.put(f"/v1/blobs/sha256:{sha}", content=data, headers=headers)
    assert again.status_code == 200 and again.json()["status"] == "exists"
    assert env.scalar("SELECT count(*) FROM blobs") == 1

    # A file that no record uses yet has no source to check, so nobody can read it.
    assert env.http.get(f"/v1/blobs/sha256:{sha}", headers=env.r.headers).status_code == 404
    env.w.upload([note("n1", "原件", blobs=[{"sha256": sha, "role": "original", "mime": "text/plain"}])])
    got = env.http.get(f"/v1/blobs/sha256:{sha}", headers=env.r.headers)
    assert got.status_code == 200 and got.content == data
    assert env.http.get(f"/v1/blobs/sha256:{sha}", headers=env.w.headers).status_code == 403


# ───────────── 批次 ─────────────

def test_same_batch_twice_changes_nothing(env):
    recs = [note("n1", "买牛奶"), note("n2", "给妈妈打电话")]
    jsonl = ("\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n").encode()

    first = env.w.put_batch(jsonl)
    assert first == {"status": "stored", "records": 2, "new": 2, "same": 0, "refused": 0}
    assert env.w.put_batch(jsonl) == {**first, "status": "duplicate"}       # 第一次的回答可能没送到：照样再答一遍
    assert env.scalar("SELECT count(*) FROM records") == 2

    # 同样的记录装在另一批里再送来：批是新的，记录一条不多
    third = env.w.upload(recs)
    assert third["status"] == "stored" and (third["new"], third["same"]) == (0, 2)
    assert env.scalar("SELECT count(*) FROM records") == 2
    assert env.scalar("SELECT count(*) FROM batches") == 2

    # 每一批的原始字节都原样封存着
    key = env.scalar("SELECT object_key FROM batches ORDER BY received_at LIMIT 1")
    assert env.ctx.blobs.has(key)


def test_versions_append_and_latest_capture_wins(env):
    base = {"source": "iphone:calendar", "kind": "calendar.event", "ext_id": "evt-1",
            "t_event_ms": ms("2026-12-10T09:00:00")}
    v1 = {**base, "t_captured_ms": ms("2026-12-01T10:00:00"), "payload": {"title": "牙医", "text": "上午九点"}}
    v2 = {**base, "t_captured_ms": ms("2026-12-02T10:00:00"), "payload": {"title": "牙医", "text": "改到下午三点"}}
    v0 = {**base, "t_captured_ms": ms("2026-11-20T10:00:00"), "payload": {"title": "牙医", "text": "待定"}}
    env.w.upload([v1])
    env.w.upload([v2])
    env.w.upload([v0])                      # 一份很旧的版本迟到了
    env.project()
    assert env.scalar("SELECT count(*) FROM records") == 3

    recs = env.r.get("/v1/records", kind="calendar.event")["records"]
    assert [r["payload"]["text"] for r in recs] == ["改到下午三点"]
    assert len(env.r.get("/v1/search", q="下午三点", mode="keyword")["results"]) == 1
    assert env.r.get("/v1/search", q="待定", mode="keyword")["results"] == []
    assert env.r.get("/v1/search", q="上午九点", mode="keyword")["results"] == []

    # 来源声明“已删除”：不再出现在时间线和检索里，但日志里什么都没删
    env.w.upload([{**base, "t_captured_ms": ms("2026-12-03T10:00:00"), "gone": True, "payload": {}}])
    env.project()
    assert env.r.get("/v1/records", kind="calendar.event")["records"] == []
    assert env.r.get("/v1/search", q="下午三点", mode="keyword")["results"] == []
    assert env.scalar("SELECT count(*) FROM records") == 4


@pytest.mark.parametrize("sql", ["DELETE FROM records", "DELETE FROM records WHERE ext_id = 'n1'", "TRUNCATE records CASCADE",
                                 "WITH d AS (DELETE FROM records RETURNING seq) SELECT count(*) FROM d"])
def test_the_database_itself_refuses_to_delete_ledger_rows(env, sql):
    env.w.upload([note("n1", "买牛奶")])
    with env.pool.connection() as conn, pytest.raises(psycopg.errors.RaiseException, match="总账（records）的行不许删"):
        conn.execute(sql)
    assert env.scalar("SELECT count(*) FROM records") == 1


EMPTY = "payload = '{}', gone = true, content_sha256 = 'erased:' || seq"


@pytest.mark.parametrize("sql", ["payload = payload || '{\"text\": \"换了\"}'", "payload = payload", "erased_by = 9", EMPTY, f"{EMPTY}, erased_by = 9, t_event = now()",
                                 f"{EMPTY}, erased_by = 9, device_id = 'x'", "payload = '{}', gone = true, erased_by = 9", "image_erased_by = 9, t_captured = now()",
                                 f"{EMPTY}, erased_by = 9, image_erased_by = 9"])
def test_the_ledger_refuses_changes(env, sql):
    """一行写下就不改：改内容、只写个删除编号、清空的时候顺手改了别的列，都不行。清空一行、只删图各照各的写法，做过一次就再也不能动。"""
    env.w.upload([note("n1", "甲"), note("n2", "乙")])
    with env.pool.connection() as conn, pytest.raises(psycopg.errors.RaiseException, match="总账（records）的行不许改"):
        conn.execute(f"UPDATE records SET {sql} WHERE ext_id = 'n1'")
    assert env.scalar("SELECT payload->>'text' FROM records WHERE ext_id = 'n1'") == "甲"
    for done in ("image_erased_by = 9", f"{EMPTY}, erased_by = 9"):
        with env.pool.connection() as conn:
            assert conn.execute(f"UPDATE records SET {done} WHERE ext_id = 'n2'").rowcount == 1
        for again in (done, "erased_by = NULL", "image_erased_by = NULL"):
            with env.pool.connection() as conn, pytest.raises(psycopg.errors.RaiseException):
                conn.execute(f"UPDATE records SET {again} WHERE ext_id = 'n2'")


def test_missing_blob_and_bad_batch_are_rejected(env):
    rec = {"source": "iphone:photos", "kind": "photo", "t_event_ms": 1, "payload": {},
           "blobs": [{"sha256": "a" * 64}]}
    with pytest.raises(UploadError) as e:
        env.w.upload([rec])
    assert e.value.status == 409 and e.value.body["missing"] == ["a" * 64]
    assert not e.value.retryable

    with pytest.raises(UploadError) as e:
        env.w.upload([{"source": "x", "kind": "Bad Kind", "t_event_ms": 1}])
    assert e.value.status == 422 and e.value.body["error"] == "bad_batch"

    assert env.scalar("SELECT count(*) FROM records") == 0
    assert env.scalar("SELECT count(*) FROM batches") == 0


def test_tombstone_blocks_reingest(env):
    env.w.upload([note("n1", "第一版")])
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO tombstones (source_id, kind, ext_id) VALUES ('iphone:notes', 'note', 'n1')")
    out = env.w.upload([note("n1", "第二版")])
    assert out["new"] == 0
    assert env.scalar("SELECT count(*) FROM records") == 1


# ───────────── 时间序列 ─────────────

def test_timeseries_every_sample_is_kept(env):
    def hr(ext_id, t, value):
        return {"source": "iphone:health", "kind": "health.sample", "ext_id": ext_id,
                "t_event_ms": ms(t), "payload": {"type": "heart_rate", "value": value, "unit": "count/min"}}

    recs = [
        hr("hr-1", "2026-12-01T08:00:10", 60), hr("hr-2", "2026-12-01T08:20:00", 70),
        hr("hr-3", "2026-12-01T09:05:00", 90),
        {"source": "iphone:usage", "kind": "usage.app", "ext_id": "2026-12-01T08|com.tencent.xin",
         "t_event_ms": ms("2026-12-01T08:00:00"), "t_event_end_ms": ms("2026-12-01T09:00:00"),
         "payload": {"key": "com.tencent.xin", "metrics": {"seconds": 1260, "pickups": 4, "notifications": 12}}},
        {"source": "iphone:location", "kind": "location.track", "ext_id": "trk-1",
         "t_event_ms": ms("2026-12-01T08:00:00"),
         "payload": {"samples": [
             {"t_ms": ms("2026-12-01T08:00:00"), "lat": 51.5, "lon": -0.12, "accuracy_m": 5},
             {"t_ms": ms("2026-12-01T08:00:01"), "lat": 51.5001, "lon": -0.1201, "accuracy_m": 6}]}},
    ]
    env.w.upload(recs)
    env.project()

    series = {s["series"]: s for s in env.r.get("/v1/series")["series"]}
    assert set(series) == {"health.sample.heart_rate", "usage.app.seconds", "usage.app.pickups",
                           "usage.app.notifications", "location.track"}
    assert series["location.track"]["points"] == 2

    hourly = env.r.get("/v1/series/health.sample.heart_rate", bucket="1h", agg="avg",
                       **{"from": "2026-12-01", "to": "2026-12-02"})["points"]
    assert [(p["value"], p["n"]) for p in hourly] == [(65.0, 2), (90.0, 1)]

    usage = env.r.get("/v1/series/usage.app.seconds", key="com.tencent.xin")["points"]
    assert [p["value"] for p in usage] == [1260.0]
    track = env.r.get("/v1/series/location.track")["points"]
    assert [(p["lat"], p["lon"], p["attrs"]["accuracy_m"]) for p in track] == [
        (51.5, -0.12, 5), (51.5001, -0.1201, 6)]

    # 来源修正了一个采样点：新版本替换旧的，不产生重复
    env.w.upload([hr("hr-1", "2026-12-01T08:00:10", 62)])
    env.project()
    assert env.scalar("SELECT count(*) FROM ts_points WHERE series = 'health.sample.heart_rate'") == 3
    hourly = env.r.get("/v1/series/health.sample.heart_rate", bucket="1h", agg="avg")["points"]
    assert hourly[0]["value"] == 66.0


# ───────────── 检索：一个月后找机票 ─────────────

FLIGHT_CN = make_eml(
    "出票成功通知",
    "尊敬的旅客：您预订的航班 CA1234（北京首都 PEK — 伦敦希思罗 LHR）已出票。\n"
    "电子客票号 999-1234567890，订座记录编号 HXYZ12。\n请凭有效证件办理值机，行程单可在官网下载。",
    sender="service@airline.example")
FLIGHT_EN = make_eml(
    "Your e-ticket receipt",
    "Booking reference ABC123. Flight BA038 from London Heathrow to Beijing on 20 Jan 2027.\n"
    "This is your itinerary.", sender="noreply@ba.example")
HOTEL = make_eml("酒店预订确认", "您已成功预订上海外滩酒店，入住日期 12 月 24 日，确认号 77881。")


def test_find_the_flight_ticket_a_month_later(env):
    recs, blobs = [], {}
    for raw in (FLIGHT_CN, FLIGHT_EN, HOTEL):
        rec, b = email_record(env.w, raw)
        recs.append(rec)
        blobs.update(b)
    recs.append(note("chat-1", "下周去上海出差的机票你订了吗？", "2026-12-04T10:00:00"))
    env.w.upload(recs, blobs)
    env.project()

    def titles(**params):
        return [h["title"] for h in env.r.get("/v1/search", mode="keyword", **params)["results"]]

    # 三封确认信里都没有“机票”这两个字：只按字面搜，一封都找不到
    assert titles(q="机票", expand="false", kind="email") == []

    # 同义词 + 按种类和时间筛：两封订票信都找到，酒店那封不混进来
    found = env.r.get("/v1/search", q="机票", kind="email", mode="keyword",
                      **{"from": "2026-12-01", "to": "2027-01-01"})
    assert {h["title"] for h in found["results"]} == {"出票成功通知", "Your e-ticket receipt"}
    assert found["freshness"]["mail:me@example.com"]["last_received"] is not None
    assert titles(q="机票", kind="email", **{"from": "2027-02-01"}) == []

    # 不筛种类时，提到“机票”的聊天也会出现
    assert {h["kind"] for h in env.r.get("/v1/search", q="机票", mode="keyword")["results"]} == {"email", "note"}

    # 精确编号
    assert titles(q="ABC123") == ["Your e-ticket receipt"]
    assert titles(q="CA1234") == ["出票成功通知"]
    assert titles(q="电子客票") == ["出票成功通知"]
    assert titles(q="999-1234567890") == ["出票成功通知"]
    assert titles(q="酒店 上海") == ["酒店预订确认"]

    # 拿着检索结果取回原始邮件，一个字节都不差
    hit = next(h for h in found["results"] if h["title"] == "出票成功通知")
    rec = env.r.get(f"/v1/records/{hit['seq']}")
    assert rec["is_current"] and rec["blobs"][0]["role"] == "original"
    raw = env.http.get(f"/v1/blobs/sha256:{rec['blobs'][0]['sha256']}", headers=env.r.headers).content
    assert raw == FLIGHT_CN


def test_phrase_search_requires_adjacency(env):
    env.w.upload([note("a", "您的订单CA1234已发货"), note("b", "订单号CA1234已发货")])
    env.project()
    hits = env.r.get("/v1/search", q="订单CA1234", expand="false", mode="keyword")["results"]
    assert [h["ext_id"] for h in hits] == ["a"]
    assert {h["ext_id"] for h in env.r.get("/v1/search", q="订单 CA1234", expand="false", mode="keyword")["results"]} == {"a", "b"}


@pytest.mark.parametrize("body, out", [
    ("甲" * 60 + "。JIANG YUAN 的快递" + "乙" * 33 + "关键词" + "丙" * 100, "…JIANG YUAN 的快递" + "乙" * 33 + "关键词" + "丙" * 100),            # 左边切在 JIANG 里
    ("关键词" + "丙" * 160 + "，73 Crossfield Lane，收", "关键词" + "丙" * 160 + "，73 Crossfield Lane…"),
    ("关键词" + "丙" * 160 + "，电话 +44 7911 223344 转", "关键词" + "丙" * 160 + "，电话 +44 7911 223344…"),             # 不切在号码中间的空格上
    ("关键词 " + "word " * 60, "关键词 " + "word " * 35 + "word…"),                                                 # 附近只有单词之间的空格
    ("关键词" + "丙" * 300, "关键词" + "丙" * 177 + "…"),                                                           # 20 字里没有能切的：照旧
])
def test_snippet_does_not_cut_a_name_or_a_number(body, out):
    assert query._snippet(body, ["关键词"]) == out


# ───────────── 事件 ─────────────

def test_structured_event_from_email_markup(env):
    ld = {
        "@context": "http://schema.org", "@type": "FlightReservation", "reservationNumber": "ABC123",
        "underName": {"@type": "Person", "name": "ZHANG SAN"},
        "reservationFor": {
            "@type": "Flight", "flightNumber": "38",
            "airline": {"@type": "Airline", "name": "British Airways", "iataCode": "BA"},
            "departureAirport": {"@type": "Airport", "name": "London Heathrow", "iataCode": "LHR"},
            "departureTime": "2027-01-20T16:30:00+00:00",
            "arrivalAirport": {"@type": "Airport", "iataCode": "PEK"},
            "arrivalTime": "2027-01-21T09:40:00+08:00"}}
    html = ('<html><head><script type="application/ld+json">' + json.dumps(ld) +
            "</script></head><body><p>Thanks for booking</p></body></html>")
    rec, blobs = email_record(env.w, make_eml("Booking confirmation", "Thanks for booking", html=html))
    env.w.upload([rec], blobs)
    env.project()

    events = env.r.get("/v1/events", type="FlightReservation")["events"]
    assert len(events) == 1
    e = events[0]
    assert e["title"] == "BA38 LHR→PEK"
    assert {"ABC123", "BA38"} <= set(e["identifiers"])
    assert e["t_start"].startswith("2027-01-20T16:30")
    assert e["extractor"] == "events_jsonld"
    assert len(env.r.get("/v1/events", id="ABC123")["events"]) == 1
    assert env.r.get(f"/v1/records/{e['record_seq']}")["kind"] == "email"


@pytest.mark.parametrize("departs, lands, t_start, t_end", [
    ("2026-12-26T13:00:00", "2026-12-26T17:30:00", None, None),                                # 机票上印的是机场当地几点，没写时区
    ("26 Dec 2026 13:00", "2026-12-26T17:30:00Z", None, "2026-12-26T17:30:00+00:00"),            # 认不出
    ("2026-12-26", None, None, None),                                                          # 只有哪一天
    (1798290000, "2026-12-26T17:30:00+00:00", None, "2026-12-26T17:30:00+00:00"),                # 不是字
    ("2026-12-26T13:00:00+08:00", "0001-01-01T00:00:00Z", "2026-12-26T05:00:00+00:00", None),    # 没填的
    ({"@type": "DateTime", "@value": "2026-12-26T13:00:00+08:00"}, None, "2026-12-26T05:00:00+00:00", None),
    (None, None, "2026-12-03T21:30:00+00:00", None),                                           # 根本没写：用这封信的时间
])
def test_a_time_without_a_zone_is_not_guessed(env, departs, lands, t_start, t_end):
    """信里写了几点、没写时区：t_start、t_end 空着，原话在 data 里；读得出来，按编号查得到，排在有时间的后面。"""
    def booked(number: str, dep, arr) -> None:
        ld = {"@type": "FlightReservation", "reservationNumber": number, "reservationFor": {
            "@type": "Flight", "flightNumber": "938", "airline": {"iataCode": "CA"}, "departureTime": dep, "arrivalTime": arr}}
        rec, blobs = email_record(env.w, make_eml(f"出票 {number}", "x", message_id=f"<{number}@example.com>",
                                                  html=f'<script type="application/ld+json">{json.dumps(ld)}</script>'))
        env.w.upload([rec], blobs)
    booked("ABC123", departs, lands)
    booked("OLD456", "2020-01-01T00:00:00Z", None)
    env.project()
    e = env.r.get("/v1/events", id="ABC123")["events"][0]
    assert (e["t_start"], e["t_end"]) == (t_start, t_end) and e["data"]["reservationFor"]["departureTime"] == departs
    assert [x["identifiers"][0] for x in env.r.get("/v1/events")["events"]] == (["ABC123", "OLD456"] if t_start else ["OLD456", "ABC123"])
    in_2026 = env.r.get("/v1/events", **{"from": "2026-01-01T00:00:00Z", "to": "2027-01-01T00:00:00Z"})
    assert len(in_2026["events"]) == (1 if t_start else 0) and in_2026["undated"] == (0 if t_start else 1)       # 查不到的有几条，说出来


def test_events_without_a_time_are_counted_when_asked_by_time(env):
    """说不准在不在那段里的才算：对得上种类、编号，没写清几点开始，也不是早就结束了的。没按时间查的，它们都在结果里。"""
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO sources (source_id, device_id) SELECT 'mail:x', min(device_id) FROM devices")
        for i, (typ, a, b) in enumerate([("Flight", None, None), ("Flight", None, "2026-12-26T17:30:00Z"), ("Hotel", None, None), ("Flight", "2026-12-26T01:00:00Z", None)]):
            conn.execute("INSERT INTO events (type, t_start, t_end, title, identifiers, data, source_id, kind, ext_id, record_seq, extractor, extractor_version)"
                         " VALUES (%s, %s, %s, 'x', %s, '{}', 'mail:x', 'email', %s, 1, 'x', 1)", (typ, a, b, [f"N{i}"], str(i)))

    def ask(**q) -> tuple[int, int]:
        r = env.r.get("/v1/events", **{{"a": "from", "b": "to"}.get(k, k): v for k, v in q.items()})
        return len(r["events"]), r["undated"]
    assert ask() == (4, 0) and ask(type="Flight", a="2026-12-26T00:00:00Z", b="2026-12-27T00:00:00Z") == (1, 2)
    assert ask(type="Flight", a="2026-12-27T00:00:00Z", b="2026-12-28T00:00:00Z") == (0, 1)                 # 26 号就到了的那一班不算
    assert ask(a="2026-12-26T00:00:00Z") == (2, 2) and ask(b="2026-12-26T00:00:00Z") == (0, 3)               # 只说了从哪天起：知道到达时间的那一班就在结果里
    assert ask(id="N2", a="2026-12-26T00:00:00Z", b="2026-12-27T00:00:00Z") == (0, 1)


def test_search_says_how_much_is_not_searchable_yet(env):
    """投影器停着、落后着：搜不到不等于没有。差几条、投不出来几条，和结果一起给。"""
    env.w.upload([note("a", "合同放在书房")])
    env.project()
    assert env.r.get("/v1/search", q="合同", mode="keyword")["keyword"] == {"behind": 0, "failed": 0}
    env.w.upload([note("b", "保险单也放在书房"), note("c", "保险单的复印件")])
    r = env.r.get("/v1/search", q="保险单", mode="keyword")
    assert r["results"] == [] and r["keyword"] == {"behind": 2, "failed": 0}
    env.project()
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO projection_errors (name, record_seq, error) SELECT x, min(seq), 'x' FROM records, unnest(ARRAY['search', 'vectors', 'voice_transcripts']) x GROUP BY x")
    r = env.r.get("/v1/search", q="保险单")
    assert len(r["results"]) >= 2 and r["keyword"] == {"behind": 0, "failed": 1} and (r["vector"]["behind"], r["vector"]["failed"]) == (0, 1)


def test_every_list_says_how_much_is_not_in_it_yet(env):
    """片段、总结、事件也一样：投影器没走到的有几条、出错跳过的有几条，和结果一起给。"""
    env.w.upload([note("a", "合同放在书房")])
    env.project()
    env.w.upload([frame("2026-12-22T10:00:00", "Safari", "菜谱", "红烧肉的做法"), CALENDAR])
    lists = (("/v1/segments", "segments"), ("/v1/summaries", "summaries"), ("/v1/events", "events"), ("/v1/series", "series"),
             ("/v1/series/location.track", "points"))
    for path, key in lists:
        r = env.r.get(path, **{"from": "2026-12-22T00:00:00Z", "to": "2026-12-23T00:00:00Z"})
        assert (r[key], r["behind"], r["failed"]) == ([], 2, 0), path
    env.project()
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO projection_errors (name, record_seq, error) SELECT x, min(seq), 'x' FROM records, unnest(ARRAY['screen_segments', 'events_calendar', 'events_jsonld', 'timeseries']) x GROUP BY x")
        conn.execute("UPDATE projections SET cursor_seq = cursor_seq - 1 WHERE name = 'events_jsonld'")          # 两个投影器都往事件里写：看慢的那个，同一条只数一次
    r = {path: env.r.get(path) for path, _ in lists}
    assert [(len(r[path][key]), r[path]["behind"], r[path]["failed"]) for path, key in lists if key != "summaries"] == [(1, 0, 1), (1, 1, 1), (0, 0, 1), (0, 0, 1)]


def test_a_lost_file_sent_again_brings_its_mail_back(env):
    """邮件的原文丢了，那一刻投不出来；同一个文件补传以后，那封信自己又找得到，记下的错也没了。"""
    rec, blobs = email_record(env.w, make_eml("合同到期", "蓝鲸公寓的合同一月到期"))
    env.w.upload([rec], blobs)
    lost = env.ctx.blobs.root / blob_key(rec["ext_id"])
    lost.unlink()
    env.project()
    failed = env.scalar("SELECT json_agg(name) FROM projection_errors")
    assert "search" in failed and env.r.get("/v1/search", q="蓝鲸公寓", mode="keyword")["keyword"] == {"behind": 0, "failed": 1}
    env.project()                                                       # 还没补：不再试，错留着
    assert env.scalar("SELECT json_agg(name) FROM projection_errors") == failed
    env.w.put_blob(blobs[rec["ext_id"]][0], "message/rfc822")
    env.project()
    r = env.r.get("/v1/search", q="蓝鲸公寓", mode="keyword")
    assert len(r["results"]) == 1 and r["keyword"] == {"behind": 0, "failed": 0}
    assert env.scalar("SELECT count(*) FROM projection_errors") == 0


def test_a_wrong_filter_is_an_error_not_nothing(env):
    """起止倒着、种类和来源写错一个字母：说清楚，不给空的，空的看着就像没有这回事。"""
    env.w.upload([note("a", "护照放在蓝色抽屉"), CALENDAR])
    env.project()

    def get(path: str, **q):
        r = env.http.get(path, params={k.strip("_"): v for k, v in q.items()}, headers=env.r.headers)
        return r.status_code, r.json()
    for path in ("/v1/search", "/v1/records", "/v1/segments", "/v1/summaries", "/v1/events", "/v1/series/x"):
        for a, b in (("2026-12-23", "2026-12-22"), ("2026-12-22", "2026-12-22")):
            code, r = get(path, q="护照", from_=a, to=b)
            assert code == 422 and "from 要早于 to" in str(r), path
    for path in ("/v1/search", "/v1/records"):
        code, r = get(path, q="护照", kind="note,notes")
        assert code == 422 and "没有 notes 这一种" in str(r) and "calendar.event" in str(r) and "、note" in str(r), path
        assert get(path, q="护照", kind="note", source="iphone:notes")[0] == 200
    for path in ("/v1/search", "/v1/records", "/v1/segments", "/v1/summaries"):
        code, r = get(path, q="护照", source="iphone:note")
        assert code == 422 and "没有 iphone:note 这个来源" in str(r) and "iphone:calendar、iphone:notes" in str(r), path
    assert get("/v1/search", q="护照", kind="screen.segment,screen.message,voice.transcript,errand.doc")[0] == 200       # 投影器写的几种，还一条都没有也是有这一种
    assert get("/v1/records", kind="screen.segment")[0] == 422                                       # 总账里没有片段
    code, r = get("/v1/events", type="calender")
    assert code == 422 and "没有 calender 这一种" in str(r) and "calendar" in str(r) and get("/v1/events", type="calendar")[0] == 200
    env.w.upload([note("b", "还没整理")])
    code, r = get("/v1/events", type="Flight")
    assert (code, r["events"], r["behind"]) == (200, [], 1)                                     # 还没整理完：说不准有没有这一种


# ───────────── 投影器：重放、出错、向量 ─────────────

def test_replay_rebuilds_the_same_stores(env):
    env.w.upload([note(f"n{i}", f"第 {i} 条笔记 关于机场") for i in range(30)] + [
        {"source": "iphone:health", "kind": "health.sample", "ext_id": f"s{i}",
         "t_event_ms": ms("2026-12-01T08:00:00") + i * 1000, "payload": {"type": "steps", "value": i}}
        for i in range(40)])
    env.project()
    before = (env.scalar("SELECT count(*) FROM search_docs"), env.scalar("SELECT count(*) FROM ts_points"))
    assert before == (30, 40)

    with env.pool.connection() as conn:
        request_replay(conn, "search")
        request_replay(conn, "timeseries")
    done = env.project()
    assert done["search"] == 70 and done["timeseries"] == 70
    after = (env.scalar("SELECT count(*) FROM search_docs"), env.scalar("SELECT count(*) FROM ts_points"))
    assert after == before
    assert all(p["lag"] == 0 for p in env.r.status()["projections"])


def test_one_bad_record_does_not_block_the_rest(env):
    class Boom(SearchProjector):
        name = "boom_search"

        def project(self, ctx, cur, head):
            if head["ext_id"] == "bad":
                raise RuntimeError("boom")
            super().project(ctx, cur, head)

    env.w.upload([note("good1", "甲"), note("bad", "乙"), note("good2", "丙")])
    done = run_all(env.pool, env.ctx, [Boom()])
    assert done == {"boom_search": 3}
    assert env.scalar("SELECT count(*) FROM search_docs") == 2
    assert env.scalar("SELECT error FROM projection_errors WHERE name = 'boom_search'") == "RuntimeError: boom"
    assert env.scalar("SELECT cursor_seq FROM projections WHERE name = 'boom_search'") == 3


def test_vectors_hybrid_and_cache(env):
    text = "苹果手机发布会笔记：新的相机和电池"
    env.w.upload([note("n1", text), note("n2", "周末去爬山"), note("n3", "报税截止日期是一月底")])
    env.project()
    assert env.scalar("SELECT count(*) FROM chunks") == 3

    top = env.r.get("/v1/search", q=text, mode="vector")["results"][0]
    assert top["ext_id"] == "n1" and top["matched"] == ["vector"]
    both = env.r.get("/v1/search", q="发布会")["results"][0]
    assert both["ext_id"] == "n1" and "keyword" in both["matched"]

    # 重放向量存储：算过的向量从缓存取，不再调用模型
    before = env.embedder.texts_embedded
    with env.pool.connection() as conn:
        request_replay(conn, "vectors")
    env.project()
    assert env.embedder.texts_embedded == before
    assert env.scalar("SELECT count(*) FROM chunks") == 3


# ───────────── 状态 ─────────────

def test_every_read_answer_says_how_fresh(env):
    """每个读接口都带“截至某时”，没找到也带。"""
    env.w.upload([
        note("n1", "你好"),
        {"source": "iphone:health", "kind": "health.sample", "ext_id": "hr1",
         "t_event_ms": ms("2026-12-01T08:00:00"), "payload": {"type": "heart_rate", "value": 62}},
    ])
    env.project()
    both = {"iphone:notes", "iphone:health"}

    def fresh(path, **params):
        out = env.r.get(path, **params)["freshness"]
        assert all(v["last_received"] for v in out.values())
        return out

    assert set(fresh("/v1/records", kind="note")) == {"iphone:notes"}
    assert set(fresh("/v1/records", kind="note", **{"from": "2030-01-01"})) == {"iphone:notes"}
    assert set(fresh("/v1/records", source="iphone:health", **{"from": "2030-01-01"})) == {"iphone:health"}
    assert set(fresh("/v1/records")) == both
    assert set(fresh("/v1/segments")) == both              # 还没有屏幕记录：给全部来源
    assert set(fresh("/v1/series")) == both
    assert set(fresh("/v1/series/health.sample.heart_rate", bucket="1h")) == {"iphone:health"}
    assert set(fresh("/v1/events", id="没有的编号")) == both
    assert set(fresh("/v1/search", q="你好", kind="note", mode="keyword")) == {"iphone:notes"}
    assert set(fresh("/v1/search", q="不存在的词", mode="keyword")) == both


def test_what_has_not_happened_yet_is_not_how_fresh(env):
    """日历里以后的事、日期写成 2099 年的一封信：照收，“数据截至”不跟着跑到那一天，之后的数据照样往前推。"""
    last = lambda: env.r.get("/v1/records", source="iphone:notes")["freshness"]["iphone:notes"]["last_event"]      # noqa: E731
    env.w.upload([note("n0", "以后的", "2099-01-01T00:00:00")])
    assert last() is None
    env.w.upload([note("n1", "甲", "2026-12-01T08:00:00"), note("n2", "以后的", "2099-01-02T00:00:00")])
    assert last().startswith("2026-12-01T08:00")
    env.w.upload([note("n3", "乙", "2026-12-02T08:00:00")])
    assert last().startswith("2026-12-02T08:00")


def test_status_shows_freshness_and_lag(env):
    assert env.r.status()["sources"] == []
    env.w.upload([note("n1", "你好")], cursors={"iphone:notes": {"anchor": 42}})

    st = env.w.status()                      # 采集端也能看状态
    src = st["sources"][0]
    assert src["source_id"] == "iphone:notes" and src["record_count"] == 1
    assert src["stale"] is False and st["stale_sources"] == []
    assert {p["name"]: p["lag"] for p in st["projections"]} == {
        "timeseries": 1, "screen_segments": 1, "screen_video": 1, "screen_descriptions": 1, "screen_summaries": 1,
        "voice_transcripts": 1, "search": 1, "name_scan": 1, "events_jsonld": 1, "events_calendar": 1, "gateway_codes": 1, "chat": 1, "vectors": 1,
        "erase_rules": 1}

    env.project()
    assert all(p["lag"] == 0 and p["errors"] == 0 for p in env.r.status()["projections"])

    # 对表：服务器保管着采集端的书签
    ex = env.w.exchange(["iphone:notes", "iphone:health"])["sources"]
    assert ex["iphone:notes"]["cursor"] == {"anchor": 42} and ex["iphone:health"] is None
