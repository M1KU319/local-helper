"""收一批时的检查（docs/protocol.md 第 2、3 节），8090 和 8091 同一套：压缩读不完整的、不是 JSONL 的整批不收；
一条自己有错的只拒那一条，说得出第几行、为什么，别的照收；同一批再来，回答和第一次一样。"""

from __future__ import annotations

import asyncio
import gzip
import json
from contextlib import contextmanager

import httpx
import pytest
import zstandard
from conftest import ms, note
from fastapi import HTTPException
from test_errand import ERRAND
from test_secretary import Lh

from local_helper import ingest
from local_helper.api import read_body
from local_helper.client import UploadError
from local_helper.secretary.client import ApiError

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


# ───────────── 压缩 ─────────────

@pytest.mark.parametrize("pack", [zst, gz])
def test_every_frame_is_read(env, pack):
    """几帧接在一起（gzip 的几个成员也是）：每一帧都读到。"""
    raw = pack(lines(note("a", "甲"))) + pack(b"") + pack(lines(note("b", "乙"), note("c", "丙")))
    r = put(env, raw)
    assert (r.status_code, r.json()["records"], r.json()["new"]) == (200, 3, 3)
    assert env.scalar("SELECT count(*) FROM records") == 3
    # 归档里的也读得全（彻底删除靠它找行）
    (f,) = (env.ctx.blobs.root / "inbox").rglob("*.jsonl.*")
    assert [r["ext_id"] for _, r in ingest.batch_lines(f.read_bytes())[1]] == ["a", "b", "c"]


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
    assert ingest.parse_batch(pack(lines(note("a", "甲"))), 100_000).records[0]["ext_id"] == "a"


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
    (lines(note("a", "甲")) + b"{\"source\": \n", "第 2 行不是合法 JSON"),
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
    (b'{"local_helper_batch": 1, "cursors": {"iphone:notes": {"at": ' + b"9" * 5000 + b'}}}\n' + lines(note("a", "甲")), "批次头"),
])
def test_a_malformed_batch_stores_nothing(env, raw, why):
    r = put(env, raw)
    assert r.status_code == 422 and r.json()["error"] == "bad_batch" and why in r.json()["detail"]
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
    ('{"kind": "chat.message"}', "chat.message"), ('{"kind": "gateway.turn"}', "gateway.turn"),
    ('{"kind": "screen.video", "payload": {}}', "frames"), ('{"kind": "screen.video", "payload": {"frames": [{"ext_id": "f", "offset_index": 0}]}}', "original"),
    ('{"kind": "screen.video", "payload": {"frames": [{"ext_id": "f"}]}, "blobs": [{"sha256": "%s"}]}' % SHA, "frames"),
    ("[1]", "对象"), ("5", "对象"), ("null", "对象"),
]


def spoiled(over: str) -> str:
    """一条好的记录，over 里的键换上去（原样的 JSON 文字：NaN、重数都照写）。不是对象的：整行就是它。"""
    if not over.startswith("{"):
        return over
    base = {"source": "iphone:notes", "kind": "note", "ext_id": "x", "t_event_ms": T, "payload": {"text": "乙"}}
    key = over[2:over.index('"', 2)]
    keys = [key] + [k for k in ("payload", "blobs") if f', "{k}": ' in over and key == "kind"]
    rest = json.dumps({k: v for k, v in base.items() if k not in keys}, ensure_ascii=False)
    return rest[:-1] + ", " + over[1:]


@pytest.mark.parametrize("over, why", BAD, ids=[o[:50] for o, _ in BAD])
def test_one_bad_record_is_refused_and_the_rest_kept(env, over, why):
    """坏的一条夹在中间：说得出第几行、为什么，前后的照收；坏的那条哪儿都不留（归档里也没有）。"""
    raw = lines({"local_helper_batch": 1, "created_ms": T, "cursors": {"iphone:notes": {"n": 3}}}, note("a", "甲"), spoiled(over), note("c", "丙"))
    r = put(env, zst(raw))
    assert r.status_code == 200, r.text[:300]
    out = r.json()
    (bad,) = out.pop("bad")
    assert out == {"status": "stored", "records": 3, "new": 2, "same": 0, "refused": 0}
    assert bad["line"] == 3 and why in bad["error"] and len(bad["error"]) < 200
    assert env.scalar("SELECT string_agg(ext_id, ',' ORDER BY seq) FROM records") == "a,c"
    assert env.scalar("SELECT cursor FROM sources") == {"n": 3}                         # 书签照走：不会再送
    (f,) = (env.ctx.blobs.root / "inbox").rglob("*.jsonl.zst")
    assert [x and x["ext_id"] for _, x in ingest.batch_lines(f.read_bytes())[1]] == [None, "a", "c"]
    assert put(env, zst(raw)).json() == {**out, "status": "duplicate", "bad": [bad]}


