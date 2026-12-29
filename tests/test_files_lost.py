"""登记着、文件库里的文件没了（或者大小不对）：不算有，再传一遍就补上；常驻的投影器每天核对一次，数字在 status 里。
真的接口、数据库、ffmpeg，数据是编的。"""

from __future__ import annotations

import hashlib
import logging
import os
from datetime import datetime, timedelta, timezone

import pytest
from conftest import email_record, make_eml, ms, note
from late import Job, settled
from test_erase import fake_screenpipe, image, seqs_by_ext, utc
from test_erase_files import D, lh, older, registered  # noqa: F401（fixture）
from test_erase_screenpipe import three_frames, wipe
from test_erase_unrecorded import A, B, C, segment
from test_screen_descriptions import shot
from test_secretary_upload import T, memo, parts, stored, sweep

from local_helper import erase
from local_helper.blobstore import Offline, blob_key, present
from local_helper.client import UploadError
from local_helper.erase import RulesJob, Scope
from local_helper.projections.registry import REGISTRY
from local_helper.secretary import uploads
from local_helper.secretary.client import ApiError

DATA = "编的一份附件".encode() * 50
SHA = hashlib.sha256(DATA).hexdigest()
NOON = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)


def using(ext_id: str, sha: str = SHA, t: str = "2026-12-01T08:00:00") -> dict:
    return note(ext_id, "带附件", t, blobs=[{"sha256": sha, "role": "original", "mime": "text/plain"}])


def path(env, sha: str = SHA):
    return env.ctx.blobs.root / blob_key(sha)


def held(env, *shas: str) -> dict:
    return env.http.post("/v1/blobs/held", json={"sha256": list(shas)}, headers=env.w.headers).json()


def put(env, data: bytes = DATA):
    return env.http.put(f"/v1/blobs/sha256:{hashlib.sha256(data).hexdigest()}", content=data,
                        headers={**env.w.headers, "Local-Helper-Source": "mac:files"})


BROKEN = {"没了": lambda env, p: p.unlink(), "短了": lambda env, p: os.truncate(p, 10), "空了": lambda env, p: os.truncate(p, 0),
          "长了": lambda env, p: p.write_bytes(DATA + b"x")}


# ───────────── 补回来 ─────────────

@pytest.mark.parametrize("how", BROKEN)
def test_a_lost_file_is_not_there_and_can_be_sent_again(env, how):
    """问有没有：没有；新来的记录用它：整批 409，什么都没存；再传一遍就补上，登记还是一行。"""
    env.w.upload([using("n1")], {SHA: (DATA, "text/plain")})
    assert held(env, SHA) == {"held": [SHA], "missing": []} and put(env).json() == {"status": "exists"}
    BROKEN[how](env, path(env))
    assert held(env, SHA) == {"held": [], "missing": [SHA]}
    with pytest.raises(UploadError) as e:
        env.w.upload([using("n2")])
    assert (e.value.status, e.value.body["error"], e.value.body["missing"]) == (409, "missing_blobs", [SHA])
    assert env.scalar("SELECT count(*) FROM records") == 1
    r = put(env)
    assert (r.status_code, r.json()["status"]) == (201, "stored") and path(env).read_bytes() == DATA
    assert held(env, SHA)["held"] == [SHA] and registered(env) == 1
    assert env.w.upload([using("n2")])["new"] == 1
    assert env.http.get(f"/v1/blobs/sha256:{SHA}", headers=env.r.headers).content == DATA


def test_a_wrong_size_in_the_registry_is_put_right(env):
    """登记的大小不对（文件是好的）：也不算有；再传一遍，登记照传来的改过来，不会一直说没有。"""
    env.w.upload([using("n1")], {SHA: (DATA, "text/plain")})
    with env.pool.connection() as conn:
        conn.execute("UPDATE blobs SET byte_size = 3")
    assert held(env, SHA)["missing"] == [SHA] and put(env).status_code == 201
    assert held(env, SHA)["held"] == [SHA] and env.scalar("SELECT byte_size FROM blobs") == len(DATA)


