"""Signed client, file import and ledger execution with an isolated fake assistant and sender."""
from datetime import date
import json

import pytest
from test_agent_kernel import create, plan
from test_authority import issue, remember
from test_secretary import Lh, lh
from test_secretary_memory import ask, heads, mem_items, picks_all_facts

from local_helper import erase, sensitive
from local_helper.contracts import Conflict
from local_helper.secretary import AUDIT_CORRECT, FACT, HABIT, REMINDER, consent, ledger, memory, period, rules, standing
from local_helper.secretary.client import ApiError

BAN = "禁止创建提醒"
END = date(2040, 2, 3)
UNTIL = BAN + "（2040 年 2 月 3 日起不是了）"
PRIVATE = "磁杉馆的校样用石青纸"
PUBLIC = "样书装订采用黄色封底"
MASK = {"type": "地点", "value": "磁杉馆"}


def signed(h, c, action):
    # A full, finished source turn matters for the subsequent consent check.
    h.local.plan = plan(action).model_dump()
    conv, _ = ask(h, c, "保存这份合成记录")
    h.local.plan = plan().model_dump()
    with h.env.pool.connection() as conn:
        audit = ledger.head(conn, AUDIT_CORRECT, conv + "/1")["payload"]
    effect, = audit["outcome"]["effects"]
    return effect["id"]


def check_remind(h, device, *, blocked):
    def count():
        return h.scalar("SELECT count(*) FROM records WHERE kind=%s AND erased_by IS NULL", REMINDER)
    before = count()
    if blocked:
        with pytest.raises(Conflict, match="forbidden"):
            issue(h, device, create())
    else:
        effect, = issue(h, device, create())
        assert effect["tool"] == "remind"
    assert count() == before + int(not blocked)


def dates_only(lh, c, path):
    action = remember(BAN, kind="ban", deny=["remind"], ends=END.isoformat() if path == "direct" else None)
    key = issue(lh, c.device_id, action)[0]["id"]
    if path == "app":
        assert c.rewrite(key, UNTIL, BAN)["line"] == UNTIL
    elif path.startswith("file"):
        file = lh.app.memory_files().habits
        content = file.read_text().replace(BAN, UNTIL)
        file.write_text(content.replace(" ^" + key, "") if path == "file-no-id" else content)
        memory.sync(lh.app.memory_files())
    return key


@pytest.mark.parametrize("path", ["direct", "app", "file", "file-no-id"])
def test_same_expiry_same_ledger_effect(lh, monkeypatch, path):
    c = lh.client()
    monkeypatch.setattr(period, "today", lambda: date(2040, 2, 2))
    monkeypatch.setattr(lh.app, "private_memory", lambda *args: True)
    key = dates_only(lh, c, path)
    memory.fill(lh.app.memory_files(), lh.app.assistant)
    memory.sync(lh.app.memory_files())
    live, = [e for e in c.memory() if e["status"] == "active"]
    assert live["line"] == UNTIL
    check_remind(lh, c.device_id, blocked=True)
    entry = heads(lh.env)[key]
    assert live["id"] == key and memory.enforcement(entry) == "enforced"
    assert entry["terms"]["deny"] == ["remind"] and entry["hush"] is True
    assert entry["values"] == [] and entry["origin"]["by"] == "said"
    monkeypatch.setattr(period, "today", lambda: END)
    check_remind(lh, c.device_id, blocked=False)
    assert heads(lh.env)[key]["status"] == "replaced"