def test_good_values_that_look_odd(env):
    """看着怪、其实没错的照收，意思不变。"""
    odd = [{**note("a", "甲"), "gone": False, "blobs": [], "tz_offset_min": -720, "t_event_end_ms": None, "t_captured_ms": 0.5},
           {**note("b", "字面上写着 \\u0000 的一句"), "ext_id": 12},
           {**note("c", ""), "payload": {"v": 1e15, "n": -0.0, "deep": [[[[]]]], "": "空键"}, "t_event_ms": -62100000000000},
           {**note("d", "没有 ext_id"), "ext_id": None}]
    out = env.w.upload(odd)
    assert (out["new"], out["bad"]) == (4, [])
    assert env.scalar("SELECT payload->>'text' FROM records WHERE ext_id = '12'") == "字面上写着 \\u0000 的一句"
    assert env.w.upload(odd)["new"] == 0


def test_all_bad_is_still_an_answer(env):
    """整批没有一条好的：也是收下了（下次不用再送），一条都没存。"""
    r = put(env, lines(spoiled('{"gone": "false"}'), spoiled('{"kind": 1}')))
    assert (r.status_code, r.json()["records"], r.json()["new"], [b["line"] for b in r.json()["bad"]]) == (200, 2, 0, [1, 2])
    assert env.scalar("SELECT count(*) FROM records") == 0


def test_the_client_says_which_line_was_bad(env, caplog):
    """采集端用的 client：有坏的写一行日志（第几行、为什么），不当成全收下了；内容不写。"""
    out = env.w.upload([note("a", "甲"), {**note("b", "秘密的话"), "gone": "false"}])
    assert [b["line"] for b in out["bad"]] == [3]                       # 第 1 行是批次头
    (rec,) = [r for r in caplog.records if r.name == "local_helper.client"]
    assert "第 3 行" in rec.getMessage() and "gone" in rec.getMessage() and "秘密的话" not in rec.getMessage()


def test_local_writers_get_an_error(env):
    """本机进程自己写的（入口、网关、删除）：一条不对就整批报错，它们要拿每一条的编号。"""
    raw = lines(note("a", "甲"), spoiled('{"gone": "false"}'))
    with env.pool.connection() as conn:
        for call in (lambda: ingest.append_batch(conn, env.ctx.blobs, "dev_x", ingest.sha256_hex(raw), raw, 1 << 20, local=True),
                     lambda: ingest.append_records(conn, env.ctx.blobs, "dev_x", [note("a", "甲"), {**note("b", "乙"), "gone": 1}], 1 << 20)):
            with pytest.raises(ingest.BatchError, match="第 2 行：gone"):
                call()
    nothing(env)


# ───────────── 8091 ─────────────

@contextmanager
def phone(env, tmp_path):
    lh = Lh(env, tmp_path)
    try:
        yield lh.client()
    finally:
        lh.stop()


def test_the_phone_entry_uses_the_same_checks(env, tmp_path):
    """8091：同一套检查，行号是第几条。"""
    good = lambda x: {**note(x, x), "t_captured_ms": T}      # noqa: E731
    with phone(env, tmp_path) as c:
        for n, (over, why) in enumerate(BAD):
            try:
                rec = json.loads(spoiled(over))
                json.dumps(rec, ensure_ascii=False).encode()
            except (ValueError, RecursionError):
                continue                                # 参考客户端自己就写不出来
            if len(json.dumps(rec)) > 900_000:
                continue
            out = c.upload([good(f"a{n}"), rec, good(f"c{n}")])
            assert out["new"] == 2 and out["bad"][0]["line"] == 2 and why in out["bad"][0]["error"], over
        for n, (rec, why) in enumerate((({**good("x"), "source": "mac:screen"}, "iphone:"), ({**good("x"), "kind": "audit.asked"}, "audit.asked"),
                         ({**good("x"), "local_helper_batch": 1}, "批次头"), ({"local_helper_batch": 1, "cursors": {"mac:screen": {}}}, "批次头"))):
            out = c.upload([rec, good(f"d{n}")])
            assert out["new"] == 1 and out["bad"][0]["line"] == 1 and why in out["bad"][0]["error"]
        assert env.scalar("SELECT count(*) FROM sources WHERE source_id = 'mac:screen'") == 0
        out = c.upload([{**good("lit"), "payload": {"text": "字面上写着 \\u0000 的一句"}}])          # 反斜杠加 u0000 六个字，不是空字符
        assert (out["new"], out["bad"]) == (1, [])
        with pytest.raises(ApiError) as e:
            c.call("POST", "/v1/batches", {"records": {}})
        assert e.value.status == 422


