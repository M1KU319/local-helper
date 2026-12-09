"""彻底删除和只删图（local_helper/erase.py，docs/删除.md）。走真实的接口、数据库和 ffmpeg，数据是编的；
文件库、日记都在临时目录，Screenpipe 是假的。"""

from __future__ import annotations

import gzip
import json
import subprocess
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
import zstandard
from conftest import ms, note
from test_screen_descriptions import ORIG, Clock, FakeProxy, jpeg, run, shot, video, worker
from test_screenpipe_collector import FakeScreenpipe, check, no_jpeg_copies, sync  # noqa: F401（fixture）

from local_helper import erase, gateway, ingest
from local_helper.erase import RulesError, RulesJob, Scope
from local_helper.projections.registry import REGISTRY
from local_helper.secretary import ledger

SECRET = ("天王盖地虎", "宝塔镇河妖")      # 要删的字：删完以后哪儿都不该有


def utc(t: str) -> datetime:
    return datetime.fromisoformat(t).replace(tzinfo=timezone.utc)


def colors(data: bytes) -> list[tuple[int, int, int]]:
    """一张图或一个 MP4 里每一帧的平均颜色。"""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-vf", "scale=1:1", "-fps_mode", "passthrough",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"], input=data, capture_output=True, check=True).stdout
    return [tuple(raw[i:i + 3]) for i in range(0, len(raw), 3)]


def near(rgb, want) -> bool:
    return all(abs(a - b) <= 40 for a, b in zip(rgb, want))


BLACK, RED, LIME, BLUE, YELLOW, CYAN, GRAY = (0, 0, 0), (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), \
    (0, 255, 255), (128, 128, 128)


def image(env, seq: int) -> httpx.Response:
    return env.http.get(f"/v1/frames/{seq}/image", headers=env.r.headers)


def stored(env) -> bytes:
    """文件库里所有文件的内容（压缩过的解开），拿来搜字。"""
    out = []
    for p in env.ctx.blobs.root.rglob("*"):
        if p.is_file():
            data = p.read_bytes()
            if data[:4] == ingest.ZSTD_MAGIC:
                data = zstandard.ZstdDecompressor().decompressobj().decompress(data)
            elif data[:2] == ingest.GZIP_MAGIC:
                data = gzip.decompress(data)
            out.append(data)
    return b"\n".join(out)


def has_secret(data: bytes | str) -> bool:
    text = data if isinstance(data, str) else data.decode("utf-8", "replace")
    return any(w in text for w in SECRET)


