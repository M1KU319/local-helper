"""彻底删除和 Screenpipe 那边（local_helper/erase.py，docs/删除.md「Screenpipe 那边」）：先提交这边的、记下窗，再叫它删；
断在哪一步，窗都在，它那边没删成的一直再叫。搬运器一张表一张表各搬各的：对话的标题留到三张表都搬过了窗尾。
真的接口、数据库、ffmpeg，Screenpipe 是假的，数据是编的。"""

from __future__ import annotations

import json

import httpx
import pytest
from conftest import ms, note
from late import everywhere
from test_erase import live, utc
from test_erase_unrecorded import A, B, C, D, pictures, segment, without
from test_screen_descriptions import shot
from test_screenpipe_collector import FakeScreenpipe, no_jpeg_copies, sync  # noqa: F401（fixture）

from local_helper import cli, erase
from local_helper.config import Settings
from local_helper.erase import RulesJob, Scope
from local_helper.projections.registry import REGISTRY

SPAN = {"start": "2026-12-08T14:00:30+00:00", "end": "2026-12-08T14:01:29.999000+00:00", "local_only": True}


def answering(work) -> httpx.Client:
    """一个假的 Screenpipe：来一次 delete-range 就做一次 work（返回状态码，或者抛错）。"""
    def handle(request: httpx.Request) -> httpx.Response:
        assert (request.method, request.url.path) == ("POST", "/data/delete-range") and json.loads(request.content) == SPAN
        status = work()
        return httpx.Response(status, json={"frames_deleted": 1} if status == 200 else {"error": "x"})
    return httpx.Client(base_url="http://127.0.0.1:3030", transport=httpx.MockTransport(handle))


def wipe(env, screenpipe) -> dict:
    return erase.execute(env.pool, env.ctx.blobs, Scope(utc(D + "14:00:30"), utc(D + "14:01:30")), by="测试", screenpipe=screenpipe)


def background(env, screenpipe) -> dict:
    """常驻的投影器一分钟一次的后台活跑一遍，返回 local-helper status 里 erase_rules 那一项。"""
    env.ctx.erase_rules, env.ctx.screenpipe = env.ctx.diary.parent / "删除规则.md", screenpipe
    RulesJob(env.pool, env.ctx, next(p for p in REGISTRY if p.name == "erase_rules")).step()
    return next(p for p in env.r.status()["projections"] if p["name"] == "erase_rules")


def three_frames(env) -> dict:
    """三帧，中间那帧要删；MP4 段还没搬来。返回那一段，中间那帧没列：它的行在 Screenpipe 那边已经删了。"""
    env.w.upload([shot(env, A, "Claude", "Claude", "公开一"), shot(env, B, "WeChat", "小王", "天王盖地虎"), shot(env, C, "Claude", "Claude", "公开二")])
    env.project()
    return without(segment(env, [(A, "lime"), (B, "red"), (C, "blue")]), 1)


# ───────────── 先记下窗，再动 Screenpipe ─────────────

def test_nothing_is_asked_of_screenpipe_before_the_window_is_written(env, monkeypatch):
    """叫它删的时候，这边的已经提交了、窗也在；这边没写成，那边一样都没动。"""
    seg, asked = three_frames(env), []

    def work() -> int:
        asked.append((live(env, "kind = 'screen.frame'"), env.scalar("SELECT count(*) FROM erase_scopes"), env.scalar("SELECT count(*) FROM screenpipe_ranges")))
        return 200
    with monkeypatch.context() as m:
        m.setattr(erase, "_write", lambda *a, **kw: (_ for _ in ()).throw(OSError(28, "No space left on device")))
        with pytest.raises(OSError):
            wipe(env, answering(work))
    assert asked == [] and live(env, "kind = 'screen.frame'") == 3
    rep = wipe(env, answering(work))
    assert asked == [(2, 1, 1)] and rep["screenpipe"]["result"] == {"frames_deleted": 1} and (rep["errors"], rep["pending"]["screenpipe"]) == ([], 0)
    (log,) = env.r.get("/v1/records", kind="ledger.erase")["records"]
    assert log["payload"]["screenpipe"] == {"action": "delete-range", "start": SPAN["start"], "end": SPAN["end"]}
    env.w.upload([seg])
    assert pictures(env) == [["lime", "black", "blue"]]


