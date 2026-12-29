"""彻底删除和别的任务同时跑（local_helper/erase.py，docs/删除.md「同时在跑的」）：删除一提交，早先开始、晚些才写的
（另一次删除的收尾、投影器、后台的模型活、上传）都不能把那段内容再写回来；断在哪一步，重启以后接着做完。
两头交错用 late.py 的 Gate 停在两步之间。真的接口、数据库、ffmpeg，数据是编的：要删的字都带 kd7。"""

from __future__ import annotations

import dataclasses
import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import zstandard
from conftest import DSN, email_record, make_eml, ms, note
from late import Job, cut_short, everywhere, settled, stop
from test_erase import BLACK, colors, fake_screenpipe, near, utc
from test_erase_unrecorded import again, pictures, segment
from test_screen_descriptions import QWEN, Clock, FakeModel, run, shot, video, worker
from test_voice import FakeAsr, memo, sha
from test_voice import worker as voice_worker

from local_helper import erase, ingest, projections
from local_helper import video as video_tools
from local_helper.blobstore import BlobStore, blob_key
from local_helper.client import Client, UploadError
from local_helper.config import PATHS, ROOT, Settings, home
from local_helper.erase import RulesJob, Scope
from local_helper.projections import describe, run_all, summary
from local_helper.projections.registry import REGISTRY
from local_helper.secretary import memory

WORDS = ("kd7",)
D = "2026-12-08T"


def wipe(env, a: str, b: str, source: str | None = None, **kw) -> dict:
    """删掉 [a, b)。和命令行一样，提交以后接着做完能做的文件。"""
    return erase.execute(env.pool, env.ctx.blobs, Scope(utc(D + a), utc(D + b), source=source, **kw), by="测试",
                         screenpipe=fake_screenpipe([]), diary=env.ctx.diary)


def restart(env) -> None:
    """常驻的投影器（重启以后）：跑一轮，做没做完的文件，再跑一轮。"""
    env.project()
    job = RulesJob(env.pool, env.ctx, next(p for p in REGISTRY if p.name == "erase_rules"))
    env.ctx.erase_rules = env.ctx.diary.parent / "删除规则.md"
    job.step()
    env.project()
    job.step()


def folders(env) -> list:
    return [env.ctx.blobs.root, *([env.ctx.diary] if env.ctx.diary.exists() else [])]


def left(env) -> dict:
    return everywhere(env, WORDS, *folders(env))


def env_rows(env, sql: str) -> list[dict]:
    with env.pool.connection() as conn:
        return conn.execute(sql).fetchall()


def undone(env) -> int:
    return env.scalar("SELECT (SELECT count(*) FROM erase_files WHERE done_at IS NULL) + (SELECT count(*) FROM diary_days)")


def rewriting(env):
    """put_bytes 写的是不是已经收下的一批（改写归档；删除记录自己那一批、新收的一批也用它写）。"""
    batches = set(env.scalar("SELECT array_agg(object_key) FROM batches"))
    return lambda key, data: key in batches


# ───────────── 两次删除交错 ─────────────

def test_two_erases_rewrite_the_same_batch(env, monkeypatch):
    """同一批里两条，两次删除各删一条：甲读了这一批、筛好了要换上去的一份，乙这时删了另一条、也改写了这一批。
    甲接着写，不能把乙删掉的那一行写回去。"""
    env.w.upload([note("n1", "kd7one", D + "10:00:00"), note("n2", "kd7two", D + "11:00:00"), note("n3", "留下的", D + "12:00:00")])
    env.project()
    gate = stop(monkeypatch, env.ctx.blobs, "put_bytes", when=rewriting(env))
    first = Job(wipe, env, "10:00", "10:30", "iphone:notes")
    gate.reached()
    second = Job(wipe, env, "11:00", "11:30", "iphone:notes")
    settled(env, second)
    gate.go.set()
    first.done(), second.done()
    assert left(env) == {} and undone(env) == 0
    assert everywhere(env, ["留下的"], env.ctx.blobs.root).keys() >= {"records.payload", "search_docs.body"}
    (key,) = [k for k in everywhere(env, ["n3"], env.ctx.blobs.root) if k.startswith("inbox/")]


def test_a_second_erase_wants_the_new_mp4_gone_while_it_is_put_in(env, monkeypatch):
    """甲正把换了黑帧的新 MP4 放进文件库，乙又删了这一段里的另一帧（这个新文件成了要删的）：甲不能把它记成做完，
    留下一个还露着乙删掉那一帧的文件。"""
    env.w.upload([shot(env, D + t, "Claude", "Claude", x) for t, x in (("13:00:00", "kd7one"), ("13:01:00", "kd7two"), ("13:02:00", "留下"))])
    env.w.upload([video(env, [(D + "13:00:00", "red"), (D + "13:01:00", "lime"), (D + "13:02:00", "yellow")])])
    env.project()
    gate = stop(monkeypatch, env.ctx.blobs, "put_file", when=lambda key, path: "erase-" in path)
    first = Job(wipe, env, "13:00", "13:00:30", "mac:screen")
    gate.reached()
    second = Job(wipe, env, "13:01", "13:01:30", "mac:screen")
    settled(env, second)
    gate.go.set()
    first.done(), second.done()
    restart(env)
    mp4 = [colors(p.read_bytes()) for p in env.ctx.blobs.root.joinpath("blobs").rglob("*") if p.is_file()]
    assert len(mp4) == 1 and near(mp4[0][0], BLACK) and near(mp4[0][1], BLACK) and not near(mp4[0][2], BLACK)
    assert undone(env) == 0 and left(env) == {}


