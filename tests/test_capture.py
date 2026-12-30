"""5.5 收什么（local_helper/capture.py）和手动记一笔（collectors/manual.py）。全是编的数据，不用数据库：

  pytest --noconftest tests/test_capture.py

check_batch 对的是一本假总账（Ledger）：存哪一版、哪一版是当前的用真的 ingest.History，查记录、算指纹这两句 SQL 在这里没有真跑过，
要靠带数据库的那一套。手动记一笔用真的 httpx.Client，只把最底下连网的那一步（HTTPTransport）换掉。"""

from __future__ import annotations

import copy
import io
import json
import random
import re
import ssl
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from psycopg.types.json import Jsonb

from collectors import desktop, manual
from local_helper import capture, ingest
from local_helper.capture import Refused, check_batch, validate
from local_helper.client import receipt_counts

ROOT = Path(__file__).resolve().parents[1]
T = 1_784_016_000_000
SECRET = "只有本人知道的一句话"


def uid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012x}"


def visit(came: int | None = T, left: int | None = None, **over) -> dict:
    start = left if came is None else came
    return {"source": "iphone:location", "kind": "location.visit", "ext_id": f"d{left}" if came is None else str(came), "t_event_ms": start,
            **({"t_event_end_ms": left} if came is not None and left is not None else {}), "t_captured_ms": T + 9, "tz_offset_min": 60,
            "payload": {"lat": 51.51939, "lon": -0.12697, "accuracy_m": 35, **({} if came is None else {"arrival_ms": came}),
                        **({} if left is None else {"departure_ms": left})}, **over}


def voice(n: int = 1, **payload) -> dict:
    return {"source": "iphone:voice", "kind": "voice.memo", "ext_id": uid(n), "t_event_ms": T, "t_event_end_ms": T + 600, "tz_offset_min": 0,
            "t_captured_ms": T + 5000, "payload": {"duration_s": 0.6, "stop": "user", **payload},
            "blobs": [{"sha256": "ab" * 32, "role": "original", "mime": "audio/aac", "name": f"{uid(n)}.aac"}]}


def retired(n: int = 1, at: int = T + 9000, start: int = T) -> dict:
    """手机上删了这一条（Collector.addGone）。"""
    return {"source": "iphone:voice", "kind": "voice.memo", "ext_id": uid(n), "t_event_ms": start, "t_captured_ms": at, "gone": True, "payload": {}}


def note(n: int = 1, text: str = SECRET, source: str = "mac:manual", **payload) -> dict:
    return {"source": source, "kind": "owner.note", "ext_id": uid(n), "t_event_ms": T, "t_captured_ms": T, "tz_offset_min": 480, "payload": {"text": text, **payload}}


def correction(n: int = 2, target: int = 1, text: str = "改成这样", source: str = "mac:manual") -> dict:
    return {**note(n, text, source, target=uid(target)), "kind": "owner.correction"}


def interval(n: int = 1, app: str = "com.example.editor", source: str = "mac:activity", **payload) -> dict:
    return {"source": source, "kind": "activity.interval", "ext_id": uid(n), "t_event_ms": T, "t_event_end_ms": T + 1000, "payload": {"app": app, "actor": "unknown", **payload}}


def gap(n: int = 1, reason: str = "idle", source: str = "windows:activity") -> dict:
    return {**interval(n, source=source), "kind": "activity.gap", "payload": {"reason": reason}}


def but(r: dict, path: str, value) -> dict:
    """改掉一处；value 是 ... 就去掉它。path 用点分开，数字是数组里第几个。"""
    r = copy.deepcopy(r)
    at, *keys = r, *path.split(".")
    for k in keys[:-1]:
        at = at[int(k) if isinstance(at, list) else k]
    if value is ...:
        del at[keys[-1]]
    else:
        at[keys[-1]] = value
    return r


# ───────────── 一行 ─────────────

GOOD = {
    "到了": visit(), "离开了": visit(left=T + 9000), "只知道离开": visit(None, T + 9000), "刚到就走": visit(left=T),
    **{f"录音停在 {s}": voice(stop=s) for s in ("user", "interrupted", "limit", "failed", "recovered")},
    "手机上删了": retired(), "接着录的": voice(continues=uid(7)), "整数秒": voice(duration_s=60), "读不出时长": voice(duration_s=0),
    "记一笔": note(), "手机上记的": note(source="iphone:manual"), "标签是网址，不取": note(ref="https://example.invalid/x"),
    "最长": note(text="字" * 16_384, ref="签" * 256), "一个字": note(text="a"), "更正": correction(), "手机上更正": correction(source="iphone:manual"),
    "程序": interval(), "Windows 的程序": interval(app="记事本 2.exe", source="windows:activity"), "最长的名字": interval(app="a" * 255),
    **{f"空档 {x}": gap(reason=x) for x in ("offline", "restart", "locked", "idle", "unavailable", "clock")},
    "只有必填的": but(but(note(), "t_captured_ms", ...), "tz_offset_min", ...),
}


@pytest.mark.parametrize("r", GOOD.values(), ids=GOOD)
def test_good_lines(r):
    """收；没改它；现在的收件（parse_batch）也收同一行。"""
    before = copy.deepcopy(r)
    assert validate(r) is None and r == before
    assert ingest.identity(ingest.parse_batch(json.dumps(r).encode(), 1 << 20).records[0]) == ingest.identity(r)


def test_what_the_app_writes():
    """同一份 Swift 实际编码的样例，逐项核对两端的类型和信封。"""
    vectors = json.loads((ROOT / "tests/vectors/collect-swift.json").read_text(encoding="utf-8"))
    records = [json.loads(c["line"]) for c in vectors["cases"]]
    for record in records:
        validate(record)
    assert {(r["source"], r["kind"]) for r in records} == {pair for pair in capture.PAIRS if not pair[0].endswith(":activity")}
    assert any(r.get("gone") for r in records)
    for label, prefix in (("upload_body", "iphone:"), ("mac_upload_body", "mac:")):
        assert json.loads(vectors[label]) == {"records": [r for r in records if r["source"].startswith(prefix)]}
    swift = (ROOT / "app/SecretaryKit/Sources/SecretaryCollect/Voice.swift").read_text(encoding="utf-8")
    stops = re.search(r"enum Stop: String.*?\n    }\n", swift, re.S)[0]
    assert set(re.findall(r"^        case (\w+)$", stops, re.M)) == capture.STOPS


