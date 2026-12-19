"""秘书的只读工具：按 MCP 协议调工具，工具再走真实的接口和数据库。"""

from __future__ import annotations

import json

import anyio
from conftest import frame
from fastapi.testclient import TestClient
from mcp.client import Client

from local_helper import mcp_server
from local_helper.mcp_server import build, spans

SCREEN = "mac:screen"


def call_tools(env, calls: list[tuple[str, dict]]) -> tuple[list, list]:
    """列出工具，再依次调用。返回（工具列表，每次调用的结果）。"""
    server = build(TestClient(env.http.app, headers=env.r.headers))

    async def go():
        async with Client(server) as c:
            tools = (await c.list_tools()).tools
            return tools, [await c.call_tool(name, args) for name, args in calls]

    return anyio.run(go)


def test_secretary_tools_return_what_the_api_returns(env, monkeypatch):
    env.w.upload([
        frame("2026-12-08T20:00:00", "Claude", "Claude", "侧边栏\n讨论航班 CA938 改签"),
        frame("2026-12-08T20:00:30", "Claude", "Claude", "侧边栏\n讨论航班 CA938 改签\n已改到 12 月 26 日"),
        frame("2026-12-08T20:01:00", "Claude", "Claude", "侧边栏\n改签完成"),
        frame("2026-12-08T20:01:10", "Google Chrome", "GitHub", "screenpipe README",
              url="https://github.com/screenpipe/screenpipe"),
        frame("2026-12-08T20:10:00", "Claude", "Claude", "侧边栏\n新对话"),      # 隔了 9 分钟：另起一段
    ])
    env.project()
    seq = env.r.get("/v1/records", kind="screen.frame", order="asc")["records"][1]["seq"]   # 20:00:30 那帧

    tools, (status, search, record, timeline, missing) = call_tools(env, [
        ("status", {}),
        ("search", {"q": "CA938", "start": "2026-12-08T20:00:00Z", "kind": "screen.segment"}),
        ("get_record", {"seq": seq}),
        ("screen_timeline", {"start": "2026-12-08T19:00:00Z", "end": "2026-12-08T21:00:00Z"}),
        ("get_record", {"seq": 99999}),
    ])
    assert {t.name for t in tools} == {"status", "search", "get_record", "screen_timeline", "screen_summaries", "about_me",
                                       "my_habits"}
    assert all(t.annotations.read_only_hint for t in tools)
    assert not any(r.is_error for r in (status, search, record, timeline))

    st = json.loads(status.content[0].text)
    assert [s["source_id"] for s in st["sources"]] == [SCREEN] and st["server_time"]

    # 搜索、取一条：和接口返回的一字不差，带着“截至某时”
    assert search.content[0].text == env.http.get(
        "/v1/search", params={"q": "CA938", "from": "2026-12-08T20:00:00Z", "kind": "screen.segment"},
        headers=env.r.headers).text
    found = json.loads(search.content[0].text)
    hit = found["results"][0]
    assert hit["kind"] == "screen.segment" and hit["matched"] == ["keyword", "vector"]
    assert (hit["t_event"][11:19], hit["t_end"][11:19], hit["app"]) == ("20:00:00", "20:01:00", "Claude")
    assert hit["frames"] == [seq - 1, seq, seq + 1]
    assert found["freshness"][SCREEN]["last_event"].startswith("2026-12-08T20:10:00")
    assert json.loads(record.content[0].text) == env.r.get(f"/v1/records/{seq}")

    # 时间线：一段一行，帧编号写成区间
    tl = json.loads(timeline.content[0].text)
    assert [(s["app"], s["frames"], s["start"][11:19], s["end"][11:19]) for s in tl["segments"]] == [
        ("Claude", 3, "20:00:00", "20:01:00"), ("Google Chrome", 1, "20:01:10", "20:01:10"),
        ("Claude", 1, "20:10:00", "20:10:00")]
    assert tl["segments"][0]["seqs"] == f"{seq - 1}-{seq + 1}"
    assert tl["segments"][1]["url"] == "https://github.com/screenpipe/screenpipe"
    assert tl["freshness"] == found["freshness"] and "more" not in tl

    # 段数超过上限：只给前面的，告诉模型从哪儿接着查
    monkeypatch.setattr(mcp_server, "SEGMENTS", 2)
    _, (more,) = call_tools(env, [("screen_timeline", {"start": "2026-12-08T19:00:00Z"})])
    tl = json.loads(more.content[0].text)
    assert len(tl["segments"]) == 2 and "start=2026-12-08T20:10:00" in tl["more"]

    # 字数超过上限（Qwen Code 会把太长的结果砍掉）：同样只给前面的
    monkeypatch.setattr(mcp_server, "SEGMENTS", 200)
    monkeypatch.setattr(mcp_server, "LIMIT", 700)
    _, (more,) = call_tools(env, [("screen_timeline", {"start": "2026-12-08T19:00:00Z"})])
    assert len(more.content[0].text) <= 700
    tl = json.loads(more.content[0].text)
    assert len(tl["segments"]) == 1 and "start=2026-12-08T20:01:10" in tl["more"]
    assert tl["segments"][0]["what"] is None and tl["segments"][0]["details"] is None   # 还没写描述

    # 接口报错原样转给模型
    assert missing.is_error and "HTTP 404" in missing.content[0].text and "没有这条记录" in missing.content[0].text


def test_frame_numbers_are_written_as_ranges():
    assert spans([5]) == "5"
    assert spans([1, 2, 3, 7, 9, 10]) == "1-3,7,9-10"