def test_a_video_tool_that_hangs(env, tmp_path, monkeypatch):
    """MP4 的文件坏得让 ffprobe、ffmpeg 一直不返回：过了时限算这一件没做成，记着，不算做完，别的文件照做；好了以后接着做完。"""
    keep, gone = shot(env, D + "14:00:00", "Claude", "Claude", "留下"), shot(env, D + "13:00:00", "Claude", "Claude", "kd7one")
    env.w.upload([keep, gone])
    env.w.upload([video(env, [(D + "13:00:00", "magenta"), (D + "14:00:00", "yellow")])])
    env.project()
    held_up = stop(monkeypatch, erase, "finish_files")
    job = Job(wipe, env, "13:00", "13:10", "mac:screen")            # 新 MP4 编好、提交了，还没放进去
    held_up.reached()
    tools = tmp_path / "hangs"
    tools.mkdir()
    for name in ("ffmpeg", "ffprobe"):
        (tools / name).write_text("#!/bin/sh\nexec sleep 600\n")
        (tools / name).chmod(0o755)
    with monkeypatch.context() as m:
        m.setenv("PATH", f"{tools}:/bin:/usr/bin")
        m.setattr(video_tools, "LIMIT", 0.5)
        held_up.go.set()
        rep = job.done()
        assert [e for _, e in rep["errors"]] and "TimeoutExpired" in rep["errors"][0][1]
        assert rep["pending"]["videos"] == 1 and "还没做完" in erase.text(rep)
        for work in (lambda: video_tools.size(b"x"), lambda: video_tools.count(b"x"), lambda: video_tools.frame_jpeg(b"x"), lambda: video_tools.black_frames(b"x", {0})):
            with pytest.raises(subprocess.TimeoutExpired):
                work()
    env.project()
    restart(env)
    assert undone(env) == 0 and left(env) == {}


def test_screenpipe_is_reached_without_the_proxy(env, monkeypatch):
    """系统开着代理：删 Screenpipe 那边的一段是本机的接口，不走代理（时间段、令牌都不出本机）。"""
    got = []

    class Screenpipe(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            got.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))["local_only"]))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a) -> None:
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Screenpipe)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")                # 没人听的口：走了代理就连不上
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    env.w.upload([note("n1", "kd7one", D + "13:00:00")])
    env.project()
    s = dataclasses.replace(env.http.app.state.settings, screenpipe_url=f"http://127.0.0.1:{server.server_port}", screenpipe_token="made-up")
    args = SimpleNamespace(what="range", t_from=D + "12:59:00+00:00", t_to=D + "13:01:00+00:00", source=None, app=None, turns=False, execute=True)
    assert "已删除" in erase.text(erase.cli(args, s, env.pool))
    server.shutdown()
    assert got == [("/data/delete-range", True)] and left(env) == {}


def test_a_frame_listed_in_two_segments_is_black_in_both(env):
    """同一帧列在两段里（同一批截图又压了一次）、同一段里列了两遍：每一处都换黑。后来又到的一段也是。"""
    env.w.upload([shot(env, D + "13:00:00", "WeChat", "x", "kd7page"), shot(env, D + "13:20:00", "Claude", "y", "留下的")])
    red, blue = (D + "13:00:00", "red"), (D + "13:20:00", "blue")
    parts = [video(env, [red, blue]), video(env, [red, red, blue]), video(env, [red, blue, red])]
    for n, r in enumerate(parts):
        r["ext_id"] += f"-{n}"
    env.w.upload(parts[:2])
    env.project()
    wipe(env, "13:00", "13:10")
    env.w.upload(parts[2:])
    restart(env)
    for r, want in zip(parts, (["kd7", ""], ["kd7", "kd7", ""], ["kd7", "", "kd7"])):
        with env.pool.connection() as conn:
            now = conn.execute("SELECT r.payload, b.sha256 FROM records r JOIN record_blobs b ON b.record_seq = r.seq WHERE r.ext_id = %s"
                               " ORDER BY r.seq DESC LIMIT 1", (r["ext_id"],)).fetchone()
        got = colors(env.ctx.blobs.get_bytes(blob_key(now["sha256"])))
        assert [near(c, BLACK) for c in got] == [bool(w) for w in want]
        assert [f.get("erased", False) for f in now["payload"]["frames"]] == [bool(w) for w in want]
        assert not env.ctx.blobs.has(blob_key(r["blobs"][0]["sha256"]))                                  # 带着画面的原文件没了
    assert undone(env) == 0


