"""彻底删除和只删图（local_helper/erase.py，docs/删除.md）。走真实的接口、数据库和 ffmpeg，数据是编的；
文件库、日记都在临时目录，Screenpipe 是假的。"""

from __future__ import annotations

import gzip
import json
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import psycopg
import pytest
import zstandard
from conftest import DSN, ms, note
from test_screen_descriptions import QWEN, Clock, FakeModel, jpeg, run, shot, video, worker
from test_screenpipe_collector import FakeScreenpipe, check, no_jpeg_copies, sync  # noqa: F401（fixture）

from local_helper import erase, gateway, ingest, video as videos
from local_helper.blobstore import blob_key
from local_helper.erase import NotConfigured, RulesJob, Scope
from local_helper.projections import search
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


def files(env) -> list:
    return sorted((str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in env.ctx.blobs.root.rglob("*") if p.is_file())


def snapshot(env) -> tuple:
    with env.pool.connection() as conn:
        db = conn.execute(
            "SELECT (SELECT md5(string_agg(seq || payload::text || gone || content_sha256, '|' ORDER BY seq)) FROM records),"
            " (SELECT count(*) FROM record_blobs), (SELECT count(*) FROM blobs), (SELECT count(*) FROM tombstones),"
            " (SELECT count(*) FROM search_docs), (SELECT count(*) FROM chunks), (SELECT count(*) FROM embed_cache),"
            " (SELECT count(*) FROM screen_summaries), (SELECT count(*) FROM erase_files),"
            " (SELECT count(*) FROM erase_scopes)").fetchone()
    return tuple(db.values()), files(env), {p.name: p.read_text() for p in env.ctx.diary.glob("*.md")}


def seqs_by_ext(env, kind: str) -> dict[str, int]:
    return {r["ext_id"]: r["seq"] for r in env.r.get("/v1/records", kind=kind, limit=1000)["records"]}


def live(env, sql: str, *args) -> int:
    """没删的行有几条。"""
    return env.scalar(f"SELECT count(*) FROM records WHERE erased_by IS NULL AND {sql}", *args)


def turn(env, conversation: str, n: int, found: list[dict]) -> int:
    """秘书网关的一轮（记在网关自己的设备名下）。"""
    line = {"source": "mac:gateway", "kind": "gateway.turn", "ext_id": f"{conversation}/{n}",
            "t_event_ms": ms("2026-12-09T00:30:00") + n,
            "payload": {"conversation": conversation, "turn": n, "status": "done", "question": "问了什么",
                        "answer": "答了什么", "found": found, "codes": []}}
    raw = (json.dumps(line, ensure_ascii=False) + "\n").encode()
    with env.pool.connection() as conn:
        return ingest.append_batch(conn, env.ctx.blobs, "dev_gateway", ingest.sha256_hex(raw), raw, 1 << 20,
                                   local=True)["seqs"][0]


def app_write(env, *recs: dict) -> None:
    """秘书 App 的入口写的一批（记在 dev_secretary 名下）。"""
    with env.pool.connection() as conn:
        ledger.append(conn, env.ctx.blobs, "dev_secretary", list(recs), 1 << 20)


def zero_lag(env) -> bool:
    return all(p["lag"] == 0 and p["errors"] == 0 for p in env.r.status()["projections"])


def finish(env) -> None:
    with env.pool.connection() as conn:
        erase.finish_files(conn, env.ctx.blobs)


def fake_screenpipe(calls: list, status: int = 200) -> httpx.Client:
    def handle(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(status, json={"frames_deleted": 5, "video_files_deleted": 1} if status == 200 else {"error": "x"})
    return httpx.Client(base_url="http://127.0.0.1:3030", transport=httpx.MockTransport(handle))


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
    model = FakeModel(clock, loaded=QWEN)
    model.answers["13:00:00"] = {"what": "在微信里对暗号 天王盖地虎", "details": [], "entities": ["小王"], "category": "沟通"}
    model.answers["2026-12-08 13:00–14:00"] = {"summary": "对了暗号 天王盖地虎。", "blocks": [], "entities": []}
    model.answers["2026-12-08"] = {"summary": "白天对了暗号 宝塔镇河妖。", "done": [], "open": [], "timeline": []}
    d = worker(env, model, clock)
    run(env, d)
    assert model.calls.count("hour") == 2 and model.calls.count("day") == 1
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
        rep = erase.report(erase.plan(conn, scope, env.ctx.blobs))
    assert rep["records"] == {"health.sample": 1, "note": 1, "screen.elements": 1, "screen.frame": 5, "screen.message": 1,
                              "screen.ui_event": 1, "screen.video": 1}
    assert (rep["frames"], rep["images"], rep["videos"]) == (5, 1, {"reencoded": 1, "erased": 1, "broken": 0, "frames_blacked": 4})
    assert rep["files"]["count"] == 4            # f7 的图、元素文件、MP4 A 的旧文件、MP4 B
    assert rep["summaries"] == {"hour": 1, "day": 1}
    assert rep["turns"] == {"referencing": 1, "later": 0, "checks": 0, "erased": False}
    assert rep["screenpipe"] == {"action": "delete-range", "start": "2026-12-08T13:00:00+00:00",
                                 "end": "2026-12-08T13:04:59.999000+00:00"}
    out = erase.text(erase.cli(SimpleNamespace(what="range", t_from="2026-12-08T13:00:00+00:00", t_to="2026-12-08T13:05:00+00:00",
                                               source=None, app=None, turns=False, execute=False), env.http.app.state.settings, env.pool))
    assert out.startswith("预演") and "引用过这段内容的问答：1 轮" in out and "加 --turns 一并删掉" in out
    assert "注意：没限来源，这个窗对所有来源一直有效" in out
    assert snapshot(env) == before

    # 真删：删这边，再叫 Screenpipe 删它那边（连同本机文件）
    calls = []
    old_mp4 = {r["ext_id"]: env.r.get(f"/v1/records/{r['seq']}")["blobs"][0]["sha256"]
               for r in env.r.get("/v1/records", kind="screen.video")["records"]}
    outside = {s: env.r.get(f"/v1/records/{s}")["payload"] for s in
               [frames["f1"], frames["f2"], frames["f8"], seqs_by_ext(env, "note")["n2"]]}
    done = erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=fake_screenpipe(calls), diary=env.ctx.diary)
    # 投影器还没跑：检索、总结、日记里已经没有了；窗外那一小时的总结还在
    for w in SECRET:
        assert env.r.get("/v1/search", q=w, mode="keyword")["results"] == []
    assert [s["label"] for s in env.r.get("/v1/summaries", order="asc")["summaries"]] == ["2026-12-08 12:00–13:00"]
    assert not has_secret(env.ctx.diary.joinpath("2026-12-08.md").read_text())
    assert "## 12:00–13:00" in env.ctx.diary.joinpath("2026-12-08.md").read_text()
    assert calls == [("POST", "/data/delete-range", {"start": "2026-12-08T13:00:00+00:00",
                                                     "end": "2026-12-08T13:04:59.999000+00:00", "local_only": True})]
    assert done["records"] == rep["records"] and done["screenpipe"]["result"] == {"frames_deleted": 5, "video_files_deleted": 1}
    # 换下来的 MP4 A 的旧文件等投影器 screen_video 跟过这条删除记录再删：中间没有“两个文件都没有”的时候
    a_old = old_mp4[next(k for k in old_mp4 if k.endswith(str(ms("2026-12-08T12:58:00"))))]
    assert env.ctx.blobs.has(f"blobs/{a_old[:2]}/{a_old[2:4]}/{a_old}")
    env.project()
    finish(env)
    assert zero_lag(env) and not env.ctx.blobs.has(f"blobs/{a_old[:2]}/{a_old[2:4]}/{a_old}")

    # 总账：范围里的行内容清空，编号、时间、种类留着；范围外的一条不少；这是按窗删的，不进拒收名单，窗记下来
    for name in ("f3", "f4", "f5", "f6", "f7"):
        r = env.r.get(f"/v1/records/{frames[name]}")
        assert (r["payload"], r["gone"], r["erased_by"], r["blobs"]) == ({}, True, done["seq"], [])
        assert r["kind"] == "screen.frame" and r["content_sha256"].startswith("erased:")
    assert {s: env.r.get(f"/v1/records/{s}")["payload"] for s in outside} == outside
    assert {r["ext_id"] for r in env.r.get("/v1/records", kind="note")["records"]} == {"n2"}
    assert env.scalar("SELECT count(*) FROM records WHERE payload::text LIKE %s OR payload::text LIKE %s",
                      *[f"%{w}%" for w in SECRET]) == 0
    assert env.scalar("SELECT count(*) FROM tombstones") == 0
    with env.pool.connection() as conn:
        assert conn.execute("SELECT runs, t_from, t_to, source, app, chat, title FROM erase_scopes").fetchone() == {
            "runs": [done["seq"]], "t_from": utc("2026-12-08T13:00:00"), "t_to": utc("2026-12-08T13:05:00"),
            "source": None, "app": None, "chat": False, "title": None}
    assert env.scalar("SELECT count(*) FROM ts_points") == 1

    # 检索：关键词、按意思都找不到；同一句消息换成范围外那条；向量和向量缓存里都没有
    for w in SECRET:
        assert env.r.get("/v1/search", q=w, mode="keyword")["results"] == []
        assert not any(has_secret(h["snippet"]) for h in env.r.get("/v1/search", q=w, mode="vector")["results"])
    assert [h["seq"] for h in env.r.get("/v1/search", q="见面", mode="keyword")["results"]] == [seqs_by_ext(env, "screen.message")["m2"]]
    assert len(env.r.get("/v1/search", q="苹果派", mode="keyword")["results"]) == 4
    for table, col in (("search_docs", "body"), ("chunks", "text"), ("screen_segments", "text"),
                       ("screen_descriptions", "what"), ("screen_summaries", "summary"), ("projection_errors", "error"),
                       ("name_lines", "line")):
        assert env.scalar(f"SELECT count(*) FROM {table} WHERE {col} LIKE %s OR {col} LIKE %s",
                          *[f"%{w}%" for w in SECRET]) == 0, table
    assert env.scalar("SELECT count(*) FROM embed_cache WHERE text_sha256 = ANY(%s)", secret_chunks) == 0
    assert env.scalar("SELECT count(*) FROM embed_cache e WHERE NOT EXISTS (SELECT 1 FROM chunks c"
                      " WHERE c.text_sha256 = e.text_sha256)") == 0

    # 图：删掉的帧取不到；同一段里别的帧还在，颜色没变，逐帧核对；整段在范围里的 MP4 整个删了
    for name in ("f3", "f4", "f5", "f6", "f7"):
        assert image(env, frames[name]).status_code == 404
    assert near(colors(image(env, frames["f1"]).content)[0], GRAY)
    assert near(colors(image(env, frames["f2"]).content)[0], RED)
    assert near(colors(image(env, frames["f8"]).content)[0], YELLOW)
    (a,) = env.r.get("/v1/records", kind="screen.video")["records"]
    rec = env.r.get(f"/v1/records/{a['seq']}")
    assert len(rec["versions"]) == 2 and [x.get("erased", False) for x in a["payload"]["frames"]] == [False, True, True, False]
    got = colors(env.http.get(f"/v1/blobs/sha256:{rec['blobs'][0]['sha256']}", headers=env.r.headers).content)
    assert len(got) == 4 and near(got[0], RED) and near(got[1], BLACK) and near(got[2], BLACK) and near(got[3], YELLOW)
    for sha in old_mp4.values():
        assert env.http.get(f"/v1/blobs/sha256:{sha}", headers=env.r.headers).status_code == 404
        assert not env.ctx.blobs.has(f"blobs/{sha[:2]}/{sha[2:4]}/{sha}")
    assert not list(env.ctx.blobs.root.joinpath("tmp").glob("erase-*"))

    # 文件库（图、元素、封存的批次）里搜不到被删的字；范围外的还在
    data = stored(env)
    assert not has_secret(data) and "苹果派".encode() in data and "九点".encode() in data

    # 受影响的那一小时、那一天的总结删掉，日记跟着改；后台活照删完的资料重写
    assert [s["label"] for s in env.r.get("/v1/summaries", order="asc")["summaries"]] == ["2026-12-08 12:00–13:00"]
    assert not has_secret(env.ctx.diary.joinpath("2026-12-08.md").read_text())
    for k in ("13:00:00", "2026-12-08 13:00–14:00", "2026-12-08"):
        del model.answers[k]
    run(env, d)
    assert model.calls.count("hour") == 3 and model.calls.count("day") == 2
    assert not any(has_secret(p) for p in model.prompts[-2:])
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

    # 窗里的再送来：收下就补删，回答里数得出来，封存的批次里不留；传上来的删掉的文件，没人用就扫掉
    jpeg7 = f["f7"]["blobs"][0]["sha256"]
    out = env.w.upload([f["f3"], f["f7"], others[4], note("n3", "窗外的新笔记", "2026-12-08T14:00:00")],
                       {jpeg7: (jpeg("white"), "image/jpeg")})
    assert (out["refused"], out["new"]) == (3, 1)
    assert not env.ctx.blobs.has(f"blobs/{jpeg7[:2]}/{jpeg7[2:4]}/{jpeg7}")
    env.project()
    assert not has_secret(stored(env)) and zero_lag(env)
    assert env.r.get("/v1/search", q="天王盖地虎", mode="keyword")["results"] == []
    assert len(env.r.get("/v1/search", q="窗外的新笔记", mode="keyword")["results"]) == 1
    assert env.scalar("SELECT cardinality(runs) FROM erase_scopes") == 2

    # 再删一次同一段：没有要删的了（Screenpipe 那边照样再删一遍）
    again = erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=fake_screenpipe(calls))
    assert again["records"] == {} and again["files"]["count"] == 0 and len(calls) == 2


