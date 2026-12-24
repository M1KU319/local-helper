"""彻底删除、只删图：MP4 段里要换黑的帧（local_helper/erase.py 的 _videos、black_incoming，docs/删除.md「没有记录的帧」）。
一帧的行可以一直搬不过来（搬运器记进 stuck），它所在的段、它的界面元素照搬：总账里没有这一帧，认不出是谁的，也得删掉。
一段可以有几版：后来的一版少列了一帧、说这一段没了，画面还在以前那一版的文件里。真的接口、数据库、ffmpeg，数据是编的。"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from conftest import ms, note
from late import everywhere
from test_erase import BLACK, BLUE, LIME, RED, YELLOW, colors, fake_screenpipe, near, utc
from test_screen_descriptions import Clock, shot, video
from test_screenpipe_collector import FakeScreenpipe, no_jpeg_copies, sync  # noqa: F401（fixture）

from local_helper import erase
from local_helper.blobstore import blob_key
from local_helper.erase import RulesJob, Scope
from local_helper.projections.registry import REGISTRY

D = "2026-12-08T"
A, B, C = D + "14:00:00", D + "14:01:00", D + "14:02:00"
MP4: dict[str, bytes] = {}         # 送来过的 MP4：指纹 → 文件（again）
WANT = {"black": BLACK, "red": RED, "lime": LIME, "blue": BLUE, "yellow": YELLOW}


def wipe(env, a: str | None, b: str, **kw) -> dict:
    return erase.execute(env.pool, env.ctx.blobs, Scope(a and utc(D + a), utc(D + b), **kw), by="测试", screenpipe=fake_screenpipe([]))


def pictures(env) -> list[list[str]]:
    """投影器跟上、文件收尾以后，文件库里剩下的每个 MP4 每一帧是什么颜色（登记没登记都算）。"""
    env.project()
    with env.pool.connection() as conn:
        assert erase.finish_files(conn, env.ctx.blobs) == []
    assert env.scalar("SELECT count(*) FROM erase_files WHERE done_at IS NULL") == 0
    files = [p.read_bytes() for p in (env.ctx.blobs.root / "blobs").rglob("*") if p.is_file()]
    return sorted([next(n for n, c in WANT.items() if near(x, c)) for x in colors(f)] for f in files if f[4:8] == b"ftyp")


def segment(env, frames: list[tuple[str, str]]) -> dict:
    """照搬运器的样子：段里每一帧写着带时区的时间，采集时间是第一帧的。"""
    seg = video(env, frames)
    for f in seg["payload"]["frames"]:
        f["timestamp"] += "+00:00"
    sha = seg["blobs"][0]["sha256"]
    MP4[sha] = env.ctx.blobs.get_bytes(blob_key(sha))
    return {**seg, "t_captured_ms": seg["t_event_ms"]}


def again(env, seg: dict) -> dict:
    """同一段又搬来一遍：原来的 MP4 换下来、删掉了，先再传一遍。"""
    sha = seg["blobs"][0]["sha256"]
    env.w.put_blob(MP4[sha], "video/mp4")
    return env.w.upload([seg])


def without(seg: dict, i: int) -> dict:
    """同一段又送来，第 i 帧没列（那边它的行没了）。"""
    seg = json.loads(json.dumps(seg))
    del seg["payload"]["frames"][i]
    return seg


def listed(env, seg: dict) -> list[tuple[int, bool]]:
    """这一段的当前版本列着哪几帧、哪几帧记着换黑了。"""
    (r,) = [r for r in env.r.get("/v1/records", kind="screen.video", limit=100)["records"] if r["ext_id"] == seg["ext_id"]]
    return [(f["offset_index"], bool(f.get("erased"))) for f in r["payload"]["frames"]]


def one_frame_stuck(env, compact: bool = True) -> tuple[FakeScreenpipe, dict]:
    """三帧，中间那帧（微信）一直搬不成；它的界面元素、它所在的 MP4 段照搬。"""
    sp = FakeScreenpipe()
    for i, (t, app, window, text, color) in enumerate([(A, "Claude", "Claude", "公开", "lime"), (B, "WeChat", "小王", "宝塔镇河妖", "red"),
                                                       (C, "Claude", "Claude", "公开", "blue")], 1):
        sp.add(i, t + "+00:00", app, window, text, color=color)
        sp.add_elements(i, [("accessibility", "AXStaticText", text)])
    if compact:
        sp.compact([1, 2, 3])
    sp.broken.add("/frames/2/context")
    cursor = sync(sp.client(), env.w, {})
    env.project()
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'screen.frame'") == 2
    return sp, cursor


@pytest.mark.parametrize("kw", [{}, {"source": "mac:screen"}, {"app": "WeChat"}, {"app": "WeChat", "title": "小王"}],
                         ids=["按时间", "按时间和来源", "按App", "按对话"])
def test_a_listed_frame_without_a_record_goes_black(env, no_jpeg_copies, kw):
    """它的行后来在 Screenpipe 那边没了，永远不会来：图、界面元素这一次就得删掉。预演和结果写明有几帧、几份认不出。"""
    sp, cursor = one_frame_stuck(env)
    with env.pool.connection() as conn:
        seen = erase.report(erase.plan(conn, Scope(utc(D + "14:00:30"), utc(D + "14:01:30"), **kw), env.ctx.blobs))
    rep = wipe(env, "14:00:30", "14:01:30", **kw)
    assert rep["frames"] == seen["frames"] == 1 and rep["videos"] == {"reencoded": 1, "erased": 0, "broken": 0, "frames_blacked": 1}
    assert rep["unrecorded"] == seen["unrecorded"] == {"frames": 1, **({"screen.elements": 1} if "app" in kw else {})}
    assert "1 帧" in (said := next(x for x in erase.text(rep).splitlines() if "总账里没有" in x)) and ("界面元素 1 份" in said) == ("app" in kw)
    assert pictures(env) == [["lime", "black", "blue"]] and everywhere(env, ["宝塔镇河妖"], env.ctx.blobs.root) == {}
    # 从头再搬一遍（书签丢了），那一帧还是搬不成：照样换黑，不多出一个文件
    sync(sp.client(), env.w, {})
    assert pictures(env) == [["lime", "black", "blue"]] and everywhere(env, ["宝塔镇河妖"], env.ctx.blobs.root) == {}


@pytest.mark.parametrize("kw", [{}, {"app": "WeChat"}], ids=["按时间", "按App"])
def test_a_segment_moved_after_the_erase_lists_a_frame_without_a_record(env, no_jpeg_copies, kw):
    """删的时候段、界面元素都还没搬来（帧搬不成）；后来搬来：收的时候换黑、补删，和删的时候同一个判断。"""
    wipe(env, "14:00:30", "14:01:30", **kw)
    sp, _ = one_frame_stuck(env)
    assert pictures(env) == [["lime", "black", "blue"]] and everywhere(env, ["宝塔镇河妖"], env.ctx.blobs.root) == {}
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'screen.elements' AND erased_by IS NULL") == 2
    # 那一帧后来搬成了：是微信的，补删
    sp.broken.clear()
    sync(sp.client(), env.w, {})
    assert pictures(env) == [["lime", "black", "blue"]] and everywhere(env, ["宝塔镇河妖"], env.ctx.blobs.root) == {}


def test_only_what_cannot_be_told_is_added(env):
    """按 App 删：窗里别的 App 的帧、和段同一批刚送来的帧、窗外没有记录的帧，都不动；没写时间的按整段的起止算，在里面。"""
    wipe(env, "14:00:30", "14:01:30", app="WeChat")
    seg = segment(env, [(A, "lime"), (D + "14:01:10", "yellow"), (C, "blue")])
    env.w.upload([shot(env, D + "14:01:10", "Claude", "Claude", "公开"), seg])                    # 头尾两帧没有记录，在窗外
    assert pictures(env) == [["lime", "yellow", "blue"]]
    late = segment(env, [(D + "13:50:00", "red"), (D + "14:03:00", "blue")])
    del late["payload"]["frames"][0]["timestamp"]
    env.w.upload([late])
    assert listed(env, late) == [(0, True), (1, False)]
    env.w.upload([note("n1", "窗里的笔记", B)])
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'note' AND erased_by IS NULL") == 1


def test_an_event_known_only_by_its_missing_frame(env):
    """界面事件自己没写 App，靠它指向的那一帧认；那一帧没有记录：按 App 删也算在里面。自己写着别的 App 的不动。"""
    event = lambda x, app, at: {"source": "mac:screen", "kind": "screen.ui_event", "ext_id": x, "t_event_ms": ms(B),  # noqa: E731
                                "payload": {"app_name": app, "text": x, "frame_ext_id": f"monitor_3-{ms(at)}"}}
    env.w.upload([shot(env, A, "Claude", "Claude", "公开"), event("lost", None, B), event("other", "Claude", B), event("known", None, A)])
    env.project()
    rep = wipe(env, "14:00:30", "14:01:30", app="WeChat")
    assert rep["records"] == {"screen.ui_event": 1} and rep["unrecorded"] == {"frames": 0, "screen.ui_event": 1}
    with env.pool.connection() as conn:
        assert [r["ext_id"] for r in conn.execute("SELECT ext_id FROM records WHERE erased_by IS NOT NULL")] == ["lost"]


def test_image_rules_take_old_frames_without_a_record(env):
    """只删图：列着、没有记录的帧认不出是哪个 App，过了规则里最短的天数就换黑；没到天数的不动。每天跑，不重复换。"""
    old = segment(env, [("2026-11-20T10:00:00", "lime"), ("2026-11-20T10:01:00", "red")])
    new = segment(env, [("2026-12-05T10:00:00", "blue"), ("2026-12-05T10:01:00", "yellow")])
    env.w.upload([shot(env, "2026-11-20T10:00:00", "Claude", "Claude", "公开"), old, new])
    env.project()
    env.ctx.erase_rules = env.ctx.diary.parent / "删除规则.md"
    env.ctx.erase_rules.write_text("## 只删图\n- WeChat：过 30 天删图\n- Telegram：过 10 天删图\n")
    clock = Clock("2026-12-08T12:00:00")
    job = RulesJob(env.pool, env.ctx, next(p for p in REGISTRY if p.name == "erase_rules"), clock=clock)
    job.step()
    assert pictures(env) == [["blue", "yellow"], ["lime", "black"]]
    (log,) = env.r.get("/v1/records", kind="ledger.erase")["records"]
    assert (log["payload"]["frames"], log["payload"]["unrecorded"], log["payload"]["records"]) == (1, {"frames": 1}, {})
    clock.set("2026-12-09T12:30:00")
    job.step()
    assert len(env.r.get("/v1/records", kind="ledger.erase")["records"]) == 1
    # 同一段从头再搬、少列了一帧：以前换黑的那一格还是黑的
    again(env, without(old, 0))
    assert pictures(env) == [["blue", "yellow"], ["lime", "black"]]


# ───────────── 一段有几版 ─────────────

def three(env) -> dict:
    env.w.upload([shot(env, t, app, w, x) for t, app, w, x in ((A, "Claude", "Claude", "公开一"), (B, "WeChat", "小王", "天王盖地虎"),
                                                               (C, "Claude", "Claude", "公开二"))])
    seg = segment(env, [(A, "lime"), (B, "red"), (C, "blue")])
    env.w.upload([seg])
    return seg


@pytest.mark.parametrize("kw", [{}, {"app": "WeChat"}], ids=["按时间", "按App"])
def test_a_frame_only_an_older_version_lists(env, kw):
    seg = three(env)
    assert env.w.upload([without(seg, 1)])["new"] == 1
    env.project()
    rep = wipe(env, "14:00:30", "14:01:30", **kw)
    assert rep["videos"] == {"reencoded": 1, "erased": 0, "broken": 0, "frames_blacked": 1}
    assert pictures(env) == [["lime", "black", "blue"]] and sorted(listed(env, seg)) == [(0, False), (1, True), (2, False)]
    # 少列的、原样的两种再搬来，都还是黑的；再删一次没有要换的
    again(env, without(seg, 1))
    again(env, seg)
    assert pictures(env) == [["lime", "black", "blue"]]
    assert wipe(env, "14:00:30", "14:01:30", **kw)["videos"]["reencoded"] == 0


def test_a_shorter_version_arrives_after_the_erase(env):
    """按 App 删了，换黑了；又搬来一版，没列换黑的那一帧，带的是原来的 MP4：照总账里那几版列过的换黑，再收。"""
    seg = three(env)
    env.project()
    wipe(env, "14:00:30", "14:01:30", app="WeChat")
    again(env, without(seg, 1))
    assert pictures(env) == [["lime", "black", "blue"]]


@pytest.mark.parametrize("by", ["窗", "规则"])
def test_a_segment_said_to_be_gone(env, by):
    """来源说这一段没了，以前的版本里有要删的帧：整段（各版）删。"""
    seg = three(env)
    env.w.upload([{"source": "mac:screen", "kind": "screen.video", "ext_id": seg["ext_id"], "t_event_ms": seg["t_event_ms"], "gone": True, "payload": {}}])
    env.project()
    if by == "窗":
        rep = wipe(env, "14:00:30", "14:01:30")
    else:
        rep = erase.execute(env.pool, env.ctx.blobs, Scope(rules=[erase.Rule("WeChat", 1)], now=utc(D + "14:00:00") + timedelta(days=9)),
                            by="测试", screenpipe=None)
    assert rep["videos"]["erased"] == 1 and rep["records"]["screen.video"] == 1
    assert pictures(env) == [] and env.scalar("SELECT count(*) FROM records WHERE kind = 'screen.video' AND erased_by IS NULL") == 0
    assert not env.ctx.blobs.has(blob_key(seg["blobs"][0]["sha256"]))


def test_a_segment_erased_whole_comes_back_with_more(env):
    """那时只列着窗里的两帧，整段删了；同一段又搬来，多列了窗外的一帧：窗里的换黑，窗外那一帧的图留着。"""
    env.w.upload([shot(env, A, "WeChat", "小王", "一"), shot(env, B, "WeChat", "小王", "二"), shot(env, C, "Claude", "Claude", "公开")])
    short = segment(env, [(A, "lime"), (B, "red")])
    env.w.upload([short])
    env.project()
    wipe(env, "14:00", "14:01:30")
    assert pictures(env) == []
    full = segment(env, [(A, "lime"), (B, "red"), (C, "blue")])
    assert again(env, {**full, "t_captured_ms": full["t_captured_ms"] + 5000})["refused"] == 0
    assert pictures(env) == [["black", "black", "blue"]] and listed(env, full) == [(0, True), (1, True), (2, False)]
    assert again(env, {**short, "t_captured_ms": short["t_captured_ms"] + 9000})["refused"] == 1      # 只列着窗里的：照样不收


def test_an_image_rule_reads_every_version(env):
    """只删图：那一帧只有以前的一版列着。"""
    seg = three(env)
    env.w.upload([without(seg, 1)])
    env.project()
    s = Scope(rules=[erase.Rule("WeChat", 1)], now=utc(D + "14:00:00") + timedelta(days=9))
    rep = erase.execute(env.pool, env.ctx.blobs, s, by="测试", screenpipe=None)
    assert (rep["frames"], rep["unrecorded"]) == (1, {"frames": 0}) and pictures(env) == [["lime", "black", "blue"]]
    assert env.scalar("SELECT count(*) FROM records WHERE image_erased_by IS NOT NULL AND payload->>'app' = 'WeChat'") == 1
    assert erase.execute(env.pool, env.ctx.blobs, s, by="测试", screenpipe=None)["seq"] is None
