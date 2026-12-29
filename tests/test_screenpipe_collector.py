"""Screenpipe 搬运器：Screenpipe 那头是一个按它的本机接口应答的假服务，local-helper 这头走真实接口和数据库。
MP4 段用 ffmpeg 现做，压法照 Screenpipe（软件编码那一档）。"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
import threading
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
import testdb
import zstandard

from collectors import drain, screenpipe
from collectors.screenpipe import CURSOR, SOURCE, check, print_check, sync
from local_helper import authorization, ingest
from local_helper.blobstore import blob_key
from local_helper.client import Client, UploadError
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


def sha(*parts) -> bytes:
    return hashlib.sha256("|".join(map(str, parts)).encode()).digest()


class FakeScreenpipe:
    """按 Screenpipe 本机接口应答。/raw_sql 在一个内存 SQLite 上执行，表和列照 Screenpipe 0.4.58（只留用到的列）。
    /frames/{id}：截图还是 JPEG 时给 JPEG；已经压进 MP4 时，和真 Screenpipe 配 Homebrew 的 ffmpeg 一样取不出来（500）。"""

    def __init__(self, born: str = "2026-12-08T20:26:24+00:00"):
        self.born = born                        # 这个库是哪天建的
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE video_chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, file_path TEXT NOT NULL,
              device_name TEXT NOT NULL DEFAULT '', sync_id TEXT, machine_id TEXT, synced_at DATETIME,
              fps REAL NOT NULL DEFAULT 0.5, cloud_blob_id TEXT DEFAULT NULL, evicted_at TIMESTAMP DEFAULT NULL);
            CREATE TABLE frames (id INTEGER PRIMARY KEY AUTOINCREMENT, video_chunk_id INTEGER DEFAULT NULL,
              offset_index INTEGER NOT NULL DEFAULT 0, timestamp TIMESTAMP NOT NULL, app_name TEXT, window_name TEXT,
              focused BOOLEAN DEFAULT NULL, browser_url TEXT, device_name TEXT NOT NULL DEFAULT '',
              snapshot_path TEXT DEFAULT NULL, capture_trigger TEXT, text_source TEXT, elements_ref_frame_id INTEGER,
              document_path TEXT, semantic_run_id INTEGER);
            CREATE TABLE elements (id INTEGER PRIMARY KEY AUTOINCREMENT, frame_id INTEGER NOT NULL, source TEXT NOT NULL,
              role TEXT NOT NULL, text TEXT, parent_id INTEGER, depth INTEGER NOT NULL DEFAULT 0, left_bound REAL,
              top_bound REAL, width_bound REAL, height_bound REAL, confidence REAL, sort_order INTEGER NOT NULL DEFAULT 0,
              properties TEXT, on_screen INTEGER, redacted_at INTEGER);
            CREATE TABLE ui_events (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp DATETIME NOT NULL, session_id TEXT,
              relative_ms INTEGER NOT NULL DEFAULT 0, event_type TEXT NOT NULL, x INTEGER, y INTEGER, button INTEGER,
              click_count INTEGER, text_content TEXT, app_name TEXT, window_title TEXT, browser_url TEXT,
              element_role TEXT, element_name TEXT, element_value TEXT, frame_id INTEGER);
            CREATE TABLE semantic_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, input_fingerprint BLOB UNIQUE,
              parser_id TEXT NOT NULL, parser_version TEXT NOT NULL, schema_version INTEGER NOT NULL,
              app_platform TEXT NOT NULL, app_id TEXT, app_executable TEXT, app_version TEXT, input_content_hash BLOB,
              status TEXT NOT NULL, item_count INTEGER NOT NULL, text_bytes INTEGER NOT NULL,
              parse_duration_us INTEGER NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE semantic_items (id INTEGER PRIMARY KEY AUTOINCREMENT, entity_fingerprint BLOB NOT NULL,
              version_fingerprint BLOB NOT NULL UNIQUE, kind TEXT NOT NULL, item_key TEXT NOT NULL,
              identity_quality TEXT NOT NULL, title TEXT, body TEXT, actor TEXT, occurred_at TEXT,
              timestamp_precision TEXT, status TEXT, metadata_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL);
            CREATE TABLE semantic_run_items (run_id INTEGER NOT NULL, local_id TEXT NOT NULL, item_id INTEGER NOT NULL,
              parent_local_id TEXT, sort_order INTEGER NOT NULL, source_node_ids BLOB, PRIMARY KEY (run_id, local_id));
            CREATE TABLE semantic_actors (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, created_at TEXT,
              updated_at TEXT);
            CREATE TABLE semantic_actor_aliases (id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id INTEGER NOT NULL,
              source_key TEXT NOT NULL, source_label TEXT, normalized_label TEXT NOT NULL, observed_label TEXT NOT NULL);
            CREATE TABLE semantic_item_actors (item_id INTEGER PRIMARY KEY, actor_id INTEGER NOT NULL,
              observed_alias_id INTEGER, assignment_source TEXT, updated_at TEXT);
            CREATE TABLE display_layout (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, reason TEXT NOT NULL,
              layout_json TEXT NOT NULL);
            CREATE TABLE memories (id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT);
            CREATE TABLE _sqlx_migrations (version INTEGER PRIMARY KEY, installed_on TIMESTAMP);
            CREATE TABLE frame_payloads (frame_id INTEGER PRIMARY KEY);
        """)
        self.db.executemany("INSERT INTO _sqlx_migrations VALUES (?, ?)", [(2, "2026-12-31T00:00:00+00:00"), (1, born)])
        self.text: dict[int, str | None] = {}
        self.files: dict[str, bytes] = {}       # 路径 → 文件（JPEG、MP4）
        self.asked: list[str] = []              # 要过的路径
        self.broken: set[str] = set()           # 这几个路径一直回 500
        self.fail: list = []                    # 接下来几次请求依次出的错：异常，或者状态码
        self.before: dict = {}                  # 第一次要这个路径之前先做的事
        self.cut: tuple = ()                    # 查询里有这几个字的，只给一半的行（被截断了）
        self.refuse = False                     # 令牌不对

    def add(self, frame_id: int, ts: str, app: str, window: str | None, text: str | None, url: str | None = None,
            color: str | None = "red", ref: int | None = None, document: str | None = None):
        """color=None：Screenpipe 扣下了截图只存字，snapshot_path 为空。ref：界面没变，元素用第 ref 帧的。"""
        path = f"/Users/li/.screenpipe/data/data/2026-12-08/{frame_id}_m3.jpg" if color else None
        if path:
            self.files[path] = color_jpeg(color)
        self.db.execute("INSERT INTO frames (id, timestamp, app_name, window_name, focused, browser_url, device_name,"
                        " text_source, capture_trigger, snapshot_path, elements_ref_frame_id, document_path)"
                        " VALUES (?, ?, ?, ?, 1, ?, 'monitor_3', 'ocr', 'visual_change', ?, ?, ?)",
                        (frame_id, ts, app, window, url, path, ref, document))
        self.text[frame_id] = text

    def add_elements(self, frame_id: int, texts: list[tuple[str, str, str]]) -> list[dict]:
        """一帧的界面元素（来源、角色、字），第一个是其余的上一级。返回这些行，和 Screenpipe 给的一样。"""
        parent = None
        for i, (source, role, text) in enumerate(texts):
            rid = self.db.execute(
                "INSERT INTO elements (frame_id, source, role, text, parent_id, depth, left_bound, top_bound, width_bound,"
                " height_bound, confidence, sort_order, properties) VALUES (?, ?, ?, ?, ?, ?, 0.1, 0.2, 0.3, 0.04, 0.9, ?, ?)",
                (frame_id, source, role, text, parent, 0 if parent is None else 1, i,
                 json.dumps({"is_enabled": True}) if source == "accessibility" else None)).lastrowid
            parent = parent or rid
        return [dict(r) for r in self.db.execute("SELECT * FROM elements WHERE frame_id = ? ORDER BY id", (frame_id,))]

    def add_event(self, ts: str, event_type: str, **cols) -> int:
        cols = {"timestamp": ts, "event_type": event_type, "session_id": "s-1", "app_name": "Claude", **cols}
        return self.db.execute(f"INSERT INTO ui_events ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                               list(cols.values())).lastrowid

    def parse(self, frame_id: int, ts: str, conversation: str, messages: list[tuple[str, str]],
              document: str | None = None) -> int:
        """照 Screenpipe 解析一次 Claude 的窗口：一次解析（semantic_runs）、它的条目（semantic_items，
        对话标题按内容复用，消息每次解析各一行）、条目在解析里的位置、说话人，再把这一帧指向这次解析。"""
        fp = sha("run", frame_id, conversation, messages, document)
        run = self.db.execute(
            "INSERT INTO semantic_runs (input_fingerprint, parser_id, parser_version, schema_version, app_platform, app_id,"
            " app_version, input_content_hash, status, item_count, text_bytes, parse_duration_us, created_at)"
            " VALUES (?, 'app.claude.message_dom', '4', 1, 'macos', 'com.anthropic.claudefordesktop', '18.1', ?,"
            " 'handled', ?, 100, 5000, ?)", (fp, fp[:8], 1 + len(messages) + bool(document), ts)).lastrowid
        conv_key = f"claude:conversation:{conversation}"
        items = [("conversation", "conversation", conv_key, "derived", sha("e", conv_key), conversation, None, None, None)]
        for i, (actor, body) in enumerate(messages):
            entity = sha("e", f"claude:message:{i}", fp)
            items.append((f"message-{i}", "message", f"claude:message:{i}", "ephemeral", entity, None, body, actor,
                          "conversation"))
        if document:
            items.append(("document", "document", "claude:document:prompt", "derived", sha("e", "doc"), "Prompt",
                          document, None, None))
        for order, (local, kind, key, quality, entity, title, body, actor, parent) in enumerate(items):
            version = sha("v", entity, title, body, actor)
            self.db.execute("INSERT OR IGNORE INTO semantic_items (entity_fingerprint, version_fingerprint, kind, item_key,"
                            " identity_quality, title, body, actor, metadata_json, created_at)"
                            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (entity, version, kind, key, quality, title, body, actor,
                             json.dumps({"app": "Claude"}) if kind == "conversation" else "{}", ts))
            (item,) = self.db.execute("SELECT id FROM semantic_items WHERE version_fingerprint = ?", (version,)).fetchone()
            # 和真 Screenpipe 一样：对话标题复用旧行时，INSERT OR IGNORE 照样用掉一个编号，条目编号中间有空号
            self.db.execute("INSERT INTO semantic_run_items VALUES (?, ?, ?, ?, ?, ?)",
                            (run, local, item, parent, order, (order + 7).to_bytes(4, "little")))
            if actor:
                alias = self.db.execute("SELECT id, actor_id FROM semantic_actor_aliases WHERE source_key = ?"
                                        " AND observed_label = ?", (conv_key, actor)).fetchone()
                if not alias:
                    a = self.db.execute("INSERT INTO semantic_actors (name, created_at) VALUES (?, ?)", (actor, ts)).lastrowid
                    alias = (self.db.execute("INSERT INTO semantic_actor_aliases (actor_id, source_key, normalized_label,"
                                             " observed_label) VALUES (?, ?, ?, ?)", (a, conv_key, actor.lower(), actor)
                                             ).lastrowid, a)
                self.db.execute("INSERT OR IGNORE INTO semantic_item_actors (item_id, actor_id, observed_alias_id,"
                                " assignment_source) VALUES (?, ?, ?, 'heuristic')", (item, alias[1], alias[0]))
        self.db.execute("UPDATE frames SET semantic_run_id = ? WHERE id = ?", (run, frame_id))
        return run

    def add_layout(self, ts: str, reason: str, layout: list[dict]) -> None:
        self.db.execute("INSERT INTO display_layout (timestamp, reason, layout_json) VALUES (?, ?, ?)",
                        (ts, reason, json.dumps(layout)))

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
        self.asked.append(path)
        if self.fail:
            if isinstance(e := self.fail.pop(0), Exception):
                raise e
            return httpx.Response(e)
        if self.refuse:
            return httpx.Response(401, json={"error": "unauthorized"})
        if path in self.broken:
            return httpx.Response(500, json={"error": "编的：坏了"})
        self.before.pop(path, lambda: None)()
        if path == "/raw_sql":
            sql = json.loads(request.content)["query"]
            assert " LIMIT " in sql                                   # 真 Screenpipe 不收没有 LIMIT 的查询
            try:
                rows = [dict(r) for r in self.db.execute(sql)]
            except sqlite3.Error as e:
                return httpx.Response(400, json={"error": str(e)})
            cut = "ri.local_id" in sql and "ri.item_id IN" not in sql and any(c in sql for c in self.cut)
            return httpx.Response(200, json=rows[:len(rows) // 2] if cut else rows)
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
        if snap in self.files:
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


def at(cursor: dict, **want) -> bool:
    """书签里这几项是这些值，其余各项是 0；记着是哪个库；没有没搬成的。"""
    return bool(cursor.get("library")) and cursor == {k: want.get(k, 0) for k in CURSOR} | {"library": cursor["library"]}


def bare(cursor: dict) -> dict:
    """书签去掉没搬成的、丢了的。"""
    return {k: v for k, v in cursor.items() if k not in ("late", "lost")}


@pytest.fixture()
def no_jpeg_copies(monkeypatch):
    """这些测试的帧都是 12-08 截的、早过了 70 分钟：不让搬运器给还没压的帧补发 JPEG，看 MP4 那条路。"""
    monkeypatch.setattr(screenpipe, "JPEG_AFTER", timedelta(days=36500))


def frame_seqs(env) -> dict[int, int]:
    """Screenpipe 帧编号 → 总账里的 seq。"""
    recs = env.r.get("/v1/records", kind="screen.frame", limit=1000)["records"]
    return {r["payload"]["screenpipe_frame_id"]: r["seq"] for r in recs}


def image(env, seq: int) -> httpx.Response:
    return env.http.get(f"/v1/frames/{seq}/image", headers=env.r.headers)


def test_frames_become_searchable_records(env, no_jpeg_copies):
    sp = FakeScreenpipe()
    sp.add(1, "2026-12-08T20:27:10.469653+00:00", "WeChat", "小王", "圣诞节回国吗 航班 CA938 已出票")
    sp.add(2, "2026-12-08T20:27:13.633046+00:00", "Google Chrome", "GitHub", "screenpipe README",
           url="https://github.com/screenpipe/screenpipe")
    sp.add(3, "2026-12-08T20:27:43.981260+00:00", "Finder", None, None)      # 没识别出字的帧也照搬
    sp.add(4, "2026-12-08T20:27:47.101000+00:00", "Claude", "Claude", "没有截图的帧", color=None)
    assert at(sync(sp.client(), env.w, {}), frame_id=4, elements_frame_id=4)
    assert at(saved_cursor(env), frame_id=4, elements_frame_id=4)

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


def test_resumes_from_server_cursor(env, no_jpeg_copies):
    sp = FakeScreenpipe()
    for i in range(1, 24):                                                # 超过一批（20 帧）
        sp.add(i, f"2026-12-08T20:{i:02d}:00+00:00", "Code", "screenpipe.py", f"第 {i} 帧")
    assert sync(sp.client(), env.w, {})["frame_id"] == 23
    assert at(saved_cursor(env), frame_id=23, elements_frame_id=23)

    # 搬运器重启后从服务器取回书签，只搬新来的
    sp.add(24, "2026-12-08T20:24:30+00:00", "Code", "screenpipe.py", "第 24 帧")
    assert sync(sp.client(), env.w, saved_cursor(env))["frame_id"] == 24
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'screen.frame'") == 24

    # 书签丢了从头再搬一遍：内容相同的帧不会重复入库
    assert sync(sp.client(), env.w, {})["frame_id"] == 24
    assert env.scalar("SELECT count(*) FROM records WHERE kind = 'screen.frame'") == 24


def test_videos_carry_the_images(env, no_jpeg_copies):
    sp = FakeScreenpipe()
    for i, color in enumerate(["red", "lime", "blue", "yellow", "magenta"], start=1):
        sp.add(i, f"2026-12-08T21:00:{i * 10:02d}.250000+00:00", "Claude", "Claude", f"第 {i} 帧", color=color)
    sp.add(6, "2026-12-08T21:01:10+00:00", "Claude", "Claude", "扣下了截图", color=None)
    assert at(sync(sp.client(), env.w, {}), frame_id=6, elements_frame_id=6)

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
    assert at(sync(sp.client(), env.w, saved_cursor(env)), frame_id=6, elements_frame_id=6, video_chunk_id=first)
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
    assert at(sync(sp.client(), env.w, saved_cursor(env)), frame_id=7, elements_frame_id=7, video_chunk_id=third)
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


def claude_session(sp: FakeScreenpipe) -> dict:
    """12-08 21:00 在 Claude 里的一小段：3 帧、界面元素、2 个界面事件、2 次解析、显示器排布。返回要对的东西。"""
    sp.add(1, "2026-12-08T21:00:00+00:00", "Claude", "Claude", "去伦敦的机票", document="/Users/li/Documents/行程.md")
    sp.add(2, "2026-12-08T21:00:30+00:00", "Claude", "Claude", "去伦敦的机票", ref=1)     # 界面没变：元素用第 1 帧的
    sp.add(3, "2026-12-08T21:01:00+00:00", "Finder", None, None, color=None)              # 没有界面元素
    elements = sp.add_elements(1, [("accessibility", "AXGroup", "对话"), ("accessibility", "AXStaticText", "你好"),
                                   ("ocr", "block", "Boarding pass")])
    sp.add_event("2026-12-08T21:00:05.123456+00:00", "app_switch", element_value="正在输入框里打的字",
                 element_role="AXTextArea")
    sp.add_event("2026-12-08T21:00:06.000001+00:00", "click", frame_id=1, x=10, y=20, button=0, click_count=1)
    asked, answered = ("[user]", "帮我查 CA938 几点起飞"), ("Claude", "CA938 明天 13:00 从北京起飞")
    sp.parse(1, "2026-12-08T21:00:00.300+00:00", "去伦敦的机票", [asked, answered], document="写到一半的草稿")
    sp.parse(2, "2026-12-08T21:00:30.300+00:00", "去伦敦的机票", [asked, answered, ("[user]", "谢谢")])
    sp.add_layout("2026-12-08T20:26:24.782+00:00", "startup", [{"id": 3, "width": 2560, "height": 1440, "is_primary": True}])
    return {"elements": elements}


def records(env, kind: str) -> list[dict]:
    with env.pool.connection() as conn:
        if not conn.execute("SELECT 1 FROM records WHERE kind = %s LIMIT 1", (kind,)).fetchone():       # 一条都没收到过的种类，接口回 422
            return []
    return env.r.get("/v1/records", kind=kind, limit=1000, order="asc")["records"]


def test_everything_else_lands_in_the_ledger(env, no_jpeg_copies):
    sp = FakeScreenpipe()
    want = claude_session(sp)
    assert at(sync(sp.client(), env.w, {}), frame_id=3, elements_frame_id=3, ui_event_id=2, semantic_run_id=2,
              semantic_item_id=8, display_layout_id=1)
    env.project()
    count = {k: len(records(env, k)) for k in ("screen.frame", "screen.elements", "screen.ui_event", "screen.semantic_run",
                                               "screen.conversation", "screen.message", "screen.document",
                                               "screen.display_layout")}
    assert count == {"screen.frame": 3, "screen.elements": 3, "screen.ui_event": 2, "screen.semantic_run": 2,
                     "screen.conversation": 1, "screen.message": 5, "screen.document": 1, "screen.display_layout": 1}

    # 界面元素：每帧一条，元素原样存成 zstd 压缩的 JSON；第 2 帧指向第 1 帧，文件只存一份；没有元素的帧也有一条
    el = {r["payload"]["screenpipe_frame_id"]: env.r.get(f"/v1/records/{r['seq']}") for r in records(env, "screen.elements")}
    assert el[1]["payload"] == {"screenpipe_frame_id": 1, "elements_frame_id": 1, "rows": 3, "focused": 1,
                                "document_path": "/Users/li/Documents/行程.md", "semantic_run_id": 1}
    assert el[1]["ext_id"] == "monitor_3-1796763600000"
    blob = env.http.get(f"/v1/blobs/sha256:{el[1]['blobs'][0]['sha256']}", headers=env.r.headers)
    assert json.loads(zstandard.ZstdDecompressor().decompressobj().decompress(blob.content)) == want["elements"]
    assert el[1]["blobs"][0]["mime"] == "application/zstd"
    assert el[2]["blobs"] == el[1]["blobs"] and el[2]["payload"]["elements_frame_id"] == 1
    assert el[3]["payload"]["rows"] == 0 and el[3]["blobs"] == []
    assert env.scalar("SELECT count(*) FROM blobs") == 1

    # 界面事件：一个一条，ui_events 的一行原样；切 App 时输入框里的字（element_value）照搬
    ev = {r["payload"]["event_type"]: r for r in records(env, "screen.ui_event")}
    assert ev["app_switch"]["ext_id"] == "app_switch-1796763605123456"
    assert ev["app_switch"]["payload"]["element_value"] == "正在输入框里打的字"
    assert ev["click"]["payload"]["frame_ext_id"] == "monitor_3-1796763600000"
    assert (ev["click"]["payload"]["x"], ev["click"]["payload"]["y"]) == (10, 20)

    # 消息：哪个 App、哪个对话、谁说的、什么时候（第一次在屏幕上看到）
    msgs = records(env, "screen.message")
    first = msgs[0]["payload"]
    assert (first["app"], first["app_id"], first["conversation"], first["actor"], first["actor_name"], first["body"]) == \
        ("Claude", "com.anthropic.claudefordesktop", "去伦敦的机票", "[user]", "[user]", "帮我查 CA938 几点起飞")
    assert msgs[0]["t_event"][11:23] == "21:00:00.300" and first["frame_ext_id"] == "monitor_3-1796763600000"
    assert msgs[0]["ext_id"] == first["version_fingerprint"] and len(msgs[0]["ext_id"]) == 64
    runs = records(env, "screen.semantic_run")
    assert [(i["local_id"], i["kind"]) for i in runs[0]["payload"]["items"]] == \
        [("conversation", "conversation"), ("message-0", "message"), ("message-1", "message"), ("document", "document")]
    assert runs[0]["payload"]["items"][1]["item"] == msgs[0]["ext_id"]
    assert runs[1]["payload"]["items"][0]["item"] == runs[0]["payload"]["items"][0]["item"]   # 对话标题两次解析是同一条
    assert records(env, "screen.display_layout")[0]["payload"]["layout"][0]["width"] == 2560

    # 检索：消息按“谁：说了什么”找得到，同一句话只出现一次（两次解析各记了一行），时间是第一次看到的
    out = env.r.get("/v1/search", q="CA938", kind="screen.message", mode="keyword")
    assert sorted(h["snippet"] for h in out["results"]) == ["去伦敦的机票 Claude：CA938 明天 13:00 从北京起飞 app: Claude",
                                                            "去伦敦的机票 [user]：帮我查 CA938 几点起飞 app: Claude"]
    assert {h["title"] for h in out["results"]} == {"去伦敦的机票"} and out["freshness"][SOURCE] is not None
    assert {h["seq"] for h in out["results"]} == {m["seq"] for m in msgs[:2]}
    assert env.scalar("SELECT count(*) FROM search_docs WHERE kind = 'screen.message'") == 3
    assert env.scalar("SELECT count(DISTINCT ext_id) FROM chunks WHERE kind = 'screen.message'") == 3
    hits = env.r.get("/v1/search", q="几点起飞", kind="screen.message", mode="vector")["results"]
    assert len({h["ext_id"] for h in hits}) == len(hits) == 3
    # 界面元素、界面事件、文档、对话标题只留在总账里
    for q in ("正在输入框里打的字", "Boarding", "草稿"):
        assert env.r.get("/v1/search", q=q, mode="keyword")["results"] == [], q
    assert env.scalar("SELECT count(*) FROM search_docs WHERE kind NOT IN ('screen.segment', 'screen.message')") == 0
    assert env.scalar("SELECT count(*) FROM ts_points") == 0
    assert all(p["lag"] == 0 and p["errors"] == 0 for p in env.r.status()["projections"])

    # 投影器换了版本（清空重放）：一模一样
    rows = "SELECT string_agg(ext_id || ':' || record_seq || ':' || body, '|' ORDER BY ext_id) FROM search_docs WHERE kind = 'screen.message'"
    before = env.scalar(rows)
    with env.pool.connection() as conn:
        request_replay(conn, "search")
    env.project()
    assert env.scalar(rows) == before


def test_rerun_backfill_and_cursors_per_table(env, no_jpeg_copies):
    sp = FakeScreenpipe()
    claude_session(sp)
    # 改版前的搬运器只搬帧：书签里只有帧和 MP4 段两项
    old = {k: 999 for k in CURSOR}
    old.update(frame_id=0, video_chunk_id=0)
    sync(sp.client(), env.w, old)
    assert env.scalar("SELECT count(*) FROM records") == 3
    # 新搬运器接着这个书签：12-08 以来的界面元素、事件、解析全部补搬，帧不重搬
    assert at(sync(sp.client(), env.w, {"frame_id": 3, "video_chunk_id": 0}), frame_id=3, elements_frame_id=3,
              ui_event_id=2, semantic_run_id=2, semantic_item_id=8, display_layout_id=1)
    n = env.scalar("SELECT count(*) FROM records")
    assert n == 3 + 3 + 2 + 2 + 7 + 1

    # 重复跑、书签丢了从头再搬：一条不多
    sync(sp.client(), env.w, saved_cursor(env))
    sync(sp.client(), env.w, {})
    assert env.scalar("SELECT count(*) FROM records") == n

    # 各表进度独立：只来了一个界面事件，只动那一项
    before = saved_cursor(env)
    sp.add_event("2026-12-08T21:02:00+00:00", "scroll")
    after = sync(sp.client(), env.w, saved_cursor(env))
    assert after == {**before, "ui_event_id": 3}
    assert env.scalar("SELECT count(*) FROM records") == n + 1


def ledger(env) -> list[tuple]:
    """总账里的每一版：种类、ext_id、采集时间、内容指纹、有没有图、是不是当前版。"""
    with env.pool.connection() as conn:
        return [tuple(r.values()) for r in conn.execute(
            "SELECT kind, ext_id, t_captured, content_sha256, EXISTS (SELECT 1 FROM record_blobs b WHERE b.record_seq = r.seq AND b.role = 'original') AS file,"
            " NOT EXISTS (SELECT 1 FROM records n WHERE (n.source_id, n.kind, n.ext_id) = (r.source_id, r.kind, r.ext_id)"
            "   AND (n.t_captured, n.seq) > (r.t_captured, r.seq)) AS head FROM records r ORDER BY seq")]


def whole_day(sp: FakeScreenpipe) -> None:
    """每一种都有：一直没压的两帧（各发两版）、压进 MP4 的两帧、一次放不下要分成几条的解析。"""
    claude_session(sp)
    for i in (4, 5):
        sp.add(i, f"2026-12-08T21:0{i}:00+00:00", "Code", "a.py", f"第 {i} 帧", color="blue")
    sp.compact([4, 5])
    big_run(sp, 3000)


def test_moving_everything_again_changes_nothing(env):
    """书签丢了、Screenpipe 的库重建了，从头再搬两遍：版本一版不多，哪版是当前的也不变，中间也没有一会儿变回不带图的那版。"""
    sp = FakeScreenpipe()
    whole_day(sp)
    sync(sp.client(), env.w, {})
    before = ledger(env)
    assert len({k for k, *_ in before}) == 9 and sum(k == "screen.semantic_run" for k, *_ in before) > 3
    assert [(x, file, head) for k, x, _, _, file, head in before if k == "screen.frame" and x == "monitor_3-1796763600000"] == [
        ("monitor_3-1796763600000", False, False), ("monitor_3-1796763600000", True, True)]
    for _ in range(2):
        during = []
        real = env.w.upload

        def upload(*a, **kw):
            out = real(*a, **kw)
            during.append(ledger(env))
            return out
        env.w.upload = upload
        sync(sp.client(), env.w, {})
        env.w.upload = real
        assert during and all(x == before for x in during)


class Direct:
    """不走接口，直接写进这个连接的总账（升级测试用：表在另一个 schema 里）。"""

    def __init__(self, conn, env):
        self.conn, self.env = conn, env
        self.device = conn.execute("SELECT device_id FROM devices WHERE name = '测试设备'").fetchone()["device_id"]

    def upload(self, recs, blobs=None, cursors=None):
        for sha_, (data, mime) in (blobs or {}).items():
            self.env.ctx.blobs.put_bytes(blob_key(sha_), data)
            ingest.register_blob(self.conn, sha_, len(data), mime)
        raw = b"".join(json.dumps(x, ensure_ascii=False).encode() + b"\n" for x in [{"local_helper_batch": 1, "cursors": cursors or {}}, *recs])
        return ingest.append_batch(self.conn, self.env.ctx.blobs, self.device, hashlib.sha256(raw).hexdigest(), raw, 1 << 26)


def test_upgrade_then_moving_again(env):
    """sql/024 装上的那一刻：以前搬进来的行，采集时间是收到的时刻（这里比那一帧晚三个小时，搬运器停过）。升级以后：
    以前只搬了第一版的那帧，新发的带 JPEG 的一版是当前版；从头再搬，别的一版不多；删除命令写的那一版还是当前的。"""
    sp = FakeScreenpipe()
    whole_day(sp)
    sync(sp.client(), env.w, {})
    with testdb.upgrading("024") as (conn, upgrade):
        old = "INSERT INTO records (seq, source_id, kind, ext_id, content_sha256, t_event, t_event_end, tz_offset_min, t_captured, device_id," \
              " batch_sha256, gone, payload) OVERRIDING SYSTEM VALUE SELECT {seq}, source_id, kind, ext_id, 'old' || {seq}, t_event, t_event_end," \
              " tz_offset_min, '2026-12-09T00:10:00Z'::timestamptz + {seq} * interval '1 s', {device}, 'x', gone, payload FROM public.records r"
        second = "r.kind = 'screen.frame' AND r.ext_id = 'monitor_3-1796763630000' AND EXISTS (SELECT 1 FROM public.record_blobs b WHERE b.record_seq = r.seq)"
        conn.execute(old.format(seq="seq", device="device_id") + f" WHERE NOT ({second})")
        conn.execute(old.format(seq="(seq + 100000)", device="'dev_erase'") + " WHERE r.kind = 'screen.video'")
        conn.execute("INSERT INTO record_blobs SELECT * FROM public.record_blobs WHERE record_seq IN (SELECT seq FROM records)")
        conn.execute("SELECT setval(pg_get_serial_sequence('records', 'seq'), 200000)")
        order = "SELECT DISTINCT ON (kind, ext_id) kind, ext_id, seq FROM records ORDER BY kind, ext_id, t_captured DESC, seq DESC"
        heads = {(r["kind"], r["ext_id"]): r["seq"] for r in conn.execute(order)}
        n = len(conn.execute("SELECT 1 FROM records").fetchall())
        testdb.known(conn, "mac:screen")
        upgrade()
        now = lambda: {(r["kind"], r["ext_id"]): r["seq"] for r in conn.execute(order)}      # noqa: E731
        assert now() == heads

        direct = Direct(conn, env)
        sync(sp.client(), direct, {})
        after = now()
        changed = {k for k in after if after[k] != heads.get(k)}
        assert changed == {("screen.frame", "monitor_3-1796763630000")}
        assert conn.execute("SELECT 1 FROM record_blobs WHERE record_seq = %s", (after[changed.pop()],)).fetchone()
        assert conn.execute("SELECT count(*) AS n FROM records").fetchone()["n"] == n + 1
        sync(sp.client(), direct, {})
        assert conn.execute("SELECT count(*) AS n FROM records").fetchone()["n"] == n + 1 and now() == after


def test_a_record_the_ledger_refuses_blocks_nobody(env, no_jpeg_copies, monkeypatch):
    """一页五帧里有一帧总账不收，整批退回来：四帧进了总账，那一帧在 stuck 里，书签停在它前面；修好了就补上，不多出版本。"""
    sp = FakeScreenpipe()
    for i in range(1, 6):
        sp.add(i, f"2026-12-08T21:0{i}:00+00:00", "Claude", "Claude", "字" * (300_000 if i == 2 else 10))
    with monkeypatch.context() as m:
        m.setattr(screenpipe, "MAX_PAYLOAD_BYTES", 10**9)          # 搬运器以为放得下
        cursor = sync(sp.client(), env.w, {})
        assert (cursor["frame_id"], cursor["elements_frame_id"]) == (1, 5) and set(frame_seqs(env)) == {1, 3, 4, 5}
        assert len(stuck(env)) == 1 and "frame_id 2" in stuck(env)[0] and "payload 太大" in stuck(env)[0]
        assert saved_cursor(env) == cursor
        batches = env.scalar("SELECT count(*) FROM batches")
        assert sync(sp.client(), env.w, cursor) == cursor
        assert env.scalar("SELECT count(*) FROM batches") == batches       # 每一轮再试，都不往总账写空的一批
    assert at(sync(sp.client(), env.w, saved_cursor(env)), frame_id=5, elements_frame_id=5) and stuck(env) == []
    assert set(frame_seqs(env)) == {1, 2, 3, 4, 5} and env.scalar("SELECT count(*) FROM records WHERE kind = 'screen.frame'") == 5


def test_elements_and_events_wait_until_written(env, no_jpeg_copies, monkeypatch):
    """界面元素另一个事务写、事件对上的帧后补：截下 2 分钟后再搬。编号和时间不同序时，停在太新的那一行，不跳过。"""
    sp = FakeScreenpipe()
    now = datetime.now(timezone.utc)
    sp.add(1, (now - timedelta(seconds=10)).isoformat(), "Claude", "Claude", "刚截的")
    sp.add(2, (now - timedelta(minutes=5)).isoformat(), "Claude", "Claude", "编号大、时间早")
    sp.add_elements(1, [("ocr", "block", "x")])
    sp.add_event((now - timedelta(seconds=5)).isoformat(), "click", frame_id=1)
    assert at(sync(sp.client(), env.w, {}), frame_id=2)
    assert [r["kind"] for r in env.r.get("/v1/records", limit=100)["records"]] == ["screen.frame"] * 2

    monkeypatch.setattr(screenpipe, "SETTLE", timedelta(0))      # 2 分钟过去了
    assert at(sync(sp.client(), env.w, saved_cursor(env)), frame_id=2, elements_frame_id=2, ui_event_id=1)
    assert len(records(env, "screen.elements")) == 2 and len(records(env, "screen.ui_event")) == 1


def test_rows_from_when_the_clock_was_ahead_hold_nothing(env):
    """Mac 的钟有一会儿快了 30 天：那时候的一行时间在将来，早就写完了，照搬，后面的不等它。钟只往回拨了几秒的：可能是刚写的，照等。"""
    sp = FakeScreenpipe()
    now = datetime.now(timezone.utc)
    old = [now - timedelta(minutes=120 - i) for i in range(10)]
    times = [*old[:1], now + timedelta(days=30), *old[1:], now + timedelta(seconds=20), now - timedelta(seconds=5)]
    for i, t in enumerate(times, 1):
        sp.add(i, t.isoformat(), "Code", "a.py", f"第 {i} 帧")
        sp.add_event(t.isoformat(), "click")
    want = dict(frame_id=13, elements_frame_id=11, ui_event_id=11, jpeg_frame_id=11)
    assert at(sync(sp.client(), env.w, {}), **want) and stuck(env) == []
    assert len(records(env, "screen.elements")) == len(records(env, "screen.ui_event")) == 11

    # 对账也这样算：搬了的那一行不算“还没到时候”，没搬的算缺
    def ui_events() -> dict:
        with env.pool.connection() as conn:
            return next(i for i in check(sp.client(), conn) if i["table"] == "ui_events")
    assert (ui_events()["screenpipe"], ui_events()["missing_count"], ui_events()["pending"]) == (11, 0, 2)
    ahead = sp.add_event((now + timedelta(days=30, seconds=1)).isoformat(), "scroll")
    assert ui_events()["missing"] == [ahead]


def test_leftover_jpegs_come_in_before_screenpipe_drops_them(env):
    """截下 70 分钟还是 JPEG 的帧（锁屏时 Screenpipe 不压）：同一帧再发一版带上 JPEG，读图给它；刚截的不动。"""
    sp = FakeScreenpipe()
    now = datetime.now(timezone.utc)
    sp.add(1, "2026-12-08T21:00:00+00:00", "Claude", "Claude", "早就截了", color="lime")
    sp.add(2, "2026-12-08T21:00:30+00:00", "Claude", "Claude", "扣下了截图", color=None)
    sp.add(3, (now - timedelta(minutes=5)).isoformat(), "Claude", "Claude", "刚截的", color="blue")
    assert at(sync(sp.client(), env.w, {}), frame_id=3, elements_frame_id=3, jpeg_frame_id=1)
    env.project()
    seq = frame_seqs(env)
    rec = env.r.get(f"/v1/records/{seq[1]}")
    assert len(rec["versions"]) == 2 and rec["blobs"][0]["mime"] == "image/jpeg" and rec["blobs"][0]["name"] == "1_m3.jpg"
    assert rec["payload"]["width"] == 64 and rec["payload"]["text"] == "早就截了"
    got = image(env, seq[1])
    assert got.content == sp.files["/Users/li/.screenpipe/data/data/2026-12-08/1_m3.jpg"] and looks(got.content, "lime")
    assert image(env, seq[3]).status_code == 404 and len(env.r.get(f"/v1/records/{seq[3]}")["versions"]) == 1
    assert len(env.r.get(f"/v1/records/{seq[2]}")["versions"]) == 1

    # 后来 Screenpipe 压了：MP4 段照搬，读图还是那张 JPEG；再跑不多发
    sp.compact([1, 3])
    n = env.scalar("SELECT count(*) FROM records")
    sync(sp.client(), env.w, saved_cursor(env))
    env.project()
    assert env.scalar("SELECT count(*) FROM records") == n + 1
    assert image(env, seq[1]).content == got.content and looks(image(env, seq[3]).content, "blue")


def test_check_lists_what_is_missing(env, capsys):
    sp = FakeScreenpipe()
    claude_session(sp)
    # 界面事件和解析出的条目没搬（书签停在最后），帧 1、2 的图也没进来（没压、也没补 JPEG）
    cursor = {k: 0 for k in CURSOR}
    cursor.update(ui_event_id=999, semantic_item_id=999, jpeg_frame_id=999)
    sync(sp.client(), env.w, cursor)
    sp.db.execute("INSERT INTO memories (content) VALUES ('记一笔')")
    sp.db.execute("CREATE TABLE brand_new (id INTEGER PRIMARY KEY)")
    with env.pool.connection() as conn:
        items = check(sp.client(), conn)
    miss = {(i["table"], i["kind"]): (i["screenpipe"], i["ledger"], i["missing"]) for i in items if i["missing_count"]}
    assert miss == {
        ("ui_events", "screen.ui_event"): (2, 0, [1, 2]),
        ("semantic_items", "screen.<kind>"): (7, 0, [1, 2, 3, 4, 6, 7, 8]),
        ("semantic_item_actors", "条目的 actor_id"): (5, 0, [2, 3, 6, 7, 8]),
        ("semantic_actors", "条目的 actor_name"): (2, 0, [1, 2]),
        ("semantic_actor_aliases", "条目的 actor（原样的叫法）"): (2, 0, [1, 2]),
        ("（帧的图）", "screen.frame 的 JPEG 或 screen.video"): (None, None, ["monitor_3-1796763600000", "monitor_3-1796763630000"]),
        ("memories", None): (1, 0, []),
        ("brand_new", None): (0, 0, []),
    }
    ok = {(i["table"], i["kind"]): (i["screenpipe"], i["ledger"]) for i in items if not i["missing_count"]}
    assert ok[("frames", "screen.frame")] == (3, 3) and ok[("elements", "screen.elements 的文件")] == (3, 3)
    assert ok[("semantic_run_items", "screen.semantic_run 的 items")] == (8, 8)
    assert print_check(items) == 1

    # 补齐以后都对上（新表、记了一笔的表除外：那是要人定的）
    sp.db.execute("DELETE FROM memories")
    sp.db.execute("DROP TABLE brand_new")
    sp.compact([1, 2])
    sync(sp.client(), env.w, {})
    env.project()
    with env.pool.connection() as conn:
        items = check(sp.client(), conn)
    assert [i for i in items if i["missing_count"]] == []
    assert print_check(items) == 0
    assert "都对上了" in capsys.readouterr().out


# ───────────── 书签只走到有着落的地方 ─────────────

def stuck(env, what: str = "stuck") -> list[str]:
    return next(s for s in env.r.status()["sources"] if s["source_id"] == SOURCE)[what]


def lost(env) -> list[str]:
    return stuck(env, "lost")


def many(sp: FakeScreenpipe, first: int, last: int) -> None:
    """第 first 到第 last 帧，都没有截图（省时间）。"""
    for i in range(first, last + 1):
        t = datetime(2026, 12, 8, 20, tzinfo=timezone.utc) + timedelta(seconds=30 * i)
        sp.add(i, t.isoformat(), "Code", "a.py", f"第 {i} 帧", color=None)


def contexts(*frames) -> set[str]:
    return {f"/frames/{i}/context" for i in frames}


def big_run(sp: FakeScreenpipe, n: int, item_count: int | None = None) -> int:
    """一次解析，n 个条目（一个对话、其余是消息，消息共用 50 行，省时间）。item_count：Screenpipe 声明的条目数。"""
    run = sp.db.execute(
        "INSERT INTO semantic_runs (input_fingerprint, parser_id, parser_version, schema_version, app_platform, status,"
        " item_count, text_bytes, parse_duration_us, created_at) VALUES (?, 'p', '1', 1, 'macos', 'handled', ?, 1, 1, ?)",
        (sha("big", n), n if item_count is None else item_count, "2026-12-08T21:00:00+00:00")).lastrowid
    items = [sp.db.execute(
        "INSERT INTO semantic_items (entity_fingerprint, version_fingerprint, kind, item_key, identity_quality, title,"
        " body, created_at) VALUES (?, ?, ?, 'k', 'derived', ?, ?, '2026-12-08T21:00:00+00:00')",
        (sha("e", n, i), sha("v", n, i), "message" if i else "conversation", None if i else "很长的对话",
         f"第 {i} 句" if i else None)).lastrowid for i in range(51)]
    sp.db.executemany("INSERT INTO semantic_run_items VALUES (?, ?, ?, ?, ?, X'01000000')",
                      [(run, f"m-{i}" if i else "c", items[i % 50 + 1] if i else items[0], "c" if i else None, i)
                       for i in range(n)])
    return run


def run_items(env, run: int) -> tuple[list[dict], list[str]]:
    """这次解析在总账里的几条，和里面全部条目的 local_id（各条开头重复带着的上一级只算一次）。"""
    recs = [r for r in records(env, "screen.semantic_run") if r["payload"]["id"] == run]
    recs.sort(key=lambda r: r["payload"].get("part", 1))
    return recs, list(dict.fromkeys(i["local_id"] for r in recs for i in r["payload"]["items"]))


def test_a_run_longer_than_a_page_comes_in_whole(env, no_jpeg_copies):
    """/raw_sql 一次最多给 10000 行，一条记录最多 512 KB：10001 条的解析一条不少，书签才往前走。"""
    sp = FakeScreenpipe()
    big, small = big_run(sp, 10_001), big_run(sp, 3)
    cursor = sync(sp.client(), env.w, {})
    assert cursor["semantic_run_id"] == small and saved_cursor(env) == cursor
    recs, got = run_items(env, big)
    assert got == ["c", *(f"m-{i}" for i in range(1, 10_001))]
    assert recs[0]["ext_id"] == recs[0]["payload"]["input_fingerprint"] and len({r["ext_id"] for r in recs}) == len(recs)
    assert [r["payload"]["part"] for r in recs] == list(range(1, len(recs) + 1))
    # 每一条都带着上一级（对话）：彻底删除一个对话时靠它认出每一条
    assert all(r["payload"]["items"][0]["kind"] == "conversation" for r in recs)
    (one,), got = run_items(env, small)
    assert got == ["c", "m-1", "m-2"] and "part" not in one["payload"]

    n = env.scalar("SELECT count(*) FROM records")
    sync(sp.client(), env.w, {})
    assert env.scalar("SELECT count(*) FROM records") == n
    with env.pool.connection() as conn:
        rows = {i["table"]: i for i in check(sp.client(), conn)}
    assert rows["semantic_run_items"]["missing"] == [] and rows["semantic_run_items"]["ledger"] == 10_004


def test_items_in_the_same_place_at_the_edge_of_a_page(env, no_jpeg_copies):
    """一次解析里次序一样的条目，正好跨在一页的边上：一条不漏、一条不重。local_id 里什么字都可能有。"""
    sp = FakeScreenpipe()
    big = big_run(sp, 10_030)
    sp.db.execute("UPDATE semantic_run_items SET sort_order = 9980 WHERE run_id = ? AND sort_order > 9980", (big,))
    odd = ["it's", 'a"b', "a'); DROP TABLE frames; --", "第一句", "A", "a", ""]
    sp.db.executemany("UPDATE semantic_run_items SET local_id = ? WHERE run_id = ? AND local_id = ?", [(x, big, f"m-{9990 + i}") for i, x in enumerate(odd)])
    assert sync(sp.client(), env.w, {})["semantic_run_id"] == big and stuck(env) == []
    recs, got = run_items(env, big)
    want = ["c", *(f"m-{i}" for i in range(1, 9980))]
    assert got[:9980] == want and len(got) == 10_030 and set(odd) < set(got)
    assert all(set(i) == {"local_id", "item", "kind", "parent_local_id", "sort_order", "source_node_ids"} for r in recs for i in r["payload"]["items"])


def test_an_item_twice_in_one_place_is_linked_the_same_way(env, no_jpeg_copies):
    """同一个条目在一次解析里出现两次、次序也一样：总是取 local_id 靠前的那一次，还是一条记录。"""
    sp = FakeScreenpipe()
    run = big_run(sp, 2)
    (item,) = sp.db.execute("SELECT item_id FROM semantic_run_items WHERE run_id = ? AND local_id = 'm-1'", (run,)).fetchone()
    sp.db.executemany("INSERT INTO semantic_run_items VALUES (?, ?, ?, 'c', 1, X'01000000')", [(run, x, item) for x in ("z", "b")])
    sync(sp.client(), env.w, {})
    assert [r["payload"]["local_id"] for r in records(env, "screen.message") if r["payload"]["run_id"] == run] == ["b"]


def test_a_run_that_comes_back_short_is_not_passed(env, no_jpeg_copies):
    """取回来的条目比那头有的少（查询被截断）：不算收进来。声明的数和表里的数本来就对不上的，以表里的为准。"""
    sp = FakeScreenpipe()
    short, declared = big_run(sp, 40), big_run(sp, 30, item_count=99)
    sp.cut = f"IN ({short})", f"IN ({short},{declared})"       # 查这次解析的条目时，那头只给一半
    cursor = sync(sp.client(), env.w, {})
    assert cursor["semantic_run_id"] == short - 1 and str(short) in " ".join(stuck(env))
    assert run_items(env, short)[0] == [] and len(run_items(env, declared)[1]) == 30
    sp.cut = ()
    cursor = sync(sp.client(), env.w, saved_cursor(env))
    assert cursor["semantic_run_id"] == declared and len(run_items(env, short)[1]) == 40 and stuck(env) == []


def test_one_bad_frame_blocks_nobody_and_is_not_lost(env, no_jpeg_copies):
    sp = FakeScreenpipe()
    for i in range(1, 25):
        sp.add(i, f"2026-12-08T20:{i:02d}:00+00:00", "Code", "a.py", f"第 {i} 帧")
    sp.broken = {"/frames/3/context"}
    cursor = sync(sp.client(), env.w, {})
    assert cursor == saved_cursor(env) and cursor["frame_id"] == 2 and cursor["elements_frame_id"] == 24
    assert set(frame_seqs(env)) == set(range(1, 25)) - {3}
    assert len(stuck(env)) == 1 and "frame_id 3" in stuck(env)[0] and "500" in stuck(env)[0]

    sp.asked.clear()                                            # 下一轮：只再试那一帧，搬过的不重搬；没变就不写总账
    batches = env.scalar("SELECT count(*) FROM batches")
    sync(sp.client(), env.w, saved_cursor(env))
    assert {p for p in sp.asked if p.startswith("/frames")} == {"/frames/3/context"}
    assert env.scalar("SELECT count(*) FROM batches") == batches

    sp.broken = set()
    assert at(sync(sp.client(), env.w, saved_cursor(env)), frame_id=24, elements_frame_id=24)
    assert set(frame_seqs(env)) == set(range(1, 25)) and stuck(env) == []


def test_bad_frame_that_screenpipe_dropped_is_said_to_be_lost(env, no_jpeg_copies, caplog):
    """一直没搬成、Screenpipe 又删掉了的一行：和搬成了不是一回事，说一声，记着丢了几个。书签可以往前走了。"""
    sp = FakeScreenpipe()
    for i in (1, 2, 3):
        sp.add(i, f"2026-12-08T20:{i:02d}:00+00:00", "Code", "a.py", f"第 {i} 帧")
    sp.broken = {"/frames/2/context"}
    sync(sp.client(), env.w, {})
    assert lost(env) == []
    sp.db.execute("DELETE FROM frames WHERE id = 2")
    cursor = sync(sp.client(), env.w, saved_cursor(env))
    assert at(bare(cursor), frame_id=3, elements_frame_id=3) and "late" not in cursor and stuck(env) == []
    assert (cursor["lost"]["frame_id"]["n"], cursor["lost"]["frame_id"]["last"]) == (1, 2) and cursor == saved_cursor(env)
    assert "第 2 个丢了" in caplog.text and "搬成了" not in caplog.text
    assert len(lost(env)) == 1 and "frame_id 丢了 1 个" in lost(env)[0] and "500" in lost(env)[0]

    for i in (4, 5, 6):                                  # 又丢一个：接着数；搬成了的不算
        sp.add(i, f"2026-12-08T20:{i:02d}:00+00:00", "Code", "a.py", f"第 {i} 帧")
    sp.broken = contexts(4, 5)
    sync(sp.client(), env.w, saved_cursor(env))
    sp.db.execute("DELETE FROM frames WHERE id = 4")
    sp.broken = set()
    cursor = sync(sp.client(), env.w, saved_cursor(env))
    assert (cursor["lost"]["frame_id"]["n"], cursor["lost"]["frame_id"]["last"]) == (2, 4) and "late" not in cursor
    assert set(frame_seqs(env)) == {1, 3, 5, 6}


@pytest.mark.parametrize("bad", [100, 230])
def test_a_long_stretch_of_bad_frames_holds_nobody(env, no_jpeg_copies, bad):
    """连着很多帧都取不出来，再后面的取得出来：坏的是它们自己，一帧一帧记着，后面的照搬。"""
    sp = FakeScreenpipe()
    many(sp, 1, bad + 11)
    sp.broken = contexts(*range(1, bad + 1))
    cursor = sync(sp.client(), env.w, {})
    assert set(frame_seqs(env)) == set(range(bad + 1, bad + 12)) and cursor == saved_cursor(env)
    assert (cursor["frame_id"], cursor["late"]["frame_id"]["ahead"], len(stuck(env))) == (0, bad + 11, bad)
    assert "down" not in cursor["late"]["frame_id"]
    sp.broken = set()
    assert at(sync(sp.client(), env.w, saved_cursor(env)), frame_id=bad + 11, elements_frame_id=bad + 11)
    assert set(frame_seqs(env)) == set(range(1, bad + 12))


def test_a_table_that_stands_still_says_so(env, no_jpeg_copies, monkeypatch):
    """一帧都搬不动，后面也没有搬得动的：书签不动，status 里写着从第几个起、为什么、哪天开始的；没有新情况就不写总账。"""
    sp = FakeScreenpipe()
    many(sp, 1, 130)
    sync(sp.client(), env.w, {})
    many(sp, 131, 135)
    sp.broken = contexts(*range(1, 200))
    day = ["2026-12-20"]
    monkeypatch.setattr(drain, "date", type("D", (), {"today": staticmethod(lambda: day[0])}))
    cursor = sync(sp.client(), env.w, saved_cursor(env))
    assert cursor == saved_cursor(env) and at(bare(cursor), frame_id=130, elements_frame_id=135)
    down = cursor["late"]["frame_id"]["down"]
    assert (down["from"], down["day"], down["ids"]) == (131, "2026-12-20", [131, 132, 133, 134, 135]) and "500" in down["why"]
    (line,) = stuck(env)
    assert "frame_id 从第 131 个起停住了（2026-12-20 起）" in line and "500" in line

    day[0] = "2026-12-21"
    batches = env.scalar("SELECT count(*) FROM batches")
    assert sync(sp.client(), env.w, saved_cursor(env)) == cursor and env.scalar("SELECT count(*) FROM batches") == batches

    many(sp, 136, 199)                                   # 又来了很多，连最后一页也不成
    sp.asked.clear()
    cursor = sync(sp.client(), env.w, saved_cursor(env))
    assert (cursor["frame_id"], cursor["late"]["frame_id"]["down"]["day"], len(stuck(env))) == (130, "2026-12-20", 1)
    many(sp, 200, 400)
    sp.broken = contexts(*range(1, 401))
    sp.asked.clear()
    sync(sp.client(), env.w, saved_cursor(env))
    assert contexts(400) <= set(sp.asked) and not contexts(300) & set(sp.asked)      # 看了最后一页，没有一页一页敲到底

    sp.broken = contexts(*range(1, 399))                  # 最后两帧成了：前面的是它们自己坏了，不再算停住
    cursor = sync(sp.client(), env.w, saved_cursor(env))
    assert "down" not in cursor["late"]["frame_id"] and len(cursor["late"]["frame_id"]["stuck"]) == 268 == len(stuck(env))
    assert {399, 400} <= set(frame_seqs(env)) and cursor["late"]["frame_id"]["ahead"] == 400 and cursor["frame_id"] == 130
    sp.broken = set()
    assert at(sync(sp.client(), env.w, saved_cursor(env)), frame_id=400, elements_frame_id=400) and stuck(env) == []


def test_rows_dropped_while_the_table_stands_still(env, no_jpeg_copies, caplog):
    """停住的时候，试过的那几帧 Screenpipe 到时候删了：算丢了；全删光了，就不再是停住。"""
    sp = FakeScreenpipe()
    many(sp, 1, 6)
    sp.broken = contexts(*range(1, 7))
    sync(sp.client(), env.w, {})
    sp.db.execute("DELETE FROM frames WHERE id <= 2")
    cursor = sync(sp.client(), env.w, saved_cursor(env))
    assert cursor["lost"]["frame_id"]["n"] == 2 and cursor["late"]["frame_id"]["down"]["ids"] == [3, 4, 5, 6]
    assert sync(sp.client(), env.w, saved_cursor(env)) == cursor               # 不重复数
    sp.db.execute("DELETE FROM frames")
    cursor = sync(sp.client(), env.w, saved_cursor(env))
    assert cursor["lost"]["frame_id"]["n"] == 6 and "late" not in cursor and stuck(env) == []
    assert "第 6 个丢了" in caplog.text and "丢了 6 个" in lost(env)[0]


@pytest.mark.parametrize("how", ["reading", "listing"])
@pytest.mark.parametrize("step", [250, 10])
def test_everything_dropped_while_a_table_stands_still_is_counted(env, no_jpeg_copies, how, step):
    """停了比 Screenpipe 留的 7 天还久：没看过就删了的，不管一帧一帧取不出来，还是整张表列不出来，好了以后一个不少地说丢了。
    （头一轮就连最早的是第几个都问不出来的，不知道从哪个起归它管：test_what_was_deleted_before_the_first_round_is_not_lost。）"""
    sp = FakeScreenpipe()
    many(sp, 1, 300)
    sp.broken = contexts(*range(1, 301))
    listing = how == "listing"

    def table(name: str, to: str) -> None:
        sp.db.execute(f"ALTER TABLE {name} RENAME TO {to}")
    sync(sp.client(), env.w, {})
    if listing:
        table("frames", "frames_moved")
    for last in range(step, 251, step):
        sp.db.execute(f"DELETE FROM {'frames_moved' if listing else 'frames'} WHERE id <= ?", (last,))
        sync(sp.client(), env.w, saved_cursor(env))
    if listing:
        table("frames_moved", "frames")
    sp.broken = set()
    cursor = sync(sp.client(), env.w, saved_cursor(env))
    assert set(frame_seqs(env)) == set(range(251, 301)) and stuck(env) == []
    assert (cursor["lost"]["frame_id"]["n"], cursor["lost"]["frame_id"]["last"]) == (250, 250)
    assert any("frame_id 丢了 250 个" in x for x in lost(env))
    assert sync(sp.client(), env.w, saved_cursor(env)) == cursor               # 不重复数


def test_everything_dropped_while_the_collector_was_off_is_counted(env, no_jpeg_copies):
    """搬运器自己停了比 7 天还久：书签后面的已经删了的，好了以后说丢了几个。第一次搬以前就删了的不算；
    解析出的条目平常也跳号（重复的不存、照样用掉一个编号），看不出是不是丢了，不说。"""
    sp = FakeScreenpipe()
    many(sp, 1, 30)
    sp.db.execute("DELETE FROM frames WHERE id <= 10")
    cursor = sync(sp.client(), env.w, {})
    assert "lost" not in cursor and cursor["frame_id"] == 30
    many(sp, 31, 90)
    for i in (1, 2, 5):
        sp.add_event(f"2026-12-08T21:0{i}:00+00:00", "click", frame_id=None)
    sp.db.execute("DELETE FROM frames WHERE id <= 70")
    cursor = sync(sp.client(), env.w, saved_cursor(env))
    assert set(frame_seqs(env)) == {*range(11, 31), *range(71, 91)}
    assert {k: (v["n"], v["last"]) for k, v in cursor["lost"].items()} == {"frame_id": (40, 70), "elements_frame_id": (40, 70)}

    run = big_run(sp, 60)
    sync(sp.client(), env.w, saved_cursor(env))
    sp.db.execute("DELETE FROM semantic_items")
    sp.db.execute("UPDATE sqlite_sequence SET seq = seq + 1 WHERE name = 'semantic_items'")       # 重复的一条用掉一个编号
    sp.parse(90, "2026-12-08T21:30:00+00:00", "另一个对话", [])
    assert run and sync(sp.client(), env.w, saved_cursor(env))["lost"] == cursor["lost"]


def refusing(sp: FakeScreenpipe, sql: str) -> None:
    """里面有这一段的查询都回 500，别的照答。"""
    real = sp.handle
    sp.handle = lambda request: (httpx.Response(500, json={"error": "编的：正忙"}) if request.url.path == "/raw_sql"
                                 and sql in json.loads(request.content)["query"] else real(request))


def unanswered(sp: FakeScreenpipe, env, cursor: dict) -> dict:
    """Screenpipe 没起来的一轮。返回书签。"""
    sp.fail = [httpx.ConnectError("没起来")] * 3
    with pytest.raises(httpx.ConnectError):
        sync(sp.client(), env.w, cursor)
    sp.fail = []
    return saved_cursor(env)


@pytest.mark.parametrize("first", ["连得上", "连不上", "列不出帧", "问不出最早的", "问最早的超时一次"])
def test_what_was_deleted_before_the_first_round_is_not_lost(env, no_jpeg_copies, first):
    """Screenpipe 早就在用，搬运器刚装上：头一轮连不上、有一张表列不出来、问不出现在最早的是第几行，都不改这件事：以前就删了的不归它管，不说丢了。"""
    sp = FakeScreenpipe()
    many(sp, 501, 503)
    cursor, real = {}, sp.handle
    if first == "连不上":
        cursor = unanswered(sp, env, {})
        assert stuck(env) and lost(env) == []
    elif first == "列不出帧":
        refusing(sp, "SELECT id, timestamp, app_name")
        cursor = sync(sp.client(), env.w, {})
        assert "frame_id 从第 501 个起停住了" in " ".join(stuck(env))
        sp.handle = real
    elif first == "问不出最早的":
        refusing(sp, "min(id)")
        for _ in range(2):                                              # 一直问不出来，也还是第一次
            cursor = sync(sp.client(), env.w, cursor)
        assert "frame_id 从第" in " ".join(stuck(env)) and lost(env) == []
        sp.handle = real
    elif first == "问最早的超时一次":
        def slow(request):
            if request.url.path == "/raw_sql" and "min(id)" in json.loads(request.content)["query"]:
                sp.handle = real
                raise httpx.ReadTimeout("编的：慢", request=request)
            return real(request)
        sp.handle = slow
        cursor = sync(sp.client(), env.w, {})
        assert "ReadTimeout" in " ".join(stuck(env))
    cursor = sync(sp.client(), env.w, cursor)
    assert at(cursor, frame_id=503, elements_frame_id=503) and set(frame_seqs(env)) == {501, 502, 503}
    assert "lost" not in cursor and lost(env) == [] and stuck(env) == []


@pytest.mark.parametrize("back", ["连得上", "连不上", "列不出条目"])
def test_numbers_that_were_never_used_are_not_lost(env, no_jpeg_copies, back):
    """都搬完了，Mac 关了八天，旧的到期都删了；开机时 Screenpipe 比搬运器起得晚、正忙。最后几个编号本来就没用上（重复的条目）：什么都没丢。"""
    sp = FakeScreenpipe()
    for i in range(1, 4):
        sp.add(i, f"2026-12-08T20:27:{i:02d}+00:00", "Claude", "x", f"第 {i} 帧")
        sp.parse(i, f"2026-12-08T20:27:{i:02d}+00:00", "对话甲", [("Claude", f"第 {i} 句")], document="同一段草稿")
    cursor = sync(sp.client(), env.w, {})
    used = sp.db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'semantic_items'").fetchone()[0]
    assert used > cursor["semantic_item_id"]
    for t in ("frames", "semantic_runs", "semantic_items", "semantic_run_items"):
        sp.db.execute(f"DELETE FROM {t}")
    sp.add(4, "2026-12-18T20:27:01+00:00", "Claude", "x", "第 4 帧")
    sp.parse(4, "2026-12-18T20:27:01+00:00", "对话乙", [("Claude", "回来了")])
    real = sp.handle
    if back == "连不上":
        cursor = unanswered(sp, env, cursor)
        assert len(stuck(env)) == 1 and stuck(env)[0].startswith("Screenpipe 整个停住了（")      # 哪张表都没停住，是它自己
    elif back == "列不出条目":
        refusing(sp, "FROM semantic_items WHERE")
        cursor = sync(sp.client(), env.w, cursor)
        assert "semantic_item_id 从第" in " ".join(stuck(env))
        sp.handle = real
    cursor = sync(sp.client(), env.w, cursor)
    assert cursor["semantic_item_id"] > used and "lost" not in cursor and stuck(env) == lost(env) == []


@pytest.mark.parametrize("before", [0, 5000])
def test_a_table_with_gaps_that_stood_still_for_a_week_says_what_it_may_have_lost(env, no_jpeg_copies, monkeypatch, before):
    """平常也跳号的表，别的都成、就它从头一轮起停了比 7 天还久：没看过的可能已经删了，按编号说最多丢了几个。
    before：装上搬运器以前那头就删了这么多，不算。"""
    sp = FakeScreenpipe()
    sp.db.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('semantic_items', ?)", (before,))
    big_run(sp, 60)
    refusing(sp, "FROM semantic_items WHERE")
    with monkeypatch.context() as m:
        m.setattr(drain, "date", type("D", (), {"today": staticmethod(lambda: date.today() - timedelta(days=8))}))
        cursor = sync(sp.client(), env.w, {})
    assert cursor["late"]["semantic_item_id"]["down"]["from"] == before + 1
    del sp.handle
    sp.db.execute("DELETE FROM semantic_items WHERE id <= ?", (before + 40,))
    cursor = sync(sp.client(), env.w, saved_cursor(env))
    assert (cursor["lost"]["semantic_item_id"]["n"], cursor["lost"]["semantic_item_id"]["last"]) == (40, before + 40) and stuck(env) == []


def test_the_reason_it_stands_still_is_the_one_of_today(env, no_jpeg_copies, monkeypatch):
    """开机时 Screenpipe 还没起来，后来起来了、可是不认令牌：状态里写的是现在的原因，日子还是停下来的那天。原因没变的不重写。"""
    sp = FakeScreenpipe()
    many(sp, 1, 3)
    with monkeypatch.context() as m:
        m.setattr(screenpipe, "date", type("D", (), {"today": staticmethod(lambda: date(2026, 12, 9))}))
        cursor = unanswered(sp, env, {})
    assert stuck(env) == ["Screenpipe 整个停住了（2026-12-09 起）：ConnectError：没起来"]
    sp.refuse = True
    for _ in range(2):
        with pytest.raises(httpx.HTTPStatusError):
            sync(sp.client(), env.w, cursor)
        cursor = saved_cursor(env)
        assert len(stuck(env)) == 1 and stuck(env)[0].startswith("Screenpipe 整个停住了（2026-12-09 起）：HTTPStatusError") and "没起来" not in stuck(env)[0]
    seen = []
    monkeypatch.setattr(env.w, "upload", lambda *a, **k: seen.append(k))
    with pytest.raises(httpx.HTTPStatusError):
        sync(sp.client(), env.w, cursor)
    assert seen == []


def test_bad_frames_are_tried_again_within_a_time_limit(env, no_jpeg_copies, monkeypatch):
    """没搬成的有很多、每一帧都要等很久：一轮只花那么久再试，新来的照搬；几轮下来每一帧都轮得到。"""
    sp = FakeScreenpipe()
    many(sp, 1, 61)
    sp.broken = contexts(*range(1, 61))
    sync(sp.client(), env.w, {})
    assert len(stuck(env)) == 60
    clock = [0.0]
    monkeypatch.setattr(drain, "time", type("T", (), {"monotonic": staticmethod(lambda: clock[0])}))
    monkeypatch.setattr(sp, "handle", lambda request, real=sp.handle: (
        clock.__setitem__(0, clock[0] + (4 if request.url.path in sp.broken else 0)), real(request))[1])
    tried: set[str] = set()
    for n in range(62, 162):
        many(sp, n, n)
        sp.asked.clear()
        sync(sp.client(), env.w, saved_cursor(env))
        again = sp.broken & set(sp.asked)
        assert 1 <= len(again) <= 6 and n in frame_seqs(env)
        tried |= again
        if tried == sp.broken:
            break
    assert tried == sp.broken


def test_leftover_jpeg_compacted_after_it_failed_is_not_lost(env):
    """补发 JPEG 没搬成，后来压进了 MP4：图随那一段进来，不算丢；文件真没了的才算。"""
    sp = FakeScreenpipe()
    for i in (1, 2, 3, 4):
        sp.add(i, f"2026-12-08T20:{i:02d}:00+00:00", "Code", "a.py", f"第 {i} 帧")
    env.w.upload([], {}, cursors={SOURCE: {"frame_id": 4, "elements_frame_id": 4}})      # 只看补发 JPEG 这一张表
    sp.broken = {"/frames/2", "/frames/3"}
    cursor = sync(sp.client(), env.w, saved_cursor(env))
    assert set(cursor["late"]["jpeg_frame_id"]["stuck"]) == {"2", "3"}
    sp.compact([2])
    (path,) = sp.db.execute("SELECT snapshot_path FROM frames WHERE id = 3").fetchone()
    del sp.files[path]
    sp.broken = set()
    cursor = sync(sp.client(), env.w, saved_cursor(env))
    assert "late" not in cursor and cursor["jpeg_frame_id"] == 4
    assert (cursor["lost"]["jpeg_frame_id"]["n"], cursor["lost"]["jpeg_frame_id"]["last"]) == (1, 3)
    assert set(frame_seqs(env)) == {1, 4} and len(records(env, "screen.video")) == 1


def test_one_table_that_fails_does_not_stop_the_others(env, no_jpeg_copies, caplog):
    """帧的接口整个坏了，或者一张表查不了：别的表照搬，那一张的书签不动，好了接着来。"""
    sp = FakeScreenpipe()
    claude_session(sp)
    sp.broken = {f"/frames/{i}/context" for i in (1, 2, 3)}
    sp.db.execute("ALTER TABLE ui_events RENAME TO ui_events_moved")
    want = dict(elements_frame_id=3, semantic_run_id=2, semantic_item_id=8, display_layout_id=1)
    cursor = sync(sp.client(), env.w, {})
    assert at(bare(cursor), **want) and cursor == saved_cursor(env)
    assert "帧" in caplog.text and "界面事件" in caplog.text
    assert {k: v["down"]["from"] for k, v in cursor["late"].items()} == {"frame_id": 1, "ui_event_id": 1}      # 整张表查不了的也算停住
    assert len(stuck(env)) == 2 and "400" in " ".join(stuck(env))
    sp.broken = set()
    sp.db.execute("ALTER TABLE ui_events_moved RENAME TO ui_events")
    assert at(sync(sp.client(), env.w, saved_cursor(env)), frame_id=3, ui_event_id=2, **want)


def test_text_too_long_for_a_record_comes_in_with_the_rest_in_a_file(env, no_jpeg_copies):
    sp = FakeScreenpipe()
    text = "很长的一页\n" * 60_000                                # 近 1 MB
    sp.add(1, "2026-12-08T20:01:00+00:00", "TextEdit", "稿子", text)
    sp.add(2, "2026-12-08T20:02:00+00:00", "Code", "a.py", "短的")
    sync(sp.client(), env.w, {})
    assert at(sync(sp.client(), env.w, {}), frame_id=2, elements_frame_id=2) and stuck(env) == []
    rec = env.r.get(f"/v1/records/{frame_seqs(env)[1]}")
    assert rec["payload"]["cut"] is True and text.startswith(rec["payload"]["text"]) and len(rec["payload"]["text"]) > 50_000
    assert [b["role"] for b in rec["blobs"]] == ["payload"] and len(rec["versions"]) == 1
    blob = env.http.get(f"/v1/blobs/sha256:{rec['blobs'][0]['sha256']}", headers=env.r.headers)
    whole = json.loads(zstandard.ZstdDecompressor().decompressobj().decompress(blob.content))
    assert whole["text"] == text and whole["screenpipe_frame_id"] == 1
    assert image(env, rec["seq"]).status_code == 404            # 那个文件不是图


def test_nul_in_recognised_text(env):
    """识别出的字里真会有 NUL，数据库存不下：送之前去掉，别的字都在。每张表都一样。"""
    sp = FakeScreenpipe()
    sp.add(1, "2026-12-08T21:00:00+00:00", "Cl\x00aude", "窗口\x00", "CA\x00938")
    sp.add_event("2026-12-08T21:00:05+00:00", "click", element_value="a\x00b", app_name="Claude")
    sp.parse(1, "2026-12-08T21:00:00.300+00:00", "对\x00话", [("[user]", "消\x00息")])
    sp.add_layout("2026-12-08T20:26:24+00:00", "startup", [{"name": "屏\x00幕", "odd": "\ud800"}])
    cursor = sync(sp.client(), env.w, {})
    assert stuck(env) == [] and "late" not in cursor
    assert records(env, "screen.frame")[0]["payload"]["text"] == "CA938"
    assert records(env, "screen.ui_event")[0]["payload"]["element_value"] == "ab"
    assert records(env, "screen.message")[0]["payload"]["body"] == "消息"
    assert records(env, "screen.display_layout")[0]["payload"]["layout"] == [{"name": "屏幕", "odd": "\ufffd"}]


def test_mp4_segments_past_many_failed_ones(env, no_jpeg_copies):
    """连着 100 多个压失败留下的段（没有帧指向它们）后面，写完的那一段照样搬得到。"""
    sp = FakeScreenpipe()
    sp.add(1, "2026-12-08T21:00:10+00:00", "Claude", "Claude", "x")
    sp.db.executemany("INSERT INTO video_chunks (file_path) VALUES (?)", [(f"/x/{i}.mp4",) for i in range(120)])
    assert sync(sp.client(), env.w, {})["video_chunk_id"] == 0
    chunk = sp.compact([1])
    assert sync(sp.client(), env.w, saved_cursor(env))["video_chunk_id"] == chunk == 121


def test_images_that_cannot_be_read(env):
    """图取不到、读不了，字照收。JPEG 文件已经没了（404）：那头没有了，不再要；读不出来的那张记着，再试。"""
    sp = FakeScreenpipe()
    for i in (1, 2, 3):
        sp.add(i, f"2026-12-08T20:{i:02d}:00+00:00", "Code", "a.py", f"第 {i} 帧")
    path = {i: p for i, p in sp.db.execute("SELECT id, snapshot_path FROM frames")}
    del sp.files[path[1]]
    sp.files[path[2]] = b"\xff\xd8 not a jpeg"
    cursor = sync(sp.client(), env.w, {})
    assert set(frame_seqs(env)) == {1, 2, 3}
    assert (cursor["frame_id"], cursor["jpeg_frame_id"]) == (3, 1) and "jpeg_frame_id 2" in stuck(env)[0]
    assert "jpeg_frame_id 丢了 1 个，最后一个是第 1 个" in lost(env)[0]
    assert [r["payload"]["width"] for r in records(env, "screen.frame")] == [None, None, 64]


def recent(sp: FakeScreenpipe, *minutes: int) -> None:
    """第 1、2……帧，几分钟以前截的。"""
    for i, m in enumerate(minutes, 1):
        sp.add(i, (datetime.now(timezone.utc) - timedelta(minutes=m)).isoformat(), "Code", "a.py", f"第 {i} 帧")


def hanging(sp: FakeScreenpipe, *paths: str) -> None:
    """要这几个路径就超时，别的照答。"""
    real = sp.handle

    def handle(request):
        if request.url.path in paths:
            sp.asked.append(request.url.path)
            raise httpx.ReadTimeout("编的：没等到")
        return real(request)
    sp.handle = handle


@pytest.mark.parametrize("how", ["500", "超时"])
def test_image_that_may_still_come_is_waited_for(env, how):
    """图那边回 500、超时，说不准有没有图：这一帧这一轮不搬，记着，下一轮再试，不当成“没有图”。别的帧照搬。"""
    sp = FakeScreenpipe()
    recent(sp, 30, 20, 10)
    real = sp.handle
    if how == "500":
        sp.broken = {"/frames/2"}
    else:
        hanging(sp, "/frames/2")
    cursor = sync(sp.client(), env.w, {})
    assert set(frame_seqs(env)) == {1, 3} and cursor["frame_id"] == 1
    assert "frame_id 2：" in stuck(env)[0] and ("500" if how == "500" else "ReadTimeout") in stuck(env)[0]
    sp.broken, sp.handle = set(), real
    assert at(sync(sp.client(), env.w, saved_cursor(env)), frame_id=3, elements_frame_id=3) and stuck(env) == []
    assert [r["payload"]["width"] for r in records(env, "screen.frame")] == [64] * 3


@pytest.mark.parametrize("trouble", [subprocess.CalledProcessError(-9, "ffprobe"), subprocess.TimeoutExpired("ffprobe", 60)])
def test_a_killed_ffprobe_is_not_a_missing_image(env, no_jpeg_copies, monkeypatch, trouble):
    """读 MP4 宽高的 ffprobe 被杀掉、超时：不是没有图，这一帧下一轮再试。"""
    sp = FakeScreenpipe()
    recent(sp, 30, 20)
    sp.compact([1])

    def stopped(mp4):
        raise trouble
    with monkeypatch.context() as m:
        m.setattr(screenpipe.video, "size", stopped)
        sync(sp.client(), env.w, {})
    assert set(frame_seqs(env)) == {2} and type(trouble).__name__ in stuck(env)[0]
    sync(sp.client(), env.w, saved_cursor(env))
    assert set(frame_seqs(env)) == {1, 2} and stuck(env) == []
    assert [r["payload"]["width"] for r in records(env, "screen.frame")] == [64] * 2


@pytest.mark.parametrize("how", ["500", "超时"])
def test_image_that_never_came_does_not_hold_the_text(env, how):
    """截下 70 分钟以后还是 500、超时：不再等，只搬它的字。"""
    sp = FakeScreenpipe()
    recent(sp, 75, 60)
    if how == "500":
        sp.broken = {"/frames/1", "/frames/2"}
    else:
        hanging(sp, "/frames/1", "/frames/2")
    cursor = sync(sp.client(), env.w, {})
    assert set(frame_seqs(env)) == {1} and records(env, "screen.frame")[0]["payload"]["width"] is None
    assert set(cursor["late"]["frame_id"]["stuck"]) == {"2"}


@pytest.mark.parametrize("later", [0, 1])
def test_screenpipe_going_away_is_not_a_missing_image(env, later):
    """取一帧旧的图的时候 Screenpipe 整个断了（当时就断，或者隔 later 次请求）：这一轮到此为止，不把这一帧记成没有图。"""
    sp = FakeScreenpipe()
    recent(sp, 200)
    sp.broken = {"/frames/1"}
    real = sp.handle

    left = [None]

    def handle(request):
        if request.url.path == "/frames/1" and left[0] is None:
            left[0] = later
            if later:
                return real(request)
        if left[0] == 0:
            raise httpx.ConnectError("Screenpipe 断了")
        if left[0]:
            left[0] -= 1
        return real(request)
    sp.handle = handle
    with pytest.raises(httpx.ConnectError):
        sync(sp.client(), env.w, {})
    assert env.scalar("SELECT count(*) FROM records") == 0


def test_what_says_for_sure_there_is_no_image(env, no_jpeg_copies):
    """扣下了截图、文件没了（404）、文件头读不懂、MP4 读不了：就是没有图，马上搬字，不等。"""
    sp = FakeScreenpipe()
    recent(sp, 30, 25, 20, 15, 14)
    path = {i: p for i, p in sp.db.execute("SELECT id, snapshot_path FROM frames")}
    sp.db.execute("UPDATE frames SET snapshot_path = NULL WHERE id = 1")
    del sp.files[path[2]]
    sp.files[path[3]] = b"\xff\xd8 not a jpeg"
    chunk = sp.new_chunk(b"not a video")
    sp.db.execute("UPDATE frames SET snapshot_path = NULL, video_chunk_id = ? WHERE id = 4", (chunk,))
    cursor = sync(sp.client(), env.w, {})
    assert cursor["frame_id"] == 5 and [r["payload"]["width"] for r in records(env, "screen.frame")] == [None] * 4 + [64]


def test_frame_compacted_between_the_list_and_the_image(env, no_jpeg_copies):
    """列出来的时候还是 JPEG，去取的时候刚压进 MP4、JPEG 删了：宽高改从 MP4 读。"""
    sp = FakeScreenpipe()
    sp.add(1, "2026-12-08T20:01:00+00:00", "Code", "a.py", "x")
    sp.before["/frames/1"] = lambda: sp.compact([1])
    sync(sp.client(), env.w, {})
    assert records(env, "screen.frame")[0]["payload"]["width"] == 64 and stuck(env) == []


def new_library(env, old: FakeScreenpipe, new: FakeScreenpipe) -> dict:
    """搬完旧库以后 Screenpipe 换了新库，再搬一轮。返回新书签。"""
    sync(old.client(), env.w, {})
    assert saved_cursor(env)["library"] == old.born
    return sync(new.client(), env.w, saved_cursor(env))


def test_new_library_that_has_caught_up_with_the_bookmark(env, no_jpeg_copies, caplog):
    """搬运器停着的时候 Screenpipe 换了库，新库的编号已经超过书签：照样认得出，开头那些行一行不少。"""
    old, new = FakeScreenpipe(), FakeScreenpipe(born="2026-12-09T20:00:00+00:00")
    for i in range(1, 6):
        old.add(i, f"2026-12-08T20:{i:02d}:00+00:00", "Code", "a.py", f"旧库第 {i} 帧")
    old.add_event("2026-12-08T20:05:00+00:00", "click")
    old.broken = {"/frames/2/context"}
    for i in range(1, 9):
        new.add(i, f"2026-12-09T20:{i:02d}:00+00:00", "Code", "a.py", f"新库第 {i} 帧")
        new.add_event(f"2026-12-09T20:{i:02d}:00+00:00", "click")
    cursor = new_library(env, old, new)
    assert at(bare(cursor), frame_id=8, elements_frame_id=8, ui_event_id=8) and cursor == saved_cursor(env)
    assert cursor["library"] == new.born and "late" not in cursor
    assert (cursor["lost"]["frame_id"]["n"], cursor["lost"]["frame_id"]["last"]) == (1, 2)      # 旧库里还没搬成的那一帧，再也搬不成了
    texts = [r["payload"]["text"] for r in records(env, "screen.frame")]
    assert [t for t in texts if "新库" in t] == [f"新库第 {i} 帧" for i in range(1, 9)]
    assert len(records(env, "screen.ui_event")) == 9 and stuck(env) == [] and "换了" in caplog.text


def test_new_library_where_only_one_table_is_behind(env, no_jpeg_copies):
    """新库的帧已经超过书签，界面事件的编号还比书签小：每张表都从头搬。"""
    old, new = FakeScreenpipe(), FakeScreenpipe(born="2026-12-09T20:00:00+00:00")
    old.add(1, "2026-12-08T20:01:00+00:00", "Code", "a.py", "旧")
    for i in range(50):
        old.add_event(f"2026-12-08T20:05:{i:02d}+00:00", "click")
    for i in range(1, 4):
        new.add(i, f"2026-12-09T20:{i:02d}:00+00:00", "Code", "a.py", f"新库第 {i} 帧")
    for i in range(20):
        new.add_event(f"2026-12-09T20:05:{i:02d}+00:00", "click")
    assert at(new_library(env, old, new), frame_id=3, elements_frame_id=3, ui_event_id=20)
    assert len(records(env, "screen.frame")) == 4 and len(records(env, "screen.ui_event")) == 70


def test_new_library_reuses_segment_numbers(env, no_jpeg_copies):
    """新旧两个库都有第 1 段 MP4，画面大小不一样：宽高从新的那一段读。"""
    old, new = FakeScreenpipe(), FakeScreenpipe(born="2026-12-09T20:00:00+00:00")
    old.add(1, "2026-12-08T20:01:00+00:00", "Code", "a.py", "旧")
    new.add(1, "2026-12-09T20:01:00+00:00", "Code", "a.py", "新")
    for sp in (old, new):
        sp.compact([1])
    (path,) = new.db.execute("SELECT file_path FROM video_chunks").fetchone()
    new.files[path] = ffmpeg(["-f", "lavfi", "-i", "color=c=red:s=128x96", "-frames:v", "1", "-vcodec", "libx264",
                              "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "pipe:1"])
    now = {"sp": old}                                  # 常驻的搬运器一直用同一个连接
    client = httpx.Client(base_url="http://127.0.0.1:3030", headers={"Authorization": "Bearer sp-token"},
                          transport=httpx.MockTransport(lambda r: now["sp"].handle(r)))
    sync(client, env.w, {})
    now["sp"] = new
    sync(client, env.w, saved_cursor(env))
    assert [(r["payload"]["text"], r["payload"]["width"]) for r in records(env, "screen.frame")] == [("旧", 64), ("新", 128)]


def test_bookmark_from_before_libraries_were_noted(env, no_jpeg_copies):
    """书签里还没记是哪个库的：记下现在这个，马上存；不从头搬。"""
    sp = FakeScreenpipe()
    for i in (1, 2, 3):
        sp.add(i, f"2026-12-08T20:{i:02d}:00+00:00", "Code", "a.py", f"第 {i} 帧")
    env.w.upload([], {}, cursors={SOURCE: {k: 3 if "frame" in k else 0 for k in CURSOR}})
    sync(sp.client(), env.w, saved_cursor(env))
    assert saved_cursor(env)["library"] == sp.born and records(env, "screen.frame") == []
    sp.add(4, "2026-12-08T20:04:00+00:00", "Code", "a.py", "第 4 帧")
    sync(sp.client(), env.w, saved_cursor(env))
    assert set(frame_seqs(env)) == {4}


def test_newest_rows_deleted_is_not_a_new_library(env, no_jpeg_copies, caplog):
    """用户按时间删掉了最近的一段：最大的编号比书签小，库没换，不从头搬。编号不会重用，新来的照搬。"""
    sp = FakeScreenpipe()
    for i in range(1, 6):
        sp.add(i, f"2026-12-08T20:{i:02d}:00+00:00", "Code", "a.py", f"第 {i} 帧")
    sync(sp.client(), env.w, {})
    sp.db.execute("DELETE FROM frames WHERE id > 2")
    sp.asked.clear()
    assert at(sync(sp.client(), env.w, saved_cursor(env)), frame_id=5, elements_frame_id=5)
    assert not [p for p in sp.asked if p.startswith("/frames")] and "从头" not in caplog.text
    sp.add(6, "2026-12-08T20:06:00+00:00", "Code", "a.py", "第 6 帧")
    assert at(sync(sp.client(), env.w, saved_cursor(env)), frame_id=6, elements_frame_id=6)


@pytest.mark.parametrize("broken", ["DELETE FROM _sqlx_migrations", "DROP TABLE _sqlx_migrations"])
def test_library_that_cannot_be_told_moves_nothing(env, no_jpeg_copies, monkeypatch, caplog, broken):
    """问不出是哪个库：这一轮不搬、不猜，循环不停；问得出了从原来的书签接着搬。"""
    sp = FakeScreenpipe()
    sp.add(1, "2026-12-08T20:01:00+00:00", "Code", "a.py", "第 1 帧")
    sync(sp.client(), env.w, {})
    sp.add(2, "2026-12-08T20:02:00+00:00", "Code", "a.py", "第 2 帧")
    sp.db.execute(broken)

    def back():
        assert set(frame_seqs(env)) == {1} and "哪天建的" in caplog.text
        assert len(stuck(env)) == 1 and "Screenpipe 整个停住了（" in stuck(env)[0] and "哪天建的" in stuck(env)[0]
        sp.db.execute("CREATE TABLE IF NOT EXISTS _sqlx_migrations (version INTEGER PRIMARY KEY, installed_on TIMESTAMP)")
        sp.db.execute("INSERT INTO _sqlx_migrations VALUES (1, ?)", (sp.born,))
    loop(monkeypatch, sp.client(), env.w, lambda: None, back)
    assert at(saved_cursor(env), frame_id=2, elements_frame_id=2) and set(frame_seqs(env)) == {1, 2}


# ───────────── 常驻的循环 ─────────────

class Stop(Exception):
    pass


def loop(monkeypatch, sp: httpx.Client, client, *between) -> None:
    """跑几轮常驻的循环：每一轮睡之前调 between[第几轮]，调完最后一个就停。"""
    left = list(between)

    def sleep(_s):
        if not left:
            raise Stop
        left.pop(0)()

    monkeypatch.setattr(screenpipe.time, "sleep", sleep)
    with pytest.raises(Stop):
        screenpipe.run(sp, client)


class Broken:
    """总账那头：依次抛这些错（每次上传一个），抛完就正常。"""

    def __init__(self, inner, *errors):
        self.inner, self.errors, self.exchange = inner, list(errors), inner.exchange

    def upload(self, *a, **kw):
        if self.errors:
            raise self.errors.pop(0)
        return self.inner.upload(*a, **kw)


def test_loop_survives_both_sides_going_away(env, no_jpeg_copies, monkeypatch):
    sp = FakeScreenpipe()
    claude_session(sp)
    sp.fail = [httpx.ReadTimeout("超时"), httpx.ConnectError("没起来"), 503]       # Screenpipe 那头
    server = Broken(env.w, *[httpx.ConnectError("断了")] * 4, *[UploadError(503, "忙")] * 4)
    loop(monkeypatch, sp.client(), server, *[lambda: None] * 12)
    assert at(saved_cursor(env), frame_id=3, elements_frame_id=3, ui_event_id=2, semantic_run_id=2, semantic_item_id=8,
              display_layout_id=1)
    assert sp.fail == [] and server.errors == []


def test_round_ends_as_soon_as_either_side_is_gone(env, no_jpeg_copies):
    """半路断了：这一轮到此为止，不拿剩下的表一张一张去等超时。"""
    sp = FakeScreenpipe()
    claude_session(sp)
    server = Broken(env.w, *[httpx.ConnectError("服务器断了")] * 99)
    server.exchange = lambda sources: server.upload()
    with pytest.raises(httpx.ConnectError, match="服务器"):
        sync(sp.client(), server, {})
    assert len(server.errors) > 90
    sp.before["/frames/1/context"] = lambda: sp.fail.extend([httpx.ConnectError("Screenpipe 断了")] * 99)
    with pytest.raises(httpx.ConnectError, match="Screenpipe"):
        sync(sp.client(), env.w, {})
    assert len(sp.fail) > 90 and env.scalar("SELECT count(*) FROM records") == 0


def test_loop_stops_when_a_token_is_wrong(env, monkeypatch):
    """令牌不对，等多久都一样：说出来、退出，不装作在收。"""
    sp = FakeScreenpipe()
    sp.add(1, "2026-12-08T20:01:00+00:00", "Code", "a.py", "x")
    monkeypatch.setattr(screenpipe.time, "sleep", lambda s: pytest.fail("还在等"))
    with pytest.raises(UploadError, match="401"):
        screenpipe.run(sp.client(), Client(token="lh_wrong", http=env.http))
    sp.refuse = True
    with pytest.raises(httpx.HTTPStatusError, match="401"):
        screenpipe.run(sp.client(), env.w)


@pytest.mark.parametrize("activity,effect", [("retain", "deny"), ("access", "revoke")])
def test_loop_stops_at_a_withheld_bookmark_and_continues_there(env, no_jpeg_copies, monkeypatch, activity, effect):
    """书签不给看不是从没收到过：不从头搬，一批都不送，说出来、退出。准了以后从存着的那一行接着搬。"""
    sp = FakeScreenpipe()
    sp.add(1, "2026-12-08T20:01:00+00:00", "Code", "a.py", "x")
    loop(monkeypatch, sp.client(), env.w)
    sp.add(2, "2026-12-08T20:02:00+00:00", "Code", "a.py", "y")
    kept = lambda: env.scalar("SELECT to_jsonb(s) FROM sources s WHERE source_id = %s", SOURCE)
    before, party = kept(), "this-machine" if activity == "retain" else env.scalar("SELECT device_id FROM devices WHERE name = '测试设备'")

    def decide(what: str) -> None:
        with env.pool.connection() as conn:
            authorization.decide(conn, SOURCE, activity, party, what)
    decide(effect)
    with monkeypatch.context() as m:
        m.setattr(screenpipe.time, "sleep", lambda s: pytest.fail("还在等"))
        m.setattr(env.w, "upload", lambda *a, **kw: pytest.fail("还在送"))
        with pytest.raises(UploadError, match="not_authorized"):
            screenpipe.run(sp.client(), env.w)
    assert kept() == before
    decide("allow")
    assert saved_cursor(env) == before["cursor"]
    loop(monkeypatch, sp.client(), env.w)
    assert at(saved_cursor(env), frame_id=2, elements_frame_id=2) and len(records(env, "screen.frame")) == 2


# ───────────── 测试窗口 ─────────────

def test_the_app_tried_against_made_up_data_is_a_test_window():
    """测试构建的那份 Mac 版（它的 bundle id 找到的是联调入口的套接字）叫 local-helper-test；装着用的那份不叫。"""
    root = Path(__file__).resolve().parent.parent
    (bundle,) = set(re.findall(r'"(bid\.[a-z.]+)" / "pair\.sock"', (root / "tests/e2e_entry.py").read_text()))
    config = dict(re.findall(r"^(LH_\S+) = (.+)$", (root / "app/Config/App.xcconfig").read_text(), re.M))
    assert config["LH_BUNDLE_ID[config=Debug]"] == bundle != config["LH_BUNDLE_ID"]
    assert config["LH_TEST_NAME"] == screenpipe.TEST_APP
    mac = (root / "app/project.yml").read_text().split("  Secretary-macOS:\n")[1]
    base, debug, release = re.split(r"\n {8}(?:Debug|Release):\n", mac)
    names = [dict(re.findall(r"(PRODUCT_NAME|CFBundleDisplayName): (.+)", part)) for part in (base, debug, release)]
    assert names == [{"PRODUCT_NAME": "Secretary"}, {"PRODUCT_NAME": "$(LH_TEST_NAME)", "CFBundleDisplayName": "$(LH_TEST_NAME)"}, {}]


def test_the_test_window_never_enters_the_ledger(env, no_jpeg_copies):
    """秘书办事的考卷用的窗口叫 local-helper-test，不是他的事：帧、元素、事件、解析、图，一样都不进总账。书签照走。"""
    sp = FakeScreenpipe()
    test = screenpipe.TEST_APP
    assert test == "local-helper-test"
    for i, (app, color) in enumerate((("Claude", "red"), (test, "lime"), ("Claude", "blue"), (test, "lime"), (test, "lime")), 1):
        sp.add(i, f"2026-12-08T21:00:{i * 10:02d}+00:00", app, "编的签证表" if app == test else "我的", f"{app} 第 {i} 帧",
               color=color)
        sp.add_elements(i, [("ocr", "block", f"元素 {app}")])
        sp.add_event(f"2026-12-08T21:00:{i * 10:02d}.5+00:00", "click", app_name=None if i == 4 else app, frame_id=i)
    sp.parse(1, "2026-12-08T21:00:10.300+00:00", "我的对话", [("[user]", "我说的")])
    sp.parse(2, "2026-12-08T21:00:20.300+00:00", "编的对话", [("[user]", "编的话")])
    sp.compact([1, 2, 3])
    last = sp.compact([4, 5])                                    # 整段都是测试窗口
    want = dict(frame_id=5, elements_frame_id=5, ui_event_id=5, semantic_run_id=2, semantic_item_id=4, video_chunk_id=last)
    assert at(sync(sp.client(), env.w, {}), **want) and at(saved_cursor(env), **want)

    kinds = {k: len(records(env, k)) for k in ("screen.frame", "screen.elements", "screen.ui_event", "screen.semantic_run",
                                               "screen.message", "screen.conversation", "screen.video")}
    assert kinds == {"screen.frame": 2, "screen.elements": 2, "screen.ui_event": 2, "screen.semantic_run": 1,
                     "screen.message": 1, "screen.conversation": 1, "screen.video": 1}
    with env.pool.connection() as conn:
        everything = " ".join(str(r) for r in conn.execute("SELECT payload FROM records"))
        blobs = [r["sha256"] for r in conn.execute("SELECT sha256 FROM blobs")]
    assert test not in everything and "编的" not in everything
    assert len(blobs) == 3                                       # 两帧的元素、一段 MP4
    v = env.r.get(f"/v1/records/{records(env, 'screen.video')[0]['seq']}")
    assert [(f["screenpipe_frame_id"], f["offset_index"]) for f in v["payload"]["frames"]] == [(1, 0), (3, 2)]
    mp4 = env.http.get(f"/v1/blobs/sha256:{v['blobs'][0]['sha256']}", headers=env.r.headers).content
    assert looks(frame_jpeg(mp4, 0), "red") and looks(frame_jpeg(mp4, 2), "blue")
    assert max(rgb(frame_jpeg(mp4, 1))) < 20                     # 那一帧是黑的

    # 对账不把它们算成缺；再跑一遍，换了黑帧的那一段也还是同一条
    env.project()
    with env.pool.connection() as conn:
        assert [i for i in check(sp.client(), conn) if i["missing_count"]] == []
    n = env.scalar("SELECT count(*) FROM records")
    sync(sp.client(), env.w, {})
    assert env.scalar("SELECT count(*) FROM records") == n


@pytest.mark.parametrize("own", [("local-helper-test", None), (None, "/编的/local-helper-test.app/Contents/MacOS/local-helper-test")])
def test_a_run_that_says_itself_it_is_the_test_window(env, no_jpeg_copies, own):
    """解析对上的帧已经不在了：看解析自己写着的 App、程序文件。是测试窗口就丢，连它的条目；对账也不算缺。"""
    sp = FakeScreenpipe()
    sp.add(1, "2026-12-08T21:00:10+00:00", screenpipe.TEST_APP, "编的签证表", "编的")
    run = sp.parse(1, "2026-12-08T21:00:10.300+00:00", "编的对话", [("[user]", "编的话")])
    sp.db.execute("UPDATE semantic_runs SET app_id = ?, app_executable = ? WHERE id = ?", (*own, run))
    sp.add(2, "2026-12-08T21:00:20+00:00", "Claude", "我的", "我的")
    mine = sp.parse(2, "2026-12-08T21:00:20.300+00:00", "我的对话", [("[user]", "我说的")])
    sp.db.execute("UPDATE semantic_runs SET app_id = NULL, app_executable = '/Applications/Claude.app/Contents/MacOS/Claude'"
                  " WHERE id = ?", (mine,))
    sp.db.execute("DELETE FROM frames")
    assert at(sync(sp.client(), env.w, {}), semantic_run_id=2, semantic_item_id=4)
    assert {k: len(records(env, k)) for k in ("screen.semantic_run", "screen.message", "screen.conversation")} == \
        {"screen.semantic_run": 1, "screen.message": 1, "screen.conversation": 1}
    assert [r["payload"]["body"] for r in records(env, "screen.message")] == ["我说的"]
    assert "app_executable" not in records(env, "screen.message")[0]["payload"]
    with env.pool.connection() as conn:
        assert [i for i in check(sp.client(), conn) if i["missing_count"]] == []


def test_events_that_do_not_say_whose_they_are(env, no_jpeg_copies):
    """事件没写 App、也没对上帧：它以前一分钟内最近的一帧是测试窗口就丢；别的照搬。时间的写法不止一种，照样比得出先后。"""
    sp = FakeScreenpipe()
    test = screenpipe.TEST_APP
    sp.add(1, "2026-12-08T21:00:00+00:00", "Claude", "我的", "x")
    sp.add(2, "2026-12-08T21:05:00.123456+00:00", test, "编的", "x")
    sp.add(3, "2026-12-08 21:10:00+00:00", test, "编的", "x")
    sp.add(4, "2026-12-08T21:10:20Z", "Claude", "我的", "x")
    sp.add(5, "2026-12-08T21:20:00+00:00", None, None, "x")

    def scroll(ts, **cols):
        return sp.add_event(ts, "scroll", app_name=None, **cols)
    keep = [scroll("2026-12-08T21:00:05+00:00"),                      # 最近的是我的
            scroll("2026-12-08T21:04:59+00:00"),                      # 测试窗口在它后面才出现
            scroll("2026-12-08T21:06:01+00:00"),                      # 测试窗口在一分钟以前
            scroll("2026-12-08T21:10:30.500Z"),                       # 一分钟内有测试窗口，但最近的是我的
            scroll("2026-12-08T21:20:10+00:00"),                      # 最近的那一帧也没写 App
            scroll("2026-12-08T21:20:20+00:00", frame_id=5)]          # 对上的那一帧没写 App
    drop = [scroll("2026-12-08T21:05:00.200+00:00"), scroll("2026-12-08T21:06:00+00:00"), scroll("2026-12-08 21:10:10+00:00"),
            scroll("2026-12-08T21:10:19.999Z")]
    # 写了 App 的照写的算，不看旁边的帧
    keep.append(sp.add_event("2026-12-08T21:05:10+00:00", "click", app_name="Claude"))
    assert at(sync(sp.client(), env.w, {}), frame_id=5, elements_frame_id=5, ui_event_id=len(keep) + len(drop))
    assert {r["payload"]["id"] for r in records(env, "screen.ui_event")} == set(keep)
    with env.pool.connection() as conn:
        assert [i for i in check(sp.client(), conn) if i["missing_count"]] == []


OWN = [("秘书", "秘书"), ("Secretary", None), ("终端", "关于我 — vim — 120×40"), ("Obsidian", "关于我 - 我的库 - Obsidian v1.9"), ("Code", "● 我的习惯.md — docs — Visual Studio Code"), ("Obsidian", "2026-12-20 - 我的库 - Obsidian v1.9"), ("Typora", "2026-12-20.md – 总结")]


@pytest.mark.parametrize("app, window", OWN)
def test_its_own_windows_never_enter_the_ledger(env, no_jpeg_copies, app, window):
    """秘书自己的窗口（秘书 App、开着它自己的文件的窗口）上是他问的、它答的、写给它的原话，总账里已经有：帧、元素、事件、解析、图都不搬，混在一段里的那几帧是黑的。
    同一个终端 App 别的窗口照搬。对账不算缺。"""
    sp = FakeScreenpipe()
    for i, (a, w, color) in enumerate((("终端", "zsh", "red"), (app, window, "lime"), ("终端", "zsh", "blue")), 1):
        sp.add(i, f"2026-12-08T21:00:{i * 10:02d}+00:00", a, w, "别告诉别人" if i == 2 else f"第 {i} 帧", color=color)
        sp.add_elements(i, [("ocr", "block", "别告诉别人" if i == 2 else "元素")])
        sp.add_event(f"2026-12-08T21:00:{i * 10:02d}.5+00:00", "click", app_name=a, frame_id=i)
    sp.parse(2, "2026-12-08T21:00:20.300+00:00", "别告诉别人", [("[user]", "别告诉别人")])
    sp.compact([1, 2, 3])
    sync(sp.client(), env.w, {})
    kinds = ("screen.frame", "screen.elements", "screen.ui_event", "screen.semantic_run", "screen.message", "screen.conversation", "screen.video")
    assert [len(records(env, k)) for k in kinds] == [2, 2, 2, 0, 0, 0, 1]
    with env.pool.connection() as conn:
        assert "别告诉" not in " ".join(str(r) for r in conn.execute("SELECT payload FROM records"))
    v = env.r.get(f"/v1/records/{records(env, 'screen.video')[0]['seq']}")
    assert [f["screenpipe_frame_id"] for f in v["payload"]["frames"]] == [1, 3]
    mp4 = env.http.get(f"/v1/blobs/sha256:{v['blobs'][0]['sha256']}", headers=env.r.headers).content
    assert looks(frame_jpeg(mp4, 0), "red") and max(rgb(frame_jpeg(mp4, 1))) < 20 and looks(frame_jpeg(mp4, 2), "blue")
    env.project()
    with env.pool.connection() as conn:
        assert [i for i in check(sp.client(), conn) if i["missing_count"]] == []


@pytest.mark.parametrize("app, window", [("Obsidian", "欧路词典 - 我的库 - Obsidian v1.9"), ("Safari", "我的习惯养成 | 豆瓣"), ("Obsidian", "电影笔记 - 关于我 - Obsidian v1.9"), ("Numbers", "2026-12-20 - 账单"),
                                         ("终端", "local-helper — Qwen - local-helper — 120×40"), ("终端", "errand — Qwen - errand — 120×40"), ("终端", "local-helper-do")])
def test_windows_that_only_look_like_its_own_are_kept(env, no_jpeg_copies, app, window):
    """名字里带着那几个字的、别处的日期、本机 Qwen Code 的终端（./ask、./do）：照搬。"""
    sp = FakeScreenpipe()
    sp.add(1, "2026-12-08T21:00:10+00:00", app, window, "照搬的")
    sync(sp.client(), env.w, {})
    assert [r["payload"]["window"] for r in records(env, "screen.frame")] == [window]


def test_events_in_a_terminal_go_by_its_title(env, no_jpeg_copies):
    """事件写了 App 是终端：窗口照它自己写的标题算；没写的，照它对上的那一帧，再照一分钟内最近的、同一个 App 的那一帧。"""
    sp = FakeScreenpipe()
    sp.add(1, "2026-12-08T21:00:00+00:00", "终端", "关于我 — vim", "x")
    sp.add(2, "2026-12-08T21:05:00+00:00", "终端", "zsh", "x")

    def click(ts, app="终端", **cols):
        return sp.add_event(ts, "click", app_name=app, **cols)
    drop = [click("2026-12-08T21:00:05+00:00"), click("2026-12-08T21:00:06+00:00", None), click("2026-12-08T21:05:06+00:00", frame_id=1),
            click("2026-12-08T21:05:07+00:00", window_title="关于我 — vim")]
    keep = [click("2026-12-08T21:05:05+00:00"), click("2026-12-08T21:00:07+00:00", window_title="zsh"), click("2026-12-08T21:00:08+00:00", frame_id=2),
            click("2026-12-08T21:00:09+00:00", "Claude"), click("2026-12-08T21:03:00+00:00")]
    assert at(sync(sp.client(), env.w, {}), frame_id=2, elements_frame_id=2, ui_event_id=len(drop) + len(keep))
    assert {r["payload"]["id"] for r in records(env, "screen.ui_event")} == set(keep)
    with env.pool.connection() as conn:
        assert [i for i in check(sp.client(), conn) if i["missing_count"]] == []


def test_leftover_jpegs_of_the_test_window_stay_out(env):
    sp = FakeScreenpipe()
    sp.add(1, "2026-12-08T21:00:00+00:00", screenpipe.TEST_APP, "编的", "编的")
    assert at(sync(sp.client(), env.w, {}), frame_id=1, elements_frame_id=1, jpeg_frame_id=1)
    assert env.scalar("SELECT count(*) FROM records") == 0 and env.scalar("SELECT count(*) FROM blobs") == 0


# ───────────── 不走代理 ─────────────

def test_screen_text_never_goes_through_a_proxy(env, no_jpeg_copies, monkeypatch):
    """电脑上开了代理（环境变量或者系统设置），连本机的 Screenpipe 也不经过它：屏幕上的字一个都不给代理程序。"""
    sp = FakeScreenpipe()
    sp.add(1, "2026-12-08T20:01:00+00:00", "WeChat", "小王", "航班 CA938")
    seen: list[str] = []

    def serve(answer) -> str:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                r = answer(httpx.Request(self.command, f"http://127.0.0.1{self.path}" if self.path[0] == "/" else self.path,
                                         headers=dict(self.headers), content=body))
                self.send_response(r.status_code)
                self.send_header("Content-Length", str(len(r.content)))
                self.end_headers()
                self.wfile.write(r.content)
            do_POST = do_GET

            def log_message(self, *a):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}"

    servers: list = []
    lock = threading.Lock()

    def real(request):
        with lock:
            return sp.handle(request)

    def proxy(request):
        seen.append(str(request.url))
        return httpx.Response(502)

    monkeypatch.setenv("SCREENPIPE_URL", serve(real))
    monkeypatch.setenv("SCREENPIPE_TOKEN", "sp-token")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, url := (servers[1:] and f"http://127.0.0.1:{servers[1].server_port}" or serve(proxy)))
        monkeypatch.setenv(name.lower(), url)
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    try:
        assert httpx.get("http://127.0.0.1:9/x").status_code == 502 and len(seen) == 1     # 代理真的起作用
        with screenpipe.connect() as local:
            sync(local, env.w, {})
        assert len(records(env, "screen.frame")) == 1 and len(seen) == 1
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
