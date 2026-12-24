"""在这台 Mac 上量语音转文字（local_helper/transcribe.py，走和投影器一样的子进程）：不联网，不碰总账，不碰麦克风。

音频两种：
  · 编的：句子是编的口述备忘（要办的事、时间、人名、数字、中英文夹着说），macOS 的 say 合成，ffmpeg 转成和手机一样的
    ADTS 的 .aac（AAC、单声道、44.1 kHz、64 kbps，docs/protocol.md 的 voice.memo），句子之间留停顿。合成的声音比真人干净，量出的准确度偏乐观。
  · 模型包里自带的测试音频（真人录音，带标准答案 test_wavs/transcript.txt）。

  python scripts/asr_eval.py                 全量（约 5 分钟）：一分钟音频（2 和 4 线程）、字错率 / 词错率、30 分钟长音频，
                                             最后打出一张表和三条线过没过
  python scripts/asr_eval.py --long 0        不跑长音频
  python scripts/asr_eval.py --show          另外打出每个音频的标准答案和转出的字

量的是：模型加载用时、转写用时、内存峰值（/usr/bin/time -l 的 maximum resident set size，子进程自己的）、
中文的字错率（CER）、英文的词错率（WER）。算错率前去掉标点和空格、全角换半角、英文小写，阿拉伯数字和中文数字不互换。
换模型、改 VAD 参数就跑一遍，把数字写进 docs/语音转文字.md。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from local_helper import transcribe  # noqa: E402
from local_helper.config import Settings  # noqa: E402

ZH = [
    "明天上午十点给王建国打电话，确认合同的最后一版。",
    "下周三之前把PPT发给李老师，记得附上预算表。",
    "周五晚上七点半和张伟在三里屯吃饭，提前订位。",
    "提醒我月底交房租，一共四千八百块。",
    "买牛奶、鸡蛋和两袋大米，顺便去药店拿感冒药。",
    "跟Kevin说一下meeting改到下午三点。",
    "项目周报里要写清楚API的进度，还有服务器的费用。",
    "这周末带孩子去海洋馆，门票提前在网上买好。",
    "刘芳的生日是十二月二十号，提前一周准备礼物。",
    "车险下个月十五号到期，记得比较三家保险公司的报价。",
    "下午开会的时候问一下陈总，新的办公室什么时候能搬。",
    "把GitHub上那个bug修了，然后发一个新版本。",
    "体检预约在星期四早上八点，前一天晚上不要吃东西。",
    "给妈妈寄一箱橙子，地址是杭州西湖区文三路。",
    "读书笔记：第三章讲的是复利，每年百分之七，十年差不多翻一倍。",
]
EN = [
    "Remind me to call Sarah tomorrow at nine about the quarterly report.",
    "Pick up the dry cleaning before six and buy a birthday card for Tom.",
    "The dentist appointment moved to Thursday afternoon, so cancel the gym session.",
    "Send the invoice to Michael and ask whether the budget is still twelve thousand dollars.",
    "Book a table for four at the Italian place on Friday night.",
    "Check the flight to Shanghai next Monday and confirm the hotel reservation.",
    "Renew the passport before March, the form needs two photos.",
    "Ask David to review the pull request and merge it after the tests pass.",
    "Buy coffee beans, oat milk and a new phone charger.",
    "Follow up with the landlord about the broken heater in the kitchen.",
    "Email the slides to the whole team before the Monday standup.",
    "Water the plants on the balcony and take out the recycling.",
]
REAL = {"zh": ["fast1", "raokouling", "noise2"], "en": ["f1_noise", "noise1-en"]}   # 模型包里自带的真人录音


def sh(args: list[str]) -> bytes:
    return subprocess.run(args, capture_output=True, check=True).stdout


def voices() -> dict[str, str | None]:
    """say -v '?' 里有没有中文、英文的语音：各挑一个。"""
    names = sh(["say", "-v", "?"]).decode()
    pick = {}
    for lang, want in (("zh", ["Tingting", "Reed (Chinese (China mainland))"]), ("en", ["Samantha", "Reed (English (US))"])):
        pick[lang] = next((v for v in want if re.search(rf"^{re.escape(v)}\s", names, re.M)), None)
    return pick


def synth(work: Path, voice: str, sentences: list[str], pause: float, until_s: float) -> tuple[Path, str]:
    """合成：句子之间停 pause 秒，句子不够长就从头再念，直到至少 until_s 秒。返回（.aac，标准答案）。"""
    silence = work / f"silence-{pause}.wav"
    if not silence.exists():
        sh(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=22050:cl=mono", "-t", str(pause), "-c:a", "pcm_s16le",
            str(silence)])
    parts, said, total, i = [], [], 0.0, 0
    while total < until_s:
        s = sentences[i % len(sentences)]
        wav = work / f"{voice.split()[0]}-{i % len(sentences)}.wav"
        if not wav.exists():
            sh(["say", "-v", voice, "--data-format=LEI16@22050", "-o", str(wav), s])
        parts += [wav, silence]
        said.append(s)
        with wave.open(str(wav)) as w:
            total += w.getnframes() / w.getframerate() + pause
        i += 1
    lst = work / "list.txt"
    lst.write_text("".join(f"file '{p}'\n" for p in parts))
    out = work / f"{voice.split()[0]}-{len(said)}-{until_s:.0f}.aac"
    sh(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c:a", "aac", "-b:a", "64k",
        "-ar", "44100", "-ac", "1", "-f", "adts", str(out)])
    return out, " ".join(said)


def run(models: Path, audio: Path, threads: int) -> dict:
    """和投影器一样起子进程转一个文件，外面套 /usr/bin/time -l 量内存峰值。"""
    p = subprocess.run(["/usr/bin/time", "-l", sys.executable, "-I", "-m", "local_helper.transcribe", str(models),
                        str(audio), "--threads", str(threads)], capture_output=True)
    err = p.stderr.decode("utf-8", "replace")
    if p.returncode != 0:
        raise SystemExit(f"转写失败：{err[-2000:]}")
    *segs, end = [json.loads(x) for x in p.stdout.decode().split("\n") if x]
    rss = int(re.search(r"(\d+)\s+maximum resident set size", err).group(1))
    wall = float(re.search(r"([\d.]+) real", err).group(1))
    return {**end, "wall_s": wall, "rss_gb": rss / 1e9, "text": " ".join(s["text"] for s in segs), "segments": len(segs),
            "longest_s": max((s["end"] - s["start"] for s in segs), default=0)}


def norm(text: str, lang: str) -> list[str]:
    """去掉标点、空格，全角换半角，小写。中文按字（英文单词算一个），英文按词。"""
    t = unicodedata.normalize("NFKC", text).lower()
    t = "".join(c if not unicodedata.category(c).startswith(("P", "S")) else " " for c in t)
    if lang == "en":
        return t.split()
    return re.findall(r"[a-z0-9]+|\S", t)


def errors(ref: list[str], hyp: list[str]) -> int:
    """编辑距离（替换、漏、多各算 1）。按行算，一行里“多出来”那一项用累计最小值一次算完。"""
    if not ref:
        return len(hyp)
    prev = np.arange(len(hyp) + 1)
    h = np.array(hyp, dtype=object)
    idx = np.arange(len(hyp) + 1)
    for i, r in enumerate(ref, 1):
        cand = np.empty(len(hyp) + 1, dtype=np.int64)
        cand[0] = i
        cand[1:] = np.minimum(prev[1:] + 1, prev[:-1] + (h != r))
        prev = np.minimum.accumulate(cand - idx) + idx
    return int(prev[-1])


def rate(ref: str, hyp: str, lang: str) -> tuple[float, int, int]:
    r, h = norm(ref, lang), norm(hyp, lang)
    e = errors(r, h)
    return e / len(r), e, len(r)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", type=Path, default=Path(Settings.from_env().models_dir))
    ap.add_argument("--long", type=float, default=30, help="长音频几分钟；0 不跑")
    ap.add_argument("--show", action="store_true", help="打出标准答案和转出的字")
    args = ap.parse_args()
    print(f"开始时的负载（1、5、15 分钟）：{' '.join(f'{x:.1f}' for x in os.getloadavg())}，{os.cpu_count()} 个核")
    test_wavs = args.models / transcribe.MODEL / "test_wavs"
    answers = dict(line.split(" ", 1) for line in (test_wavs / "transcript.txt").read_text().splitlines() if " " in line)
    v = voices()
    print(f"语音：中文 {v['zh'] or '（没有）'}，英文 {v['en'] or '（没有）'}")
    rows = []

    with tempfile.TemporaryDirectory(prefix="asr-eval-") as tmp:
        work = Path(tmp)
        one = {}
        for lang, sentences in (("zh", ZH), ("en", EN)):
            if v[lang]:
                one[lang] = synth(work, v[lang], sentences, 1.0, 60)
        # 一分钟：2 和 4 线程各一遍
        for lang, (audio, ref) in one.items():
            for threads in (2, 4):
                r = run(args.models, audio, threads)
                e, n_err, n = rate(ref, r["text"], lang)
                rows.append((f"编的{'中文' if lang == 'zh' else '英文'}（{v[lang]}）", threads, r, e, n_err, n))
                if args.show:
                    print(f"\n[{lang} {threads} 线程] 参考：{ref}\n转出：{r['text']}")
        # 模型包里自带的真人录音
        for lang, names in REAL.items():
            for name in names:
                r = run(args.models, test_wavs / f"{name}.wav", 2)
                e, n_err, n = rate(answers[f"{name}.wav"], r["text"], lang)
                rows.append((f"自带真人录音 {name}.wav", 2, r, e, n_err, n))
                if args.show:
                    print(f"\n[{name}] 参考：{answers[name + '.wav']}\n转出：{r['text']}")
        # 长音频：中文句子反复念，句子之间停 1.5 秒
        if args.long and v["zh"]:
            audio, ref = synth(work, v["zh"], ZH, 1.5, args.long * 60)
            for threads in (2,):
                r = run(args.models, audio, threads)
                e, n_err, n = rate(ref, r["text"], "zh")
                rows.append((f"编的中文长音频（{args.long:.0f} 分钟）", threads, r, e, n_err, n))

    print("\n| 音频 | 线程 | 音频秒数 | 加载 | 转写 | 每分钟音频 | 整个子进程 | 内存峰值 | 段数 | 最长一段 | 错率 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for name, threads, r, e, n_err, n in rows:
        unit = "词" if "英文" in name or any(x in name for x in REAL["en"]) else "字"
        print(f"| {name} | {threads} | {r['audio_s']:.1f} | {r['load_s']:.1f} 秒 | {r['took_s']:.1f} 秒 |"
              f" {r['took_s'] / r['audio_s'] * 60:.1f} 秒 | {r['wall_s']:.1f} 秒 | {r['rss_gb']:.2f} GB | {r['segments']} |"
              f" {r['longest_s']:.1f} 秒 | {e:.1%}（{n_err}/{n} {unit}） |")
    print(f"结束时的负载：{' '.join(f'{x:.1f}' for x in os.getloadavg())}")

    # 三条线：一分钟音频要 30 秒以上才转完、内存峰值超过 4 GB、编的中文字错率超过 10%（没有中文语音时用自带的中文录音）
    minute = max(r["took_s"] / r["audio_s"] * 60 for name, t, r, *_ in rows if t == transcribe.THREADS)
    peak = max(r["rss_gb"] for _, _, r, *_ in rows)
    zh = [x for x in rows if x[0].startswith("编的中文（")] or [x for x in rows if any(n in x[0] for n in REAL["zh"])]
    cer = sum(x[4] for x in zh) / sum(x[5] for x in zh)
    print(f"\n三条线（{transcribe.THREADS} 线程）：一分钟音频转完要多久，上面各个音频里最慢的 {minute:.1f} 秒（线 30 秒）"
          f"{'过' if minute <= 30 else '不过'}；"
          f"内存峰值 {peak:.2f} GB（线 4 GB）{'过' if peak <= 4 else '不过'}；"
          f"中文字错率 {cer:.1%}（线 10%）{'过' if cer <= 0.10 else '不过'}")


if __name__ == "__main__":
    main()
