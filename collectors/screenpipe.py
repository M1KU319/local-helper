"""Screenpipe 搬运器：把 Screenpipe 记下的屏幕帧和它压好的 MP4 段原样搬进 local-helper。

  python -m collectors.screenpipe

环境变量：
  LOCAL_HELPER_URL、LOCAL_HELPER_TOKEN   服务器地址和一个有 write 权限的令牌
  SCREENPIPE_TOKEN                       Screenpipe 本机接口的令牌（`screenpipe auth token` 打出来的）
  SCREENPIPE_URL                         Screenpipe 本机接口，默认 http://127.0.0.1:3030

截图、比较、识别文字、把截图压成 MP4 全是 Screenpipe 做的。这里每 30 秒搬两样东西（格式见 docs/screen-capture.md）：
  · 新帧 → screen.frame：时间（带这台 Mac 当时的时区）、App、窗口、网址、文字、截图的宽高。不带图。
  · 压好的 MP4 段 → screen.video：MP4 文件，Screenpipe 给这一段的全部字段，段里每一帧是 MP4 的第几帧。
“搬到哪一帧、哪一段了”的书签（Screenpipe 的帧编号和段编号）由服务器保管，和这批记录同时生效。
"""

from __future__ import annotations

import functools
import hashlib
import logging
import os
import sys
import time
from datetime import datetime, timezone

import httpx

from local_helper import video
from local_helper.client import Client, UploadError

log = logging.getLogger("collectors.screenpipe")
SOURCE = "mac:screen"
CHUNK = 20          # 一批最多几帧
VIDEOS = 5          # 一批最多几个 MP4 段（一段最多 100 帧，约 5 MB）
POLL_SECONDS = 30
SOF = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}   # JPEG 里写着宽高的段


def jpeg_size(jpeg: bytes) -> tuple[int, int]:
    """JPEG 的（宽，高），从第一个 SOF 段里读。"""
    i = 2
    while jpeg[i + 1] not in SOF:
        i += 2 + int.from_bytes(jpeg[i + 2:i + 4])
    return int.from_bytes(jpeg[i + 7:i + 9]), int.from_bytes(jpeg[i + 5:i + 7])


def raw_sql(sp: httpx.Client, sql: str) -> list[dict]:
    r = sp.post("/raw_sql", json={"query": sql})
    r.raise_for_status()
    return r.json()


def get(sp: httpx.Client, path: str) -> httpx.Response:
    r = sp.get(path)
    r.raise_for_status()
    return r


def t_ms(row: dict) -> int:
    return int(datetime.fromisoformat(row["timestamp"]).timestamp() * 1000)


def frame_ext_id(row: dict) -> str:
    """一帧的 ext_id：显示器-毫秒时间。screen.frame 和 screen.video 里的帧都用它对上。"""
    return f"{row['device_name']}-{t_ms(row)}"


def new_frames(sp: httpx.Client, after: int) -> list[dict]:
    """编号大于 after 的帧，按编号从小到大，一次最多 CHUNK 帧。"""
    return raw_sql(sp, "SELECT id, timestamp, app_name, window_name, browser_url, device_name, text_source,"
                       " capture_trigger, snapshot_path, video_chunk_id"
                       f" FROM frames WHERE id > {int(after)} ORDER BY id LIMIT {CHUNK}")