def snapshot(env) -> tuple:
    with env.pool.connection() as conn:
        db = conn.execute(
            "SELECT (SELECT md5(string_agg(seq || payload::text || gone || content_sha256, '|' ORDER BY seq)) FROM records),"
            " (SELECT count(*) FROM record_blobs), (SELECT count(*) FROM blobs), (SELECT count(*) FROM tombstones),"
            " (SELECT count(*) FROM search_docs), (SELECT count(*) FROM chunks), (SELECT count(*) FROM embed_cache),"
            " (SELECT count(*) FROM screen_summaries), (SELECT count(*) FROM erase_files)").fetchone()
    files = sorted((str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in env.ctx.blobs.root.rglob("*") if p.is_file())
    return tuple(db.values()), files, {p.name: p.read_text() for p in env.ctx.diary.glob("*.md")}


def seqs_by_ext(env, kind: str) -> dict[str, int]:
    return {r["ext_id"]: r["seq"] for r in env.r.get("/v1/records", kind=kind, limit=1000)["records"]}


def turn(env, conversation: str, n: int, found: list[dict]) -> int:
    """秘书网关的一轮（记在网关自己的设备名下）。"""
    line = {"source": "mac:gateway", "kind": "gateway.turn", "ext_id": f"{conversation}/{n}", "t_event_ms": ms("2026-12-09T00:30:00"),
            "payload": {"conversation": conversation, "turn": n, "status": "done", "question": "问了什么",
                        "answer": "答了什么", "found": found, "codes": []}}
    raw = (json.dumps(line, ensure_ascii=False) + "\n").encode()
    with env.pool.connection() as conn:
        return ingest.append_batch(conn, env.ctx.blobs, "dev_gateway", ingest.sha256_hex(raw), raw, 1 << 20,
                                   local=True)["seqs"][0]


def zero_lag(env) -> bool:
    return all(p["lag"] == 0 and p["errors"] == 0 for p in env.r.status()["projections"])


def test_erase_a_time_range(env):
    def at(rec):
        rec["tz_offset_min"] = 0
        return rec

    f = {name: at(shot(env, t, app, window, text, color)) for name, (t, app, window, text, color) in {
        "f1": ("2026-12-08T12:40:00", "Claude", "Claude", "旧笔记 苹果派", "gray"),          # 范围外，自带图
        "f2": ("2026-12-08T12:58:00", "Claude", "Claude", "公开 讨论 苹果派", None),         # 范围外，MP4 A
        "f3": ("2026-12-08T13:00:00", "WeChat", "小王", "暗号 天王盖地虎", None),             # 范围里，MP4 A
        "f4": ("2026-12-08T13:01:00", "WeChat", "小王", "暗号 宝塔镇河妖", None),             # 范围里，MP4 A
        "f5": ("2026-12-08T13:02:00", "Claude", "Claude", "也在范围里 天王盖地虎", None),     # 范围里，MP4 B（整段在里面）
        "f6": ("2026-12-08T13:03:00", "Claude", "Claude", "范围里的 宝塔镇河妖", None),       # 范围里，MP4 B
        "f7": ("2026-12-08T13:04:00", "Finder", "下载", "照片 天王盖地虎", "white"),          # 范围里，自带图
        "f8": ("2026-12-08T13:06:00", "Google Chrome", "GitHub", "范围外 苹果派", None),      # 范围外，MP4 A
    }.items()}
    elements = zstandard.ZstdCompressor().compress(json.dumps([{"text": "暗号 天王盖地虎"}], ensure_ascii=False).encode())
    message = {"app": "WeChat", "app_id": "com.tencent.xinWeChat", "conversation": "小王", "actor": "我", "body": "明天 九点 见面"}
    others = [
        {"source": "mac:screen", "kind": "screen.elements", "ext_id": f["f3"]["ext_id"], "t_event_ms": ms("2026-12-08T13:00:00"),
         "payload": {"rows": 1}, "blobs": [{"sha256": env.w.put_blob(elements, "application/zstd"), "role": "original",
                                            "mime": "application/zstd"}]},
        {"source": "mac:screen", "kind": "screen.ui_event", "ext_id": "click-1", "t_event_ms": ms("2026-12-08T13:00:05"),
         "payload": {"app_name": "WeChat", "element_value": "天王盖地虎", "frame_ext_id": f["f3"]["ext_id"]}},
        {"source": "mac:screen", "kind": "screen.message", "ext_id": "m1", "t_event_ms": ms("2026-12-08T13:00:10"),
         "payload": message},                                                         # 范围里第一次看到
        {"source": "mac:screen", "kind": "screen.message", "ext_id": "m2", "t_event_ms": ms("2026-12-08T13:10:00"),
         "payload": message},                                                         # 范围外又看到同一句
        note("n1", "备忘 天王盖地虎", "2026-12-08T13:02:00"),
        note("n2", "备忘 苹果派", "2026-12-08T12:00:00"),
        {"source": "iphone:health", "kind": "health.sample", "ext_id": "h1", "t_event_ms": ms("2026-12-08T13:03:00"),
         "payload": {"type": "heart_rate", "value": 62}},
        {"source": "iphone:health", "kind": "health.sample", "ext_id": "h2", "t_event_ms": ms("2026-12-08T12:00:00"),
         "payload": {"type": "heart_rate", "value": 60}},
    ]
    env.w.upload(list(f.values()) + others)
    env.w.upload([video(env, [("2026-12-08T12:58:00", "red"), ("2026-12-08T13:00:00", "lime"),
                              ("2026-12-08T13:01:00", "blue"), ("2026-12-08T13:06:00", "yellow")]),
                  video(env, [("2026-12-08T13:02:00", "magenta"), ("2026-12-08T13:03:00", "cyan")])])
    env.project()

    # 看图描述、每小时和每天的总结、日记：模型（假的）把要删的字写了进去
    clock = Clock("2026-12-09T01:00:00")
    proxy = FakeProxy(clock, loaded=ORIG, active=ORIG)
    proxy.answers["13:00:00"] = {"what": "在微信里对暗号 天王盖地虎", "details": [], "entities": ["小王"], "category": "沟通"}
    proxy.answers["2026-12-08 13:00–14:00"] = {"summary": "对了暗号 天王盖地虎。", "blocks": [], "entities": []}
    proxy.answers["2026-12-08"] = {"summary": "白天对了暗号 宝塔镇河妖。", "done": [], "open": [], "timeline": []}
    d = worker(env, proxy, clock)
    run(env, d)
    assert proxy.calls.count("hour") == 2 and proxy.calls.count("day") == 1
    assert has_secret(env.ctx.diary.joinpath("2026-12-08.md").read_text())
    seq = seqs_by_ext(env, "screen.frame")
    frames = {name: seq[r["ext_id"]] for name, r in f.items()}
    segs = env.r.get("/v1/segments", order="asc")["segments"]
    wechat = next(s for s in segs if s["app"] == "WeChat")
    t1 = turn(env, "c1", 1, [{"kind": "screen.segment", "seq": wechat["frames"][0], "t": wechat["t_start"]}])
    turn(env, "c2", 1, [{"kind": "note", "seq": seqs_by_ext(env, "note")["n2"], "t": "2026-12-08T12:00:00+00:00"}])
    env.project()
    assert len(env.r.get("/v1/search", q="见面", mode="keyword")["results"]) == 1
    with env.pool.connection() as conn:
        secret_chunks = [r["text_sha256"] for r in conn.execute(
            "SELECT text_sha256 FROM chunks WHERE text LIKE %s OR text LIKE %s", [f"%{w}%" for w in SECRET])]
    assert len(secret_chunks) >= 4

    # 预演：数得对，什么都不改
    scope = Scope(utc("2026-12-08T13:00:00"), utc("2026-12-08T13:05:00"))
    before = snapshot(env)
    with env.pool.connection() as conn:
        rep = erase.report(erase.plan(conn, scope))
    assert rep["records"] == {"health.sample": 1, "note": 1, "screen.elements": 1, "screen.frame": 5, "screen.message": 1,
                              "screen.ui_event": 1, "screen.video": 1}
    assert (rep["frames"], rep["images"], rep["videos"]) == (5, 1, {"reencoded": 1, "erased": 1, "frames_blacked": 4})
    assert rep["files"]["count"] == 4            # f7 的图、元素文件、MP4 A 的旧文件、MP4 B
    assert rep["summaries"] == {"hour": 1, "day": 1} and rep["turns"] == {"referencing": 1, "erased": 0}
    assert rep["screenpipe"] == {"action": "delete-range", "start": "2026-12-08T13:00:00+00:00",
                                 "end": "2026-12-08T13:04:59.999000+00:00"}
    out = erase.cli(SimpleNamespace(what="range", t_from="2026-12-08T13:00:00+00:00", t_to="2026-12-08T13:05:00+00:00",
                                    source=None, app=None, turns=False, execute=False), env.http.app.state.settings, env.pool)
    assert out.startswith("预演") and "引用过这段内容的问答：1 轮（没动；加 --turns 一并删掉）" in out
    assert snapshot(env) == before

    # 真删
    calls = []

    def screenpipe(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"frames_deleted": 5, "video_files_deleted": 1})

    old_mp4 = {r["ext_id"]: env.r.get(f"/v1/records/{r['seq']}")["blobs"][0]["sha256"]
               for r in env.r.get("/v1/records", kind="screen.video")["records"]}
    outside = {s: env.r.get(f"/v1/records/{s}")["payload"] for s in
               [frames["f1"], frames["f2"], frames["f8"], seqs_by_ext(env, "note")["n2"]]}
    done = erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=httpx.Client(
        base_url="http://127.0.0.1:3030", transport=httpx.MockTransport(screenpipe)))
    assert calls == [("POST", "/data/delete-range", {"start": "2026-12-08T13:00:00+00:00",
                                                     "end": "2026-12-08T13:04:59.999000+00:00"})]
    assert done["records"] == rep["records"] and done["screenpipe"]["result"] == {"frames_deleted": 5, "video_files_deleted": 1}
    env.project()
    assert zero_lag(env)

    # 总账：范围里的行内容清空，编号、时间、种类留着；范围外的一条不少
    for name in ("f3", "f4", "f5", "f6", "f7"):
        r = env.r.get(f"/v1/records/{frames[name]}")
        assert (r["payload"], r["gone"], r["erased_by"], r["blobs"]) == ({}, True, done["seq"], [])
        assert r["kind"] == "screen.frame" and r["content_sha256"].startswith("erased:")
    assert {s: env.r.get(f"/v1/records/{s}")["payload"] for s in outside} == outside
    assert {r["ext_id"] for r in env.r.get("/v1/records", kind="note")["records"]} == {"n2"}
    with env.pool.connection() as conn:
        assert conn.execute("SELECT count(*) AS n FROM records WHERE payload::text LIKE %s OR payload::text LIKE %s",
                            [f"%{w}%" for w in SECRET]).fetchone()["n"] == 0
        assert conn.execute("SELECT count(*) AS n FROM tombstones").fetchone()["n"] == 11
        assert conn.execute("SELECT count(*) AS n FROM ts_points").fetchone()["n"] == 1

    # 检索：关键词、按意思都找不到；同一句消息换成范围外那条；向量和向量缓存里都没有
    for w in SECRET:
        assert env.r.get("/v1/search", q=w, mode="keyword")["results"] == []
        assert not any(has_secret(h["snippet"]) for h in env.r.get("/v1/search", q=w, mode="vector")["results"])
    assert [h["seq"] for h in env.r.get("/v1/search", q="见面", mode="keyword")["results"]] == [seqs_by_ext(env, "screen.message")["m2"]]
    assert len(env.r.get("/v1/search", q="苹果派", mode="keyword")["results"]) == 4
    with env.pool.connection() as conn:
        for table, col in (("search_docs", "body"), ("chunks", "text"), ("screen_segments", "text"),
                           ("screen_descriptions", "what"), ("screen_summaries", "summary"), ("projection_errors", "error")):
            assert conn.execute(f"SELECT count(*) AS n FROM {table} WHERE {col} LIKE %s OR {col} LIKE %s",
                                [f"%{w}%" for w in SECRET]).fetchone()["n"] == 0, table
        assert conn.execute("SELECT count(*) AS n FROM embed_cache WHERE text_sha256 = ANY(%s)",
                            (secret_chunks,)).fetchone()["n"] == 0

    # 图：删掉的帧取不到；同一段里别的帧还在，颜色没变；整段在范围里的 MP4 整个删了
    for name in ("f3", "f4", "f5", "f6", "f7"):
        assert image(env, frames[name]).status_code == 404
    assert near(colors(image(env, frames["f1"]).content)[0], GRAY)
    assert near(colors(image(env, frames["f2"]).content)[0], RED)
    assert near(colors(image(env, frames["f8"]).content)[0], YELLOW)
    a = next(r for r in env.r.get("/v1/records", kind="screen.video")["records"])
    rec = env.r.get(f"/v1/records/{a['seq']}")
    assert len(rec["versions"]) == 2 and [x["erased"] for x in a["payload"]["frames"] if "erased" in x] == [True, True]
    new = env.http.get(f"/v1/blobs/sha256:{rec['blobs'][0]['sha256']}", headers=env.r.headers).content
    got = colors(new)
    assert len(got) == 4 and near(got[0], RED) and near(got[1], BLACK) and near(got[2], BLACK) and near(got[3], YELLOW)
    assert len(env.r.get("/v1/records", kind="screen.video")["records"]) == 1
    for sha in old_mp4.values():
        assert env.http.get(f"/v1/blobs/sha256:{sha}", headers=env.r.headers).status_code == 404
        assert not env.ctx.blobs.has(f"blobs/{sha[:2]}/{sha[2:4]}/{sha}")

    # 文件库（图、元素、封存的批次）里搜不到被删的字；范围外的还在
    data = stored(env)
    assert not has_secret(data) and "苹果派".encode() in data and "九点".encode() in data

    # 受影响的那一小时、那一天的总结删掉，日记跟着改；后台活照删完的资料重写
    assert [s["label"] for s in env.r.get("/v1/summaries", order="asc")["summaries"]] == ["2026-12-08 12:00–13:00"]
    assert not has_secret(env.ctx.diary.joinpath("2026-12-08.md").read_text())
    for k in ("13:00:00", "2026-12-08 13:00–14:00", "2026-12-08"):
        del proxy.answers[k]
    run(env, d)
    assert proxy.calls.count("hour") == 3 and proxy.calls.count("day") == 2
    assert not any(has_secret(p) for p in proxy.prompts[-2:])
    assert [s["label"] for s in env.r.get("/v1/summaries", order="asc")["summaries"]] == [
        "2026-12-08", "2026-12-08 12:00–13:00", "2026-12-08 13:00–14:00"]
    diary = env.ctx.diary.joinpath("2026-12-08.md").read_text()
    assert "## 13:00–14:00" in diary and not has_secret(diary)

    # 删除记录：谁、范围、各删了多少，不含被删的字
    (log,) = env.r.get("/v1/records", kind="ledger.erase")["records"]
    assert log["seq"] == done["seq"] and log["source"] == "local-helper"
    assert log["payload"]["by"] == "测试" and log["payload"]["records"] == rep["records"]
    assert log["payload"]["scope"] == {"from": "2026-12-08T13:00:00+00:00", "to": "2026-12-08T13:05:00+00:00", "turns": False}
    assert not has_secret(json.dumps(log["payload"], ensure_ascii=False))

    # 引用过的问答：不加 --turns 不动
    assert env.r.get(f"/v1/records/{t1}")["payload"]["status"] == "done"

    # 再送来：拒收，封存的批次里也不留；删掉的文件问有没有说有，传了也不存
    jpeg7 = f["f7"]["blobs"][0]["sha256"]
    assert env.w.upload([f["f3"], f["f7"], others[4]], {jpeg7: (jpeg("white"), "image/jpeg")})["new"] == 0
    assert env.http.post("/v1/blobs/held", json={"sha256": [jpeg7]}, headers=env.w.headers).json()["held"] == [jpeg7]
    put = env.http.put(f"/v1/blobs/sha256:{jpeg7}", content=jpeg("white"), headers=env.w.headers)
    assert put.json() == {"status": "erased"} and not env.ctx.blobs.has(f"blobs/{jpeg7[:2]}/{jpeg7[2:4]}/{jpeg7}")
    env.project()
    assert not has_secret(stored(env)) and zero_lag(env)
    assert env.r.get("/v1/search", q="天王盖地虎", mode="keyword")["results"] == []

    # 再删一次同一段：没有要删的了（Screenpipe 那边照样再删一遍）
    again = erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=httpx.Client(
        base_url="http://127.0.0.1:3030", transport=httpx.MockTransport(screenpipe)))
    assert again["records"] == {} and again["files"]["count"] == 0 and len(calls) == 2


