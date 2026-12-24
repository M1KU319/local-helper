"""收件时换黑（local_helper/erase.py 的 Encoder，ingest.append_batch）：编码不拿着收件的锁；编的时候总账变了，照变了以后的来；
编不出来的 MP4，那一行不收、说得出原因。真的接口、数据库、ffmpeg，数据是编的。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import psycopg
import pytest
from conftest import DSN, note
from late import Job, stop
from test_erase_unrecorded import A, B, C, again, pictures, segment, wipe
from test_screen_descriptions import shot

from local_helper import erase, ingest
from local_helper import video as videos
from local_helper.client import UploadError


def lock_is_free() -> bool:
    with psycopg.connect(DSN, autocommit=True) as conn:
        got = conn.execute("SELECT pg_try_advisory_lock(%s)", (ingest.LEDGER_LOCK,)).fetchone()[0]
        return got and conn.execute("SELECT pg_advisory_unlock(%s)", (ingest.LEDGER_LOCK,)).fetchone()[0]


def temporary(env) -> list[str]:
    return [p.name for p in Path(env.ctx.blobs.tmp_dir()).iterdir()]


def frames(env) -> list[dict]:
    return [shot(env, A, "Claude", "Claude", "公开一"), shot(env, B, "WeChat", "小王", "天王盖地虎"), shot(env, C, "Claude", "Claude", "公开二")]


def another_app(env) -> dict:
    """第三帧的另一版（App 名认得不一样）：落在按 Safari 删过的窗里，它那一段早就在总账里，收件时补删要换黑（rerun）。"""
    r = frames(env)[2]
    return {**r, "payload": {**r["payload"], "app": "Safari"}, "t_captured_ms": r["t_event_ms"] - 1000}


@pytest.mark.parametrize("late", ["段晚到", "帧晚到"])
def test_the_lock_is_free_while_encoding(env, monkeypatch, late):
    """换黑、数帧的时候，别人拿得到收件的锁：晚到的是一段（black_incoming），或者是早就在总账里的一段的一帧（rerun）。"""
    seg = segment(env, [(A, "lime"), (B, "red"), (C, "blue")])
    env.w.upload([*frames(env), *([seg] if late == "帧晚到" else [])])
    env.project()
    if late == "段晚到":
        wipe(env, "14:00:30", "14:01:30")
    else:
        wipe(env, "14:01:50", "14:02:30", app="Safari")
    free = []
    for name in ("count", "black_frames"):
        real = getattr(videos, name)
        monkeypatch.setattr(videos, name, lambda *a, real=real: free.append(lock_is_free()) or real(*a))
    env.w.upload([seg if late == "段晚到" else another_app(env)])
    monkeypatch.undo()
    assert free and all(free)
    assert pictures(env) == [["lime", "black", "blue"] if late == "段晚到" else ["lime", "red", "black"]] and temporary(env) == []


@pytest.mark.parametrize("kw", [{}, {"app": "WeChat"}], ids=["按时间", "按App"])
def test_a_broken_segment_is_refused_by_line(env, kw):
    """坏的 MP4，窗里有它的帧：422，指到那一行、说为什么，这一批什么都没收，没有剩下的临时文件；窗外的坏 MP4 照收。"""
    env.w.upload(frames(env))
    env.project()
    wipe(env, "14:00:30", "14:01:30", **kw)
    seg = segment(env, [(A, "lime"), (B, "red"), (C, "blue")])
    seg["blobs"][0]["sha256"] = env.w.put_blob(b"not an mp4", "video/mp4")
    with pytest.raises(UploadError) as e:
        env.w.upload([note("n1", "别的"), seg])
    (bad,) = e.value.body["bad"]
    assert (e.value.status, bad["line"]) == (422, 3) and "ffprobe 退出码" in bad["error"]
    assert env.scalar("SELECT count(*) FROM records WHERE kind IN ('note', 'screen.video')") == 0 and temporary(env) == []
    far = segment(env, [("2026-12-08T20:00:00", "lime"), ("2026-12-08T20:01:00", "red")])
    far["blobs"][0]["sha256"] = seg["blobs"][0]["sha256"]
    assert env.w.upload([far])["new"] == 1


def test_a_frame_of_a_broken_segment_in_the_ledger_is_refused_by_line(env):
    """坏的 MP4 早就在总账里（那时用不着换黑），晚到的一帧要它换黑：帧那一行 422，不是 500（500 搬运器整个停下）；别的照收。"""
    seg = segment(env, [(A, "lime"), (B, "red"), (C, "blue")])
    seg["blobs"][0]["sha256"] = env.w.put_blob(b"not an mp4", "video/mp4")
    env.w.upload([*frames(env), seg])
    env.project()
    wipe(env, "14:01:50", "14:02:30", app="Safari")
    before = env.scalar("SELECT count(*) FROM records")
    with pytest.raises(UploadError) as e:
        env.w.upload([note("n1", "别的"), another_app(env)])
    assert e.value.status == 422 and [b["line"] for b in e.value.body["bad"]] == [3] and "换不了黑" in e.value.body["bad"][0]["error"]
    assert env.scalar("SELECT count(*) FROM records") == before and temporary(env) == []
    assert env.w.upload([note("n1", "别的")])["new"] == 1


def test_a_segment_that_hangs_the_encoder_is_refused(env, monkeypatch):
    """编码一直不返回：两分钟停掉，这一行 422；别的批次照收；以后编得出来了再送，收下、换黑。"""
    env.w.upload(frames(env))
    env.project()
    wipe(env, "14:00:30", "14:01:30")
    seg = segment(env, [(A, "lime"), (B, "red"), (C, "blue")])
    with monkeypatch.context() as m:
        m.setattr(videos, "black_frames", lambda *a: (_ for _ in ()).throw(subprocess.TimeoutExpired(["ffmpeg"], videos.LIMIT)))
        with pytest.raises(UploadError) as e:
            env.w.upload([seg])
    assert e.value.status == 422 and "ffmpeg 120 秒没做完" in e.value.body["bad"][0]["error"] and temporary(env) == []
    env.w.upload([note("n1", "别的")])
    again(env, seg)
    assert pictures(env) == [["lime", "black", "blue"]]


def test_an_erase_while_the_segment_is_encoded(env, monkeypatch):
    """正在锁外编的时候，又删了这一段的另一帧：拿到锁再算一遍，两帧都黑；先编的那一份不留下。"""
    env.w.upload(frames(env))
    env.project()
    wipe(env, "14:00:30", "14:01:30")
    seg = segment(env, [(A, "lime"), (B, "red"), (C, "blue")])
    gate = stop(monkeypatch, videos, "black_frames")
    job = Job(env.w.upload, [seg])
    gate.reached()
    wipe(env, "14:01:50", "14:02:30")
    gate.go.set()
    assert job.done()["new"] == 1
    assert pictures(env) == [["lime", "black", "black"]] and temporary(env) == []


def test_the_segment_is_replaced_before_it_is_encoded(env, monkeypatch):
    """帧晚到，放开锁、还没开始编的时候，另一次删除把它那一段换成了新文件，旧文件删掉了：照新的来，两帧都黑。"""
    env.w.upload([*frames(env), segment(env, [(A, "lime"), (B, "red"), (C, "blue")])])
    env.project()
    wipe(env, "14:01:50", "14:02:30", app="Safari")
    gate = stop(monkeypatch, erase.Encoder, "prepare", when=lambda self, wants: self.outside)
    job = Job(env.w.upload, [another_app(env)])
    gate.reached()
    wipe(env, "14:00:30", "14:01:30", app="WeChat")
    assert pictures(env) == [["lime", "black", "blue"]]
    gate.go.set()
    assert job.done()["refused"] == 1
    assert pictures(env) == [["lime", "black", "black"]] and temporary(env) == []
