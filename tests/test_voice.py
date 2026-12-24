"""口述备忘的文字（projections/voice.py、transcribe.py，docs/语音转文字.md）：每条带录音的 voice.memo 在 Mac 上转一次，
文字进检索和向量，取记录时带上；没转成的记下、能重转；彻底删除以后哪儿都不留。

绝大部分用假的转写（FakeAsr：按录音的指纹给编好的字，不读模型）；test_real_model 用真模型转 tests/voice-memo.m4a
（say 合成的一句编的话，5.9 秒）和从它转出的 ADTS、CAF 两种格式。走真实的接口、数据库，不联网。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import ms

from local_helper import erase, transcribe
from local_helper.blobstore import blob_key
from local_helper.config import ROOT
from local_helper.projections import RetryLater
from local_helper.projections.registry import REGISTRY
from local_helper.projections.voice import POLL, TRANSCRIPT, VoiceWorker

SOURCE = "iphone:voice"
SECRET = ("天王盖地虎", "宝塔镇河妖")      # 要删的话：删完以后哪儿都不该有
M4A = Path(__file__).parent / "voice-memo.m4a"


def utc(t: str) -> datetime:
    return datetime.fromisoformat(t).replace(tzinfo=timezone.utc)


def memo(env, ext_id: str, t: str, data: bytes | None = None, mime: str = "audio/mp4", captured: str | None = None,
         **payload) -> dict:
    """一条口述备忘，录音先传上去。data 不给：随便几个字节（假的转写不读它）。"""
    sha = env.w.put_blob(data or os.urandom(2000), mime)
    return {"source": SOURCE, "kind": "voice.memo", "ext_id": ext_id, "t_event_ms": ms(t), "t_event_end_ms": ms(t) + 60_000,
            "t_captured_ms": ms(captured or t) + 61_000, "payload": {"duration_s": 60, **payload},
            "blobs": [{"sha256": sha, "role": "original", "mime": mime, "name": f"{ext_id}.m4a"}]}


def sha(rec: dict) -> str:
    return rec["blobs"][0]["sha256"]


class FakeAsr:
    """假的转写：said[录音的指纹] 是一串话（一句一段）或者一个异常。during：转到一半做的事（比如这时有人删了它）。"""

    def __init__(self):
        self.said: dict[str, object] = {}
        self.calls: list[str] = []
        self.during = None

    def __call__(self, path: Path) -> dict:
        assert path.is_file()                  # 从文件库里读录音
        self.calls.append(path.name)
        if self.during:
            self.during()
        said = self.said[path.name]
        if isinstance(said, Exception):
            raise said
        segs = [{"start": 1.0 + 5 * i, "end": 4.0 + 5 * i, "text": t} for i, t in enumerate(said)]
        return {"segments": segs, "text": "\n".join(said), "audio_s": 60.0, "load_s": 1.0}


def write_dict(env, *rows: list[str]) -> None:
    """改词典（编的）：一行一个人，[真名, 别名…]。"""
    env.ctx.dictionary.write_text("# 词典\n\n## 人物\n\n" + "".join(f"- {' | '.join(r)}\n" for r in rows))


def projector():
    return next(p for p in REGISTRY if p.name == "voice_transcripts")


def worker(env, asr) -> VoiceWorker:
    return VoiceWorker(env.pool, env.ctx, projector(), run=asr)


def progress(env) -> dict:
    return next(p for p in env.r.status()["projections"] if p["name"] == "voice_transcripts")


def seq_of(env, ext_id: str) -> int:
    return env.scalar("SELECT max(seq) FROM records WHERE kind = 'voice.memo' AND ext_id = %s", ext_id)


def hits(env, q: str, **kw) -> list[tuple[str, str, int]]:
    return [(h["kind"], h["ext_id"], h["seq"]) for h in env.r.get("/v1/search", q=q, mode="keyword", **kw)["results"]]


def anywhere(env, words) -> dict[str, int]:
    """这些字还在哪些表里。"""
    out = {}
    for table, col in (("search_docs", "body"), ("search_docs", "title"), ("chunks", "text"), ("voice_transcripts", "text"),
                       ("voice_transcripts", "segments::text"), ("voice_transcripts", "names::text"), ("voice_transcripts", "error"),
                       ("projection_errors", "error"), ("records", "payload::text")):
        n = env.scalar(f"SELECT count(*) FROM {table} WHERE " + " OR ".join(f"{col} LIKE %s" for _ in words),
                       *[f"%{w}%" for w in words])
        if n:
            out[f"{table}.{col}"] = n
    return out


def test_memo_is_transcribed_and_searchable(env):
    rec = memo(env, "m-1", "2026-12-01T08:03:00")
    asr = FakeAsr()
    asr.said[sha(rec)] = ["明天上午十点给王建国打电话", "周五记得交水电费，rent 一共 4800"]
    env.w.upload([rec])
    env.project()
    seq = seq_of(env, "m-1")

    # 还没转：建了一行等着，检索里没有；取记录时 transcript 是等着的样子
    assert progress(env)["progress"] == {"memos": 1, "transcribed": 0, "failed": 0, "waiting": 1, "waiting_minutes": 1.0}
    assert hits(env, "水电费") == []
    t = env.r.get(f"/v1/records/{seq}")["transcript"]
    assert (t["transcribed_at"], t["text"], t["error"]) == (None, None, None)

    d = worker(env, asr)
    assert d.step() == 0
    env.project()
    assert asr.calls == [sha(rec)]

    # 文字进检索（关键词）和向量，seq 是那条备忘；取记录时带上全文和每段的起止
    assert hits(env, "水电费") == [(TRANSCRIPT, "m-1", seq)]
    assert hits(env, "王建国 打电话") == [(TRANSCRIPT, "m-1", seq)]
    assert env.scalar("SELECT count(*) FROM chunks WHERE kind = %s AND record_seq = %s AND text LIKE %s",
                      TRANSCRIPT, seq, "%水电费%") == 1
    t = env.r.get(f"/v1/records/{seq}")["transcript"]
    assert t["text"] == "明天上午十点给王建国打电话\n周五记得交水电费，rent 一共 4800"
    assert t["segments"] == [{"start": 1.0, "end": 4.0, "text": "明天上午十点给王建国打电话"},
                             {"start": 6.0, "end": 9.0, "text": "周五记得交水电费，rent 一共 4800"}]
    assert (t["model"], t["audio_s"], t["error"]) == (transcribe.VERSION, 60.0, None)
    assert t["transcribed_at"] is not None and t["took_ms"] >= 0
    assert progress(env)["progress"] == {"memos": 1, "transcribed": 1, "failed": 0, "waiting": 0, "waiting_minutes": 0.0}

    # 按种类筛：只找备忘的文字，“截至某时”给的是手机录音这个来源
    found = env.r.get("/v1/search", q="水电费", kind=TRANSCRIPT, mode="keyword")
    assert len(found["results"]) == 1 and list(found["freshness"]) == [SOURCE]

    # 没活了：不再转
    assert d.step() == POLL and asr.calls == [sha(rec)]
    assert progress(env)["state"]["note"] == "没有要转的"


def test_phone_transcript_new_version_and_gone(env):
    """手机上转出的字照旧进检索；同一条换了录音（新版本）就重转，旧的字不留；手机上删了（gone）就什么都不留。"""
    asr = FakeAsr()
    v1 = memo(env, "m-2", "2026-12-01T09:00:00", transcript="手机上转的：买牛奶")
    asr.said[sha(v1)] = ["第一版说的是买牛奶和面包"]
    env.w.upload([v1])
    env.project()
    worker(env, asr).step()
    env.project()
    seq1 = seq_of(env, "m-2")
    assert sorted(hits(env, "牛奶")) == [("voice.memo", "m-2", seq1), (TRANSCRIPT, "m-2", seq1)]

    v2 = memo(env, "m-2", "2026-12-01T09:00:00", captured="2026-12-01T09:05:00")
    asr.said[sha(v2)] = ["第二版说的是去银行办卡"]
    env.w.upload([v2])
    env.project()
    seq2 = seq_of(env, "m-2")
    assert seq2 != seq1
    assert hits(env, "牛奶") == [] and hits(env, "面包") == []
    assert env.scalar("SELECT count(*) FROM voice_transcripts") == 1
    assert env.r.get(f"/v1/records/{seq1}")["transcript"] is None
    worker(env, asr).step()
    env.project()
    assert hits(env, "银行") == [(TRANSCRIPT, "m-2", seq2)]

    env.w.upload([{"source": SOURCE, "kind": "voice.memo", "ext_id": "m-2", "t_event_ms": ms("2026-12-01T09:00:00"),
                   "t_captured_ms": ms("2026-12-01T09:10:00"), "gone": True, "payload": {}}])
    env.project()
    assert hits(env, "银行") == [] and env.scalar("SELECT count(*) FROM voice_transcripts") == 0
    assert env.scalar("SELECT count(*) FROM chunks WHERE kind = %s", TRANSCRIPT) == 0
    assert worker(env, asr).step() == POLL


def test_failure_retry_and_missing_model(env, tmp_path):
    asr = FakeAsr()
    rec = memo(env, "m-3", "2026-12-01T10:00:00")
    asr.said[sha(rec)] = transcribe.Failed("转写的子进程退出码 1：编的错")
    env.w.upload([rec])
    env.project()
    d = worker(env, asr)
    assert d.step() == 0
    env.project()
    seq = seq_of(env, "m-3")
    t = env.r.get(f"/v1/records/{seq}")["transcript"]
    assert t["text"] is None and t["segments"] is None and "编的错" in t["error"] and t["transcribed_at"] is not None
    p = progress(env)
    assert p["errors"] == 1 and p["progress"]["failed"] == 1 and p["progress"]["waiting"] == 0
    assert d.step() == POLL and len(asr.calls) == 1          # 没转成的不再自己重转

    # local-helper retry voice_transcripts：重转；projection_errors 里对不上的行（那一行没了）删掉
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO projection_errors (name, record_seq, error) VALUES ('voice_transcripts', 999999, 'x')")
    asr.said[sha(rec)] = ["这次转成了：下午三点开会"]
    assert d.retry() == {"retried": 1, "done": 1, "failed": 0, "stale": 1}
    env.project()
    assert hits(env, "开会") == [(TRANSCRIPT, "m-3", seq)]
    assert progress(env)["errors"] == 0 and env.r.get(f"/v1/records/{seq}")["transcript"]["error"] is None
    assert d.retry() == {"retried": 0, "done": 0, "failed": 0, "stale": 0}

    # 模型没装：后台活直接报错，那条照样等着，不记成没转成
    env.w.upload([memo(env, "m-4", "2026-12-01T10:30:00")])
    env.project()
    real = VoiceWorker(env.pool, replace(env.ctx, models=tmp_path), projector())
    with pytest.raises(FileNotFoundError, match="语音转文字的模型没装"):
        real.step()
    t = env.r.get(f"/v1/records/{seq_of(env, 'm-4')}")["transcript"]
    assert (t["transcribed_at"], t["error"]) == (None, None) and progress(env)["progress"]["waiting"] == 1


def test_real_model(env, tmp_path):
    """真模型转一句编的话：m4a，和手机以后可能换成的 ADTS（.aac）、CAF 里的 PCM。不按 mime 认，交给 ffmpeg 解。
    文件库里不多出任何文件（子进程不落临时文件）。"""
    m4a = M4A.read_bytes()
    adts = subprocess.run(["ffmpeg", "-v", "error", "-i", str(M4A), "-c:a", "copy", "-f", "adts", "pipe:1"],
                          capture_output=True, check=True).stdout
    caf = tmp_path / "memo.caf"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(M4A), "-c:a", "pcm_s16le", "-f", "caf", str(caf)], check=True)
    recs = [memo(env, "r-m4a", "2026-12-01T11:00:00", m4a), memo(env, "r-aac", "2026-12-01T11:01:00", adts, "audio/aac"),
            memo(env, "r-caf", "2026-12-01T11:02:00", caf.read_bytes(), "audio/x-caf")]
    env.w.upload(recs)
    env.project()
    before = sorted(p for p in env.ctx.blobs.root.rglob("*") if p.is_file())
    d = VoiceWorker(env.pool, replace(env.ctx, models=ROOT / "data" / "models"), projector())
    assert [d.step() for _ in range(4)] == [0, 0, 0, POLL]
    env.project()
    assert sorted(p for p in env.ctx.blobs.root.rglob("*") if p.is_file()) == before
    for r in recs:
        t = env.r.get(f"/v1/records/{seq_of(env, r['ext_id'])}")["transcript"]
        assert t["error"] is None and "王建国" in t["text"] and "电话" in t["text"], r["ext_id"]
        assert 5.5 < t["audio_s"] < 6.5 and len(t["segments"]) == 1
        assert 0.2 < t["segments"][0]["start"] < 1.0 and t["segments"][0]["end"] <= t["audio_s"]
    assert len(hits(env, "王建国")) == 3


def test_erase_removes_the_transcript_everywhere(env):
    """彻底删除一段时间里的备忘：转写表那一行、检索和向量里的字、录音文件、出错记录都不留；窗外的照旧。"""
    write_dict(env, ["天望盖"])                 # 「天王盖」听着像它：名字也记在转写表、检索的标题里，删了以后也不能留
    asr = FakeAsr()
    inside = memo(env, "e-1", "2026-12-01T12:05:00")
    failed = memo(env, "e-2", "2026-12-01T12:20:00")
    outside = memo(env, "e-3", "2026-12-01T13:30:00")
    asr.said[sha(inside)] = ["暗号是天王盖地虎", "回答宝塔镇河妖"]
    asr.said[sha(failed)] = transcribe.Failed("编的错，里面抄着天王盖地虎")
    asr.said[sha(outside)] = ["窗外的备忘：周末去爬山"]
    env.w.upload([inside, failed, outside])
    env.project()
    d = worker(env, asr)
    while d.step() == 0:
        env.project()
    env.project()
    assert hits(env, "天王盖地虎") and anywhere(env, SECRET)
    assert anywhere(env, ["天王盖", "天望盖"]) == {"search_docs.body": 1, "search_docs.title": 1, "chunks.text": 1,
                                                 "voice_transcripts.text": 1,
                                                 "voice_transcripts.segments::text": 1, "voice_transcripts.names::text": 1,
                                                 "voice_transcripts.error": 1, "projection_errors.error": 1}

    done = erase.execute(env.pool, env.ctx.blobs, erase.Scope(utc("2026-12-01T12:00:00"), utc("2026-12-01T13:00:00"),
                                                               source=SOURCE), by="测试", screenpipe=None)
    assert done["records"] == {"voice.memo": 2}
    env.project()
    with env.pool.connection() as conn:
        erase.finish_files(conn, env.ctx.blobs)

    assert anywhere(env, SECRET) == {} and anywhere(env, ["天王盖", "天望盖"]) == {}
    assert hits(env, "天王盖地虎") == [] and hits(env, "宝塔镇河妖") == [] and hits(env, "天望盖") == []
    assert env.scalar("SELECT array_agg(ext_id) FROM voice_transcripts") == ["e-3"]
    assert env.scalar("SELECT count(*) FROM projection_errors") == 0
    assert env.scalar("SELECT count(*) FROM embed_cache e WHERE NOT EXISTS (SELECT 1 FROM chunks c"
                      " WHERE c.text_sha256 = e.text_sha256)") == 0
    for r in (inside, failed):
        assert not env.ctx.blobs.has(blob_key(sha(r)))
        got = env.r.get(f"/v1/records/{seq_of(env, r['ext_id'])}")
        assert (got["payload"], got["blobs"], got["transcript"]) == ({}, [], None)
    assert env.ctx.blobs.has(blob_key(sha(outside)))
    assert hits(env, "爬山") == [(TRANSCRIPT, "e-3", seq_of(env, "e-3"))]
    assert d.step() == POLL and len(asr.calls) == 3
    assert progress(env)["progress"]["memos"] == 1 and progress(env)["errors"] == 0


def test_erase_takes_the_phone_transcript_out_at_once(env):
    """手机自己带来的字（payload.transcript，以 voice.memo 进了检索、向量）：删除一返回（投影器还没跑）就查不到；窗外的照旧。"""
    inside = memo(env, "p-1", "2026-12-01T12:05:00", transcript="手机上转的：暗号是天王盖地虎")
    outside = memo(env, "p-2", "2026-12-01T13:30:00", transcript="手机上转的：周末去爬山")
    env.w.upload([inside, outside])
    env.project()
    assert hits(env, "天王盖地虎") == [("voice.memo", "p-1", seq_of(env, "p-1"))]
    assert env.scalar("SELECT count(*) FROM chunks WHERE text LIKE %s", "%天王盖地虎%") >= 1

    erase.execute(env.pool, env.ctx.blobs, erase.Scope(utc("2026-12-01T12:00:00"), utc("2026-12-01T13:00:00"),
                                                       source=SOURCE), by="测试", screenpipe=None)
    assert hits(env, "天王盖地虎") == [] and anywhere(env, SECRET) == {}
    assert hits(env, "爬山") == [("voice.memo", "p-2", seq_of(env, "p-2"))]
    env.project()
    assert hits(env, "天王盖地虎") == [] and hits(env, "爬山") == [("voice.memo", "p-2", seq_of(env, "p-2"))]


def test_erased_while_transcribing(env):
    """转到一半这条被删了：转出的字（或者没转成的原因）不写进去；投影器还没跟上、已经跟上，两种都试。"""
    asr = FakeAsr()
    recs = {name: memo(env, name, t) for name, t in
            (("w-1", "2026-12-01T14:01:00"), ("w-2", "2026-12-01T14:21:00"), ("w-3", "2026-12-01T14:41:00"))}
    for r in recs.values():
        asr.said[sha(r)] = ["转出来的是天王盖地虎"]
    asr.said[sha(recs["w-3"])] = transcribe.Failed("没转成，原因里抄着宝塔镇河妖")
    env.w.upload(list(recs.values()))
    env.project()
    d = worker(env, asr)

    def erase_it(name: str, catch_up: bool):
        def during():
            t = datetime.fromtimestamp(recs[name]["t_event_ms"] / 1000, timezone.utc)
            erase.execute(env.pool, env.ctx.blobs, erase.Scope(t, t + timedelta(minutes=1), source=SOURCE),
                          by="测试", screenpipe=None)
            if catch_up:
                env.project()
        return during

    # 新录的先转：w-3（转失败）、w-2、w-1
    asr.during = erase_it("w-3", False)
    assert d.step() == 0
    asr.during = erase_it("w-2", True)
    assert d.step() == 0
    asr.during = erase_it("w-1", False)
    assert d.step() == 0
    assert asr.calls == [sha(recs["w-3"]), sha(recs["w-2"]), sha(recs["w-1"])]
    # 投影器还没跟上的那几条：行还在，但什么都没写进去
    assert env.scalar("SELECT count(*) FROM voice_transcripts WHERE transcribed_at IS NOT NULL") == 0
    assert d.step() == POLL            # 删了的不再挑出来
    env.project()
    assert env.scalar("SELECT count(*) FROM voice_transcripts") == 0
    assert anywhere(env, SECRET) == {} and env.scalar("SELECT count(*) FROM projection_errors") == 0
    assert env.scalar("SELECT count(*) FROM search_docs WHERE kind = %s", TRANSCRIPT) == 0
    assert len(asr.calls) == 3


def test_late_memo_in_an_erased_window(env):
    """落在已经删过的时间窗里、后来才送到的备忘：收件时就补删，不会有东西要转，录音扫掉。"""
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(utc("2026-12-01T15:00:00"), utc("2026-12-01T16:00:00"),
                                                       source=SOURCE), by="测试", screenpipe=None)
    asr = FakeAsr()
    late = memo(env, "l-1", "2026-12-01T15:30:00")
    assert env.w.upload([late])["refused"] == 1
    env.project()
    assert env.scalar("SELECT count(*) FROM voice_transcripts") == 0
    assert worker(env, asr).step() == POLL and asr.calls == []
    assert not env.ctx.blobs.has(blob_key(sha(late)))
    assert progress(env)["progress"]["memos"] == 0


def test_a_long_recording_does_not_hold_up_descriptions(env):
    """后台活各开一个线程：一段录音转着的时候，看图描述照常做完。"""
    from test_screen_descriptions import QWEN, Clock, FakeModel, run, shot
    from test_screen_descriptions import worker as describe_worker

    env.w.upload([shot(env, "2026-12-01T08:00:00", "Notes", "笔记", "编的字", "red")])
    rec = memo(env, "b-1", "2026-12-01T08:00:00")
    env.w.upload([rec])
    env.project()
    asr, started, release = FakeAsr(), threading.Event(), threading.Event()
    asr.said[sha(rec)] = ["一段很长的录音"]
    asr.during = lambda: (started.set(), release.wait(30))
    assert projector().worker(env.pool, env.ctx) is not None
    t = threading.Thread(target=worker(env, asr).step)
    t.start()
    assert started.wait(10)
    clock = Clock("2026-12-01T09:00:00")
    model = FakeModel(clock, loaded=QWEN)
    run(env, describe_worker(env, model, clock))
    assert "describe" in model.calls and t.is_alive()
    release.set()
    t.join(10)
    env.project()
    assert hits(env, "很长的录音") == [(TRANSCRIPT, "b-1", seq_of(env, "b-1"))]


def test_names_heard_in_memos(env):
    """听着像词典里名字的地方（homophones.py）：和文字一起算，记在转写表里，原文不改；按词典的写法也搜得到（全文的标题），
    取记录时 transcript 带 names；向量不收。词典改了：只重算名字（不重转），检索跟着变；名字没变的不动。"""
    write_dict(env, ["杭一舟", "老杭"])
    asr = FakeAsr()
    rec = memo(env, "n-1", "2026-12-01T09:03:00")
    asr.said[sha(rec)] = ["明天上午十点给杭一周打电话", "杭一周说慕云记也来", "老航那边周五再说"]
    env.w.upload([rec])
    env.project()
    d = worker(env, asr)
    assert d.step() == 0
    env.project()
    seq = seq_of(env, "n-1")
    t = env.r.get(f"/v1/records/{seq}")["transcript"]
    assert t["names"] == [{"heard": "杭一周", "name": "杭一舟"}, {"heard": "老航", "name": "老杭", "real": "杭一舟"}]
    assert t["text"] == "明天上午十点给杭一周打电话\n杭一周说慕云记也来\n老航那边周五再说"
    for q in ("杭一舟", "老杭", "杭一周"):
        assert hits(env, q) == [(TRANSCRIPT, "n-1", seq)], q
    assert env.scalar("SELECT title FROM search_docs WHERE kind = %s", TRANSCRIPT) == "杭一舟、老杭"
    assert env.scalar("SELECT count(*) FROM chunks WHERE kind = %s", TRANSCRIPT) == 1
    assert env.scalar("SELECT count(*) FROM chunks WHERE kind = %s AND text LIKE %s", TRANSCRIPT, "%杭一舟%") == 0
    assert d.step() == POLL

    # 词典改了：加一个名字、去掉一个别名。只重算名字，不重转；检索跟着变
    embedded = env.embedder.texts_embedded
    write_dict(env, ["杭一舟"], ["牧云霁"])
    assert d.step() == 0
    env.project()
    assert asr.calls == [sha(rec)] and env.embedder.texts_embedded == embedded
    assert env.r.get(f"/v1/records/{seq}")["transcript"]["names"] == [
        {"heard": "杭一周", "name": "杭一舟"}, {"heard": "慕云记", "name": "牧云霁"}]
    assert hits(env, "牧云霁") == [(TRANSCRIPT, "n-1", seq)] and hits(env, "老杭") == []
    assert d.step() == POLL

    # 名字没变（加了一个这条备忘里没有的名字）：指纹换了，名字照旧，不让检索重算
    write_dict(env, ["杭一舟"], ["牧云霁"], ["祁梦瑶"])
    assert d.step() == 0
    assert env.scalar("SELECT count(*) FROM projection_touches") == 0
    assert d.step() == POLL


def test_broken_or_missing_dictionary_does_not_stop_transcribing(env):
    """词典有认不出的行、文件不在：照常转，只是不带名字（names、names_dict 留空）；local-helper status 里看得到原因
    （第几行）。改好以后补上名字，原因清掉。"""
    asr = FakeAsr()
    recs = [memo(env, "b-2", "2026-12-01T10:00:00"), memo(env, "b-3", "2026-12-01T10:30:00")]
    asr.said[sha(recs[0])] = ["明天给杭一周打电话"]
    asr.said[sha(recs[1])] = ["后天找杭一周拿钥匙"]
    env.w.upload(recs)
    env.project()
    d = worker(env, asr)
    env.ctx.dictionary.write_text("# 词典\n\n## 人物\n\n杭一舟\n")
    assert d.step() == 0
    assert "第 5 行" in progress(env)["state"]["dictionary_error"]
    env.ctx.dictionary.unlink()
    assert d.step() == 0
    assert progress(env)["state"]["dictionary_error"] == f"DictionaryError: 词典 {env.ctx.dictionary} 不在了，秘书一分钟内会补好"
    assert d.step() == POLL and len(asr.calls) == 2
    env.project()
    for ext in ("b-2", "b-3"):
        t = env.r.get(f"/v1/records/{seq_of(env, ext)}")["transcript"]
        assert t["text"] and t["names"] is None
    assert env.scalar("SELECT count(*) FROM voice_transcripts WHERE names_dict IS NULL") == 2
    assert hits(env, "杭一周") and hits(env, "杭一舟") == []

    write_dict(env, ["杭一舟"])
    assert d.step() == 0                     # 补上名字
    env.project()
    assert d.step() == POLL and len(asr.calls) == 2
    assert progress(env)["state"]["dictionary_error"] is None
    for ext in ("b-2", "b-3"):
        assert env.r.get(f"/v1/records/{seq_of(env, ext)}")["transcript"]["names"] == [{"heard": "杭一周", "name": "杭一舟"}]
    assert len(hits(env, "杭一舟")) == 2


# ───────────── 坏录音不挡后面的 ─────────────

def script(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path


class FakeSherpa:
    """假的 sherpa-onnx：每喂 1 秒声音就算一段话，字是这一段有几个采样。"""

    def __init__(self):
        self.held, self.said, self.at = [], [], 0

    def VoiceActivityDetector(self, _config, buffer_size_in_seconds):
        return self

    def accept_waveform(self, *samples):        # VAD 的一个窗口，或者识别器的（采样率，采样）
        if len(samples) == 2:
            self.n = len(samples[1])
            return
        self.held.extend(samples[0])
        if len(self.held) >= transcribe.RATE:
            self.flush()

    def flush(self):
        if self.held:
            self.said.append(SimpleNamespace(start=self.at, samples=self.held))
            self.at, self.held = self.at + len(self.held), []

    def empty(self):
        return not self.said

    @property
    def front(self):
        return self.said[0]

    def pop(self):
        self.said.pop(0)

    def create_stream(self):
        return self

    def decode_stream(self, _stream):
        self.result = SimpleNamespace(text=f"{self.n} 个采样")


def segments(tmp_path, monkeypatch, ffmpeg: str) -> tuple[list[dict] | Exception, int]:
    """用假的 ffmpeg（一段 sh）转一个文件：（各段，或者它抛的错；ffmpeg 的进程号）。15 秒还没转完就是卡死了。"""
    (tmp_path / "bin").mkdir()
    script(tmp_path / "bin" / "ffmpeg", f'echo $$ > "{tmp_path}/pid"\n{ffmpeg}')
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    t = object.__new__(transcribe.Transcriber)
    t.sherpa = t.recognizer = FakeSherpa()
    t.vad = SimpleNamespace(silero_vad=SimpleNamespace(window_size=512))
    got: list = []

    def go():
        try:
            got.append(list(t.segments(tmp_path / "a.m4a")))
        except Exception as e:  # noqa: BLE001
            got.append(e)
    th = threading.Thread(target=go, daemon=True)
    th.start()
    th.join(15)
    assert got, "卡死了"
    return got[0], int((tmp_path / "pid").read_text())


def alive(pid: int) -> bool:
    return subprocess.run(["ps", "-p", str(pid)], capture_output=True).returncode == 0


NOISE = "dd if=/dev/zero bs=1024 count=1024 2>/dev/null | tr '\\0' 'x' >&2\n"       # 1 MB 的报错：管道只装得下 64 KB
SOUND = "dd if=/dev/zero bs=32000 count=3 2>/dev/null\n"                           # 3 秒的声音


def test_recording_with_a_flood_of_warnings_is_transcribed(tmp_path, monkeypatch):
    got, pid = segments(tmp_path, monkeypatch, NOISE + SOUND + NOISE)
    assert [s["text"] for s in got][:2] == ["16384 个采样"] * 2 and got[-1]["end"] == 2.98      # 不够一个窗口的零头不喂
    assert not alive(pid)


def test_recording_ffmpeg_cannot_read_says_why(tmp_path, monkeypatch):
    got, _pid = segments(tmp_path, monkeypatch, NOISE + SOUND + "echo '最后一句：文件坏了' >&2\nexit 3")
    assert "退出码 3" in str(got) and str(got).endswith("最后一句：文件坏了") and len(str(got)) < 700


def test_ffmpeg_that_hangs_is_killed(tmp_path, monkeypatch):
    monkeypatch.setattr(transcribe, "QUIET", 0.5, raising=False)
    got, pid = segments(tmp_path, monkeypatch, SOUND + "exec sleep 600")
    assert isinstance(got, Exception) and "没解出声音" in str(got)
    assert not alive(pid)


def clock(monkeypatch, tick: float) -> list[float]:
    """pcm 看的钟换成假的：看一次走 tick 秒。返回 [现在几点]，测试可以拨。"""
    now = [0.0]

    def monotonic() -> float:
        now[0] += tick
        return now[0]
    monkeypatch.setattr(transcribe, "time", SimpleNamespace(monotonic=monotonic))
    return now


COMPLAINS = "yes '编的：这一帧坏了' | head -c %d >&2\n"


def test_ffmpeg_that_only_complains_is_killed(tmp_path, monkeypatch):
    """一直往外写错误、又不出声音：报错的字不算动静，照样停。先出过一点声音的也一样。"""
    clock(monkeypatch, 1.0)
    got, pid = segments(tmp_path, monkeypatch, SOUND + COMPLAINS % 200_000_000)
    assert isinstance(got, RuntimeError) and "60 秒没解出声音" in str(got) and "这一帧坏了" in str(got)
    assert not alive(pid)


def test_ffmpeg_that_complains_and_goes_on_is_left_alone(tmp_path, monkeypatch):
    """一边报错一边出声音，一共过了好几个 60 秒：每出一次声音重新算。"""
    now = clock(monkeypatch, 1.0)
    got, _pid = segments(tmp_path, monkeypatch, (COMPLAINS % 40_000 + SOUND) * 30)
    assert isinstance(got, list) and got[-1]["end"] > 89 and now[0] > 2 * transcribe.QUIET


def test_time_we_spend_transcribing_is_not_ffmpegs(tmp_path, monkeypatch):
    """转写一段要很久，这段时间没去读，不算 ffmpeg 没动静。"""
    (tmp_path / "bin").mkdir()
    script(tmp_path / "bin" / "ffmpeg", "dd if=/dev/zero bs=32000 count=45 2>/dev/null\n")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    now, size = clock(monkeypatch, 0.0), 0
    for data in transcribe.pcm(tmp_path / "a.m4a"):
        now[0] += 1000
        size += len(data)
    assert size == 45 * 32000 and now[0] == 5000


def child(env, tmp_path, monkeypatch, body: str) -> VoiceWorker:
    """后台活，转写的子进程换成一段 sh（$5 是录音的文件）。"""
    monkeypatch.setattr(transcribe.sys, "executable", str(script(tmp_path / "python", body)))
    monkeypatch.setattr(transcribe, "paths", lambda models: {})
    return VoiceWorker(env.pool, env.ctx, projector())


def says(tmp_path, *texts: str) -> str:
    """子进程照约好的样子写出这几段字。"""
    rows = [{"start": i, "end": i + 1, "text": t} for i, t in enumerate(texts)] + [{"audio_s": 1.0, "load_s": 0.1, "took_s": 0.1}]
    (tmp_path / "out").write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in rows) + "\n")
    return f'cat "{tmp_path}/out"\n'


def test_recording_that_hangs_does_not_hold_up_the_next(env, tmp_path, monkeypatch):
    """转写的子进程自己卡住：到时限杀掉，不算这一条坏了，它照样等着；后面的照转，都转过了再转它。"""
    stuck, fine, late = memo(env, "m-1", "2026-12-01T09:00:00"), memo(env, "m-2", "2026-12-01T08:00:00"), memo(env, "m-3", "2026-12-01T07:00:00")
    env.w.upload([stuck, fine])
    env.project()
    w = child(env, tmp_path, monkeypatch, f'case "$5" in *{sha(stuck)}*) exec sleep 600;; esac\n' + says(tmp_path, "记得交水\x00电费"))
    monkeypatch.setattr(transcribe, "LIMIT", 1)
    t0 = time.monotonic()
    with pytest.raises(RetryLater, match="过了时限"):
        w.step()
    assert w.step() == 0
    env.w.upload([late])
    env.project()
    assert w.step() == 0
    with pytest.raises(RetryLater):
        w.step()
    assert time.monotonic() - t0 < 20
    assert progress(env)["progress"] | {"memos": 3, "transcribed": 2, "failed": 0, "waiting": 1} == progress(env)["progress"]
    assert env.r.get(f"/v1/records/{seq_of(env, 'm-2')}")["transcript"]["text"] == "记得交水电费" and progress(env)["errors"] == 0


@pytest.mark.parametrize("why, told", [("echo 'ModuleNotFoundError: No module named sherpa_onnx' >&2\nexit 1", "退出码 1，ModuleNotFoundError"),
                                       ("echo '抄着天王盖地虎' >&2\nkill -9 $$", "退出码 -9")])
def test_trouble_on_this_mac_counts_on_no_memo(env, tmp_path, monkeypatch, why, told):
    """子进程没起好、被杀掉：一条都不记错，都等着；好了以后全都转出来。告诉人的原因里只有退出码和类型。"""
    env.w.upload([memo(env, f"m-{i}", f"2026-12-01T0{i}:00:00") for i in range(1, 4)])
    env.project()
    w = child(env, tmp_path, monkeypatch, why)
    for _ in range(5):
        with pytest.raises(RetryLater) as e:
            w.step()
        assert str(e.value) == f"转写的子进程没转完：{told}"
    assert progress(env)["progress"] | {"transcribed": 0, "failed": 0, "waiting": 3} == progress(env)["progress"] and progress(env)["errors"] == 0
    child(env, tmp_path, monkeypatch, says(tmp_path, "好了"))
    assert [w.step() for _ in range(4)] == [0, 0, 0, POLL] and progress(env)["progress"]["transcribed"] == 3


def test_the_child_says_when_the_recording_is_bad(env, tmp_path, monkeypatch):
    """子进程用约好的退出码说录音坏了：记在这一条上，后面的照转。真的起子进程走一遍它的 main，ffmpeg 也是真的，只有模型是假的。"""
    env.w.upload([memo(env, "m-1", "2026-12-01T09:00:00")])
    env.project()
    main = tmp_path / "main.py"
    main.write_text(f"import sys\nsys.path.insert(0, {str(Path(transcribe.__file__).parents[1])!r})\nfrom local_helper import transcribe\n"
                    "t = transcribe.Transcriber\nt.__init__ = lambda self, *a: None\n"
                    "t.segments = lambda self, audio: (dict(text='x') for _ in transcribe.pcm(audio))\n"
                    "transcribe.main(sys.argv[1:])\n")
    w = child(env, tmp_path, monkeypatch, f'shift 3\nexec "{sys.executable}" "{main}" "$@"\n')
    assert w.step() == 0
    error = env.r.get(f"/v1/records/{seq_of(env, 'm-1')}")["transcript"]["error"]
    assert error.startswith("ffmpeg 解不开这个文件（退出码") and progress(env)["errors"] == 1
    assert w.step() == POLL                       # 不再自己重转


def test_a_missing_recording_is_not_a_bad_one(env, tmp_path, monkeypatch):
    """文件库里读不到这个录音：不是 ffmpeg 解不开，不记成录音坏了。"""
    rec = memo(env, "m-1", "2026-12-01T09:00:00")
    env.w.upload([rec])
    env.project()
    w = child(env, tmp_path, monkeypatch, says(tmp_path, "转出来了"))
    path = env.ctx.blobs.root / blob_key(sha(rec))
    away = path.rename(tmp_path / "away")
    with pytest.raises(FileNotFoundError):
        w.step()
    away.rename(path)
    assert w.step() == 0 and progress(env)["progress"]["transcribed"] == 1


def test_other_line_separators_in_the_words(env, tmp_path, monkeypatch):
    """转出的字里有 U+2028、U+0085：子进程写的还是一段一行。"""
    env.w.upload([memo(env, "m-1", "2026-12-01T09:00:00")])
    env.project()
    w = child(env, tmp_path, monkeypatch, says(tmp_path, "甲\u2028乙", "丙\x85丁"))
    assert w.step() == 0
    assert env.r.get(f"/v1/records/{seq_of(env, 'm-1')}")["transcript"]["text"] == "甲\u2028乙\n丙\x85丁"
