"""收一批时的检查（docs/protocol.md 第 2、3 节），8090 和 8091 同一套：200 就是每一条都有着落，别的就是什么都没变。
压缩读不完整、有一行不对：整批不收，说得出是哪几行、为什么；同一批再来，回答和第一次一样。"""

from __future__ import annotations

import asyncio
import gzip
import json

import httpx
import pytest
import zstandard
from conftest import ms, note, uid
from fastapi import HTTPException

from local_helper import ingest
from local_helper.api import read_body
from local_helper.client import UploadError, temporary

T = ms("2026-12-01T08:00:00")


def lines(*recs) -> bytes:
    return b"".join((json.dumps(r, ensure_ascii=False) if isinstance(r, dict) else r).encode() + b"\n" for r in recs)


def zst(data: bytes) -> bytes:
    return zstandard.ZstdCompressor().compress(data)


def gz(data: bytes) -> bytes:
    return gzip.compress(data, mtime=0)


def put(env, raw: bytes) -> httpx.Response:
    return env.http.put(f"/v1/batches/sha256:{ingest.sha256_hex(raw)}", content=raw, headers=env.w.headers)


def nothing(env) -> None:
    for t in ("records", "batches", "sources"):
        assert env.scalar(f"SELECT count(*) FROM {t} WHERE NOT device_id LIKE 'dev\\_%%' OR true") == 0, t
    assert not list((env.ctx.blobs.root / "inbox").rglob("*.jsonl*"))


@pytest.mark.parametrize("pack", [bytes, zst, gz])
def test_desktop_requires_header_before_storage(env, pack):
    raw = pack(lines(note("a", "甲")))
    assert ingest.parse_batch(raw, 1 << 20).head is None  # 历史归档仍能读
    r = put(env, raw)
    assert r.status_code == 422 and r.json()["detail"] == "桌面批次缺少批次头"
    nothing(env)
    assert put(env, pack(lines({"local_helper_batch": 1, "created_ms": T}, note("a", "甲")))).status_code == 200


@pytest.mark.parametrize("head, why", [
    ('{"local_helper_batch":1}', "整数创建时间"),
    ('{"local_helper_batch":1,"created_ms":true}', "created_ms 必须是数字"),
    ('{"local_helper_batch":1,"created_ms":%d.5}' % T, "整数创建时间"),
    ('{"local_helper_batch":1,"created_ms":-1}', "整数创建时间"),
    ('\n{"local_helper_batch":1,"created_ms":%d}' % T, "第 2 行：批次头只能出现在第一行"),
], ids=["没写时刻", "布尔", "小数", "负数", "前面有空行"])
def test_a_desktop_header_is_the_first_line_with_a_whole_time(env, head, why):
    """对的那一种，上面一项收下了。"""
    r = put(env, lines(head, note("a", "甲")))
    assert r.status_code == 422 and r.json()["error"] == "bad_batch" and why in r.json()["detail"]
    nothing(env)


# ───────────── 压缩 ─────────────

@pytest.mark.parametrize("pack", [zst, gz])
def test_every_frame_is_read(env, pack):
    """几帧接在一起（gzip 的几个成员也是）：每一帧都读到。"""
    raw = pack(lines({"local_helper_batch": 1, "created_ms": T}, note("a", "甲"))) + pack(b"") + pack(lines(note("b", "乙"), note("c", "丙")))
    r = put(env, raw)
    assert (r.status_code, r.json()["records"], r.json()["new"]) == (200, 3, 3)
    assert env.scalar("SELECT count(*) FROM records") == 3
    # 归档里的也读得全（彻底删除靠它找行）
    (f,) = (env.ctx.blobs.root / "inbox").rglob("*.jsonl.*")
    header, *rows = ingest.batch_lines(f.read_bytes())[1]
    assert header == (lines({"local_helper_batch": 1, "created_ms": T}).rstrip(), None)
    assert [r["ext_id"] for _, r in rows] == list(map(uid, "abc"))


@pytest.mark.parametrize("pack", [zst, gz])
@pytest.mark.parametrize("spoil", [
    lambda one, two: one + two[:-1],                    # 后一帧断在最后一个字节
    lambda one, two: one + two[:6],
    lambda one, two: (one + two)[:len(one) - 2],        # 第一帧就断了
    lambda one, two: one + b"\n",                       # 后面有多余的字节
    lambda one, two: one + b"{\"source\"",
    lambda one, two: one + b"\0\0\0\0",
    lambda one, two: one + two[:3],                     # 只剩半个帧头
    lambda one, two: one[:20] + b"\xff\xff\xff" + one[23:],
], ids=["断尾", "断在头上", "第一帧断", "多一个换行", "多半行", "多几个零", "半个帧头", "中间坏了"])
def test_broken_compression_stores_nothing(env, pack, spoil):
    raw = spoil(pack(lines(note("a", "甲" * 50))), pack(lines(note("b", "乙" * 50))))
    r = put(env, raw)
    assert r.status_code == 422 and r.json()["error"] == "bad_batch"
    nothing(env)