def test_only_versions_inside_the_window(env):
    """一条记录有窗外、窗里两版：只删窗里那版，窗外那版又是当前版本；以后窗外的新版本照收，窗里那版再送来补删。"""
    env.w.upload([note("n", "旧的 苹果派", "2026-12-08T12:00:00", t_captured_ms=ms("2026-12-08T12:00:00"))])
    env.w.upload([note("n", "改过的 天王盖地虎", "2026-12-08T13:02:00", t_captured_ms=ms("2026-12-08T13:02:00"))])
    env.project()
    assert env.r.get("/v1/records", kind="note")["records"][0]["payload"]["text"] == "改过的 天王盖地虎"
    rep = erase.execute(env.pool, env.ctx.blobs, Scope(utc("2026-12-08T13:00"), utc("2026-12-08T13:05"), source="iphone:notes"),
                        by="测试", screenpipe=None)
    assert (rep["records"], rep["rows"]) == ({"note": 1}, 1)
    env.project()
    (cur,) = env.r.get("/v1/records", kind="note")["records"]
    assert cur["payload"]["text"] == "旧的 苹果派"
    assert env.r.get(f"/v1/records/{cur['seq']}")["is_current"] is True
    assert len(env.r.get("/v1/search", q="苹果派", mode="keyword")["results"]) == 1
    assert env.r.get("/v1/search", q="天王盖地虎", mode="keyword")["results"] == []
    later = env.w.upload([note("n", "又改了 樱桃", "2026-12-08T16:00:00", t_captured_ms=ms("2026-12-08T16:00:00"))])
    assert (later["new"], later["refused"]) == (1, 0)
    again = env.w.upload([note("n", "改过的 天王盖地虎", "2026-12-08T13:02:00", t_captured_ms=ms("2026-12-08T13:02:00"))])
    assert (again["new"], again["refused"]) == (0, 1)
    env.project()
    assert env.r.get("/v1/records", kind="note")["records"][0]["payload"]["text"] == "又改了 樱桃"
    assert env.r.get("/v1/search", q="天王盖地虎", mode="keyword")["results"] == [] and zero_lag(env)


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
    sp.add_event("2026-12-08T14:00:33+00:00", "app_switch", app_name="Claude", frame_id=2)   # App 不是微信，指向微信的帧
    sp.parse(1, "2026-12-08T14:00:00.300+00:00", "秘密计划", [("[user]", "暗号是什么"), ("Claude", "天王盖地虎")],
             document="草稿 宝塔镇河妖")
    sp.parse(3, "2026-12-08T14:01:00.300+00:00", "公开话题", [("[user]", "今天天气不错")])
    sp.compact([1, 2, 3, 4])
    cursor = sync(sp.client(), env.w, {})
    env.w.upload([note("n1", "备忘 暗号C", "2026-12-08T14:02:00")])
    env.project()

    def seqs() -> dict[int, int]:
        return {r["payload"]["screenpipe_frame_id"]: r["seq"] for r in env.r.get("/v1/records", kind="screen.frame")["records"]}

    seq = seqs()

    def frame_colors() -> list:
        return [image(env, seq[i]).status_code == 200 and colors(image(env, seq[i]).content)[0] for i in (1, 2, 3, 4)]

    assert all(frame_colors())
    window = Scope(utc("2026-12-08T14:00:00"), utc("2026-12-08T14:05:00"))

    # 按 App：只删微信的帧、它们的界面元素、界面事件（指向微信的帧的事件不管是哪个 App 的）；同一段 MP4 里 Claude 的帧还在
    rep = erase.execute(env.pool, env.ctx.blobs, Scope(window.t_from, window.t_to, app="WeChat"), by="测试", screenpipe=None)
    assert rep["records"] == {"screen.elements": 2, "screen.frame": 2, "screen.ui_event": 3}
    assert rep["screenpipe"]["action"] is None and "最多还留 7 天" in rep["screenpipe"]["note"]
    env.project()
    finish(env)
    got = frame_colors()
    assert near(got[0], RED) and got[1] is False and near(got[2], BLUE) and got[3] is False
    assert env.r.get("/v1/search", q="中午吃饭", mode="keyword")["results"] == []
    assert len(env.r.get("/v1/search", q="今天天气不错", mode="keyword")["results"]) == 2    # 帧的片段、消息
    assert [r["ext_id"] for r in env.r.get("/v1/records", kind="note")["records"]] == ["n1"]

    # 删的时候还没搬进来的微信的东西（最近几十秒的帧、界面元素、事件、解析出的消息），以后搬来也不留；回答里数得出来
    sp.add(5, "2026-12-08T14:04:50+00:00", "WeChat", "小王", "小王：宝塔镇河妖又来了", color=None)   # 最近几十秒的帧
    sp.add_elements(5, [("accessibility", "AXStaticText", "宝塔镇河妖又来了")])
    sp.add_event("2026-12-08T14:04:51+00:00", "click", app_name="WeChat", window_title="小王", frame_id=5,
                 element_value="晚到的事件")
    sp.parse(5, "2026-12-08T14:04:50.300+00:00", "小王", [("小王", "宝塔镇河妖又来了")])      # 晚到的解析和消息
    refused = []
    real_upload = env.w.upload

    def upload(*a, **kw):
        out = real_upload(*a, **kw)
        refused.append(out["refused"])
        return out

    env.w.upload = upload
    cursor = sync(sp.client(), env.w, cursor)
    env.w.upload = real_upload
    assert sum(refused) == 6          # 帧、界面元素、事件、解析、对话条目、消息
    env.project()
    assert "又来了".encode() not in stored(env) and "晚到的事件".encode() not in stored(env)
    assert env.r.get("/v1/search", q="又来了", mode="keyword")["results"] == [] and zero_lag(env)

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
    app_write(env, ledger.record("chat.conversation", "c2", {"title": "问暗号"}, ms("2026-12-09T00:29:00")),
              ledger.record("chat.message", "q1", {"conversation_id": "c2", "turn": 1, "text": "暗号是什么"},
                            ms("2026-12-09T00:30:00")))
    env.project()
    with env.pool.connection() as conn:
        assert erase.report(erase.plan(conn, Scope(app="Claude", title="秘密计划"), env.ctx.blobs))["turns"] == {
            "referencing": 1, "later": 0, "checks": 0, "erased": False}
    rep = erase.execute(env.pool, env.ctx.blobs, Scope(app="Claude", title="秘密计划", turns=True), by="测试", screenpipe=None)
    # 第 1 轮就引用了：整个对话（标题就是第一句话）一起删
    assert rep["records"] == {"chat.conversation": 1, "chat.message": 1, "gateway.turn": 1, "screen.conversation": 1,
                              "screen.document": 1, "screen.elements": 1, "screen.frame": 1, "screen.message": 2,
                              "screen.semantic_run": 1, "screen.ui_event": 1}
    assert "秘密计划" not in json.dumps(rep, ensure_ascii=False) and "title" not in json.dumps(rep["scope"])
    env.project()
    finish(env)
    assert zero_lag(env)
    got = frame_colors()
    assert got[0] is False and near(got[2], BLUE)
    for w in SECRET:
        assert env.r.get("/v1/search", q=w, mode="keyword")["results"] == []
    assert len(env.r.get("/v1/search", q="今天天气不错", mode="keyword")["results"]) == 2
    assert [r["payload"]["title"] for r in env.r.get("/v1/records", kind="screen.conversation")["records"]] == ["公开话题"]
    with env.pool.connection() as conn:
        assert gateway.next_turn(conn, "c2") == 2                 # 删掉的轮次的编号不再用
        assert conn.execute("SELECT count(*) AS n FROM chat_conversations").fetchone()["n"] == 0
    assert env.r.get("/v1/gateway/turns")["turns"] == []
    mp4 = env.r.get(f"/v1/records/{env.r.get('/v1/records', kind='screen.video')['records'][0]['seq']}")
    assert [near(c, BLACK) for c in colors(env.http.get(f"/v1/blobs/sha256:{mp4['blobs'][0]['sha256']}",
                                                         headers=env.r.headers).content)] == [True, True, False, True]
    assert env.scalar("SELECT title FROM erase_scopes WHERE chat") == "秘密计划"

    # 这个对话晚到的一次解析（删的时候还没搬）：它的帧、元素、消息都补删。Screenpipe 的解析编号撞上了、但 App 或时间对不上的帧不删
    sp.add(6, "2026-12-08T14:02:00+00:00", "Claude", "Claude", "秘密计划 又看了一眼 天王盖地虎", color=None)
    sp.add(7, "2026-12-08T14:02:30+00:00", "Finder", "下载", "照片", color=None)
    sp.add_elements(6, [("accessibility", "AXStaticText", "天王盖地虎")])
    sp.add_elements(7, [("accessibility", "AXStaticText", "照片")])
    sp.parse(6, "2026-12-08T14:02:00.300+00:00", "秘密计划", [("Claude", "宝塔镇河妖")])
    sp.db.execute("UPDATE frames SET semantic_run_id = 1 WHERE id = 7")     # 编号 1 是删掉的那次解析的
    cursor = sync(sp.client(), env.w, cursor)
    env.project()
    seq = seqs()
    assert 6 not in seq and 7 in seq
    assert not has_secret(stored(env)) and zero_lag(env)

    # 搬运器从头再搬一遍（书签清零）：删掉的全补删，原来的 MP4 换黑以后再收；对账不把删掉的算成缺
    current = {k: len(env.r.get("/v1/records", kind=k, limit=1000)["records"]) for k in (
        "screen.frame", "screen.elements", "screen.ui_event", "screen.message", "screen.semantic_run")}
    sync(sp.client(), env.w, {})
    env.project()
    finish(env)
    assert {k: len(env.r.get("/v1/records", kind=k, limit=1000)["records"]) for k in current} == current
    assert not has_secret(stored(env)) and zero_lag(env)
    with env.pool.connection() as conn:
        assert sum(x["missing_count"] for x in check(sp.client(), conn)) == 0

    # 删的时候 Screenpipe 还没把截图压进 MP4：后来 MP4 送来，那一帧收件时就换成黑帧
    sp.add(8, "2026-12-08T14:03:00+00:00", "WeChat", "小王", "小王：在吗", color="lime")
    sp.add(9, "2026-12-08T14:03:30+00:00", "Claude", "Claude", "好的", color="cyan")
    cursor = sync(sp.client(), env.w, cursor)
    env.project()
    seq = seqs()
    assert 8 not in seq                       # 窗里的微信帧：收下就补删
    sp.compact([8, 9])
    sync(sp.client(), env.w, cursor)
    env.project()
    finish(env)
    assert near(colors(image(env, seq[9]).content)[0], CYAN)
    newest = max(env.r.get("/v1/records", kind="screen.video")["records"], key=lambda r: r["t_event"])
    assert [x.get("erased", False) for x in newest["payload"]["frames"]] == [True, False]
    blob = env.r.get(f"/v1/records/{newest['seq']}")["blobs"][0]["sha256"]
    got = colors(env.http.get(f"/v1/blobs/sha256:{blob}", headers=env.r.headers).content)
    assert near(got[0], BLACK) and near(got[1], CYAN)
    assert not has_secret(stored(env)) and zero_lag(env)
    assert env.scalar("SELECT count(*) FROM erased_blobs e JOIN blobs b USING (sha256)") == 0