def test_the_marker_is_what_the_app_writes():
    """gone 那一行收的字段，正好是 App 写的那几个：addGone 填了哪几个，Record.swift 里各叫什么名字。"""
    source = ROOT / "app/SecretaryKit/Sources/SecretaryCollect"
    call = re.search(r"func addGone\(.*?\n    }\n", (source / "Collector.swift").read_text(encoding="utf-8"), re.S)[0]
    keys = re.search(r"enum CodingKeys.*?\n    }\n", (source / "Record.swift").read_text(encoding="utf-8"), re.S)[0]
    names = dict(re.findall(r'case (\w+) = "(\w+)"', keys))
    assert 'CollectRecord(.voice, kind: "voice.memo"' in call and "gone: true" in call and "payload: [:]" in call
    assert {names.get(x, x) for x in re.findall(r"(\w+): ", call.split("CollectRecord(")[1])} | {"source"} == set(retired()) == capture.RETIRED


NAN, INF = float("nan"), float("inf")
BAD = {
    "不是对象": [], "空的": {}, "来源不是字": but(note(), "source", ["mac:manual"]), "种类不是字": but(note(), "kind", {}),
    "来源种类对不上": but(note(), "source", "iphone:voice"), "别的来源": but(note(), "source", "mac:screen"), "Windows 不能手记": note(source="windows:manual"),
    "连续定位": but(visit(), "kind", "location.track"), "健康": {**note(), "source": "iphone:health", "kind": "health.sample"},
    "多一个字段": {**note(), "actor": "owner"}, "gone": {**note(), "gone": False},
    # 手机上删了的：只有录音，只有那几个字段
    **{f"{r['kind']} gone": {**but(r, "payload", {}), "gone": True} for r in (note(), correction(), interval(), gap(), visit())},
    **{f"录音 gone {v!r}": {**retired(), "gone": v} for v in (False, None, 1, "true")}, "整条录音加 gone": {**voice(), "gone": True}, "录音 gone 是假的": {**voice(), "gone": False},
    "gone 带内容": but(retired(), "payload", {"stop": "user"}), "gone 的 payload 不是对象": but(retired(), "payload", []), "gone 带文件": {**retired(), "blobs": voice()["blobs"]},
    "gone 带空的文件": {**retired(), "blobs": []}, "gone 带结束": {**retired(), "t_event_end_ms": T + 1}, "gone 带时区": {**retired(), "tz_offset_min": 0},
    "gone 没有读到的时间": but(retired(), "t_captured_ms", ...), "gone 时间带小数": but(retired(), "t_captured_ms", T + 0.5), "gone 编号": but(retired(), "ext_id", "g1"),
    "没有 ext_id": but(note(), "ext_id", ...), "没有时间": but(note(), "t_event_ms", ...), "没有 payload": but(note(), "payload", ...),
    "payload 不是对象": but(note(), "payload", [SECRET]), "payload 是空": but(note(), "payload", None),
    **{f"时间 {v!r}": but(note(), "t_event_ms", v) for v in (T + 0.5, float(T), str(T), True, None, -1, 10**400, NAN)},
    "读到的时间带小数": but(note(), "t_captured_ms", T + 0.5), "结束是空": but(interval(), "t_event_end_ms", None),
    "倒着的": but(interval(), "t_event_end_ms", T - 1), "录音倒着": but(voice(), "t_event_end_ms", T - 1),
    **{f"时区 {v!r}": but(note(), "tz_offset_min", v) for v in (841, -721, 480.0, True, "480", None)},
    **{f"编号 {v!r}": but(note(), "ext_id", v) for v in (1, None, "", "a", uid(10).upper(), uid(1).replace("-", ""), "{" + uid(1) + "}", uid(1) + "\n")},
    # 到访
    **{f"纬度 {v!r}": but(visit(), "payload.lat", v) for v in (90.1, -91, NAN, INF, "51", True, None)},
    **{f"经度 {v!r}": but(visit(), "payload.lon", v) for v in (180.5, -INF, 10**400)},
    **{f"精度 {v!r}": but(visit(), "payload.accuracy_m", v) for v in (-1, NAN, INF, 1e300)},
    "两个时间都没有": but(visit(), "payload.arrival_ms", ...), "到达带小数": but(visit(), "payload.arrival_ms", float(T)), "离开是空": but(visit(), "payload.departure_ms", None),
    "编号不是到达": but(visit(), "ext_id", str(T + 1)), "开始不是到达": but(visit(), "t_event_ms", T - 1), "结束没写": but(visit(left=T + 9), "t_event_end_ms", ...),
    "多写了结束": {**visit(), "t_event_end_ms": T + 9}, "先走后到": visit(left=T - 1), "少了 d": but(visit(None, T), "ext_id", str(T)),
    "到访带轨迹": but(visit(), "payload.samples", []), "到访带文件": {**visit(), "blobs": []},
    # 录音
    **{f"时长 {v!r}": voice(duration_s=v) for v in (-0.1, NAN, INF, True, "1", 86_401)}, "停法": voice(stop="paused"), "停法不是字": voice(stop=["user"]),
    "接着自己": voice(continues=uid(1)), "接着的是空": voice(continues=None), "带转写": voice(transcript=SECRET), "没有停法": but(voice(), "payload.stop", ...),
    "没有文件": but(voice(), "blobs", ...), "文件是空的": but(voice(), "blobs", []), "两个文件": but(voice(), "blobs", voice()["blobs"] * 2), "文件不是对象": but(voice(), "blobs", ["x"]),
    "别人的文件": but(voice(), "blobs.0.name", f"{uid(9)}.aac"), "m4a": but(voice(), "blobs.0.mime", "audio/mp4"), "不是原件": but(voice(), "blobs.0.role", "copy"),
    "指纹短": but(voice(), "blobs.0.sha256", "ab"), "指纹大写": but(voice(), "blobs.0.sha256", "AB" * 32), "文件多一项": but(voice(), "blobs.0.url", "https://example.invalid/a.aac"),
    # 手记
    **{f"正文 {v!r}"[:20]: note(text=v) for v in ("", " \n\t　", "字" * 16_385, "a\0b", "\ud800", 5, None)},
    "没有正文": but(note(), "payload.text", ...), "标签长": note(ref="x" * 257), "标签不是字": note(ref=["a"]), "标签 NUL": note(ref="\0"), "带来源作者": note(author="owner"),
    "更正没指": but(correction(), "payload.target", ...), "更正自己": correction(1, 1), "更正指的不是编号": but(correction(), "payload.target", "上一条"), "更正带标签": but(correction(), "payload.ref", "x"),
    "记一笔带 target": note(target=uid(2)), "手记带文件": {**note(), "blobs": voice()["blobs"]},
    # 活动
    **{f"程序 {v!r}": interval(app=v) for v in ("", " ", "..", " a", "/Applications/A.app", "C:\\a.exe", "https://example.invalid", "a\nb", "a\x7f", "a" * 256, None, 3)},
    "说是本人": but(interval(), "payload.actor", "owner"), "没说是谁": but(interval(), "payload.actor", ...), "带标题": interval(title=SECRET), "活动没有结束": but(interval(), "t_event_end_ms", ...),
    "空档没有结束": but(gap(), "t_event_end_ms", ...), "空档原因": gap(reason="sleep"), "空档原因不是字": gap(reason=None), "空档带程序": but(gap(), "payload.app", "a"),
}


