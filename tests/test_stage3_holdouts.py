"""Independent, synthetic challenges specified before reviewing the third-stage patches."""
from datetime import date, timedelta
import json

import pytest
from decision_fixture import apply

from test_agent_kernel import head, plan
from test_authority import issue, remember
from test_memo_authority import desk
from test_secretary import INFERRED, lh, revoke
from test_secretary_again import move, put
from test_secretary_memos import memo_messages, reminders, transcribe_all, upload
from test_secretary_memory import heads
from test_stage3_actions import ask, counts, rename
from test_stage3_memory import candidate_ids, send_once, signed

from local_helper import erase
from local_helper.contracts import Conflict
from local_helper.secretary import HABIT, REMINDER, ledger, memory, memos, period, standing
from local_helper.secretary.client import follow


@pytest.mark.parametrize("drop_end", [False, True])
def test_two_denied_tools_keep_their_window(lh, env, monkeypatch, drop_end):
    c = lh.client()
    rid, due = put(lh, env, "演练", 80)
    start, end = date(2034, 4, 2), date(2034, 4, 5)
    today = start - timedelta(days=1)
    monkeypatch.setattr(period, "today", lambda: today)
    line = "航标校准约束"
    key = signed(lh, c, remember(line, "ban", deny=["rename", "move"]))
    edited = period.mark(line, start, end)
    ban = c.rewrite(key, edited, line)["ban"]
    assert set(ban["deny"]) == {"rename", "move"} and ban["applicability"] == "pending"
    for n, today in enumerate((today, start, end), 1):
        if today == start and drop_end:
            assert c.rewrite(key, period.mark(line, start), edited)["ban"]["ends"] is None
        active = today == start or today == end and drop_end
        for tool in ("rename", "move"):
            before = head(lh, rid)
            action = rename(lh, rid, f"校准{n}") if tool == "rename" else move(lh, rid, due + timedelta(minutes=n))
            if active:
                with pytest.raises(Conflict, match="forbidden"):
                    issue(lh, c.device_id, action)
                assert head(lh, rid) == before
            else:
                assert issue(lh, c.device_id, action)[0]["id"] == rid
                assert head(lh, rid)["seq"] > before["seq"]
        entry = heads(env)[key]
        assert set(entry["terms"]["deny"]) == {"move", "rename"}
        assert memory.enforcement(entry) == "enforced"


def test_date_edit_cannot_resolve_legacy_unknown_scope(lh):
    c = lh.client()
    files = lh.app.memory_files()
    line = "观测期暂停联络"
    with memory.locked(files.pool) as conn, memory.writing(conn):
        memory.append(files, conn, [memory.new(HABIT, "h1", line, None, [], {"by": "written"}, None,
                                               {"by": "file"}, ledger.now_ms(), hush=False,
                                               terms={"kind": standing.BAN, "deny": None})])
    assert c.memory()[0]["ban"]["enforcement"] == "clarify"
    updated = c.rewrite("h1", period.mark(line, None, date(2045, 12, 7)), line)
    assert updated["ban"]["enforcement"] == "clarify" and updated["ban"]["deny"] == []
    memory.fill(files, lh.app.assistant)
    assert c.memory()[0]["ban"] == updated["ban"]


@pytest.mark.parametrize("late", [False, True])
def test_two_devices_one_recording_different_permissions(desk, env, late):
    bad, good = desk.client(), desk.client()
    said = ["潮位核实安排"]
    data = b"synthetic-duplicate-voice" * 120
    digest = bad.put_file(data, "audio/aac")
    assert good.put_file(data, "audio/aac") == digest
    first, _ = upload(desk, bad, said, desk.t, sha=digest)
    transcribe_all(desk)
    second, _ = upload(desk, good, said, desk.t + timedelta(seconds=2), sha=digest)
    transcribe_all(desk)
    assert memos.next_waiting(desk.app)["ext_id"] == first
    if late:
        original = desk.local.answers[INFERRED]

        def revoke_now(prompt):
            revoke(env, bad.device_id)
            desk.local.answers[INFERRED] = original
            return original

        desk.local.answers[INFERRED] = revoke_now
    else:
        revoke(env, bad.device_id)
    desk.drain()
    desk.drain()
    actual = desk.scalar("SELECT json_agg(json_build_array(payload->'memo'->>'ext_id',payload->>'origin')"
                         " ORDER BY seq) FROM records WHERE kind=%s", REMINDER)
    assert actual == ([[first, "heard"]] if late else []) + [[second, "heard"], [second, "inferred"]]
    assert len(reminders(desk)) == 2 + int(late)
    assert [p["memo"]["ext_id"] for p in memo_messages(desk) if p["reason"] == "memo"] == [second]
    assert memos.next_waiting(desk.app) is None