def test_shared_elements_outside_the_window(env, no_jpeg_copies):
    """窗外的帧和窗里被删的帧用同一个界面元素文件（Screenpipe 的 elements_ref_frame_id）：删以后才搬来也照收，文件留着。"""
    sp = FakeScreenpipe()
    sp.add(1, "2026-12-08T14:00:00+00:00", "WeChat", "小王", "宝塔镇河妖", color=None)
    sp.add_elements(1, [("accessibility", "AXStaticText", "同一个界面")])
    cursor = sync(sp.client(), env.w, {})
    env.project()
    rep = erase.execute(env.pool, env.ctx.blobs, Scope(utc("2026-12-08T14:00"), utc("2026-12-08T14:05"), app="WeChat"),
                        by="测试", screenpipe=None)
    assert rep["records"] == {"screen.elements": 1, "screen.frame": 1} and rep["files"]["count"] == 1
    sha = env.scalar("SELECT sha256 FROM erased_blobs")
    sp.add(2, "2026-12-08T14:10:00+00:00", "Claude", "Claude", "窗外", color=None, ref=1)
    refused = []
    real_upload = env.w.upload

    def upload(*a, **kw):
        refused.append((out := real_upload(*a, **kw))["refused"])
        return out
    env.w.upload = upload
    sync(sp.client(), env.w, cursor)
    env.w.upload = real_upload
    assert sum(refused) == 0
    assert env.ctx.blobs.has(f"blobs/{sha[:2]}/{sha[2:4]}/{sha}")
    assert env.scalar("SELECT count(*) FROM erased_blobs") == 0        # 又被正常用上了：从名单里去掉
    assert live(env, "kind = 'screen.elements'") == 1