@pytest.mark.parametrize("pack", [zst, gz])
def test_decompressed_size_is_counted_while_reading(env, pack, monkeypatch):
    """解压时边解边数：小小一包解出来很大，超过上限就停，不等全解开。"""
    raw = pack(b" " * 400_000_000)
    made = []
    real = ingest._frames

    def counted(raw):
        for x in real(raw):
            made.append(len(x))
            yield x
    monkeypatch.setattr(ingest, "_frames", counted)
    with pytest.raises(ingest.BatchError, match="解压后太大"):
        ingest.parse_batch(raw, 100_000)
    assert sum(made) < 40_000_000
    assert ingest.parse_batch(pack(lines(note("a", "甲"))), 100_000).records[0]["ext_id"] == uid("a")


@pytest.mark.parametrize("pack", [zst, gz])
def test_unpacked_at_most_four_times_the_limit(pack):
    """解开以后最多是压缩上限的 4 倍（256 MB）：正好 4 倍收，多一个字节不收。"""
    one = lines(note("a", "甲"))
    assert [r["ext_id"] for r in ingest.parse_batch(pack(one + b" " * (400_000 - len(one))), 100_000).records] == [uid("a")]
    with pytest.raises(ingest.BatchError, match="超过 400000 字节"):
        ingest.parse_batch(pack(one + b" " * (400_001 - len(one))), 100_000)


def test_what_this_mac_writes_is_cut_into_batches(env):
    """本机直接写的一大批（一次删除换下来的几千个 MP4 段的新版本）：分成几批封存，每批都在上限以内；一条不少，编号照先后。
    有一条不对，一条都不写。"""
    recs = [{**note(f"n{i}", "编的" * 50), "t_captured_ms": T} for i in range(100)]
    device = env.scalar("SELECT device_id FROM devices WHERE name = '测试设备'")
    with env.pool.connection() as conn:
        with pytest.raises(ingest.BatchError), conn.transaction():
            ingest.append_records(conn, env.ctx.blobs, device, [*recs, {**recs[0], "gone": 1}], 5000)
        assert conn.execute("SELECT count(*) AS n FROM records").fetchone()["n"] == 0
        with conn.transaction():
            seqs = ingest.append_records(conn, env.ctx.blobs, device, recs, 5000)
    assert seqs == sorted(seqs) and [env.scalar("SELECT ext_id FROM records WHERE seq = %s", s) for s in seqs] == [uid(f"n{i}") for i in range(100)]
    with env.pool.connection() as conn:
        batches = conn.execute("SELECT byte_size, record_count, object_key FROM batches").fetchall()
    assert len(batches) > 1 and max(b["byte_size"] for b in batches) <= 5000 and sum(b["record_count"] for b in batches) == 100
    assert all(env.ctx.blobs.has(b["object_key"]) for b in batches)


def test_compressed_size_is_counted_while_reading(env):
    """正文边收边数：超过上限就 413，不等收完。"""
    sent = 0

    async def body():
        nonlocal sent
        for _ in range(200):
            sent += 1
            yield b"\0" * 1000
    with pytest.raises(HTTPException) as e:
        asyncio.run(read_body(body(), 5000))
    assert e.value.status_code == 413 and sent == 6
    assert put(env, b"\0" * (env.http.app.state.settings.max_batch_bytes + 1)).status_code == 413
    nothing(env)


# ───────────── 整批的格式 ─────────────

