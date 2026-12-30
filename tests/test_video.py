"""删除换黑帧以前看 MP4 坏没坏（local_helper/video.py）：文件坏了、断了，说得准才算坏（unreadable），坏了的整段删；ffmpeg 自己的毛病照原样抛，
不说成文件坏了，好的段不能因为它删掉。真的 ffmpeg，文件是编的。"""

from __future__ import annotations

import base64
import subprocess
import sys

import pytest

from local_helper import video

WEBP = base64.b64decode("UklGRlQAAABXRUJQVlA4IEgAAADwAwCdASpAADAAPm02mEkkIyKhIqgAgA2JZwDU9oB+AAAVGmMcPgzAAP7wsDf/8guWF1yNf/8gP+QH/ID/+PfFDYqwyAAAAAA=")   # 64×48，红的


def ffmpeg(*args: str) -> bytes:
    return subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=1:duration=12", *args, "pipe:1"], capture_output=True, check=True).stdout


@pytest.fixture(scope="module")
def mp4() -> bytes:
    """照 Screenpipe 的写法分段：12 帧，4 帧一段。"""
    return ffmpeg("-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "4", "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4")


@pytest.fixture(scope="module")
def jpeg() -> bytes:
    return ffmpeg("-frames:v", "1", "-c:v", "mjpeg", "-q:v", "2", "-f", "image2pipe")


def test_good_files_are_not_broken(mp4, jpeg):
    for data, frames in ((mp4, 12), (jpeg, 1), (WEBP, 1)):
        assert video.count(data) == frames and not video.unreadable(data)


@pytest.mark.skipif(sys.platform != "darwin", reason="旧屏幕档案的换帧使用 macOS VideoToolbox")
def test_only_the_selected_frame_is_blacked_out(mp4):
    if b"hevc_videotoolbox" not in subprocess.check_output(["ffmpeg", "-v", "error", "-encoders"]):
        pytest.skip("ffmpeg 没有 HEVC VideoToolbox 编码器")
    redacted = video.black_frames(mp4, {3})
    assert video.count(redacted) == 12 and redacted == video.black_frames(mp4, {3})
    # 独立解码并缩成灰度小图。测试图每帧都有明暗区域，只有第 4 帧应整幅为黑。
    pixels = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-vf", "scale=16:9,format=gray",
                             "-f", "rawvideo", "pipe:1"], input=redacted, capture_output=True, check=True).stdout
    assert len(pixels) == 12 * 144
    for i in range(12):
        frame = pixels[i * 144:(i + 1) * 144]
        if i == 3:
            assert max(frame) <= 4
        else:
            assert min(frame) < 32 and max(frame) > 220


@pytest.mark.parametrize("where, error", [("空的", subprocess.CalledProcessError), ("头里", video.NoFrames), ("一段的头里", subprocess.CalledProcessError),
                                          ("头一帧里", None), ("后面一帧里", None)])
def test_a_video_cut_off_anywhere_is_broken(mp4, where, error):
    """断在哪里都是文件坏了：不能一直重试。断在一帧里的还数得出几帧，数得出不说明没坏。"""
    at = {"空的": 0, "头里": 100, "一段的头里": mp4.index(b"moof") + 96, "头一帧里": mp4.index(b"mdat") + 100, "后面一帧里": len(mp4) * 6 // 10}
    cut = mp4[:at[where]]
    assert video.unreadable(cut)
    if error is None:
        assert 0 < video.count(cut) < 12
    else:
        with pytest.raises(error):
            video.count(cut)


def test_a_picture_cut_off_is_broken(jpeg):
    for cut in (jpeg[:100], WEBP[:40], WEBP[:80], b"not a picture"):
        assert video.unreadable(cut)
    assert not video.unreadable(jpeg[:len(jpeg) // 2])        # 截了一半的 JPEG 还解得出上半张：不算坏


def test_a_video_cut_between_segments_is_good_and_shorter(mp4):
    """正好断在两段之间：整段是好的，就是少了后面的帧。不算坏，少了几帧数得出来。"""
    first = mp4.index(b"moof")
    whole = mp4[:mp4.index(b"moof", first + 1) - 4]
    assert video.count(whole) == 4 and not video.unreadable(whole)


@pytest.mark.parametrize("does, error", [("kill -9 $$", subprocess.CalledProcessError), ("exit 244", subprocess.CalledProcessError), ("exec sleep 60", subprocess.TimeoutExpired)])
def test_trouble_of_ffmpeg_is_not_a_broken_file(mp4, monkeypatch, tmp_path, does, error):
    """ffmpeg 被停掉、内存不够（出错退出，正数）、过了时限：换黑帧照原样抛，文件是好的，不说成坏了。"""
    (tmp_path / "ffmpeg").write_text(f"#!/bin/sh\n{does}")
    (tmp_path / "ffmpeg").chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    monkeypatch.setattr(video, "LIMIT", 1 if "sleep" in does else 60)
    with pytest.raises(error):
        video.black_frames(mp4, {3})
    assert not video.unreadable(mp4)