def test_secretary_conversation_and_turns(env):
    def t(m: int) -> int:
        return ms("2026-12-09T00:00:00") + m * 60_000

    # 秘书的对话 s1：消息、回答、提醒、筛提醒和推断跟进的留底、跟进、主动消息、推送
    app_write(env,
              ledger.record("chat.conversation", "s1", {"title": "私事 天王盖地虎"}, t(1)),
              ledger.record("chat.message", "q1", {"conversation_id": "s1", "turn": 1, "text": "天王盖地虎是什么"}, t(1)),
              ledger.record("chat.reminder", "r1", {"reminder_id": "r1", "conversation_id": "s1", "text": "提醒 宝塔镇河妖",
                                                    "due_ms": t(60), "tz": "Europe/London", "status": "active",
                                                    "fired_ms": None, "origin": "asked", "turn": 1, "created_ms": t(1)}, t(1)),
              ledger.record("audit.asked", "s1/1", {"conversation": "s1", "turn": 1, "found": [{"what": "宝塔镇河妖"}]}, t(1)),
              ledger.record("audit.inferred", "s1/1", {"conversation": "s1", "turn": 1, "found": []}, t(1)),
              ledger.record("chat.proactive", "p1", {"conversation_id": "s1", "message_id": "p1", "text": "该宝塔镇河妖了",
                                                     "summary": "宝塔镇河妖", "reason": "followup", "reminder_id": "r1"}, t(61)),
              ledger.record("audit.followup", f"r1/{t(61)}", {"reminder_id": "r1", "conversation": "s1",
                                                              "message_id": "p1"}, t(61)),
              ledger.record("push.sent", "apns-1", {"message_id": "p1", "alert_body": "宝塔镇河妖"}, t(61)),
              ledger.record("push.sent", "apns-2", {"message_id": "s1/1", "alert_body": "天王盖地虎的意思"}, t(2)))
    turn(env, "s1", 1, [])
    app_write(env, ledger.record("chat.conversation", "s2", {"title": "别的"}, t(3)))
    env.project()
    rep = erase.execute(env.pool, env.ctx.blobs, Scope(conversation="s1"), by="测试", screenpipe=None)
    assert rep["records"] == {"audit.asked": 1, "audit.followup": 1, "audit.inferred": 1, "chat.conversation": 1,
                              "chat.message": 1, "chat.proactive": 1, "chat.reminder": 1, "gateway.turn": 1, "push.sent": 2}
    env.project()
    assert live(env, "source_id IN ('secretary', 'mac:gateway') AND kind <> 'chat.conversation'") == 0
    assert env.scalar("SELECT count(*) FROM tombstones") == 10
    assert not has_secret(stored(env)) and zero_lag(env)
    assert env.scalar("SELECT count(*) FROM chat_reminders") == 0

    # --turns：引用过被删内容的那一轮起，这个对话后面的轮次一起删（消息、建的提醒、留底、推送）；前面的轮次和对话本身留着。
    # 看清单的那一次引用了：留底、它发的主动消息、推送一起删
    env.w.upload([note("n1", "暗号 天王盖地虎", "2026-12-08T13:02:00"), note("n0", "别的 苹果派", "2026-12-08T12:00:00")])
    env.project()
    n1, n0 = seqs_by_ext(env, "note")["n1"], seqs_by_ext(env, "note")["n0"]
    app_write(env, ledger.record("chat.conversation", "c", {"title": "问问"}, t(10)),
              *[ledger.record("chat.message", f"m{i}", {"conversation_id": "c", "turn": i, "text": f"第 {i} 句"}, t(10 + i))
                for i in (1, 2, 3, 4)],
              ledger.record("chat.reminder", "r3", {"reminder_id": "r3", "conversation_id": "c", "text": "提醒",
                                                    "due_ms": t(90), "tz": "Europe/London", "status": "active",
                                                    "fired_ms": None, "origin": "asked", "turn": 3, "created_ms": t(13)}, t(13)),
              ledger.record("audit.asked", "c/3", {"conversation": "c", "turn": 3, "found": []}, t(13)),
              ledger.record("push.sent", "apns-3", {"message_id": "c/4", "alert_body": "回答"}, t(14)),
              ledger.record("chat.proactive", "pc", {"conversation_id": "00000000-0000-4000-8000-000000000000",
                                                     "message_id": "pc", "text": "清单：有新情况", "summary": "新情况",
                                                     "reason": "heartbeat", "check_id": "k"}, t(20)),
              ledger.record("audit.check", f"k/{t(20)}", {"item_id": "k", "found": [{"kind": "note", "seq": n1, "t": "x"}],
                                                          "picked": ["暗号"], "message_id": "pc"}, t(20)),
              ledger.record("push.sent", "apns-4", {"message_id": "pc", "alert_body": "新情况"}, t(20)))
    turn(env, "c", 1, [{"kind": "note", "seq": n0, "t": "x"}])
    turn(env, "c", 2, [{"kind": "note", "seq": n1, "t": "x"}])
    turn(env, "c", 3, [])
    turn(env, "c", 4, [{"kind": "note", "seq": n1, "t": "x"}])
    env.project()
    scope = Scope(utc("2026-12-08T13:00"), utc("2026-12-08T13:05"), source="iphone:notes", turns=True)
    with env.pool.connection() as conn:
        rep = erase.report(erase.plan(conn, scope, env.ctx.blobs))
    assert rep["turns"] == {"referencing": 2, "later": 1, "checks": 1, "erased": True}
    rep = erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=None)
    assert rep["records"] == {"audit.asked": 1, "audit.check": 1, "chat.message": 3, "chat.proactive": 1, "chat.reminder": 1,
                              "gateway.turn": 3, "note": 1, "push.sent": 2}
    env.project()
    assert live(env, "kind = 'gateway.turn' AND split_part(ext_id, '/', 1) = 'c'") == 1
    assert live(env, "kind = 'chat.message' AND payload->>'conversation_id' = 'c'") == 1
    assert live(env, "kind = 'chat.conversation' AND ext_id = 'c'") == 1 and zero_lag(env)
    with env.pool.connection() as conn:
        assert gateway.next_turn(conn, "c") == 5


def test_failures_leave_nothing_behind(env, monkeypatch):
    env.w.upload([shot(env, "2026-12-08T13:00:00", "WeChat", "小王", "天王盖地虎"),
                  shot(env, "2026-12-08T13:10:00", "Claude", "Claude", "苹果派")])
    env.w.upload([video(env, [("2026-12-08T13:00:00", "red"), ("2026-12-08T13:10:00", "lime")])])
    env.project()
    scope = Scope(utc("2026-12-08T13:00"), utc("2026-12-08T13:05"))
    before = snapshot(env)

    # 参数写错、没配 Screenpipe 的令牌：做任何事以前就报错
    for bad in (Scope(utc("2026-12-08T13:00"), utc("2026-12-08T13:05"), source=""), Scope(app=" ", title="x"),
                Scope(conversation=""), Scope(utc("2026-12-08T13:00"), datetime.now(timezone.utc) + timedelta(hours=1))):
        with pytest.raises(ValueError):
            erase.execute(env.pool, env.ctx.blobs, bad, by="测试", screenpipe=None)
    with pytest.raises(SystemExit, match="--source 是空的"):
        erase.cli(SimpleNamespace(what="range", t_from="2026-12-08T13:00:00", t_to="2026-12-08T13:05:00", source="",
                                  app=None, turns=False, execute=False), env.http.app.state.settings, env.pool)
    # 用不上的条件不能不作声就丢掉：整个对话、整条、整件一起删，不能只删一段
    for whole in ({"conversation": "c1"}, {"memory": "f1"}, {"errand": "2026-12-20-153012"}):
        for part in ({"t_from": utc("2026-12-08T13:00")}, {"t_to": utc("2026-12-08T13:05")}, {"app": "WeChat"}, {"app": "WeChat", "title": "x"},
                     {"source": "mac:screen"}, *([{"turns": True}] if "errand" not in whole else [])):
            with pytest.raises(ValueError, match="一起"):
                erase.execute(env.pool, env.ctx.blobs, Scope(**whole, **part), by="测试", screenpipe=None)
    with pytest.raises(SystemExit, match="--id 不能和 --from 一起给：整个对话一起删，不能只删一段"):
        erase.cli(SimpleNamespace(what="conversation", id="c1", t_from="2026-12-08T13:00:00", t_to=None, app=None, title=None, turns=False, execute=True),
                  env.http.app.state.settings, env.pool)
    with pytest.raises(NotConfigured):
        erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=None)
    assert snapshot(env) == before
    # 编码以后、提交以前出错：临时文件删掉，文件库里不多一个文件，也没叫 Screenpipe 删
    calls = []
    monkeypatch.setattr(ingest, "append_records", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("写坏了")))
    with pytest.raises(RuntimeError):
        erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=fake_screenpipe(calls))
    monkeypatch.undo()
    assert snapshot(env)[0] == before[0] and snapshot(env)[1] == before[1] and calls == []

    # 提交以后要动的文件：本来就不在的不算做完，报出来；上一次删到一半、已经删掉了的（dropping_at 有值）算
    erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=fake_screenpipe(calls))
    env.project()
    finish(env)
    assert env.scalar("SELECT count(*) FROM erase_files WHERE done_at IS NULL") == 0
    assert not has_secret(stored(env))
    with env.pool.connection() as conn, conn.transaction():
        conn.execute("INSERT INTO erase_files (key, dropping_at) VALUES ('blobs/00/00/' || repeat('0', 64), NULL),"
                     " ('blobs/11/11/' || repeat('1', 64), now()), ('inbox/2026/12/gone.jsonl', NULL)")
    with env.pool.connection() as conn:
        errors = dict(erase.finish_files(conn, env.ctx.blobs))
        assert set(errors) == {"blobs/00/00/" + "0" * 64, "inbox/2026/12/gone.jsonl"} and all("没见过" in e for e in errors.values())
        assert erase._pending(conn) == {"batches": 1, "videos": 0, "files": 1, "diary_days": 0, "errand_folders": 0, "screenpipe": 0}


def test_projector_stops_on_an_erase_it_cannot_clear(env, monkeypatch):
    env.w.upload([note("n1", "天王盖地虎", "2026-12-08T13:02:00")])
    env.project()
    erase.execute(env.pool, env.ctx.blobs, Scope(utc("2026-12-08T13:00"), utc("2026-12-08T13:05"), source="iphone:notes"),
                  by="测试", screenpipe=None)

    def broken(self, cur, rec, seqs):
        raise RuntimeError("坏了")

    monkeypatch.setattr(search.SearchProjector, "clear", broken)
    env.project()
    p = next(p for p in env.r.status()["projections"] if p["name"] == "search")
    assert "清不掉删除记录" in p["last_error"] and p["lag"] == 1                         # 停在这里
    assert env.r.get("/v1/search", q="天王盖地虎", mode="keyword")["results"] == []     # 被删记录的行删除时当场删了
    monkeypatch.undo()
    env.project()
    assert env.r.get("/v1/search", q="天王盖地虎", mode="keyword")["results"] == [] and zero_lag(env)


