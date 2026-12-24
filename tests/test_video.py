"""取一帧图（local_helper/video.py 的 frame_jpeg）：文件坏了、里面没有这一帧，说得准，抛 Unreadable；ffmpeg 自己的毛病照原样抛。
坏没坏只听 unreadable 的，好的文件（一段 MP4、一张 JPEG、WebP）不说成坏的。真的 ffmpeg，文件是编的。"""

from __future__ import annotations

import base64
import subprocess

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
    for data, index in ((mp4, 0), (mp4, 11), (jpeg, 0), (WEBP, 0)):
        assert video.frame_jpeg(data, index).startswith(b"\xff\xd8") and not video.unreadable(data)


@pytest.mark.parametrize("where, code", [("空的", 183), ("头里", 234), ("一段的头里", 187), ("头一帧里", 69), ("后面一帧里", 234)])
def test_a_video_cut_off_anywhere_is_broken(mp4, where, code):
    """断在哪里 ffmpeg 退出码都不一样，都是文件坏了：不能一直重试。"""
    at = {"空的": 0, "头里": 100, "一段的头里": mp4.index(b"moof") + 96, "头一帧里": mp4.index(b"mdat") + 100, "后面一帧里": len(mp4) * 6 // 10}
    assert video.unreadable(mp4[:at[where]])
    with pytest.raises(video.Unreadable, match=f"退出码 {code}"):
        video.frame_jpeg(mp4[:at[where]], 9)


def test_a_picture_cut_off_is_broken(jpeg):
    for cut in (jpeg[:100], WEBP[:40], WEBP[:80], b"not a picture"):
        assert video.unreadable(cut)
        with pytest.raises(video.Unreadable, match="解不开"):
            video.frame_jpeg(cut)
    assert video.frame_jpeg(jpeg[:len(jpeg) // 2]).startswith(b"\xff\xd8")        # 截了一半的 JPEG 还解得出上半张：有图


def test_a_frame_that_is_not_in_a_good_file(mp4, jpeg):
    """整段是好的，就是没有这一帧（正好断在两段之间，或者编号超了）：再试也不会有。"""
    first = mp4.index(b"moof")
    whole = mp4[:mp4.index(b"moof", first + 1) - 4]
    assert video.count(whole) == 4 and not video.unreadable(whole) and video.frame_jpeg(whole, 3)
    for data, index in ((whole, 9), (mp4, 12), (jpeg, 1)):
        with pytest.raises(video.Unreadable, match=f"没有第 {index} 帧"):
            video.frame_jpeg(data, index)


@pytest.mark.parametrize("does, error", [("kill -9 $$", subprocess.CalledProcessError), ("exit 244", subprocess.CalledProcessError), ("exec sleep 60", subprocess.TimeoutExpired)])
def test_trouble_of_ffmpeg_is_not_a_broken_file(mp4, monkeypatch, tmp_path, does, error):
    """ffmpeg 被停掉、内存不够（出错退出，正数）、过了时限：文件是好的，不说成坏了。"""
    (tmp_path / "ffmpeg").write_text(f"#!/bin/sh\n{does}")
    (tmp_path / "ffmpeg").chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    monkeypatch.setattr(video, "LIMIT", 1 if "sleep" in does else 60)
    with pytest.raises(error):
        video.frame_jpeg(mp4, 3)
