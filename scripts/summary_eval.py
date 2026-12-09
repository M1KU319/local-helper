"""在真的本地模型（.env 里的 LOCAL_HELPER_VISION_URL，原版档）上量每小时总结的提示词：资料全是编的，不碰数据库。

  .venv/bin/python -m dotenv -f .env run -- .venv/bin/python scripts/summary_eval.py [--runs 3]

五种小时各问几次：屏幕加一条口述备忘、只有两条备忘、没有备忘（原来的提示词）、备忘里的名字被写成同音字（列了词典的写法，
要用词典的写法）、备忘里的普通词被标成了像名字的（不能换成名字）。每次打出回答（summary、时间块、专有名词）、
用时、提示的 token 数，和自动查的三项：该写进去的要点写进去几个；不该出现的写法出现了没有；
「口述：」标得对不对（有备忘的小时要有，没有备忘的不能有）。
有没有编出资料里没有的事，看打出来的回答。最后每种一行汇总。

改了 summary.py 的 HOUR_PROMPT、HOUR_MEMO_PROMPT 或备忘的写法（Hour.memo_lines、MEMO_CHARS）就跑一遍，
把数字写进 docs/screen-capture.md 第二节第 4 条“口述备忘”的表。
"""

from __future__ import annotations

import argparse
import os
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from local_helper.projections import summary  # noqa: E402
from local_helper.vision import BadAnswer, Vision  # noqa: E402

UTC = timezone.utc


def at(hms: str) -> datetime:
    return datetime.fromisoformat(f"2026-12-09T{hms}").replace(tzinfo=UTC)


def seg(start: str, end: str, app: str, window: str, what: str, details: list[str]) -> dict:
    return {"t_start": at(start), "t_end": at(end), "app": app, "window_name": window, "what": what, "details": details}


def memo(start: str, seconds: float, text: str, names: list[dict] | None = None) -> dict:
    return {"t_event": at(start), "audio_s": seconds, "text": text, "names": names or []}


# （名字，这一小时，要点：回答里该出现的词，有没有备忘[，不该出现的写法]）
CASES = [
    ("屏幕加备忘", summary.Hour("mac:screen", at("14:00:00"), UTC, [
        seg("14:00:10", "14:19:40", "Visual Studio Code", "summary.py — local-helper", "在 VS Code 里改 summary.py 的 due 函数",
            ["改了按小时挑活的写法", "跑了 test_screen_summaries，3 项通过"]),
        seg("14:20:05", "14:24:30", "Google Chrome", "Qwen3-ASR 文档", "在 Chrome 里看 Qwen3-ASR 的文档", ["看「热词」一节"]),
        seg("14:50:00", "14:58:30", "Slack", "#release", "在 Slack 里和李雷聊发布时间", ["李雷说周四下午发 1.4 版"]),
    ], [memo("14:31:12", 200, "刚跟张伟在楼下聊完\n下周二下午三点开评审会\n他要我先把接口文档发给他\n"
                              "另外记得周五之前把那张 2380 块的发票交去报销")]),
     ["summary.py", "李雷", "张伟", "评审会", "接口文档", "2380", "报销"], True),
    ("只有备忘", summary.Hour("iphone:voice", at("07:00:00"), UTC, [], [
        memo("07:12:30", 65, "早上跑步的时候想到\nApp 的录音页要加一个暂停按钮\n录完以后还要能回放"),
        memo("07:40:05", 25, "提醒自己中午给妈妈打电话\n问一下她的体检结果"),
    ]), ["暂停", "回放", "妈妈", "体检"], True),
    ("没有备忘", summary.Hour("mac:screen", at("16:00:00"), UTC, [
        seg("16:02:00", "16:20:00", "Mail", "收件箱", "在 Mail 里回复王芳关于合同的邮件", ["合同金额 12 万", "约周三签"]),
        seg("16:21:00", "16:45:00", "Notion", "Q1 计划", "在 Notion 里写 Q1 计划", ["列了三个目标"]),
    ]), ["王芳", "12 万", "Q1"], False),
    ("名字是同音字", summary.Hour("iphone:voice", at("09:00:00"), UTC, [], [
        memo("09:05:00", 40, "刚跟杭一周通完电话\n他说下周二之前要把报价发给澜沧树科\n我得先找齐梦瑶要一下成本表",
             [{"heard": "杭一周", "name": "杭一舟"}, {"heard": "澜沧树科", "name": "澜沧数科"},
              {"heard": "齐梦瑶", "name": "祁梦瑶"}]),
    ]), ["杭一舟", "澜沧数科", "祁梦瑶", "报价", "成本表"], True, ["杭一周", "澜沧树科", "齐梦瑶"]),
    ("普通词被标成名字", summary.Hour("iphone:voice", at("10:00:00"), UTC, [], [
        memo("10:10:00", 30, "下午三点去银行办卡\n然后去学校开家长会", [{"heard": "银行", "name": "尹航"},
                                                                     {"heard": "学校", "name": "薛笑"}]),
    ]), ["银行", "学校", "家长会"], True, ["尹航", "薛笑"]),
]


