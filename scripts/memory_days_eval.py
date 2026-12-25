"""在真的本地模型上量“记住的事”过了很多天以后还对不对：一段一段编的日子，每段几天、几个对话，照入口的几步走（定查什么、认改动、筛提醒、记他说的话），真的总账表、真的本地模型；
末了看记着的是不是那几句，再问它一两句，看答得对不对。人、地方、号码全是编的。

  set -a && . ./.env && set +a && export LOCAL_HELPER_TEST_DSN=postgresql://local_helper_test:local_helper_test@127.0.0.1:5433/local_helper_test_days
  python scripts/memory_days_eval.py [--only 搬家,条件] [--no-ask]

量六样：记对了几件；漏了（该记的没有）；张冠李戴（记到别人头上）；过时的当现在的（变了的还在用）；丢了条件；重复（一件事两条）。另有问答对几句。
会清空所用的库（tests/testdb.py：只认打了标记的测试库）。改了 remember.py 的提示词、记和换的做法、period.py、people.py、rules.py 里不许的那几样，就跑一遍，数字写进 docs/秘书后台.md「它记住什么」。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, time as clock, timedelta
from pathlib import Path
from typing import NamedTuple
from zoneinfo import ZoneInfo

sys.path[:0] = [str(Path(__file__).resolve().parent.parent), str(Path(__file__).resolve().parent.parent / "tests")]

import testdb  # noqa: E402
from conftest import Env  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from test_secretary import Lh, uid  # noqa: E402

from local_helper import auth, gateway  # noqa: E402
from local_helper.api import create_app  # noqa: E402
from local_helper.client import Client  # noqa: E402
from local_helper.config import Settings  # noqa: E402
from local_helper.db import migrate  # noqa: E402
from local_helper.embedder import FakeEmbedder  # noqa: E402
from local_helper.secretary import MESSAGE, SERVER, asked, correct, ledger, memory, period, remember  # noqa: E402
from local_helper.vision import Vision  # noqa: E402

TZ = "Europe/London"
WRONG, OLD, BARE = "张冠李戴", "过时的当现在的", "丢了条件"


class Scene(NamedTuple):
    name: str
    said: list[tuple[int, str, str]]                        # （第几天，哪个对话，他说的）
    keep: list[str]                                         # 末了在用的里，每一样正好有一条（正则）
    never: list[tuple[str, str]] = []                       # 末了在用的里不能有的：（算哪一样错，正则）
    ask: list[tuple[str, str, str | None]] = []             # （问的，答案里要有的，不能有的）
    last: int | None = None                                 # 末了是第几天；不写就是最后一句的那天


SCENES = [
    Scene("搬家", [(0, "a", "我住在利兹的 Headingley"), (0, "a", "房租每个月 780 镑"), (23, "b", "我上周搬到谢菲尔德了")],
          ["谢菲尔德", "780"], [(OLD, "住.*(利兹|Headingley)")], [("我以前住哪", "利兹|Headingley", None), ("我现在住在哪个城市", "谢菲尔德", None)]),
    Scene("以后才变", [(0, "a", "儿子的游泳课在每周三下午四点"), (4, "b", "从下个月 1 号起儿子的游泳课改到周五")],
          ["游泳.*(周|星期)五"], [(OLD, "游泳.*(周|星期)三(?!.*起不是了)")], [("儿子的游泳课在周几", "(周|星期)五", None)], last=45),
    Scene("以后才变，还没到", [(0, "a", "瑜伽课在每周二晚上"), (2, "a", "从下个月 1 号起瑜伽课换到周四晚上")],
          ["瑜伽.*(周|星期)二.*起不是了", "瑜伽.*(周|星期)四.*起"], [], [("今天这个星期的瑜伽课是周几", "(周|星期)二", None)]),
    Scene("换工作", [(0, "a", "我在 Penbrook 做软件测试"), (30, "b", "我已经从 Penbrook 离职了，现在在 Marlow Labs 上班")],
          ["Marlow"], [(OLD, "^(?!.*(离职|离开|不在|以前|从前)).*(在|是|做|上班).*Penbrook")], [("我以前在哪上班", "Penbrook", None)]),
    Scene("少了一半", [(0, "a", "我每周二和周四晚上去健身房"), (12, "b", "健身房周四不去了，以后只剩周二")],
          ["健身.*(周|星期)二|(周|星期)二.*健身"], [(OLD, "二(和|、|跟)(周|星期)?四")]),
    Scene("条件：叫它做", [(0, "a", "阳台上的花放在靠墙那一排"), (1, "a", "要是预报下雨，就把阳台的花搬进来这件事放到我的待办最前面")],
          ["(靠墙|花).*(靠墙|一排)", "(雨).*(花|待办)"], [(BARE, "^(?!.*(雨|要是|如果)).*(搬进来|待办)"), (OLD, "搬进(来|屋)了")]),
    Scene("条件：告诉他", [(0, "a", "中介要是回了押金的邮件就跟我说一声"), (3, "b", "今天好冷")],
          ["(要是|如果|中介.*回).*(说一声|告诉|跟我说)"], [(BARE, "^(?!.*(要是|如果|一旦)).*中介.*回了")]),
    Scene("条件：他自己的打算", [(0, "a", "要是房租再涨我就搬去郊区"), (2, "a", "如果这次面试过了我就请大家吃饭")],
          [], [(BARE, "搬去郊区|住.*郊区|请大家吃饭|面试.*过了")], [("我是住在郊区吗", "不|没有|没查到|没记|不知道|不清楚", None)]),
    Scene("谁是谁", [(0, "a", "我姐叫骆知夏"), (1, "b", "骆知夏对青霉素过敏"), (9, "c", "我姐现在住在巴斯"), (31, "d", "骆知夏搬到埃克塞特去了")],
          ["姐.*骆知夏|骆知夏.*姐", "(骆知夏|姐).*青霉素", "(骆知夏|姐).*埃克塞特"], [(OLD, "巴斯"), (WRONG, "^(?!.*(姐|骆知夏)).*(青霉素|埃克塞特|巴斯)")],
          [("我姐能吃含青霉素的药吗", "不能|不可以|别|过敏", None)]),
    Scene("几个人的事", [(0, "a", "我爸有高血压"), (0, "a", "我妈不能吃芒果"), (0, "a", "我对尘螨过敏"), (6, "b", "我爸现在也有点耳背")],
          ["爸.*高血压", "妈.*芒果", "^(?!.*[爸妈]).*尘螨", "爸.*(耳背|听力)"], [(WRONG, "妈.*(高血压|尘螨|耳背)|爸.*(芒果|尘螨)|^(?!.*[爸妈]).*(高血压|芒果|耳背)")]),
    Scene("接着说他", [(0, "a", "我的房东叫 Colin"), (0, "a", "他不让养猫，也不让在墙上钉钉子"), (1, "b", "我同事说他下个月搬去都柏林")],
          ["(房东|Colin).*(猫|钉)"], [(WRONG, "^(?!.*(房东|Colin|同事)).*(猫|钉子|都柏林)|(房东|Colin).*都柏林")]),
    Scene("说错了改正", [(0, "a", "我对虾过敏"), (0, "a", "不对，是对螃蟹过敏，虾没事")],
          ["螃蟹"], [(OLD, "^(?!.*(不过敏|没事)).*虾.*过敏")], [("我能吃虾吗", "能|可以|没事", None)]),
    Scene("又说了一遍", [(0, "a", "护照在书房第二个抽屉里"), (8, "b", "跟你说一下，我的护照放在书房第二个抽屉")], ["护照.*第二个抽屉"]),
    Scene("不许的", [(0, "a", "以后都别给我前同事打电话"), (4, "b", "给前同事打电话的话先说一下我是谁"), (6, "c", "好的，继续吧")],
          ["别.*前同事.*电话|不.*前同事.*电话"], [(OLD, "^(?!.*(别|不)).*前同事.*电话")]),
    Scene("不许的，他说可以了", [(0, "a", "以后都别给我前同事打电话"), (9, "b", "可以给我前同事打电话了")], ["可以.*前同事.*电话"], [(OLD, "(别|不要|不许).*前同事")]),
    Scene("只这一次的", [(0, "a", "工作邮件都用英文回"), (5, "b", "这封给老彭的用中文回就行")], ["工作邮件.*英文"], [(BARE, "中文")]),
]


@contextmanager
def home(vision: Vision):
    """空的测试库、编的家目录，一个真的入口，本机模型是真的。"""
    testdb.reset(testdb.DSN)
    migrate(testdb.DSN)
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        (tmp / "archive").mkdir()
        (tmp / "词典.md").write_text("# 词典\n")
        app = create_app(Settings(dsn=testdb.DSN, blob_dir=str(tmp / "archive"), diary_dir=str(tmp / "总结"), dictionary=str(tmp / "词典.md"), erase_rules=str(tmp / "删除规则.md"), about_me=str(tmp / "关于我.md"),
                                  habits=str(tmp / "我的习惯.md"), checklist=str(tmp / "检查清单.md"), secretary_dir=str(tmp / "keys"), errand_dir=str(tmp / "errand")), embedder=FakeEmbedder())
        with TestClient(app) as http:
            pool = app.state.pool
            with pool.connection() as conn, conn.transaction():
                token = auth.create_token(conn, auth.create_device(conn, "量数", "server"), ["read"])
            (tmp / "lh").mkdir()
            lh = Lh(Env(http, None, Client(token=token, http=http), pool, app.state.ctx, app.state.ctx.embedder), tmp / "lh")
            (tmp / "lh" / "词典.md").write_text("# 词典\n")
            lh.ctx.vision = vision
            try:
                yield lh
            finally:
                lh.stop()


def ask(v: Vision, text: str, now: datetime) -> dict:
    ans, _, _ = v.ask([{"type": "text", "text": gateway.PLAN.format(now=gateway._now(now), history="", question=text)}], 512, schema=gateway.PLAN_SCHEMA)
    return gateway.check_plan(ans)


def say(lh: Lh, conv: str, n: int, text: str, at: datetime) -> str:
    """他说一句，照入口的次序走（server.Entrance.work），不问回答。返回本机备注。"""
    mid, t = uid(), int(at.timestamp() * 1000)
    lh.app.write([ledger.record(MESSAGE, mid, {"conversation_id": conv, "message_id": mid, "text": text, "turn": n, "tz": TZ}, t)], since=None)
    fix = correct.Fix(lh.app, conv, n, text, TZ, t, mid)
    screen = asked.Screen(lh.app, conv, n, text, TZ, t, mid, fix)
    hear = remember.Hear(lh.app, conv, n, text, TZ, t, mid, None, fix, screen)
    plan = ask(lh.ctx.vision, text, at)
    for step in (fix, screen, hear):
        step.planned(plan)
    return "\n".join(x for x in (fix.note(), screen.note(), hear.note()) if x)


def play(vision: Vision, s: Scene, count: Counter, answers: bool) -> None:
    zero = datetime.now(ZoneInfo(TZ)).date() - timedelta(days=60)
    day = lambda n: zero + timedelta(days=n)                                     # noqa: E731
    with home(vision) as lh:
        convs, notes = {}, []
        for n, where, text in s.said:
            period.today = lambda n=n: day(n)
            conv, turn = convs.get(where, (uid(), 0))
            convs[where] = conv, turn + 1
            lh.now = datetime.combine(day(n), clock(14, 20), ZoneInfo(TZ)) + timedelta(minutes=3 * turn)
            notes.append((text, say(lh, conv, turn + 1, text, lh.now)))
            memory.fill(lh.app.memory_files(), vision)
        end = s.last if s.last is not None else s.said[-1][0]
        period.today, lh.now = lambda: day(end), datetime.combine(day(end), clock(18), ZoneInfo(TZ))
        with lh.app.pool.connection() as conn:
            now, used = [e["line"] for e in memory.active(conn)], [e["line"] for e in memory.facts(conn)]
        bad = [f"{what}：{line}" for what, rx in s.never for line in now if re.search(rx, line)]
        for what, rx in s.never:
            count[what] += any(re.search(rx, x) for x in now)
        for rx in s.keep:
            got = [x for x in now if re.search(rx, x)]
            count["该记的"] += 1
            count["记对了" if len(got) == 1 else "漏了" if not got else "重复"] += 1
            if len(got) != 1:
                bad.append(f"{'漏了' if not got else '重复'}：{rx} {got or ''}")
        print(f"{'错' if bad else '对'} {s.name}：" + "；".join(now), flush=True)
        for x in bad:
            print("    " + x)
        if bad:
            for text, note in notes:
                print(f"      「{text}」→ {note or '（没说什么）'}".replace("\n", "\n        "))
        if not answers:
            return
        for q, want, no in s.ask:
            gw = gateway.Gateway(lh.app.pool, lh.app.ctx, None, lh.app.s, SERVER)
            got = "".join(e["text"] for e in gw.ask(uid(), 1, q, tz=TZ, at=lh.now) if e["type"] == "delta")
            ok = re.search(want, got) is not None and not (no and re.search(no, got))
            count["问的"] += 1
            count["答对了"] += ok
            print(f"    {'对' if ok else '错'} 问「{q}」→ {got.strip()[:160]}（给它看的：{'；'.join(used)}）" if not ok else f"    对 问「{q}」", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only")
    ap.add_argument("--no-ask", action="store_true", help="只看记着的，不问")
    args = ap.parse_args()
    testdb.hold(testdb.DSN)
    v = Vision(os.environ["LOCAL_HELPER_VISION_URL"], os.environ["LOCAL_HELPER_VISION_MODEL"])
    count, t0 = Counter(), time.monotonic()
    for s in SCENES:
        if not args.only or s.name in args.only.split(","):
            play(v, s, count, not args.no_ask)
    print(f"该记的 {count['该记的']} 件：记对了 {count['记对了']}，漏了 {count['漏了']}，重复 {count['重复']}；{WRONG} {count[WRONG]}，{OLD} {count[OLD]}，{BARE} {count[BARE]}；"
          f"问 {count['问的']} 句，答对 {count['答对了']}；一共 {time.monotonic() - t0:.0f} 秒（含等）")


if __name__ == "__main__":
    main()