@pytest.mark.parametrize("raw, why", [
    (lines(note("a", "甲")) + b"{\"source\": \n", "第 2 行：不是合法 JSON"),
    (lines(note("a", "甲")) + b"\xff\xfe\n", "第 2 行"),
    (lines(note("a", "甲"), {"local_helper_batch": 1}), "批次头只能出现在第一行"),
    (lines({"source": "x"}, {"local_helper_batch": 1}, note("a", "甲")), "批次头只能出现在第一行"),
    (lines({"local_helper_batch": 1}, {"local_helper_batch": 1}), "批次头只能出现在第一行"),
    (lines({"local_helper_batch": 2}, note("a", "甲")), "local_helper_batch"),
    (lines({"local_helper_batch": 1, "created_ms": "昨天"}, note("a", "甲")), "created_ms"),
    (lines({"local_helper_batch": 1, "created_ms": 1e300}, note("a", "甲")), "created_ms"),
    (lines({"local_helper_batch": 1, "cursors": ["iphone:notes"]}, note("a", "甲")), "cursors"),
    (lines({"local_helper_batch": 1, "cursors": {"坏 名字": {}}}, note("a", "甲")), "cursors"),
    (lines({"local_helper_batch": 1, "cursors": {"iphone:notes": {"at": "a\0b"}}}, note("a", "甲")), "cursors"),
    (b'{"local_helper_batch": 1, "cursors": {"iphone:notes": {"at": NaN}}}\n' + lines(note("a", "甲")), "cursors"),
    (b'{"local_helper_batch": 1, "cursors": {"iphone:notes": {"at": ' + b"9" * 5000 + b'}}}\n' + lines(note("a", "甲")), "第 1 行：读不了"),
])
def test_a_malformed_batch_stores_nothing(env, raw, why):
    r = put(env, raw)
    assert r.status_code == 422 and r.json()["error"] == "bad_batch"
    assert any(why in f"第 {b['line']} 行：{b['error']}" for b in r.json()["bad"])
    nothing(env)


# ───────────── 一条一条的 ─────────────

SHA = "a" * 64
NUL = chr(0)
BAD = [
    ('{"gone": "false"}', "gone"), ('{"gone": 0}', "gone"), ('{"gone": 1}', "gone"), ('{"gone": null}', "gone"),
    ('{"blobs": {"sha256": "%s"}}' % SHA, "blobs"), ('{"blobs": "x"}', "blobs"), ('{"blobs": 0}', "blobs"), ('{"blobs": null}', "blobs"),
    ('{"blobs": ["%s"]}' % SHA, "blobs"), ('{"blobs": [{"sha256": "%s\\n"}]}' % SHA, "sha256"), ('{"blobs": [{"sha256": 5}]}', "sha256"),
    ('{"blobs": [{"sha256": "%s", "name": 5}]}' % SHA, "name"), ('{"blobs": [{"sha256": "%s", "role": ["original"]}]}' % SHA, "role"),
    ('{"blobs": [{"sha256": "%s", "mime": false}]}' % SHA, "mime"), ('{"blobs": [{"sha256": "%s", "name": "a\\u0000"}]}' % SHA, "\\u0000"),
    ('{"t_event_ms": 1e300}', "t_event_ms"), ('{"t_event_ms": NaN}', "t_event_ms"), ('{"t_event_ms": -Infinity}', "t_event_ms"), ('{"t_event_ms": 1e999}', "t_event_ms"),
    ('{"t_event_ms": %s}' % ("9" * 400), "t_event_ms"), ('{"t_event_ms": %s}' % ("9" * 5000), "读不了"),
    ('{"t_event_ms": 253402300800000}', "t_event_ms"), ('{"t_event_ms": -62135596800000}', "t_event_ms"), ('{"t_event_ms": "1"}', "t_event_ms"), ('{"t_event_ms": true}', "t_event_ms"), ('{"t_event_ms": null}', "t_event_ms"),
    ('{"t_event_end_ms": 1e18}', "t_event_end_ms"), ('{"t_captured_ms": -1e18}', "t_captured_ms"), ('{"t_captured_ms": "x"}', "t_captured_ms"),
    ('{"tz_offset_min": 1.5}', "tz_offset_min"), ('{"tz_offset_min": 1440}', "tz_offset_min"), ('{"tz_offset_min": 99999999999}', "tz_offset_min"), ('{"tz_offset_min": true}', "tz_offset_min"),
    ('{"payload": {"v": NaN}}', "NaN"), ('{"payload": {"v": [1, Infinity]}}', "NaN"), ('{"payload": {"v": 1e999}}', "NaN"),
    ('{"payload": {"text": "a\\u0000b"}}', "\\u0000"), ('{"payload": {"a\\u0000b": 1}}', "\\u0000"), ('{"payload": {"v": [{"x": ["\\u0000"]}]}}', "\\u0000"),
    ('{"payload": {"text": "\\ud800"}}', "代理"), ('{"payload": null}', "payload"), ('{"payload": [1]}', "payload"),
    ('{"payload": {"text": "%s"}}' % ("长" * 200_000), "payload 太大"), ('{"payload": {"v": %s1%s}}' % ("[" * 60_000, "]" * 60_000), "读不了"),
    ('{"ext_id": true}', "ext_id"), ('{"ext_id": {"a": 1}}', "ext_id"), ('{"ext_id": 1.5}', "ext_id"), ('{"ext_id": "a\\u0000"}', "\\u0000"),
    ('{"source": "iphone:notes\\n"}', "source"), ('{"source": 5}', "source"), ('{"kind": "Bad Kind"}', "kind"), ('{"kind": "note\\n"}', "kind"), ('{"kind": null}', "kind"),
    ('{"kind": "chat.message"}', "不收这个来源"), ('{"kind": "gateway.turn"}', "不收这个来源"),
    ('{"kind": "screen.video", "payload": {}}', "frames"), ('{"kind": "screen.video", "payload": {"frames": [{"ext_id": "f", "offset_index": 0}]}}', "original"),
    ('{"kind": "screen.video", "payload": {"frames": [{"ext_id": "f"}]}, "blobs": [{"sha256": "%s"}]}' % SHA, "frames"),
    ('{"kind": "screen.video", "gone": true, "payload": {"frames": [{"ext_id": "f", "offset_index": 0}]}, "blobs": [{"sha256": "%s"}]}' % SHA, "不能带文件"),
    ('{"paylaod": {"text": "丙"}}', "不认得的字段"), ('{"Gone": true}', "不认得的字段"), ('{"\\ud800": 1}', "不认得的字段"),
    ('{"%s": 1}' % ("k" * 5000), "不认得的字段"), ('{"cursors": {"iphone:notes": {}}}', "不认得的字段"),
    ("[1]", "对象"), ("5", "对象"), ("null", "对象"),
]