def test_a_copied_version_does_not_hide_the_batch_it_came_from(env):
    """总账里补写的一版：内容照抄以前的一版，batch_sha256 指的是来源说“没变”的那一批。原来那一批、说“没变”的那一批，
    封存的文件里那一行都要去掉：改写时按一行自己的身份认，不看哪一版记着哪一批。"""
    n1 = note("n1", "kd7one", D + "13:00:00")
    env.w.upload([n1, note("n2", "留下的甲", D + "14:00:00")])
    env.w.upload([n1, note("n3", "留下的乙", D + "14:01:00")])
    env.project()
    batches = [r["batch_sha256"] for r in env_rows(env, "SELECT batch_sha256 FROM batches ORDER BY received_at")]
    with env.pool.connection() as conn:
        conn.execute("INSERT INTO records (source_id, kind, ext_id, content_sha256, t_event, t_captured, device_id, batch_sha256, gone, payload)"
                     " SELECT source_id, kind, ext_id, 'copy', t_event, t_captured + interval '1 second', device_id, %s, gone, payload FROM records"
                     " WHERE ext_id = 'n1'", (batches[1],))
    wipe(env, "13:00", "13:10")
    restart(env)
    assert left(env) == {} and undone(env) == 0
    assert everywhere(env, ["留下的甲"], *folders(env)) and everywhere(env, ["留下的乙"], *folders(env))


@pytest.mark.parametrize("how", ["又搬来一遍", "又搬来一遍，没提交成", "临时文件坏了"])
def test_the_new_mp4_has_only_one_copy_waiting(env, monkeypatch, how):
    """收下一段（换黑一帧）、提交了，还没放进文件库，同一个新文件又编了一份：先编的那份当场删掉，
    不留在 tmp/ 里没人管：之后再删这一段里的另一帧，它还露着那一帧。"""
    env.w.upload([shot(env, D + t, app, "窗口", x) for t, app, x in (("14:00:00", "WeChat", "kd7one"), ("14:01:00", "Safari", "kd7two"), ("14:02:00", "Claude", "留下"))])
    env.project()
    wipe(env, "14:00", "14:01")
    seg = segment(env, [(D + "14:00:00", "lime"), (D + "14:01:00", "red"), (D + "14:02:00", "blue")])
    gate = stop(monkeypatch, erase, "finish_files")
    first = Job(env.w.upload, [seg])
    gate.reached()
    waiting = lambda: list(Path(env.ctx.blobs.tmp_dir()).glob("erase-*"))      # noqa: E731
    (one,) = waiting()
    if how == "临时文件坏了":
        one.write_bytes(one.read_bytes() + b"x")
    elif how == "又搬来一遍":
        again(env, seg)
    else:
        with monkeypatch.context() as m, pytest.raises(UploadError, match="500"):
            m.setattr(ingest, "_seal", lambda *a: (_ for _ in ()).throw(RuntimeError("断在提交以前")))
            again(env, seg)
    gate.go.set()
    first.done()
    assert undone(env) == 0 and waiting() == []
    if how == "又搬来一遍，没提交成":                # 传了文件、那一批没成：搬运器再来
        again(env, seg)
    assert pictures(env) == [["black", "red", "blue"]]
    wipe(env, "14:01", "14:02")
    assert pictures(env) == [["black", "black", "blue"]] and waiting() == [] and undone(env) == 0


# ───────────── 提交以后出错 ─────────────

@pytest.mark.parametrize("what", ["文件", "日记", "办的事", "记住的事", "Screenpipe"])
def test_an_error_after_the_commit_still_says_what_was_erased(env, tmp_path, monkeypatch, what):
    """提交了就是删了：后面哪一步出错，都照样给编号和还剩几样，别的几步照做，命令打出是哪一步没做成（不带内容）。"""
    env.w.upload([note("n1", "kd7", D + "14:01:00")])
    files, calls, pushes = memory.Files(env.pool, env.ctx.blobs, 1 << 20, tmp_path / "关于我.md", tmp_path / "我的习惯.md"), [], []
    broken = {"文件": (erase, "finish_files"), "日记": (summary, "write_diaries"), "办的事": (erase, "drop_errands"),
              "记住的事": (memory, "push"), "Screenpipe": (erase, "drop_ranges")}
    for name, (owner, fn) in broken.items():
        def work(*a, _name=name, _real=getattr(owner, fn), **kw):
            if _name == "记住的事":
                pushes.append(1)
                if len(pushes) == 1:                  # 删以前那一次
                    return _real(*a, **kw)
            calls.append(_name)
            if _name == what:
                raise ValueError("天王盖地虎")
            return _real(*a, **kw)
        monkeypatch.setattr(owner, fn, work)
    told = []
    rep = erase.execute(env.pool, env.ctx.blobs, Scope(utc(D + "14:00:00"), utc(D + "14:02:00")), by="测试", screenpipe=fake_screenpipe(told),
                        diary=env.ctx.diary, errands=tmp_path / "errand", memory_files=files)
    assert rep["seq"] == env.scalar("SELECT erased_by FROM records WHERE ext_id = 'n1'") and sorted(calls) == sorted(broken)
    assert len(told) == (what != "Screenpipe") and rep["pending"]["screenpipe"] == (what == "Screenpipe")
    (error,) = rep["errors"]
    assert "ValueError" in error[1]
    said = erase.text(rep)
    assert f"删除记录 {rep['seq']}" in said and f"没做成：{error[0]}" in said and "天王盖地虎" not in said