def test_the_collector_sends_it_again_by_itself(env):
    """采集端照平常的步骤送一批用它的（先问 held）：自己就补上了。"""
    env.w.upload([using("n1")], {SHA: (DATA, "text/plain")})
    path(env).unlink()
    assert env.w.upload([using("n2")], {SHA: (DATA, "text/plain")})["new"] == 1 and path(env).read_bytes() == DATA


def test_a_lost_file_comes_back_through_the_entry(lh, env):      # noqa: F811
    """经入口：问、收记录、分块传都不当它有；传到一半的那一份正是来补它的，每小时的清理不删。"""
    c = lh.client()
    data = os.urandom(3000)
    sha = c.put_file(data, "audio/aac")
    assert c.upload([memo("M-1", sha)])["new"] == 1
    path(env, sha).unlink()
    assert c.held([sha]) == {"held": [], "missing": [sha], "partial": {}}
    with pytest.raises(ApiError) as e:
        c.upload([memo("M-2", sha, T + 120_000)])
    assert (e.value.status, e.value.body["missing"]) == (409, [sha])
    assert c.put_chunk(sha, 0, 3000, data[:1000], "audio/aac") == {"status": "partial", "received": 1000, "size": 3000}
    assert uploads.gc(env.pool, env.ctx.blobs) == (0, 0) and len(parts(env)) == 1
    assert c.held([sha])["partial"] == {sha: 1000}
    assert c.put_chunk(sha, 1000, 3000, data[1000:], "audio/aac")["status"] == "stored"
    assert stored(env, sha) and path(env, sha).read_bytes() == data and parts(env) == []
    assert c.upload([memo("M-2", sha, T + 120_000)])["new"] == 1
    assert uploads.gc(env.pool, env.ctx.blobs) == (0, 0) and env.scalar("SELECT count(*) FROM uploaded") == 0 and stored(env, sha)


def test_half_a_file_someone_else_finished_is_still_dropped(lh, env):      # noqa: F811
    """传到一半的，别人传完了、文件好好的在：那一半照旧删掉。"""
    c = lh.client()
    c.put_chunk(SHA, 0, len(DATA), DATA[:100], "text/plain")
    env.w.put_blob(DATA, "text/plain")
    assert uploads.gc(env.pool, env.ctx.blobs) == (1, 0) and parts(env) == [] and stored(env, SHA)


@pytest.mark.parametrize("erased", [False, True], ids=["没删过", "彻底删过"])
def test_what_was_just_put_back_is_not_swept(env, erased):
    """很久以前登记的、文件没了、也没有记录在用：补回来，从这时起再等一天（彻底删过的一小时），不当成早就没人用的马上删掉。"""
    put(env)
    if erased:
        with env.pool.connection() as conn:
            conn.execute("INSERT INTO erased_blobs (sha256, erase_seq) VALUES (%s, 1)", (SHA,))
    path(env).unlink()
    with env.pool.connection() as conn:
        conn.execute("UPDATE blobs SET created_at = now() - interval '30 days'")
    assert put(env).status_code == 201
    assert sweep(env) == 0 and stored(env, SHA)
    older(env, 2 if erased else 25)
    assert sweep(env) == 1 and not stored(env, SHA)


# ───────────── 读 ─────────────

def test_reading_a_lost_file_says_it_is_gone(env):
    """取文件、取一帧的图（帧自带的、在 MP4 段里的）：404，写明为什么；不是断在半截的 200，也不是 500。"""
    env.w.upload([shot(env, D + "13:00:00", "Claude", "Claude", "自带图的", "blue")])
    env.w.upload([three_frames(env)])
    env.project()
    seqs = [seqs_by_ext(env, "screen.frame")[f"monitor_3-{ms(t)}"] for t in (D + "13:00:00", A)]
    assert [image(env, s).status_code for s in seqs] == [200, 200]
    with env.pool.connection() as conn:
        shas = [r["sha256"] for r in conn.execute("SELECT sha256 FROM blobs")]
    for s in shas:
        path(env, s).unlink()
    for r in [image(env, s) for s in seqs] + [env.http.get(f"/v1/blobs/sha256:{s}", headers=env.r.headers) for s in shas]:
        assert r.status_code == 404 and "文件库里没有" in r.json()["detail"]