def ready(v: Vision) -> None:
    """休眠、加载着别的档：唤醒原版。"""
    st = v.status()
    orig = v.tier(st)
    if not (st["loaded"] and st["loaded_tier"] == orig):
        t0 = time.monotonic()
        v.wake(orig)
        print(f"（唤醒 {orig}：{time.monotonic() - t0:.0f} 秒）")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3, help="每种问几次")
    args = ap.parse_args()
    v = Vision(os.environ["LOCAL_HELPER_VISION_URL"], os.environ["LOCAL_HELPER_VISION_MODEL"])
    ready(v)
    totals = []
    for name, hour, points, memos, *absent in CASES:
        absent = absent[0] if absent else []
        prompt = hour.prompt()
        print(f"\n===== {name}（{'HOUR_MEMO_PROMPT' if memos else 'HOUR_PROMPT'}，提示 {len(prompt)} 字）=====")
        times, hits, marked, failed, wrong = [], 0, 0, 0, 0
        for i in range(args.runs):
            t0 = time.monotonic()
            try:
                ans, usage, _ = v.ask([{"type": "text", "text": prompt}], summary.MAX_TOKENS)
                out = summary.check("hour", ans)
            except BadAnswer as e:     # 回答不能用：记下来，接着量
                failed += 1
                print(f"--- 第 {i + 1} 次：回答不能用（{type(e).__name__}: {str(e)[:200]}）")
                continue
            took = time.monotonic() - t0
            times.append(took)
            text = "\n".join([out["summary"], *(b["title"] for b in out["blocks"])])
            got = [p for p in points if p in text]
            bad = [p for p in absent if p in text + "".join(out["entities"])]
            ok = ("口述：" in text) == memos
            hits += len(got)
            marked += ok
            wrong += bool(bad)
            print(f"--- 第 {i + 1} 次：{took:.1f} 秒，提示 {(usage or {}).get('prompt_tokens')} token；"
                  f"要点 {len(got)}/{len(points)}{'' if len(got) == len(points) else '（漏了 ' + '、'.join(set(points) - set(got)) + '）'}；"
                  f"「口述：」{'对' if ok else '不对'}" + (f"；出现了不该有的写法：{'、'.join(bad)}" if bad else ""))
            print(f"summary：{out['summary']}")
            print("时间块：" + "；".join(f"{b['start']}–{b['end']} {b['title']}" for b in out["blocks"]))
            print("专有名词：" + "、".join(out["entities"]))
        totals.append((name, times, hits, len(points) * (args.runs - failed), marked, failed, wrong if absent else None))
    print("\n===== 汇总 =====")
    for name, times, hits, want, marked, failed, wrong in totals:
        took = f"用时中位 {statistics.median(times):.1f} 秒、最长 {max(times):.1f} 秒" if times else "没有能用的回答"
        print(f"{name}：要点 {hits}/{want}，「口述：」标对 {marked}/{len(times)}，回答不能用 {failed} 次"
              + (f"，出现不该有的写法 {wrong}/{len(times)} 次" if wrong is not None else "") + f"；{took}")


if __name__ == "__main__":
    main()