# ───────────── 日记 ─────────────

def diary_model(env) -> tuple[FakeModel, Clock, object]:
    """13 点、14 点各一帧；13 点的总结里有要删的字。做完 13 点的，14 点的还没到时候。"""
    env.w.upload([shot(env, D + "13:00:00", "Claude", "Claude", "kd7one", "gray"), shot(env, D + "14:00:00", "Claude", "Claude", "留下", "gray")])
    env.project()
    clock = Clock(D + "14:10:00")
    model = FakeModel(clock, loaded=QWEN)
    model.answers["2026-12-08 13:00–14:00"] = {"summary": "说了 kd7one。", "blocks": [], "entities": []}
    d = worker(env, model, clock)
    run(env, d)
    assert "kd7one" in env.ctx.diary.joinpath("2026-12-08.md").read_text()
    return model, clock, d


def test_the_diary_written_late_does_not_bring_it_back(env, monkeypatch):
    """后台活写完 14 点的总结，正要重写这一天的日记（已经读好了带着 13 点那一段的内容），这时删了 13 点：
    日记最后写成的是删完的样子。"""
    _, clock, d = diary_model(env)
    clock.set(D + "15:30:00")
    gate = stop(monkeypatch, summary, "render", after=True)
    late = Job(run, env, d)
    gate.reached()
    second = Job(wipe, env, "13:00", "13:30", "mac:screen")
    settled(env, second)
    gate.go.set()
    second.done(), late.done()
    text = env.ctx.diary.joinpath("2026-12-08.md").read_text()
    assert "kd7" not in text and "14:00–15:00" in text
    restart(env)
    assert left(env) == {}


def test_the_summary_goes_at_once_even_if_the_clock_went_back(env):
    """这台 Mac 的钟往回拨过：总账里的记录收到的时刻比现在晚。那一小时的总结照样当场删；只有这一批刚收进来就补删的，不动已经写好的总结。"""
    received = "ALTER TABLE records ALTER t_received SET DEFAULT now()"
    with env.pool.connection() as conn:
        conn.execute(f"{received} + interval '1 day'")
    try:
        diary_model(env)
    finally:
        with env.pool.connection() as conn:
            conn.execute(received)
    written = lambda: env.scalar("SELECT count(*) FROM screen_summaries WHERE level = 'hour'")      # noqa: E731
    assert written() == 1
    wipe(env, "13:20", "13:30", "mac:screen")
    assert env.w.upload([shot(env, D + "13:21:00", "Claude", "Claude", "晚到的")])["refused"] == 1 and written() == 1
    assert env.scalar("SELECT min(t_received) > now() FROM records WHERE kind = 'screen.frame' AND erased_by IS NULL")
    wipe(env, "13:00", "13:10", "mac:screen")
    assert written() == 0 and not env.ctx.diary.joinpath("2026-12-08.md").exists()


# ───────────── 投影器读好了，还没写 ─────────────

def everything(env) -> None:
    """8090 收得进来的每一种，各带要删的字：帧（自带图的、在 MP4 里的）、界面元素、事件、消息、放不下另存了全文的文档、邮件、日历、备忘、健康。"""
    elements = zstandard.ZstdCompressor().compress(json.dumps([{"text": "kd7elements"}]).encode())
    ld = {"@context": "http://schema.org", "@type": "FlightReservation", "reservationNumber": "KD7PNR", "underName": {"@type": "Person", "name": "kd7person"},
          "reservationFor": {"@type": "Flight", "flightNumber": "938", "airline": {"@type": "Airline", "iataCode": "CA"},
                             "departureAirport": {"@type": "Airport", "iataCode": "LHR"}, "departureTime": "2027-01-02T10:00:00+00:00",
                             "arrivalAirport": {"@type": "Airport", "iataCode": "PEK"}, "arrivalTime": "2027-01-02T20:00:00+00:00"}}
    eml = make_eml("kd7subject", "kd7body", html=f'<html><head><script type="application/ld+json">{json.dumps(ld)}</script></head><body>kd7html</body></html>')
    mail, files = email_record(env.w, eml, t=D + "13:03:00")
    f1, f2 = (shot(env, D + t, "WeChat", "kd7window", x, c) for t, x, c in (("13:00:00", "kd7frame", "magenta"), ("13:01:00", "kd7mp4", None)))
    env.w.upload([
        f1, f2, shot(env, D + "14:30:00", "Claude", "Claude", "留下的一帧"), mail,
        {"source": "mac:screen", "kind": "screen.elements", "ext_id": f1["ext_id"], "t_event_ms": f1["t_event_ms"], "payload": {"rows": 1},
         "blobs": [{"sha256": env.w.put_blob(elements, "application/zstd"), "role": "original", "mime": "application/zstd"}]},
        {"source": "mac:screen", "kind": "screen.ui_event", "ext_id": "u1", "t_event_ms": ms(D + "13:00:05"),
         "payload": {"app_name": "WeChat", "element_value": "kd7event", "frame_ext_id": f1["ext_id"]}},
        {"source": "mac:screen", "kind": "screen.message", "ext_id": "m1", "t_event_ms": ms(D + "13:00:10"),
         "payload": {"app": "WeChat", "app_id": "com.tencent.xinWeChat", "conversation": "kd7chat", "actor": "kd7actor", "body": "kd7message"}},
        cut_short(env, "screen.document", "doc1", ms(D + "13:00:20"), {"app": "WeChat", "title": "kd7doc", "body": "一段很长的字 kd7whole " * 50}),
        {"source": "iphone:calendar", "kind": "calendar.event", "ext_id": "c1", "t_event_ms": ms(D + "13:02:00"),
         "t_event_end_ms": ms(D + "14:02:00"), "payload": {"title": "kd7calendar", "place": "kd7place"}},
        {"source": "iphone:health", "kind": "health.sample", "ext_id": "h1", "t_event_ms": ms(D + "13:03:00"),
         "payload": {"type": "heart_rate", "value": 62, "device": "kd7watch"}},
        note("n1", "kd7note", D + "13:02:00"), note("n2", "留下的笔记", D + "14:40:00")], files)
    env.w.upload([video(env, [(D + "13:01:00", "magenta"), (D + "14:30:00", "yellow")])])
    env.w.upload([memo(env, "v1", D + "13:04:00", b"kd7audio" * 50, note="kd7memo")])