# ───────────── 每天核对 ─────────────

def check(env, now: datetime) -> dict:
    """后台活在这一刻跑一遍，返回 status 里最近一次核对的结果。"""
    env.ctx.erase_rules = env.ctx.diary.parent / "删除规则.md"
    RulesJob(env.pool, env.ctx, next(p for p in REGISTRY if p.name == "erase_rules"), clock=lambda: now).step()
    return next(p for p in env.r.status()["projections"] if p["name"] == "erase_rules")["state"]["files_check"]


def test_once_a_day_the_files_are_counted(env, caplog):
    """登记着、不在或大小不对的文件几个，封存的批次文件不在的几个；一天数一次；不是 0 在日志里写一行，只有个数和头几个指纹。"""
    caplog.set_level(logging.INFO)
    other = "编的另一份".encode()
    env.w.upload([using("n1")], {SHA: (DATA, "text/plain")})
    env.w.upload([using("n2", env.w.put_blob(other, "text/plain"))])
    assert check(env, NOON) == {"at": NOON.isoformat(), "files": 0, "batches": 0, "first": []}
    path(env).unlink()
    os.truncate(path(env, hashlib.sha256(other).hexdigest()), 2)
    key = env.scalar("SELECT object_key FROM batches ORDER BY received_at LIMIT 1")
    (env.ctx.blobs.root / key).unlink()
    assert check(env, NOON + timedelta(hours=23))["files"] == 0 and "文件库" not in caplog.text       # 还不到一天
    got = check(env, NOON + timedelta(hours=24))
    first = [*sorted([blob_key(SHA), blob_key(hashlib.sha256(other).hexdigest())]), key]
    assert got == {"at": (NOON + timedelta(hours=24)).isoformat(), "files": 2, "batches": 1, "first": first}
    (line,) = [r for r in caplog.records if "文件库" in r.getMessage()]
    assert line.levelno == logging.ERROR and all(x in line.getMessage() for x in ("2 个", "1 个", *(k.rsplit("/", 1)[1][:12] for k in first))) and SHA not in line.getMessage()
    # 只看不改：登记都还在；补回来以后，下一次就不算了
    assert registered(env) == 2 and put(env).status_code == 201 and put(env, other).status_code == 201
    assert check(env, NOON + timedelta(hours=48)) | {"files": 0, "batches": 1} == check(env, NOON + timedelta(hours=48))


def test_only_the_first_few_are_named(env):
    for i in range(12):
        env.w.put_blob(f"编的第 {i} 份".encode())
    for p in (env.ctx.blobs.root / "blobs").rglob("*"):
        if p.is_file():
            p.unlink()
    got = check(env, NOON)
    assert (got["files"], got["batches"], len(got["first"])) == (12, 0, 5)


def seen_missing(env, monkeypatch, sha: str, then) -> list:
    """核对第一遍看到这个文件以前，做一次 then（它这时没有锁）。"""
    real, did = type(env.ctx.blobs).size, []

    def size(self, key):
        if key == blob_key(sha) and not did:
            did.append(key)
            then()
        return real(self, key)
    monkeypatch.setattr(type(env.ctx.blobs), "size", size)
    return did


def test_a_file_erased_while_counting_is_not_missed(env, monkeypatch):
    """列出来以后、看到它以前，正好被彻底删掉了：不算少了。"""
    env.w.upload([using("n1")], {SHA: (DATA, "text/plain")})
    did = seen_missing(env, monkeypatch, SHA, lambda: wipe_note(env))
    assert check(env, NOON)["files"] == 0 and did and not stored(env, SHA)


def test_a_file_put_back_while_counting_is_not_missed(env, monkeypatch):
    """第一遍看着没了，正好有人把它补回来：不算少了。"""
    env.w.upload([using("n1")], {SHA: (DATA, "text/plain")})
    path(env).unlink()
    real, seen = type(env.ctx.blobs).size, []

    def size(self, key):
        got = real(self, key)
        if key == blob_key(SHA) and not seen:
            seen.append(got)
            monkeypatch.setattr(type(env.ctx.blobs), "size", real)
            assert put(env).status_code == 201
        return got
    monkeypatch.setattr(type(env.ctx.blobs), "size", size)
    assert check(env, NOON)["files"] == 0 and seen == [None]


