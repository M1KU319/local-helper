"""手机经入口传文件（docs/秘书接口.md 第 3.7 节）和带文件的记录（第 3.6 节）：分块传、断了接着传、指纹对不上、
别的设备接不了、已有的不用再传、批次引用没传全的回 409、落在删除时间窗里的被拒收、文件扫掉。
真的 uvicorn + 真的数据库 + 参考客户端（走真的加密层）。录音是 ffmpeg 生成的正弦波，记录全是编的。"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest
from test_secretary import Lh, revoke

from local_helper import erase
from local_helper.blobstore import blob_key
from local_helper.secretary import uploads
from local_helper.secretary.client import ApiError

VECTOR = json.loads((Path(__file__).parent / "vectors" / "upload-python.json").read_text())
T = 1_796_700_000_000


@pytest.fixture()
def lh(env, tmp_path):
    h = Lh(env, tmp_path)
    yield h
    h.stop()


def memo(ext_id: str, sha: str, t: int = T, **payload) -> dict:
    return {"source": "iphone:voice", "kind": "voice.memo", "ext_id": ext_id, "t_event_ms": t, "t_event_end_ms": t + 60_000,
            "t_captured_ms": t + 61_000, "payload": {"duration_s": 60, "stop": "user", **payload},
            "blobs": [{"sha256": sha, "role": "original", "mime": "audio/aac", "name": f"{ext_id}.aac"}]}


def stored(env, sha: str) -> bool:
    return env.ctx.blobs.has(blob_key(sha)) and bool(env.scalar("SELECT count(*) FROM blobs WHERE sha256 = %s", sha))


def parts(env) -> list[str]:
    return sorted(p.name for p in Path(env.ctx.blobs.tmp_dir()).glob("upload-*"))


def exchange(c, req: dict) -> dict:
    """发一个信封，拿回状态行的 status 和第二行的对象。"""
    with c.request(req["method"], req["path"], req["body"]) as a:
        lines = list(a.lines())
    return {"status": lines[0]["status"], "body": lines[1]}


def test_the_vector(lh, env):
    """tests/vectors/upload-python.json 里的请求原样发给入口，回答逐条对上；文件进了文件库，字节一样。"""
    c = lh.client()
    for step in VECTOR["steps"]:
        got = exchange(c, step["request"])
        if step["response"] is not None:             # null：回答丢了（请求照样到了）
            assert got == step["response"], step["note"]
    f = VECTOR["file"]
    assert env.ctx.blobs.get_bytes(blob_key(f["sha256"])) == base64.b64decode(f["base64"])
    assert env.scalar("SELECT mime FROM blobs WHERE sha256 = %s", f["sha256"]) == f["mime"] == "audio/aac"
    assert env.scalar("SELECT count(*) FROM uploads") == 0 and parts(env) == []
    rb = env.scalar("SELECT json_agg(rb) FROM record_blobs rb")
    assert [(x["sha256"], x["role"], x["mime"]) for x in rb] == [(f["sha256"], "original", "audio/aac")]


def test_a_big_file_in_chunks(lh, env):
    c = lh.client()
    data = os.urandom(uploads.CHUNK * 2 + 12_345)
    sha = c.put_file(data, "audio/mp4")
    assert stored(env, sha) and env.ctx.blobs.get_bytes(blob_key(sha)) == data
    assert env.scalar("SELECT byte_size FROM blobs WHERE sha256 = %s", sha) == len(data)
    assert parts(env) == [] and env.scalar("SELECT count(*) FROM uploads") == 0
    # 已经有了：先问 held 就知道，不用再传；硬要 PUT 也只回 exists
    assert c.held([sha]) == {"held": [sha], "missing": [], "partial": {}}
    assert c.put_chunk(sha, 0, len(data), data[:100], "audio/mp4") == {"status": "exists"}


def test_resume_after_a_break(lh, env, tmp_path):
    """传了一块断了（入口也重启过）：问 held 拿到收到哪儿，接着传完。临时文件里多出来、没记下的一截不算。"""
    c = lh.client()
    data = os.urandom(3000)
    sha = hashlib.sha256(data).hexdigest()
    assert c.put_chunk(sha, 0, 3000, data[:1000], "audio/mp4") == {"status": "partial", "received": 1000, "size": 3000}
    (part,) = Path(env.ctx.blobs.tmp_dir()).glob("upload-*")
    with open(part, "ab") as f:                      # 写进去了、没来得及记下（进程在这儿死了）
        f.write(b"garbage")
    lh.stop()
    again = Lh(env, tmp_path)                         # 同一个库、同一套钥匙：配过的设备照样能连
    try:
        c.url = again.url
        assert c.held([sha])["partial"] == {sha: 1000}
        assert c.put_file(data, "audio/mp4") == sha
    finally:
        again.stop()
    assert env.ctx.blobs.get_bytes(blob_key(sha)) == data


def test_hash_mismatch_throws_the_whole_file_away(lh, env):
    c = lh.client()
    data = os.urandom(2000)
    sha = hashlib.sha256(b"something else").hexdigest()
    c.put_chunk(sha, 0, 2000, data[:1000])
    with pytest.raises(ApiError) as e:
        c.put_chunk(sha, 1000, 2000, data[1000:])
    assert (e.value.status, e.value.body["error"], e.value.body["actual"]) == (
        422, "hash_mismatch", hashlib.sha256(data).hexdigest())
    assert not stored(env, sha) and parts(env) == [] and env.scalar("SELECT count(*) FROM uploads") == 0
    assert c.held([sha]) == {"held": [], "missing": [sha], "partial": {}}       # 从头再传


def test_another_device_cannot_continue(lh, env):
    """iPhone 传到一半：Mac 版 App 看不到它的进度、接不上，只能自己从头传；谁先传完算谁的，另一份扔掉。"""
    phone, mac = lh.client(), lh.client("macos", "Mac mini")
    data = os.urandom(3000)
    sha = hashlib.sha256(data).hexdigest()
    phone.put_chunk(sha, 0, 3000, data[:1000])
    assert mac.held([sha]) == {"held": [], "missing": [sha], "partial": {}}
    with pytest.raises(ApiError) as e:
        mac.put_chunk(sha, 1000, 3000, data[1000:2000])
    assert (e.value.status, e.value.body["error"], e.value.body["received"]) == (409, "offset_mismatch", 0)
    assert mac.put_file(data, chunk=1500) == sha and stored(env, sha)
    assert phone.put_chunk(sha, 1000, 3000, data[1000:2000]) == {"status": "exists"}
    assert parts(env) == [] and env.scalar("SELECT count(*) FROM uploads") == 0


def test_bad_chunks(lh, env):
    c = lh.client()
    sha = "a" * 64
    cases = [
        ({"offset": 0, "size": uploads.MAX_FILE + 1, "data": "AAAA"}, 413, "too_large"),
        ({"offset": 0, "size": uploads.CHUNK + 3, "data": base64.b64encode(bytes(uploads.CHUNK + 3)).decode()}, 413,
         "too_large"),
        ({"offset": 0, "size": 10, "data": "不是base64"}, 400, "bad_request"),
        ({"offset": 0, "size": 10, "data": ""}, 400, "bad_request"),
        ({"offset": 8, "size": 10, "data": "AAAA"}, 400, "bad_request"),           # 3 字节，超过 size
        ({"offset": 0, "size": 10, "data": "AAAA", "x": 1}, 400, "bad_request"),
        ({"offset": "0", "size": 10, "data": "AAAA"}, 400, "bad_request"),
        ({"offset": 0, "size": 10, "data": "AAAA", "source": None}, 400, "bad_request"),
        ({"offset": 0, "size": 10, "data": "AAAA", "source": "mac:screen"}, 400, "bad_request"),   # 只收手机的来源
    ]
    for body, status, error in cases:
        with pytest.raises(ApiError) as e:
            c.call("PUT", f"/v1/blobs/sha256:{sha}", {"source": "iphone:voice", **body})
        assert (e.value.status, e.value.body["error"]) == (status, error), body
    c.put_chunk(sha, 0, 10, b"123", "audio/mp4")
    with pytest.raises(ApiError) as e:                # 同一个文件，size 和第一块说的不一样
        c.put_chunk(sha, 3, 11, b"456", "audio/mp4")
    assert e.value.status == 400
    for shas in (["A" * 64], ["a" * 63], "x", ["a" * 64] * (uploads.MAX_HELD + 1)):
        with pytest.raises(ApiError) as e:
            c.held(shas)
        assert e.value.status == 400
    with pytest.raises(ApiError) as e:                # 大写的指纹：没有这个接口
        c.call("PUT", f"/v1/blobs/sha256:{'A' * 64}", {"offset": 0, "size": 1, "data": "AA=="})
    assert e.value.status == 404


def test_batch_with_files(lh, env):
    """带文件的记录：文件没传全回 409 missing_blobs，什么都不收；传完再送就收。有 transcript 的按字搜得到，没有的不进检索。"""
    c = lh.client()
    a, b = os.urandom(5000), os.urandom(4000)
    sa, sb = hashlib.sha256(a).hexdigest(), hashlib.sha256(b).hexdigest()
    c.put_file(a, "audio/mp4")
    recs = [memo("M-1", sa, transcript="编的：周五记得交水电费"), memo("M-2", sb, T + 120_000)]
    with pytest.raises(ApiError) as e:
        c.upload(recs)
    assert (e.value.status, e.value.body["error"], e.value.body["missing"]) == (409, "missing_blobs", [sb])
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'voice.memo'") == 0
    c.put_file(b, "audio/mp4")
    assert c.upload(recs) == {"records": 2, "new": 2, "same": 0, "refused": 0}
    env.project()
    hits = env.r.get("/v1/search", q="水电费", mode="keyword")["results"]
    assert [(h["kind"], h["ext_id"]) for h in hits] == [("voice.memo", "M-1")]
    assert env.scalar("SELECT count(DISTINCT ext_id) FROM search_docs WHERE kind = 'voice.memo'") == 1
    # 8090 那边取得回原始文件
    got = env.http.get(f"/v1/blobs/sha256:{sa}", headers=env.r.headers)
    assert got.status_code == 200 and got.content == a


def test_erased_window_refuses_the_memo_and_sweeps_the_file(lh, env):
    """本人删过的时间窗：后来才传上来的落在窗里的备忘拒收，它的录音从文件库里扫掉。"""
    c = lh.client()
    t0 = datetime.fromtimestamp(T / 1000 - 600, timezone.utc)
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(t0, datetime.fromtimestamp(T / 1000 + 600, timezone.utc),
                                                       source="iphone:voice"), by="测试", screenpipe=None)
    data = os.urandom(3000)
    sha = c.put_file(data, "audio/mp4")
    assert stored(env, sha)
    assert c.upload([memo("M-9", sha)]) == {"records": 1, "new": 0, "same": 0, "refused": 1}
    assert not env.ctx.blobs.has(blob_key(sha))
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'voice.memo' AND erased_by IS NULL") == 0
    # 窗外的照收
    other = os.urandom(3000)
    s2 = c.put_file(other, "audio/mp4")
    assert c.upload([memo("M-10", s2, T + 3_600_000)]) == {"records": 1, "new": 1, "same": 0, "refused": 0}
    assert stored(env, s2)


def test_half_uploaded_files_are_cleaned_up(lh, env):
    c = lh.client()
    data = os.urandom(3000)
    sha = hashlib.sha256(data).hexdigest()
    c.put_chunk(sha, 0, 3000, data[:1000])
    assert uploads.gc(env.pool, env.ctx.blobs) == (0, 0)
    with env.pool.connection() as conn:
        conn.execute("UPDATE uploads SET updated_at = now() - interval '25 hours'")
    assert uploads.gc(env.pool, env.ctx.blobs) == (1, 0)
    assert parts(env) == [] and c.held([sha])["partial"] == {}
    with pytest.raises(ApiError) as e:               # 接着传接不上了：从头来
        c.put_chunk(sha, 1000, 3000, data[1000:2000])
    assert e.value.body["received"] == 0


def test_part_file_lost_or_short(lh, env):
    """临时文件没了、或者比记下的短：收到多少退回到它的实际长度，held 和 409 都照它说，接着传能传完。"""
    c = lh.client()
    data = os.urandom(3000)
    sha = hashlib.sha256(data).hexdigest()
    c.put_chunk(sha, 0, 3000, data[:2000], "audio/mp4")
    (part,) = Path(env.ctx.blobs.tmp_dir()).glob("upload-*")
    with open(part, "r+b") as f:
        f.truncate(1500)
    assert c.held([sha])["partial"] == {sha: 1500}
    part.unlink()
    with pytest.raises(ApiError) as e:
        c.put_chunk(sha, 1500, 3000, data[1500:], "audio/mp4")
    assert (e.value.status, e.value.body["error"], e.value.body["received"]) == (409, "offset_mismatch", 0)
    assert c.held([sha])["partial"] == {}
    assert c.put_file(data, "audio/mp4") == sha and env.ctx.blobs.get_bytes(blob_key(sha)) == data


def test_registering_failed_after_the_file_moved(lh, env, monkeypatch):
    """最后一块：文件已经放进文件库，登记那一步失败（500）。记录退回、临时文件已经移走：
    下一块回 409、从 0 接着，重传完照常登记。"""
    import local_helper.ingest as ingest
    real, calls = ingest.register_blob, []

    def broken(*a, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("编的：数据库那一下断了")
        return real(*a, **kw)
    monkeypatch.setattr(ingest, "register_blob", broken)
    c = lh.client()
    data = os.urandom(3000)
    sha = hashlib.sha256(data).hexdigest()
    c.put_chunk(sha, 0, 3000, data[:2000], "audio/mp4")
    with pytest.raises(ApiError) as e:
        c.put_chunk(sha, 2000, 3000, data[2000:], "audio/mp4")
    assert e.value.status == 500
    assert env.ctx.blobs.has(blob_key(sha)) and not env.scalar("SELECT count(*) FROM blobs WHERE sha256 = %s", sha)
    assert env.scalar("SELECT received FROM uploads WHERE sha256 = %s", sha) == 2000 and parts(env) == []
    assert c.held([sha]) == {"held": [], "missing": [sha], "partial": {}}
    assert c.put_file(data, "audio/mp4") == sha
    assert stored(env, sha) and env.ctx.blobs.get_bytes(blob_key(sha)) == data
    assert c.upload([memo("M-1", sha)])["new"] == 1


def sweep(env) -> int:
    """常驻的投影器每分钟那一遍：没有记录用的文件删掉。返回几个。"""
    with env.pool.connection() as conn:
        keys = erase.sweep_unused(conn)
        assert erase.finish_files(conn, env.ctx.blobs) == []
    return len(keys)


def a_day_later(env) -> None:
    with env.pool.connection() as conn:
        conn.execute("UPDATE blobs SET created_at = created_at - interval '25 hours'")


def test_unused_files_are_deleted_after_a_day(lh, env):
    """传完一天还没有记录引用的：从文件库里删掉，连登记，经入口传的、8090 传的都一样。有记录引用的、别的记录在用的：不动。"""
    c = lh.client()
    lonely, used, shared = os.urandom(3000), os.urandom(3000), os.urandom(3000)
    s_lonely, s_used, s_shared = (c.put_file(x, "audio/mp4") for x in (lonely, used, shared))
    assert c.upload([memo("M-1", s_used)])["new"] == 1
    assert env.scalar("SELECT count(*) FROM uploaded") == 2            # 引用到了的那个不再管
    other = os.urandom(3000)
    s_other = env.w.put_blob(other, "audio/mp4")                         # 8090 传的，也没有记录
    env.w.upload([{**memo("M-2", s_shared), "source": "iphone:notes", "kind": "note", "payload": {"text": "编的"}}])
    assert sweep(env) == 0                                               # 还不到一天
    a_day_later(env)
    assert sweep(env) == 2
    for s in (s_lonely, s_other):
        assert not env.ctx.blobs.has(blob_key(s)) and not env.scalar("SELECT count(*) FROM blobs WHERE sha256 = %s", s)
    assert stored(env, s_used) and stored(env, s_shared)
    assert uploads.gc(env.pool, env.ctx.blobs) == (0, 0) and env.scalar("SELECT count(*) FROM uploaded") == 0
    # 记录后来才到：409，传一遍再送
    with pytest.raises(ApiError) as e:
        c.upload([memo("M-3", s_lonely)])
    assert (e.value.status, e.value.body["missing"]) == (409, [s_lonely])
    c.put_file(lonely, "audio/mp4")
    assert c.upload([memo("M-3", s_lonely)])["new"] == 1


def test_unused_file_stays_when_the_commit_fails(lh, env):
    """传完没人用的：去掉登记的事务提交失败时，文件还在、登记也还在（held 照实说有），下次再清。先提交、后删文件。"""
    import psycopg
    c = lh.client()
    sha = c.put_file(os.urandom(3000), "audio/mp4")
    a_day_later(env)
    with env.pool.connection() as conn:          # 提交的时候才报错（延到提交时检查的触发器），只在这个测试里
        conn.execute("CREATE FUNCTION fail_at_commit() RETURNS trigger LANGUAGE plpgsql AS"
                     " $$ BEGIN RAISE EXCEPTION '提交失败'; END $$")
        conn.execute("CREATE CONSTRAINT TRIGGER fail_at_commit AFTER DELETE ON blobs DEFERRABLE INITIALLY DEFERRED"
                     " FOR EACH ROW EXECUTE FUNCTION fail_at_commit()")
    try:
        with pytest.raises(psycopg.errors.RaiseException):
            sweep(env)
        assert stored(env, sha) and env.scalar("SELECT count(*) FROM uploaded") == 1
    finally:
        with env.pool.connection() as conn:
            conn.execute("DROP TRIGGER fail_at_commit ON blobs")
            conn.execute("DROP FUNCTION fail_at_commit()")
    assert sweep(env) == 1 and not stored(env, sha)


def test_revoking_a_device_cleans_up_its_files(lh, env):
    """吊销设备：它传到一半的、传完还没有记录引用的马上删掉；它传完、有记录引用的和别的设备的不动。"""
    from local_helper.secretary import cli
    phone, mac = lh.client(), lh.client("macos", "Mac mini")
    half, lonely, used, macs = (os.urandom(3000) for _ in range(4))
    s_half = hashlib.sha256(half).hexdigest()
    phone.put_chunk(s_half, 0, 3000, half[:1000])
    s_lonely, s_used = phone.put_file(lonely), phone.put_file(used)
    phone.upload([memo("M-1", s_used)])
    s_mac = mac.put_file(macs)
    revoke(env, phone.device_id)
    lh.wait(lambda: not env.ctx.blobs.has(blob_key(s_lonely)))
    assert parts(env) == [] and env.scalar("SELECT count(*) FROM uploads") == 0
    assert stored(env, s_used) and stored(env, s_mac)
    assert env.scalar("SELECT device_id FROM uploaded") == mac.device_id