def test_the_phone_entry_with_a_bad_attachment_does_not_loop(env, tmp_path):
    """附件写坏的一条：以前收下以后才读它，读不了就 500，手机永远重送。"""
    with phone(env, tmp_path) as c:
        for blobs in (["x"], [{"sha256": ["x"]}], {"a": 1}, [None]):
            out = c.upload([{**note("a", "甲"), "t_captured_ms": T}, {**note("b", "乙"), "t_captured_ms": T, "blobs": blobs}])
            assert (out["records"], out["bad"][0]["line"]) == (2, 2)


# ───────────── 同一批再来 ─────────────

def test_the_same_batch_gets_the_same_answer(env, tmp_path):
    """第一次的回答丢了，再送一遍：新的几条、重复几条、拒了几条、哪几行不对，都和第一次一样。"""
    env.w.upload([{**note("old", "一样"), "t_captured_ms": T}])
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO tombstones (source_id, kind, ext_id) VALUES ('iphone:notes', 'note', 'gone')")
    recs = [{**note("old", "一样"), "t_captured_ms": T + 5}, {**note("n1", "新"), "t_captured_ms": T}, {**note("gone", "删过的"), "t_captured_ms": T},
            {**note("n2", "坏"), "gone": "x"}]
    first = put(env, lines(*recs)).json()
    assert first == {"status": "stored", "records": 4, "new": 1, "same": 1, "refused": 1, "bad": [{"line": 4, "error": first["bad"][0]["error"]}]}
    for _ in range(2):
        assert put(env, lines(*recs)).json() == {**first, "status": "duplicate"}
    assert env.scalar("SELECT count(*) FROM records") == 2
    with phone(env, tmp_path) as c:
        one = c.upload(recs)
        assert c.upload(recs) == one and one["records"] == 4 and one["refused"] == 1 and len(one["bad"]) == 1


def test_the_same_local_batch_gets_the_same_seqs(env):
    raw = lines({**note("a", "甲"), "t_captured_ms": T}, {**note("b", "乙"), "t_captured_ms": T}, {**note("a", "甲"), "t_captured_ms": T + 1})
    dev = env.scalar("SELECT device_id FROM devices WHERE name = '测试设备'")
    with env.pool.connection() as conn:
        go = lambda: ingest.append_batch(conn, env.ctx.blobs, dev, ingest.sha256_hex(raw), raw, 1 << 20, local=True)      # noqa: E731
        first = go()
        assert first["seqs"][0] == first["seqs"][2] != first["seqs"][1]
        assert go()["seqs"] == first["seqs"]


def test_missing_files_still_stop_the_whole_batch(env):
    """引用的文件没传：整批 409，一条都不收（传完再送）；坏的那条引用的不算。"""
    recs = [{**note("a", "甲"), "blobs": [{"sha256": SHA}]}, {**note("b", "乙"), "blobs": [{"sha256": "b" * 64}], "gone": "x"}, note("c", "丙")]
    with pytest.raises(UploadError) as e:
        env.w.upload(recs)
    assert (e.value.status, e.value.body["missing"]) == (409, [SHA])
    nothing(env)


def test_an_errand_step_the_ledger_refuses_stops_the_errand(env, tmp_path, monkeypatch):
    """办事的关卡：有一条没收（写坏了），当成没记进去，这一步不做；不当成送到了。"""
    monkeypatch.setenv("ERRAND_RUN", str(tmp_path))
    monkeypatch.syspath_prepend(str(ERRAND))
    import gate
    monkeypatch.setattr(gate, "RUN", tmp_path)
    monkeypatch.setattr(gate.httpx, "Client", lambda **kw: env.http)
    monkeypatch.setenv("LOCAL_HELPER_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("LOCAL_HELPER_TOKEN", env.w.headers["Authorization"].removeprefix("Bearer "))
    step = {"source": "mac:errand", "kind": "errand.said", "ext_id": "r/1", "t_event_ms": T, "payload": {"said": "编的"}}
    (tmp_path / "ledger.jsonl").write_text(json.dumps(step) + "\n" + json.dumps({**step, "ext_id": "r/2", "payload": {"said": "a\0b"}}) + "\n")
    with pytest.raises(gate.Unsent, match="第|payload|写坏"):
        gate.post()
    assert not (tmp_path / "sent.json").exists()


def test_as_many_lines_as_allowed(monkeypatch):
    monkeypatch.setattr(ingest, "MAX_LINES", 3)
    ok = lines(note("a", "甲"), note("b", "乙"), note("c", "丙"))
    assert len(ingest.parse_batch(ok, 100_000).records) == len(ingest.parse_batch(ok.rstrip(b"\n"), 100_000).records) == 3
    with pytest.raises(ingest.BatchError, match="最多 3 行"):
        ingest.parse_batch(ok + lines(note("d", "丁")), 100_000)