@pytest.mark.parametrize("r", BAD.values(), ids=BAD)
def test_bad_lines(r):
    """不收，只抛 ValueError；说的话里没有内容，也没有不认得的字段名。"""
    with pytest.raises(ValueError) as e:
        validate(r)
    assert type(e.value) is ValueError and not any(x in str(e.value) for x in (SECRET, "example.invalid", "transcript", "title", "samples", uid(1)))


# ───────────── 一批和总账 ─────────────

class Ledger:
    """假总账：答 check_batch 问的两句，别的一句都不认（check_batch 也就写不进东西）。take 照 ingest._store 的样子存，版本规则是真的 History。"""

    def __init__(self):
        self.rows, self.asked, self.history, self.n = [], 0, {}, 0

    @staticmethod
    def fingerprint(payload, gone, start, end, tz, blobs) -> str:
        return repr((json.dumps(payload.obj, sort_keys=True), gone, start, end, tz, json.dumps(blobs.obj, sort_keys=True)))

    def number(self) -> int:
        self.n += 1
        return self.n

    def has(self, *records: dict, device: str = "dev_a", erased: bool = False, once: bool = False) -> "Ledger":
        """不看能不能收，照样存下：以前的版本。erased：存下又删了。once：照现在的收件，除了到访和 gone 都只有一份内容。"""
        for r in records:
            start, end = (ingest.ms_to_dt(r[k]) if k in r else None for k in ("t_event_ms", "t_event_end_ms"))
            t, tz, gone = ingest.ms_to_dt(r.get("t_captured_ms", T)), r.get("tz_offset_min"), r.get("gone", False)
            content = self.fingerprint(Jsonb(r["payload"]), gone, start, end, tz, Jsonb(r.get("blobs", [])))
            h, n = self.history.setdefault(ingest.identity(r), ingest.History([])), self.number()
            said = ingest.Said(t, n, content, n, device, "synthetic")
            noted, back = (True, None) if erased else h.add(said, self.number, once and not gone and r["kind"] != capture.VISIT)
            assert back is None
            if noted and said.own:
                self.rows.append({"source_id": r["source"], "kind": r["kind"], "ext_id": r["ext_id"], "device_id": device, "t_event": start, "t_event_end": end,
                                  "tz_offset_min": tz, "t_captured": t, "gone": gone or erased, "content_sha256": f"erased:{n}" if erased else content, "erased": erased, "banned": False, "seq": n})
        return self

    def take(self, *records: dict, device: str = "dev_a") -> bool:
        """收一批：能收才存。"""
        if refused(self, *records, device=device):
            return False
        self.has(*records, device=device, once=True)
        return True

    def versions(self, r: dict) -> list[dict]:
        """这个编号没删的各版，当前的在最后。"""
        return sorted((x for x in self.rows if (x["source_id"], x["kind"], x["ext_id"]) == ingest.identity(r) and not x["erased"]), key=self.last)

    def times(self, row: dict) -> list[tuple]:
        """这一版每次说是什么时候，从早到晚。"""
        said = [s for s in self.history[row["source_id"], row["kind"], row["ext_id"]].said if s.seq == row["seq"]]
        return sorted((s.t, s.n) for s in said) or [(row["t_captured"], row["seq"])]

    def last(self, row: dict) -> tuple:
        return self.times(row)[-1]

    def execute(self, sql, params):
        assert sql.startswith("SELECT") and "JOIN records r" in sql and "record_seen" in sql and sql.endswith("ORDER BY r.seq")
        self.asked += 1
        wanted = set(zip(*params))
        self.found = [{**x, "t_captured": self.times(x)[0][0], "last": self.last(x)[0]} for x in self.rows if (x["source_id"], x["kind"], x["ext_id"]) in wanted]
        return self

    def fetchall(self):
        return self.found

    def cursor(self):
        return self

    def executemany(self, sql, params, returning):
        assert sql.startswith("SELECT record_content(") and returning
        self.sets = [self.fingerprint(*p) for p in params]

    def fetchone(self):
        return {"content": self.sets[0]}

    def nextset(self):
        self.sets.pop(0)
        return bool(self.sets) or None


def refused(ledger: Ledger, *records: dict, device: str = "dev_a") -> list[int]:
    """没收的是第几条；都收是空的。"""
    try:
        check_batch(ledger, device, list(records))
    except Refused as e:
        assert isinstance(e, ValueError) and SECRET not in str(e) and all(SECRET not in why for _, why in e.bad)
        return [i for i, _ in e.bad]
    return []


