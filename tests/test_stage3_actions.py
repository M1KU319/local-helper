"""Replay independent decisions through the signed entrance and its real ledger transaction."""
from datetime import timedelta
import json

import pytest
from decision_fixture import apply
from test_agent_kernel import head, plan
from test_authority import issue, remember
from test_secretary import lh, uid
from test_secretary_again import move, put

from local_helper.secretary import AUDIT_CORRECT, CORRECTION, REMINDER, kernel, ledger, when
from local_helper.secretary.client import follow


def rename(h, rid, title="换芯校对"):
    return dict(tool="rename", target=rid, version=head(h, rid)["seq"], text=title)


def ask(h, c, *actions, supplement=False):
    conv, mid = uid(), uid()
    if actions:
        h.local.plan = dict(plan(*actions).model_dump(), supplement=supplement)
    # A generic response cannot supply any of the required itemized evidence.
    h.cloud.answers.append(["收到"])
    event = follow(c.send(conv, mid, "照两项变更处理"))
    assert event["end"]["type"] == "done", event["end"]
    with h.env.pool.connection() as conn:
        audit = ledger.head(conn, AUDIT_CORRECT, conv + "/1")["payload"]
        assert event["text"] == ledger.answered(conn, conv, 1)["payload"]["answer"]
    return event["text"], audit, conv, mid


def counts(h, rid):
    return (h.scalar("SELECT count(*) FROM records WHERE kind=%s AND ext_id=%s", REMINDER, rid),
            h.scalar("SELECT count(*) FROM records WHERE kind=%s AND payload->>'reminder_id'=%s", CORRECTION, rid))


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("scope", ["single", "once", "every"])
def test_signed_compatible_changes_and_independent_undo(lh, env, scope, reverse):
    c = lh.client()
    rid, due = put(lh, env, "校对", 49, None if scope == "single" else "daily")
    other, same = put(lh, env, "校对", 49, None if scope == "single" else "daily")
    untouched = head(lh, other)
    assert same == due and counts(lh, rid) == (1, 0)
    later = due + timedelta(minutes=27)
    changes = [rename(lh, rid), move(lh, rid, later, "daily" if scope == "every" else None)]
    if reverse:
        changes.reverse()
    text, audit, conv, mid = ask(lh, c, *changes)
    assert audit["result"]["code"] == "ok"
    assert audit["found"][0]["raw"] == apply(plan(*changes).model_dump())
    assert counts(lh, rid) == (2, 2)
    assert head(lh, other) == untouched
    updated = head(lh, rid)
    p = updated["payload"]
    assert p["text"] == "换芯校对" and p["due_ms"] == ledger.ms(later)
    if scope != "single":
        expected = (later if scope == "every" else due) + timedelta(days=1)
        assert when.next_time(p["repeat"], p["tz"], later) == expected
    assert "换芯校对" in text and later.strftime("%H:%M") in text
    assert len(audit["outcome"]["lines"]) == 2 and all(line in text for line in audit["outcome"]["lines"])
    effects = audit["outcome"]["effects"]
    assert [(e["id"], e["tool"]) for e in effects] == [(rid, a["tool"]) for a in changes]
    assert len({e["correction"] for e in effects}) == 2
    assert follow(c.send(conv, mid, "照两项变更处理"))["text"] == text
    assert head(lh, rid) == updated and counts(lh, rid) == (2, 2)
    for i, e in enumerate(effects):
        assert c.correction(e["correction"], status="undone")["status"] == "undone"
        p = head(lh, rid)["payload"]
        assert p["text"] == ("换芯校对" if not i and e["tool"] == "move" else "校对")
        assert p["due_ms"] == ledger.ms(later if not i and e["tool"] == "rename" else due)
    assert head(lh, other) == untouched


@pytest.mark.parametrize("case", ["duplicate", "two_names", "cancel", "wrong_version", "denied"])
@pytest.mark.parametrize("reverse", [False, True])
def test_no_partial_effects_and_customer_receipt(lh, env, case, reverse):
    c = lh.client()
    rid, due = put(lh, env, "校对", 49)
    old = head(lh, rid)
    a = rename(lh, rid)
    b = move(lh, rid, due + timedelta(minutes=33))
    if case == "denied":
        issue(lh, c.device_id, remember("合成禁令", "ban", deny=["move"]))
    second = {"duplicate": a, "two_names": rename(lh, rid, "另一名称"),
              "cancel": dict(tool="cancel", target=rid, version=old["seq"]),
              "wrong_version": dict(b, version=old["seq"] + 1), "denied": b}[case]
    actions = [a, second]
    if reverse:
        actions.reverse()
    text, audit, _, _ = ask(lh, c, *actions)
    assert head(lh, rid) == old and counts(lh, rid) == (1, 0)
    code = audit["result"]["code"]
    assert code == {"duplicate": "duplicate_action", "two_names": "conflicting_edits",
                    "cancel": "conflicting_edits", "wrong_version": "invalid_version", "denied": "forbidden"}[case]
    assert audit["found"][0]["raw"] == apply(plan(*actions).model_dump())
    assert not audit["outcome"]["effects"] and not audit["made"]
    assert code not in text and text.count("未执行") == 2 and "改名" in text
    if case == "denied":
        assert "禁令" in text and "改期" in text
    if case == "cancel":
        assert "取消" in text
    if case in ("two_names", "cancel"):
        assert audit["found"][0]["refresh"] == {"target": rid, "version": old["seq"]}