def test_erase_by_app_source_and_conversation(env, no_jpeg_copies):
    sp = FakeScreenpipe()
    sp.add(1, "2026-12-08T14:00:00+00:00", "Claude", "Claude", "秘密计划 暗号是天王盖地虎", color="red")
    sp.add(2, "2026-12-08T14:00:30+00:00", "WeChat", "小王", "小王：宝塔镇河妖", color="lime")
    sp.add(3, "2026-12-08T14:01:00+00:00", "Claude", "Claude", "公开话题 今天天气不错", color="blue")
    sp.add(4, "2026-12-08T14:01:30+00:00", "WeChat", "小李", "小李：中午吃饭", color="yellow")
    for i, text in ((1, "暗号是天王盖地虎"), (2, "宝塔镇河妖"), (3, "今天天气不错"), (4, "中午吃饭")):
        sp.add_elements(i, [("accessibility", "AXStaticText", text)])
    sp.add_event("2026-12-08T14:00:01+00:00", "click", frame_id=1)
    sp.add_event("2026-12-08T14:00:31+00:00", "click", app_name="WeChat", window_title="小王", frame_id=2,
                 element_value="宝塔镇河妖")
    sp.add_event("2026-12-08T14:01:31+00:00", "click", app_name="WeChat", window_title="小李", frame_id=4)
    sp.parse(1, "2026-12-08T14:00:00.300+00:00", "秘密计划", [("[user]", "暗号是什么"), ("Claude", "天王盖地虎")],
             document="草稿 宝塔镇河妖")
    sp.parse(3, "2026-12-08T14:01:00.300+00:00", "公开话题", [("[user]", "今天天气不错")])
    sp.compact([1, 2, 3, 4])
    sync(sp.client(), env.w, {})
    env.w.upload([note("n1", "备忘 暗号C", "2026-12-08T14:02:00")])
    env.project()
    seq = {r["payload"]["screenpipe_frame_id"]: r["seq"] for r in env.r.get("/v1/records", kind="screen.frame")["records"]}

    def frame_colors() -> list:
        return [image(env, seq[i]).status_code == 200 and colors(image(env, seq[i]).content)[0] for i in (1, 2, 3, 4)]

    assert all(frame_colors())
    window = Scope(utc("2026-12-08T14:00:00"), utc("2026-12-08T14:05:00"))

    # 按 App：只删微信的帧、它们的界面元素、界面事件；同一段 MP4 里 Claude 的帧还在
    rep = erase.execute(env.pool, env.ctx.blobs, Scope(window.t_from, window.t_to, app="WeChat"), by="测试", screenpipe=None)
    assert rep["records"] == {"screen.elements": 2, "screen.frame": 2, "screen.ui_event": 2}
    assert rep["screenpipe"]["action"] is None and "最多还留 7 天" in rep["screenpipe"]["note"]
    env.project()
    got = frame_colors()
    assert near(got[0], RED) and got[1] is False and near(got[2], BLUE) and got[3] is False
    assert env.r.get("/v1/search", q="中午吃饭", mode="keyword")["results"] == []
    assert len(env.r.get("/v1/search", q="今天天气不错", mode="keyword")["results"]) == 2    # 帧的片段、消息
    assert [r["ext_id"] for r in env.r.get("/v1/records", kind="note")["records"]] == ["n1"]

    # 按来源：只删这个来源的
    rep = erase.execute(env.pool, env.ctx.blobs, Scope(window.t_from, window.t_to, source="iphone:notes"), by="测试",
                        screenpipe=None)
    assert rep["records"] == {"note": 1} and rep["screenpipe"]["note"] == "不是屏幕记录"
    env.project()
    assert env.r.get("/v1/records", kind="note")["records"] == []

    # 删屏幕上的一个对话：对话、它的消息、那次解析出的草稿、解析、显示着它的帧和它的元素、事件；引用过的问答加 --turns 一并删
    segs = env.r.get("/v1/segments", order="asc")["segments"]
    shown = next(s for s in segs if seq[1] in s["frames"])
    turn(env, "c2", 1, [{"kind": "screen.segment", "seq": shown["frames"][0], "t": shown["t_start"]}])
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, "dev_secretary", [
            ledger.record("chat.conversation", "c2", {"title": "问暗号"}, ms("2026-12-09T00:29:00")),
            ledger.record("chat.message", "q1", {"conversation_id": "c2", "turn": 1, "text": "暗号是什么"},
                          ms("2026-12-09T00:30:00"))], 1 << 20)
    env.project()
    conversation = Scope(app="Claude", title="秘密计划", turns=True)
    with env.pool.connection() as conn:
        assert erase.report(erase.plan(conn, Scope(app="Claude", title="秘密计划")))["turns"] == {"referencing": 1, "erased": 0}
    rep = erase.execute(env.pool, env.ctx.blobs, conversation, by="测试", screenpipe=None)
    assert rep["records"] == {"chat.message": 1, "gateway.turn": 1, "screen.conversation": 1, "screen.document": 1,
                              "screen.elements": 1, "screen.frame": 1, "screen.message": 2, "screen.semantic_run": 1,
                              "screen.ui_event": 1}
    assert set(rep["scope"]) == {"app", "title_sha256", "turns"} and "秘密计划" not in json.dumps(rep, ensure_ascii=False)
    env.project()
    assert zero_lag(env)
    got = frame_colors()
    assert got[0] is False and near(got[2], BLUE)
    for w in SECRET:
        assert env.r.get("/v1/search", q=w, mode="keyword")["results"] == []
    assert len(env.r.get("/v1/search", q="今天天气不错", mode="keyword")["results"]) == 2
    assert [r["payload"]["title"] for r in env.r.get("/v1/records", kind="screen.conversation")["records"]] == ["公开话题"]
    with env.pool.connection() as conn:
        assert gateway.next_turn(conn, "c2") == 2                 # 删掉的轮次的编号不再用
        assert conn.execute("SELECT count(*) AS n FROM chat_turns").fetchone()["n"] == 0
        assert conn.execute("SELECT count(*) AS n FROM chat_conversations").fetchone()["n"] == 1
    assert env.r.get("/v1/gateway/turns")["turns"] == []
    mp4 = env.r.get(f"/v1/records/{env.r.get('/v1/records', kind='screen.video')['records'][0]['seq']}")
    assert [near(c, BLACK) for c in colors(env.http.get(f"/v1/blobs/sha256:{mp4['blobs'][0]['sha256']}",
                                                         headers=env.r.headers).content)] == [True, True, False, True]
    assert len(mp4["versions"]) == 3

    # 搬运器从头再搬一遍（书签清零）：删掉的全拒收，原来的 MP4 不收；对账不把删掉的算成缺
    current = {k: len(env.r.get("/v1/records", kind=k, limit=1000)["records"]) for k in (
        "screen.frame", "screen.elements", "screen.ui_event", "screen.message", "screen.semantic_run", "screen.video")}
    sync(sp.client(), env.w, {})
    env.project()
    assert {k: len(env.r.get("/v1/records", kind=k, limit=1000)["records"]) for k in current} == current
    assert not has_secret(stored(env)) and zero_lag(env)
    with env.pool.connection() as conn:
        assert sum(x["missing_count"] for x in check(sp.client(), conn)) == 0

    # 删的时候 Screenpipe 还没把截图压进 MP4：后来 MP4 送来，那一帧收件时就换成黑帧
    sp.add(5, "2026-12-08T14:03:00+00:00", "WeChat", "小王", "小王：宝塔镇河妖又来了", color="lime")
    sp.add(6, "2026-12-08T14:03:30+00:00", "Claude", "Claude", "好的", color="cyan")
    sync(sp.client(), env.w, {})
    env.project()
    seq = {r["payload"]["screenpipe_frame_id"]: r["seq"] for r in env.r.get("/v1/records", kind="screen.frame")["records"]}
    rep = erase.execute(env.pool, env.ctx.blobs, Scope(utc("2026-12-08T14:03:00"), utc("2026-12-08T14:04:00"), app="WeChat"),
                        by="测试", screenpipe=None)
    assert rep["records"] == {"screen.elements": 1, "screen.frame": 1} and rep["videos"]["frames_blacked"] == 0
    sp.compact([5, 6])
    sync(sp.client(), env.w, {})
    env.project()
    assert image(env, seq[5]).status_code == 404 and near(colors(image(env, seq[6]).content)[0], CYAN)
    newest = max(env.r.get("/v1/records", kind="screen.video")["records"], key=lambda r: r["t_event"])
    assert [x.get("erased", False) for x in newest["payload"]["frames"]] == [True, False]
    blob = env.r.get(f"/v1/records/{newest['seq']}")["blobs"][0]["sha256"]
    got = colors(env.http.get(f"/v1/blobs/sha256:{blob}", headers=env.r.headers).content)
    assert near(got[0], BLACK) and near(got[1], CYAN)
    assert not has_secret(stored(env)) and zero_lag(env)

    # 秘书的一个对话（按编号）：App 这层的记录和每一轮
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, "dev_secretary", [
            ledger.record("chat.conversation", "s1", {"title": "私事"}, ms("2026-12-09T00:40:00")),
            ledger.record("chat.message", "q2", {"conversation_id": "s1", "turn": 1, "text": "天王盖地虎是什么"},
                          ms("2026-12-09T00:41:00"))], 1 << 20)
    turn(env, "s1", 1, [])
    env.project()
    rep = erase.execute(env.pool, env.ctx.blobs, Scope(conversation="s1"), by="测试", screenpipe=None)
    assert rep["records"] == {"chat.conversation": 1, "chat.message": 1, "gateway.turn": 1}
    assert rep["screenpipe"]["action"] is None
    env.project()
    with env.pool.connection() as conn:
        assert conn.execute("SELECT count(*) AS n FROM chat_conversations WHERE conversation_id = 's1'").fetchone()["n"] == 0
        assert gateway.next_turn(conn, "s1") == 2
        assert ledger.head(conn, "chat.conversation", "s1") is None
    assert not has_secret(stored(env)) and zero_lag(env)


