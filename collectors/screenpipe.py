"""Screenpipe 搬运器：把 Screenpipe 库里用户的数据原样搬进 local-helper 的总账。Screenpipe 那边只留 7 天，总账一直留。

  python -m collectors.screenpipe          常驻：每 30 秒搬一轮
  python -m collectors.screenpipe check    对账：逐表比较 Screenpipe 库里的行和总账里的记录，列出缺的

环境变量：
  LOCAL_HELPER_URL、LOCAL_HELPER_TOKEN   服务器地址和一个有 write 权限的令牌
  SCREENPIPE_TOKEN                       Screenpipe 本机接口的令牌（`screenpipe auth token` 打出来的）
  SCREENPIPE_URL                         Screenpipe 本机接口，默认 http://127.0.0.1:3030
  LOCAL_HELPER_DSN                       只有对账用：直接读总账

截图、识别文字、读界面、解析对话、压 MP4 全是 Screenpipe 做的。这里只读它的库（/raw_sql，只发 SELECT），
每张表各记各的进度（书签里的一项，由服务器保管，和那批记录同时生效；它换了库就从头搬），只走到有着落的地方：取不到、总账不收的那一行，
书签停在它前面，后面的照搬，每一轮再试它，`local-helper status` 里 mac:screen 的 stuck 看得见（做法见 drain.py）。
格式见 docs/protocol.md、docs/screen-capture.md：
  frames          → screen.frame：新帧马上搬（App、窗口、网址、字、截图宽高，不带图）；
                    截下 70 分钟还没压进 MP4 的（锁屏、睡眠时 Screenpipe 不压），同一帧再发一版，带上 JPEG
  video_chunks    → screen.video：写完的 MP4 段
  elements 等     → screen.elements：每帧一条，界面元素存成文件库里的一个文件（zstd 压缩的 JSON），加上帧表里其余的列
  ui_events       → screen.ui_event：点击、滚动、切 App、切窗口，一个事件一条
  semantic_runs   → screen.semantic_run：Screenpipe 解析一次窗口（比如一个对话），列出解析出的条目
  semantic_items  → screen.message、screen.conversation、screen.document……：解析出的每一条
  display_layout  → screen.display_layout：显示器的排布
一条的 payload 超过 512 KB：全文存成它的一个文件（role 是 payload），payload 里的长字截短，记 cut。
界面元素、界面事件在帧之后才补写进 Screenpipe（元素另一个事务写，事件对上的帧后补），截下 2 分钟后再搬。
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from itertools import takewhile
from typing import Any, Callable

import httpx
import psycopg
import zstandard
from psycopg.rows import dict_row

from collectors.drain import Mark, Moved, NotNow, drain, said, tell
from local_helper import video
from local_helper.client import MAX_PAYLOAD_BYTES, Client, payload_bytes, storable, temporary
from local_helper.config import Settings
from local_helper.secretary import OWN_TITLES, own_window

log = logging.getLogger("collectors.screenpipe")
SOURCE = "mac:screen"
# 秘书办事的考卷、测试用的窗口（tests/errand_webview）叫这个名字：里面全是编的，不是他的事。Screenpipe 照样会录到，
# 所以这里把它的帧、元素、事件、解析、图都丢掉，不进总账，书签照走。装 Screenpipe 时也让它别录（docs/mac.md 第 7 步）。
TEST_APP = "local-helper-test"


def dropped(app: str | None, window: str | None) -> bool:
    """这个窗口的不搬：测试窗口；秘书自己的窗口（秘书 App、开着它自己的文件的窗口，secretary.own_window），总账里已经有原话。
    ./do 的终端照搬：装着的这一版 ./do 不记他中途插进来的话，屏幕上是唯一的一份。它不发云端（consent._his_words）。"""
    return app == TEST_APP or own_window(app, window) and not any(t in (window or "") for t in OWN_TITLES)


CHUNK = 20          # 一批最多几帧、几次解析
VIDEOS = 5          # 一批最多几个 MP4 段（一段最多 100 帧，约 5 MB）
ROWS = 200          # 一批最多几行（界面事件、解析出的条目、显示器排布）
PAGE = 10_000       # Screenpipe 的 /raw_sql 一次最多给 10000 行
POLL_SECONDS = 30
SETTLE = timedelta(minutes=2)      # 界面元素、界面事件晚于帧写进 Screenpipe：截下这么久以后再搬
JPEG_AFTER = timedelta(minutes=70)  # Screenpipe 没锁屏时 65 分钟内必压（10 分钟起压，零头最多等 1 小时，5 分钟查一次）
KEPT = timedelta(days=7)            # Screenpipe 留几天（docs/mac.md 的 --retention-days）
WHOLE = "Screenpipe"               # 书签的 late 里，整个 Screenpipe 问不通的那一项
SOF = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}   # JPEG 里写着宽高的段
CURSOR = ("frame_id", "video_chunk_id", "jpeg_frame_id", "elements_frame_id", "ui_event_id",
          "semantic_run_id", "semantic_item_id", "display_layout_id")
FRAME_COLUMNS = ("SELECT id, timestamp, app_name, window_name, browser_url, device_name, text_source,"
                 " capture_trigger, snapshot_path, video_chunk_id FROM frames")
RUN_COLUMNS = ("SELECT id, lower(hex(input_fingerprint)) AS input_fingerprint, parser_id, parser_version, schema_version,"
               " app_platform, app_id, app_executable, app_version, lower(hex(input_content_hash)) AS input_content_hash,"
               " status, item_count, text_bytes, parse_duration_us, created_at FROM semantic_runs")
ITEM_COLUMNS = ("SELECT id, lower(hex(entity_fingerprint)) AS entity_fingerprint,"
                " lower(hex(version_fingerprint)) AS version_fingerprint, kind, item_key, identity_quality, title, body,"
                " actor, occurred_at, timestamp_precision, status, metadata_json, created_at FROM semantic_items")
LINK_COLUMNS = ("run_id", "local_id", "parent_local_id", "sort_order", "app_id", "parser_id", "app_version", "conversation")
# 图没取到会是什么错。说得准没有图的：404、文件头读不懂、ffprobe 说读不了（UNREADABLE；它自己退出的才算，被杀掉的不算）；
# 别的（5xx、超时、ffprobe 被杀掉）可能过一会儿就好
UNREADABLE = (IndexError, ValueError, subprocess.CalledProcessError)
NO_IMAGE = (*UNREADABLE, httpx.HTTPError, subprocess.TimeoutExpired)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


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


def media(sp: httpx.Client, path: str) -> bytes | None:
    """一张 JPEG、一个 MP4 段。Screenpipe 说没有（404，它自己把文件删了）：None。"""
    r = sp.get(path)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.content


def all_rows(sp: httpx.Client, select: str, key: str = "id") -> list[dict]:
    """select 写成 “SELECT … FROM 表 WHERE {after} [GROUP BY key]”：{after} 换成 “key > 上一页最后一个”，按 key 分页取完：
    取到一页空的才算完，那头少给了也知道。"""
    out: list[dict] = []
    while page := raw_sql(sp, select.format(after=f"{key} > {out[-1][key] if out else -1}") + f" ORDER BY {key} LIMIT {PAGE}"):
        out += page
    return out


def ms(ts: str) -> int:
    return int(datetime.fromisoformat(ts).timestamp() * 1000)


def t_ms(row: dict) -> int:
    return ms(row["timestamp"])


def frame_ext_id(row: dict) -> str:
    """一帧的 ext_id：显示器-毫秒时间。screen.frame、screen.elements 和 screen.video 里的帧都用它对上。"""
    return f"{row['device_name']}-{t_ms(row)}"


def tz_offset_min(ms_: int) -> int:
    """那一刻这台 Mac 的时区比 UTC 早几分钟（每小时、每天的总结按它切本地的小时和天）。"""
    return int(datetime.fromtimestamp(ms_ / 1000, timezone.utc).astimezone().utcoffset().total_seconds() // 60)


def record(kind: str, ext_id: str, ts: str, payload: dict) -> dict:
    """采集时间写那一行自己的时间，不写现在：总账按它排先后，从头再搬时算出来的还是它，才认得出是同一版，不多出版本。"""
    return {"source": SOURCE, "kind": kind, "ext_id": ext_id, "t_event_ms": ms(ts), "t_captured_ms": ms(ts),
            "tz_offset_min": tz_offset_min(ms(ts)), "payload": payload}


def oldest(sp: httpx.Client, table: str) -> int | None:
    """这张表现在最早的一行的编号；空的是 None。"""
    return raw_sql(sp, f"SELECT min(id) AS id FROM {table} LIMIT 1")[0]["id"]


def ids(rows: list[dict]) -> str:
    return ",".join(str(int(r["id"])) for r in rows)


def settled(rows: list[dict], age: timedelta) -> list[dict]:
    """按编号排好的行里，开头那些已经过去 age 的。编号和时间偶尔不同序：碰到一行还太新就停，不跳过它。
    时间在将来的：钟走快过，早就写完了，算过去了。只晚一点点（不到 age）的照等：也可能是刚写的，钟正好往回拨了几秒。"""
    now = datetime.now(timezone.utc)
    return list(takewhile(lambda r: abs(now - datetime.fromisoformat(r["timestamp"])) >= age, rows))


# ───────────── 帧 ─────────────

# 每张表两步：…s(sp, where) 列出一页行，where 是“id > 5”或者“id = 3”；build_…(sp, 行) → {编号: 搬成的样子}，
# 一行一个，不用搬的（测试窗口的）没有记录，文件已经没有了的是 None（drain.py 的 Moved）。

def frames(sp: httpx.Client, where: str) -> list[dict]:
    return raw_sql(sp, FRAME_COLUMNS + f" WHERE {where} ORDER BY id LIMIT {CHUNK}")


def frame_record(row: dict, text: str | None, size: tuple[int, int] | None) -> dict:
    """Screenpipe 的一帧 → 一条 screen.frame 记录。不带图（图随 MP4 段进来）。"""
    width, height = size or (None, None)
    return record("screen.frame", frame_ext_id(row), row["timestamp"], {
        "app": row["app_name"], "window": row["window_name"], "url": row["browser_url"],
        "text": text, "text_source": row["text_source"], "display": row["device_name"],
        "trigger": row["capture_trigger"], "screenpipe_frame_id": row["id"],
        "width": width, "height": height})


@functools.lru_cache(maxsize=4)
def mp4_size(sp: httpx.Client, chunk_id: int) -> tuple[int, int]:
    return video.size(get(sp, f"/frames/preview-media/{chunk_id}").content)


def image_size(sp: httpx.Client, row: dict) -> tuple[int, int] | None:
    """截图的（宽，高）。没取到：帧表里它变了样，照现在的再取（列出来以后正好压进 MP4，JPEG 就删了）。
    没变：说得准没有图的，None，图不挡着字；说不准的抛错，这一帧这一轮不搬，下一轮再试。截下 JPEG_AFTER 以后还说不准的，不再等，只搬字。"""
    try:
        return size_now(sp, row)
    except NO_IMAGE as e:
        now = frames(sp, f"id = {int(row['id'])}")
        if now and now[0] != row:
            return image_size(sp, now[0])
        killed = isinstance(e, subprocess.CalledProcessError) and e.returncode < 0
        sure = not now or isinstance(e, UNREADABLE) and not killed or isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 404
        if not sure:
            if not settled([row], JPEG_AFTER):
                raise
            alive(sp)                   # 整个断了的不算：由这一句抛出去
        log.warning("第 %d 帧的图读不出来，只搬它的字：%s", row["id"], said(e))
        return None


def size_now(sp: httpx.Client, row: dict) -> tuple[int, int] | None:
    """还是 JPEG（snapshot_path）：从 Screenpipe 取来读文件头。
    已经压进 MP4（搬运器停过 10 分钟以上，或者从头再搬）：读 MP4 的宽高。不向 Screenpipe 要这一帧的图：
    它从 MP4 取帧要用 ffmpeg 的 -vsync，Homebrew 的 ffmpeg 没有这个参数。
    Screenpipe 扣下了截图（设了不录的窗口）：两样都空，None。"""
    if row["snapshot_path"]:
        return jpeg_size(get(sp, f"/frames/{row['id']}").content)
    if row["video_chunk_id"]:
        return mp4_size(sp, row["video_chunk_id"])
    return None


def context_text(sp: httpx.Client, frame_id: int) -> str | None:
    """这一帧的字：Screenpipe 优先给从 App 读到的字，没有再给识别出的字。"""
    return get(sp, f"/frames/{frame_id}/context").json()["text"]


def build_frames(sp: httpx.Client, rows: list[dict]) -> dict[int, Moved]:
    return {r["id"]: ([], {}) if dropped(r["app_name"], r["window_name"]) else
            ([frame_record(r, context_text(sp, r["id"]), image_size(sp, r))], {}) for r in rows}


def jpegs(sp: httpx.Client, where: str) -> list[dict]:
    """还是 JPEG 的帧（Screenpipe 锁屏、睡眠时不压，压失败的也留着 JPEG，7 天后它自己删掉）。截下 JPEG_AFTER 以后才搬。"""
    return raw_sql(sp, FRAME_COLUMNS + f" WHERE {where} AND snapshot_path IS NOT NULL ORDER BY id LIMIT {CHUNK}")


def build_jpegs(sp: httpx.Client, rows: list[dict]) -> dict[int, Moved]:
    """同一帧再发一版，带上 JPEG：payload 和第一版一样（字、宽高），多一个文件。读图时先用它。
    采集时间比第一版晚 JPEG_AFTER，所以它总是当前版；这个数改了，从头再搬会多出一版。"""
    out: dict[int, Moved] = {}
    for row in rows:
        if dropped(row["app_name"], row["window_name"]) or not row["snapshot_path"]:      # 再试的时候已经压进 MP4 了：图随那一段进来
            out[row["id"]] = [], {}
            continue
        if (jpeg := media(sp, f"/frames/{row['id']}")) is None:
            out[row["id"]] = None
            continue
        rec = frame_record(row, context_text(sp, row["id"]), jpeg_size(jpeg))
        sha = hashlib.sha256(jpeg).hexdigest()
        rec["blobs"] = [{"sha256": sha, "role": "original", "mime": "image/jpeg", "name": os.path.basename(row["snapshot_path"])}]
        rec["t_captured_ms"] += JPEG_AFTER // timedelta(milliseconds=1)
        out[row["id"]] = [rec], {sha: (jpeg, "image/jpeg")}
    return out


# ───────────── MP4 段 ─────────────

def videos(sp: httpx.Client, where: str) -> list[dict]:
    """写完的 MP4 段。

    Screenpipe 压一段的顺序：ffmpeg 写完 MP4 并正常退出 → 登记这一段（video_chunks 加一行）→
    在一个事务里把段里的帧指向它（frames.video_chunk_id、offset_index）→ 删掉这些 JPEG。
    一段压完才压下一段。所以有帧指向的段就是写完的；没帧指向的，后面还有写完的段，就是压失败留下的（跳过，对账里列出来），
    后面没有了，就是正在登记，等下一轮。"""
    return raw_sql(sp, f"SELECT * FROM video_chunks WHERE {where} AND EXISTS"
                       f" (SELECT 1 FROM frames f WHERE f.video_chunk_id = video_chunks.id) ORDER BY id LIMIT {VIDEOS}")


def build_videos(sp: httpx.Client, rows: list[dict]) -> dict[int, Moved]:
    """一段 → 一条 screen.video，frames 是段里的帧（按在 MP4 里的位置）。不搬的窗口（dropped）的那几帧换成黑帧。"""
    out: dict[int, Moved] = {}
    for chunk in rows:
        inside = sorted(all_rows(sp, "SELECT id, timestamp, device_name, app_name, window_name, offset_index FROM frames"
                                     f" WHERE video_chunk_id = {int(chunk['id'])} AND {{after}}"),
                        key=lambda f: (f["offset_index"], f["id"]))
        black = {f["offset_index"] for f in inside if dropped(f["app_name"], f["window_name"])}
        his = [f for f in inside if not dropped(f["app_name"], f["window_name"])]
        if not his:
            out[chunk["id"]] = [], {}
            continue
        if (mp4 := media(sp, f"/frames/preview-media/{chunk['id']}")) is None:
            out[chunk["id"]] = None
            continue
        rec, blobs = video_record(chunk, his, video.black_frames(mp4, black) if black else mp4)
        out[chunk["id"]] = [rec], blobs
    return out


def video_record(chunk: dict, frames: list[dict], mp4: bytes) -> tuple[dict, dict]:
    """Screenpipe 的一个 MP4 段 →（一条 screen.video 记录，它引用的 MP4）。"""
    name = os.path.basename(chunk["file_path"])
    sha = hashlib.sha256(mp4).hexdigest()
    rec = {
        "source": SOURCE, "kind": "screen.video", "ext_id": name.removesuffix(".mp4"),
        "t_event_ms": t_ms(frames[0]), "t_event_end_ms": t_ms(frames[-1]), "t_captured_ms": t_ms(frames[0]),
        "payload": {"video_chunk": chunk,
                    "frames": [{"ext_id": frame_ext_id(f), "screenpipe_frame_id": f["id"],
                                "timestamp": f["timestamp"], "offset_index": f["offset_index"]} for f in frames]},
        "blobs": [{"sha256": sha, "role": "original", "mime": "video/mp4", "name": name}],
    }
    return rec, {sha: (mp4, "video/mp4")}


# ───────────── 界面元素（每帧一条） ─────────────

def element_frames(sp: httpx.Client, where: str) -> list[dict]:
    return raw_sql(sp, "SELECT id, timestamp, device_name, app_name, window_name, elements_ref_frame_id, semantic_run_id, focused,"
                       f" document_path FROM frames WHERE {where} ORDER BY id LIMIT {CHUNK}")


def elements_record(row: dict, elements: list[dict]) -> tuple[dict, dict]:
    """一帧 → 一条 screen.elements：界面元素（zstd 压缩的 JSON 数组，一行一个元素）是它的文件，
    payload 是帧表里 screen.frame 没带的列。Screenpipe 对界面没变的帧不另存元素，指向前面那一帧
    （elements_ref_frame_id）：这种帧用的是那一帧的元素，文件一模一样，文件库只存一份。"""
    owner = row["elements_ref_frame_id"] or row["id"]
    rec = record("screen.elements", frame_ext_id(row), row["timestamp"], {
        "screenpipe_frame_id": row["id"], "elements_frame_id": owner, "rows": len(elements),
        "focused": row["focused"], "document_path": row["document_path"], "semantic_run_id": row["semantic_run_id"]})
    if not elements:
        return rec, {}
    data = zstandard.ZstdCompressor(level=6).compress(
        json.dumps(elements, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    sha = hashlib.sha256(data).hexdigest()
    rec["blobs"] = [{"sha256": sha, "role": "original", "mime": "application/zstd", "name": f"elements-{owner}.json.zst"}]
    return rec, {sha: (data, "application/zstd")}


def build_elements(sp: httpx.Client, rows: list[dict]) -> dict[int, Moved]:
    """元素是 Screenpipe elements 表的行，原样，按编号。"""
    out: dict[int, Moved] = {}
    for row in rows:
        if dropped(row["app_name"], row["window_name"]):
            out[row["id"]] = [], {}
            continue
        owner = int(row["elements_ref_frame_id"] or row["id"])
        rec, blobs = elements_record(row, all_rows(sp, f"SELECT * FROM elements WHERE frame_id = {owner} AND {{after}}"))
        out[row["id"]] = [rec], blobs
    return out


# ───────────── 界面事件 ─────────────

def ui_events(sp: httpx.Client, where: str) -> list[dict]:
    return raw_sql(sp, "SELECT e.*, f.device_name AS frame_device_name, f.timestamp AS frame_timestamp,"
                       " f.app_name AS frame_app_name, f.window_name AS frame_window_name FROM ui_events e LEFT JOIN frames f ON f.id = e.frame_id"
                       f" WHERE e.{where} ORDER BY e.id LIMIT {ROWS}")


def ui_event_id(row: dict) -> str:
    """一个界面事件的 ext_id：事件类型-微秒时间。"""
    return f"{row['event_type']}-{(datetime.fromisoformat(row['timestamp']) - _EPOCH) // timedelta(microseconds=1)}"


def ui_event_record(row: dict) -> dict:
    """一个界面事件 → 一条 screen.ui_event。payload 是 ui_events 表的一行，原样；另加 frame_ext_id（对上的那一帧）。"""
    row = {k: v for k, v in row.items() if k not in ("frame_app_name", "frame_window_name")}
    device, frame_ts = row.pop("frame_device_name"), row.pop("frame_timestamp")
    return record("screen.ui_event", ui_event_id(row), row["timestamp"],
                  {**row, "frame_ext_id": f"{device}-{ms(frame_ts)}" if frame_ts else None})


def event_dropped(sp: httpx.Client, row: dict) -> bool:
    """事件是不是不搬的窗口的（dropped）。App、窗口标题：它自己写的；没写，它对上的那一帧的；也没有，它以前一分钟内最近的那一帧的
    （App 写了、标题没写的，那一帧要是同一个 App 的）。"""
    app, window = row["app_name"] or row["frame_app_name"], row["window_title"] or (
        row["frame_window_name"] if row["app_name"] in (None, "", row["frame_app_name"]) else None)
    if not app or not window:
        at = f"julianday('{datetime.fromisoformat(row['timestamp']).isoformat()}')"
        near = raw_sql(sp, f"SELECT app_name, window_name FROM frames WHERE julianday(timestamp) BETWEEN {at} - 1.0 / 1440 AND {at}"
                           " ORDER BY julianday(timestamp) DESC, id DESC LIMIT 1")
        if near and app in (None, "", near[0]["app_name"]):
            app, window = near[0]["app_name"], window or near[0]["window_name"]
    return dropped(app, window)


def build_ui_events(sp: httpx.Client, rows: list[dict]) -> dict[int, Moved]:
    return {r["id"]: ([] if event_dropped(sp, r) else [ui_event_record(r)], {}) for r in rows}


# ───────────── 解析出的对话、文档（semantic） ─────────────

def first_frames(sp: httpx.Client, run_ids: str) -> dict[int, dict]:
    """每次解析最早对上的那一帧（Screenpipe 解析一帧时，在同一个事务里把那一帧指向这次解析）。"""
    if not run_ids:
        return {}
    return {f["semantic_run_id"]: f for f in raw_sql(
        sp, "SELECT id, timestamp, device_name, app_name, window_name, semantic_run_id FROM frames WHERE id IN"
            f" (SELECT min(id) FROM frames WHERE semantic_run_id IN ({run_ids}) GROUP BY semantic_run_id) LIMIT {PAGE}")}


def frame_link(f: dict | None) -> dict:
    return {"screenpipe_frame_id": f and f["id"], "frame_ext_id": f and frame_ext_id(f), "app": f and f["app_name"]}


def run_dropped(run: dict, f: dict | None) -> bool:
    """这次解析是不是不搬的窗口的（dropped）：它最早对上的那一帧（f）是；或者它自己写着的 App、程序文件是（那一帧可能已经不在了）。"""
    return bool(f) and dropped(f["app_name"], f["window_name"]) or any(
        dropped(x, None) for x in (run.get("app_id"), os.path.basename(run.get("app_executable") or "")))


def semantic_runs(sp: httpx.Client, where: str) -> list[dict]:
    return raw_sql(sp, RUN_COLUMNS + f" WHERE {where} ORDER BY id LIMIT {CHUNK}")


def items_of(sp: httpx.Client, runs: str) -> dict[int, list[dict]]:
    """这几次解析的全部条目（semantic_run_items 的行，条目写成它的 version_fingerprint，对上条目记录的 ext_id），
    按在解析里的次序，一页一页取完。次序（sort_order）会重复，翻页的键再加上 local_id（一次解析里不重），比的是它的十六进制：
    查询里不用写它原来的字。取到的和表里的数对不上就报错：不把一半当成全部。"""
    out: dict[int, list[dict]] = {}
    last = -1, -1, ""
    while True:
        page = raw_sql(sp, "SELECT ri.run_id, ri.local_id, lower(hex(i.version_fingerprint)) AS item, i.kind,"
                           " ri.parent_local_id, ri.sort_order, lower(hex(ri.source_node_ids)) AS source_node_ids, hex(ri.local_id) AS local"
                           " FROM semantic_run_items ri LEFT JOIN semantic_items i ON i.id = ri.item_id"
                           f" WHERE ri.run_id IN ({runs}) AND (ri.run_id, ri.sort_order, hex(ri.local_id)) > ({last[0]}, {last[1]}, '{last[2]}')"
                           f" ORDER BY ri.run_id, ri.sort_order, hex(ri.local_id) LIMIT {PAGE}")
        if not page:
            break
        last = int(page[-1]["run_id"]), int(page[-1]["sort_order"]), page[-1]["local"]
        for it in page:
            del it["local"]
            out.setdefault(it.pop("run_id"), []).append(it)
    for r in raw_sql(sp, f"SELECT run_id, count(*) AS n FROM semantic_run_items WHERE run_id IN ({runs})"
                         f" GROUP BY run_id LIMIT {PAGE}"):
        if len(got := out.get(r["run_id"], [])) != r["n"]:
            raise NotNow(f"第 {r['run_id']} 次解析有 {r['n']} 个条目，只取到 {len(got)} 个")
    return out


def run_records(row: dict, items: list[dict], link: dict) -> list[dict]:
    """一次解析 → 一条 screen.semantic_run：semantic_runs 的一行（原样，二进制的列写成十六进制），items 是它的条目，
    加上最早对上的那一帧。条目太多、一条放不下的分成几条：别的都一样，items 各带一截，part 是第几条、parts 一共几条，
    第 2 条起 ext_id 加 |2、|3。每一截都带着自己那些条目的上一级（对话），删除一个对话时每一条都认得出来。"""
    by_id = {i["local_id"]: i for i in items}

    def cut(some: list[dict]) -> list[list[dict]]:
        own, above = {i["local_id"] for i in some}, {}
        for i in some:
            while (i := by_id.get(i["parent_local_id"])) and i["local_id"] not in above:
                above[i["local_id"]] = i
        whole = [i for local, i in above.items() if local not in own] + some
        if len(some) < 2 or payload_bytes({**row, "items": whole, **link, "part": len(items), "parts": len(items)}) <= MAX_PAYLOAD_BYTES:
            return [whole]
        half = len(some) // 2
        return cut(some[:half]) + cut(some[half:])

    parts = cut(items)
    if len(parts) == 1:
        return [record("screen.semantic_run", row["input_fingerprint"], row["created_at"], {**row, "items": items, **link})]
    return [record("screen.semantic_run", row["input_fingerprint"] + (f"|{n}" if n > 1 else ""), row["created_at"],
                   {**row, "items": some, **link, "part": n, "parts": len(parts)}) for n, some in enumerate(parts, 1)]


def build_runs(sp: httpx.Client, runs: list[dict]) -> dict[int, Moved]:
    items, first = items_of(sp, ids(runs)), first_frames(sp, ids(runs))
    out: dict[int, Moved] = {}
    for r in runs:
        f = first.get(r["id"])
        out[r["id"]] = [] if run_dropped(r, f) else run_records(r, items.get(r["id"], []), frame_link(f)), {}
    return out


def semantic_items(sp: httpx.Client, where: str) -> list[dict]:
    return raw_sql(sp, ITEM_COLUMNS + f" WHERE {where} ORDER BY id LIMIT {ROWS}")


def build_items(sp: httpx.Client, rows: list[dict]) -> dict[int, Moved]:
    """解析出的一条 → 一条 screen.<kind>（message、conversation、document……）。payload 是 semantic_items 的一行
    （原样，metadata_json 解开成 metadata），加上：
      · 它第一次出现的那次解析：run_id、local_id、parent_local_id、sort_order、app_id、parser_id、app_version，
        上一级是对话时那个对话的标题 conversation（那次解析 Screenpipe 已经删了：都是空的）；
      · 那次解析最早对上的一帧：screenpipe_frame_id、frame_ext_id、app（帧上的 App 名）；
      · Screenpipe 认定的说话人：actor_id、actor_name。
    条目和解析是同一个事务写进 Screenpipe 的，所以搬的时候都在。"""
    item_ids = ids(rows)
    # 每个条目最多一行：同一次解析里出现两次的，取次序靠前的那一次，次序也一样的取 local_id 靠前的
    links = {r["item_id"]: r for r in raw_sql(
        sp, "SELECT ri.item_id, ri.run_id, ri.local_id, ri.parent_local_id, ri.sort_order, r.app_id, r.app_executable,"
            " r.parser_id, r.app_version, (SELECT p.title FROM semantic_run_items pr JOIN semantic_items p ON p.id = pr.item_id"
            "   WHERE pr.run_id = ri.run_id AND pr.local_id = ri.parent_local_id AND p.kind = 'conversation') AS conversation"
            " FROM semantic_run_items ri JOIN semantic_runs r ON r.id = ri.run_id"
            f" WHERE ri.item_id IN ({item_ids}) AND (ri.run_id, ri.local_id) = (SELECT x.run_id, x.local_id FROM"
            f"   semantic_run_items x WHERE x.item_id = ri.item_id ORDER BY x.run_id, x.sort_order, x.local_id LIMIT 1) LIMIT {PAGE}")}
    actors = {r["item_id"]: r for r in raw_sql(
        sp, "SELECT ia.item_id, a.id AS actor_id, a.name AS actor_name FROM semantic_item_actors ia"
            f" JOIN semantic_actors a ON a.id = ia.actor_id WHERE ia.item_id IN ({item_ids}) LIMIT {PAGE}")}
    first = first_frames(sp, ",".join(sorted({str(r["run_id"]) for r in links.values()})))
    out: dict[int, Moved] = {}
    for row in rows:
        row = dict(row)
        metadata = json.loads(row.pop("metadata_json"))
        link = links.get(row["id"]) or dict.fromkeys(LINK_COLUMNS)
        actor = actors.get(row["id"], {})
        f = first.get(link["run_id"])
        payload = {**row, "metadata": metadata, **{k: link[k] for k in LINK_COLUMNS},
                   "actor_id": actor.get("actor_id"), "actor_name": actor.get("actor_name"), **frame_link(f)}
        out[row["id"]] = [] if run_dropped(link, f) else [
            record(f"screen.{row['kind']}", row["version_fingerprint"], row["created_at"], payload)], {}
    return out


# ───────────── 显示器排布 ─────────────

def display_layouts(sp: httpx.Client, where: str) -> list[dict]:
    return raw_sql(sp, f"SELECT * FROM display_layout WHERE {where} ORDER BY id LIMIT {ROWS}")


def build_layouts(sp: httpx.Client, rows: list[dict]) -> dict[int, Moved]:
    return {r["id"]: ([record("screen.display_layout", str(t_ms(r)), r["timestamp"],
                              {"id": r["id"], "timestamp": r["timestamp"], "reason": r["reason"],
                               "layout": json.loads(r["layout_json"])})], {}) for r in rows}


# ───────────── 一轮 ─────────────

@dataclass(frozen=True)
class Table:
    """一张要搬的表。key：它在书签里的名字；page、build 见“帧”那一节开头；table：看哪张表最早到第几行（没看过就删了几行，drain.py 的 first），
    None 是不看；gaps：平常也跳号（重复的不存、照样用掉一个编号；压失败的段不搬），空着的编号多半是没用上，只有它自己停得比 KEPT 还久才算丢了
    （第一次搬，从哪一行起，都看）；
    wait：截下多久以后再搬，None 是马上搬；one：再试一行时用哪个列法（page 只列还没压进 MP4 的：不在里面不等于那头删了）。"""

    key: str
    what: str
    page: Callable[[httpx.Client, str], list[dict]]
    build: Callable[[httpx.Client, list[dict]], dict[int, Moved]]
    table: str | None
    gaps: bool = False
    wait: Callable[[], timedelta] | None = None
    one: Callable[[httpx.Client, str], list[dict]] | None = None


TABLES = (
    Table("frame_id", "帧", frames, build_frames, "frames"),
    Table("video_chunk_id", "MP4 段", videos, build_videos, "video_chunks", gaps=True),
    Table("elements_frame_id", "帧的界面元素", element_frames, build_elements, "frames", wait=lambda: SETTLE),
    Table("ui_event_id", "界面事件", ui_events, build_ui_events, "ui_events", wait=lambda: SETTLE),
    Table("semantic_run_id", "解析", semantic_runs, build_runs, "semantic_runs", gaps=True),
    Table("semantic_item_id", "解析出的条目", semantic_items, build_items, "semantic_items", gaps=True),
    Table("display_layout_id", "显示器排布", display_layouts, build_layouts, "display_layout"),
    Table("jpeg_frame_id", "没压进 MP4 的帧的 JPEG", jpegs, build_jpegs, None, wait=lambda: JPEG_AFTER, one=frames),
)


def shorter(v: Any, n: int) -> Any:
    """v 里每一段字最多留 n 个字。"""
    if isinstance(v, str):
        return v[:n]
    if isinstance(v, dict):
        return {k: shorter(x, n) for k, x in v.items()}
    return [shorter(x, n) for x in v] if isinstance(v, list) else v


def fit(moved: Moved) -> Moved:
    """总账收得下的样子：存不下的字去掉；payload 太大的，全文存成一个文件，payload 里的长字截短到放得下。"""
    if moved is None:
        return None
    recs, blobs = [], dict(moved[1])
    for rec in storable(moved[0]):
        whole = rec["payload"]
        if payload_bytes(whole) > MAX_PAYLOAD_BYTES:
            data = zstandard.ZstdCompressor(level=6).compress(
                json.dumps(whole, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            sha = hashlib.sha256(data).hexdigest()
            blobs[sha] = data, "application/zstd"
            rec["blobs"] = [*rec.get("blobs", []),
                            {"sha256": sha, "role": "payload", "mime": "application/zstd", "name": "payload.json.zst"}]
            n = MAX_PAYLOAD_BYTES
            while n and payload_bytes(rec["payload"]) > MAX_PAYLOAD_BYTES:
                n //= 2
                rec["payload"] = {**shorter(whole, n), "cut": True}
        recs.append(rec)
    return recs, blobs


def alive(sp: httpx.Client) -> None:
    """Screenpipe 还在，令牌也对；不然抛错。"""
    raw_sql(sp, "SELECT 1 AS ok LIMIT 1")


def library(sp: httpx.Client) -> str:
    """Screenpipe 现在用的库是哪天建的：换了库就不一样。光看编号认不出来：新库也从 1 数起，数过书签就和没换一样；
    没换的库，最新的几行删掉以后，最大的编号也会比书签小。"""
    try:
        born = raw_sql(sp, "SELECT min(installed_on) AS born FROM _sqlx_migrations LIMIT 1")[0]["born"]
    except httpx.HTTPStatusError as e:
        alive(sp)
        raise NotNow(f"问不出 Screenpipe 的库是哪天建的：{said(e)}") from None
    if not born:
        raise NotNow("问不出 Screenpipe 的库是哪天建的：它的升级记录是空的")
    return born


def mark_of(cursor: dict, key: str) -> Mark:
    return Mark.load(cursor.get(key, 0), cursor.get("late", {}).get(key, {}), cursor.get("lost", {}).get(key, {}))


def with_part(cursor: dict, part: str, key: str, value: dict) -> dict:
    """书签的 late、lost 里 key 这一项换成 value，空的就没有这一项。"""
    out = {**cursor, part: {k: v for k, v in {**cursor.get(part, {}), key: value}.items() if v}}
    if not out[part]:
        del out[part]
    return out


def with_mark(cursor: dict, key: str, mark: Mark) -> dict:
    """书签里这一张表换成 mark，别的不动。"""
    return with_part(with_part({**cursor, key: mark.done}, "late", key, mark.more()), "lost", key, mark.lost)


def sync(sp: httpx.Client, client: Client, cursor: dict) -> dict:
    """把每张表书签之后的行全部搬完，返回新书签。一张表搬不动，别的照搬。书签里是：
      每张表搬到 Screenpipe 的第几行（CURSOR）；library：是哪个库的第几行；
      late：{表的 key: {ahead, stuck, down}}（drain.py 的 Mark），里面没有这张表，就是书签以前的每一行都有着落、也没有停住；
        整个 Screenpipe 问不通：哪张表都不算停住，另写一项 {WHOLE: {down: {why, day}}}，问通了就没有这一项；
      lost：{表的 key: {n, last, why, day}}，一直没搬成、Screenpipe 又删掉了的。"""
    def save(to: dict, recs: list[dict] = [], blobs: dict = {}) -> int:
        nonlocal cursor
        new = client.upload(recs, blobs, cursors={SOURCE: to})["new"]
        cursor = to
        return new

    marks = {t.key: mark_of(cursor, t.key) for t in TABLES}
    try:
        born = library(sp)
    except (NotNow, httpx.HTTPError) as e:          # 整个 Screenpipe 不答也记下来：秘书照书签看搬没搬（heartbeat.Health），不然停几天都没人知道
        was = cursor.get("late", {}).get(WHOLE, {}).get("down", {})
        down = {"day": str(date.today()), **was, "why": said(e)}        # 停着的时候换了原因：写新的，日子还是开始的那天
        if down != was:
            save(with_part(cursor, "late", WHOLE, {"down": down}))
        raise
    to = with_part({**cursor, "library": born}, "late", WHOLE, {})
    if to != cursor:
        if cursor.get("library", born) != born:
            log.warning("Screenpipe 换了一个库（%s 建的，以前那个是 %s）：每张表从头搬", born, cursor["library"])
            mp4_size.cache_clear()              # 段的编号也从头数
            for t in TABLES:                    # 书签回到 0；旧库里还没搬成的，再也搬不成了
                gone = {**dict.fromkeys(marks[t.key].down.get("ids", []), marks[t.key].down.get("why")), **marks[t.key].stuck}
                to = with_mark(to, t.key, Mark(lost=marks[t.key].lose(gone).lost))
                tell(t.key, {}, gone)
        save(to)
    cursor = {k: 0 for k in CURSOR} | cursor

    def move(t: Table) -> None:
        def after(n: int) -> dict[int, dict]:
            rows = t.page(sp, f"id > {int(n)}")
            return {r["id"]: r for r in (settled(rows, t.wait()) if t.wait else rows)}

        def upload(recs: list[dict], blobs: dict, mark: Mark | None) -> int:
            if mark is None:
                return client.upload(recs, blobs)["new"]
            new = save(with_mark(cursor, t.key, mark), recs, blobs)
            if recs:
                log.info("搬了 %d 条%s，到第 %d 行", len(recs), t.what, mark.ahead)
            return new

        mark = mark_of(cursor, t.key)
        long = mark.down and mark.down["day"] <= str(date.today() - KEPT)
        drain(mark, what=t.key, after=after, first=(lambda: oldest(sp, t.table)) if t.table and (mark.fresh or long or not t.gaps) else None,
              again=lambda i: {r["id"]: r for r in (t.one or t.page)(sp, f"id = {int(i)}")},
              take=lambda rows: {i: fit(m) for i, m in t.build(sp, list(rows.values())).items()}, upload=upload,
              alive=lambda: alive(sp), ledger=lambda: client.exchange([SOURCE]))

    for t in TABLES:
        try:
            move(t)
        except NotNow as e:
            log.warning("%s 这一轮没搬完，下一轮再来：%s", t.what, e)
    return cursor


def run(sp: httpx.Client, client: Client) -> None:
    while True:
        try:
            saved = (client.exchange([SOURCE])["sources"][SOURCE] or {}).get("cursor") or {}
            sync(sp, client, saved)
        except Exception as e:  # noqa: BLE001
            if not (temporary(e) or isinstance(e, NotNow)):
                raise
            log.warning("这一轮没搬，稍后从原来的书签再来：%s", said(e))
        time.sleep(POLL_SECONDS)


# ───────────── 对账 ─────────────

# 搬的表（semantic_actors、semantic_actor_aliases、semantic_item_actors 并进条目的 actor_id、actor_name、actor）
MOVED = ("frames", "video_chunks", "elements", "ui_events", "semantic_runs", "semantic_run_items", "semantic_items",
         "semantic_item_actors", "semantic_actors", "semantic_actor_aliases", "display_layout")
# 用户的数据，但这台 Mac 上不产生（不录音、没开管道、没用 Screenpipe 的界面）：有了行就报出来
NOT_PRODUCED = ("audio_chunks", "audio_transcriptions", "audio_tags", "diarization_runs", "diarization_segments",
                "speakers", "speaker_embeddings", "speaker_identity_evidence", "meetings", "meeting_transcript_segments",
                "memories", "outputs", "pipe_executions", "activity_actions", "activity_evidence", "activity_intervals",
                "activity_tasks", "tags", "vision_tags", "feedback", "starred_sessions")
# Screenpipe 自己的表（另有名字以 _、sqlite_ 开头的和全文索引 *_fts*）：帧文字的存放位置（字从帧的接口和 elements 搬）、各种状态
INTERNAL = ("frame_payloads", "payload_files", "storage_metadata", "upload_bindings", "output_search_index",
            "pipe_scheduler_state", "pipe_event_runs", "activity_ledger_state")
FTS = ("_fts", "_fts_config", "_fts_data", "_fts_docsize", "_fts_idx", "_fts_content")


def check(sp: httpx.Client, conn) -> list[dict]:
    """逐表对账：Screenpipe 库里每张搬的表，到了该搬的时候的行，总账里有没有对应的记录（当前版本）。
    返回每张表一项：screenpipe、ledger 是行数，missing 是缺的那些（Screenpipe 的编号，最多 20 个），missing_count 缺几个，
    pending 是还没到时候的行数（搬运器 30 秒一轮，留 1 分钟；界面元素、界面事件另等 2 分钟）。
    不搬的窗口（dropped）的不算。conn：总账的数据库连接（行是字典）。"""
    now = datetime.now(timezone.utc)
    due = now - timedelta(minutes=1)

    def ledger(*kinds: str) -> dict[str, dict]:
        return {r["ext_id"]: r["payload"] for r in conn.execute(
            "SELECT r.ext_id, r.payload FROM records r WHERE r.source_id = %s AND r.kind = ANY(%s) AND NOT r.gone"
            " AND NOT EXISTS (SELECT 1 FROM records n WHERE n.source_id = r.source_id AND n.kind = r.kind"
            "   AND n.ext_id = r.ext_id AND n.erased_by IS NULL AND (n.t_captured, n.seq) > (r.t_captured, r.seq))", (SOURCE, list(kinds)))}

    def line(table, kind, rows, have, when, key="id", weight=lambda r: 1, note=""):
        """rows：Screenpipe 的行；have：行 → 总账里对上了没有；when：行 → 什么时候该在总账里；weight：一行算几行。"""
        ready = [r for r in rows if when(r) <= due]
        missing = [r for r in ready if not have(r)]
        n = sum(weight(r) for r in ready)
        return {"table": table, "kind": kind, "screenpipe": n, "ledger": n - sum(weight(r) for r in missing),
                "missing": [r[key] for r in missing[:20]], "missing_count": len(missing),
                "pending": sum(weight(r) for r in rows) - n, "note": note}

    def at(r, wait=timedelta()):
        """这一行该在总账里的时刻。时间在将来的早就该在了（见 settled）。"""
        t = datetime.fromisoformat(r["timestamp"])
        return due if t >= datetime.now(timezone.utc) + SETTLE else t + wait

    def settle(r):
        return at(r, SETTLE)

    def always(r):
        return due

    erased = {(r["kind"], r["ext_id"]) for r in conn.execute(
        "SELECT DISTINCT kind, ext_id FROM records WHERE source_id = %s AND erased_by IS NOT NULL", (SOURCE,))}

    def kept(rows, kind, ext):
        """本人在 local-helper 里删掉的（local-helper erase）不算缺：Screenpipe 那边最多还留 7 天。"""
        return [r for r in rows if (kind if isinstance(kind, str) else kind(r), ext(r)) not in erased]

    out = []
    every_frame = all_rows(sp, "SELECT id, timestamp, device_name, app_name, window_name, elements_ref_frame_id, video_chunk_id,"
                               " semantic_run_id FROM frames WHERE {after}")
    frames = [f for f in every_frame if not dropped(f["app_name"], f["window_name"])]
    by_id = {f["id"]: f for f in frames}
    first = {}                              # 每次解析最早对上的那一帧
    for f in every_frame:
        first.setdefault(f["semantic_run_id"], f)
    got = ledger("screen.frame")
    out.append(line("frames", "screen.frame", kept(frames, "screen.frame", frame_ext_id),
                    lambda r: frame_ext_id(r) in got, at))

    counts = {r["frame_id"]: r["n"] for r in all_rows(
        sp, "SELECT frame_id, count(*) AS n FROM elements WHERE {after} GROUP BY frame_id", key="frame_id")}
    got = ledger("screen.elements")

    def elements_ok(f):
        p = got.get(frame_ext_id(f))
        return p is not None and p["rows"] == counts.get(f["elements_ref_frame_id"] or f["id"], 0)

    out.append(line("frames", "screen.elements", kept(frames, "screen.elements", frame_ext_id), elements_ok, settle,
                    note="每帧一条，元素的行数也对上"))
    out.append(line("elements", "screen.elements 的文件", kept([by_id[i] for i in counts if i in by_id], "screen.elements", frame_ext_id),
                    elements_ok, settle, weight=lambda f: counts[f["id"]], note="按帧对：那一帧的元素行数；缺的是帧的编号"))

    used, his = ({f["video_chunk_id"] for f in some} for some in (every_frame, frames))
    chunks = all_rows(sp, "SELECT id, file_path FROM video_chunks WHERE {after}")
    got = ledger("screen.video")
    failed = [c["id"] for c in chunks if c["id"] not in used]
    def chunk_id(c):
        return os.path.basename(c["file_path"]).removesuffix(".mp4")

    out.append(line("video_chunks", "screen.video", kept([c for c in chunks if c["id"] in his], "screen.video", chunk_id),
                    lambda c: chunk_id(c) in got, always,
                    note=f"没帧指向的段（压失败留下的，不搬）：{failed}" if failed else ""))

    events = [e for e in all_rows(sp, "SELECT id, timestamp, event_type, app_name, window_title,"
                                      " (SELECT f.app_name FROM frames f WHERE f.id = frame_id) AS frame_app_name,"
                                      " (SELECT f.window_name FROM frames f WHERE f.id = frame_id) AS frame_window_name"
                                      " FROM ui_events WHERE {after}") if not event_dropped(sp, e)]
    got = ledger("screen.ui_event")
    out.append(line("ui_events", "screen.ui_event", kept(events, "screen.ui_event", ui_event_id),
                    lambda r: ui_event_id(r) in got, settle))

    every_run = all_rows(sp, "SELECT id, lower(hex(input_fingerprint)) AS fp, created_at AS timestamp, app_id, app_executable"
                             " FROM semantic_runs WHERE {after}")
    out_of = {r["id"] for r in every_run if run_dropped(r, first.get(r["id"]))}
    runs = {r["id"]: r for r in every_run if r["id"] not in out_of}
    got = ledger("screen.semantic_run")
    inside: dict[str, set] = {}             # 每次解析在总账里的条目，分成几条的合在一起数
    for p in got.values():
        inside.setdefault(p["input_fingerprint"], set()).update(i["local_id"] for i in p["items"])
    out.append(line("semantic_runs", "screen.semantic_run", kept(list(runs.values()), "screen.semantic_run",
                                                                   lambda r: r["fp"]), lambda r: r["fp"] in got, at))
    per_run = [{**runs[r["run_id"]], "run_id": r["run_id"], "n": r["n"]} for r in all_rows(
        sp, "SELECT run_id, count(*) AS n FROM semantic_run_items WHERE {after} GROUP BY run_id", key="run_id")
        if r["run_id"] in runs]
    out.append(line("semantic_run_items", "screen.semantic_run 的 items", kept(per_run, "screen.semantic_run",
                                                                               lambda r: r["fp"]),
                    lambda r: len(inside.get(r["fp"], ())) == r["n"], at, key="run_id",
                    weight=lambda r: r["n"], note="按解析对：那次解析的条目数；缺的是解析的编号"))

    items = {i["id"]: i for i in all_rows(sp, "SELECT id, lower(hex(version_fingerprint)) AS v, kind,"
                                               " created_at AS timestamp FROM semantic_items WHERE {after}")}
    seen_in = {r["item_id"]: r["run_id"] for r in all_rows(
        sp, "SELECT item_id, min(run_id) AS run_id FROM semantic_run_items WHERE {after} GROUP BY item_id", key="item_id")}
    his_items = [i for i in items.values() if seen_in.get(i["id"]) not in out_of]
    got = ledger(*{f"screen.{i['kind']}" for i in items.values()})

    def item_kind(i):
        return f"screen.{i['kind']}"

    out.append(line("semantic_items", "screen.<kind>", kept(his_items, item_kind, lambda r: r["v"]),
                    lambda r: r["v"] in got, at))
    every = [{**items[r["item_id"]], **r} for r in all_rows(
        sp, "SELECT item_id, actor_id FROM semantic_item_actors WHERE {after}", key="item_id") if r["item_id"] in items]
    assigned = kept([r for r in every if seen_in.get(r["item_id"]) not in out_of], item_kind, lambda r: r["v"])
    out.append(line("semantic_item_actors", "条目的 actor_id", assigned,
                    lambda r: got.get(r["v"], {}).get("actor_id") == r["actor_id"], at, key="item_id"))
    named = {(p.get("actor_id"), p.get("actor_name"), p.get("actor")) for p in got.values()}
    # 说的话全被彻底删掉了的人不算缺
    gone = {r["actor_id"] for r in every} - {r["actor_id"] for r in assigned}
    actors = [a for a in all_rows(sp, "SELECT id, name FROM semantic_actors WHERE {after}") if a["id"] not in gone]
    out.append(line("semantic_actors", "条目的 actor_name", actors,
                    lambda a: any(x[:2] == (a["id"], a["name"]) for x in named), always))
    aliases = [a for a in all_rows(sp, "SELECT id, actor_id, observed_label FROM semantic_actor_aliases WHERE {after}")
               if a["actor_id"] not in gone]
    out.append(line("semantic_actor_aliases", "条目的 actor（原样的叫法）", aliases,
                    lambda a: any((x[0], x[2]) == (a["actor_id"], a["observed_label"]) for x in named), always))

    layouts = all_rows(sp, "SELECT id, timestamp FROM display_layout WHERE {after}")
    got = ledger("screen.display_layout")
    out.append(line("display_layout", "screen.display_layout",
                    kept(layouts, "screen.display_layout", lambda r: str(t_ms(r))), lambda r: str(t_ms(r)) in got, at))

    # 帧的图：截下 JPEG_AFTER 以后，每一帧都该取得到（自己带着图，或者在搬进来的 MP4 段里）；Screenpipe 扣下截图的帧、
    # 图删了的帧（local-helper erase）没有图
    no_image = conn.execute(
        "SELECT r.ext_id FROM records r WHERE r.source_id = %s AND r.kind = 'screen.frame' AND r.t_event < %s"
        " AND r.payload->>'width' IS NOT NULL AND NOT r.gone AND r.image_erased_by IS NULL"
        " AND NOT EXISTS (SELECT 1 FROM records n WHERE n.source_id = r.source_id AND n.kind = r.kind"
        "   AND n.ext_id = r.ext_id AND n.erased_by IS NULL AND (n.t_captured, n.seq) > (r.t_captured, r.seq))"
        " AND NOT EXISTS (SELECT 1 FROM record_blobs b WHERE b.record_seq = r.seq AND b.role = 'original')"
        " AND NOT EXISTS (SELECT 1 FROM screen_frame_video v WHERE v.source_id = r.source_id AND v.frame_ext_id = r.ext_id)"
        " ORDER BY r.t_event", (SOURCE, due - JPEG_AFTER)).fetchall()
    out.append({"table": "（帧的图）", "kind": "screen.frame 的 JPEG 或 screen.video", "screenpipe": None, "ledger": None,
                "missing": [r["ext_id"] for r in no_image[:20]], "missing_count": len(no_image), "pending": 0,
                "note": f"截下 {JPEG_AFTER // timedelta(minutes=1)} 分钟以上、取不到图的帧（缺的是 ext_id）"})

    # 其余的表：用户的数据不该有没搬的
    for t in raw_sql(sp, "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name LIMIT 1000"):
        name = t["name"]
        if name in MOVED or name in INTERNAL or name.startswith(("_", "sqlite_")) or name.endswith(FTS):
            continue
        n = raw_sql(sp, f'SELECT count(*) AS n FROM "{name}" LIMIT 1')[0]["n"]
        if name not in NOT_PRODUCED:
            out.append({"table": name, "kind": None, "screenpipe": n, "ledger": 0, "missing": [], "missing_count": 1,
                        "pending": 0, "note": "新出现的表，还没定搬不搬"})
        elif n:
            out.append({"table": name, "kind": None, "screenpipe": n, "ledger": 0, "missing": [], "missing_count": n,
                        "pending": 0, "note": "有了数据，还没搬"})
    return out


def print_check(items: list[dict]) -> int:
    """打印对账结果；有缺的返回 1。"""
    names = [f"{i['table']} → {i['kind']}" if i["kind"] else i["table"] for i in items]
    width = max(map(len, names))
    print(f"{'表 → 种类'.ljust(width)}  Screenpipe     总账    缺  还没到时候")
    for name, i in zip(names, items):
        n_sp, n_lg = ("" if i[k] is None else i[k] for k in ("screenpipe", "ledger"))
        print(f"{name.ljust(width)}  {n_sp!s:>10} {n_lg!s:>8} {i['missing_count']:>5} {i['pending']:>10}  {i['note']}")
        if i["missing"]:
            print(f"{'':{width}}  缺：{i['missing']}{' …' if i['missing_count'] > len(i['missing']) else ''}")
    bad = sum(i["missing_count"] for i in items)
    print("都对上了" if not bad else f"缺 {bad} 项")
    return 1 if bad else 0


def connect() -> httpx.Client:
    """Screenpipe 的本机接口。trust_env=False：电脑上开了代理时，httpx 连 127.0.0.1 也会走代理，屏幕上的字就交给了代理程序。"""
    return httpx.Client(base_url=os.environ.get("SCREENPIPE_URL", "http://127.0.0.1:3030"), timeout=300, trust_env=False,
                        headers={"Authorization": f"Bearer {os.environ['SCREENPIPE_TOKEN']}"})


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    sp = connect()
    if sys.argv[1:] == ["check"]:
        with psycopg.connect(Settings.from_env().dsn, row_factory=dict_row) as conn:
            return print_check(check(sp, conn))
    run(sp, Client(os.environ["LOCAL_HELPER_URL"], os.environ["LOCAL_HELPER_TOKEN"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
