"""MP4 段：取一帧、读宽高、数帧、把几帧换成黑帧。直接调 ffmpeg / ffprobe（要在 PATH 里；launchd 的配置给了 /opt/homebrew/bin）。

Screenpipe 压的 MP4 是分段 MP4（frag_keyframe+empty_moov），从管道读就行，不用落盘。
第几帧按解码顺序数（select=eq(n,N)），不按时间戳算：和 Screenpipe 自己从压好的段里取帧的做法一样。
取出来存成 JPEG（-q:v 2）。

读截图的文件（read）：删除刚编出来、换了黑帧的新 MP4，提交以后才从 tmp/ 放进文件库（erase.py）。放进去以前那一会儿，
投影器可能已经指向它了：这时读编它的原文件（新的放进去以前不删）。没删的帧在两个文件里位置一样、画面一样；
删了的帧不会来读（帧的记录已经标了删除，读图接口回 404，投影器也不列它）。
"""

from __future__ import annotations

import subprocess

from .blobstore import BlobStore, blob_key

BROKEN = {183, 187}      # ffmpeg 的退出码，说的都是输入的文件：数据不对（AVERROR_INVALIDDATA 的最低一个字节）、头没写完就断了（AVERROR_EOF 的）。没起来、没权限、内存不够、被停掉的都是别的数
LIMIT = 120        # ffmpeg、ffprobe 做一件事最多多少秒（一段换黑帧约 1 秒）：坏文件能让它们一直不返回，过了就停掉，抛 subprocess.TimeoutExpired


class Unreadable(ValueError):
    """这个文件坏了、解不开，或者里面没有要的那一帧：再试也一样。命令出错不等于文件坏了（内存不够、被停掉也出错），坏没坏只听 unreadable 的。"""


class NoFrames(Unreadable):
    """ffprobe 好好地跑完了，说这个 MP4 里一帧画面都没有。"""


def source(conn, store: BlobStore, sha256: str) -> tuple[str, list[int]]:
    """一个截图文件（帧自带的图或 MP4 段）从文件库的哪个 key 读：（key，读的是原文件时新文件里换黑了的帧）。"""
    key = blob_key(sha256)
    if store.has(key):
        return key, []
    r = conn.execute("SELECT from_key, black FROM erase_files WHERE key = %s AND from_key IS NOT NULL AND done_at IS NULL",
                     (key,)).fetchone()
    return (r["from_key"], r["black"]) if r else (key, [])


def read(conn, store: BlobStore, sha256: str) -> bytes:
    """读一个截图文件，只用来取没删的帧（见 source）。认出要读原文件以后，新文件正好放了进去、原文件正好删了：再认一次。"""
    try:
        return store.get_bytes(source(conn, store, sha256)[0])
    except FileNotFoundError:
        return store.get_bytes(source(conn, store, sha256)[0])


def size(mp4: bytes) -> tuple[int, int]:
    """MP4 画面的（宽，高）。"""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                          "-of", "csv=p=0", "pipe:0"], input=mp4, capture_output=True, check=True, timeout=LIMIT).stdout
    w, h = out.decode().split(",")
    return int(w), int(h)


def frame_jpeg(data: bytes, index: int = 0, max_width: int | None = None) -> bytes:
    """data 里按解码顺序的第 index 帧（从 0 数），JPEG。data 也可以是一张图（JPEG、WebP），这时 index 为 0。
    max_width：比它宽就等比缩到这个宽（lanczos），不放大。
    文件坏了、没有这一帧：抛 Unreadable。取图出了错、看不出文件有坏的：照原样抛 subprocess 的错。"""
    vf = f"select=eq(n\\,{index})"
    if max_width:
        vf += f",scale=min({max_width}\\,iw):-2:flags=lanczos"
    p = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", "pipe:0", "-vf", vf, "-frames:v", "1",
         "-c:v", "mjpeg", "-q:v", "2", "-f", "image2pipe", "pipe:1"],
        input=data, capture_output=True, timeout=LIMIT)
    if p.returncode and unreadable(data):
        said = " ".join(p.stderr.decode("utf-8", "replace").strip().splitlines()[-3:])
        raise Unreadable(f"ffmpeg 解不开（退出码 {p.returncode}）：{said[-500:]}")
    if not p.stdout and (p.returncode == 0 or index >= count(data)):       # 没有这一帧，ffmpeg 多半也是出错退出（234）
        raise Unreadable(f"里面没有第 {index} 帧")
    p.check_returncode()
    return p.stdout


def count(mp4: bytes) -> int:
    """MP4 里有几帧：数视频的包（一帧一个包），不解码。2560×1440、100 帧一段约 0.02 秒（一帧一帧解要约 0.9 秒）。
    空文件、不是 MP4 报错；里面没有画面（只写了个头就断了的）抛 NoFrames。"""
    out = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0", "-show_entries",
                          "stream=nb_read_packets", "-of", "csv=p=0", "pipe:0"], input=mp4, capture_output=True, check=True,
                         timeout=LIMIT).stdout
    if out.strip() in (b"", b"N/A"):
        raise NoFrames("MP4 里没有画面")
    return int(out)


def unreadable(data: bytes) -> bool:
    """这个 MP4（或者一张图）坏了、解不开。只认说得准的两样：里面一帧都没有（NoFrames）；单独从头解码一遍，ffmpeg 说数据不对、断了（BROKEN）。
    别的（没起来、被停掉、内存不够、两分钟没做完）分不清是文件还是这台机器的事：不算坏，好的段不能因为它整段删掉。"""
    try:
        count(data)
    except NoFrames:
        return True
    except (subprocess.SubprocessError, ValueError):
        pass                    # ffprobe 出什么错都是 1，看不出是谁的事：看下面
    try:
        return subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", "pipe:0", "-map", "0:v:0", "-f", "null", "-"],
                              input=data, capture_output=True, timeout=LIMIT).returncode in BROKEN
    except subprocess.TimeoutExpired:
        return False


def black_frames(mp4: bytes, indices: set[int]) -> bytes:
    """MP4 段里按解码顺序的这几帧（从 0 数）换成黑帧，整段重新编码：帧数、每一帧的时间都不变，别的帧还在原来的位置。
    编码照 Screenpipe 的最高画质：HEVC 硬件编码（-q:v 85）、每 25 帧一张关键帧、没有 B 帧、分段 MP4。硬件编码器写进去的附加信息
    （SEI，39）每次有一个字节不一样，去掉它：同一段再换一遍，文件一模一样，再搬过来也不会变成新的一版。
    实测 2560×1440、100 帧一段约 1 秒，留下的帧和原来比 SSIM 0.999、PSNR 约 57 dB（docs/删除.md）。"""
    enable = "+".join(f"eq(n,{i})" for i in sorted(indices))
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-i", "pipe:0",
         "-vf", f"drawbox=x=0:y=0:w=iw:h=ih:color=black:t=fill:enable='{enable}'", "-fps_mode", "passthrough",
         "-c:v", "hevc_videotoolbox", "-q:v", "85", "-bf", "0", "-g", "25", "-bsf:v", "filter_units=remove_types=39", "-tag:v", "hvc1",
         "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", "pipe:1"],
        input=mp4, capture_output=True, check=True, timeout=LIMIT).stdout