def test_screen_conversation_unchanged_screen_and_reused_numbers(env, no_jpeg_copies):
    """画面不动时 Screenpipe 不新建解析，后来的帧挂到原来那次解析上：几分钟以后的帧也删掉。
    Screenpipe 的库重建以后解析编号从头数：一个月前编号一样、App 一样的别的对话不删。标题等帧、解析、条目都搬过窗尾才清。"""
    old = ms("2026-11-08T10:00:00")
    env.w.upload([      # 一个月前，另一个对话，Screenpipe 那时的解析编号也是 1
        {"source": "mac:screen", "kind": "screen.frame", "ext_id": f"monitor_3-{old}", "t_event_ms": old,
         "payload": {"app": "Claude", "window": "Claude", "text": "旧话题 樱桃", "display": "monitor_3",
                     "width": None, "height": None}},
        {"source": "mac:screen", "kind": "screen.elements", "ext_id": f"monitor_3-{old}", "t_event_ms": old,
         "payload": {"semantic_run_id": 1, "rows": 0}},
        {"source": "mac:screen", "kind": "screen.semantic_run", "ext_id": "oldrun", "t_event_ms": old + 300,
         "payload": {"id": 1, "app": "Claude", "items": [{"item": "oldconv", "kind": "conversation"},
                                                        {"item": "oldmsg", "kind": "message"}]}},
        {"source": "mac:screen", "kind": "screen.conversation", "ext_id": "oldconv", "t_event_ms": old + 300,
         "payload": {"title": "旧话题", "app": "Claude", "run_id": 1}},
        {"source": "mac:screen", "kind": "screen.message", "ext_id": "oldmsg", "t_event_ms": old + 300,
         "payload": {"body": "樱桃", "actor": "我", "conversation": "旧话题", "app": "Claude", "app_id": "x", "run_id": 1}}])
    sp = FakeScreenpipe()
    for i, ts in ((1, "14:00:00"), (2, "14:01:30"), (3, "14:04:00"), (4, "14:09:00")):
        sp.add(i, f"2026-12-08T{ts}+00:00", "Claude", "Claude", f"秘密计划 天王盖地虎 {i}", color=None, ref=1 if i > 1 else None)
    sp.add_elements(1, [("accessibility", "AXStaticText", "天王盖地虎")])
    run1 = sp.parse(1, "2026-12-08T14:00:00.300+00:00", "秘密计划", [("Claude", "宝塔镇河妖")])
    assert run1 == 1
    sp.db.execute("UPDATE frames SET semantic_run_id = 1 WHERE id IN (2, 3, 4)")    # 画面没变：挂到原来那次解析上
    sync(sp.client(), env.w, {})
    env.project()
    assert live(env, "kind = 'screen.frame'") == 5
    rep = erase.execute(env.pool, env.ctx.blobs, Scope(app="Claude", title="秘密计划"), by="测试", screenpipe=None)
    assert rep["records"] == {"screen.conversation": 1, "screen.elements": 4, "screen.frame": 4, "screen.message": 1,
                              "screen.semantic_run": 1}
    env.project()
    assert live(env, "kind = 'screen.frame'") == 1 and live(env, "ext_id IN ('oldrun', 'oldconv', 'oldmsg')") == 3
    assert live(env, "kind = 'screen.elements' AND (payload->>'semantic_run_id')::int = 1") == 1
    assert len(env.r.get("/v1/search", q="樱桃", mode="keyword")["results"]) == 2
    for w in SECRET:
        assert env.r.get("/v1/search", q=w, mode="keyword")["results"] == []

    # 标题：帧、解析、条目三张表的书签都过了窗尾才清（test_erase_screenpipe.py）
    later = int((datetime.now(timezone.utc) + timedelta(minutes=10)).timestamp() * 1000)
    mark = {"mac:screen": {"frame_id": 9, "semantic_run_id": 9, "semantic_item_id": 9}}
    env.w.upload([{"source": "mac:screen", "kind": "screen.frame", "ext_id": f"monitor_3-{later}", "t_event_ms": later,
                   "payload": {"app": "Finder", "window": "下载", "text": "后来", "display": "monitor_3", "screenpipe_frame_id": 9}},
                  {"source": "mac:screen", "kind": "screen.semantic_run", "ext_id": "laterrun", "t_event_ms": later,
                   "payload": {"id": 9, "app": "Notes", "items": []}}], cursors=mark)
    with env.pool.connection() as conn:
        assert erase.clear_titles(conn) == 0
    env.w.upload([{"source": "mac:screen", "kind": "screen.message", "ext_id": "later", "t_event_ms": later,
                   "payload": {"body": "后来的", "app": "Notes", "run_id": 9, "id": 9}}], cursors=mark)
    with env.pool.connection() as conn:
        assert erase.clear_titles(conn) == 1
    assert env.scalar("SELECT title FROM erase_scopes") is None


def mp4_of(env, ext_id: str) -> tuple[int, str]:
    """MP4 段的当前版本：（记录编号，文件库的 key）。"""
    r = env.r.get("/v1/records", kind="screen.video", limit=1000)["records"]
    seq = max(x["seq"] for x in r if x["ext_id"] == ext_id)
    sha = env.scalar("SELECT sha256 FROM record_blobs WHERE record_seq = %s", seq)
    return seq, f"blobs/{sha[:2]}/{sha[2:4]}/{sha}"


def test_files_after_commit_and_stale_uploads(env, monkeypatch):
    """新编的 MP4 放进文件库以前要核对；旧的等新的确实放进去、投影器跟上再删。放不进去（出错）：旧的留着，下次再放；
    临时文件空了、坏了：从旧文件照样再编一份，编出来的不一样（编码器换过版本）就写一个新版本指向它。同一段里没删的帧一直有图。
    别的接着做，后台活别的事照做。
    删掉的文件又传上来：只扫这一批引用到的；别的批次不碰它，一小时以后没人用才扫掉。"""
    env.w.upload([shot(env, "2026-12-08T13:00:00", "WeChat", "小王", "天王盖地虎"),
                  shot(env, "2026-12-08T13:10:00", "Claude", "Claude", "苹果派")])
    seg = video(env, [("2026-12-08T13:00:00", "red"), ("2026-12-08T13:10:00", "lime")])
    env.w.upload([seg])
    elements = zstandard.ZstdCompressor().compress("天王盖地虎 的界面".encode())
    sha_el = env.w.put_blob(elements, "application/zstd")
    env.w.upload([{"source": "mac:screen", "kind": "screen.elements", "ext_id": f"monitor_3-{ms('2026-12-08T13:00:00')}",
                   "t_event_ms": ms("2026-12-08T13:00:00"), "payload": {"rows": 1},
                   "blobs": [{"sha256": sha_el, "role": "original", "mime": "application/zstd"}]}])
    env.project()
    kept = seqs_by_ext(env, "screen.frame")[f"monitor_3-{ms('2026-12-08T13:10:00')}"]
    _, old = mp4_of(env, seg["ext_id"])
    env.ctx.erase_rules = env.ctx.diary.parent / "删除规则.md"
    job = RulesJob(env.pool, env.ctx, next(p for p in REGISTRY if p.name == "erase_rules"), clock=Clock("2026-12-09T12:00:00"))
    state = lambda: next(x for x in env.r.status()["projections"] if x["name"] == "erase_rules")["state"]   # noqa: E731

    # 放进文件库出错：记下错，旧的留着（投影器跟上了也不删），下一次放进去了才删
    put = type(env.ctx.blobs).put_file
    monkeypatch.setattr(type(env.ctx.blobs), "put_file", lambda *a: (_ for _ in ()).throw(OSError("磁盘满了")))
    erase.execute(env.pool, env.ctx.blobs, Scope(utc("2026-12-08T13:00"), utc("2026-12-08T13:05"), app="WeChat"),
                  by="测试", screenpipe=None)
    env.project()
    job.step()
    _, new = mp4_of(env, seg["ext_id"])
    assert [e["key"] for e in state()["files_errors"]] == [new] and "磁盘满了" in state()["files_errors"][0]["error"]
    assert env.ctx.blobs.has(old) and not env.ctx.blobs.has(new)
    # 投影器已经指向新的、新的还没放进去：没删的帧从旧文件读；整个文件还拿不到（404，不是 500）
    assert near(colors(image(env, kept).content)[0], LIME)
    sha_new = new.rsplit("/", 1)[1]
    assert env.http.get(f"/v1/blobs/sha256:{sha_new}", headers=env.r.headers).status_code == 404
    assert state()["next_at"] == "2026-12-10T12:00:00+00:00" and env.ctx.erase_rules.exists()   # 别的照做
    assert not env.ctx.blobs.has(f"blobs/{sha_el[:2]}/{sha_el[2:4]}/{sha_el}")
    monkeypatch.setattr(type(env.ctx.blobs), "put_file", put)
    job.step()
    assert not state()["files_errors"] and env.ctx.blobs.has(new) and not env.ctx.blobs.has(old)
    assert [near(c, w) for c, w in zip(colors(env.ctx.blobs.get_bytes(new)), (BLACK, LIME))] == [True, True]
    assert near(colors(image(env, kept).content)[0], LIME)

    # 临时文件成了空的（断电），编码器又换过版本：从原文件再编一份，写新版本；原文件等新的放进去、投影器跟过新版本才删
    env.w.upload([shot(env, "2026-12-08T14:00:00", "WeChat", "小王", "宝塔镇河妖"),
                  shot(env, "2026-12-08T14:10:00", "Claude", "Claude", "苹果派 2")])
    seg = video(env, [("2026-12-08T14:00:00", "blue"), ("2026-12-08T14:10:00", "yellow")])
    env.w.upload([seg])
    env.project()
    kept = seqs_by_ext(env, "screen.frame")[f"monitor_3-{ms('2026-12-08T14:10:00')}"]
    first, old = mp4_of(env, seg["ext_id"])
    monkeypatch.setattr(erase, "finish_files", lambda *a, **kw: [])      # 提交以后没来得及做文件
    erase.execute(env.pool, env.ctx.blobs, Scope(utc("2026-12-08T14:00"), utc("2026-12-08T14:05"), app="WeChat"),
                  by="测试", screenpipe=None)
    monkeypatch.undo()
    broken_seq, broken = mp4_of(env, seg["ext_id"])
    open(env.scalar("SELECT tmp FROM erase_files WHERE key = %s", broken), "wb").close()
    encode = videos.black_frames
    monkeypatch.setattr(videos, "black_frames", lambda mp4, black: encode(mp4, black) + b"\0\0\0\x08free")     # 画面一样，字节不一样
    env.project()
    job.step()
    seq, new = mp4_of(env, seg["ext_id"])
    assert seq > broken_seq and new != broken and not state()["files_errors"]
    assert near(colors(image(env, kept).content)[0], YELLOW)          # 投影器还指着坏的那个：从原文件读
    assert env.ctx.blobs.has(new) and not env.ctx.blobs.has(broken) and env.ctx.blobs.has(old)
    assert env.scalar("SELECT count(*) FROM blobs WHERE sha256 = %s", broken.rsplit("/", 1)[1]) == 0
    assert [near(c, w) for c, w in zip(colors(env.ctx.blobs.get_bytes(new)), (BLACK, YELLOW))] == [True, True]
    env.project()
    job.step()
    assert not env.ctx.blobs.has(old) and near(colors(image(env, kept).content)[0], YELLOW)
    assert env.scalar("SELECT count(*) FROM erase_files WHERE done_at IS NULL") == 0 and zero_lag(env)

    # 删掉的文件又传上来（批次还没到）：别的来源的批次不扫它
    env.w.put_blob(elements, "application/zstd")
    env.w.upload([note("n1", "别的笔记", "2026-12-08T15:00:00")])
    assert env.ctx.blobs.has(f"blobs/{sha_el[:2]}/{sha_el[2:4]}/{sha_el}")
    job.step()                                                         # 刚传上来：后台活也先不扫
    assert env.ctx.blobs.has(f"blobs/{sha_el[:2]}/{sha_el[2:4]}/{sha_el}")
    with env.pool.connection() as conn, conn.transaction():
        conn.execute("UPDATE blobs SET created_at = now() - interval '2 hours' WHERE sha256 = %s", (sha_el,))
    job.step()                                                         # 一小时没人用：扫掉
    assert not env.ctx.blobs.has(f"blobs/{sha_el[:2]}/{sha_el[2:4]}/{sha_el}")
    assert env.scalar("SELECT count(*) FROM blobs WHERE sha256 = %s", sha_el) == 0