def test_app_calendar_sync_restart_and_owner_revocation(lh, env, tmp_path, monkeypatch):
    c = lh.client()
    today = date(2040, 1, 29)
    monkeypatch.setattr(period, "today", lambda: today)
    cursor = c.sync()["cursor"]
    key = signed(lh, c, remember(BAN, kind="ban", deny=["remind"]))
    start = date(2040, 2, 1)
    edited = period.mark(BAN, start, END)
    b = c.rewrite(key, edited, BAN)["ban"]
    assert b == dict(enforcement="enforced", applicability="pending", deny=["remind"], daily=None,
                     hours=None, starts="2040-02-01", ends="2040-02-03", weekdays=None)
    assert mem_items(c, cursor)[-1]["ban"] == b
    check_remind(lh, c.device_id, blocked=False)
    lh.stop()
    again = Lh(env, tmp_path)
    try:
        c.url = again.url
        today = start
        assert c.memory()[0]["ban"] == {**b, "applicability": "active"}
        check_remind(again, c.device_id, blocked=True)
        cursor = c.sync()["cursor"]
        removed = c.rewrite(key, None, edited)
        assert removed["ban"] == {**b, "applicability": "revoked"}
        assert mem_items(c, cursor)[-1]["ban"] == c.memory()[0]["ban"] == removed["ban"]
        check_remind(again, c.device_id, blocked=False)
        today = END
        assert c.memory()[0]["ban"]["applicability"] == "revoked"
    finally:
        again.stop()


@pytest.mark.parametrize("line", ["无关的新说明", BAN + "（2040 年 2 月 31 日起）",
                                  UNTIL + "（2041 年 2 月 3 日起不是了）",
                                  period.mark(BAN, END, END)])
def test_protected_rewrite_needs_explicit_change(lh, line):
    c = lh.client()
    key = dates_only(lh, c, "direct")
    with pytest.raises(ApiError) as refused:
        c.rewrite(key, line, UNTIL)
    assert refused.value.status == 409 and "禁令" in refused.value.body["detail"]
    assert heads(lh.env)[key]["line"] == UNTIL
    check_remind(lh, c.device_id, blocked=True)
    c.rewrite(key, None, UNTIL)
    check_remind(lh, c.device_id, blocked=False)


def test_file_edit_keeps_both_text_and_existing_restriction(lh):
    c = lh.client()
    key = dates_only(lh, c, "direct")
    files = lh.app.memory_files()
    files.habits.write_text(files.habits.read_text().replace(UNTIL, "行李用蓝色标贴"))
    memory.sync(files)
    memory.sync(files)
    memory.fill(files, lh.app.assistant)
    entries = heads(lh.env)
    assert len(entries) == 2 and entries[key]["line"] == UNTIL
    new, = [e for k, e in entries.items() if k != key]
    assert new["line"] == "行李用蓝色标贴" and memory.enforcement(new) is None
    assert all(e["line"] in files.habits.read_text() for e in entries.values())
    check_remind(lh, c.device_id, blocked=True)


def candidate_ids(h):
    with h.env.pool.connection() as conn:
        return {e["id"] for group in memory.for_turn(conn) for e in group}


def send_once(h, c):
    h.local.prepare = picks_all_facts
    before = len(h.cloud.bodies)
    ask(h, c, "校样和样书的材料分别是什么？")
    assert len(h.cloud.bodies) == before + 1
    return json.dumps(h.cloud.bodies[-1], ensure_ascii=False)


@pytest.mark.parametrize("route", ["app", "agent", "twin", "restore", "replace", "version", "file"])
def test_retained_private_line_cannot_be_downgraded(lh, monkeypatch, route):
    c = lh.client()
    monkeypatch.setattr(lh.app, "private_memory", lambda *a: False)
    visible = signed(lh, c, remember(PUBLIC))
    monkeypatch.setattr(lh.app, "private_memory", lambda *a: True)
    old = signed(lh, c, remember(PRIVATE, values=[MASK]))
    first = heads(lh.env)[old]
    assert first["hush"] is True
    monkeypatch.setattr(lh.app, "private_memory", lambda *a: False)
    if route != "twin":
        c.rewrite(old, None, PRIVATE)
    if route == "app":
        key = c.remember("fact", PRIVATE)["id"]
    elif route == "file":
        path = lh.app.memory_files().about_me
        path.write_text(path.read_text() + "\n- " + PRIVATE + "\n")
        memory.sync(lh.app.memory_files())
        key, = [i for i, e in heads(lh.env).items() if e["status"] == "active" and e["line"] == PRIVATE]
    elif route == "restore":
        key = c.rewrite(old, PRIVATE, PRIVATE)["id"]
    elif route == "version":
        key = c.remember("fact", "此前的校样")["id"]
        c.rewrite(key, PRIVATE, "此前的校样")
    else:
        if route == "replace":
            source = signed(lh, c, remember("另一版校样"))
            action = remember(PRIVATE, replaces=source, version=heads(lh.env)[source]["seq"])
        else:
            action = remember(PRIVATE)
        key = signed(lh, c, action)
    assert (key == old) == (route in {"restore", "twin"})
    memory.fill(lh.app.memory_files(), lh.app.assistant)
    restored = heads(lh.env)[key]
    candidates = candidate_ids(lh)
    outgoing = send_once(lh, c)
    assert visible in candidates and PUBLIC in outgoing
    assert PRIVATE not in outgoing and "校样用石青纸" not in outgoing
    assert key not in candidates
    assert restored["hush"] is True and MASK in restored["values"]
    assert consent.told_in(first) <= consent.told_in(restored)
    with lh.env.pool.connection() as conn:
        assert all(v[2] is True for v in consent.written(conn, [key])[FACT, key] if v[1] == PRIVATE)