@pytest.mark.parametrize("name", [p.name for p in REGISTRY if p.name not in ("gateway_codes", "chat", "erase_rules")])
def test_a_projector_that_already_read_the_records(env, monkeypatch, name):
    """投影器把这一批读进了内存，还没写；这时删除跑完。它接着写，不能把删掉的写回来：删除一返回就哪儿都查不出。"""
    everything(env)
    p = next(p for p in REGISTRY if p.name == name)
    if before := REGISTRY[:REGISTRY.index(p)]:         # 空的会当成全部
        run_all(env.pool, env.ctx, before)
    assert left(env)
    gate = stop(monkeypatch, projections, "_handle", when=lambda ctx, cur, q, rec, multi: q.name == name)
    late = Job(run_all, env.pool, env.ctx, [p])
    gate.reached()
    second = Job(wipe, env, "13:00", "13:30")
    settled(env, second)
    gate.go.set()
    second.done(), late.done()
    got = left(env)
    assert {k: n for k, n in got.items() if not k.startswith("blobs/")} == {}
    restart(env)
    assert left(env) == {} and undone(env) == 0
    assert everywhere(env, ["留下的"], *folders(env))


def test_a_batch_starts_with_nothing_left_from_a_failed_one(env, monkeypatch):
    """向量投影器这一批失败了两次（整批一次，单独重算那 10 分钟又一次），读进内存的字还攒着没写；这之间删除跑完。
    下一批从空的开始，不把攒着的写进去。"""
    env.w.upload([shot(env, D + "13:00:00", "WeChat", "x", "kd7page")])
    env.project()
    with env.pool.connection() as conn:
        projections.touch(conn, ["vectors"], "mac:screen", utc(D + "13:00"))
    p, real = next(p for p in REGISTRY if p.name == "vectors"), describe.docs

    def broken(*a):
        raise RuntimeError("连接断了")
    monkeypatch.setattr(describe, "docs", broken)
    with pytest.raises(RuntimeError):
        run_all(env.pool, env.ctx, [p])
    monkeypatch.setattr(describe, "docs", real)
    wipe(env, "13:00", "13:30")
    restart(env)
    assert left(env) == {}


# ───────────── 模型答完才写的 ─────────────

def held(env, monkeypatch, *a, **kw) -> tuple:
    """一次删除：改完了、还没提交，停在那儿。返回（它的线程，放行的 Gate）。"""
    gate = stop(monkeypatch, erase, "_write", after=True)
    job = Job(wipe, env, *a, **kw)
    gate.reached()
    return job, gate


def test_a_description_stored_while_the_erase_is_not_committed(env, monkeypatch):
    env.w.upload([shot(env, D + "13:00:00", "Claude", "Claude", "kd7one", "gray"), shot(env, D + "13:30:00", "Claude", "Claude", "留下", "gray")])
    env.project()
    clock = Clock(D + "13:40:00")
    model = FakeModel(clock, loaded=QWEN)
    model.answers["13:00:00"] = {"what": "看 kd7one", "details": [], "entities": [], "category": "工作"}
    d = worker(env, model, clock)
    d.pinged = clock()
    first = {}

    def erase_now(_):
        if not first:
            first["job"] = held(env, monkeypatch, "13:00", "13:10", "mac:screen")
    model.after_chat = erase_now
    late = Job(d.step)
    while "job" not in first:
        late.join(0.01)
        assert late.is_alive() or "job" in first
    job, gate = first["job"]
    settled(env, late)
    gate.go.set()
    job.done(), late.done()
    assert {k for k in left(env) if not k.startswith("blobs/")} == set()


