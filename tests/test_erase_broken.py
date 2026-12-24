"""坏了、解不开的 MP4 段挡不住删除（local_helper/erase.py 的 Encoder、_videos，video.unreadable）：换不了黑，整段删，别的段照常。
看不出文件有坏的（编码器没起来、没做完）：什么都不动，报错，再来一次。真的接口、数据库、ffmpeg，数据是编的。"""

from __future__ import annotations

import subprocess
from dataclasses import replace
from types import SimpleNamespace

import pytest
from conftest import note
from late import Job, stop
from test_batch_checks import lines
from test_erase import image
from test_erase_encode import another_app, frames, temporary
from test_erase_unrecorded import A, B, C, D, MP4, pictures, segment, wipe
from test_screen_descriptions import Clock, shot

from local_helper import erase, ingest
from local_helper import video as videos
from local_helper.blobstore import blob_key
from local_helper.client import UploadError
from local_helper.projections.registry import REGISTRY

F, G = D + "14:10:00", D + "14:11:00"


def garbage(mp4: bytes) -> bytes:
    return b"not an mp4"


def cut(mp4: bytes) -> bytes:
    """写到一半断了：头还在，数得出几帧，最后一块画面只有一半。"""
    return mp4[:mp4.rindex(b"mdat") + 4 + (len(mp4) - mp4.rindex(b"mdat")) // 3]


def cut_head(mp4: bytes) -> bytes:
    """头写到一半就断了。"""
    return mp4[:mp4.index(b"stsd") + 60]


def header_only(mp4: bytes) -> bytes:
    """只写了个头就断了。"""
    return mp4[:mp4.index(b"moof") - 4]


def spoil(env, seg: dict, how=garbage) -> dict:
    """这一段的文件换成坏的。好的那一份从文件库里拿掉（不让它混进 pictures）。"""
    b = seg["blobs"][0]
    good = b["sha256"]
    b["sha256"] = env.w.put_blob(how(MP4[good]), "video/mp4")
    with env.pool.connection() as conn:
        conn.execute("DELETE FROM blobs WHERE sha256 = %s", (good,))
    env.ctx.blobs.delete(blob_key(good))
    return seg


def two(env, how=None) -> str:
    """两段，各有微信的一帧：第一段（how 有值的）坏了，第二段好的。返回第一段的文件的 key。"""
    one, other = segment(env, [(A, "lime"), (B, "red"), (C, "blue")]), segment(env, [(F, "yellow"), (G, "red")])
    if how:
        spoil(env, one, how)
    env.w.upload([*frames(env), shot(env, F, "Claude", "Claude", "公开三"), shot(env, G, "WeChat", "小王", "宝塔镇河妖"), one, other])
    env.project()
    return blob_key(one["blobs"][0]["sha256"])


def segment_is_gone(env, key: str) -> None:
    """坏的那一段各版都清空了、文件和登记都没了，没有剩下的临时文件；它里面别的 App 的帧，字还在，图取不到。"""
    assert not env.ctx.blobs.has(key) and temporary(env) == []
    assert env.scalar("SELECT count(*) FROM blobs WHERE sha256 = %s", (key.rsplit("/", 1)[1],)) == 0
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'screen.video' AND erased_by IS NULL AND t_event < '2026-12-08T14:05Z'") == 0
    seq = env.scalar("SELECT seq FROM records WHERE kind = 'screen.frame' AND payload->>'text' = '公开一' AND erased_by IS NULL")
    assert seq and image(env, seq).status_code == 404


def fail(*args) -> bytes:
    return subprocess.run(["false"], check=True).stdout


@pytest.mark.parametrize("how, bad", [(garbage, True), (cut, True), (cut_head, True), (header_only, True), (lambda m: b"", True), (lambda m: m, False)],
                         ids=["不是MP4", "断了一半", "头断了一半", "只有头", "空的", "好的"])
def test_only_a_file_that_cannot_be_decoded_is_broken(env, monkeypatch, tmp_path, how, bad):
    """文件坏没坏只听解码的；ffmpeg、ffprobe 自己起不来、被停掉、两分钟没做完：哪一种文件都不算坏。"""
    seg = segment(env, [(A, "lime"), (B, "red"), (C, "blue")])
    data = how(MP4[seg["blobs"][0]["sha256"]])
    assert videos.unreadable(data) is bad
    for script in ("exit 1", "kill -9 $$", "exec sleep 5"):
        for name in ("ffmpeg", "ffprobe"):
            (tmp_path / name).write_text(f"#!/bin/sh\n{script}\n")
            (tmp_path / name).chmod(0o755)
        with monkeypatch.context() as m:
            m.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
            m.setattr(videos, "LIMIT", 0.5)
            assert videos.unreadable(data) is False


@pytest.mark.parametrize("how", [garbage, cut, cut_head, header_only], ids=["不是MP4", "断了一半", "头断了一半", "只有头"])
def test_a_broken_segment_does_not_stop_an_erase(env, how):
    """窗里碰到坏段的一帧：删得成，坏段整段没了，好的那一段照常只换黑那一帧。预演不编码，认不出坏的。"""
    key = two(env, how)
    scope = erase.Scope(erase.local_time(D + "14:00:00+00:00"), erase.local_time(D + "14:20:00+00:00"), app="WeChat")
    with env.pool.connection() as conn:
        assert erase.report(erase.plan(conn, scope, env.ctx.blobs))["videos"] == {"reencoded": 2, "erased": 0, "broken": 0, "frames_blacked": 2}
    rep = wipe(env, "14:00:00", "14:20:00", app="WeChat")
    assert rep["videos"] == {"reencoded": 1, "erased": 1, "broken": 1, "frames_blacked": 2} and rep["errors"] == []
    assert "坏了、解不开的 MP4 1 段" in erase.text(rep)
    assert pictures(env) == [["yellow", "black"]]
    segment_is_gone(env, key)
    assert env.scalar("SELECT count(*) FROM records WHERE payload->>'app' = 'WeChat'") == 0


def rules(env, clock: Clock):
    env.ctx.erase_rules = env.ctx.diary.parent / "删除规则.md"
    env.ctx.erase_rules.write_text("## 只删图\n- WeChat：过 1 天删图\n")
    job = erase.RulesJob(env.pool, env.ctx, next(p for p in REGISTRY if p.name == "erase_rules"), clock=clock)
    return job, lambda: next(x for x in env.r.status()["projections"] if x["name"] == "erase_rules")["state"]


def test_a_broken_segment_does_not_stop_the_rules(env):
    """照规则只删图：坏段整段删，好的段照常换黑；字都留着。"""
    key = two(env, cut)
    job, state = rules(env, Clock("2026-12-20T12:00:00"))
    job.step()
    assert state()["rules_error"] is None and state()["next_at"] == "2026-12-21T12:00:00+00:00"
    assert pictures(env) == [["yellow", "black"]]
    segment_is_gone(env, key)
    assert env.scalar("SELECT count(*) FROM records WHERE payload->>'app' = 'WeChat' AND image_erased_by IS NOT NULL") == 2


@pytest.mark.parametrize("nested", [False, True], ids=["自己的事务", "调用方的事务里"])
def test_a_late_frame_of_a_broken_segment_is_taken(env, nested):
    """坏段早就在总账里（那时用不着换黑），晚到的一帧要它换黑：这一批照收，帧补删了，坏段整段没了；不是 500（500 搬运器整个停下）。"""
    key = two(env, cut)
    wipe(env, "14:01:50", "14:02:30", app="Safari")
    assert env.ctx.blobs.has(key)
    batch = [note("n1", "别的"), another_app(env)]
    if nested:
        raw = lines(*batch)
        with env.pool.connection() as conn, conn.transaction():
            dev = env.scalar("SELECT device_id FROM devices WHERE name = '测试设备'")
            out = ingest.append_batch(conn, env.ctx.blobs, dev, ingest.sha256_hex(raw), raw, 1 << 20, local=True)
    else:
        out = env.w.upload(batch)
    assert (out["new"], out["refused"]) == (1, 1)
    assert pictures(env) == [["yellow", "red"]]
    segment_is_gone(env, key)


def test_a_broken_segment_found_while_holding_the_lock(env, monkeypatch):
    """坏段在算完、拿到锁以前才送来：在锁里才认出来，退回来再算一遍，照样删得成。"""
    env.w.upload(frames(env))
    env.project()
    gate = stop(monkeypatch, erase.Encoder, "ahead")
    job = Job(wipe, env, "14:00:30", "14:01:30", app="WeChat")
    gate.reached()
    seg = spoil(env, segment(env, [(A, "lime"), (B, "red"), (C, "blue")]))
    env.w.upload([seg])
    gate.go.set()
    assert job.done()["videos"] == {"reencoded": 0, "erased": 1, "broken": 1, "frames_blacked": 1}
    assert pictures(env) == []
    segment_is_gone(env, blob_key(seg["blobs"][0]["sha256"]))


def test_an_encoder_that_does_not_start_erases_nothing(env, monkeypatch):
    """编码起不来、解码照常：报错，什么都没删、没记，好的段还在；命令说得清楚；编码器好了以后再来一次就成。照规则的，一小时以后自己再来。"""
    key = two(env)
    before = env.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL")
    clock = Clock("2026-12-20T12:00:00")
    job, state = rules(env, clock)

    def untouched() -> None:
        assert env.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL") == before == env.scalar("SELECT count(*) FROM records")
        assert env.scalar("SELECT (SELECT count(*) FROM erase_scopes) + (SELECT count(*) FROM erase_files)") == 0
        assert env.ctx.blobs.has(key) and temporary(env) == []
    with monkeypatch.context() as m:
        m.setattr(videos, "black_frames", fail)
        with pytest.raises(erase.Undone, match="false 退出码 1.*可以再来一次"):
            wipe(env, "14:00:00", "14:20:00", app="WeChat")
        untouched()
        with pytest.raises(SystemExit, match="可以再来一次"):
            erase.cli(SimpleNamespace(what="rules", execute=True), replace(env.http.app.state.settings, erase_rules=str(env.ctx.erase_rules)), env.pool)
        untouched()
        job.step()
        assert "可以再来一次" in state()["rules_error"] and state()["next_at"] == "2026-12-20T13:00:00+00:00"
        untouched()
    clock.set("2026-12-20T13:00:00")
    job.step()
    assert state()["rules_error"] is None
    assert pictures(env) == [["lime", "black", "blue"], ["yellow", "black"]]
    assert wipe(env, "14:00:00", "14:20:00", app="WeChat")["errors"] == []


def test_a_late_frame_waits_for_the_encoder(env, monkeypatch):
    """晚到的一帧要总账里的一段换黑，编码起不来：帧那一行 422，没收、好的段还在；别的照收；编码器好了再送，收下、换黑。"""
    two(env)
    wipe(env, "14:01:50", "14:02:30", app="Safari")
    before = env.scalar("SELECT count(*) FROM records")
    with monkeypatch.context() as m:
        m.setattr(videos, "black_frames", fail)
        with pytest.raises(UploadError) as e:
            env.w.upload([note("n1", "别的"), another_app(env)])
        (bad,) = e.value.body["bad"]
        assert (e.value.status, bad["line"]) == (422, 3) and "可以再来一次" in bad["error"]
        assert env.scalar("SELECT count(*) FROM records") == before and temporary(env) == []
        assert env.w.upload([note("n1", "别的")])["new"] == 1
    assert env.w.upload([another_app(env)])["refused"] == 1
    assert pictures(env) == [["lime", "red", "black"], ["yellow", "red"]]