def test_batch_names_every_bad_line_before_asking_the_ledger():
    ledger = Ledger()
    assert refused(ledger, note(1), but(note(2), "payload.text", ""), voice(3), gap(reason="x")) == [1, 3] and ledger.asked == 0
    assert refused(ledger) == [] and ledger.asked == 0      # 没有要对的，不问


@pytest.mark.parametrize("r", [note(), voice(), interval(), gap(), correction()], ids=lambda r: r["kind"])
def test_one_id_keeps_one_content(r):
    """重传、换个时候再读到：收。同一个编号换了内容、换了时间：不收，在同一批里也一样。"""
    ledger, later, moved = Ledger().has(note(1)).has(r), {**r, "t_captured_ms": T + 99}, {**r, "t_event_ms": T - 1}
    assert refused(ledger, r) == refused(ledger, later) == refused(ledger, r, later) == []
    assert refused(ledger, moved) == refused(ledger, {**r, "tz_offset_min": -60}) == [0]
    assert refused(Ledger().has(note(1)), r, later, moved) == [2]


@pytest.mark.parametrize("r", [note(3), voice(), interval(), gap(), correction()], ids=lambda r: r["kind"])
def test_an_earlier_repeat_is_not_another_version(r):
    """更早读到的同一份晚到：分几批、在一批里，都只有一版，还是第一次收下的那版。"""
    said = [{**r, "t_captured_ms": T + t} for t in (9000, 3000, 6000, 1000, 9500, 3000)]
    apart, together = Ledger().has(note(1)), Ledger().has(note(1))
    assert all(apart.take(x) for x in said) and together.take(*said)
    for ledger in (apart, together):
        row, = ledger.versions(r)
        assert row["t_captured"] == ingest.ms_to_dt(T + 9000)
        assert [t for t, _ in ledger.times(row)] == [ingest.ms_to_dt(T + t) for t in (1000, 3000, 6000, 9000, 9500)]


def test_mixed_old_versions_keep_their_order():
    """对照：到访照旧分版。以前混进过两样内容的编号，先后有意义，也照旧分版，不去猜。"""
    seen = Ledger()
    assert seen.take(visit(t_captured_ms=T + 9)) and seen.take(visit(t_captured_ms=T + 5)) and len(seen.versions(visit())) == 2
    one, two = voice(), voice(duration_s=1)
    mixed = Ledger().has(one, {**two, "t_captured_ms": T + 8000})
    assert mixed.take({**one, "t_captured_ms": T + 3000}) and mixed.take({**two, "t_captured_ms": T + 1000})
    assert [x["t_captured"] for x in mixed.versions(one)] == [ingest.ms_to_dt(T + t) for t in (1000, 3000, 5000, 8000)]


def test_changed_content_is_refused():
    ledger = Ledger().has(note()).has(voice()).has(interval())
    assert refused(ledger, note(text="改了"), voice(stop="recovered"), but(voice(), "blobs.0.sha256", "cd" * 32), interval(app="other")) == [0, 1, 2, 3]
    assert refused(ledger, note(source="iphone:manual", text="另一个来源的同一个编号")) == []


def test_visits_may_come_again():
    """离开了补一版、晚到的旧一版、系统改了离开的时间：都收，先后照 ingest.History。"""
    ledger = Ledger().has(visit()).has(visit(left=T + 9000))
    assert refused(ledger, visit(), visit(left=T + 9000), visit(left=T + 9500), but(visit(), "payload.lat", 51.6)) == []


def test_60_and_60_0_are_two_contents():
    """总账的指纹分得开 60 和 60.0，Python 的 == 分不开：第一次来的一批里、和总账比，都不收两样。"""
    whole, point = voice(duration_s=60), voice(duration_s=60.0)
    assert whole == point
    for a, b in ((whole, point), (point, whole)):
        assert refused(Ledger(), a, b) == [1] and refused(Ledger().has(a), b) == [0] and refused(Ledger().has(a), a, b) == [1] and refused(Ledger(), a, a) == []


ONE_OF_EACH = [note(), voice(), retired(), interval(), gap(), correction(), visit(), visit(None, T + 9)]


@pytest.mark.parametrize("r", ONE_OF_EACH, ids=lambda r: f"{r['kind']} {r['ext_id']}")
def test_an_id_belongs_to_the_device_that_used_it_first(r):
    """别的设备拿同一个编号来：一模一样、读到的时间更早更晚，都不收；第一台删掉了也一样。第一台自己照收。"""
    ledger, erased = Ledger().has(note(1)).has(r), Ledger().has(r, erased=True)
    for t in (0, -5000, 5000):
        again = {**r, "t_captured_ms": r.get("t_captured_ms", T) + t}
        assert refused(ledger, again, device="dev_b") == refused(erased, again, device="dev_b") == [0]
    assert refused(ledger, r) == refused(erased, r) == []


def test_a_visit_of_another_device_cannot_be_ended():
    ledger = Ledger().has(visit())
    assert refused(ledger, visit(left=T + 9000), device="dev_b") == [0] and refused(ledger, visit(left=T + 9000)) == []


def test_copying_a_note_does_not_make_it_yours():
    """dev_b 抄 dev_a 的原话，读到的时间写早一点（History 会当成新的一版，记在 dev_b 名下）：不收，更正也就不成。"""
    early = {**note(), "t_captured_ms": T - 5000}
    ledger = Ledger().has(note())
    assert refused(ledger, early, device="dev_b") == refused(ledger, correction(), device="dev_b") == [0]
    assert refused(ledger, early, correction(), device="dev_b") == refused(ledger, correction(), early, device="dev_b") == [0, 1]
    # 以前已经这样混进来了的：还是 dev_a 的，照总账里谁先
    mixed = Ledger().has(note()).has(early, device="dev_b")
    assert len(mixed.versions(note())) == 2
    assert refused(mixed, note(), correction()) == [] and refused(mixed, early, correction(), device="dev_b") == [0, 1]
    # 第一台的删了，剩下抄的：谁都不能更正，第一台也不能再写
    left = Ledger().has(note(), erased=True).has(early, device="dev_b")
    assert refused(left, correction()) == refused(left, correction(), device="dev_b") == refused(left, note()) == [0]