def test_a_summary_stored_while_the_erase_is_not_committed(env, monkeypatch):
    """总结写之前核对过资料没变，核对完、写以前删除插进来：不能再写。"""
    env.w.upload([shot(env, D + "13:00:00", "Claude", "Claude", "kd7one", "gray"), shot(env, D + "13:30:00", "Claude", "Claude", "留下", "gray")])
    env.project()
    clock = Clock(D + "13:50:00")
    model = FakeModel(clock, loaded=QWEN)
    model.answers["2026-12-08 13:00–14:00"] = {"summary": "说了 kd7one。", "blocks": [], "entities": []}
    d = worker(env, model, clock)
    run(env, d)
    clock.set(D + "14:10:00")
    gate = stop(monkeypatch, summary, "stands", after=True)
    late = Job(d.step)
    gate.reached()
    second = Job(wipe, env, "13:00", "13:10", "mac:screen")
    settled(env, second)
    gate.go.set()
    late.done(), second.done()
    assert {k for k in left(env) if not k.startswith("blobs/")} == set()


def test_a_failed_transcript_stored_while_the_erase_is_not_committed(env, monkeypatch):
    """转写出错的原因里带着字：和它一起写的出错记录也不能留下。"""
    from local_helper import transcribe
    rec = memo(env, "v1", D + "13:04:00")
    env.w.upload([rec])
    env.project()
    asr = FakeAsr()
    asr.said[sha(rec)] = transcribe.Failed("听成了 kd7one")
    w = voice_worker(env, asr)
    gate = stop(monkeypatch, projections.voice, "touch")            # 写进那一行、记下出错以后，提交以前
    late = Job(w.step)
    gate.reached()
    second = Job(wipe, env, "13:00", "13:10", "iphone:voice")
    settled(env, second)
    gate.go.set()
    late.done(), second.done()
    assert left(env) == {}


def test_names_scanned_together_with_an_erased_line(env):
    """扫名字一次问好几行：答坏了的原话、别的行上记的名字，都不能带着删掉的那一行的字留下来。"""
    env.w.upload([note("n1", "kd7one 约了 kd7two", D + "13:00:00"), note("n2", "留下的一句话", D + "14:40:00")])
    env.project()
    clock = Clock(D + "15:00:00")
    model = FakeModel(clock, loaded=QWEN)
    model.names = ['{"names": [{"text": "kd7one"'] * 3
    d = worker(env, model, clock)
    d.pinged = clock()
    d.step()
    assert len(model.scans) == 3 and env.scalar("SELECT count(*) FROM name_lines WHERE scanned_at IS NOT NULL") == 2
    wipe(env, "13:00", "13:10", "iphone:notes")
    assert left(env) == {}


# ───────────── 文件：放进去并登记，和查没人用再删 ─────────────

def test_an_upload_between_the_check_and_the_delete(env, monkeypatch):
    """清理查过没有记录在用、正要删文件，同一个文件这时又传上来、被另一条记录用上：文件要还在。"""
    data = b"kept by another record"
    f = env.w.put_blob(data, "text/plain")
    file = [{"sha256": f, "role": "original", "mime": "text/plain"}]
    env.w.upload([note("n1", "kd7one", D + "13:00:00", blobs=file)])
    env.project()
    gate = stop(monkeypatch, env.ctx.blobs, "delete")
    first = Job(wipe, env, "13:00", "13:10", "iphone:notes")
    gate.reached()

    def again() -> dict:
        w = Client(token=env.w.headers["Authorization"].removeprefix("Bearer "), http=env.http)
        w.put_blob(data, "text/plain", source="iphone:notes")
        return w.upload([note("n2", "另一条也用它", D + "14:00:00", blobs=file)])
    second = Job(again)
    settled(env, second)
    gate.go.set()
    first.done()
    assert second.done()["new"] == 1
    restart(env)
    assert env.ctx.blobs.get_bytes(blob_key(f)) == data and left(env) == {}


def test_a_cleanup_between_putting_a_file_in_and_registering_it(env, monkeypatch):
    """文件放进了文件库、还没登记，清理这时来查：没登记的不能当成没人用删掉。"""
    data = b"put in, not registered yet"
    f = env.w.put_blob(data, "text/plain")
    file = [{"sha256": f, "role": "original", "mime": "text/plain"}]
    env.w.upload([note("n1", "kd7one", D + "13:00:00", blobs=file)])
    held_up = stop(monkeypatch, erase, "finish_files")
    first = Job(wipe, env, "13:00", "13:10", "iphone:notes")     # 提交了，文件还没清
    held_up.reached()
    gate = stop(monkeypatch, ingest, "register_blob")
    second = Job(env.w.put_blob, data, "text/plain")
    gate.reached()
    held_up.go.set()
    settled(env, first)
    gate.go.set()
    second.done(), first.done()
    assert env.w.upload([note("n2", "另一条也用它", D + "14:00:00", blobs=file)])["new"] == 1
    assert env.ctx.blobs.get_bytes(blob_key(f)) == data


def test_a_file_another_record_still_uses(env):
    """附件被另一条合法记录用着：删完还在、还打得开。"""
    data = b"shared attachment"
    file = [{"sha256": env.w.put_blob(data, "text/plain"), "role": "original", "mime": "text/plain"}]
    env.w.upload([note("n1", "kd7one", D + "13:00:00", blobs=file), note("n2", "留下的", D + "14:00:00", blobs=file)])
    env.project()
    wipe(env, "13:00", "13:10", "iphone:notes")
    restart(env)
    r = env.http.get(f"/v1/blobs/sha256:{file[0]['sha256']}", headers=env.r.headers)
    assert r.status_code == 200 and r.content == data and left(env) == {}


