"""MP4 段：取一帧、读宽高。直接调 ffmpeg / ffprobe（要在 PATH 里；launchd 的配置给了 /opt/homebrew/bin）。

Screenpipe 压的 MP4 是分段 MP4（frag_keyframe+empty_moov），从管道读就行，不用落盘。
第几帧按解码顺序数（select=eq(n,N)），不按时间戳算：和 Screenpipe 自己从压好的段里取帧的做法一样。
取出来存成 JPEG（-q:v 2）。
"""

from __future__ import annotations

import subprocess


def size(mp4: bytes) -> tuple[int, int]:
    """MP4 画面的（宽，高）。"""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                          "-of", "csv=p=0", "pipe:0"], input=mp4, capture_output=True, check=True).stdout
    w, h = out.decode().split(",")
    return int(w), int(h)


def frame_jpeg(data: bytes, index: int = 0, max_width: int | None = None) -> bytes:
    """data 里按解码顺序的第 index 帧（从 0 数），JPEG。data 也可以是一张图（JPEG、WebP），这时 index 为 0。
    max_width：比它宽就等比缩到这个宽（lanczos），不放大。"""
    vf = f"select=eq(n\\,{index})"
    if max_width:
        vf += f",scale=min({max_width}\\,iw):-2:flags=lanczos"
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", "pipe:0", "-vf", vf, "-frames:v", "1",
         "-c:v", "mjpeg", "-q:v", "2", "-f", "image2pipe", "pipe:1"],
        input=data, capture_output=True, check=True).stdout
    if not out:
        raise ValueError(f"MP4 里没有第 {index} 帧")
    return out