def test_mixed_contents_are_not_guessed():
    """以前别的设备在同一个编号下写过不一样的：那一份第一台也不能拿来重传；说不清原话是哪一句，不能更正。"""
    mixed = Ledger().has(note()).has(note(text="另一台写的"), device="dev_b")
    assert refused(mixed, note()) == [] and refused(mixed, note(text="另一台写的")) == refused(mixed, correction()) == [0]


def test_erased_ids():
    """本人删掉的再来：起止、时区都一样的放过去，由收件补删；差一样，是拿它的编号写别的，不收。还有没删的一版：只和没删的比。"""
    ledger = Ledger().has(note(), voice(), interval(), erased=True)
    assert refused(ledger, note(), voice(), interval()) == []
    assert refused(ledger, {**note(), "t_event_ms": T + 1}, {**voice(), "t_event_end_ms": T + 601}, {**interval(), "t_event_end_ms": T + 1001}) == [0, 1, 2]
    assert refused(ledger, but(interval(), "tz_offset_min", 60), but(note(), "tz_offset_min", ...)) == [0, 1]
    assert refused(ledger, note(), {**note(), "t_event_ms": T + 1}) == refused(ledger, note(), note(text="改了")) == [1]
    moved = {**note(), "t_event_ms": T + 1}
    assert refused(Ledger().has(note(), erased=True).has(moved), moved, note(), note(text="改了")) == [1, 2]


# ───────────── 手机上删了的录音 ─────────────

def test_a_marker_hides_the_original():
    ledger = Ledger()
    assert ledger.take(voice()) and ledger.take(retired())
    assert [x["gone"] for x in ledger.versions(voice())] == [False, True]
    together = Ledger()
    assert together.take(voice(), retired()) and together.versions(voice())[-1]["gone"]


@pytest.mark.parametrize("at", [T - 1, T + 5000, T + 9000, T + 10**9, ...])
@pytest.mark.parametrize("before", [[], [voice()]], ids=["没到过", "到过"])
def test_a_retired_id_does_not_come_back(before, at):
    """回答丢了，gone 先到：录音后来才到，读到的时间写什么都不收。先到过的也一样，只有那一次原样重传照收（不多存一版）。"""
    ledger = Ledger().has(*before, retired())
    late = but(voice(), "t_captured_ms", at)
    assert refused(ledger, late) == ([] if before and late == voice() else [0])
    assert refused(ledger, but(late, "payload.stop", "recovered")) == refused(ledger, but(late, "payload.duration_s", 1)) == [0]
    ledger.take(late)
    assert ledger.versions(voice())[-1]["gone"] and len(ledger.versions(voice())) == len(before) + 1
    assert refused(Ledger(), retired(), late) == [1]        # 同一批里排在 gone 后面的也是


def test_a_repeated_voice_stays_an_exact_repeat_after_the_marker():
    """录音隔一会儿又说过一遍（record_seen）：那两次原样再来都照收，都还是藏着的。"""
    again = {**voice(), "t_captured_ms": T + 7000}
    ledger = Ledger().has(voice(), again, retired())
    assert ledger.take(voice()) and ledger.take(again) and [x["gone"] for x in ledger.versions(voice())] == [False, True]


def test_an_earlier_voice_reading_stays_an_exact_repeat_after_the_marker():
    """较早的一次晚到，没另存一版。撤回以后它原样再来也照收，比它还早的不收。"""
    early = {**voice(), "t_captured_ms": T + 3000}
    ledger = Ledger()
    assert ledger.take(voice()) and ledger.take(early) and ledger.take(retired())
    assert ledger.take(early) and ledger.take(voice()) and refused(ledger, {**voice(), "t_captured_ms": T + 2999}) == [0]
    assert [x["gone"] for x in ledger.versions(voice())] == [False, True]


def test_markers_do_not_pile_up():
    ledger = Ledger()
    assert ledger.take(retired()) and ledger.take(retired()) and ledger.take(retired(at=T + 9500)) and ledger.take(retired(at=T + 9200), retired())
    assert not ledger.take(retired(at=T + 8000)) and refused(Ledger(), retired(), retired(at=T + 8000)) == [1]
    assert len(ledger.versions(voice())) == 1


def test_a_marker_that_would_not_hide_is_refused():
    """不是同一个开始；比录音早（当前的还是录音）：不收，不能让手机以为藏好了。在同一批里也一样。"""
    seen = Ledger().has(voice(), {**voice(), "t_captured_ms": T + 7000})
    assert refused(seen, retired(at=T + 6000)) == refused(seen, retired(start=T + 1)) == [0] and refused(seen, retired(at=T + 7000)) == []
    assert refused(Ledger(), voice(), retired(at=T + 4999)) == refused(Ledger(), voice(), retired(start=T - 1)) == refused(Ledger(), retired(), retired(start=T - 1)) == [1]
    assert refused(Ledger(), voice(), {**voice(), "t_captured_ms": T + 7000}, retired(at=T + 6000)) == [2]
    assert refused(Ledger(), but(voice(), "t_captured_ms", ...), retired()) == [1]        # 没写什么时候读到的，说不准谁晚
    assert refused(Ledger().has(voice()), retired(start=T + 1), voice()) == [0]           # 不对的 gone 不连累后面那条


def test_only_the_phone_that_recorded_it_can_retire_it():
    assert refused(Ledger().has(voice()), retired(), device="dev_b") == [0]
    assert refused(Ledger().has(retired()), voice(), device="dev_b") == [0]
    mixed = Ledger().has(voice()).has({**voice(), "t_captured_ms": T + 20_000, "payload": {"duration_s": 1, "stop": "user"}}, device="dev_b")
    assert refused(mixed, retired()) == [0] and refused(mixed, retired(at=T + 20_000)) == []        # 混进来的那一版也要藏得住


