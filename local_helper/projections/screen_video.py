"""帧 → MP4 段：每一帧的图在哪个 MP4 段的第几帧。

Screenpipe 把放满 10 分钟的截图（JPEG）压成 MP4 段，搬运器把每一段上传成一条 screen.video：
MP4 本身是它的文件，payload.frames 列着段里每一帧（screen.frame 的 ext_id）和它在 MP4 里是第几帧。
这个投影器把它展开成表 screen_frame_video，读图（/v1/frames/{seq}/image）时用。
一帧可以列在几段里（同一批截图又压了一次）：各记一行，读图时认编号最大的那段。
删掉的帧（erase.py：MP4 里换成了黑帧，payload 里这一帧记着 erased）不展开：这一帧没有图了。
"""

from __future__ import annotations

from psycopg import Cursor

from . import Ctx, Projector

VIDEO = "screen.video"


class ScreenVideoProjector(Projector):
    name = "screen_video"
    version = 2              # 2：一帧列在几段里的，每段都记
    tables = ("screen_frame_video",)

    def wants(self, rec: dict) -> bool:
        return rec["kind"] == VIDEO

    def clear(self, cur: Cursor, rec: dict, seqs: list[int]) -> None:
        if rec["kind"] != VIDEO:    # 删除时各投影器都会被叫来清（projections._forget）：只清自己的种类
            return
        cur.execute("DELETE FROM screen_frame_video WHERE source_id = %s AND video_ext_id = %s",
                    (rec["source_id"], rec["ext_id"]))

    def project(self, ctx: Ctx, cur: Cursor, head: dict) -> None:
        sha = next(b["sha256"] for b in head["blobs"] if b["role"] == "original")
        cur.executemany(
            "INSERT INTO screen_frame_video (source_id, frame_ext_id, video_ext_id, video_seq, offset_index, sha256)"
            " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",       # 同一段里把一帧列了两次的，算头一次
            [(head["source_id"], f["ext_id"], head["ext_id"], head["seq"], f["offset_index"], sha)
             for f in head["payload"]["frames"] if not f.get("erased")])