def test_permanent_erasure_is_a_boundary(lh, env, monkeypatch):
    c = lh.client()
    monkeypatch.setattr(lh.app, "private_memory", lambda *a: True)
    old = signed(lh, c, remember(PRIVATE, values=[MASK]))
    c.rewrite(old, None, PRIVATE)
    erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory=old), by="合成", screenpipe=None,
                  memory_files=lh.app.memory_files())
    monkeypatch.setattr(lh.app, "private_memory", lambda *a: False)
    key = signed(lh, c, remember(PRIVATE))
    entry = heads(env)[key]
    assert old not in heads(env) and key != old
    assert entry["moved_from"] == [] and entry["values"] == [] and entry["hush"] is False
    assert key in candidate_ids(lh) and PRIVATE in send_once(lh, c)


def test_retained_quote_in_outgoing_rewrite_stays_local(lh, monkeypatch):
    c = lh.client()
    monkeypatch.setattr(lh.app, "private_memory", lambda *a: True)
    old = signed(lh, c, remember(PRIVATE, values=[MASK]))
    c.rewrite(old, None, PRIVATE)
    # Deliberately loose local checks and a rewrite that copies the retained line.
    lh.local.prepare = {"materials": [], "question": "整理一下" + PRIVATE, "entities": []}
    before = len(lh.cloud.bodies)
    _, answer = ask(lh, c, "重新排版")
    assert len(lh.cloud.bodies) == before
    assert answer["text"] == "本机答的"


@pytest.mark.parametrize("route", ["app", "agent"])
def test_nonprivate_retained_masks_preserved_in_sender(lh, monkeypatch, route):
    c = lh.client()
    monkeypatch.setattr(lh.app, "private_memory", lambda *a: False)
    old = signed(lh, c, remember(PRIVATE, values=[MASK]))
    c.rewrite(old, None, PRIVATE)
    key = c.remember("fact", PRIVATE)["id"] if route == "app" else signed(lh, c, remember(PRIVATE))
    memory.fill(lh.app.memory_files(), lh.app.assistant)
    outgoing = send_once(lh, c)
    assert key in candidate_ids(lh) and "校样用石青纸" in outgoing and "磁杉馆" not in outgoing
    assert MASK in heads(lh.env)[key]["values"]