# ───────────── 断在任何一步 ─────────────

class Killed(BaseException):
    """进程没了。"""


STEPS = {"提交以后，什么文件都没动": (erase, "finish_files", False), "改写归档以前": ("blobs", "put_bytes", False),
         "改写归档以后，没记做完": ("blobs", "put_bytes", True), "删文件以前": ("blobs", "delete", False),
         "删文件以后，没记做完": ("blobs", "delete", True), "放进新 MP4 以前": ("blobs", "put_file", False),
         "放进新 MP4 以后，没记做完": ("blobs", "put_file", True), "写日记以前": (summary, "render", False)}


@pytest.mark.parametrize("step", STEPS)
def test_killed_at_any_step_then_restarted(env, monkeypatch, step):
    """收尾做到一半进程没了：没做的都还记着（没有记成做完、其实没做的），重启以后做完。"""
    everything(env)
    clock = Clock(D + "15:30:00")
    model = FakeModel(clock, loaded=QWEN)
    model.answers["2026-12-08 13:00–14:00"] = {"summary": "说了 kd7one。", "blocks": [], "entities": []}
    env.project()
    d = worker(env, model, clock)
    run(env, d)
    assert "kd7one" in env.ctx.diary.joinpath("2026-12-08.md").read_text()
    owner, name, after = STEPS[step]
    owner = env.ctx.blobs if owner == "blobs" else owner
    with monkeypatch.context() as m:
        real, when = getattr(owner, name), rewriting(env) if name == "put_bytes" else lambda *a: True

        def dies(*a, **kw):
            if not when(*a, **kw):
                return real(*a, **kw)
            if after:
                real(*a, **kw)
            raise Killed
        m.setattr(owner, name, dies)
        with pytest.raises(Killed):
            wipe(env, "13:00", "13:30")
    assert {k for k in left(env) if "." in k and not k.endswith((".md", ".jsonl", ".zst", ".gz"))} == set()      # 库里提交时就没有了
    restart(env)
    assert left(env) == {} and undone(env) == 0
    assert not list(env.ctx.blobs.root.joinpath("tmp").iterdir())


# ───────────── 文件库在哪儿 ─────────────

def test_relative_paths_are_under_the_project_wherever_it_runs(tmp_path, monkeypatch):
    """设置里的相对路径按项目目录算，不看当前目录：没写的、写在 .env 里的、写成空的都一样。绝对路径原样。"""
    monkeypatch.chdir(tmp_path)
    for name in PATHS:
        monkeypatch.delenv(name, raising=False)
    s = Settings.from_env()
    assert s.blob_dir == str(ROOT / "data/archive") and s.diary_dir == str(ROOT / "docs/总结")
    fields = {f for f, _ in PATHS.values()}
    assert all(Path(v).is_absolute() for f in fields if (v := getattr(s, f)))
    for name in PATHS:
        monkeypatch.setenv(name, "./somewhere/x")
    assert {f: getattr(Settings.from_env(), f) for f in fields} == {f: str((home() if f == "model_choice" else ROOT) / "somewhere/x") for f in fields}          # 在用哪个型号只记在主目录（config.home）
    monkeypatch.setenv("LOCAL_HELPER_BLOB_DIR", str(tmp_path / "archive"))
    assert Settings.from_env().blob_dir == str(tmp_path / "archive")
    monkeypatch.setenv("LOCAL_HELPER_BLOB_DIR", "")
    assert Settings.from_env().blob_dir == str(ROOT / "data/archive")
    # 每一项路径都在 config.PATHS 里：以后加的也要按项目目录算，测试自己建的 Settings 里也是空的。只有 model_env 不在：它总是主目录的 .env，有意不看环境变量（config.py 开头），没有相对的写法
    assert {f.name for f in dataclasses.fields(Settings) if f.name.endswith(("_dir", "_socket", "_file_sandbox", "_file_production"))
            or str(getattr(s, f.name)).startswith("/")} - {"model_env"} == fields and Path(s.model_env).is_absolute()


def test_no_library_no_erase(env, tmp_path):
    """文件库的目录不在：报错，不建一个空的；什么都没删。"""
    with pytest.raises(FileNotFoundError, match="LOCAL_HELPER_BLOB_DIR"):
        BlobStore(str(tmp_path / "wrong"))
    assert not (tmp_path / "wrong").exists()


def test_the_wrong_library_is_not_counted_as_done(env, tmp_path):
    """拿着另一个目录（在，里面没有这些文件）跑彻底删除：库里照删，文件一个都没见过——不记成做完，说出来；
    常驻的投影器拿着对的那个，接着做完。"""
    data = b"kd7file"
    env.w.upload([note("n1", "kd7one", D + "13:00:00", blobs=[{"sha256": env.w.put_blob(data, "text/plain"), "role": "original",
                                                              "mime": "text/plain"}])])
    env.project()
    (tmp_path / "wrong").mkdir()
    rep = erase.execute(env.pool, BlobStore(str(tmp_path / "wrong")), Scope(utc(D + "13:00"), utc(D + "13:10")), by="测试",
                        screenpipe=fake_screenpipe([]), diary=env.ctx.diary)
    assert rep["pending"]["files"] == 1 and rep["pending"]["batches"] == 1 and len(rep["errors"]) == 2
    said = erase.text(rep)
    assert "还没做完" in said and "里没有这个文件" in said and undone(env) == 2
    restart(env)
    assert undone(env) == 0 and left(env) == {}