def test_frames_missing_from_the_payload(env):
    """MP4 段里有 payload 没列的帧（搬之前 Screenpipe 那边删了它们的行，文件里还有画面）：
    · 换黑帧以后的帧数和原文件自己的比：删得了；不是按时间段删的，没列的帧不动。
    · 按时间段删（Screenpipe 那边也删）以后才收进来的段：没列的帧换黑（它们的行是 delete-range 删的）。
    · 叫 Screenpipe 删的时候收进来的段：窗已经记下了，收的时候一样换黑。"""
    def segment(frames: list[tuple[str, str]], listed: list[int]) -> dict:
        seg = video(env, frames)
        seg["payload"]["frames"] = [f for f in seg["payload"]["frames"] if f["offset_index"] in listed]
        seg["t_event_ms"], seg["t_event_end_ms"] = ms(frames[listed[0]][0]), ms(frames[listed[-1]][0])
        return seg

    def looks(seg: dict) -> list[bool]:
        want = {"blue": BLUE, "red": RED, "lime": LIME, "yellow": YELLOW, "cyan": CYAN, "gray": GRAY, "black": BLACK}
        _, key = mp4_of(env, seg["ext_id"])
        got = colors(env.ctx.blobs.get_bytes(key))
        return [near(c, want[w]) for c, w in zip(got, seg["want"])] + [len(got) == len(seg["want"])]

    env.w.upload([shot(env, "2026-12-08T13:00:00", "WeChat", "小王", "天王盖地虎"),
                  shot(env, "2026-12-08T13:10:00", "Claude", "Claude", "苹果派")])
    a = segment([("2026-12-08T12:59:00", "blue"), ("2026-12-08T13:00:00", "red"), ("2026-12-08T13:10:00", "lime")], [1, 2])
    env.w.upload([a])
    env.project()
    erase.execute(env.pool, env.ctx.blobs, Scope(utc("2026-12-08T13:00"), utc("2026-12-08T13:05"), app="WeChat"),
                  by="测试", screenpipe=None)
    a["want"] = ["blue", "black", "lime"]
    assert all(looks(a))

    # 按时间段删了 15:00–15:05（Screenpipe 那边也删）；之后才搬来的段，15:04 那帧的行在 Screenpipe 那边已经删了
    erase.execute(env.pool, env.ctx.blobs, Scope(utc("2026-12-08T15:00"), utc("2026-12-08T15:05")), by="测试",
                  screenpipe=fake_screenpipe([]))
    env.w.upload([shot(env, "2026-12-08T15:06:00", "Claude", "Claude", "后来")])
    b = segment([("2026-12-08T15:04:00", "cyan"), ("2026-12-08T15:06:00", "yellow")], [1])
    env.w.upload([b])
    b["want"] = ["black", "yellow"]
    assert all(looks(b))

    # 删 16:00–16:05：Screenpipe 删的时候，搬运器正好送来一段（16:03 那帧的行刚被删）
    env.w.upload([shot(env, "2026-12-08T16:07:00", "Claude", "Claude", "再后来")])
    c = segment([("2026-12-08T16:03:00", "cyan"), ("2026-12-08T16:07:00", "gray")], [1])

    def handle(request: httpx.Request) -> httpx.Response:
        env.w.upload([c])
        return httpx.Response(200, json={"frames_deleted": 1})
    erase.execute(env.pool, env.ctx.blobs, Scope(utc("2026-12-08T16:00"), utc("2026-12-08T16:05")), by="测试",
                  screenpipe=httpx.Client(base_url="http://127.0.0.1:3030", transport=httpx.MockTransport(handle)))
    c["want"] = ["black", "gray"]
    assert all(looks(c))
    env.project()
    assert zero_lag(env) and near(colors(image(env, seqs_by_ext(env, "screen.frame")[c["payload"]["frames"][0]["ext_id"]])
                                         .content)[0], GRAY)


def test_erase_again_before_the_new_mp4_is_in(env, monkeypatch):
    """新编的 MP4 还在 tmp/ 等着放进文件库时，又删到同一段：收件补删、再下一次删除都照常做，从原文件编，黑帧取并集。
    这期间没删的帧一直从原文件读得出（读图接口、看图描述读的 video.read）。"""
    f = {t: shot(env, f"2026-12-08T{t}", app, app, text) for t, app, text in (
        ("13:00:00", "WeChat", "天王盖地虎"), ("13:01:00", "Safari", "宝塔镇河妖"), ("13:02:00", "Finder", "下载 宝塔镇河妖"), ("13:10:00", "Claude", "苹果派"))}
    late = shot(env, "2026-12-08T13:01:00", "WeChat", "小王", "宝塔镇河妖")                 # 这一帧又来一版，App 是微信
    env.w.upload(list(f.values()))
    seg = video(env, [("2026-12-08T13:00:00", "red"), ("2026-12-08T13:01:00", "blue"), ("2026-12-08T13:02:00", "yellow"),
                      ("2026-12-08T13:10:00", "lime")])
    env.w.upload([seg])
    env.project()
    kept = seqs_by_ext(env, "screen.frame")[f["13:10:00"]["ext_id"]]
    _, old = mp4_of(env, seg["ext_id"])
    monkeypatch.setattr(erase, "finish_files", lambda *a, **kw: [])      # 新的一直放不进去
    erase.execute(env.pool, env.ctx.blobs, Scope(utc("2026-12-08T13:00"), utc("2026-12-08T13:05"), app="WeChat"),
                  by="测试", screenpipe=None)
    env.project()
    assert near(colors(image(env, kept).content)[0], LIME)

    def pending() -> str:
        _, key = mp4_of(env, seg["ext_id"])
        assert not env.ctx.blobs.has(key)
        with env.pool.connection() as conn:                               # 看图描述读的也是它
            assert [near(c, w) for c, w in zip(colors(videos.read(conn, env.ctx.blobs, key.rsplit("/", 1)[1])),
                                               (RED, BLUE, YELLOW, LIME))] == [True] * 4
        return key

    first = pending()
    assert env.w.upload([late])["refused"] == 1                          # 收件补删碰到这一段：照收，不卡住
    env.project()
    second = pending()
    assert second != first and near(colors(image(env, kept).content)[0], LIME)
    erase.execute(env.pool, env.ctx.blobs, Scope(utc("2026-12-08T13:00"), utc("2026-12-08T13:05"), app="Finder"),
                  by="测试", screenpipe=None)
    env.project()
    third = pending()
    assert near(colors(image(env, kept).content)[0], LIME)
    monkeypatch.undo()
    finish(env)
    env.project()
    finish(env)
    _, key = mp4_of(env, seg["ext_id"])
    assert key == third and env.ctx.blobs.has(key) and not any(env.ctx.blobs.has(k) for k in (old, first, second))
    assert [near(c, w) for c, w in zip(colors(env.ctx.blobs.get_bytes(key)), (BLACK, BLACK, BLACK, LIME))] == [True] * 4
    assert near(colors(image(env, kept).content)[0], LIME) and zero_lag(env)
    assert env.scalar("SELECT count(*) FROM erase_files WHERE done_at IS NULL") == 0
    assert not list(Path(env.ctx.blobs.tmp_dir()).glob("erase-*"))       # 用不着的临时文件跟着删了