def spoiled(over: str) -> str:
    """一条好的记录，over 里的键换上去（原样的 JSON 文字：NaN、重数都照写）。不是对象的：整行就是它。"""
    if not over.startswith("{"):
        return over
    base = {"source": "mac:manual", "kind": "owner.note", "ext_id": uid("x"), "t_event_ms": T, "payload": {"text": "乙"}}
    key = over[2:over.index('"', 2)]
    keys = [key] + [k for k in ("payload", "blobs") if f', "{k}": ' in over and key == "kind"]
    rest = json.dumps({k: v for k, v in base.items() if k not in keys}, ensure_ascii=False)
    return rest[:-1] + ", " + over[1:]


@pytest.mark.parametrize("over, why", BAD, ids=[o[:50] for o, _ in BAD])
def test_one_bad_record_stores_nothing_and_is_named(env, over, why):
    """五条里坏一条：指到那一行、说为什么，别的四条也没存、书签没动、批次没登记。去掉它再送：四条都收下。"""
    head = {"local_helper_batch": 1, "created_ms": T}
    good = [note(i, "好的") for i in "abcd"]
    r = put(env, zst(lines(head, *good[:2], spoiled(over), *good[2:])))
    assert r.status_code == 422 and r.json()["error"] == "bad_batch", r.text[:300]
    (bad,) = r.json()["bad"]
    assert bad["line"] == 4 and why in bad["error"] and len(bad["error"]) < 200
    assert r.json()["detail"] == f"第 4 行：{bad['error']}"
    nothing(env)
    assert put(env, zst(lines(head, *good))).json() == {"status": "stored", "records": 4, "new": 4, "same": 0, "refused": 0}
    assert not env.scalar("SELECT cursor FROM sources")


def test_every_bad_line_is_named(env):
    """不是碰到头一条就停：每一条都说出来，最多列前 100 行，总数在 detail 里。"""
    r = put(env, lines(spoiled('{"gone": "false"}'), note("a", "甲"), spoiled('{"kind": 1}'), "{", note("b", "乙"))).json()
    assert [b["line"] for b in r["bad"]] == [1, 3, 4] and r["detail"] == "第 1 行：gone 只能是 true 或 false（一共 3 行不对）"
    r = put(env, lines(*[spoiled('{"gone": "false"}')] * 150)).json()
    assert [b["line"] for b in r["bad"]] == list(range(1, 101)) and "一共 150 行不对" in r["detail"]
    nothing(env)


def test_the_client_says_which_line_was_bad(env):
    """采集端用的 client：抛出来，说得出第几行、为什么；内容不写。再送也没用，不是等一会儿就好的。"""
    with pytest.raises(UploadError, match="422.*第 3 行：gone") as e:                    # 第 1 行是批次头
        env.w.upload([note("a", "甲"), {**note("b", "秘密的话"), "gone": "false"}])
    assert e.value.body["bad"][0]["line"] == 3 and not temporary(e.value) and "秘密的话" not in str(e.value)


def test_as_many_lines_as_allowed(monkeypatch):
    monkeypatch.setattr(ingest, "MAX_LINES", 3)
    ok = lines(note("a", "甲"), note("b", "乙"), note("c", "丙"))
    assert len(ingest.parse_batch(ok, 100_000).records) == len(ingest.parse_batch(ok.rstrip(b"\n"), 100_000).records) == 3
    with pytest.raises(ingest.BatchError, match="最多 3 行"):
        ingest.parse_batch(ok + lines(note("d", "丁")), 100_000)
