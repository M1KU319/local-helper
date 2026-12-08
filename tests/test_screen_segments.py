"""屏幕片段：连拍的帧合成片段，全文和向量只给片段建。走真实的接口和数据库。"""

from __future__ import annotations

from conftest import frame, ms

from local_helper.projections import request_replay

SCREEN = "mac:screen"


def segments(env, **params) -> list[tuple]:
    """（屏，App，开始，结束，每一帧的时间）。"""
    when = {r["seq"]: r["t_event"][11:19] for r in env.r.get("/v1/records", kind="screen.frame", limit=1000)["records"]}
    return [(s["display"], s["app"], s["t_start"][11:19], s["t_end"][11:19], [when[x] for x in s["frames"]])
            for s in env.r.get("/v1/segments", order="asc", **params)["segments"]]


def test_frames_become_segments(env):
    env.w.upload([
        frame("2026-12-08T20:00:00", "Claude", "Claude", "侧边栏\n讨论航班 CA938 改签"),
        frame("2026-12-08T20:00:30", "Claude", "Claude", "侧边栏\n讨论航班 CA938 改签\n已改到 12 月 26 日"),
        frame("2026-12-08T20:01:00", "Claude", "Claude", "  侧边栏\n改签完成\n"),
        frame("2026-12-08T20:01:10", "Google Chrome", "GitHub", "screenpipe README",
              url="https://github.com/screenpipe/screenpipe"),
        frame("2026-12-08T20:01:40", "Claude", "Claude", "侧边栏\n新对话"),         # 换回 Claude：另起一段
        frame("2026-12-08T20:03:00", "Claude", "Claude", "侧边栏\n新对话"),         # 隔了 80 秒：另起一段
        frame("2026-12-08T20:09:50", "Claude", "Claude", "侧边栏\n整点前后"),
        frame("2026-12-08T20:10:10", "Claude", "Claude", "侧边栏\n整点前后"),       # 只隔 20 秒，但过了 20:10：另起一段
        frame("2026-12-08T20:00:40", "Finder", "下载", "照片.jpg", display="monitor_4"),  # 另一块屏，不打断上面
    ])
    env.project()

    assert segments(env) == [
        ("monitor_3", "Claude", "20:00:00", "20:01:00", ["20:00:00", "20:00:30", "20:01:00"]),
        ("monitor_4", "Finder", "20:00:40", "20:00:40", ["20:00:40"]),
        ("monitor_3", "Google Chrome", "20:01:10", "20:01:10", ["20:01:10"]),
        ("monitor_3", "Claude", "20:01:40", "20:01:40", ["20:01:40"]),
        ("monitor_3", "Claude", "20:03:00", "20:03:00", ["20:03:00"]),
        ("monitor_3", "Claude", "20:09:50", "20:09:50", ["20:09:50"]),
        ("monitor_3", "Claude", "20:10:10", "20:10:10", ["20:10:10"]),
    ]
    first = f"monitor_3-{ms('2026-12-08T20:00:00')}"
    assert env.scalar("SELECT text FROM screen_segments WHERE ext_id = %s", first) == \
        "侧边栏\n讨论航班 CA938 改签\n已改到 12 月 26 日\n改签完成"

    # 时间段：和它有重叠的段都给，带着“截至某时”
    out = env.r.get("/v1/segments", order="asc", **{"from": "2026-12-08T20:00:45Z", "to": "2026-12-08T20:01:20Z"})
    assert [s["app"] for s in out["segments"]] == ["Claude", "Google Chrome"]
    assert out["segments"][1]["window"] == "GitHub" and out["segments"][1]["url"].endswith("/screenpipe")
    assert out["freshness"][SCREEN]["last_event"].startswith("2026-12-08T20:10:10")

    # 检索：一段一条，带起止时间、App、窗口和每一帧的编号；不再一帧一条
    r = env.r.get("/v1/search", q="CA938", mode="keyword")
    assert len(r["results"]) == 1
    h = r["results"][0]
    assert h["kind"] == "screen.segment" and h["ext_id"] == first
    assert (h["t_event"][11:19], h["t_end"][11:19], h["app"], h["window"], h["url"]) == (
        "20:00:00", "20:01:00", "Claude", "Claude", None)
    assert len(h["frames"]) == 3 and h["seq"] == h["frames"][0]
    assert env.r.get(f"/v1/records/{h['frames'][1]}")["payload"]["text"].endswith("已改到 12 月 26 日")
    assert set(r["freshness"]) == {SCREEN}
    assert len(env.r.get("/v1/search", q="侧边栏", mode="keyword")["results"]) == 5
    assert len(env.r.get("/v1/search", q="GitHub", kind="screen.segment")["results"]) >= 1
    assert env.scalar("SELECT count(*) FROM search_docs WHERE kind = 'screen.frame'") == 0
    assert env.scalar("SELECT count(*) FROM chunks WHERE kind = 'screen.frame'") == 0
    assert env.scalar("SELECT count(DISTINCT ext_id) FROM chunks WHERE kind = 'screen.segment'") == 7

    # 每一帧照样在总账里，时间线上一张不少
    assert len(env.r.get("/v1/records", kind="screen.frame")["records"]) == 9

    # 晚到一帧、一帧换了版本、一帧被删：只重算它们所在的 10 分钟
    later = ms("2030-01-01T00:00:00")
    env.w.upload([
        frame("2026-12-08T20:00:15", "Claude", "Claude", "侧边栏\n晚到的一帧"),
        frame("2026-12-08T20:01:10", "Claude", "Claude", "侧边栏\n其实是 Claude", t_captured_ms=later),
        frame("2026-12-08T20:03:00", "Claude", "Claude", None, gone=True, t_captured_ms=later),
    ])
    env.project()
    assert segments(env) == [
        ("monitor_3", "Claude", "20:00:00", "20:01:40",
         ["20:00:00", "20:00:15", "20:00:30", "20:01:00", "20:01:10", "20:01:40"]),
        ("monitor_4", "Finder", "20:00:40", "20:00:40", ["20:00:40"]),
        ("monitor_3", "Claude", "20:09:50", "20:09:50", ["20:09:50"]),
        ("monitor_3", "Claude", "20:10:10", "20:10:10", ["20:10:10"]),
    ]
    assert env.scalar("SELECT text FROM screen_segments WHERE ext_id = %s", first) == \
        "侧边栏\n讨论航班 CA938 改签\n晚到的一帧\n已改到 12 月 26 日\n改签完成\n其实是 Claude\n新对话"
    assert [h["ext_id"] for h in env.r.get("/v1/search", q="新对话", mode="keyword")["results"]] == [first]
    assert env.r.get("/v1/search", q="screenpipe README", mode="keyword")["results"] == []
    assert env.scalar("SELECT count(DISTINCT ext_id) FROM chunks") == 4

    # 片段是投影：清空重放，一模一样
    before = (env.r.get("/v1/segments", order="asc")["segments"],
              env.scalar("SELECT string_agg(ext_id || ':' || seg || ':' || body, '|' ORDER BY ext_id, seg) FROM search_docs"),
              env.scalar("SELECT string_agg(ext_id || ':' || ordinal || ':' || text, '|' ORDER BY ext_id, ordinal) FROM chunks"))
    with env.pool.connection() as conn:
        for name in ("screen_segments", "search", "vectors"):
            request_replay(conn, name)
    env.project()
    after = (env.r.get("/v1/segments", order="asc")["segments"],
             env.scalar("SELECT string_agg(ext_id || ':' || seg || ':' || body, '|' ORDER BY ext_id, seg) FROM search_docs"),
             env.scalar("SELECT string_agg(ext_id || ':' || ordinal || ':' || text, '|' ORDER BY ext_id, ordinal) FROM chunks"))
    assert after == before
    assert all(p["lag"] == 0 and p["errors"] == 0 for p in env.r.status()["projections"])