def test_nested_append_leaves_files_to_the_background(env, monkeypatch):
    """append_batch 包在调用方的事务里（入口、网关拿着收件的锁先查删没删再写）：提交以后的文件活不在里面做。
    外层回滚：文件库里一个都不多不少，封存的这一批的文件由后台活删掉；外层提交：留给后台活（finish_files）做。
    自己开的事务封存以后、提交以前出错（像进程中途死了）：封存的文件也由后台活删掉。"""
    env.w.upload([shot(env, "2026-12-08T13:00:00", "WeChat", "小王", "天王盖地虎"),
                  shot(env, "2026-12-08T13:10:00", "Claude", "Claude", "苹果派")])
    env.project()
    erase.execute(env.pool, env.ctx.blobs, Scope(utc("2026-12-08T13:00"), utc("2026-12-08T13:05"), app="WeChat"),
                  by="测试", screenpipe=None)
    seg = video(env, [("2026-12-08T13:00:00", "red"), ("2026-12-08T13:10:00", "lime")])   # 删了以后才到的 MP4
    sha = seg["blobs"][0]["sha256"]
    uploaded = f"blobs/{sha[:2]}/{sha[2:4]}/{sha}"
    raw = (json.dumps(seg, ensure_ascii=False) + "\n").encode()
    dev = env.scalar("SELECT device_id FROM devices WHERE name = '测试设备'")
    pending = "SELECT count(*) FROM erase_files WHERE done_at IS NULL"

    def append(conn) -> None:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (ingest.LEDGER_LOCK,))
        assert ingest.append_batch(conn, env.ctx.blobs, dev, ingest.sha256_hex(raw), raw, 1 << 26)["new"] == 1
        assert env.ctx.blobs.has(uploaded) and env.scalar(pending) == 0     # 外层还没提交：文件没动，别人看不到

    def marks(sha: str = "") -> list[Path]:
        return list(Path(env.ctx.blobs.tmp_dir()).glob(f"{ingest.PENDING}*{sha}*"))

    def clean() -> int:
        with env.pool.connection() as conn:
            return ingest.clean_pending(conn, env.ctx.blobs)

    with env.pool.connection() as conn:
        with conn.transaction():
            append(conn)
            raise psycopg.Rollback()
    assert env.ctx.blobs.has(uploaded) and env.scalar(pending) == 0
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'screen.video'") == 0
    (mark,) = marks(ingest.sha256_hex(raw))                                  # 封存了，没提交
    sealed = ingest._mark_key(mark.name)[1]
    assert sealed.startswith("inbox/") and env.ctx.blobs.has(sealed)
    assert clean() >= 1 and not env.ctx.blobs.has(sealed) and not mark.exists()
    with env.pool.connection() as conn, conn.transaction():
        append(conn)
    assert env.ctx.blobs.has(uploaded) and env.scalar(pending) == 2          # 新的要放进去、传上来的要删
    assert clean() == 0 and not mark.exists() and env.ctx.blobs.has(sealed)  # 提交了：标记删掉，文件留着
    finish(env)
    _, key = mp4_of(env, seg["ext_id"])
    assert not env.ctx.blobs.has(uploaded) and env.ctx.blobs.has(key) and env.scalar(pending) == 0
    assert [near(c, w) for c, w in zip(colors(env.ctx.blobs.get_bytes(key)), (BLACK, LIME))] == [True, True]

    # 自己开的事务：照常收的不留标记；封存以后、提交以前出错，封存的文件后台活删掉
    env.w.upload([note("n1", "照常", "2026-12-08T15:00:00")])
    assert not marks() or clean() == 0
    assert not marks()
    seal = ingest._seal

    def broken(*a):
        seal(*a)
        raise RuntimeError("进程死了")
    monkeypatch.setattr(ingest, "_seal", broken)
    with pytest.raises(Exception):
        env.w.upload([note("n2", "没提交", "2026-12-08T15:01:00")])
    monkeypatch.undo()
    (left,) = marks()
    sealed = ingest._mark_key(left.name)[1]
    assert env.ctx.blobs.has(sealed) and clean() == 1 and not env.ctx.blobs.has(sealed)
    assert env.scalar("SELECT count(*) FROM batches WHERE object_key = %s", sealed) == 0

    # 提交以后删标记时，后台活已经先删了：这一批照常回成功，提交后的文件活照做
    def early(*a):
        mark = seal(*a)
        os.unlink(mark)
        return mark
    monkeypatch.setattr(ingest, "_seal", early)
    assert env.w.upload([note("n3", "标记先没了", "2026-12-08T15:02:00")])["new"] == 1
    monkeypatch.undo()
    assert env.scalar("SELECT count(*) FROM records WHERE ext_id = 'n3'") == 1


def test_pending_marks_only_name_their_own_file(env):
    """后台活删没提交的封存文件：key 只从标记的名字算，不看内容。空的标记、名字不对的、内容指着别的文件的，
    都只删标记，文件库里别的文件一个不少。"""
    env.w.upload([note("n1", "备忘 苹果派", "2026-12-08T13:00:00")])
    env.w.put_blob(b"another file", "text/plain")
    sealed = env.scalar("SELECT object_key FROM batches ORDER BY received_at DESC LIMIT 1")
    tmp = Path(env.ctx.blobs.tmp_dir())
    nobody = "f" * 64
    made = {"batch-": "", "batch-" + nobody: sealed, "batch-2026-12-" + nobody: "",            # 写到一半、旧写法、少了后缀
            f"batch-2026-12-{nobody}.jsonl": sealed,                                             # 内容指着别的批次
            f"batch-2026-12-{nobody}.jsonl.bak": "", f"batch-2026-12-{nobody.upper()}.jsonl": "",
            "batch-..-..-" + nobody + ".jsonl": ""}
    for name, text in made.items():
        (tmp / name).write_text(text)
    before = [f for f in files(env) if not f[0].startswith(str(tmp))]
    with env.pool.connection() as conn:
        ingest.clean_pending(conn, env.ctx.blobs)
    assert [f for f in files(env) if not f[0].startswith(str(tmp))] == before and env.ctx.blobs.has(sealed)
    assert not list(tmp.glob("batch-*"))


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
    model = FakeModel(clock, loaded=QWEN)
    d = worker(env, model, clock)
    run(env, d)
    described = model.calls.count("describe")
    descriptions = env.r.get("/v1/segments", order="asc")["segments"]
    seq = {r["ext_id"]: r["seq"] for r in env.r.get("/v1/records", kind="screen.frame")["records"]}
    frames = [seq[r["ext_id"]] for r in [*old, recent]]
    jpeg_sha = old[2]["blobs"][0]["sha256"]

    p = next(p for p in REGISTRY if p.name == "erase_rules")
    settings = env.http.app.state.settings
    env.ctx.erase_rules = env.ctx.diary.parent / "删除规则.md"
    rules_clock = Clock("2026-12-08T12:00:00")
    job = RulesJob(env.pool, env.ctx, p, clock=rules_clock)

    # 预演不建规则文件；默认没有规则：后台活建一个只有写法说明的文件，什么都不删
    out = erase.text(erase.cli(SimpleNamespace(what="rules", execute=False), settings, env.pool))
    assert "没有规则，什么都不删" in out and not env.ctx.erase_rules.exists()
    assert job.step() == erase.TICK
    assert erase.load_rules(env.ctx.erase_rules) == [] and "## 只删图" in env.ctx.erase_rules.read_text()
    assert "ledger.erase" not in {r["kind"] for r in env.r.get("/v1/records", limit=1000)["records"]}
    state = lambda: next(x for x in env.r.status()["projections"] if x["name"] == "erase_rules")["state"]   # noqa: E731
    assert state()["next_at"] == "2026-12-09T12:00:00+00:00"

    # 写错了：记下错，这一次不删，一小时以后再看
    env.ctx.erase_rules.write_text("# 删除规则\n\n## 只删图\n\n- WeChat 三十天\n")
    rules_clock.set("2026-12-09T12:00:00")
    job.step()
    assert "第 5 行认不出" in state()["rules_error"] and state()["next_at"] == "2026-12-09T13:00:00+00:00"
    env.ctx.erase_rules.write_text("## 只删图\n- WeChat：过 30 天删图\n- WeChat：过 7 天删图\n")
    rules_clock.set("2026-12-09T12:30:00")
    job.step()
    assert "第 5 行认不出" in state()["rules_error"]          # 还没到一小时，不再看
    rules_clock.set("2026-12-09T13:00:00")
    job.step()
    assert "前面已经写过" in state()["rules_error"]

    # 微信的截图过 30 天删图：MP4 里那一格换成黑帧、自带的图删掉；字、描述都留着，同一段里 Claude 的帧还在
    env.ctx.erase_rules.write_text(RULE_FILE)
    with env.pool.connection() as conn:
        rep = erase.report(erase.plan(conn, Scope(rules=erase.load_rules(env.ctx.erase_rules), now=rules_clock()), env.ctx.blobs))
    assert (rep["mode"], rep["frames"], rep["images"], rep["videos"], rep["files"]["count"], rep["records"]) == (
        "images", 2, 1, {"reencoded": 1, "erased": 0, "broken": 0, "frames_blacked": 1}, 2, {})
    rules_clock.set("2026-12-09T14:00:00")
    job.step()
    assert state()["rules_error"] is None
    env.project()
    job.step()          # 换下来的旧 MP4：投影器跟过以后，下一分钟的后台活删掉
    assert zero_lag(env)
    (log,) = env.r.get("/v1/records", kind="ledger.erase")["records"]
    assert log["payload"]["mode"] == "images" and log["payload"]["by"] == erase.BY_RULES
    assert log["payload"]["scope"]["rules"] == [{"app": "WeChat", "days": 30}]
    assert image(env, frames[0]).status_code == 404 and image(env, frames[2]).status_code == 404
    assert near(colors(image(env, frames[1]).content)[0], LIME)
    assert near(colors(image(env, frames[3]).content)[0], YELLOW)          # 没过 30 天
    assert not env.ctx.blobs.has(f"blobs/{jpeg_sha[:2]}/{jpeg_sha[2:4]}/{jpeg_sha}")
    assert env.scalar("SELECT count(*) FROM erase_files WHERE done_at IS NULL") == 0
    for s in frames[:3]:
        r = env.r.get(f"/v1/records/{s}")
        assert r["payload"]["text"].startswith("旧的") and r["erased_by"] is None
        assert (r["image_erased_by"] is not None) == (s != frames[1])
    assert len(env.r.get("/v1/search", q="微信消息", mode="keyword")["results"]) == 2
    assert env.r.get("/v1/segments", order="asc")["segments"] == descriptions        # 描述不重写
    run(env, d)
    assert model.calls.count("describe") == described

    # 同一天再看：不跑；过一天没有新的到期：不记删除记录
    job.step()
    rules_clock.set("2026-12-10T14:30:00")
    job.step()
    assert len(env.r.get("/v1/records", kind="ledger.erase")["records"]) == 1
    # 一个多月以后，新的那帧也到期了
    rules_clock.set("2027-01-08T14:30:00")
    job.step()
    env.project()
    assert image(env, frames[3]).status_code == 404 and zero_lag(env)
    logs = env.r.get("/v1/records", kind="ledger.erase", order="asc")["records"]
    assert len(logs) == 2 and logs[1]["payload"]["records"] == {"screen.video": 1}    # 那一段只有这一帧：整段删


