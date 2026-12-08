"""秘书的只读工具：按 MCP 协议调工具，工具再走真实的接口和数据库。"""

from __future__ import annotations

import json

import anyio
from conftest import ms
from fastapi.testclient import TestClient
from mcp.client import Client

from local_helper.mcp_server import build

SCREEN = "mac:screen"


def frame(t: str, app: str, window: str, text: str, url: str | None = None) -> dict:
    return {"source": SCREEN, "kind": "screen.frame", "ext_id": f"monitor_3-{ms(t)}", "t_event_ms": ms(t),
            "payload": {"app": app, "window": window, "url": url, "text": text, "text_source": "accessibility",
                        "display": "monitor_3", "trigger": "idle", "screenpipe_frame_id": ms(t) % 1000}}


def call_tools(env, calls: list[tuple[str, dict]]) -> tuple[list, list]:
    """列出工具，再依次调用。返回（工具列表，每次调用的结果）。"""
    server = build(TestClient(env.http.app, headers=env.r.headers))

    async def go():
        async with Client(server) as c:
            tools = (await c.list_tools()).tools
            return tools, [await c.call_tool(name, args) for name, args in calls]

    return anyio.run(go)


def test_secretary_tools_return_what_the_api_returns(env):
    env.w.upload([
        frame("2026-12-08T20:00:00", "Claude", "Claude", "侧边栏 讨论航班 CA938 改签"),
        frame("2026-12-08T20:00:30", "Claude", "Claude", "侧边栏 讨论航班 CA938 改签 已改到 12 月 26 日"),
        frame("2026-12-08T20:01:00", "Claude", "Claude", "侧边栏 改签完成"),
        frame("2026-12-08T20:01:10", "Google Chrome", "GitHub", "screenpipe README",
              url="https://github.com/screenpipe/screenpipe"),
        frame("2026-12-08T20:10:00", "Claude", "Claude", "侧边栏 新对话"),      # 隔了 9 分钟：另起一段
    ])
    env.project()
    seq = env.r.get("/v1/search", q="已改到", mode="keyword")["results"][0]["seq"]

    tools, (status, search, record, timeline, missing) = call_tools(env, [
        ("status", {}),
        ("search", {"q": "CA938", "start": "2026-12-08T20:00:20Z", "kind": "screen.frame"}),
        ("get_record", {"seq": seq}),
        ("screen_timeline", {"start": "2026-12-08T19:00:00Z", "end": "2026-12-08T21:00:00Z"}),
        ("get_record", {"seq": 99999}),
    ])
    assert {t.name for t in tools} == {"status", "search", "get_record", "screen_timeline"}
    assert all(t.annotations.read_only_hint for t in tools)
    assert not any(r.is_error for r in (status, search, record, timeline))

    st = json.loads(status.content[0].text)
    assert [s["source_id"] for s in st["sources"]] == [SCREEN] and st["server_time"]

    # 搜索、取一条：和接口返回的一字不差，带着“截至某时”
    assert search.content[0].text == env.http.get(
        "/v1/search", params={"q": "CA938", "from": "2026-12-08T20:00:20Z", "kind": "screen.frame"},
        headers=env.r.headers).text
    found = json.loads(search.content[0].text)
    assert found["results"][0]["seq"] == seq and found["results"][0]["matched"] == ["keyword", "vector"]
    assert all(h["t_event"] >= "2026-12-08T20:00:20" for h in found["results"])   # 20:00:00 那帧被时间筛掉
    assert found["freshness"][SCREEN]["last_event"].startswith("2026-12-08T20:10:00")
    assert json.loads(record.content[0].text) == env.r.get(f"/v1/records/{seq}")

    # 时间线：连续同一个窗口的帧并成一段，中间断了 9 分钟另起一段
    tl = json.loads(timeline.content[0].text)
    assert tl["frames"] == 5 and "more" not in tl
    assert [(r["app"], r["frames"], r["start"][11:19], r["end"][11:19]) for r in tl["runs"]] == [
        ("Claude", 3, "20:00:00", "20:01:00"), ("Google Chrome", 1, "20:01:10", "20:01:10"),
        ("Claude", 1, "20:10:00", "20:10:00")]
    assert tl["runs"][1]["url"] == "https://github.com/screenpipe/screenpipe"
    assert tl["runs"][0]["last_seq"] == seq + 1
    assert tl["freshness"] == found["freshness"]

    # 接口报错原样转给模型
    assert missing.is_error and "HTTP 404" in missing.content[0].text and "没有这条记录" in missing.content[0].text
