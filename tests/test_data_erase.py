"""彻底删除（local_helper/erase.py）不连库测得到的：删什么、什么时候整个不删、写哪些表、提交以后的文件、预演的话。

库是假的（Conn）：照语句里的字回编好的几行。每条语句都拿 psycopg 自己的代码换一遍占位符、转一遍参数，数目、类型不对当场报错；
语句本身对不对、查出来的对不对，要在测试库上才知道，这里不算测过。全是编的数据。

  python -m pytest --noconftest tests/test_data_erase.py
"""

import ast
import json
import re
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from psycopg._queries import PostgresQuery
from psycopg.adapt import Transformer

from local_helper import erase, ingest
from local_helper.blobstore import BlobStore, blob_key
from local_helper.erase import Rule, Scope

T0 = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)
MANUAL = "iphone:manual"
NOTE, FIX = "11111111-0000-4000-8000-000000000001", "22222222-0000-4000-8000-000000000002"
CONV, OTHER = "conv-a", "conv-b"
SQL = Path(erase.__file__).with_name("sql")


class Rows(list):
    @property
    def rowcount(self):
        return len(self)

    def fetchall(self):
        return list(self)

    def fetchone(self):
        return self[0] if self else None


class Conn:
    """假的连接，也当游标用。answers：[(语句里要有的字, 几行，或者照参数给几行的函数)]，照先后认头一个；没有的是空的。"""

    def __init__(self, *answers):
        self.answers, self.log, self.autocommit, self.broken, self.rolled_back = [*answers, ("count(*)", [{"n": 0}])], [], False, False, 0

    def cursor(self):
        return self

    @contextmanager
    def transaction(self):
        try:
            yield
        except BaseException:
            self.rolled_back += 1
            raise

    def execute(self, query, args=()):
        PostgresQuery(Transformer()).convert(query, args)
        self.log.append((query, args))
        for words, rows in self.answers:
            if all(w in query for w in ([words] if isinstance(words, str) else words)):
                return Rows(rows(args) if callable(rows) else rows)
        return Rows()

    def executemany(self, query, many):
        for args in many:
            self.execute(query, args)

    def ran(self, words):
        return [args for q, args in self.log if words in q]


class Pool:
    def __init__(self, conn):
        self.conn = conn

    @contextmanager
    def connection(self):
        yield self.conn


@pytest.fixture()
def store(tmp_path):
    (tmp_path / "archive").mkdir()
    return BlobStore(str(tmp_path / "archive"))


def row(seq, source, kind, ext_id, t=T0, **more):
    return {"seq": seq, "source_id": source, "kind": kind, "ext_id": ext_id, "t_event": t, "t_event_end": None, "tz_offset_min": 0,
            "batch_sha256": f"b{seq}", "size": 10, **more}


def ledger(*rows):
    """总账里没删的几行，答 _rows_where 的两种问法：照编号，照身份。"""
    def answer(args):
        if len(args) == 1:
            return [r for r in rows if r["seq"] in args[0]]
        want = set(zip(*args)) if len(args) == 3 else set()        # 别的问法（从哪个对话记下的）：没有
        return [r for r in rows if (r["source_id"], r["kind"], r["ext_id"]) in want]
    return "octet_length(r.payload::text) AS size", answer


def window(*seqs):
    """落在窗里的几行（_window 不限 App 的那一句）。"""
    return "SELECT r.seq FROM records r WHERE r.erased_by IS NULL AND r.t_event < %s AND r.t_event >= %s AND r.kind <> %s", [{"seq": s} for s in seqs]


def reaching(*rows):
    """开始得比窗早、伸进来的一整段（_window 里那一句）：照参数挑，两头都是严格的。后面跟着的：App 是字，这一批新存的几版是一串编号。"""
    def answer(args):
        sources, kinds, before, after, *more = args
        return [r for r in rows if (r["source_id"], r["kind"]) in set(zip(sources, kinds)) and r["t_event"] < before
                and r["t_event_end"] and r["t_event_end"] > after and all(r["seq"] in x if isinstance(x, list) else r.get("app") == x for x in more)]
    return "r.t_event < %s AND r.t_event_end > %s", answer


NOTHING_LEFT = ("FILTER", [dict.fromkeys(("batches", "videos", "files", "diary_days", "errand_folders", "screenpipe"), 0)])


def untouched(c):
    """只读过：没拿收件的锁，没写。"""
    return not [q for q, _ in c.log if re.match(r"\s*(INSERT|UPDATE|DELETE|LOCK)", q) or "pg_advisory" in q]


@pytest.fixture()
def hand(tmp_path):
    return {k: tmp_path / f"{k}.md" for k in erase.HAND}


def hour(**more):
    return Scope(T0, T0 + timedelta(hours=1), now=NOW, **more)


@pytest.fixture()
def written(monkeypatch):
    """_write 往总账里写的几条，编号从 900 起。"""
    out = []

    def append(conn, blobs, device, lines, max_bytes):
        out.extend((device, x) for x in lines)
        return [900 + len(out) - len(lines) + i for i in range(len(lines))]
    monkeypatch.setattr(ingest, "append_records", append)
    return out


# ───────────── 引着谁 ─────────────