@pytest.mark.parametrize("after", [False, True])
def test_a_file_already_deleted_by_a_run_that_died_is_done(env, monkeypatch, after):
    """删到一半进程没了：文件已经删了、没记做完的，重启以后算做完，不当成没见过。"""
    env.w.upload([note("n1", "kd7one", D + "13:00:00", blobs=[{"sha256": env.w.put_blob(b"kd7file", "text/plain"), "role": "original",
                                                              "mime": "text/plain"}])])
    env.project()
    with monkeypatch.context() as m:
        real = env.ctx.blobs.delete

        def dies(key):
            if after:
                real(key)
            raise Killed
        m.setattr(env.ctx.blobs, "delete", dies)
        with pytest.raises(Killed):
            wipe(env, "13:00", "13:10")
    assert undone(env) >= 1
    with env.pool.connection() as conn:
        assert erase.finish_files(conn, env.ctx.blobs) == []
    assert undone(env) == 0 and left(env) == {}


def test_reminders_added_from_another_directory_are_archived_in_the_library(env, tmp_path, monkeypatch):
    """在别的目录里跑 local-helper secretary remind：封存的那一批进的是文件库，不是当前目录下另建的一个。"""
    from local_helper.secretary import cli as secretary_cli
    lib = ROOT / "data" / "archive"
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LOCAL_HELPER_BLOB_DIR", raising=False)
    seen = []
    monkeypatch.setattr(secretary_cli, "BlobStore", lambda root: seen.append(root) or env.ctx.blobs)
    monkeypatch.setenv("LOCAL_HELPER_DSN", DSN)
    here = {p.name for p in tmp_path.iterdir()}
    assert secretary_cli.main(["remind", "--at", "2027-01-02T09:00", "买鸡蛋"]) == 0
    assert seen == [str(lib)] and {p.name for p in tmp_path.iterdir()} == here


# ───────────── 出错的原因、日志 ─────────────

def test_errors_keep_no_words_where_an_erase_cannot_reach(env, monkeypatch, caplog):
    """出错的原因里可能抄着记录里的字（模型的回答、数据库的 DETAIL）。挂在一条记录上的（projection_errors）留着原因，删它时跟着删；
    日志、投影器卡住的原因、后台活的错挂不到哪一条上，只写类型和行号。"""
    from local_helper.projections.search import SearchProjector

    env.w.upload([note("n1", "kd7one", D + "13:00:00"), note("n2", "留下的", D + "14:00:00")])
    real = SearchProjector.project

    def broken(self, ctx, cur, head, *a):
        raise ValueError(f"DETAIL: Failing row contains ({head['payload']})")
    with monkeypatch.context() as m:
        m.setattr(SearchProjector, "project", broken)
        env.project()
    assert "kd7one" in env.scalar("SELECT error FROM projection_errors WHERE error LIKE '%%kd7one%%'")
    assert "ValueError" in caplog.text and "kd7" not in caplog.text
    assert SearchProjector.project is real

    def step():                                                       # 后台活出了错
        raise ValueError("模型答的是 kd7one")
    p = next(p for p in REGISTRY if p.name == "screen_descriptions")
    with monkeypatch.context() as m:
        m.setattr(projections.time, "sleep", lambda s: (_ for _ in ()).throw(Killed()))
        with pytest.raises(Killed):
            projections._work(env.pool, p, step)
    assert env.scalar("SELECT state->>'error' FROM projections WHERE name = 'screen_descriptions'").startswith("ValueError（")

    wipe(env, "13:00", "13:10")
    with monkeypatch.context() as m:                                  # 清删除记录时出错：停在那儿，原因里没有字
        m.setattr(SearchProjector, "clear", lambda *a: (_ for _ in ()).throw(ValueError("kd7one")))
        env.project()
        assert "清不掉删除记录" in env.scalar("SELECT last_error FROM projections WHERE name = 'search'")
        assert left(env) == {}
    restart(env)
    assert left(env) == {} and "kd7" not in caplog.text and undone(env) == 0


def test_vectors_of_erased_text_go_with_it(env):
    """删掉的那段字算出来的向量，缓存里的也当场删；别的记录也有同样一段字的留着。"""
    env.w.upload([note("n1", "kd7one", D + "13:00:00"), note("n2", "两条都有", D + "13:01:00"), note("n3", "两条都有", D + "14:00:00")])
    env.project()
    n = env.scalar("SELECT count(*) FROM embed_cache")
    wipe(env, "13:00", "13:10")
    assert env.scalar("SELECT count(*) FROM embed_cache") == n - 1
    assert env.scalar("SELECT count(*) FROM embed_cache e JOIN chunks c USING (text_sha256) WHERE c.text LIKE '%%两条都有%%'") == 1