def test_the_second_look_keeps_erasing_out(env, monkeypatch):
    """看着不对的再看一眼，是拿着收件的锁看的：查过登记、看文件以前，删除插不进来。"""
    env.w.upload([using("n1")], {SHA: (DATA, "text/plain")})
    real, looks, jobs = type(env.ctx.blobs).size, [], []

    def size(self, key):
        if key != blob_key(SHA) or len(looks) > 1:
            return real(self, key)
        looks.append(key)
        if len(looks) == 1:
            return None                                       # 第一遍看花了眼
        jobs.append(Job(wipe_note, env))
        assert not settled(env, jobs[0])                      # 等着锁，没做完
        return real(self, key)
    monkeypatch.setattr(type(env.ctx.blobs), "size", size)
    assert check(env, NOON)["files"] == 0 and len(looks) == 2
    jobs[0].done()
    assert not stored(env, SHA)


def wipe_note(env) -> dict:
    return erase.execute(env.pool, env.ctx.blobs, Scope(utc("2026-12-01T07:59:00"), utc("2026-12-01T08:01:00")), by="测试",
                         screenpipe=fake_screenpipe([]))


def test_a_new_video_waiting_to_be_placed_is_not_missed(env, monkeypatch):
    """删除刚编出来、还等着放进文件库的 MP4：登记了、文件还在 tmp/，不算少了；没放成的写在 files_errors 里。"""
    three_frames(env)
    env.w.upload([segment(env, [(A, "lime"), (B, "red"), (C, "blue")])])
    env.project()
    put_file = type(env.ctx.blobs).put_file
    monkeypatch.setattr(type(env.ctx.blobs), "put_file", lambda *a: (_ for _ in ()).throw(OSError("编的：磁盘满了")))
    wipe(env, fake_screenpipe([]))
    env.project()
    assert env.scalar("SELECT count(*) FROM erase_files WHERE frames IS NOT NULL AND done_at IS NULL") == 1
    assert check(env, NOON)["files"] == 0
    monkeypatch.setattr(type(env.ctx.blobs), "put_file", put_file)
    assert check(env, NOON + timedelta(days=1))["files"] == 0
    assert env.scalar("SELECT count(*) FROM erase_files WHERE done_at IS NULL") == 0



# ───────────── 整个文件库一时读不了：不是少了哪一个 ─────────────

def _unmounted(root):
    """盘没挂上：目录在，里面什么都没有。"""
    root.rename(root.with_name("away"))
    root.mkdir()

    def back():
        root.rmdir()
        root.with_name("away").rename(root)
    return back


def _moved(root):
    root.rename(root.with_name("away"))
    return lambda: root.with_name("away").rename(root)


def _locked(root):
    root.chmod(0)
    return lambda: root.chmod(0o755)


DOWN = {"盘没挂上": _unmounted, "目录没了": _moved, "没有权限": _locked}


@pytest.fixture(params=DOWN)
def down(env, request):
    """让文件库读不了；叫一次返回的那个，又好了。"""
    backs = []

    def go():
        backs.append(DOWN[request.param](env.ctx.blobs.root))
        return lambda: backs.pop()()
    yield go
    for b in backs:
        b()


def test_mail_that_came_while_the_library_was_away_is_found_later(env, down):
    """投影时文件库读不了：不怪那几封信，位置不动，好了接着投。"""
    env.w.upload([note("n1", "先来的一条")])
    env.project()
    was = env.scalar("SELECT cursor_seq FROM projections WHERE name = 'search'")
    rec, blobs = email_record(env.w, make_eml("合同到期", "蓝鲸公寓的合同一月到期"))
    env.w.upload([rec], blobs)
    back = down()
    env.project()
    assert env.scalar("SELECT count(*) FROM projection_errors") == 0
    assert env.scalar("SELECT cursor_seq FROM projections WHERE name = 'search'") == was
    assert "文件库" in env.scalar("SELECT last_error FROM projections WHERE name = 'search'")
    back()
    env.project()
    assert [r["kind"] for r in env.r.get("/v1/search", q="蓝鲸公寓", mode="keyword")["results"]] == ["email"]
    assert env.scalar("SELECT count(*) FROM projections WHERE last_error IS NOT NULL") == 0