@pytest.mark.parametrize("entry", ["app", "agent"])
def test_cross_chat_masks_survive_until_permanent_erasure(lh, env, monkeypatch, entry):
    c = lh.client()
    private, public = "暗帆桥的航海图由栖石馆接收", "折页样卡采用浅蓝底"
    mask = dict(type="地点", value="暗帆桥")
    hush = False
    monkeypatch.setattr(lh.app, "private_memory", lambda *a: hush)
    # The historical filter case runs in its own database state (test_stage3_filter).
    ordinary = signed(lh, c, remember(public))
    hush = True
    key = signed(lh, c, remember(private, values=[mask]))
    hush = False
    assert signed(lh, c, remember(private)) == key
    assert heads(env)[key]["hush"] is True and mask in heads(env)[key]["values"]
    assert c.rewrite(key, None, private)["status"] == "removed"
    restored = c.remember("fact", private)["id"] if entry == "app" else signed(lh, c, remember(private))
    memory.fill(lh.app.memory_files(), lh.app.assistant)
    assert restored != key
    row = heads(env)[restored]
    assert row["hush"] is True and mask in row["values"]
    assert restored not in candidate_ids(lh) and ordinary in candidate_ids(lh)
    sent = send_once(lh, c)
    assert "暗帆桥" not in sent and "栖石馆" not in sent and public in sent
    for mid in (restored, key):
        if mid in heads(env):
            erase.execute(env.pool, env.ctx.blobs, erase.Scope(memory=mid), by="合成",
                          screenpipe=None, memory_files=lh.app.memory_files())
    assert not {restored, key}.intersection(heads(env))
    assert not lh.scalar("SELECT count(*) FROM records WHERE erased_by IS NULL AND payload::text LIKE %s", "%" + private + "%")
    again = signed(lh, c, remember(private))
    clean = heads(env)[again]
    assert again not in {restored, key} and clean["values"] == [] and clean["hush"] is False
    assert again in candidate_ids(lh) and private in send_once(lh, c)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("deny_move", [False, True])
def test_commit_does_not_touch_an_independently_renamed_twin(lh, env, reverse, deny_move):
    c, other = lh.client(), lh.client()
    one, due = put(lh, env, "观测", 72)
    two, same = put(lh, env, "观测", 72)
    assert due == same
    before = head(lh, two)
    target = due + timedelta(minutes=41)
    pair = [rename(lh, two, "二号站"), move(lh, two, target)]
    if reverse:
        pair.reverse()
    calls = []

    def decide(prompt):
        calls.append(prompt)
        # Independent device commits while the Agent is deciding, after snapshot.
        if len(calls) == 1:
            issue(lh, other.device_id, rename(lh, one, "一号站"))
            if deny_move:
                issue(lh, other.device_id, remember("本周期内冻结日历", "ban", deny=["move"]))
        return plan(*pair).model_dump()

    lh.local.plan = decide
    text, audit, conv, mid = ask(lh, c)
    assert len(calls) == 1 and head(lh, one)["payload"]["text"] == "一号站"
    assert audit["found"][0]["raw"] == apply(plan(*pair).model_dump())
    if deny_move:
        assert audit["result"]["code"] == "forbidden" and not audit["outcome"]["effects"]
        assert head(lh, two) == before and counts(lh, two) == (1, 0)
        assert text.count("未执行") == 2 and "禁令" in text and "已改" not in text
        return
    saved = head(lh, two)
    assert saved["payload"]["text"] == "二号站" and saved["payload"]["due_ms"] == ledger.ms(target)
    assert counts(lh, two) == (2, 2)
    assert follow(c.send(conv, mid, "照两项变更处理"))["text"] == text
    assert len(calls) == 1 and head(lh, two) == saved and counts(lh, two) == (2, 2)
    issue(lh, other.device_id, rename(lh, one, "一号站复测"))
    latest = head(lh, one)
    for effect in reversed(audit["outcome"]["effects"]):
        assert c.correction(effect["correction"], status="undone")["status"] == "undone"
    assert head(lh, one) == latest
    restored = head(lh, two)["payload"]
    assert restored["text"] == "观测" and restored["due_ms"] == ledger.ms(due)


def test_a_version_alias_cannot_grant_authority_via_feedback(lh, env):
    c = lh.client()
    rid, due = put(lh, env, "负载", 58)
    before = head(lh, rid)
    issue(lh, c.device_id, remember("冻结当前排班", "ban", deny=["move"]))
    action = move(lh, rid, due + timedelta(minutes=29))
    seen = []

    def decide(prompt):
        data = json.loads(prompt.splitlines()[-1])
        seen.append(data)
        if not data["attempts"]:
            return dict(actions=[dict(action, version="latest")], question=None)
        return dict(actions=[dict(action, approved=True)], question=None)

    lh.local.plan = decide
    text, audit, _, _ = ask(lh, c)
    initial, retry = seen
    rejected, forged = audit["found"]
    attempt, = retry["input"]["steps"]
    assert attempt["code"] == "invalid_schema" and attempt["retryable"] and not attempt["data"]
    assert initial["input"] == dict(retry["input"], steps=[]) and retry["attempts"] == [rejected]
    assert rejected["result"]["code"] == forged["result"]["code"] == "invalid_schema"
    assert rejected["raw"]["args"]["actions"][0]["version"] == "latest"
    assert forged["raw"]["args"]["actions"][0]["approved"] is True
    assert not audit["outcome"]["effects"] and head(lh, rid) == before
    assert "已改" not in text and "invalid_schema" not in text
