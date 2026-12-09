"""Screenpipe 搬运器：Screenpipe 那头是一个按它的本机接口应答的假服务，local-helper 这头走真实接口和数据库。
MP4 段用 ffmpeg 现做，压法照 Screenpipe（软件编码那一档）。"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from collectors.screenpipe import SOURCE, sync
from local_helper.projections import request_replay
from local_helper.video import frame_jpeg

# 颜色 → RGB。每一帧涂一种颜色，从 MP4 取回来看颜色就知道取的是不是那一帧
COLORS = {"red": (255, 0, 0), "lime": (0, 255, 0), "blue": (0, 0, 255), "yellow": (255, 255, 0),
          "magenta": (255, 0, 255), "cyan": (0, 255, 255), "white": (255, 255, 255)}


def ffmpeg(args: list[str], data: bytes = b"") -> bytes:
    return subprocess.run(["ffmpeg", "-v", "error", *args], input=data, capture_output=True, check=True).stdout


def color_jpeg(color: str) -> bytes:
    """一张 64×48 的纯色 JPEG。"""
    return ffmpeg(["-f", "lavfi", "-i", f"color=c={color}:s=64x48", "-frames:v", "1", "-f", "mjpeg", "pipe:1"])


def rgb(image: bytes) -> tuple[int, ...]:
    """一张图的平均颜色。"""
    return tuple(ffmpeg(["-i", "pipe:0", "-vf", "scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"], image))


def looks(image: bytes, color: str) -> bool:
    return all(abs(a - b) <= 40 for a, b in zip(rgb(image), COLORS[color]))


def compact(jpegs: list[bytes], fps: float) -> bytes:
    """照 Screenpipe 0.4.58 的 snapshot_compaction.rs 把一串 JPEG 压成一个 MP4（它没有硬件编码时的那一档）。"""
    return ffmpeg(["-f", "image2pipe", "-vcodec", "mjpeg", "-r", str(fps), "-i", "-",
                   "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                   "-vcodec", "libx264", "-preset", "veryfast", "-crf", "18", "-bf", "0", "-threads", "1", "-g", "25",
                   "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-pix_fmt", "yuv420p",
                   "-f", "mp4", "pipe:1"], b"".join(jpegs))


class FakeScreenpipe:
    """按 Screenpipe 本机接口应答。/raw_sql 在一个内存 SQLite 上执行，表和列照 Screenpipe 0.4.58（只留用到的列）。
    /frames/{id}：截图还是 JPEG 时给 JPEG；已经压进 MP4 时，和真 Screenpipe 配 Homebrew 的 ffmpeg 一样取不出来（500）。"""

    def __init__(self):
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE video_chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, file_path TEXT NOT NULL,
              device_name TEXT NOT NULL DEFAULT '', sync_id TEXT, machine_id TEXT, synced_at DATETIME,
              fps REAL NOT NULL DEFAULT 0.5, cloud_blob_id TEXT DEFAULT NULL, evicted_at TIMESTAMP DEFAULT NULL);
            CREATE TABLE frames (id INTEGER PRIMARY KEY AUTOINCREMENT, video_chunk_id INTEGER DEFAULT NULL,
              offset_index INTEGER NOT NULL DEFAULT 0, timestamp TIMESTAMP NOT NULL, app_name TEXT, window_name TEXT,
              browser_url TEXT, device_name TEXT NOT NULL DEFAULT '', snapshot_path TEXT DEFAULT NULL,
              capture_trigger TEXT, text_source TEXT);
        """)
        self.text: dict[int, str | None] = {}
        self.files: dict[str, bytes] = {}       # 路径 → 文件（JPEG、MP4）

    def add(self, frame_id: int, ts: str, app: str, window: str | None, text: str | None, url: str | None = None,
            color: str | None = "red"):
        """color=None：Screenpipe 扣下了截图只存字，snapshot_path 为空。"""
        path = f"/Users/li/.screenpipe/data/data/2026-12-08/{frame_id}_m3.jpg" if color else None
        if path:
            self.files[path] = color_jpeg(color)
        self.db.execute("INSERT INTO frames (id, timestamp, app_name, window_name, browser_url, device_name,"
                        " text_source, capture_trigger, snapshot_path) VALUES (?, ?, ?, ?, ?, 'monitor_3', 'ocr',"
                        " 'visual_change', ?)", (frame_id, ts, app, window, url, path))
        self.text[frame_id] = text

    def new_chunk(self, mp4: bytes = b"", fps: float = 0.1) -> int:
        """登记一个 MP4 段（还没有帧指向它：正在压，或者压失败留下的）。"""
        n = self.db.execute("SELECT count(*) FROM video_chunks").fetchone()[0]
        path = f"/Users/li/.screenpipe/data/data/2026-12-08/compact_monitor_3_{1796767971533 + n}.mp4"
        self.files[path] = mp4
        return self.db.execute("INSERT INTO video_chunks (file_path, device_name, fps) VALUES (?, 'monitor_3', ?)",
                               (path, fps)).lastrowid

    def compact(self, frame_ids: list[int], fps: float = 0.1) -> int:
        """照 Screenpipe 压一段：JPEG 压成 MP4 → 登记这一段 → 帧指向它（第几帧）→ 删掉 JPEG。"""
        paths = [self.db.execute("SELECT snapshot_path FROM frames WHERE id = ?", (i,)).fetchone()[0] for i in frame_ids]
        chunk = self.new_chunk(compact([self.files[p] for p in paths], fps), fps)
        for pos, (i, p) in enumerate(zip(frame_ids, paths)):
            self.db.execute("UPDATE frames SET video_chunk_id = ?, offset_index = ?, snapshot_path = NULL WHERE id = ?",
                            (chunk, pos, i))
            del self.files[p]
        return chunk

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer sp-token"
        path = request.url.path
        if path == "/raw_sql":
            sql = json.loads(request.content)["query"]
            assert " LIMIT " in sql                                   # 真 Screenpipe 不收没有 LIMIT 的查询
            return httpx.Response(200, json=[dict(r) for r in self.db.execute(sql)])
        if m := re.fullmatch(r"/frames/preview-media/(\d+)", path):
            (fp,) = self.db.execute("SELECT file_path FROM video_chunks WHERE id = ?", (int(m.group(1)),)).fetchone()
            return httpx.Response(200, content=self.files[fp], headers={"Content-Type": "video/mp4"})
        m = re.fullmatch(r"/frames/(\d+)(/context)?", path)
        frame_id = int(m.group(1))
        if m.group(2):
            return httpx.Response(200, json={"frame_id": frame_id, "text": self.text[frame_id], "nodes": [],
                                             "urls": [], "text_source": "ocr"})
        snap, chunk = self.db.execute("SELECT snapshot_path, video_chunk_id FROM frames WHERE id = ?",
                                      (frame_id,)).fetchone()
        if snap:
            return httpx.Response(200, content=self.files[snap], headers={"Content-Type": "image/jpeg"})
        if chunk:
            return httpx.Response(500, json={"error": "ffmpeg: Unrecognized option 'vsync'"})
        return httpx.Response(404, json={"error": "Frame has no available media location",
                                         "error_type": "frame_media_unavailable", "frame_id": frame_id})

    def client(self) -> httpx.Client:
        return httpx.Client(base_url="http://127.0.0.1:3030", headers={"Authorization": "Bearer sp-token"},
                            transport=httpx.MockTransport(self.handle))