def test_a_marker_for_an_erased_voice():
    """本人已经删了：手机上再删，gone 照收，录音照样回不来。只到过 gone、又被删掉的：后来的录音起止对不上，不收。"""
    ledger = Ledger().has(voice(), erased=True)
    assert ledger.take(retired()) and refused(ledger, voice()) == [0] and refused(ledger, retired(start=T + 1)) == [0]
    assert refused(Ledger().has(retired(), erased=True), voice()) == [0] and refused(Ledger().has(retired(), erased=True), retired()) == []


def test_any_order_keeps_a_retired_voice_hidden():
    """两台设备、几个时间、几份内容随便来一千遍：收过 gone 以后当前的总是 gone，gone 只有一版，内容只有一份，都是第一台的。"""
    dice, hidden = random.Random(134), 0
    for _ in range(1000):
        ledger, was = Ledger(), False
        for _ in range(8):
            batch = [dice.choice([voice(), voice(), voice(duration_s=60), voice(duration_s=60.0), retired(), retired(start=T + 1)]) for _ in range(dice.randint(1, 3))]
            batch = [{**r, "t_captured_ms": T + dice.randint(0, 6)} for r in batch]
            took = ledger.take(*batch, device=dice.choice(["dev_a", "dev_a", "dev_b"]))
            was = was or took and any("gone" in r for r in batch)
            rows = ledger.versions(voice())
            assert not was or rows[-1]["gone"]
            assert sum(x["gone"] for x in rows) == was and sum(not x["gone"] for x in rows) <= 1 and len({x["device_id"] for x in rows}) <= 1
        hidden += was and len(rows) > 1
    assert hidden > 100


# ───────────── 更正 ─────────────

def test_correction_target():
    assert refused(Ledger().has(note()), correction()) == refused(Ledger().has(note()).has(correction()), correction(3)) == []        # 再更正一次，还是对着原话
    assert refused(Ledger(), note(), correction()) == refused(Ledger(), correction(), note()) == []        # 同一批里的，不分先后
    assert refused(Ledger(), correction()) == [0]
    assert refused(Ledger().has(note(), device="dev_b"), correction()) == [0]                              # 别的设备记的
    assert refused(Ledger().has(note(), device="dev_b"), note(), correction()) == [0, 1]                   # 抄着再送一遍，也还是别的设备记的
    assert refused(Ledger().has(note(source="iphone:manual")), correction()) == [0]                        # 别的来源的
    assert refused(Ledger().has(note(source="iphone:manual")), correction(source="iphone:manual")) == []
    assert refused(Ledger().has(note()).has(correction()), correction(3, target=2)) == [0]                 # 更正指的是更正
    assert refused(Ledger().has(interval()), correction()) == [0]


def test_correction_of_an_erased_note():
    """删掉的不能再更正，把它混在同一批里再送也不行；以前就收下的更正重传照收，它自己也删了的一样。"""
    erased = Ledger().has(note(), erased=True)
    assert refused(erased, correction()) == [0] and refused(erased, note(), correction()) == [1]
    erased.rows[0]["banned"] = True  # 只有身份与永久删除均确认时才交给拒收过滤器
    assert refused(erased, note(), correction()) == []
    assert refused(erased, correction(), device="dev_b") == [0]
    assert refused(erased.has(correction()), correction()) == []
    assert refused(Ledger().has(note(), erased=True).has(correction(), erased=True), correction()) == []


# ───────────── 手动记一笔 ─────────────

class Server:
    """假收件口：记下送来的每一批，照 answers 一次一个地答。"""

    def __init__(self, monkeypatch, *answers, url: str = "http://127.0.0.1:1"):
        self.answers, self.batches, self.waits, self.urls = list(answers), [], [], []
        monkeypatch.setenv("LOCAL_HELPER_URL", url)
        monkeypatch.setenv("LOCAL_HELPER_TOKEN", "synthetic")
        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda _, request: self.take(request))
        monkeypatch.setattr(manual.time, "sleep", self.waits.append)

    def take(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.urls.append(str(request.url))
        assert request.method == "PUT" and request.url.path.startswith("/v1/batches/sha256:") and request.headers["Authorization"] == "Bearer synthetic"
        self.batches.append([r["raw"] for r in ingest.parse_batch(request.content, 1 << 20).records])
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    @property
    def sent(self) -> dict:
        (line,), = {tuple(b) for b in self.batches}        # 送了几遍也是同一条
        return json.loads(line)


def stored(**over) -> httpx.Response:
    return httpx.Response(200, json={"status": "stored", "records": 1, "new": 1, "same": 0, "refused": 0, **over})


def run(monkeypatch, capfd, raw: bytes, *argv: str) -> tuple[int, str, str]:
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw)))
    code = manual.main(list(argv))
    out, err = capfd.readouterr()
    assert SECRET not in out + err and "synthetic" not in out + err
    return code, out, err


def test_note_and_correction(monkeypatch, capfd):
    server = Server(monkeypatch, stored())
    code, out, _ = run(monkeypatch, capfd, f"  {SECRET}\n第二行\n".encode(), "note", "file:///etc/hosts")
    r = server.sent
    assert code == 0 and json.loads(out) == {"ext_id": r["ext_id"], "new": 1, "same": 0, "refused": 0}
    assert (r["source"], r["kind"], r["t_event_ms"]) == ("mac:manual", "owner.note", r["t_captured_ms"])
    assert r["payload"] == {"text": f"  {SECRET}\n第二行", "ref": "file:///etc/hosts"}

    server = Server(monkeypatch, stored())
    assert run(monkeypatch, capfd, SECRET.encode(), "correction", r["ext_id"])[0] == 0
    assert server.sent["kind"] == "owner.correction" and server.sent["payload"] == {"text": SECRET, "target": r["ext_id"]} and server.sent["ext_id"] != r["ext_id"]


def test_time_and_zone():
    now = datetime(2026, 7, 14, 9, 0, 0, 123_000, tzinfo=timezone(timedelta(hours=-3, minutes=-30)))
    r = manual.make("owner.note", b"a", None, now)
    assert (r["t_event_ms"], r["tz_offset_min"]) == (1_784_032_200_123, -210)


