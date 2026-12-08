"""Screenpipe 搬运器：把 Screenpipe 记下的屏幕帧原样搬进 local-helper。

  python -m collectors.screenpipe

环境变量：
  LOCAL_HELPER_URL、LOCAL_HELPER_TOKEN   服务器地址和一个有 write 权限的令牌
  SCREENPIPE_TOKEN                       Screenpipe 本机接口的令牌（`screenpipe auth token` 打出来的）
  SCREENPIPE_URL                         Screenpipe 本机接口，默认 http://127.0.0.1:3030

截图、比较、识别文字全是 Screenpipe 做的。这里只把每一帧的时间、App、窗口、网址、文字和截图
按 docs/screen-capture.md 的记录格式上传成 screen.frame。
“搬到哪一帧了”的书签（Screenpipe 的帧编号）由服务器保管，和这批记录同时生效。
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
import time
from datetime import datetime

import httpx

from local_helper.client import Client, UploadError

log = logging.getLogger("collectors.screenpipe")
SOURCE = "mac:screen"
CHUNK = 20
POLL_SECONDS = 30
SOF = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}   # JPEG 里写着宽高的段


def jpeg_size(jpeg: bytes) -> tuple[int, int]:
    """JPEG 的（宽，高），从第一个 SOF 段里读。"""
    i = 2
    while jpeg[i + 1] not in SOF:
        i += 2 + int.from_bytes(jpeg[i + 2:i + 4])
    return int.from_bytes(jpeg[i + 7:i + 9]), int.from_bytes(jpeg[i + 5:i + 7])


def new_frames(sp: httpx.Client, after: int) -> list[dict]:
    """编号大于 after 的帧，按编号从小到大，一次最多 CHUNK 帧。"""
    sql = ("SELECT id, timestamp, app_name, window_name, browser_url, device_name, text_source, capture_trigger,"
           " snapshot_path, video_chunk_id"
           f" FROM frames WHERE id > {int(after)} ORDER BY id LIMIT {CHUNK}")
    r = sp.post("/raw_sql", json={"query": sql})
    r.raise_for_status()
    return r.json()


def frame_record(row: dict, text: str | None, jpeg: bytes | None) -> tuple[dict, dict]:
    """Screenpipe 的一帧 →（一条 screen.frame 记录，它引用的截图）。没有截图的帧只记字。"""
    t_ms = int(datetime.fromisoformat(row["timestamp"]).timestamp() * 1000)
    ext_id = f"{row['device_name']}-{t_ms}"
    width, height = jpeg_size(jpeg) if jpeg else (None, None)
    rec = {
        "source": SOURCE, "kind": "screen.frame", "ext_id": ext_id, "t_event_ms": t_ms,
        "payload": {"app": row["app_name"], "window": row["window_name"], "url": row["browser_url"],
                    "text": text, "text_source": row["text_source"], "display": row["device_name"],
                    "trigger": row["capture_trigger"], "screenpipe_frame_id": row["id"],
                    "width": width, "height": height},
        "blobs": [],
    }
    if not jpeg:
        return rec, {}
    sha = hashlib.sha256(jpeg).hexdigest()
    rec["blobs"] = [{"sha256": sha, "role": "original", "mime": "image/jpeg", "name": f"{ext_id}.jpg"}]
    return rec, {sha: (jpeg, "image/jpeg")}


def fetch(sp: httpx.Client, row: dict) -> tuple[dict, dict]:
    """取这一帧的文字（Screenpipe 优先给从 App 读到的字，没有再给识别出的字）和截图。
    设了不录的窗口后，截图时画面正好在变，Screenpipe 会扣下截图只存字（snapshot_path 和 video_chunk_id 都空）。"""
    ctx = sp.get(f"/frames/{row['id']}/context")
    ctx.raise_for_status()
    jpeg = None
    if row["snapshot_path"] or row["video_chunk_id"]:
        img = sp.get(f"/frames/{row['id']}")
        img.raise_for_status()
        jpeg = img.content
    return frame_record(row, ctx.json()["text"], jpeg)


def sync(sp: httpx.Client, client: Client, after: int) -> int:
    """把 after 之后的帧全部搬完，返回搬到的最后一帧编号。"""
    while rows := new_frames(sp, after):
        recs, blobs = [], {}
        for row in rows:
            rec, b = fetch(sp, row)
            recs.append(rec)
            blobs.update(b)
        after = rows[-1]["id"]
        client.upload(recs, blobs, cursors={SOURCE: {"frame_id": after}})
        log.info("搬了 %d 帧，到第 %d 帧", len(rows), after)
    return after


def run(sp: httpx.Client, client: Client) -> None:
    while True:
        try:
            saved = (client.exchange([SOURCE])["sources"][SOURCE] or {}).get("cursor") or {}
            sync(sp, client, saved.get("frame_id", 0))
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