def saved_cursor(env) -> dict:
    return env.w.exchange([SOURCE])["sources"][SOURCE]["cursor"]


def frame_seqs(env) -> dict[int, int]:
    """Screenpipe 帧编号 → 总账里的 seq。"""
    recs = env.r.get("/v1/records", kind="screen.frame", limit=1000)["records"]
    return {r["payload"]["screenpipe_frame_id"]: r["seq"] for r in recs}


def image(env, seq: int) -> httpx.Response:
    return env.http.get(f"/v1/frames/{seq}/image", headers=env.r.headers)


def test_frames_become_searchable_records(env):
    sp = FakeScreenpipe()
    sp.add(1, "2026-12-08T20:27:10.469653+00:00", "WeChat", "小王", "圣诞节回国吗 航班 CA938 已出票")
    sp.add(2, "2026-12-08T20:27:13.633046+00:00", "Google Chrome", "GitHub", "screenpipe README",
           url="https://github.com/screenpipe/screenpipe")
    sp.add(3, "2026-12-08T20:27:43.981260+00:00", "Finder", None, None)      # 没识别出字的帧也照搬
    sp.add(4, "2026-12-08T20:27:47.101000+00:00", "Claude", "Claude", "没有截图的帧", color=None)
    assert sync(sp.client(), env.w, {}) == {"frame_id": 4, "video_chunk_id": 0}
    assert saved_cursor(env) == {"frame_id": 4, "video_chunk_id": 0}

    env.project()
    out = env.r.get("/v1/search", q="CA938", kind="screen.segment", mode="keyword")
    assert [h["ext_id"] for h in out["results"]] == ["monitor_3-1796761630469"]
    assert out["freshness"][SOURCE]["last_event"] is not None

    # 帧不带图，宽高从 JPEG 文件头读
    rec = env.r.get(f"/v1/records/{out['results'][0]['seq']}")
    assert rec["payload"] == {"app": "WeChat", "window": "小王", "url": None, "text": "圣诞节回国吗 航班 CA938 已出票",
                              "text_source": "ocr", "display": "monitor_3", "trigger": "visual_change",
                              "screenpipe_frame_id": 1, "width": 64, "height": 48}
    assert rec["blobs"] == [] and rec["video"] is None
    assert env.scalar("SELECT count(*) FROM blobs") == 0
    # 带着这台 Mac 当时的时区（每小时、每天的总结按它切本地的小时和天）
    here = datetime.fromtimestamp(1796761630.469, timezone.utc).astimezone().utcoffset()
    assert rec["tz_offset_min"] == here // timedelta(minutes=1)

    # Screenpipe 扣下了截图的帧：只记字
    out = env.r.get("/v1/search", q="没有截图的帧", kind="screen.segment", mode="keyword")
    rec = env.r.get(f"/v1/records/{out['results'][0]['seq']}")
    assert (rec["payload"]["width"], rec["payload"]["height"], rec["blobs"]) == (None, None, [])