def refuse() -> int:
    return 500


def hang() -> int:
    raise httpx.ReadTimeout("timed out")


def down() -> int:
    raise httpx.ConnectError("Connection refused")


@pytest.mark.parametrize("work, why", [(refuse, "HTTP 500"), (hang, "ReadTimeout"), (down, "ConnectError")], ids=["回了错", "删到一半没回答", "连不上"])
def test_screenpipe_did_not_answer(env, work, why):
    """这边照样删了。命令写明那边还没删、为什么；status 里数得到、写着原因；常驻的每分钟再叫，删掉为止。
    它其实删了一半：之后送来的跨窗的段，没列的那一帧换黑。"""
    seg = three_frames(env)
    rep = wipe(env, answering(work))
    assert live(env, "kind = 'screen.frame'") == 2 and rep["pending"]["screenpipe"] == 1 and why in rep["errors"][0][1]
    said = erase.text(rep)
    assert "那边还没删" in said and why in said and "Screenpipe 那边 1 段没删" in said and "删了 2026" not in said
    env.w.upload([seg])
    assert pictures(env) == [["lime", "black", "blue"]]
    for client in (answering(work), None):
        state = background(env, client)
        assert state["progress"]["pending"]["screenpipe"] == 1 and (why if client else "SCREENPIPE_TOKEN") in state["state"]["files_errors"][0]["error"]
    asked = []
    state = background(env, answering(lambda: asked.append(1) or 200))
    assert asked == [1] and state["progress"]["pending"]["screenpipe"] == 0 and state["state"]["files_errors"] is None
    background(env, answering(lambda: asked.append(1) or 200))
    assert asked == [1]


def test_an_answer_that_is_not_understood_is_not_done(env):
    three_frames(env)
    odd = lambda body: httpx.Client(base_url="http://127.0.0.1:3030", transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body)))  # noqa: E731
    assert wipe(env, odd(b"<html>"))["pending"]["screenpipe"] == 1
    assert background(env, odd(b"[]"))["progress"]["pending"]["screenpipe"] == 1


def test_killed_between_the_commit_and_screenpipe(env, monkeypatch):
    """提交以后、叫 Screenpipe 以前进程没了：窗在，那一段也记着；重启以后接着叫它删，这期间送来的收的时候认得。"""
    class Killed(BaseException):
        pass
    seg, asked = three_frames(env), []
    with monkeypatch.context() as m:
        m.setattr(erase, "drop_ranges", lambda *a: (_ for _ in ()).throw(Killed()))
        with pytest.raises(Killed):
            wipe(env, answering(lambda: 200))
    assert env.w.upload([shot(env, D + "14:01:10", "WeChat", "小王", "天王盖地虎 又一帧"), seg])["refused"] == 1
    assert background(env, answering(lambda: asked.append(1) or 200))["progress"]["pending"]["screenpipe"] == 0 and asked == [1]
    assert pictures(env) == [["lime", "black", "blue"]] and everywhere(env, ["天王盖地虎"], env.ctx.blobs.root) == {}


def test_the_command_says_so_and_fails(env, monkeypatch, capsys):
    """命令的退出码：那边没删成不是 0；没配令牌什么都不做。"""
    three_frames(env)
    base = env.http.app.state.settings
    files = {"errand_dir": str(env.ctx.diary.parent / "errand"), "about_me": str(env.ctx.diary.parent / "a.md"), "habits": str(env.ctx.diary.parent / "h.md")}
    args = ["erase", "range", "--from", D + "14:00:30+00:00", "--to", D + "14:01:30+00:00", "--execute"]
    for token, port in ((None, 1), ("made-up", 1)):       # 1 号口没人听
        s = Settings(**{**vars(base), **files, "screenpipe_token": token, "screenpipe_url": f"http://127.0.0.1:{port}"})
        monkeypatch.setattr(Settings, "from_env", classmethod(lambda cls, s=s: s))
        if token is None:
            with pytest.raises(erase.NotConfigured):
                cli.main(args)
            assert live(env, "kind = 'screen.frame'") == 3
    assert cli.main(args) == 1 and "那边还没删" in capsys.readouterr().out and live(env, "kind = 'screen.frame'") == 2
    assert cli.main([*args[:-1]]) == 0          # 只预演
    assert cli.main(["erase", "range", "--from", D + "14:00:30+00:00", "--to", D + "14:01:30+00:00", "--source", "iphone:notes", "--execute"]) == 0


