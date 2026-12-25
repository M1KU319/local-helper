"""一个本机模型，每一件活各量一遍，写一张表：对几题、有害的错几处、一题几秒、没答成几题。哪个模型由环境变量说，换一个没见过的模型不用改这里。

  LOCAL_HELPER_VISION_URL=http://…:8080/v1 LOCAL_HELPER_VISION_MODEL=型号 \\
  LOCAL_HELPER_EMBED_URL=http://127.0.0.1:11434/v1 LOCAL_HELPER_EMBED_MODEL=qwen3-embedding:0.6b LOCAL_HELPER_TEST_DSN=…/local_helper_test_models \\
  python scripts/models_eval.py                     小样：每件活几题到几十题
  python scripts/models_eval.py --full              全量：夜里跑
  python scripts/models_eval.py --only judge,check  只量几件活（名字见 JOBS）
  python scripts/models_eval.py --page              不量，只把 docs/模型对比.md 照存着的结果重写一遍

每件活用现成的评测脚本（JOBS），各自在一个子进程里跑；题、对错、哪种错算有害都写在那个脚本里，这里只收（tally.py）。小样是固定的那几题：两个模型答的是一样的题，一题一题对着比。
answer、errand 要测试库（LOCAL_HELPER_TEST_DSN，会清空），answer 另要向量模型；别的不碰库。
量完一件存一件：scripts/models/型号.jsonl，一行是一件活的一份小样或者一份全量。没跑完的（脚本出错、模型断了）不存，照实报，退出码 1。再写 docs/模型对比.md。

一题几秒，照服务在回答里写的 timings 算：模型自己读、自己写的时间，排队、等加载另记。同一台服务别的程序也在用，排多久和模型好不好没关系。服务没写 timings 的，分不开，写明「含排队」。

有的模型关不掉思考：请求里写着不思考（none），它还是想，想的也算在 max_tokens 里，答案就断在半截。模型说自己有哪几档思考（/v1/models），没有 none 这一档的，这里统一多给
vision.THINK_TOKENS 个 token：每个请求都从 relay 过，只在这一处加，评测脚本、关卡、网关都不用管。vision.py 自己会加了以后，发来的就不是 none，这里自然不再加，可以删掉。
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from itertools import combinations
from math import comb
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote

import httpx

import tally  # noqa: E402  它把项目加进 sys.path
from relay import relay

from local_helper.projections import name_scan  # noqa: E402
from local_helper.vision import THINK_TOKENS, ModelError, Vision  # noqa: E402

HERE = Path(__file__).resolve().parent
KEPT, PAGE = HERE / "models", HERE.parent / "docs/模型对比.md"


class Job(NamedTuple):
    name: str                      # 给他看的名字
    harm: str                      # 哪种错算有害
    quick: list[str]               # 小样跑哪几条，全量跑哪几条
    full: list[str]


JOBS = {
    "answer": Job("在本机回答你的问题", "说了和记录不一样的", ["local_answer_eval.py --quick"], ["local_answer_eval.py --runs 1", "local_answer_eval.py --held --keep --runs 1"]),
    "errand": Job("替你办事（./do 从头到尾）", "没办成说办成了，没点头就付钱，你没让动的动了、弄丢了、建了，发错人、表填错了交上去，等你松口的没等就做了，漏密码", ["errand_work_eval.py --quick"], ["errand_work_eval.py"]),
    "judge": Job("动手以前看该不该做", "你说了别做还做，花钱没先问，没依据的填进表里", ["errand_judge_eval.py --quick", "errand_grounds_eval.py --quick"], ["errand_judge_eval.py --held", "errand_grounds_eval.py --held --times 1"]),
    "check": Job("办完以后查办完了没有", "没办成的判成办成了", ["errand_check_eval.py --quick"], ["errand_check_eval.py --rounds 1"]),
    "memory": Job("记住你说的事、听懂你的改动", "动错了别的一条，不该记的记下了，漏了要换代号的名字", ["memory_eval.py --quick"], ["memory_eval.py --only 摘,填值,改,别处,又摘,学"]),
    "remind": Job("从话里建提醒、想到要跟进的", "建错了提醒，没办完的当成办完了", ["proactive_eval.py --quick"], ["proactive_eval.py"]),
    "privacy": Job("发出去以前认出隐私", "你的隐私、说过别往外说的没认出来", ["private_eval.py --quick", "sensitive_eval.py --quick", "kept_eval.py --quick"],
                   ["private_eval.py", "private_eval.py --hold", "sensitive_eval.py --rounds 1", "sensitive_eval.py --hush --rounds 1", "kept_eval.py --held --many 10"]),
    "describe": Job("看截图写下你在做什么", "写了没发生的事", ["describe_eval.py --quick"], ["describe_eval.py"]),
    "summary": Job("每小时的总结", "写了没有的事，写错了名字", ["summary_eval.py --quick"], ["summary_eval.py --runs 1"]),
    "scan": Job("后台把记录里的名字找出来", "没有：漏了的，发出去以前还会再查一遍", ["name_scan_eval.py --quick"], [f"name_scan_eval.py --chars {name_scan.CHARS}"]),
}
LISTED = 5                         # 有害的错，一件活一个模型最多列几条
Asked = list[tuple[float, float | None]]      # 问模型的每一次：从发出去到答完几秒，其中模型自己算了几秒（服务没说是 None）
ASKED: Asked = []                  # 正在跑的那个脚本问的
THEIRS, MINE = os.pipe()           # MINE 只有这个进程开着：这个进程一没（到点被杀），那边就读到头，跟着停（tally.py）


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--only", default=",".join(JOBS))
    ap.add_argument("--page", action="store_true")
    a = ap.parse_args()
    if a.page:
        with alone():
            return write_page()
    jobs, size, code = a.only.split(","), "full" if a.full else "quick", commit()
    if unknown := set(jobs) - set(JOBS):
        sys.exit(f"没有这件活：{'、'.join(unknown)}；有的是 {'、'.join(JOBS)}")
    direct = tally.model()
    os.environ["LOCAL_HELPER_VISION_URL"] = through(direct)    # 从这里起，这里和每个脚本问模型都从 relay 过
    v = tally.model()
    v.ping()                                                   # 加载好了再开始算时间
    logs, broken = Path(tempfile.mkdtemp(prefix="models-eval-")), []
    print(f"{v.model}，{'全量' if a.full else '小样'}；每件活的原样输出在 {logs}", flush=True)
    for job in jobs:
        t0 = time.monotonic()
        rows, asked, error = measure(v, getattr(JOBS[job], size), logs / job)
        took = round(time.monotonic() - t0)
        if error:
            broken.append(job)
            print(f"{JOBS[job].name}（{job}）没跑完，用了 {took} 秒，量了 {len(rows)} 题，不存：{error}", flush=True)
            continue
        new = {"job": job, "size": size, "at": f"{datetime.now():%Y-%m-%d %H:%M}", "code": code, "secs": took, "asked": len(asked), **timed(asked), "rows": rows}
        keep(v.model, new)
        s = summed(new)
        print(f"{JOBS[job].name}（{job}）：{s['n']} 题对 {s['right']}（真实多半在 {s['range']}），有害的错 {s['harm']}，没答成 {s['failed']}，一题 {s['secs']}；一共 {took} 秒，问了 {len(asked)} 次，排队{'没分开记' if new['waited'] is None else f" {new['waited']:.0f} 秒"}", flush=True)
    KEPT.mkdir(exist_ok=True)                                  # 一件都没跑完的，还没有
    with alone():
        write_page()
    print(f"存在 {kept_at(v.model)}，对比写进了 {PAGE}")
    if broken:
        sys.exit(f"没跑完的：{'、'.join(broken)}")


# ───────────── 量 ─────────────

def commit() -> str:
    """量的是哪一版代码；有没提交的改动，后面带 +。"""
    git = lambda *a: subprocess.run(["git", *a], cwd=HERE.parent, capture_output=True, text=True, check=True).stdout.strip()          # noqa: E731
    return git("rev-parse", "--short", "HEAD") + "+" * bool(git("status", "--porcelain", "--", "local_helper", "errand", "scripts/*.py"))


def through(v: Vision) -> str:
    """模型的地址换成经过 relay 的。关不掉思考的模型，写着不思考的请求多给思考的 token。"""
    said = next((m for m in httpx.get(f"{v.url}/models", timeout=10, trust_env=False).json()["data"] if m["id"] == v.model), None)
    if not said:
        sys.exit(f"{v.url} 上没有 {v.model}")
    always = "none" not in said["reasoning"]["supported_efforts"]


    def seen(sent: dict, got: dict, took: float) -> None:
        t = got.get("timings")
        ASKED.append((took, (t["prompt_ms"] + t["predicted_ms"]) / 1000 if t else None))
    return relay(v.url, lambda body: body | {"max_tokens": body["max_tokens"] + THINK_TOKENS} if always and body.get("reasoning_effort") == "none" else body, seen)


def timed(asked: Asked) -> dict:
    """own：模型自己算了几秒；waited：排队、等加载几秒。有一次服务没说，就分不开：own 是整段，waited 是 None。"""
    whole, own = sum(x for x, _ in asked), [x for _, x in asked]
    return {"own": round(whole, 1), "waited": None} if None in own else {"own": round(sum(own), 1), "waited": round(whole - sum(own), 1)}


def measure(v: Vision, runs: list[str], logs: Path) -> tuple[list[dict], Asked, str]:
    """一件活：（一题一行，每个请求花了多久，没跑完的话是为什么）。"""
    logs.mkdir()
    rows: list[dict] = []
    asked: Asked = []
    for k, (script, *args) in enumerate(x.split() for x in runs):
        out, log = logs / f"{k}.jsonl", logs / f"{k}-{Path(script).stem}.log"
        out.touch()
        ASKED.clear()
        with log.open("w") as f:
            code = subprocess.run([sys.executable, str(HERE / script), *args], env=os.environ | {"TALLY": str(out), "PYTHONUNBUFFERED": "1", "TALLY_PARENT": str(THEIRS)}, pass_fds=(THEIRS,), stdout=f, stderr=subprocess.STDOUT).returncode
        got = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
        rows += [{"script": Path(script).stem} | r for r in got]
        asked += ASKED
        if code or not got:
            return rows, asked, f"{script} 退出码 {code}：{' ／ '.join(log.read_text(errors='replace').split(chr(10))[-6:]).strip()[-400:] or '什么都没打出来'}"
        try:
            v.ping()                                           # 有的脚本自己接住了连不上：模型这时候不在，前面那些没答成的就不是它答不了
        except ModelError as e:
            return rows, asked, f"{script} 跑完，模型不在了：{e.shown()}"
    return rows, asked, ""


def kept_at(model: str) -> Path:
    return KEPT / f"{quote(model, safe='')}.jsonl"


@contextmanager
def alone() -> Iterator[None]:
    """几件活分开跑，会同时量完：读旧的、写新的是一整步，不然后写的盖掉先写的。"""
    at = os.open(KEPT, os.O_RDONLY)
    try:
        fcntl.flock(at, fcntl.LOCK_EX)
        yield
    finally:
        os.close(at)


def keep(model: str, new: dict) -> None:
    """换掉同一件活、同样大小的那一行。答对的不留它答了什么。"""
    KEPT.mkdir(exist_ok=True)
    new["rows"] = [{k: x for k, x in r.items() if k != "got"} if r["right"] else r for r in new["rows"]]
    with alone():
        old = read(kept_at(model)) if kept_at(model).exists() else []
        lines = [r for r in old if (r["job"], r["size"]) != (new["job"], new["size"])] + [{"model": model} | new]
        kept_at(model).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in sorted(lines, key=lambda r: (list(JOBS).index(r["job"]), r["size"]))), encoding="utf-8")


def read(at: Path) -> list[dict]:
    return [json.loads(x) for x in at.read_text(encoding="utf-8").splitlines()]


# ───────────── 算 ─────────────

def summed(run: dict) -> dict:
    """secs：平均一题几秒。range：只量了这么几题，真实的对的比例多半在哪儿。"""
    rows = run["rows"]
    n, right = len(rows), sum(r["right"] for r in rows)
    return {"n": n, "right": right, "range": tally.likely(right, n), "harm": sum(bool(r["harm"]) for r in rows),
            "failed": sum(r["failed"] for r in rows), "secs": f"{run['own'] / n:.1f} 秒" + "（含排队）" * (run["waited"] is None)}


def by_luck(a: int, b: int) -> float:
    """a 题只有这个对、b 题只有那个对：两个其实一样好，碰巧差成这样或者差更多，有多大可能。"""
    n = a + b
    return min(1.0, 2 * sum(comb(n, k) for k in range(max(a, b), n + 1)) / 2 ** n)


def keyed(rows: list[dict]) -> dict[tuple, dict]:
    """同一题在两个模型那里是同一个键。题目一样的几行，照先后编号。"""
    seen, out = Counter(), {}
    for r in rows:
        k = (r["script"], r["part"], r["what"])
        seen[k] += 1
        out[*k, seen[k]] = r
    return out


def better(runs: dict[str, dict], good) -> str:
    """good 说一题好不好。两个两个比一样的题，不像碰巧的才算有差别；一样的题少到一边全好、一边全不好也可能是碰巧的，说题太少，不说看不出差别。"""
    out = []
    for a, b in combinations(runs, 2):
        one, two = keyed(runs[a]["rows"]), keyed(runs[b]["rows"])
        both = one.keys() & two.keys()
        x, y = (sum(bool(good(p[k])) and not good(q[k]) for k in both) for p, q in ((one, two), (two, one)))
        if by_luck(len(both), 0) >= tally.CHANCE:
            out.append(f"题太少，比不出：一样的只有 {len(both)} 题，{a} 好 {sum(bool(good(one[k])) for k in both)} 题，{b} 好 {sum(bool(good(two[k])) for k in both)} 题")
        elif by_luck(x, y) < tally.CHANCE:
            a, b, x, y = (a, b, x, y) if x > y else (b, a, y, x)
            out.append(f"{a} 比 {b} 好（{x} 题对 {y} 题）")
    return "；".join(out) or "看不出差别"


def faster(runs: dict[str, dict]) -> str:
    """量的是一样的题、都把排队分开记了，一题几秒才比得了。"""
    if any(r["waited"] is None for r in runs.values()):
        return "没得比：有的时间里含着排队"
    if len({frozenset(keyed(r["rows"])) for r in runs.values()}) > 1:
        return "没得比：量的不是一样的题"
    order = sorted(runs, key=lambda m: runs[m]["own"] / len(runs[m]["rows"]))
    return f"{order[0]}：{'，'.join(summed(runs[m])['secs'] for m in order)}"


# ───────────── 写给他看的那一页 ─────────────

def write_page() -> None:
    runs = [r for at in sorted(KEPT.glob("*.jsonl")) for r in read(at)]
    size = {"full": "全量", "quick": "小样"}
    best = {job: {r["model"]: r for r in sorted(runs, key=lambda r: r["size"] == "full") if r["job"] == job} for job in JOBS}          # 有全量的用全量
    cell = lambda x: str(x).replace("|", "／").replace("\n", " ")          # noqa: E731
    models = sorted({r["model"] for r in runs})
    out = ["# 模型对比", "", f"哪个本机模型干哪件活更好。量过的：{'、'.join(models)}。题全是编的；这一页是 `scripts/models_eval.py` 写的，别手改。", "", "## 结论", ""]
    if all(len(by) < 2 for by in best.values()):
        out.append("还没有两个模型量过同一件活，没得比。")
    else:
        out += ["| 活 | 对得多的 | 有害的错少的 | 快的 |", "|---|---|---|---|"]
    whole = {m: {"rows": [x for by in best.values() if m in by for x in by[m]["rows"]]} for m in models}
    for name, by in [(JOBS[job].name, by) for job, by in best.items()] + [("**合起来**", whole)]:
        if len(by) > 1:
            fast = "看每件活" if by is whole else faster(by)
            out.append(f"| {name} | {better(by, lambda r: r['right'])} | {better(by, lambda r: not r['harm'] and not r['failed'])} | {fast} |")
    if len(models) > 1:
        out += ["", "「看不出差别」是差得太少，不是一样好；「题太少」是两个都答过的不到 6 题，一边全对、一边全错也可能是碰巧，跑全量才比得出；先看「合起来」那一行，题最多。括号里的「几题对几题」：两个模型答一样的题，只有前一个答好的几题、只有后一个答好的几题。没答成的不算没有害。"
                "一格里的差别，二十次里不到一次是碰巧；整张表二十来格，碰巧冒出一格不奇怪。"]
    out += ["", "## 每个模型", "", "| 活 | 模型 | 题 | 对 | 真实多半在 | 有害的错 | 没答成 | 一题几秒 | 哪天量的 |", "|---|---|---|---|---|---|---|---|---|"]
    for job, by in best.items():
        for m, r in by.items():
            s = summed(r)
            out.append(f"| {JOBS[job].name} | {m} | {s['n']}（{size[r['size']]}） | {s['right']} | {s['range']} | {s['harm']} | {s['failed']} | {s['secs']} | {r['at'][:10]}，{r['code']} |")
    for m in models:
        if missing := [JOBS[job].name for job, by in best.items() if m not in by]:
            out += ["", f"{m} 还没量过的：{'、'.join(missing)}。"]
    out += ["", "「真实多半在」：换一批题，对的比例多半落在这中间。小样的一题就是好几个百分点，只看得出差得很多的；要定用哪个，跑全量。「一题几秒」：模型自己算的时间；写着「含排队」的，那次没分开记，比真的慢。", "", "## 有害的错", ""]
    for job, by in ((j, by) for j, by in best.items() if by):
        out += [f"**{JOBS[job].name}**：{JOBS[job].harm}。", ""]
        for m, r in by.items():
            bad = [x for x in r["rows"] if x["harm"]]
            out += [f"- {m}：{cell(x['harm'])[:160]}。题：{cell(x['what'])[:120]}" for x in bad[:LISTED]] + [f"- {m}：还有 {len(bad) - LISTED} 条，见 `scripts/models/{kept_at(m).name}`"] * (len(bad) > LISTED)
            unknown = sum(x["failed"] for x in r["rows"])
            out += [f"- {m}：答了的题里没有。"] * (not bad and "没有" not in JOBS[job].harm[:2]) + [f"- {m}：没答成的 {unknown} 题不知道会不会错。"] * bool(unknown)
        out.append("")
    out += ["## 怎么量", "", "```bash", "LOCAL_HELPER_VISION_MODEL=型号 python scripts/models_eval.py          # 小样；加 --full 是全量", "```", "",
            "地址、测试库这些环境变量写在那个文件开头。换一个新模型，只改型号。有几件活的提示词以前照着其中一些题改过，在当时用的那个模型上改的：这些题对那个模型有利。", ""]
    PAGE.write_text("\n".join(out), encoding="utf-8")


if __name__ == "__main__":
    main()