@pytest.mark.parametrize("route", ["agent", "app", "restore"])
def test_older_weak_duplicate_and_heard_version(lh, monkeypatch, route):
    c = lh.client()
    files = lh.app.memory_files()
    # An old unreviewed version was judged only after its body changed.
    cause = {"by": "file"}
    with memory.locked(files.pool) as conn, memory.writing(conn):
        t = ledger.now_ms()
        memory.append(files, conn, [memory.new(FACT, "f1", PRIVATE, memory.REST, [MASK], {"by": "written"}, None, cause, t)])
        first = memory.head(conn, FACT, "f1")
        # The new body has a structured review. A legacy flag without provenance is local-only.
        changed = memory.version(first, {"line": PUBLIC, "hush": False, "values": [], "heard": {str(first["seq"]): True}},
                                 {"by": "fill", "prompt": sensitive.HUSH_VERSION}, t+1)
        weak = memory.new(FACT, "f2", PRIVATE, memory.REST, [], {"by": "written"}, None, cause, t+1, hush=False)
        memory.append(files, conn, [changed, weak])
    memory.sync(files)
    assert candidate_ids(lh) == {"f1"}
    with files.pool.connection() as conn:
        assert consent.written(conn, ["f2"])[FACT, "f2"][-1][2] is True
    monkeypatch.setattr(lh.app, "private_memory", lambda *a: False)
    if route == "agent":
        assert signed(lh, c, remember(PRIVATE)) == "f2"
    elif route == "app":
        assert c.remember("fact", PRIVATE)["id"] == "f2"
    else:
        c.rewrite("f2", None, PRIVATE)
        assert c.rewrite("f2", PRIVATE, PRIVATE)["status"] == "active"
    current = heads(lh.env)["f2"]
    assert current["origin"] == {"by": "written"} and current["said_in"] is None
    assert current["hush"] is True and MASK in current["values"]
    outgoing = send_once(lh, c)
    assert PUBLIC in outgoing and "校样用石青纸" not in outgoing


@pytest.mark.parametrize("level", ["enforced", "recorded", "clarify"])
def test_signed_ban_states_cannot_be_forged(lh, level, env, tmp_path):
    c = lh.client()
    if level == "clarify":
        # The legacy type is explicit. It never specified any target tools.
        files = lh.app.memory_files()
        with memory.locked(files.pool) as conn, memory.writing(conn):
            memory.append(files, conn, [memory.new(HABIT, "h1", BAN, None, [], {"by": "written"}, None,
                                                   {"by": "file"}, ledger.now_ms(), hush=False,
                                                   terms={"kind": standing.BAN, "deny": None})])
        key = "h1"
    else:
        key = signed(lh, c, remember(BAN, "ban", enforcement=level, deny=["remind"] if level == "enforced" else None))
    entry, = c.memory()
    assert entry["line"] == BAN and entry["id"] == key
    b = entry["ban"]
    assert b["enforcement"] == level and b["applicability"] == "active"
    assert b["deny"] == (["remind"] if level == "enforced" else [])
    if level != "clarify":
        assert mem_items(c)[-1]["ban"] == b
    check_remind(lh, c.device_id, blocked=level == "enforced")
    for method, path, body in (("POST", "", {"kind": "habit", "line": "普通记录"}),
                               ("PATCH", "/" + key, {"seen": BAN, "line": BAN})):
        with pytest.raises(ApiError) as refused:
            c.call(method, "/v1/memory" + path, {**body, "ban": {"enforcement": "enforced", "deny": ["cancel"]}})
        assert refused.value.status == 400
    assert "ban" not in c.remember("fact", BAN)
    lh.stop()
    again = Lh(env, tmp_path)
    try:
        c.url = again.url
        assert [e["ban"] for e in c.memory() if e["id"] == key] == [b]
        check_remind(again, c.device_id, blocked=level == "enforced")
    finally:
        again.stop()


@pytest.mark.parametrize("limit", [{"kind": "daily", "n": 0}, {"kind": "hours", "start": 22, "end": 6}])
def test_limit_wire_and_execution_agree(lh, monkeypatch, limit):
    c = lh.client()
    monkeypatch.setattr(period, "today", lambda: date(2040, 2, 2))
    key = signed(lh, c, remember(BAN, "ban", rule=limit))
    b = c.rewrite(key, UNTIL, BAN)["ban"]
    memory.fill(lh.app.memory_files(), lh.app.assistant)
    assert b["enforcement"] == "enforced" and not b["deny"]
    with lh.env.pool.connection() as conn:
        habits = memory.habits(conn)
        if limit["kind"] == "daily":
            assert b["daily"] == rules.daily(habits, 5, period.today())[0] == 0
        else:
            hours = b["hours"]
            assert (hours["start"], hours["end"]) == rules.window(habits, (0, 24), period.today())[0] == (22, 6)
    monkeypatch.setattr(period, "today", lambda: END)
    assert c.memory()[0]["ban"] == {**b, "applicability": "expired"}
    with lh.env.pool.connection() as conn:
        assert not memory.habits(conn)