def test_lost_answer_sends_the_same_record_again(monkeypatch, capfd):
    server = Server(monkeypatch, httpx.ReadTimeout("x"), httpx.Response(503, text=SECRET), stored(new=0, same=1))
    code, out, _ = run(monkeypatch, capfd, SECRET.encode(), "note")
    assert (code, json.loads(out)["same"], len(server.batches), server.waits) == (0, 1, 3, [1, 3]) and server.sent


@pytest.mark.parametrize("answers, said", [
    ([httpx.Response(422, json={"error": "bad_batch", "detail": SECRET})], "HTTP 422"),
    ([httpx.Response(403, text=SECRET)], "HTTP 403"),
    ([httpx.Response(500, text=SECRET)] * 3, "不知道收下没有"),
    ([httpx.ConnectError(SECRET)] * 3, "不知道收下没有"),
    ([httpx.Response(200, text=SECRET)], "不知道收下没有"),
    ([httpx.Response(200, json=[SECRET])], "不知道收下没有"),
    ([stored(new=0, refused=1)], "没留下"),
    ([httpx.Response(302, headers={"Location": "https://example.invalid/"}, json={"new": 1, "same": 0, "refused": 0})], "HTTP 302"),
    ([httpx.Response(307, headers={"Location": "http://127.0.0.1:1/again"})], "HTTP 307"),
], ids=["不收", "没准", "那头出错", "连不上", "看不懂的回答", "不是对象的回答", "删过的", "转走还说收了", "转回自己"])
def test_failures_do_not_repeat_the_body(monkeypatch, capfd, answers, said):
    """没成都不是 0；服务器把正文抄回来也不打。"""
    server = Server(monkeypatch, *answers)
    code, _, err = run(monkeypatch, capfd, SECRET.encode(), "note")
    assert code == 1 and said in err and not server.answers


LOST, NO = httpx.ReadTimeout(SECRET), {"json": {"error": "not_authorized", "detail": SECRET}}


@pytest.mark.parametrize("answers, why", [
    ([LOST, httpx.Response(403, **NO)], "HTTP 403"),
    ([httpx.Response(503, text=SECRET), httpx.Response(401, **NO)], "HTTP 401"),
    ([httpx.ConnectError(SECRET), LOST, httpx.Response(403, **NO)], "HTTP 403"),
    ([LOST, httpx.ConnectError(SECRET), httpx.Response(302, headers={"Location": "https://example.invalid/"})], "HTTP 302"),
], ids=["回答丢了，撤权", "那头出错，令牌作废", "最后一遍才撤权", "转走"])
def test_a_refusal_after_a_lost_answer_is_not_the_last_word(monkeypatch, capfd, answers, why):
    """前一遍可能已经收下，后来说不收只说那一遍：不知道收下没有，编号要留着。"""
    server = Server(monkeypatch, *answers)
    code, out, err = run(monkeypatch, capfd, SECRET.encode(), "note")
    assert (code, out, server.answers) == (1, "", [])
    assert err == f"不知道收下没有（{why}），编号是 {server.sent['ext_id']}。再运行一次会另记一条，先看看总账里有没有它\n"


@pytest.mark.parametrize("answers", [[httpx.Response(403, **NO)], [httpx.ConnectError(SECRET), httpx.Response(403, **NO)]], ids=["头一遍", "前一遍没连上"])
def test_a_refusal_with_nothing_sent_before_it_is_final(monkeypatch, capfd, answers):
    """对照：以前没有哪一遍可能送到，说不收就是没收下。"""
    server = Server(monkeypatch, *answers)
    code, out, err = run(monkeypatch, capfd, SECRET.encode(), "note")
    assert (code, out, err, server.answers) == (1, "", f"没收下（HTTP 403）。{manual.WHY[403]}\n", [])


@pytest.mark.parametrize("over, code", [({"new": 0, "same": 1}, 0), ({}, 0), ({"new": 0, "refused": 1}, 1)], ids=["已有", "新的", "删过的"])
def test_a_receipt_after_a_lost_answer_still_counts(monkeypatch, capfd, over, code):
    """对照：回执对得上，前面丢过回答也照它说的。"""
    server = Server(monkeypatch, LOST, stored(**over))
    got, out, err = run(monkeypatch, capfd, SECRET.encode(), "note")
    assert got == code and json.loads(out) == {"ext_id": server.sent["ext_id"], "new": 1, "same": 0, "refused": 0, **over}
    assert "不知道" not in err and ("没留下" in err) == bool(code)


RECEIPT = {"status": "stored", "records": 1, "new": 1, "same": 0, "refused": 0}
NO_RECEIPT = {
    "一条也没说到": {"new": 0}, "多说了一条": {"same": 1}, "说的是两条": {"records": 2, "new": 2}, "条数不对": {"records": 2}, "一条都没有": {"records": 0, "new": 0},
    "True 不是 1": {"new": True}, "False 不是 0": {"refused": False}, "条数是 True": {"records": True}, "小数": {"new": 1.0}, "负数": {"new": 2, "same": -1}, "空值": {"same": None},
    "还没存": {"status": "pending"}, "状态是空值": {"status": None}, "状态不是字": {"status": ["stored"]}, "状态大写": {"status": "STORED"},
    "数字写成字": {"new": "1"}, "抄回正文": {"new": SECRET}, "抄在 same": {"same": SECRET}, "抄在 refused": {"refused": [SECRET]}, "抄在条数": {"records": {SECRET: SECRET}}, "抄在状态": {"status": SECRET},
}


@pytest.mark.parametrize("reply", [*({**RECEIPT, **over} for over in NO_RECEIPT.values()), *({k: v for k, v in RECEIPT.items() if k != gone} for gone in RECEIPT),
                                   {}, [RECEIPT], [], None, True, 1, SECRET],
                         ids=[*NO_RECEIPT, *(f"没有 {k}" for k in RECEIPT), "空的", "外面套了一层", "空数组", "null", "true", "数字", "一句话"])