# ───────────── 对话的标题什么时候清 ─────────────

def cleared(env) -> bool:
    with env.pool.connection() as conn:
        n = erase.clear_titles(conn)
    assert (env.scalar("SELECT title FROM erase_scopes") is None) == bool(n)
    return bool(n)


def test_the_title_waits_for_a_frame_that_comes_after_the_items(env, no_jpeg_copies):
    """有一帧一直搬不成，晚于窗尾的帧、解析、条目都到了：标题留着；那一帧搬成了，靠标题认出来删掉，才清。"""
    sp = FakeScreenpipe()
    sp.add(1, D + "14:00:00+00:00", "WeChat", "小王", "小王：你好")
    sp.add(2, D + "14:00:30+00:00", "WeChat", "小王", "小王：宝塔镇河妖")
    sp.add(3, D + "14:20:00+00:00", "Claude", "Claude", "后来的")
    sp.parse(3, D + "14:20:00.300+00:00", "公开话题", [("[user]", "今天天气不错")])
    sp.broken.add("/frames/2/context")
    cursor = sync(sp.client(), env.w, {})
    env.project()
    rep = erase.execute(env.pool, env.ctx.blobs, Scope(utc(D + "14:00:00"), utc(D + "14:10:00"), app="WeChat", title="小王"), by="测试", screenpipe=None)
    assert rep["records"] == {"screen.elements": 2, "screen.frame": 1} and set(cursor["late"]) == {"frame_id"}     # 没搬成的那一帧，它的界面元素认不出是谁的，一起删
    assert not cleared(env)
    sp.broken.clear()
    cursor = sync(sp.client(), env.w, cursor)
    env.project()
    assert "late" not in cursor and env.r.get("/v1/search", q="宝塔镇河妖", mode="keyword")["results"] == []
    assert everywhere(env, ["宝塔镇河妖"], env.ctx.blobs.root) == {} and cleared(env)


@pytest.mark.parametrize("held, stays", [({}, False), ({"late": {"video_chunk_id": {"ahead": 9, "stuck": {"8": "x"}}}}, False),
                                         ({"late": {"semantic_run_id": {"ahead": 9, "stuck": {"8": "x"}}}}, True),
                                         ({"late": {"semantic_item_id": {"ahead": 9, "stuck": {}}}}, True), ({"frame_id": 4}, True), ({"semantic_item_id": 0}, True), (None, True)],
                         ids=["都到了", "别的表", "解析有没搬成的", "条目停住了", "从头再搬，帧还没到窗尾", "从头再搬，条目还没到窗尾", "没有书签"])
def test_the_title_stays_until_all_three_tables_are_past_the_window(env, held, stays):
    env.w.upload([shot(env, A, "WeChat", "小王", "你好")])
    erase.execute(env.pool, env.ctx.blobs, Scope(utc(D + "14:00:00"), utc(D + "14:10:00"), app="WeChat", title="小王"), by="测试", screenpipe=None)
    later = lambda kind, x, t="14:16:00", **p: {"source": "mac:screen", "kind": kind, "ext_id": x, "t_event_ms": ms(D + t), "payload": {"app": "Claude", **p}}  # noqa: E731
    cursor = None if held is None else {"mac:screen": {"frame_id": 5, "semantic_run_id": 5, "semantic_item_id": 5, "video_chunk_id": 5, **held}}
    recs = [later("screen.frame", "monitor_3-5", screenpipe_frame_id=5, window="Claude", text="公开"), later("screen.semantic_run", "run", id=5, items=[]),
            later("screen.message", "item", id=5, body="公开")]
    for i in range(3):          # 少了哪一种都不清
        env.w.upload([r for r in recs[:i]] + [note(f"n{i}", "别的来源")], cursors=cursor)
        assert not cleared(env)
    env.w.upload([later("screen.message", "early", "14:14:00", id=4, body="离窗尾不到 5 分钟")], cursors=cursor)
    assert not cleared(env)
    env.w.upload(recs, cursors=cursor)
    assert cleared(env) != stays