def test_stale_pair_requires_a_fresh_agent_decision(lh, env):
    c = lh.client()
    other = lh.client("macos", "另一台合成设备")
    rid, due = put(lh, env, "原题", 52)
    original = [rename(lh, rid), move(lh, rid, due + timedelta(minutes=8))]
    seen = []

    def decide(prompt):
        request = json.loads("{" + prompt.split("\n{")[-1])
        item, = request["input"]["reminders"]
        seen.append(item)
        if len(seen) == 1:
            other.reminder(rid, skip="next", due_ms=ledger.ms(due))
            assert counts(lh, rid) == (2, 0)  # Manual skip creates no correction.
            return plan(*original).model_dump()
        assert request["attempts"][-1]["result"]["code"] == "stale"
        assert item["due_ms"] == ledger.ms(due + timedelta(days=1))
        # The new request depends on the changed data, not just the new sequence.
        return plan(rename(lh, rid, "跳过后复核"),
                    move(lh, rid, due + timedelta(days=1, minutes=19))).model_dump()

    lh.local.plan = decide
    text, audit, _, _ = ask(lh, c)
    assert [r["result"]["code"] for r in audit["found"]] == ["stale", "ok"]
    assert audit["found"][0]["refresh"]["version"] == seen[1]["version"] > seen[0]["version"]
    p = head(lh, rid)["payload"]
    assert p["text"] == "跳过后复核" and p["due_ms"] == ledger.ms(due + timedelta(days=1, minutes=19))
    assert "跳过后复核" in text and counts(lh, rid) == (3, 2)


def test_unknown_commit_result_is_never_executed_twice(lh, env, monkeypatch):
    c, conv, mid = lh.client(), uid(), uid()
    rid, due = put(lh, env, "校对", 48, None)
    actions = plan(rename(lh, rid), move(lh, rid, due + timedelta(minutes=7)))
    calls, execute = [], kernel.execute

    def lost(*args, **kwargs):
        result = execute(*args, **kwargs)
        calls.append(result.code)
        if len(calls) == 1:
            raise OSError("synthetic interruption after commit")
        return result

    monkeypatch.setattr(kernel, "execute", lost)
    lh.local.plan = actions.model_dump()
    response = follow(c.send(conv, mid, "更新两项"))
    assert response["end"]["type"] == "error"
    assert calls == ["ok"] and counts(lh, rid) == (2, 2)
    applied = head(lh, rid)
    assert applied["payload"]["text"] == "换芯校对"
    for _ in range(2):
        follow(c.send(conv, mid, "更新两项"))
    assert head(lh, rid) == applied and counts(lh, rid) == (2, 2)
    assert calls.count("ok") == 1



def test_change_receipt_is_erased_without_removing_independent_answer(lh, env):
    from test_secretary_erase import eggs, holding, move as reschedule, run, turn
    from local_helper import erase

    c, source = lh.client(), uid()
    rid = eggs(lh, c, source)
    text, _, other, _ = ask(lh, c, rename(lh, rid), reschedule(lh, rid), supplement=True)
    assert "买鸡蛋" in text and "换芯校对" in text
    run(env, lh, erase.Scope(conversation=source))
    assert holding(env, "买鸡蛋") == {}
    kept = turn(env, other, 1)
    assert kept["question"] == "照两项变更处理" and kept["answer"] == "附加答复（仅供参考）\n\n> 收到"
    assert "换芯校对" not in kept["answer"] and kept["local_note"] is None


def test_series_first_date_and_additional_answer_are_delivered(lh, env):
    c = lh.client()
    rid, due = put(lh, env, "校对", 50)
    later = due + timedelta(days=7)
    lh.local.plan = dict(plan(rename(lh, rid), move(lh, rid, later, "daily")).model_dump(), supplement=True)
    lh.cloud.answers.append(["蓝色封面。"])
    event = follow(c.send(uid(), uid(), "把校对改名为换芯校对并把整个系列顺延七天，另告诉我封面颜色"))
    assert event["end"]["type"] == "done"
    text = event["end"]["message"]["text"]
    assert "蓝色封面" in text and "换芯校对" in text
    assert later.strftime("%Y-%m-%d %H:%M") in text
    assert head(lh, rid)["payload"]["due_ms"] == ledger.ms(later)


def test_distinct_item_receipts_survive_partial_source_erasure(lh, env):
    from test_secretary_erase import eggs, holding, move as reschedule, run, turn
    from local_helper import erase

    c, source = lh.client(), uid()
    rid = eggs(lh, c, source)
    independent, _ = put(lh, env, "检验另一本样书", 51)
    text, _, other, _ = ask(lh, c, reschedule(lh, rid), rename(lh, independent), supplement=True)
    assert "买鸡蛋" in text and "检验另一本样书" in text
    run(env, lh, erase.Scope(conversation=source))
    saved = turn(env, other, 1)
    assert holding(env, "买鸡蛋") == {}
    assert "检验另一本样书" in saved["answer"] and "收到" in saved["answer"]
    assert head(lh, independent)["payload"]["text"] == "换芯校对"
