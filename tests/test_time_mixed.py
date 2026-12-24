"""随便把两三种说时间的话拼在一起：只许「每一截都用上了」或者「问他」，不许只照一半的字建（secretary/phrase.py、asked.judge）。
不用数据库、不用模型。对账的办法：每一截写明它要求结果是什么样（FRAGMENTS），建出来的几条合起来，每一截的要求都要满足。
「现在」是 2026-12-23（星期三）14:20，伦敦。"""

from __future__ import annotations

import itertools
import random
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from local_helper.secretary import asked, when

LONDON = ZoneInfo("Europe/London")
NOW = datetime(2026, 12, 23, 14, 20, tzinfo=LONDON)
END = datetime(2028, 1, 1, tzinfo=LONDON)


class Got:
    """建出来的一条：每一次的时刻（截止的是截止的时刻，不是提醒的时刻）。"""

    def __init__(self, w: when.When):
        self.w, self.late = w, "deadline" in w.how or "deadline_every" in w.how
        self.times = [w.due]
        while w.repeat and len(self.times) < 80 and (t := when.next_time(w.repeat, "Europe/London", self.times[-1])) and t < END:
            self.times.append(t)
        self.ended = bool(w.repeat) and len(self.times) < 80 and self.times[-1] < END - timedelta(days=40)
        if "deadline" in w.how:
            self.times = [datetime.fromisoformat(w.how["deadline"]).replace(tzinfo=LONDON)]
        self.days = [t.date() for t in self.times]
        # 重复的截止：每次的截止写在 deadline_every 里（「每周五 15:00」），提醒的时刻是往前挪过的
        self.clocks = {w.how["deadline_every"].split()[-1]} if ":" in w.how.get("deadline_every", "") else {f"{t:%H:%M}" for t in self.times}


def day(d: date):
    """说了哪一天：有一条就是那天的，或者重复的从那天起（「明天到月底为止每月最后一天」头一次在后面）、到那天止。"""
    return lambda gs: any(g.days[0] == d or g.ended and (g.days[-1] == d or g.days[0] > d) for g in gs)


def at(hm: str):
    return lambda gs: any(hm in g.clocks for g in gs)


def every(step: int):
    return lambda gs: any(g.w.repeat and all((b - a).days == step for a, b in zip(g.days, g.days[1:])) for g in gs)


def weekdays(*want: int):
    """每周的哪几天。和别的一起说了的，多出那几天也对（「周六和工作日」）。截止的提醒在前一天，不看是周几。"""
    return lambda gs: all(g.w.repeat and (g.late or set(want) <= {d.weekday() for d in g.days}) for g in gs)


def after(seconds: int):
    return lambda gs: any(abs((g.times[0] - NOW).total_seconds() - seconds) < 1 for g in gs)


def never(gs) -> bool:
    return False


FRAGMENTS = {
    "明天": day(date(2026, 12, 24)), "后天": day(date(2026, 12, 25)), "周六": lambda gs: any(5 in {d.weekday() for d in g.days} or g.w.repeat and (g.late or g.ended) for g in gs),
    "下周三": day(date(2026, 12, 30)), "1月5号": day(date(2027, 1, 5)), "三天后": day(date(2026, 12, 26)),
    "早上8点": at("08:00"), "下午3点": at("15:00"), "晚上10点": at("22:00"), "4点": lambda gs: at("16:00")(gs) or at("04:00")(gs), "5点半": at("17:30"),
    "3小时20分钟后": after(12000), "两天三小时后": after(2 * 86400 + 10800), "10分钟后": after(600),
    "每天": lambda gs: all(g.w.repeat for g in gs), "每隔一天": every(2), "每三天": every(3), "工作日": weekdays(0, 1, 2, 3, 4), "每周五": weekdays(4),
    "每月1号": lambda gs: any(g.w.repeat and ({d.day for d in g.days} == {1} or g.late) for g in gs),
    "每月最后一天": lambda gs: any(g.w.repeat and all((d + timedelta(days=1)).day == 1 for d in g.days) or g.late for g in gs),
    "每月第一个周一": lambda gs: any(g.w.repeat and all(d.day <= 7 and d.weekday() == 0 for d in g.days) or g.late for g in gs),
    "从下周一开始": lambda gs: all(g.w.repeat and g.days[0] >= date(2026, 12, 28) and g.days[0] < date(2027, 1, 31) for g in gs),
    "到月底为止": lambda gs: all(g.w.repeat and g.ended and g.days[-1] <= date(2026, 12, 31) for g in gs),
    "除了周日": lambda gs: all(g.w.repeat and (g.late or 6 not in {d.weekday() for d in g.days}) for g in gs),
    "前": lambda gs: all(g.late for g in gs),
    "睡觉前": never, "下班前": never, "饭后": never, "过几天": never, "有空的时候": never, "差不多": None, "左右": None, "的": None,
}
JOINS = ("", "，", "和", "的")


def check(parts: list[str], join: str, taken: str) -> str | None:
    """拼好的一句，模型摘了 taken 那几个字。问他的：None；建对了的：空串；建了、可是有一截没用上的：写出来。"""
    said = join.join(parts)
    text = said + "提醒我吃药"
    key = "repeat" if "每" in taken or "工作日" in taken else "when"
    it = {"what": "吃药", "when": None, "repeat": None, "until": None, "deadline": False, key: taken}
    ws, why = asked.judge(it, text, NOW)
    if why:
        return None
    got = [Got(w) for w in ws]
    lost = [p for p in parts if FRAGMENTS[p] is not None and not FRAGMENTS[p](got)]
    if not lost:
        return ""
    return f"「{text}」摘了「{taken}」：没用上 {lost}，建成了 {[(w.repeat['text'] if w.repeat else '', f'{w.due:%m-%d %H:%M}') for w in ws]}"


def sentences(seed: int, threes: int):
    dice, names = random.Random(seed), list(FRAGMENTS)
    combos = [(list(p), j) for p in itertools.permutations(names, 2) for j in JOINS]
    combos += [(dice.sample(names, 3), dice.choice(JOINS)) for _ in range(threes)]
    for parts, join in combos:
        k = parts.index("前") if "前" in parts else None
        if k is not None and (k == 0 or join not in ("", "的") or parts[k - 1] in ("的", "差不多", "左右")):       # 没有这么说话的
            continue
        if set(parts[parts.index("除了周日") + 1:] if "除了周日" in parts else ()) & {"周六", "工作日", "明天", "三天后"}:   # 说的是也除了那几天
            continue
        for taken in sorted({join.join(parts), dice.choice(parts)}):
            yield parts, join, taken


def test_two_or_three_ways_of_saying_when_are_all_used_or_asked_about():
    got = [check(*x) for x in sentences(20261224, 3000)]
    bad = [x for x in got if x]
    assert not bad, f"{len(bad)} 句只用了一半：\n" + "\n".join(bad[:40])
    assert got.count("") > 1500 and got.count(None) > 1500             # 两样都有：不是一概不建


if __name__ == "__main__":                                              # 换几个种子多拼一些：python tests/test_time_mixed.py 1 2 3
    import sys
    for seed in map(int, sys.argv[1:]):
        for x in sentences(seed, 40000):
            if bad := check(*x):
                print(bad)