def test_it_loads_no_retired_module():
    tree = ast.parse(Path(erase.__file__).read_text(encoding="utf-8"))
    used = {f"{'.' * n.level}{n.module or ''}" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not [x for x in used if x.startswith((".projections", ".gateway", ".model", ".agent", ".sensitive"))]
    assert {x for x in used if x.startswith(".secretary")} == {".secretary"}
    assert "httpx" not in {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    from_secretary = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module == "secretary" for a in n.names}
    assert {x for x in from_secretary if not x.isupper()} == {"uploads"}


@pytest.mark.parametrize("name", ["Encoder", "NotReady", "Broken", "Undone", "FRAME", "WHOLE_ERRAND", "black_incoming", "rerun", "sweep", "finish_files",
                                  "drop_unused", "drop_files", "ledger_top", "local_time", "_without_erased"])
def test_what_the_kept_modules_call_is_still_here(name):
    assert hasattr(erase, name)


# ───────────── 范围 ─────────────

def test_the_window_is_half_open_and_limited_to_its_source():
    s = hour(source=MANUAL)
    assert s.holds(MANUAL, T0, T0) and not s.holds("mac:manual", T0, T0)
    assert not s.holds(MANUAL, s.end, s.end) and not s.holds(MANUAL, T0 - timedelta(seconds=1), T0 - timedelta(seconds=1))
    assert s.holds(MANUAL, T0 - timedelta(hours=1), T0)
    assert Scope(now=NOW).end == NOW


@pytest.mark.parametrize("wrong", [
    dict(t_from=T0, conversation=CONV), dict(source=MANUAL, memory="f1"), dict(app="A", errand="2026-12-20-1"), dict(title="x"), dict(source=" "),
    dict(memory="x1"), dict(errand="../x"), dict(t_to=NOW + timedelta(1)), dict(t_from=T0, t_to=T0)])
def test_a_scope_that_makes_no_sense_is_refused(wrong):
    with pytest.raises(ValueError):
        Scope(**wrong, now=NOW).check()


def test_a_memory_can_take_the_turns_with_it():
    s = Scope(memory="f12", turns=True)
    s.check()
    assert s.describe() == {"memory": "f12", "turns": True} and not s.windowed


def test_rules(tmp_path):
    f = tmp_path / "规则.md"
    assert erase.load_rules(f) == [] and not f.exists()
    f.write_text("# 说明\n- 不算：过 1 天删图\n## 只删图\n\n%% - 关掉的：过 3 天删图 %%\n- WeChat：过 30 天删图\n")
    assert erase.load_rules(f) == [Rule("WeChat", 30)]
    for bad in ("- WeChat 30", "- WeChat：过 0 天删图", "- A：过 1 天删图\n- A：过 2 天删图"):
        f.write_text(f"## 只删图\n{bad}\n")
        with pytest.raises(erase.RulesError):
            erase.load_rules(f)


# ───────────── 手记和更正 ─────────────

def test_a_correction_goes_with_its_note_whenever_it_was_written(store):
    note, fix = row(1, MANUAL, "owner.note", NOTE), row(2, MANUAL, "owner.correction", FIX, T0 + timedelta(days=9))
    c = Conn(window(1), ledger(note, fix), ("r.payload->>'target' = n.x", [fix]))
    p = erase.plan(c, hour(), store)
    assert [r["seq"] for r in p.rows] == [1, 2]
    assert p.identity == {(MANUAL, "owner.note", NOTE), (MANUAL, "owner.correction", FIX)}
    assert c.ran("r.payload->>'target' = n.x") == [([MANUAL], [NOTE], "owner.correction")]      # 照来源加编号认
    assert erase.report(p)["records"] == {"owner.correction": 1, "owner.note": 1}


def test_a_correction_alone_leaves_its_note(store):
    fix = row(2, MANUAL, "owner.correction", FIX)
    c = Conn(window(2), ledger(row(1, MANUAL, "owner.note", NOTE, T0 - timedelta(days=1)), fix))
    p = erase.plan(c, hour(), store)
    assert [r["seq"] for r in p.rows] == [2] and p.identity == {(MANUAL, "owner.correction", FIX)}
    assert not c.ran("r.payload->>'target' = n.x")


def incoming(kind, ext_id, source=MANUAL, **payload):
    return {"source": source, "kind": kind, "ext_id": ext_id, "payload": payload, "gone": False, "blobs": []}


def test_a_correction_that_arrives_after_its_note_was_erased_is_refused():
    c = Conn(("FROM tombstones", [{"source_id": MANUAL, "ext_id": NOTE}]))
    recs = [incoming("owner.note", "another", text="a"), incoming("owner.correction", FIX, text="b", target=NOTE),
            incoming("owner.correction", "x1", text="c", target="another"), incoming("owner.correction", "x2", "mac:manual", text="d", target=NOTE),
            incoming("owner.correction", "x3", text="e", target=[NOTE]), incoming("activity.gap", "x4", reason="idle")]
    assert erase.black_incoming(c, None, recs) == []
    assert [r["ext_id"] for r in recs] == ["another", "x1", "x2", "x3", "x4"]


def test_nothing_is_asked_when_no_correction_comes_in():
    c = Conn()
    erase.black_incoming(c, None, [incoming("owner.note", NOTE, text="a")])
    assert c.log == []


def test_what_erasing_a_note_writes(store, written):
    note, fix = row(1, MANUAL, "owner.note", NOTE), row(2, MANUAL, "owner.correction", FIX, T0 + timedelta(days=9))
    c = Conn(window(1), ledger(note, fix), ("r.payload->>'target' = n.x", [fix]),
             ("FROM batches", [{"batch_sha256": "b1", "object_key": "inbox/2026/12/b1.jsonl", "byte_size": 5}]))
    p = erase.plan(c, hour(), store)
    c.log.clear()
    seq, keys = erase._write(c, store, p, erase.report(p), erase.Encoder(store, False), "测试", 1 << 20)
    assert seq == 900 and keys == ["inbox/2026/12/b1.jsonl"]
    (device, rec), = written
    assert (device, rec["kind"]) == ("dev_erase", "ledger.erase") and NOTE not in json.dumps(rec)      # 删除记录里不带编号、不带内容
    assert c.ran("SET payload = '{}', gone = true") == [(900, [1, 2])]
    assert {a[:3] for a in c.ran("INSERT INTO tombstones")} == {(MANUAL, "owner.note", NOTE), (MANUAL, "owner.correction", FIX)}
    assert c.ran("INSERT INTO erase_scopes")[0][2:4] == (T0, T0 + timedelta(hours=1))
    assert c.ran("INSERT INTO erase_files") == [("inbox/2026/12/b1.jsonl", 900)]


@pytest.mark.parametrize("scope", [
    dict(t_from=T0, t_to=T0 + timedelta(hours=1), turns=True), dict(app="A"), dict(app="A", title="B"), dict(source=MANUAL), dict(conversation=CONV, turns=True),
    dict(conversation=erase.INBOX), dict(memory="f1", turns=True), dict(errand="2026-12-20-1"), dict(rules=[Rule("A", 1)])])
def test_every_kind_of_scope_is_planned_and_said(store, scope):
    p = erase.plan(Conn(), Scope(**scope, now=NOW), store)
    assert p.empty and erase.text(erase.report(p)).startswith("预演")


def test_a_window_with_nothing_in_it_is_still_kept(store, written):
    c = Conn(NOTHING_LEFT)
    rep = erase.execute(Pool(c), store, hour(source=MANUAL), by="测试")
    assert rep["seq"] == 900 and rep["errors"] == [] and len(c.ran("INSERT INTO erase_scopes")) == 1
    assert erase.text(rep).startswith("已删除（删除记录 900）")
    assert [q.split("(")[0] for q, _ in c.log if "pg_advisory" in q][:1] == ["SELECT pg_advisory_xact_lock"]


# ───────────── 一整段的 ─────────────

BEFORE = T0 - timedelta(hours=2)


def test_only_these_pairs_are_spans():
    assert set(erase.SPANS) == {("iphone:location", "location.visit"), ("iphone:voice", "voice.memo"), ("mac:activity", "activity.interval"),
                                ("mac:activity", "activity.gap"), ("windows:activity", "activity.interval"), ("windows:activity", "activity.gap")}


@pytest.mark.parametrize("source, kind", erase.SPANS)
def test_a_span_that_reaches_into_the_window_goes_with_every_version(store, source, kind):
    """还没写离开的那一版在窗外，也是它；刚好停在窗开头的不算；别的来源用了同一个编号的不算。"""
    other = "windows:activity" if source != "windows:activity" else "mac:activity"
    rows = [row(1, source, kind, "x", BEFORE), row(2, source, kind, "x", BEFORE, t_event_end=T0 + timedelta(milliseconds=1)),
            row(3, source, kind, "y", BEFORE, t_event_end=T0), row(4, other, kind, "x", BEFORE)]
    p = erase.plan(Conn(reaching(*rows), ledger(*rows)), hour(), store)
    assert [r["seq"] for r in p.rows] == [1, 2] and p.identity == {(source, kind, "x")}
    rep = erase.report(p)
    assert rep["crossing"] == 1 and "1 条伸到窗外面" in erase.text(rep)


def test_the_preview_counts_what_ends_after_the_window_too(store):
    rows = [row(1, "iphone:voice", "voice.memo", "v", T0, t_event_end=T0 + timedelta(hours=1)),
            row(2, "iphone:voice", "voice.memo", "w", T0, t_event_end=T0 + timedelta(hours=2))]
    rep = erase.report(erase.plan(Conn(window(1, 2), ledger(*rows)), hour(), store))
    assert rep["records"] == {"voice.memo": 2} and rep["crossing"] == 1


@pytest.mark.parametrize("scope, pairs", [
    (dict(source="mac:activity"), {("mac:activity", "activity.interval"), ("mac:activity", "activity.gap")}),
    (dict(app="Safari"), {("mac:activity", "activity.interval"), ("windows:activity", "activity.interval")}), (dict(source="iphone:notes"), None)])
def test_a_limited_window_only_looks_at_its_own_spans(store, scope, pairs):
    c = Conn()
    erase.plan(c, hour(**scope), store)
    asked = c.ran("r.t_event < %s AND r.t_event_end > %s")
    assert [set(zip(a[0], a[1])) for a in asked] == ([pairs] if pairs else [])
    assert [a[2:] for a in asked] == ([[T0, T0, *([scope["app"]] if "app" in scope else [])]] if pairs else [])


def standing():
    """12 点到 13 点以前删过，窗还有效。"""
    scope = {"erase_seq": 7, "runs": [7], "t_from": T0, "t_to": T0 + timedelta(hours=1), "source": None, "app": None, "title": None, "chat": False, "links": {}}
    return "FROM erase_scopes", lambda a: [scope] if scope["t_to"] > a[0] and scope["t_from"] < a[1] else []


def test_a_departure_that_arrives_late_takes_the_arrival_with_it(store, written):
    """以前只收到到达（窗外的一个时刻，留着）；离开送来才看出这一段盖住了删过的窗。"""
    source, kind = "iphone:location", "location.visit"
    arrived, left = row(1, source, kind, "v", T0 - timedelta(hours=5)), row(9, source, kind, "v", T0 - timedelta(hours=5), t_event_end=T0 + timedelta(hours=5))
    c = Conn(standing(), reaching(arrived, left), ledger(arrived, left))
    rec = {"source": source, "kind": kind, "t_event": left["t_event"], "t_event_end": left["t_event_end"], "new": True, "seq": 9}
    gone, _ = erase.rerun(c, store, [rec], 1, SimpleNamespace(broken={}, take=lambda wants: []))
    assert gone == {1, 9} and [a[:3] for a in c.ran("INSERT INTO tombstones")] == [(source, kind, "v")]
    assert c.ran("SET payload = '{}', gone = true") == [(900, [1, 9])]


def arrives(c, store, *recs):
    """这几行（row）收进来了，补删；new 是 False 的是原样重传。返回删了总账里的哪几版。"""
    recs = [{"source": r["source_id"], "kind": r["kind"], "ext_id": r["ext_id"], "t_event": r["t_event"], "t_event_end": r["t_event_end"],
             "seq": r["seq"], "new": new} for r, new in recs]
    return erase.rerun(c, store, recs, 1, SimpleNamespace(broken={}, take=lambda wants: []))[0]


OLD_SPANS = pytest.mark.parametrize("source, kind", [("iphone:location", "location.visit"), ("iphone:voice", "voice.memo")])


def kept_by_the_old_rule(source, kind):
    """v5.5 以前只看开始的时间：开始得比窗早、伸进窗里的，那次删除留下了。"""
    return row(1, source, kind, "old", BEFORE, t_event_end=T0 + timedelta(minutes=30))


@OLD_SPANS
def test_a_late_record_does_not_take_what_an_old_erase_kept(store, written, source, kind):
    """窗里晚到一条别的：只删那一条。旧的那条不删，从它来的提醒、抄着那个提醒的问答也不挡住收件。本人再删一次这段时间，它才算在里面。"""
    old, note = kept_by_the_old_rule(source, kind), row(9, MANUAL, "owner.note", NOTE)
    derived = (("payload->'memo'->>'seq' = ANY(%s)", lambda a: [dict(zip(("source_id", "kind", "ext_id"), REMINDER))] if "1" in a[2] else []),
               ("AND payload->'where'->>'by' = 'chat'", lambda a: [{"c": OTHER, "n": 3}] if "r1" in a[2] else []))
    rows = ledger(old, row(2, *REMINDER), note)
    c = Conn(standing(), window(9), reaching(old), rows, *derived)
    assert arrives(c, store, (note, True)) == {9}
    assert c.ran("SET payload = '{}', gone = true") == [(900, [9])] and [a[:3] for a in c.ran("INSERT INTO tombstones")] == [(MANUAL, "owner.note", NOTE)]
    p = erase.plan(Conn(reaching(old), rows, *derived), hour(), store)
    assert (source, kind, "old") in p.identity and erase.report(p)["crossing"] == 1 and p.blocked == ([f"{OTHER}/3"] if kind == "voice.memo" else [])


@OLD_SPANS
def test_only_what_is_new_in_this_batch_is_stretched_into_an_old_window(store, written, source, kind):
    """原样重传的旧的一条留着；同一批里新来的一条伸进窗里，删；刚好停在窗开头的，不删。"""
    old = kept_by_the_old_rule(source, kind)
    new, touching = row(8, source, kind, "new", BEFORE, t_event_end=T0 + timedelta(milliseconds=1)), row(9, source, kind, "touch", BEFORE, t_event_end=T0)
    c = Conn(standing(), reaching(old, new, touching), ledger(old, new, touching))
    assert arrives(c, store, (old, False)) == set() and written == [] and untouched(c)
    assert arrives(c, store, (old, False), (new, True), (touching, True)) == {8}
    assert [a[:3] for a in c.ran("INSERT INTO tombstones")] == [(source, kind, "new")]


def test_hiding_an_old_recording_does_not_purge_it(store, written):
    """手机上删了一条旧录音（gone，没有结尾）：只是藏起来，原件不能借着旧的窗删掉。开始得离窗很近，补删看得到这个窗。"""
    near = T0 - timedelta(minutes=5)
    old = {**kept_by_the_old_rule("iphone:voice", "voice.memo"), "t_event": near}
    marker = row(9, "iphone:voice", "voice.memo", "old", near)
    c = Conn(standing(), reaching(old, marker), ledger(old, marker))
    assert arrives(c, store, (marker, True)) == set() and written == [] and untouched(c)


@pytest.mark.parametrize("kind, end", [("location.visit", None), ("location.track", T0 + timedelta(hours=1))])
def test_nothing_else_is_stretched_to_its_end(store, kind, end):
    c = Conn(standing())
    rec = {"source": "iphone:location", "kind": kind, "t_event": T0 - timedelta(hours=5), "t_event_end": end, "new": True, "seq": 9}
    assert erase.rerun(c, store, [rec], 1, SimpleNamespace(broken={})) == (set(), []) and len(c.log) == 1


# ───────────── 一个 App ─────────────

def test_an_app_takes_its_activity_intervals(store):
    interval = row(5, "mac:activity", "activity.interval", "u5")
    c = Conn(("r.kind = %s AND r.payload->>'app' = %s", lambda a: [{"seq": 5}] if a[-2:] == ["activity.interval", "Safari"] else []), ledger(interval))
    assert [r["seq"] for r in erase.plan(c, hour(app="Safari"), store).rows] == [5]


@pytest.mark.parametrize("kind, asked", [("activity.interval", True), ("location.visit", False)])
def test_a_late_record_reruns_the_windows_it_can_be_in(monkeypatch, store, kind, asked):
    seen = []
    monkeypatch.setattr(erase, "plan", lambda conn, s, store, broken: seen.append(s) or erase.Plan(s))
    scope = {"erase_seq": 7, "runs": [7], "t_from": T0, "t_to": T0 + timedelta(hours=1), "source": None, "app": "Safari", "title": None, "chat": False, "links": {}}
    recs = [{"source": "s", "kind": kind, "t_event": T0, "t_event_end": None, "new": True, "seq": 9}]
    assert erase.rerun(Conn(("FROM erase_scopes", [scope])), store, recs, 1, SimpleNamespace(broken={})) == (set(), [])
    assert [(s.seq, s.app) for s in seen] == [(7, "Safari")] * asked


# ───────────── 以前的问答里抄着的 ─────────────

REMINDER = ("secretary", "chat.reminder", "r1")


def chat(*more):
    """对话 CONV 建过提醒 r1，后来在 OTHER 的第 3 轮里改过它。"""
    reminder, turn = row(1, *REMINDER), row(2, "mac:gateway", "gateway.turn", f"{OTHER}/3")
    return Conn(*more, ("r.payload->'where'->>'conversation_id' = %s)))", [reminder]), ledger(reminder, turn),
                ("AND payload->'where'->>'by' = 'chat'", lambda a: [{"c": OTHER, "n": 3}] if "r1" in a[2] else []),
                (["(r.payload->>'turn')::int >= %s", "split_part(r.ext_id, '/', 1) = %s"], lambda a: [turn] if a[2:4] == (OTHER, 3) else []))


def test_a_kept_turn_that_copies_what_is_erased_stops_the_whole_erase(store, written):
    c = chat()
    p = erase.plan(c, Scope(conversation=CONV), store)
    assert p.blocked == [f"{OTHER}/3"] and REMINDER in p.identity
    said = erase.text(erase.report(p))
    assert "现在删不了" in said and f"{OTHER}/3" in said and "--turns" in said
    c.log.clear()
    with pytest.raises(erase.Blocked, match=f"{OTHER}/3"):
        erase._write(c, store, p, erase.report(p), erase.Encoder(store, False), "测试", 1)
    assert c.log == [] and written == []
    with pytest.raises(erase.Blocked):
        erase.execute(Pool(c), store, Scope(conversation=CONV), by="测试")
    assert written == [] and untouched(c)


def test_with_turns_the_copies_go_too(store):
    p = erase.plan(chat(), Scope(conversation=CONV, turns=True), store)
    assert p.blocked == [] and ("mac:gateway", "gateway.turn", f"{OTHER}/3") in p.identity and [r["seq"] for r in p.rows] == [1, 2]


def why_turn(**payload):
    return {"source_id": "mac:gateway", "kind": "gateway.turn", "ext_id": f"{OTHER}/4", "payload": {"turn": 4, "why": [2], **payload}}


@pytest.mark.parametrize("payload, hit", [
    ({"found": [{"n": 2, "seq": 1}]}, True), ({"found": [{"n": 1, "seq": 1}]}, False), ({"found": [{"n": 2, "seq": 8}]}, False),
    ({"local_materials": "[2] 决定｜照「每天  七点叫我（工作日）」定的"}, True), ({"local_materials": "[2] 决定｜照「别的一句」定的"}, False)])
def test_a_reason_that_quotes_what_is_erased_is_found(payload, hit):
    c = Conn(("r.payload->>'line' AS line", [{"ext_id": "h1", "line": "每天七点叫我，工作日（2026 年 12 月 1 日说的）"}]),
             ("jsonb_array_length(coalesce(r.payload->'why'", [why_turn(**payload)]))
    found = erase._entangled(c, set(), [row(1, "secretary", "chat.habit", "h1")])
    assert found == ({(OTHER, 4)} if hit else set())
    assert erase._entangled(c, {("mac:gateway", "gateway.turn", f"{OTHER}/4")}, [row(1, "secretary", "chat.habit", "h1")]) == set()


def test_an_audit_that_only_saw_it_is_redacted_not_erased():
    head = {"source_id": "secretary", "kind": "audit.correct", "ext_id": f"{OTHER}/2", "device_id": "dev_secretary", "t_event": T0, "t_captured": T0, "tz_offset_min": 0,
            "payload": {"observed": ["r1"], "raw": "交电费", "outcome": {"x": 1}, "found": ["交电费"], "error": "交电费", "lines": ["明天交电费", "别的"],
                        "made": [{"id": "r2", "what": "交电费那条"}, {"id": "r3", "what": "买菜"}]}}
    c = Conn(("payload->>'text' AS t", [{"t": "交电费"}]), ("r.payload->'observed' ?| %s", [head]))
    (device, new), = erase._redact(c, {REMINDER}, [])
    assert device == "dev_secretary" and "交电费" not in json.dumps(new, ensure_ascii=False)
    assert new["payload"]["lines"] == ["别的"] and [x["id"] for x in new["payload"]["made"]] == ["r2", "r3"] and new["payload"]["made"][1]["what"] == "买菜"
    assert erase._redact(c, {REMINDER, ("secretary", "audit.correct", f"{OTHER}/2")}, []) == []      # 本来就要删的不用擦


def test_a_reminder_asked_for_again_is_not_rebuilt():
    c = Conn(("asked_again", [{"source_id": "secretary", "kind": "audit.asked", "ext_id": f"{OTHER}/2", "p": {"conversation_id": OTHER, "turn": 2, "text": "交电费"}}]))
    assert erase._asked_again(c, {REMINDER}) == [{"conversation_id": OTHER, "turn": 2}]
    assert erase._asked_again(c, {REMINDER, ("secretary", "audit.asked", f"{OTHER}/2")}) == [] == erase._asked_again(c, set())


# ───────────── 以前投影出来的 ─────────────

def test_every_table_that_points_at_a_record_is_cleared():
    """旧表里带 record_seq 的，每一张都有着落：清掉，或者只有编号。"""
    text = "\n".join(re.sub(r"--.*", "", f.read_text(encoding="utf-8")) for f in sorted(SQL.glob("*.sql")))
    tables = {m[1] for m in re.finditer(r"CREATE TABLE (\w+) \((.*?)\n\);", text, re.S) if re.search(r"^\s*record_seq\b", m[2], re.M)}
    assert tables - {*erase.BY_RECORD} == {"record_blobs", "search_docs", "chunks", "tool_mail_evidence", "tool_deliveries"}


def test_projected_copies_are_cleared_in_the_same_transaction():
    shot, memo = row(1, "mac:screen", "screen.frame", "f1", T0 + timedelta(minutes=13)), row(2, "iphone:voice", "voice.memo", "v1")
    p = erase.Plan(hour(), rows=[shot, memo, row(3, "secretary", "chat.fact", "f12")], frames={("mac:screen", "f1"): T0}, segments=[1])
    c = Conn(("DELETE FROM screen_summaries", [{"source_id": "mac:screen", "level": "hour", "t_start": T0, "day": date(2026, 12, 1)}]),
             ("DELETE FROM name_texts", [{"lines": [7, 8]}]), ("DELETE FROM name_lines", [{"scanned_at": T0}, {"scanned_at": None}]),
             ("SELECT hash, line, names", [{"hash": 9, "line": "和王芳吃饭", "names": [{"text": "王芳"}, {"text": "删掉的李雷"}]}]))
    erase._clear_projected(c, p)
    did = {m[1] for q, _ in c.log if (m := re.match(r"(?:DELETE FROM|UPDATE|INSERT INTO) (\w+)", q))}
    assert did == {*erase.BY_RECORD, "search_docs", "chunks", "embed_cache", "name_texts", "name_lines", "memory_exports", "screen_segments",
                   "screen_descriptions", "screen_summaries", "screen_frame_video", "diary_days"}
    buckets = [a for a in c.ran("DELETE FROM search_docs") if len(a) == 4]
    assert buckets == [[["mac:screen"], [T0 + timedelta(minutes=10)], erase.BUCKET_DOCS, timedelta(minutes=10)]]
    assert [["mac:screen"], ["screen.hour"], [T0.isoformat()]] in c.ran("DELETE FROM search_docs")
    assert c.ran("INSERT INTO diary_days") == [(date(2026, 12, 1),)]
    assert c.ran("UPDATE memory_exports") == [("f12", "f12", "chat.fact")]
    (names, _), = c.ran("UPDATE name_lines")
    assert names.obj == [{"text": "王芳"}]


def test_no_job_table_or_projection_cursor_is_used():
    src = Path(erase.__file__).read_text(encoding="utf-8")
    for gone in ("INTO screenpipe_ranges", "INTO erase_lists", "FROM projections", "LOCK TABLE", "cursor_seq", "projection_touches"):
        assert gone not in src


# ───────────── MP4 里换黑 ─────────────

def shot(x, i, **more):
    return {"ext_id": x, "offset_index": i, **more}


def test_a_frame_an_older_version_listed_is_still_blackened():
    versions = [{"gone": False, "payload": {"frames": [shot("a", 0), shot("b", 1)]}}, {"gone": False, "payload": {"frames": [shot("a", 0)]}}, {"gone": True, "payload": {}}]
    listing = erase._listing(versions)
    assert set(listing) == {("a", 0), ("b", 1)}
    assert erase._blackened([shot("a", 0)], listing, {("b", 1)}) == [shot("a", 0), shot("b", 1, erased=True)]


class Fake:
    """假的编码器：要什么给什么。"""

    def __init__(self):
        self.asked = []

    def take(self, wants):
        self.asked += wants
        return [erase.Encoded("/tmp/none", "e" * 64, 3, src, sorted(black), 2) for src, black in wants]


@pytest.mark.parametrize("gone, frames", [(["a"], 2), (["a", "b"], 0)])
def test_an_incoming_segment_with_erased_frames(gone, frames):
    sha = "a" * 64
    rec = {"source": "mac:screen", "kind": "screen.video", "ext_id": "v", "gone": False, "t_event": T0, "t_event_end": T0, "payload": {"frames": [shot("a", 0), shot("b", 1)]},
           "blobs": [{"sha256": sha, "role": "original", "mime": "video/mp4", "name": None}]}
    recs, enc = [rec], Fake()
    c = Conn(("SELECT f.s, f.x FROM unnest", [{"s": "mac:screen", "x": x} for x in gone]))
    keys = erase.black_incoming(c, enc, recs)
    assert c.ran("INSERT INTO erased_blobs") == [(sha,)]
    if not frames:
        assert recs == [] and keys == [] and enc.asked == []
        return
    assert enc.asked == [(blob_key(sha), {0})] and keys == [blob_key("e" * 64)]
    assert recs[0]["blobs"][0]["sha256"] == "e" * 64 and recs[0]["payload"]["frames"] == [shot("a", 0, erased=True), shot("b", 1)]


def test_a_blackened_segment_points_at_its_new_version(store, written):
    head = row(4, "mac:screen", "screen.video", "v", t_event_end=T0, t_captured=T0, tz_offset_min=0, payload={"frames": [shot("a", 0), shot("b", 1)]})
    v = erase.Video(head, [4], "a" * 64, "video/mp4", None, {0}, [shot("a", 0, erased=True), shot("b", 1)], False, False)
    p, enc, c = erase.Plan(Scope(rules=[Rule("A", 1)], now=NOW), frames={("mac:screen", "a"): T0}, videos=[v], image_rows=[1], unlink=[4],
                           files=[{"sha256": "a" * 64, "byte_size": 1}]), Fake(), Conn()
    seq, keys = erase._write(c, store, p, erase.report(p), enc, "测试", 1)
    assert [x["kind"] for _, x in written] == ["screen.video", "ledger.erase"] and seq == 901
    assert written[0][1]["payload"]["frames"][0]["erased"] and written[0][1]["blobs"][0]["sha256"] == "e" * 64
    assert c.ran("UPDATE screen_frame_video") == [(900, "e" * 64, "mac:screen", "v")]
    assert c.ran("DELETE FROM screen_frame_video") == [([], ["mac:screen"], ["a"])]
    assert c.ran("SET image_erased_by") == [(901, [1])] and not c.ran("INSERT INTO erase_scopes")
    assert keys == [blob_key("a" * 64), blob_key("e" * 64)]


def test_a_new_file_is_encoded_outside_the_lock_and_dropped_when_not_committed(monkeypatch, store):
    def encode(store, src, black, made):
        f = Path(store.tmp_dir()) / f"erase-{len(made)}.mp4"
        f.write_bytes(b"x")
        made.append(str(f))
        return erase.Encoded(str(f), "e" * 64, 1, src, sorted(black), 1)
    monkeypatch.setattr(erase, "_encode", encode)
    enc = erase.Encoder(store, outside=True)
    with pytest.raises(erase.NotReady) as e:
        enc.take([("k", {1})])
    enc.ahead([*e.value.wants, ("other", {2})])
    (used,) = enc.take([("k", {1})])
    enc.commit()
    enc.close()
    assert [str(f) for f in Path(store.tmp_dir()).iterdir()] == [used.path]


# ───────────── 提交以后的文件 ─────────────

def test_missing_legacy_root_keeps_the_cleanup_pending(tmp_path):
    folder, entry = tmp_path / "legacy", "2026-12-20-1"
    conn = Conn(("SELECT errand_id FROM errand_folders", [{"errand_id": entry}]), ("FOR UPDATE", [{"found": 1}]))
    gone, errors = erase.drop_errands(conn, folder)
    assert not gone and len(errors) == 1 and not conn.ran("DELETE FROM errand_folders")
    # 恢复原目录后确实删掉副本。已经删完、只差提交时再来一次也能收尾。
    target = folder / entry
    target.mkdir(parents=True)
    (target / "copy").write_bytes(b"synthetic")
    assert erase.drop_errands(conn, folder) == ([str(target)], [])
    assert not target.exists() and conn.ran("DELETE FROM errand_folders") == [(entry,)]
    assert erase.drop_errands(conn, folder) == ([], [])
    assert conn.ran("DELETE FROM errand_folders") == [(entry,), (entry,)]


def test_a_sealed_batch_loses_the_note_and_its_correction(store):
    def line(kind, x, **payload):
        return json.dumps({"source": MANUAL, "kind": kind, "ext_id": x, "t_event_ms": int(T0.timestamp() * 1000), "payload": payload}).encode() + b"\n"
    kept = line("owner.note", "33333333-0000-4000-8000-000000000003", text="留着")
    key = "inbox/2026/12/" + "c" * 64 + ".jsonl"
    store.put_bytes(key, line("owner.note", NOTE, text="删") + kept + line("owner.correction", FIX, text="改", target=NOTE))
    c = Conn(("FOR UPDATE", [{"key": key}]), ("FROM tombstones", [{"source_id": MANUAL, "kind": "owner.correction", "ext_id": FIX}]),
             ("erased_by IS NOT NULL", [{"source_id": MANUAL, "kind": "owner.note", "ext_id": NOTE, "t_event": T0}]))
    erase._strip(c, store, key)
    assert store.get_bytes(key) == kept and c.ran("SET done_at = now()") == [(key,)]


def pending(key, **more):
    return ("FOR UPDATE", [{"key": key, "frames": None, "tmp": None, "dropping_at": None, "after_seq": None, **more}])


def test_an_old_file_waits_for_the_new_one_and_for_nothing_else(store):
    key = blob_key("d" * 64)
    store.put_bytes(key, b"x")
    waiting = Conn(pending(key), ("WHERE from_key = %s", [{"?": 1}]))
    erase._drop(waiting, store, key)
    assert store.has(key) and not waiting.ran("SET done_at")
    left_by_an_old_version = Conn(pending(key, after_seq=10 ** 9))
    erase._drop(left_by_an_old_version, store, key)
    assert not store.has(key) and left_by_an_old_version.ran("SET done_at")


def test_a_file_in_use_again_stays_and_one_never_seen_is_not_called_done(store):
    key = blob_key("d" * 64)
    store.put_bytes(key, b"x")
    erase._drop(Conn(pending(key), ("FROM blobs", [{"?": 1}])), store, key)
    assert store.has(key)
    other = Conn(pending(blob_key("f" * 64)))
    with pytest.raises(erase.NeverSeen):
        erase._drop(other, store, blob_key("f" * 64))
    assert not other.ran("SET done_at")


DAY = date(2026, 12, 1)


def test_a_diary_an_old_projector_queued_is_never_deleted(tmp_path):
    """它也是等着重写的：文件在就留着、报出来；自己没了的才去掉那一天。"""
    folder = tmp_path / "总结"
    days = Conn(("SELECT day FROM diary_days", [{"day": DAY}, {"day": date(2026, 12, 2)}, {"day": date(2026, 12, 3)}]))
    (_, why), = erase.check_diaries(days, folder)
    assert "LOCAL_HELPER_DIARY_DIR" in why and not days.ran("DELETE FROM diary_days")      # 文件夹不在：一天都不算核对过
    folder.mkdir()
    for name in ("2026-12-01.md", ".2026-12-02.md.tmp", "2026-12-09.md"):
        (folder / name).write_text("x")
    (_, why), = erase.check_diaries(days, folder)
    assert "2026-12-01.md、.2026-12-02.md.tmp" in why and "2026-12-09" not in why
    assert days.ran("DELETE FROM diary_days") == [([date(2026, 12, 3)],)]
    assert sorted(f.name for f in folder.iterdir()) == [".2026-12-02.md.tmp", "2026-12-01.md", "2026-12-09.md"]


@pytest.mark.parametrize("summaries", [[], [{"level": "hour", "seq": 1, "day": date(2026, 12, 2), "t_start": T0, "t_end": T0}]])
def test_a_diary_that_may_quote_it_stops_the_erase_before_anything_changes(store, written, tmp_path, summaries):
    """总结已经没有了、日记没来得及重写的，也认得出是哪天的（照记录自己的时区：UTC 12 月 1 日 12 点，东十三区是 2 日）。"""
    memo = row(1, "iphone:voice", "voice.memo", "v", tz_offset_min=780)
    c = Conn(window(1), ledger(memo), ("SELECT level, seq, day", summaries), NOTHING_LEFT)
    for name in ("2026-12-01.md", "2026-12-02.md"):
        (tmp_path / name).write_text("x")
    with pytest.raises(erase.Blocked) as e:
        erase.execute(Pool(c), store, hour(), by="测试", diary=tmp_path)
    assert e.value.files == [str(tmp_path / "2026-12-02.md")] and written == [] and untouched(c)
    (tmp_path / "2026-12-02.md").unlink()
    assert erase.execute(Pool(c), store, hour(), by="测试", diary=tmp_path)["seq"] == 900 and (tmp_path / "2026-12-01.md").exists()


# ───────────── 以前写出去、他也手改的文件 ─────────────

FACT = row(3, "secretary", "chat.fact", "f12")


@pytest.mark.parametrize("name", ["about_me", "habits"])
def test_a_hand_edited_copy_stops_erasing_a_memory(store, written, hand, name):
    """他改过字、去掉了编号的一行认不出来：有字就不删。只留版次那一行才算没有了。"""
    c = Conn(ledger(FACT), NOTHING_LEFT)
    hand[name].write_text("- 妈妈那边改到周三了\n%% 第 42 版 %%\n")
    p = erase.plan(c, Scope(memory="f12"), store, hand=hand)
    said = erase.text(erase.report(p))
    assert p.copies == [str(hand[name])] and "现在删不了" in said and "第 N 版" in said
    c.log.clear()
    with pytest.raises(erase.Blocked, match=f"{name}.md"):
        erase.execute(Pool(c), store, Scope(memory="f12"), by="测试", hand=hand)
    with pytest.raises(erase.Blocked):
        erase._write(c, store, p, erase.report(p), erase.Encoder(store, False), "测试", 1)
    assert written == [] and untouched(c) and "周三" in hand[name].read_text()
    hand[name].write_text("%% 第 42 版 %%\n")
    assert erase.execute(Pool(c), store, Scope(memory="f12"), by="测试", hand=hand)["seq"] == 900


def test_a_copy_that_cannot_be_ruled_out_counts_as_one(store, hand):
    asked = lambda hand, *rows: erase.plan(Conn(ledger(*rows)), Scope(memory="f12"), store, hand=hand).copies      # noqa: E731
    assert asked(hand, FACT) == []
    assert asked(None, FACT) == ["about_me（没给它在哪）", "habits（没给它在哪）"]
    hand["habits"].with_name(".habits.md.tmp").write_text("换到一半")
    hand["about_me"].write_bytes(b"\xff\xfe\x00")
    assert asked(hand) == [str(hand["about_me"]), str(hand["habits"].with_name(".habits.md.tmp"))]      # 库里早就清空了的一条，文件里也可能还有


def test_a_missing_folder_does_not_prove_a_copy_is_gone(store, written, tmp_path):
    """盘没挂上、路径写错了，文件都读不到：不算没有，删不了，报出来。文件夹在、文件不在，才算没有。"""
    vault = tmp_path / "vault"
    hand = {k: vault / f"{k}.md" for k in erase.HAND}
    c = Conn(ledger(FACT), NOTHING_LEFT)
    p = erase.plan(c, Scope(memory="f12"), store, hand=hand)
    assert p.copies == [f"{hand[k]}（没核对：文件夹不在，或者进不去）" for k in ("about_me", "habits")] and "没核对" in erase.text(erase.report(p))
    with pytest.raises(erase.Blocked, match="没核对"):
        erase.execute(Pool(c), store, Scope(memory="f12"), by="测试", hand=hand)
    assert written == [] and untouched(c) and not vault.exists()
    vault.mkdir()
    inside = {k: vault / "docs" / f"{k}.md" for k in erase.HAND}
    (vault / "docs").mkdir()
    vault.chmod(0)          # 在，但是进不去：一样说不上
    try:
        assert erase.plan(c, Scope(memory="f12"), store, hand=inside).copies == [f"{inside[k]}（没核对：文件夹不在，或者进不去）" for k in ("about_me", "habits")]
    finally:
        vault.chmod(0o700)
    assert erase.execute(Pool(c), store, Scope(memory="f12"), by="测试", hand=hand)["seq"] == 900


def test_a_link_to_a_missing_disk_is_not_an_absent_file(store, hand, tmp_path):
    hand["habits"].symlink_to(tmp_path / "vault" / "habits.md")
    asked = lambda: erase.plan(Conn(ledger(FACT)), Scope(memory="f12"), store, hand=hand).copies      # noqa: E731
    assert asked() == [f"{hand['habits']}（没核对：文件夹不在，或者进不去）"]
    (tmp_path / "vault").mkdir()
    assert asked() == []


def test_a_missing_diary_folder_stops_only_what_a_diary_can_quote(store, written, tmp_path):
    """日记、词典也一样。手记从没写进过它们，照删。"""
    folder = tmp_path / "vault" / "总结"
    memo, judged = row(1, "iphone:voice", "voice.memo", "v"), row(2, "secretary", "chat.decision", "d1")
    c = Conn(window(1), ledger(memo), NOTHING_LEFT)
    with pytest.raises(erase.Blocked) as e:
        erase.execute(Pool(c), store, hour(), by="测试", diary=folder)
    assert e.value.files == [f"{folder / '2026-12-01.md'}（没核对：文件夹不在，或者进不去）"] and written == [] and untouched(c)
    named = Conn(window(2), ledger(judged), ("AS name FROM records r", [{"name": "Acme"}]))
    lost = folder.parent / "dictionary.md"
    assert erase.plan(named, hour(), store, hand={"dictionary": lost}).copies == [f"{lost}（没核对：文件夹不在，或者进不去）"]
    note = Conn(window(3), ledger(row(3, MANUAL, "owner.note", NOTE)))
    assert erase.plan(note, hour(), store, diary=folder, hand={"dictionary": lost}).copies == []
    folder.mkdir(parents=True)
    assert erase.execute(Pool(c), store, hour(), by="测试", diary=folder)["seq"] == 900
    assert erase.plan(named, hour(), store, hand={"dictionary": lost}).copies == []


def test_a_checklist_line_waits_for_its_file(store, hand):
    c = Conn(window(1), ledger(row(1, "secretary", "audit.typed", "checklist/1")))
    assert erase.plan(c, hour(), store, hand=hand).copies == []
    hand["checklist"].write_text("- 交电费\n")
    assert erase.plan(c, hour(), store, hand=hand).copies == [str(hand["checklist"])]
    assert erase.plan(Conn(), hour(), store, hand=hand).copies == []        # 没碰到的不管


def test_a_name_that_was_judged_leaves_the_dictionary(store, written, hand):
    copy = "## 公司\n- 别的公司\n- ＡＣＭＥ-示例 | 例子\n%% 第 42 版 %%\n"
    c = Conn(window(1), ledger(row(1, "secretary", "chat.decision", "d1")), ("AS name FROM records r", [{"name": "Acme 示例"}, {"name": "42"}]),
             ("FROM dictionary_copy", [{"text": copy}]), NOTHING_LEFT)
    hand["dictionary"].write_text(copy)
    with pytest.raises(erase.Blocked) as e:
        erase.execute(Pool(c), store, hour(), by="测试", hand=hand)
    assert e.value.files == [f"{hand['dictionary']} 第 3 行"] and "示例" not in str(e.value) and untouched(c)
    clean = "## 公司\n- 别的公司\n%% 第 42 版 %%\n"
    hand["dictionary"].write_text(clean)
    rep = erase.execute(Pool(c), store, hour(), by="测试", hand=hand)
    assert c.ran("UPDATE dictionary_copy") == [(clean,)] and rep["judged"] == 2      # 版次那一行留着：备份要认它
    assert "示例" not in json.dumps([rep, written], ensure_ascii=False)


# ───────────── 封存批次的标记 ─────────────

def test_no_mark_is_left_for_a_quiet_backup(store, written):
    kept, lost = ("inbox/2026/12/" + x * 64 + ".jsonl" for x in "ab")
    marks = []
    for key in (kept, lost):
        store.put_bytes(key, b"{}\n")
        marks.append(Path(store.tmp_dir()) / f"{ingest.PENDING}2026-12-{key.rsplit('/', 1)[1]}")
        marks[-1].touch()
    rep = erase.execute(Pool(Conn(NOTHING_LEFT, ("SELECT object_key FROM batches WHERE batch_sha256", [{"object_key": kept}]))), store, hour(), by="测试")
    assert rep["errors"] == [] and not any(m.exists() for m in marks) and store.has(kept) and not store.has(lost)


def test_marks_go_after_the_files_and_a_failure_is_said(monkeypatch, store, written):
    did = []

    def fail(conn, blobs):
        did.append("标记")
        raise OSError("盘")
    monkeypatch.setattr(erase, "finish_files", lambda conn, blobs, keys=None: did.append("文件") or [])
    monkeypatch.setattr(ingest, "clean_pending", fail)
    rep = erase.execute(Pool(Conn(NOTHING_LEFT)), store, hour(), by="测试")
    assert did == ["文件", "标记"] and rep["seq"] == 900 and [k for k, _ in rep["errors"]] == ["封存批次的标记"]
    assert "没做成：封存批次的标记" in erase.text(rep)


def test_recovery_goes_on_after_one_thing_fails(monkeypatch, store, tmp_path):
    did = []

    def fail(conn):
        raise OSError("盘")
    monkeypatch.setattr(erase, "sweep_unused", fail)
    monkeypatch.setattr(ingest, "clean_pending", lambda conn, blobs: did.append("封存"))
    monkeypatch.setattr(erase, "finish_files", lambda conn, blobs, keys=None: did.append(keys) or [("k", "没成")])
    left = {"batches": 0, "videos": 0, "files": 1, "diary_days": 0, "errand_folders": 0, "screenpipe": 0}
    rep = erase.recover(Pool(Conn(("FILTER", [left]))), store, diary=tmp_path, errands=tmp_path)
    assert did == [None, "封存"] and [k for k, _ in rep["errors"]] == ["去掉没有记录用的文件", "k"] and rep["check"] == {"files": 0, "batches": 0, "first": []}
    said = erase.text(rep)
    assert "文件 1 个没删" in said and "没做成：k：没成" in said


# ───────────── 打出来的话 ─────────────

def test_the_preview_says_what_it_does_not_reach(store):
    note, fix, fact = row(1, MANUAL, "owner.note", NOTE), row(2, MANUAL, "owner.correction", FIX), row(3, "secretary", "chat.fact", "f12")
    p = erase.Plan(hour(), rows=[note, fix, fact], memory={"gone": ["f12"], "kept": []})
    said = erase.text(erase.report(p))
    assert said.startswith("预演（什么都没改") and "手记的更正 1 条" in said and "^f12" in said and "Screenpipe：没动" in said
    for gone in ("投影器", "重写日记", "照常响"):
        assert gone not in said
    assert "Screenpipe" not in erase.text(erase.report(erase.Plan(hour(source=MANUAL))))
