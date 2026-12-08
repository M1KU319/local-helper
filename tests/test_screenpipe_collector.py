"""Screenpipe 搬运器：Screenpipe 那头是一个按它的本机接口应答的假服务，local-helper 这头走真实接口和数据库。"""

from __future__ import annotations

import json
import re

import httpx

from collectors.screenpipe import SOURCE, sync


def fake_jpeg(frame_id: int) -> bytes:
    """JPEG 文件头：SOI、APP0、SOF0（2560×1440），后面带帧编号，让每张图不一样。"""
    return (b"\xff\xd8" + b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
            + b"\xff\xc0\x00\x11\x08\x05\xa0\x0a\x00\x03" + bytes(9) + str(frame_id).encode())


class FakeScreenpipe:
    """按 Screenpipe 本机接口（/raw_sql、/frames/{id}/context、/frames/{id}）应答。"""

    def __init__(self):
        self.frames: dict[int, tuple[dict, str | None, bytes | None]] = {}

    def add(self, frame_id: int, ts: str, app: str, window: str | None, text: str | None, url: str | None = None,
            shot: bool = True):
        """shot=False：Screenpipe 扣下了截图只存字，snapshot_path 为空，取图返回 404。"""
        row = {"id": frame_id, "timestamp": ts, "app_name": app, "window_name": window, "browser_url": url,
               "device_name": "monitor_3", "text_source": "ocr", "capture_trigger": "visual_change",
               "snapshot_path": f"/Users/li/.screenpipe/data/data/2026-12-08/{frame_id}_m3.jpg" if shot else None,
               "video_chunk_id": None}
        self.frames[frame_id] = (row, text, fake_jpeg(frame_id) if shot else None)

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer sp-token"
        if request.url.path == "/raw_sql":
            sql = json.loads(request.content)["query"]
            after = int(re.search(r"id > (\d+)", sql).group(1))
            limit = int(re.search(r"LIMIT (\d+)", sql).group(1))
            rows = [row for i, (row, _t, _j) in sorted(self.frames.items()) if i > after][:limit]
            return httpx.Response(200, json=rows)
        m = re.fullmatch(r"/frames/(\d+)(/context)?", request.url.path)
        row, text, jpeg = self.frames[int(m.group(1))]
        if m.group(2):
            return httpx.Response(200, json={"frame_id": row["id"], "text": text, "nodes": [], "urls": [],
                                             "text_source": "ocr"})
        if jpeg is None:
            return httpx.Response(404, json={"error": "Frame has no available media location",
                                             "error_type": "frame_media_unavailable", "frame_id": row["id"]})
        return httpx.Response(200, content=jpeg, headers={"Content-Type": "image/jpeg"})

    def client(self) -> httpx.Client:
        return httpx.Client(base_url="http://127.0.0.1:3030", headers={"Authorization": "Bearer sp-token"},
                            transport=httpx.MockTransport(self.handle))


def saved_cursor(env) -> dict:
    return env.w.exchange([SOURCE])["sources"][SOURCE]["cursor"]


def test_frames_become_searchable_records(env):
    sp = FakeScreenpipe()
    sp.add(1, "2026-12-08T20:27:10.469653+00:00", "WeChat", "小王", "圣诞节回国吗 航班 CA938 已出票")
    sp.add(2, "2026-12-08T20:27:13.633046+00:00", "Google Chrome", "GitHub", "screenpipe README",
           url="https://github.com/screenpipe/screenpipe")
    sp.add(3, "2026-12-08T20:27:43.981260+00:00", "Finder", None, None)      # 没识别出字的帧也照搬
    sp.add(4, "2026-12-08T20:27:47.101000+00:00", "Claude", "Claude", "没有截图的帧", shot=False)
    assert sync(sp.client(), env.w, 0) == 4
    assert saved_cursor(env) == {"frame_id": 4}

    env.project()
    out = env.r.get("/v1/search", q="CA938", kind="screen.segment", mode="keyword")
    assert [h["ext_id"] for h in out["results"]] == ["monitor_3-1796761630469"]
    assert out["freshness"][SOURCE]["last_event"] is not None

    rec = env.r.get(f"/v1/records/{out['results'][0]['seq']}")
    assert rec["payload"] == {"app": "WeChat", "window": "小王", "url": None, "text": "圣诞节回国吗 航班 CA938 已出票",
                              "text_source": "ocr", "display": "monitor_3", "trigger": "visual_change",
                              "screenpipe_frame_id": 1, "width": 2560, "height": 1440}
    blob = rec["blobs"][0]
    assert (blob["role"], blob["mime"], blob["name"]) == ("original", "image/jpeg", "monitor_3-1796761630469.jpg")
    got = env.http.get(f"/v1/blobs/sha256:{blob['sha256']}", headers=env.r.headers)
    assert got.content == sp.frames[1][2]                               # 截图原样进了文件库

    # Screenpipe 扣下了截图的帧：只记字，没有文件
    out = env.r.get("/v1/search", q="没有截图的帧", kind="screen.segment", mode="keyword")
    rec = env.r.get(f"/v1/records/{out['results'][0]['seq']}")
    assert (rec["payload"]["width"], rec["payload"]["height"], rec["blobs"]) == (None, None, [])


def test_resumes_from_server_cursor(env):
    sp = FakeScreenpipe()
    for i in range(1, 24):                                                # 超过一批（20 帧）
        sp.add(i, f"2026-12-08T20:{i:02d}:00+00:00", "Code", "screenpipe.py", f"第 {i} 帧")
    assert sync(sp.client(), env.w, 0) == 23
    assert saved_cursor(env) == {"frame_id": 23}

    # 搬运器重启后从服务器取回书签，只搬新来的
    sp.add(24, "2026-12-08T20:24:30+00:00", "Code", "screenpipe.py", "第 24 帧")
    assert sync(sp.client(), env.w, saved_cursor(env)["frame_id"]) == 24
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'screen.frame'") == 24

    # 书签丢了从头再搬一遍：内容相同的帧不会重复入库
    assert sync(sp.client(), env.w, 0) == 24
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'screen.frame'") == 24