def tz_offset_min(ms: int) -> int:
    """那一刻这台 Mac 的时区比 UTC 早几分钟（每小时、每天的总结按它切本地的小时和天）。"""
    return int(datetime.fromtimestamp(ms / 1000, timezone.utc).astimezone().utcoffset().total_seconds() // 60)


def frame_record(row: dict, text: str | None, size: tuple[int, int] | None) -> dict:
    """Screenpipe 的一帧 → 一条 screen.frame 记录。不带图（图以后随 MP4 段进来）。"""
    width, height = size or (None, None)
    return {
        "source": SOURCE, "kind": "screen.frame", "ext_id": frame_ext_id(row), "t_event_ms": t_ms(row),
        "tz_offset_min": tz_offset_min(t_ms(row)),
        "payload": {"app": row["app_name"], "window": row["window_name"], "url": row["browser_url"],
                    "text": text, "text_source": row["text_source"], "display": row["device_name"],
                    "trigger": row["capture_trigger"], "screenpipe_frame_id": row["id"],
                    "width": width, "height": height},
    }


@functools.lru_cache(maxsize=4)
def mp4_size(sp: httpx.Client, chunk_id: int) -> tuple[int, int]:
    return video.size(get(sp, f"/frames/preview-media/{chunk_id}").content)


def image_size(sp: httpx.Client, row: dict) -> tuple[int, int] | None:
    """截图的（宽，高）。还是 JPEG（snapshot_path）：从 Screenpipe 取来读文件头。
    已经压进 MP4（搬运器停过 10 分钟以上，或者从头再搬）：读 MP4 的宽高。不向 Screenpipe 要这一帧的图：
    它从 MP4 取帧要用 ffmpeg 的 -vsync，Homebrew 的 ffmpeg 没有这个参数。
    Screenpipe 扣下了截图（设了不录的窗口）：两样都空，None。"""
    if row["snapshot_path"]:
        return jpeg_size(get(sp, f"/frames/{row['id']}").content)
    if row["video_chunk_id"]:
        return mp4_size(sp, row["video_chunk_id"])
    return None


def fetch(sp: httpx.Client, row: dict) -> dict:
    """取这一帧的文字（Screenpipe 优先给从 App 读到的字，没有再给识别出的字）和截图的宽高。"""
    text = get(sp, f"/frames/{row['id']}/context").json()["text"]
    return frame_record(row, text, image_size(sp, row))


def finished_videos(sp: httpx.Client, after: int) -> list[tuple[dict, list[dict]]]:
    """编号大于 after、已经写完的 MP4 段，和段里的帧（按在 MP4 里的位置），最多 VIDEOS 段。

    Screenpipe 压一段的顺序：ffmpeg 写完 MP4 并正常退出 → 登记这一段（video_chunks 加一行）→
    在一个事务里把段里的帧指向它（frames.video_chunk_id、offset_index）→ 删掉这些 JPEG。
    一段压完才压下一段。所以有帧指向的段就是写完的；没帧指向的段，后面还有写完的段，就是压失败留下的（跳过），
    后面没有了，就是正在登记，等下一轮。"""
    chunks = raw_sql(sp, f"SELECT * FROM video_chunks WHERE id > {int(after)} ORDER BY id LIMIT 100")
    if not chunks:
        return []
    ids = ",".join(str(c["id"]) for c in chunks)
    frames: dict[int, list[dict]] = {}
    for f in raw_sql(sp, "SELECT id, timestamp, device_name, video_chunk_id, offset_index FROM frames"
                         f" WHERE video_chunk_id IN ({ids}) ORDER BY video_chunk_id, offset_index LIMIT 10000"):
        frames.setdefault(f["video_chunk_id"], []).append(f)
    done = [(c, frames[c["id"]]) for c in chunks if c["id"] in frames][:VIDEOS]
    for c in chunks:
        if done and c["id"] < done[-1][0]["id"] and c["id"] not in frames:
            log.warning("跳过 MP4 段 %d（%s）：没有帧指向它，是压失败留下的", c["id"], c["file_path"])
    return done


def video_record(chunk: dict, frames: list[dict], mp4: bytes) -> tuple[dict, dict]:
    """Screenpipe 的一个 MP4 段 →（一条 screen.video 记录，它引用的 MP4）。"""
    name = os.path.basename(chunk["file_path"])
    sha = hashlib.sha256(mp4).hexdigest()
    rec = {
        "source": SOURCE, "kind": "screen.video", "ext_id": name.removesuffix(".mp4"),
        "t_event_ms": t_ms(frames[0]), "t_event_end_ms": t_ms(frames[-1]),
        "payload": {"video_chunk": chunk,
                    "frames": [{"ext_id": frame_ext_id(f), "screenpipe_frame_id": f["id"],
                                "timestamp": f["timestamp"], "offset_index": f["offset_index"]} for f in frames]},
        "blobs": [{"sha256": sha, "role": "original", "mime": "video/mp4", "name": name}],
    }
    return rec, {sha: (mp4, "video/mp4")}


def sync(sp: httpx.Client, client: Client, cursor: dict) -> dict:
    """把书签之后的帧和写完的 MP4 段全部搬完，返回新书签 {"frame_id": …, "video_chunk_id": …}。"""
    cursor = {"frame_id": cursor.get("frame_id", 0), "video_chunk_id": cursor.get("video_chunk_id", 0)}
    while rows := new_frames(sp, cursor["frame_id"]):
        recs = [fetch(sp, row) for row in rows]
        cursor["frame_id"] = rows[-1]["id"]
        client.upload(recs, cursors={SOURCE: dict(cursor)})
        log.info("搬了 %d 帧，到第 %d 帧", len(rows), cursor["frame_id"])
    while done := finished_videos(sp, cursor["video_chunk_id"]):
        recs, blobs = [], {}
        for chunk, frames in done:
            rec, b = video_record(chunk, frames, get(sp, f"/frames/preview-media/{chunk['id']}").content)
            recs.append(rec)
            blobs.update(b)
        cursor["video_chunk_id"] = done[-1][0]["id"]
        client.upload(recs, blobs, cursors={SOURCE: dict(cursor)})
        log.info("搬了 %d 个 MP4 段（%d 帧），到第 %d 段", len(done), sum(len(f) for _c, f in done),
                 cursor["video_chunk_id"])
    return cursor


def run(sp: httpx.Client, client: Client) -> None:
    while True:
        try:
            saved = (client.exchange([SOURCE])["sources"][SOURCE] or {}).get("cursor") or {}
            sync(sp, client, saved)
        except UploadError as e:
            if not e.retryable:
                raise
            log.warning("服务器暂时不可用，稍后重试：%s", e)
        except httpx.TransportError as e:
            log.warning("连不上 Screenpipe 或服务器，稍后重试：%s", e)
        time.sleep(POLL_SECONDS)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    sp = httpx.Client(base_url=os.environ.get("SCREENPIPE_URL", "http://127.0.0.1:3030"), timeout=60,
                      headers={"Authorization": f"Bearer {os.environ['SCREENPIPE_TOKEN']}"})
    run(sp, Client(os.environ["LOCAL_HELPER_URL"], os.environ["LOCAL_HELPER_TOKEN"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
