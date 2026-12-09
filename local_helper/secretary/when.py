"""时间的说法 → 具体时刻。模型只把“说时间的那几个字”原样摘出来，换算全在这里（docs/秘书后台.md「主动」）。

用 JioNLP 的 parse_time（https://github.com/dongrixinyu/JioNLP）。和 dateparser 比过：「明天上午9点」「后天下午三点半」「下周三」
「今晚8点」这类中文说法 dateparser 一个也认不出，JioNLP 都认得。JioNLP 给的是一段时间（起、止），这里取一个时刻：
  · 先规范化：NFKC、去掉空白（「明天上午 9 点」带空格它会认成整个上午）；「今晚、明晚、今早、明早」写全（它把「今晚」当成一整天）。
  · 整天（00:00–23:59）：那天上午 9 点。
  · 早上、上午、中午、下午、晚上这类时段：8 点、9 点、12 点、15 点、20 点。
  · 别的取开始的时刻（「10分钟后」「下午三点半」）；只说了一段时长（「10分钟」）：从现在起算。
  · 超过一天的一段（下周、下个月）：没说清。
  · 算出来已经过了：没说哪天、12 点以前、没说早上上午的钟点挪到晚上（14 点说「8点」是 20 点）；说了今天（今晚）的：没说清；
    别的按 JioNLP 偏向未来的解析再算一次（「3号」到下个月，「星期三」到下周）；还是过了：没说清。
按消息到达的时刻、在消息的时区里算。
"""

from __future__ import annotations

import contextlib
import io
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

with contextlib.redirect_stdout(io.StringIO()):     # 它导入时往标准输出打一行公众号广告，不让它进日志
    import jionlp

PARSER = f"jionlp {jionlp.__version__}"
SHORT = {"今晚": "今天晚上", "明晚": "明天晚上", "今早": "今天早上", "明早": "明天早上"}
PARTS = {(6, 9): 8, (7, 11): 9, (12, 13): 12, (13, 17): 15, (18, 23): 20}   # 时段（JioNLP 给的起止钟点）→ 取几点
MORNING = re.compile("早上|上午|凌晨|早晨|清晨|早")
DAY = re.compile("今天|明天|后天|昨天|号|日|周|星期|礼拜|月|年|节|旦")

# 推断的跟进：模型只能从这几档里挑，具体时刻由这里算（几天后，几点）
BUCKETS = {"今晚": (0, 20), "明天上午": (1, 9), "明天晚上": (1, 20), "后天上午": (2, 9), "三天后": (3, 9), "一周后": (7, 9)}


def local_zone() -> str:
    """这台 Mac 的时区名（/etc/localtime 指向的 zoneinfo 文件）。"""
    return str(Path("/etc/localtime").resolve()).split("zoneinfo/", 1)[1]


def flat(s: str) -> str:
    """NFKC、去掉空白：比原话、交给 JioNLP 之前都先这样。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


@dataclass
class When:
    due: datetime | None                     # 带时区；None：没说清
    how: dict = field(default_factory=dict)  # 怎么算的：交给 JioNLP 的写法、它的结果、用了哪条规则；没说清时 why


def _point(res: dict, base: datetime) -> tuple[datetime | None, str]:
    """JioNLP 的一个结果 → 一个时刻（不带时区，和 base 同一个钟）和用的规则。"""
    kind, t = res["type"], res["time"]
    if kind == "time_delta":
        if set(t) - {"week", "day", "hour", "minute", "second"}:
            return None, "说的是一段时长，不是时刻"
        return base + timedelta(**{f"{k}s": v for k, v in t.items()}), "一段时长：从现在起算"
    if kind == "time_period":
        if not t.get("point"):
            return None, "重复的说法里没有时刻"
        t = t["point"]["time"]
    start, end = t
    if start in ("inf", "-inf"):
        return None, "没有开始的时刻"
    s = datetime.fromisoformat(start)
    e = None if end == "inf" else datetime.fromisoformat(end)
    if e is not None and e - s > timedelta(days=1):
        return None, "说的是超过一天的一段时间"
    if s.time() == datetime.min.time() and (e is None or (e.date() == s.date() and e.hour == 23 and e.minute == 59)):
        return s.replace(hour=9), "只说了哪天：取上午 9 点"
    if e is not None and (s.hour, e.hour) in PARTS and e - s >= timedelta(hours=1, minutes=50):
        return s.replace(hour=PARTS[(s.hour, e.hour)], minute=0, second=0), "只说了时段：取这个时段的常用钟点"
    return s, "取开始的时刻"


def parse(said: str, now: datetime) -> When:
    """said：说时间的原话；now：消息到达的时刻（带消息的时区）。"""
    text = flat(said)
    for k, v in SHORT.items():
        text = text.replace(k, v)
    base = now.replace(tzinfo=None, microsecond=0)
    how: dict = {"said": said, "parsed_as": text, "parser": PARSER}

    def run(future: bool) -> tuple[datetime | None, str, dict | None]:
        try:
            res = jionlp.parse_time(text, time_base=base, ret_future=future)
        except ValueError as e:              # JioNLP 认不出就抛 ValueError
            return None, f"认不出：{e}"[:200], None
        due, rule = _point(res, base)
        return due, rule, {"type": res["type"], "time": res["time"]}

    due, rule, res = run(False)
    how.update(result=res, rule=rule)
    if due is not None and due <= base:
        if not DAY.search(text) and due.hour < 12 and not MORNING.search(text) and due + timedelta(hours=12) > base:
            due, how["rule"] = due + timedelta(hours=12), rule + "；已经过了，没说哪天、没说上午：挪到晚上"
        elif "今天" in text:                  # 说了今天（今晚）又已经过了：不往后挪（JioNLP 偏向未来时会挪到明天）
            due, how["why"] = None, "说的时刻已经过了"
        else:
            due, rule, res = run(True)
            how.update(result_future=res, rule=f"{how['rule']}；已经过了，按偏向未来再算：{rule}")
            if due is not None and due <= base:
                due, how["why"] = None, "说的时刻已经过了"
    if due is None:
        how.setdefault("why", how["rule"])
        return When(None, how)
    if res and res["type"] == "time_period":
        how["repeat"] = True
    return When(due.replace(tzinfo=now.tzinfo), how)


def bucket(name: str, now: datetime) -> When:
    """推断的跟进：模型挑的档 → 时刻（在 now 的时区里）。离现在不到 30 分钟（比如 20 点以后说「今晚」）就换成明天上午。"""
    days, hour = BUCKETS[name]
    due = (now + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)
    rule = f"{name}：{days} 天后 {hour} 点"
    if due <= now + timedelta(minutes=30):
        due, rule = bucket("明天上午", now).due, f"{rule}；离现在不到 30 分钟，换成明天上午"
    return When(due, {"said": name, "rule": rule})


def zone(name: str) -> ZoneInfo:
    """IANA 时区名 → ZoneInfo；不认识抛 ValueError。"""
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError) as e:      # ZoneInfoNotFoundError 是 KeyError；带 .. 之类的是 ValueError
        raise ValueError(f"不认识的时区：{name}") from e
