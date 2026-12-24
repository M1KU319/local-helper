"""语音转文字：一个音频文件进去，出分段的文字和每段的起止秒数。全在这台 Mac 上跑，不联网（docs/语音转文字.md）。

sherpa-onnx（k2-fsa，Apache-2.0）+ Qwen3-ASR-0.6B int8 + Silero VAD，照官方例子
python-api-examples/generate-subtitles.py 的做法：ffmpeg 把音频解成 16 kHz 单声道 16 位 PCM，从管道一次读 10 秒，
按 VAD 的窗口一块一块喂给 VAD；VAD 切出一段说话就转这一段。内存不跟着录音长度涨，不落临时文件。
VAD 的参数照官方文档里这个模型转长文件的写法：阈值 0.2、说话至少 0.2 秒；停顿 0.5 秒断开、过 20 秒把阈值提到 0.9 是默认值
（实测不停顿地念，也在 24 秒左右切开）。一段 25 秒的说话约 310 个音频 token（每秒 12.5 个），连提示词和转出的字放得进 1024。
音频是什么格式不看（mime、扩展名都不看），交给 ffmpeg 认：m4a、ADTS 的 AAC、CAF 里的 PCM 都试过。

转写在单独的子进程里跑（python -I -m local_helper.transcribe 模型目录 音频），转完就退出：模型约 1 GB，不常驻；
原生库出毛病只坏这一条。子进程一段一行 JSON（start、end 秒，text）写到 stdout，最后一行是
{"audio_s", "load_s", "took_s"}（音频几秒、加载用时、转写用时）。
父进程（投影器 voice_transcripts 的后台活）用 run() 起它。

没转成分两种：
  · 录音坏了（Failed）：ffmpeg 起来了、自己退出了，说解不开。子进程用约好的退出码 BAD 说这件事。再转也一样，记在这一条上。
  · 别的（Stopped）：子进程没起好、被杀掉、别的退出码，ffmpeg 一分钟没解出声音来（报错的字不算），整个子进程过了 LIMIT（都杀掉）。
    多半是这台 Mac 的毛病，不记在这一条上：它照样等着，先转别的，过后再转它（projections/voice.py）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import select
import subprocess
import sys
import time
from itertools import chain
from pathlib import Path
from typing import Iterator

from .client import storable

MODEL = "sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25"
VAD_MODEL = "silero_vad.onnx"
RATE = 16000
THREADS = 2               # 实测一分钟音频 2 线程约 6 秒、4 线程约 4.7 秒：留核给别的常驻任务
MAX_TOTAL_LEN = 1024      # 提示词 + 音频 token + 转出的字，最多这么多 token
MAX_NEW_TOKENS = 512      # 一段最多转出这么多 token
VAD = {"threshold": 0.2, "min_speech_duration": 0.2, "min_silence_duration": 0.5, "max_speech_duration": 20}
READ = RATE * 10          # 一次从 ffmpeg 读多少个采样
QUIET = 60                # 等了 ffmpeg 这么多秒，没解出一点声音来，就是卡住了
LIMIT = 2 * 3600          # 转一条最多几秒。实测 4 小时的录音约 28 分钟，这么久够转 16 小时的
BAD = 3                   # 子进程的退出码：录音坏了
# 模型和切段的做法：一变，投影器 voice_transcripts 的指纹就变，清空重转
VERSION = f"{MODEL}|vad={json.dumps(VAD, sort_keys=True)}|len={MAX_TOTAL_LEN}/{MAX_NEW_TOKENS}"


class Failed(Exception):
    """录音坏了：ffmpeg 说解不开。里面是它最后说的话。"""


class Stopped(Exception):
    """没转完，不知道怪不怪录音。里面只有我们自己写的话：退出码、出错的类型，没有录音里的字。"""


def paths(models: Path) -> dict[str, Path]:
    """模型目录里要用的文件。少了直接报错。"""
    d = models / MODEL
    out = {"conv_frontend": d / "conv_frontend.onnx", "encoder": d / "encoder.int8.onnx",
           "decoder": d / "decoder.int8.onnx", "tokenizer": d / "tokenizer", "vad": models / VAD_MODEL}
    missing = [str(p) for p in out.values() if not p.exists()]
    if missing:
        raise FileNotFoundError(f"语音转文字的模型没装（装法见 docs/语音转文字.md）：{'、'.join(missing)}")
    return out


def pcm(audio: Path) -> Iterator[bytes]:
    """ffmpeg 解出来的声音（16 kHz 单声道 16 位），一次 READ 个采样。声音和报错一起收：只收一头的话，坏录音的报错
    写满管道，两边就互相等死。报错只留最后 500 字节。等 QUIET 秒没有新的声音就停，只是一直报错的也停；
    我们自己在转写（yield 出去）、没去读的那段时间不算。不管怎么结束，ffmpeg 都收掉。"""
    sound, err = bytearray(), b""
    with subprocess.Popen(["ffmpeg", "-nostdin", "-v", "error", "-i", str(audio), "-f", "s16le", "-acodec", "pcm_s16le",
                           "-ac", "1", "-ar", str(RATE), "-"], stdout=subprocess.PIPE, stderr=subprocess.PIPE) as ffmpeg:
        try:
            pipes = [ffmpeg.stdout, ffmpeg.stderr]
            heard = time.monotonic()
            while pipes:
                for pipe in select.select(pipes, [], [], max(0, heard + QUIET - time.monotonic()))[0]:
                    data = os.read(pipe.fileno(), 1 << 16)
                    if not data:
                        pipes.remove(pipe)
                    elif pipe is ffmpeg.stderr:
                        err = (err + data)[-500:]
                    else:
                        sound += data
                        heard = time.monotonic()
                if time.monotonic() - heard >= QUIET:
                    raise RuntimeError(f"ffmpeg 解这个文件，{QUIET} 秒没解出声音来：{err.decode('utf-8', 'replace')}")
                while len(sound) >= READ * 2:           # 16 位：一个采样 2 字节
                    yield bytes(sound[:READ * 2])
                    del sound[:READ * 2]
                    heard = time.monotonic()
            if (code := ffmpeg.wait(QUIET)) > 0:
                raise Failed(f"ffmpeg 解不开这个文件（退出码 {code}）：{err.decode('utf-8', 'replace').strip()}")
            if code < 0:
                raise RuntimeError(f"ffmpeg 被杀掉了（信号 {-code}）")
            if sound:
                yield bytes(sound)
        finally:
            ffmpeg.kill()


class Transcriber:
    """在本进程里加载模型和 VAD，一个一个文件转。只在子进程（和 scripts/asr_eval.py）里用。"""

    def __init__(self, models: Path, threads: int = THREADS):
        import sherpa_onnx

        p = paths(models)
        self.sherpa = sherpa_onnx
        self.recognizer = sherpa_onnx.OfflineRecognizer.from_qwen3_asr(
            conv_frontend=str(p["conv_frontend"]), encoder=str(p["encoder"]), decoder=str(p["decoder"]),
            tokenizer=str(p["tokenizer"]), num_threads=threads, max_total_len=MAX_TOTAL_LEN,
            max_new_tokens=MAX_NEW_TOKENS)
        self.vad = sherpa_onnx.VadModelConfig()
        self.vad.silero_vad.model = str(p["vad"])
        for k, v in VAD.items():
            setattr(self.vad.silero_vad, k, v)
        self.vad.sample_rate = RATE
        self.audio_s = 0.0

    def segments(self, audio: Path) -> Iterator[dict]:
        """一段一段转：{"start", "end", "text"}（秒）。没转出字的段不给。转完 self.audio_s 是音频有几秒。"""
        import numpy as np

        vad = self.sherpa.VoiceActivityDetector(self.vad, buffer_size_in_seconds=100)
        window = self.vad.silero_vad.window_size
        buffer, total = np.zeros(0, dtype=np.float32), 0
        for data in chain(pcm(audio), [b""]):       # 最后那个空的：放完了
            if not data:
                vad.flush()
            else:
                samples = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768
                total += len(samples)
                buffer = np.concatenate([buffer, samples])
                n = len(buffer) // window * window
                for i in range(0, n, window):
                    vad.accept_waveform(buffer[i:i + window])
                buffer = buffer[n:]
            while not vad.empty():
                start, samples = vad.front.start, vad.front.samples
                stream = self.recognizer.create_stream()
                stream.accept_waveform(RATE, samples)
                self.recognizer.decode_stream(stream)
                vad.pop()
                text = stream.result.text.strip()
                if text:
                    yield {"start": round(start / RATE, 2), "end": round((start + len(samples)) / RATE, 2), "text": text}
        self.audio_s = round(total / RATE, 2)


def run(models: Path, audio: Path, threads: int = THREADS) -> dict:
    """起子进程转一个文件。返回 {"segments": [{start, end, text}], "text": 全文（一段一行）, "audio_s", "load_s"}。
    模型没装、没有这个录音文件：直接报错（FileNotFoundError），不起子进程。没转成：抛 Failed 或 Stopped（见文件开头）。"""
    paths(models)
    audio.stat()
    try:
        p = subprocess.run([sys.executable, "-I", "-m", "local_helper.transcribe", str(models), str(audio),
                            "--threads", str(threads)], capture_output=True, timeout=LIMIT)
    except subprocess.TimeoutExpired:
        raise Stopped(f"转写过了时限：{LIMIT} 秒还没转完，杀掉了") from None
    err = p.stderr.decode("utf-8", "replace")
    if p.returncode == BAD:
        raise Failed(storable(err[-1500:].strip()))
    if p.returncode != 0:
        kind = re.findall(r"^(?:\w+\.)*(\w+(?:Error|Exception|Expired))\b", err, re.M)[-1:]
        raise Stopped(f"转写的子进程没转完：{'，'.join([f'退出码 {p.returncode}', *kind])}")
    *segs, end = storable([json.loads(x) for x in p.stdout.decode().split("\n") if x])      # 只按换行分：转出的字里可以有别的分行符（U+2028）
    return {"segments": segs, "text": "\n".join(s["text"] for s in segs), "audio_s": end["audio_s"],
            "load_s": end["load_s"]}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m local_helper.transcribe", description="转一个音频文件（子进程用）")
    ap.add_argument("models", type=Path, help="模型目录（里面是 Qwen3-ASR 的目录和 silero_vad.onnx）")
    ap.add_argument("audio", type=Path)
    ap.add_argument("--threads", type=int, default=THREADS)
    args = ap.parse_args(argv)
    t0 = time.monotonic()
    t = Transcriber(args.models, args.threads)
    t1 = time.monotonic()
    try:
        for s in t.segments(args.audio):
            print(json.dumps(s, ensure_ascii=False), flush=True)
    except Failed as e:
        print(e, file=sys.stderr)
        sys.exit(BAD)
    print(json.dumps({"audio_s": t.audio_s, "load_s": round(t1 - t0, 2), "took_s": round(time.monotonic() - t1, 2)}))


if __name__ == "__main__":
    main()