def test_a_mail_whose_file_is_gone_does_not_stop_the_rest(env):
    """文件库好好的，就少这一封的原文：错记在它自己上，别的照投。"""
    rec, blobs = email_record(env.w, make_eml("合同到期", "蓝鲸公寓的合同一月到期"))
    env.w.upload([rec, note("n1", "后来的一条")], blobs)
    path(env, rec["ext_id"]).unlink()
    env.project()
    with env.pool.connection() as conn:
        errors = conn.execute("SELECT e.name, r.kind, e.error FROM projection_errors e JOIN records r ON r.seq = e.record_seq ORDER BY 1").fetchall()
    assert {(e["name"], e["kind"]) for e in errors} == {(n, "email") for n in ("events_jsonld", "name_scan", "search", "vectors")}
    assert all(e["error"].startswith("FileNotFoundError") for e in errors)
    assert len(env.r.get("/v1/search", q="后来的一条", mode="keyword")["results"]) == 1


def test_a_library_that_is_away_is_not_an_empty_one(env, down):
    """问有没有：不说“都没有”（那边会把几万个文件重传一遍）；要删的不记成删了。"""
    env.w.upload([using("n1")], {SHA: (DATA, "text/plain")})
    store = env.ctx.blobs
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO erase_files (key, dropping_at) VALUES (%s, now())", (blob_key(SHA),))      # 上次删到一半
        conn.execute("DELETE FROM record_blobs")
        conn.execute("DELETE FROM blobs")
    back = down()
    for ask in (store.has, store.size, store.get_bytes, store.delete):
        with pytest.raises(OSError) as e:
            ask(blob_key(SHA))
        assert not isinstance(e.value, FileNotFoundError) and isinstance(e.value, (Offline, PermissionError))
    with env.pool.connection() as conn:
        assert erase.finish_files(conn, store)
        conn.commit()
        assert conn.execute("SELECT count(*) AS n FROM erase_files WHERE done_at IS NULL").fetchone()["n"] == 1
        conn.execute("INSERT INTO blobs (sha256, byte_size, mime) VALUES (%s, %s, NULL)", (SHA, len(DATA)))
        with pytest.raises(OSError):
            present(conn, store, [SHA])
        conn.execute("DELETE FROM blobs")
    back()
    with env.pool.connection() as conn:
        assert erase.finish_files(conn, store) == [] and not path(env).exists()


def test_one_folder_that_cannot_be_read_does_not_keep_the_other_files(env):
    """要删的几个里有一个在没有权限的文件夹里：记在它自己上，别的照删，tmp/ 照清；好了再删它。"""
    datas = [b"one", b"two", b"three"]
    keys = sorted(blob_key(hashlib.sha256(d).hexdigest()) for d in datas)
    for d in datas:
        put(env, d)
    old = env.ctx.blobs.root / "tmp" / "left"
    old.write_bytes(b"x")
    os.utime(old, (0, 0))
    with env.pool.connection() as conn:
        for k in keys:
            conn.execute("INSERT INTO erase_files (key) VALUES (%s)", (k,))
        conn.execute("DELETE FROM blobs")
    shut = (env.ctx.blobs.root / keys[0]).parent
    shut.chmod(0)
    try:
        with env.pool.connection() as conn:
            assert [k for k, _ in erase.finish_files(conn, env.ctx.blobs)] == [keys[0]]
            assert [r["key"] for r in conn.execute("SELECT key FROM erase_files WHERE done_at IS NULL")] == [keys[0]]
    finally:
        shut.chmod(0o755)
    assert not old.exists() and [(env.ctx.blobs.root / k).exists() for k in keys] == [True, False, False]
    with env.pool.connection() as conn:
        assert erase.finish_files(conn, env.ctx.blobs) == [] and not (env.ctx.blobs.root / keys[0]).exists()
