"""秘书的只读工具：按 MCP 协议调工具，工具再走真实的接口和数据库。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import anyio
import httpx
import pytest
from conftest import email_record, frame, make_eml, note
from fastapi.testclient import TestClient
from mcp.client import Client

from local_helper import mcp_server, query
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


def test_a_mail_comes_with_its_words(env):
    """邮件的字在原文里，总账那一行只有邮箱名：取一条时一起给，旧的版本也有。"""
    rec, blobs = email_record(env.w, make_eml("包裹到了", "取件码是 7-3-5512，周五前来拿。"))
    env.w.upload([rec], blobs)
    seq = env.scalar("SELECT seq FROM records WHERE kind = 'email'")
    _, (got,) = call_tools(env, [("get_record", {"seq": seq})])               # 投影器还没跑：不靠检索
    text = json.loads(got.content[0].text)["text"]
    assert text.startswith("包裹到了\nFrom: ") and "取件码是 7-3-5512，周五前来拿。" in text
    env.w.upload([frame("2026-12-08T20:00:00", "Claude", "Claude", "别的")])
    assert "text" not in env.r.get(f"/v1/records/{seq + 1}")


def test_long_results_are_cut_and_say_how_to_go_on(env):
    """Qwen Code 把太长的结果砍到 2 千字：每个工具都先截到放得下，写明一共多长、这里是哪一段、怎么接着看；接着看能把全部看完，一个字不丢。"""
    page = "\n".join(f"第 {i} 行 讲热泵补贴怎么申请、要什么材料。" for i in range(3000))
    env.w.upload([frame("2026-12-08T10:00:00", "Safari", "热泵补贴", page)])
    env.w.upload([frame(f"2026-12-0{1 + h % 7}T{8 + h % 10:02}:{(h * 7) % 60:02}:0{f}", "Safari", f"热泵 第{h}页", f"第{h}次看热泵补贴 " + "正文" * 200) for h in range(60) for f in range(4)])
    env.project()
    seq = env.scalar("SELECT seq FROM records ORDER BY length(payload::text) DESC LIMIT 1")
    whole, got, offset = json.dumps(env.r.get(f"/v1/records/{seq}"), ensure_ascii=False, separators=(",", ":")), "", 0
    for _ in range(20):
        _, (r,) = call_tools(env, [("get_record", {"seq": seq, "offset": offset} if offset else {"seq": seq})])
        head, part = r.content[0].text.split("\n", 1)
        assert len(r.content[0].text) <= mcp_server.LIMIT and head.startswith(f"（太长，分段给：全文 {len(whole)} 字，这里是第 {offset + 1} 到 {offset + len(part)} 字")
        got, offset = got + part, offset + len(part)
        if f"offset={offset}" not in head:
            assert head.endswith("，到结尾了）")
            break
    assert got == whole

    _, (few, many, cut) = call_tools(env, [("search", {"q": "热泵补贴", "limit": 5}), ("search", {"q": "热泵补贴", "limit": 200}), ("search", {"q": "第 3 行 讲热泵补贴"})])
    few, many = json.loads(few.content[0].text), json.loads(many.content[0].text)
    assert len(few["results"]) == 5 and few["more"] == "对上的不止这 5 条，给的是最对得上的：换更具体的词，用 start、end 缩小时间，或者加大 limit（最多 200）再查"
    assert len(json.dumps(many, ensure_ascii=False)) <= 28_000 and len(many["results"]) >= 20
    assert many["more"].startswith(f"太长放不下，只给了最对得上的 {len(many['results'])} 条（搜到 ")
    assert "more" in env.r.get("/v1/search", q="热泵补贴", limit=5)


def test_a_search_says_when_it_may_have_missed_something(env):
    """还没整理进检索的有几条，跟着结果给秘书，太长被截断时也在；说明里写着要告诉他。"""
    env.w.upload([note(f"n{i}", f"第 {i} 份合同：" + "条款" * 200) for i in range(60)])
    env.project()
    env.w.upload([note("new", "刚到的合同")])
    tools, (short, cut) = call_tools(env, [("search", {"q": "刚到的"}), ("search", {"q": "合同", "limit": 50})])
    assert json.loads(short.content[0].text)["keyword"] == {"behind": 1, "failed": 0}
    cut = json.loads(cut.content[0].text)
    assert "more" in cut and cut["keyword"] == {"behind": 1, "failed": 0} and cut["vector"]["behind"] == 1
    assert "可能没查全" in next(t.description for t in tools if t.name == "search")


def test_the_timeline_and_the_summaries_say_it_too(env):
    """片段、总结还没整理出来：给的是空的，要看得出不是没有。参数写错了报错，不给空的。"""
    env.w.upload([frame("2026-12-22T10:00:00", "Safari", "菜谱", "红烧肉的做法")])
    day = {"start": "2026-12-22T00:00:00Z", "end": "2026-12-23T00:00:00Z"}
    tools, (line, sums, back, kind) = call_tools(env, [("screen_timeline", day), ("screen_summaries", day), ("screen_timeline", {"start": day["end"], "end": day["start"]}),
                                                       ("search", {"q": "红烧肉", "kind": "screen.segments"})])
    for r, key in ((line, "segments"), (sums, "summaries")):
        r = json.loads(r.content[0].text)
        assert (r[key], r["behind"], r["failed"]) == ([], 1, 0)
    assert all("可能没查全" in t.description for t in tools if t.name in ("screen_timeline", "screen_summaries"))
    assert back.is_error and "from 要早于 to" in back.content[0].text and kind.is_error and "没有 screen.segments 这一种" in kind.content[0].text


def test_what_is_remembered_is_cut_between_entries(env, monkeypatch):
    """记着的事太多放不下：一条一条地截，还是一个 JSON（`./do` 的关卡要读它），照 more 接着看，一条不少。"""
    text = json.dumps({"facts": [{"id": f"f{i}", "line": f"第 {i} 件关于他的事"} for i in range(60)], "freshness": {}}, ensure_ascii=False)
    server = build(httpx.Client(base_url="http://x", transport=httpx.MockTransport(lambda r: httpx.Response(200, text=text))))

    async def go(**args):
        async with Client(server) as c:
            return (await c.call_tool("about_me", args)).content[0].text

    assert anyio.run(go) == text
    monkeypatch.setattr(mcp_server, "LIMIT", 1000)
    ids, skip = [], 0
    for _ in range(20):
        part = anyio.run(lambda: go(skip=skip))
        got = json.loads(part)
        assert len(part) <= 1000 and got["facts"]
        ids += [f["id"] for f in got["facts"]]
        if "more" not in got:
            break
        assert got["more"] == f"一共 60 条，这里是第 {skip + 1} 到 {len(ids)} 条；后面的加 skip={len(ids)} 接着看"
        skip = len(ids)
    assert ids == [f"f{i}" for i in range(60)]


def test_an_enormous_field_does_not_block_the_rest(env, monkeypatch):
    """一段的窗口名、网址有几万字：截短，后面的照样给得到，不会叫它从同一个地方一遍遍接着查。"""
    env.w.upload([frame("2026-12-08T20:00:00", "Safari", "长" * 30_000, "一", url="data:" + "x" * 50_000), frame("2026-12-08T20:01:00", "Mail", "收件箱", "二")])
    env.project()
    _, (tl,) = call_tools(env, [("screen_timeline", {"start": "2026-12-08T19:00:00Z"})])
    tl = json.loads(tl.content[0].text)
    assert [s["app"] for s in tl["segments"]] == ["Safari", "Mail"] and "more" not in tl
    assert tl["segments"][0]["window"].endswith("……（一共 30000 字，只给了前 500 字）")


def test_an_epoch_in_seconds_is_seconds():
    """10 位的是秒、13 位的是毫秒；长得不像时间的说清写法，不当成几百年以后。"""
    at = datetime(2026, 12, 8, 20, 0, tzinfo=timezone.utc)
    assert [query.parse_time(x) for x in ("1796760000", "1796760000000", "2026-12-08T20:00:00Z")] == [at] * 3
    assert query.parse_time("-86400000000") == datetime(1967, 4, 7, tzinfo=timezone.utc)
    for odd in ("99999999999999999999", "123", "9999999999999999"):
        with pytest.raises(ValueError):
            query.parse_time(odd)