RULE_FILE = """# 删除规则

## 只删图

- WeChat：过 30 天删图
%% - Claude：过 1 天删图 %%
"""


def test_image_rules(env):
    old = [shot(env, "2026-11-01T10:00:00", "WeChat", "小王", "旧的 微信消息"),
           shot(env, "2026-11-01T10:00:30", "Claude", "Claude", "旧的 Claude 对话"),
           shot(env, "2026-11-01T10:05:00", "WeChat", "小王", "旧的 自带图", "blue")]
    recent = shot(env, "2026-12-08T10:00:00", "WeChat", "小王", "新的 微信消息")
    env.w.upload([*old, recent])
    env.w.upload([video(env, [("2026-11-01T10:00:00", "red"), ("2026-11-01T10:00:30", "lime")]),
                  video(env, [("2026-12-08T10:00:00", "yellow")])])
    env.project()
    clock = Clock("2026-12-08T12:00:00")
    proxy = FakeProxy(clock, loaded=ORIG, active=ORIG)
    d = worker(env, proxy, clock)
    run(env, d)
    described = proxy.calls.count("describe")
    descriptions = env.r.get("/v1/segments", order="asc")["segments"]
    seq = {r["ext_id"]: r["seq"] for r in env.r.get("/v1/records", kind="screen.frame")["records"]}
    frames = [seq[r["ext_id"]] for r in [*old, recent]]
    jpeg_sha = old[2]["blobs"][0]["sha256"]

    p = next(p for p in REGISTRY if p.name == "erase_rules")
    env.ctx.erase_rules = env.ctx.diary.parent / "删除规则.md"
    rules_clock = Clock("2026-12-08T12:00:00")
    job = RulesJob(env.pool, env.ctx, p, clock=rules_clock)

    # 默认没有规则：建一个只有写法说明的文件，什么都不删
    assert job.step() == 3600.0
    assert erase.load_rules(env.ctx.erase_rules) == [] and "## 只删图" in env.ctx.erase_rules.read_text()
    assert env.r.get("/v1/records", kind="ledger.erase")["records"] == []
    assert job.step() > 0 and env.r.get("/v1/records", kind="ledger.erase")["records"] == []    # 一天只跑一次

    # 写错了：直接报错，那一天不删
    env.ctx.erase_rules.write_text("# 删除规则\n\n## 只删图\n\n- WeChat 三十天\n")
    rules_clock.set("2026-12-09T12:00:00")
    with pytest.raises(RulesError, match="第 5 行认不出"):
        job.step()
    env.ctx.erase_rules.write_text("## 只删图\n- WeChat：过 30 天删图\n- WeChat：过 7 天删图\n")
    with pytest.raises(RulesError, match="前面已经写过"):
        job.step()

    # 微信的截图过 30 天删图：MP4 里那一格换成黑帧、自带的图删掉；字、描述都留着，同一段里 Claude 的帧还在
    env.ctx.erase_rules.write_text(RULE_FILE)
    with env.pool.connection() as conn:
        rep = erase.report(erase.plan(conn, Scope(rules=erase.load_rules(env.ctx.erase_rules), now=rules_clock())))
    assert (rep["mode"], rep["frames"], rep["images"], rep["videos"], rep["files"]["count"], rep["records"]) == (
        "images", 2, 1, {"reencoded": 1, "erased": 0, "frames_blacked": 1}, 2, {})
    job.step()
    env.project()
    assert zero_lag(env)
    (log,) = env.r.get("/v1/records", kind="ledger.erase")["records"]
    assert log["payload"]["mode"] == "images" and log["payload"]["by"] == erase.BY_RULES
    assert log["payload"]["scope"]["rules"] == [{"app": "WeChat", "days": 30}]
    assert image(env, frames[0]).status_code == 404 and image(env, frames[2]).status_code == 404
    assert near(colors(image(env, frames[1]).content)[0], LIME)
    assert near(colors(image(env, frames[3]).content)[0], YELLOW)          # 没过 30 天
    assert not env.ctx.blobs.has(f"blobs/{jpeg_sha[:2]}/{jpeg_sha[2:4]}/{jpeg_sha}")
    for s in frames[:3]:
        r = env.r.get(f"/v1/records/{s}")
        assert r["payload"]["text"].startswith("旧的") and r["erased_by"] is None
        assert (r["image_erased_by"] is not None) == (s != frames[1])
    assert len(env.r.get("/v1/search", q="微信消息", mode="keyword")["results"]) == 2
    assert env.r.get("/v1/segments", order="asc")["segments"] == descriptions        # 描述不重写
    run(env, d)
    assert proxy.calls.count("describe") == described

    # 同一天再看：不跑；过一天没有新的到期：不记删除记录
    assert job.step() > 0
    rules_clock.set("2026-12-10T12:30:00")
    assert job.step() == 3600.0
    assert len(env.r.get("/v1/records", kind="ledger.erase")["records"]) == 1
    # 一个多月以后，新的那帧也到期了
    rules_clock.set("2027-01-08T12:30:00")
    job.step()
    env.project()
    assert image(env, frames[3]).status_code == 404 and zero_lag(env)
    logs = env.r.get("/v1/records", kind="ledger.erase", order="asc")["records"]
    assert len(logs) == 2 and logs[1]["payload"]["records"] == {"screen.video": 1}    # 那一段只有这一帧：整段删