def test_resumes_from_server_cursor(env):
    sp = FakeScreenpipe()
    for i in range(1, 24):                                                # 超过一批（20 帧）
        sp.add(i, f"2026-12-08T20:{i:02d}:00+00:00", "Code", "screenpipe.py", f"第 {i} 帧")
    assert sync(sp.client(), env.w, {})["frame_id"] == 23
    assert saved_cursor(env) == {"frame_id": 23, "video_chunk_id": 0}

    # 搬运器重启后从服务器取回书签，只搬新来的
    sp.add(24, "2026-12-08T20:24:30+00:00", "Code", "screenpipe.py", "第 24 帧")
    assert sync(sp.client(), env.w, saved_cursor(env))["frame_id"] == 24
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'screen.frame'") == 24

    # 书签丢了从头再搬一遍：内容相同的帧不会重复入库
    assert sync(sp.client(), env.w, {})["frame_id"] == 24
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'screen.frame'") == 24


def test_videos_carry_the_images(env):
    sp = FakeScreenpipe()
    for i, color in enumerate(["red", "lime", "blue", "yellow", "magenta"], start=1):
        sp.add(i, f"2026-12-08T21:00:{i * 10:02d}.250000+00:00", "Claude", "Claude", f"第 {i} 帧", color=color)
    sp.add(6, "2026-12-08T21:01:10+00:00", "Claude", "Claude", "扣下了截图", color=None)
    assert sync(sp.client(), env.w, {}) == {"frame_id": 6, "video_chunk_id": 0}

    # 改版前的帧：记录自己带着 JPEG，读图原样给它
    old = color_jpeg("white")
    sha = env.w.put_blob(old, "image/jpeg")
    env.w.upload([{"source": SOURCE, "kind": "screen.frame", "ext_id": "monitor_3-1796760000000",
                   "t_event_ms": 1796760000000, "payload": {"app": "Finder", "text": "改版前", "display": "monitor_3",
                                                            "screenpipe_frame_id": 0, "width": 64, "height": 48},
                   "blobs": [{"sha256": sha, "role": "original", "mime": "image/jpeg", "name": "old.jpg"}]}])

    # Screenpipe 把 1–4 压成第 1 段；第 2 段刚登记、还没有帧指向它（正在压）：不搬
    first = sp.compact([1, 2, 3, 4])
    sp.new_chunk()
    assert sync(sp.client(), env.w, saved_cursor(env)) == {"frame_id": 6, "video_chunk_id": first}
    env.project()

    video = env.r.get("/v1/records", kind="screen.video")["records"]
    assert len(video) == 1
    v = env.r.get(f"/v1/records/{video[0]['seq']}")
    chunk = dict(sp.db.execute("SELECT * FROM video_chunks WHERE id = ?", (first,)).fetchone())
    assert v["ext_id"] == chunk["file_path"].rsplit("/", 1)[1].removesuffix(".mp4")
    assert v["payload"]["video_chunk"] == chunk                        # Screenpipe 给这一段的全部字段
    assert [(f["screenpipe_frame_id"], f["offset_index"]) for f in v["payload"]["frames"]] == \
        [(1, 0), (2, 1), (3, 2), (4, 3)]
    assert v["payload"]["frames"][0]["ext_id"] == "monitor_3-1796763610250"
    assert (v["t_event"][11:19], v["t_event_end"][11:19]) == ("21:00:10", "21:00:40")
    mp4 = env.http.get(f"/v1/blobs/sha256:{v['blobs'][0]['sha256']}", headers=env.r.headers)
    assert mp4.content == sp.files[chunk["file_path"]] and v["blobs"][0]["mime"] == "video/mp4"

    # 读图：新帧从 MP4 里取，每一帧都是它自己那一帧（看颜色），不错位
    seq = frame_seqs(env)
    for i, color in enumerate(["red", "lime", "blue", "yellow"], start=1):
        got = image(env, seq[i])
        assert got.status_code == 200 and got.headers["content-type"] == "image/jpeg"
        assert looks(got.content, color), (i, rgb(got.content))
    assert env.r.get(f"/v1/records/{seq[3]}")["video"] == {
        "seq": v["seq"], "ext_id": v["ext_id"], "offset_index": 2, "sha256": v["blobs"][0]["sha256"]}
    got = image(env, seq[0])
    assert got.content == old and got.headers["content-type"] == "image/jpeg"
    assert image(env, seq[5]).status_code == 404                       # 还没压进 MP4
    assert image(env, seq[6]).status_code == 404                       # 截图被扣下了
    assert image(env, v["seq"]).status_code == 404                     # 不是屏幕帧
    with pytest.raises(ValueError):
        frame_jpeg(mp4.content, 4)

    # 第 7 帧在搬运器看到它之前就压进了 MP4（搬运器停过 10 分钟以上）：不向 Screenpipe 要图（它取不出来），宽高读 MP4 的。
    # 第 2 段一直没有帧指向它（压失败留下的），第 3 段写完了：跳过第 2 段
    sp.add(7, "2026-12-08T21:01:20+00:00", "Claude", "Claude", "第 7 帧", color="cyan")
    third = sp.compact([5, 7], fps=0.25)
    assert sync(sp.client(), env.w, saved_cursor(env)) == {"frame_id": 7, "video_chunk_id": third}
    env.project()
    seq = frame_seqs(env)
    assert [env.r.get(f"/v1/records/{seq[7]}")["payload"][k] for k in ("width", "height")] == [64, 48]
    assert looks(image(env, seq[5]).content, "magenta") and looks(image(env, seq[7]).content, "cyan")
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'screen.video'") == 2

    # 从头再搬一遍：什么都不多；MP4 段不进全文和向量
    n = env.scalar("SELECT count(*) FROM records")
    sync(sp.client(), env.w, {})
    assert env.scalar("SELECT count(*) FROM records") == n
    assert env.scalar("SELECT count(*) FROM search_docs WHERE kind = 'screen.video'") == 0
    assert env.scalar("SELECT count(*) FROM chunks WHERE kind = 'screen.video'") == 0

    # “帧 → MP4 段”是投影：清空重放，一模一样
    rows = "SELECT string_agg(frame_ext_id || ':' || video_seq || ':' || offset_index, '|' ORDER BY frame_ext_id) FROM screen_frame_video"
    before = env.scalar(rows)
    with env.pool.connection() as conn:
        request_replay(conn, "screen_video")
    env.project()
    assert env.scalar(rows) == before and before.count("|") == 5
    assert all(p["lag"] == 0 and p["errors"] == 0 for p in env.r.status()["projections"])