def test_an_image_that_comes_back_is_deleted_again(env):
    """照规则删过图的帧，改了字又带着图送来一次：图再删一次。以前那一版记着的还是那一次，总账的行只许写上一回。"""
    rules, runs = Scope(rules=[erase.Rule("WeChat", 30)], now=utc("2026-12-09T12:00")), []
    for text, color in (("旧的字", "blue"), ("改过的字", "red")):
        env.w.upload([shot(env, "2026-11-01T10:05:00", "WeChat", "小王", text, color)])
        env.project()
        runs.append(erase.execute(env.pool, env.ctx.blobs, rules, by="测试", screenpipe=None)["seq"])
    with env.pool.connection() as conn:
        rows = conn.execute("SELECT payload->>'text' AS text, image_erased_by FROM records WHERE kind = 'screen.frame' ORDER BY seq").fetchall()
    assert [(r["text"], r["image_erased_by"]) for r in rows] == [("旧的字", runs[0]), ("改过的字", runs[1])]
    assert env.scalar("SELECT count(*) FROM record_blobs") == 0 and env.scalar("SELECT count(*) FROM blobs") == 0


def test_a_segment_moved_twice_is_blackened_into_the_same_file(env):
    """段里有删掉的帧，这一段又搬来两遍（书签退回去、重建过）：换了黑帧的文件每次都一模一样，只有一版。"""
    old, kept = "2026-12-08T10:00:00", "2026-12-08T10:00:30"
    env.w.upload([shot(env, old, "WeChat", "小王", "删掉的"), shot(env, kept, "Claude", "Claude", "留着的")])
    env.project()
    erase.execute(env.pool, env.ctx.blobs, Scope(utc(old), utc("2026-12-08T10:00:10"), app="WeChat"), by="测试", screenpipe=None)
    got = [env.w.upload([video(env, [(old, "red"), (kept, "lime")])]) for _ in range(2)]
    assert [(r["new"], r["same"]) for r in got] == [(1, 0), (0, 1)]
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'screen.video'") == 1
    seq = seqs_by_ext(env, "screen.frame")[f"monitor_3-{ms(kept)}"]
    env.project()
    assert near(colors(image(env, seq).content)[0], LIME)


def test_a_segment_comes_back_at_every_step(env, monkeypatch):
    """换过黑帧的一段，原样又搬来一遍：新文件已经放进去了、还在 tmp/ 等着放、临时文件没了再编，都收得下、只有一版，画面都对，
    送来的原文件都删掉。"""
    old, kept = "2026-12-08T10:00:00", "2026-12-08T10:00:30"
    env.w.upload([shot(env, old, "WeChat", "小王", "删掉的"), shot(env, kept, "Claude", "Claude", "留着的")])
    seg = video(env, [(old, "red"), (kept, "lime")])
    original = blob_key(seg["blobs"][0]["sha256"])
    data = env.ctx.blobs.get_bytes(original)
    env.project()

    def again() -> dict:
        env.w.put_blob(data, "video/mp4")
        return env.w.upload([seg])

    def right() -> None:
        env.project()
        for p in Path(env.ctx.blobs.tmp_dir()).iterdir():       # 过了七个小时：没人认领的临时文件也清掉了
            os.utime(p, (time.time() - 7 * 3600,) * 2)
        with env.pool.connection() as conn:
            assert erase.finish_files(conn, env.ctx.blobs) == []
        _, key = mp4_of(env, seg["ext_id"])
        assert [near(c, w) for c, w in zip(colors(env.ctx.blobs.get_bytes(key)), (BLACK, LIME), strict=True)] == [True, True]
        assert not env.ctx.blobs.has(original) and env.scalar("SELECT count(*) FROM blobs WHERE mime = 'video/mp4'") == 1
        assert env.scalar("SELECT count(*) FROM records WHERE kind = 'screen.video'") == 1
        assert env.scalar("SELECT count(*) FROM erase_files WHERE done_at IS NULL") == 0 and not list(Path(env.ctx.blobs.tmp_dir()).glob("erase-*"))

    erase.execute(env.pool, env.ctx.blobs, Scope(utc(old), utc("2026-12-08T10:00:10"), app="WeChat"), by="测试", screenpipe=None)
    assert again()["new"] == 1
    right()
    assert again()["same"] == 1                    # 放进去以后又搬来
    right()
    with monkeypatch.context() as m:               # 收下了，还没来得及放进去
        m.setattr(erase, "finish_files", lambda *a, **kw: [])
        assert again()["same"] == 1
    assert again()["same"] == 1                    # 这时又搬来一遍
    right()
    with monkeypatch.context() as m:               # 还没放进去，临时文件、文件库里的都没了：再编一份，一模一样
        m.setattr(erase, "finish_files", lambda *a, **kw: [])
        assert again()["same"] == 1
    _, key = mp4_of(env, seg["ext_id"])
    Path(env.scalar("SELECT tmp FROM erase_files WHERE key = %s", key)).unlink()
    env.ctx.blobs.delete(key)
    right()
    assert mp4_of(env, seg["ext_id"])[1] == key


def test_turns_only_the_segments_that_held_erased_frames(env):
    """带 --turns 按 App 删：只认真用过被删帧所在片段的问答。紧挨在前面、60 秒内结束的别的片段（Chrome 之后接着 WeChat）
    不算，引用它的问答不删。正在跑的一轮（touches_erased，片段这时已经重切了）也一样：用 Chrome 那段的照写。"""
    env.w.upload([shot(env, "2026-12-08T10:00:00", "Google Chrome", "GitHub", "公开 西瓜"),
                  shot(env, "2026-12-08T10:00:20", "Google Chrome", "GitHub", "公开 西瓜 2"),
                  shot(env, "2026-12-08T10:00:50", "WeChat", "小王", "暗号 天王盖地虎")])
    env.project()
    seq = seqs_by_ext(env, "screen.frame")
    chrome, wechat = seq[f"monitor_3-{ms('2026-12-08T10:00:00')}"], seq[f"monitor_3-{ms('2026-12-08T10:00:50')}"]
    turn(env, "c1", 1, [{"kind": "screen.segment", "seq": chrome, "t": "2026-12-08T10:00:00+00:00"}])
    turn(env, "c2", 1, [{"kind": "screen.segment", "seq": wechat, "t": "2026-12-08T10:00:50+00:00"}])
    env.project()
    scope = Scope(utc("2026-12-08T10:00"), utc("2026-12-08T10:05"), app="WeChat", turns=True)
    with env.pool.connection() as conn:
        assert erase.report(erase.plan(conn, scope, env.ctx.blobs))["turns"]["referencing"] == 1
    with env.pool.connection() as conn:
        since = erase.ledger_top(conn)
    rep = erase.execute(env.pool, env.ctx.blobs, scope, by="测试", screenpipe=None)
    assert rep["turns"]["referencing"] == 1
    assert live(env, "kind = 'gateway.turn' AND ext_id = 'c1/1'") == 1 and live(env, "kind = 'gateway.turn' AND ext_id = 'c2/1'") == 0
    (log,) = env.r.get("/v1/records", kind="ledger.erase")["records"]
    assert env.scalar("SELECT segment_starts FROM erase_lists WHERE erase_seq = %s", log["seq"]) == [wechat] and "segment_starts" not in log["payload"]
    with env.pool.connection() as conn:
        assert not erase.touches_erased(conn, [{"kind": "screen.segment", "seq": chrome, "t": "2026-12-08T10:00:00+00:00"}],
                                        since)
        assert erase.touches_erased(conn, [{"kind": "screen.description", "seq": wechat, "t": "2026-12-08T10:00:50+00:00"}],
                                    since)


def test_a_long_range_fits_in_the_erase_record(env, monkeypatch):
    """删的范围里有几百个片段、几百条要换进检索的消息：删除记录的大小不跟着涨。一条记录最多 512 KB，这里按比例缩小。"""
    t = lambda i: (utc("2026-12-08T10:00") + timedelta(minutes=2 * i)).strftime("%Y-%m-%dT%H:%M:%S")      # noqa: E731
    env.w.upload([shot(env, t(i), "Claude", f"窗口{i}", f"编的字 {i}") for i in range(300)])
    env.project()
    assert env.scalar("SELECT count(*) FROM screen_segments") == 300
    monkeypatch.setattr(ingest, "MAX_PAYLOAD_BYTES", 1500)
    rep = erase.execute(env.pool, env.ctx.blobs, Scope(utc("2026-12-08T00:00"), utc("2026-12-10T00:00")), by="测试", screenpipe=fake_screenpipe([]))
    assert rep["segments"] == 300 and live(env, "kind = 'screen.frame'") == 0
    assert env.scalar("SELECT cardinality(segment_starts) FROM erase_lists") == 300


def test_recut_waits_for_the_segment_projector(env):
    """片段投影器正好在改同一个 10 分钟（还没提交）：删除等它提交了再重切，不撞主键、不回滚。"""
    import threading
    env.w.upload([shot(env, "2026-12-08T13:00:00", "Claude", "Claude", "公开 西瓜"),
                  shot(env, "2026-12-08T13:00:30", "Claude", "Claude", "暗号 天王盖地虎")])
    env.project()
    done = {}
    with psycopg.connect(DSN) as other:
        with other.transaction():                 # 像投影器的一轮：先锁自己那一行，再删了重插这 10 分钟的片段
            other.execute("SELECT 1 FROM projections WHERE name = 'screen_segments' FOR UPDATE")
            rows = other.execute("DELETE FROM screen_segments RETURNING source_id, ext_id, display, t_start, t_end, app,"
                                 " window_name, url, frame_seqs, text").fetchall()
            for r in rows:
                other.execute("INSERT INTO screen_segments (source_id, ext_id, display, t_start, t_end, app, window_name, url,"
                              " frame_seqs, text) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)", r)
            t = threading.Thread(target=lambda: done.setdefault("rep", erase.execute(
                env.pool, env.ctx.blobs, Scope(utc("2026-12-08T13:00:20"), utc("2026-12-08T13:00:40"), app="Claude"),
                by="测试", screenpipe=None)))
            t.start()
            t.join(1)
            assert t.is_alive()                   # 在等投影器
        t.join(10)
    assert done["rep"]["seq"] and live(env, "kind = 'screen.frame'") == 1
    (seg,) = env.r.get("/v1/segments", order="asc")["segments"]
    assert len(seg["frames"]) == 1