def test_what_is_no_receipt_is_not_success(monkeypatch, capfd, reply):
    """回执对不上：不知道收下没有。编号留着，不再送一遍，那头说的一个字都不打。桌面采集用同一条规则。"""
    server = Server(monkeypatch, httpx.Response(200, content=json.dumps(reply)))
    code, out, err = run(monkeypatch, capfd, SECRET.encode(), "note")
    assert (code, out, len(server.batches), server.waits) == (1, "", 1, [])
    assert err == f"不知道收下没有（回执对不上），编号是 {server.sent['ext_id']}。再运行一次会另记一条，先看看总账里有没有它\n"
    assert receipt_counts(reply, 1) is None
    server = Server(monkeypatch, httpx.Response(200, content=json.dumps(reply)))
    with pytest.raises(desktop.Stopped, match="^服务器的回执对不上送去的条数$"):
        desktop.deliver(manual.connect("http://127.0.0.1:1", "synthetic"), [note()])


def test_an_answer_nested_too_deep_keeps_the_id(monkeypatch, capfd):
    server = Server(monkeypatch, httpx.Response(200, text="[" * 200_000))
    code, out, err = run(monkeypatch, capfd, SECRET.encode(), "note")
    assert (code, out) == (1, "") and "不知道收下没有" in err and server.sent["ext_id"] in err


@pytest.mark.parametrize("over, code", [
    ({}, 0), ({"new": 0, "same": 1}, 0), ({"status": "duplicate"}, 0), ({"status": "duplicate", "new": 0, "same": 1}, 0),
    ({"new": 0, "refused": 1}, 1), ({"status": "duplicate", "new": 0, "refused": 1}, 1), ({"note": SECRET}, 0),
], ids=["新的", "已有", "整批来过", "整批来过，已有", "删过的", "整批来过，删过的", "多一项，不打"])
def test_what_is_a_receipt(monkeypatch, capfd, over, code):
    """对得上的照旧：打编号和三个数，删过的不是 0。"""
    server = Server(monkeypatch, stored(**over))
    got, out, err = run(monkeypatch, capfd, SECRET.encode(), "note")
    counts = {k: {**RECEIPT, **over}[k] for k in ("new", "same", "refused")}
    assert got == code and out == json.dumps({"ext_id": server.sent["ext_id"], **counts}) + "\n" and ("没留下" in err) == bool(code) == bool(err)
    Server(monkeypatch, stored(**over))
    desktop.deliver(manual.connect("http://127.0.0.1:1", "synthetic"), [note()])


def test_a_receipt_counts_what_was_sent():
    receipt = {"status": "stored", "records": 6, "new": 3, "same": 2, "refused": 1}
    assert receipt_counts(receipt, 6) == {"new": 3, "same": 2, "refused": 1}
    assert [receipt_counts(receipt, n) for n in (0, 1, 5, 7)] == [None] * 4 and receipt_counts({**receipt, "new": 2}, 6) is None


@pytest.mark.parametrize("raw, argv", [
    (b"", ["note"]), (b"\n", ["note"]), (b"\xff", ["note"]), ("字".encode() * 16_385, ["note"]), (b"a" * 70_000, ["note"]),
    (b"a", ["note", "x" * 257]), (b"a", ["correction", "上一条"]),
], ids=["空的", "只有换行", "不是 UTF-8", "太长", "太大", "标签长", "不是编号"])
def test_bad_input_is_not_sent(monkeypatch, capfd, raw, argv):
    server = Server(monkeypatch)
    assert run(monkeypatch, capfd, raw, *argv)[0] == 1 and not server.batches


def test_nothing_happens_without_being_asked(monkeypatch, capfd):
    """参数不对、环境变量没写明：不读标准输入，不连。"""
    server = Server(monkeypatch)
    monkeypatch.setattr(sys, "stdin", None)
    assert [manual.main(a) for a in ([], ["other"], ["correction"], ["note", "a", "b"])] == [2] * 4
    for name in ("LOCAL_HELPER_URL", "LOCAL_HELPER_TOKEN"):
        with monkeypatch.context() as m:
            m.delenv(name)
            assert manual.main(["note"]) == 2
    capfd.readouterr()
    assert not server.batches


@pytest.mark.parametrize("url", ["https://example.invalid", "https://example.invalid:8443", "HTTPS://example.invalid/", "http://localhost:8090", "http://127.0.0.1:8090", "http://127.0.0.2", "http://[::1]:8090"])
def test_addresses_that_are_allowed(monkeypatch, capfd, url):
    """https 核对证书和名字；不看系统的代理，不跟着转走。"""
    http = manual.connect(url, "synthetic").http
    context = http._transport._pool._ssl_context
    assert (http.follow_redirects, http.trust_env, context.verify_mode, context.check_hostname) == (False, False, ssl.CERT_REQUIRED, True)
    server = Server(monkeypatch, stored(), url=url)
    assert run(monkeypatch, capfd, SECRET.encode(), "note")[0] == 0 and httpx.URL(server.urls[0]).host == httpx.URL(url).host


@pytest.mark.parametrize("url", [
    "http://example.invalid", "http://192.168.1.2:8090", "http://10.0.0.1", "http://0.0.0.0", "http://[fe80::1]", "http://localhost.example.invalid", "http://127.0.0.1.example.invalid", "http://2130706433",
    "https://user:pw@example.invalid", "https://user@example.invalid", "https://@example.invalid", "http://localhost@example.invalid", "http://127.0.0.1\\@example.invalid",
    "https://example.invalid?a=pw", "https://example.invalid/?", "https://example.invalid#pw", "https://example.invalid#",
    "ftp://127.0.0.1", "file:///etc/hosts", "127.0.0.1:8090", "localhost:8090", "//example.invalid", "https://", "https:///pw", " https://example.invalid",
    "https://example.invalid\n", "https://[::1", "http://127.0.0.1:pw", "http://127.0.0.1:0", "http://127.0.0.1:99999", "https://①.example", "https://xn--zzzzzz--.invalid",
])
def test_addresses_that_are_refused(monkeypatch, capfd, url):
    """不读标准输入，不连；说的话里不带地址（可能写着密码）。"""
    server = Server(monkeypatch, url=url)
    monkeypatch.setattr(sys, "stdin", None)
    assert manual.main(["note"]) == 2 and not server.urls
    out, err = capfd.readouterr()
    assert not out and "LOCAL_HELPER_URL" in err and not any(x in err for x in ("pw", "example", "Traceback"))
