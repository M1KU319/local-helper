"""A completion event must be a trusted ledger change, never a string in a note."""
from datetime import datetime, timedelta, timezone

import pytest
from test_agent_kernel import commit, create, head, plan
from test_agent_replacement import audit
from test_authority import issue, remember
from test_secretary import lh
from test_secretary_memory import ask

from local_helper.contracts import Conflict
from local_helper.secretary import HABIT, PROACTIVE, REMINDER, ledger, memory, period

NOW = datetime(2030, 3, 8, 15, tzinfo=timezone.utc)  # 10:00 New York. DST starts Sunday.
NOTICE = "核对项目归档"
LINE = "项目完成后三天提醒我检查归档"


def seed(h, c, *actions):
    """Finish a signed source turn before expecting its reminders in adaptive planning."""
    h.local.plan = plan(*actions).model_dump()
    conv, _ = ask(h, c, "请分别提醒我" + "、".join(action["text"] for action in actions))
    result = audit(h, conv)
    assert result["result"]["code"] == "ok" and len(result["outcome"]["effects"]) == len(actions)
    h.local.plan = plan().model_dump()
    return [e["id"] for e in result["outcome"]["effects"]]


def start(h, monkeypatch, count=1):
    c, h.now = h.client(), NOW
    monkeypatch.setattr(ledger, "now_ms", lambda: ledger.ms(h.now))
    monkeypatch.setattr(period, "today", lambda: h.now.date())
    ids = seed(h, c, *(create(f"项目 {n}") for n in range(count))) if count else []
    return c, ids


def decision(ids, line=LINE, *, mode="all", delay=3, zone="America/New_York", notice=NOTICE, paused=False, **kwargs):
    spec = dict(task_ids=ids, match=mode, delay_days=delay, zone=zone, paused=paused, notice=notice)
    return remember(line, "habit", watch=spec, **kwargs)


def submit(h, c, *items):
    h.local.plan = dict(actions=list(items), question=None)
    conv, result = ask(h, c, items[0]["line"])
    h.local.plan = {"actions": [], "question": None}
    return audit(h, conv), result["end"]["message"]["text"]


def sent(h, text=NOTICE):
    return h.scalar("SELECT count(*) FROM records WHERE kind=%s AND erased_by IS NULL AND payload->>'text'=%s",
                    PROACTIVE, text)


def test_duplicate_signed_completion_is_one_trusted_event(lh, monkeypatch):
    c, (rid,) = start(lh, monkeypatch)
    c.reminder(rid, status="done")
    c.reminder(rid, status="done")
    assert lh.scalar("SELECT count(*) FROM records WHERE kind=%s AND ext_id=%s AND device_id=%s"
                     " AND payload->>'status'='done'", REMINDER, rid, c.device_id) == 1
    assert not sent(lh)


def test_signed_done_plus_three_local_days_spring_dst(lh, monkeypatch):
    c, (rid,) = start(lh, monkeypatch)
    a, answer = submit(lh, c, decision([rid]))
    assert len(a["outcome"]["effects"]) == 1, (a["result"], answer)
    lh.now += timedelta(minutes=30)
    c.reminder(rid, status="done")
    c.reminder(rid, status="done")
    lh.beat()
    assert not sent(lh)
    # 10:30 Friday -> 10:30 Monday, 71 actual hours.
    lh.beat(NOW + timedelta(hours=71))
    assert not sent(lh)
    lh.beat(NOW + timedelta(hours=71, minutes=30))
    assert sent(lh) == 1
    lh.beat(NOW + timedelta(days=4))
    assert sent(lh) == 1
    assert "登记" in answer and a["outcome"]["effects"][0]["id"] in answer, answer
    for term in (rid, "30", "额度", "时窗", "3", "America/New_York"):
        assert term in answer, answer


def current(h, key):
    with h.env.pool.connection() as conn:
        return memory.head(conn, HABIT, key)


def full(h):
    from test_stage4_retrieval import policy
    policy(h, context_mode="full")


def add(h, c, action):
    result, _ = submit(h, c, action)
    assert len(result["outcome"]["effects"]) == 1, result["result"]
    return result["outcome"]["effects"][0]["id"]


@pytest.mark.parametrize("mode", ["all", "any"])
@pytest.mark.parametrize("cancel", [False, True])
def test_signed_and_or_and_cancellation(lh, monkeypatch, mode, cancel):
    c, ids = start(lh, monkeypatch, 2)
    result, answer = submit(lh, c, decision(ids, mode=mode, delay=0))
    effect, = result["outcome"]["effects"]
    key = effect["id"]
    for term in [key, *ids, "全部" if mode == "all" else "任一", "0 天", "通知一次"]:
        assert term in answer, answer
    lh.now += timedelta(minutes=30)
    c.reminder(ids[1], status="cancelled" if cancel else "done")
    lh.beat()
    assert sent(lh) == int(not cancel and mode == "any")
    lh.now += timedelta(minutes=30)
    c.reminder(ids[0], status="done")
    lh.beat()
    lh.beat(lh.now + timedelta(hours=1))
    assert sent(lh) == int(not cancel or mode == "any")
    if cancel and mode == "all":
        from local_helper.secretary import watches
        with lh.env.pool.connection() as conn:
            status = watches.state(conn, current(lh, key), lh.now, lh.app.s)
        assert not status["runnable"] and status["reason"] == "dependency_cancelled"


@pytest.mark.parametrize("bad", ["duplicate", "zone", "negative", "missing", "empty", "unknown_action"])
def test_no_ambiguous_or_arbitrary_action(lh, monkeypatch, bad):
    c, ids = start(lh, monkeypatch)
    item = decision(ids)
    item["watch"].update({
        "duplicate": dict(task_ids=ids * 2), "zone": dict(zone="No/SuchZone"),
        "negative": dict(delay_days=-1), "missing": dict(task_ids=["absent"]),
        "empty": dict(task_ids=[]), "unknown_action": dict(command="delete", tool="pay"),
    }[bad])
    a, _ = submit(lh, c, item)
    assert not a["outcome"]["effects"] and not sent(lh)
    assert not lh.scalar("SELECT count(*) FROM records WHERE kind=%s", HABIT)


def test_watch_id_is_a_dependency_and_a_real_cycle_is_rejected(lh, monkeypatch):
    c, ids = start(lh, monkeypatch)
    full(lh)
    first = add(lh, c, decision(ids, "甲", delay=0, notice="甲已完成"))
    second = add(lh, c, decision([first], "乙", delay=0, notice="乙已完成"))
    third = add(lh, c, decision([second], "丙", delay=0, notice="丙已完成"))
    initial = current(lh, first)
    for target in (first, third):
        a, _ = submit(lh, c, decision([target], "甲", delay=0, notice="甲已完成", replaces=first, version=initial["seq"]))
        assert a["result"]["code"] == "dependency_cycle" and not a["outcome"]["effects"], a["result"]
        assert current(lh, first)["seq"] == initial["seq"]
    lh.now += timedelta(minutes=30)
    c.reminder(ids[0], status="done")
    for step in range(3):
        lh.beat(lh.now + timedelta(minutes=30))
    assert [sent(lh, x + "已完成") for x in "甲乙丙"] == [1, 1, 1]


def test_cycle_introduced_only_by_combined_changes_is_atomic(lh, monkeypatch):
    c, ids = start(lh, monkeypatch, 2)
    full(lh)
    a, b = [add(lh, c, decision([rid], name)) for name, rid in zip("甲乙", ids)]
    one, two = current(lh, a), current(lh, b)
    result, _ = submit(lh, c, decision([b], "甲", replaces=a, version=one["seq"]),
                       decision([a], "乙", replaces=b, version=two["seq"]))
    assert result["result"]["code"] == "dependency_cycle" and not result["outcome"]["effects"], result["result"]
    assert current(lh, a) == one and current(lh, b) == two


def test_delay_is_reconciled_on_restart_and_expiry(lh, env, tmp_path, monkeypatch):
    from local_helper.secretary import watches
    from test_secretary import Lh
    c, ids = start(lh, monkeypatch)
    key = add(lh, c, decision(ids))
    add(lh, c, decision(ids, "本周有效", notice="已经到期", ends="2030-03-10"))
    lh.now += timedelta(minutes=30)
    c.reminder(ids[0], status="done")
    lh.beat()
    with lh.env.pool.connection() as conn:
        status = watches.state(conn, current(lh, key), lh.now, lh.app.s)
    assert status["triggered"] and not status["notified"]
    assert status["due_ms"] == ledger.ms(lh.now + timedelta(hours=71))
    lh.stop()
    restored = Lh(env, tmp_path)
    try:
        restored.now = lh.now + timedelta(hours=71)
        monkeypatch.setattr(ledger, "now_ms", lambda: ledger.ms(restored.now))
        monkeypatch.setattr(period, "today", lambda: restored.now.date())
        restored.beat()
        restored.beat(restored.now + timedelta(minutes=30))
        assert sent(restored) == 1 and not sent(restored, "已经到期")
    finally:
        restored.stop()


def test_retracted_completion_before_delivery_no_longer_triggers(lh, monkeypatch):
    c, (rid,) = start(lh, monkeypatch)
    add(lh, c, decision([rid]))
    lh.now += timedelta(minutes=30)
    c.reminder(rid, status="done")
    lh.beat()
    c.reminder(rid, due_ms=ledger.ms(lh.now + timedelta(days=10)))
    c.reminder(rid, status="cancelled")
    lh.beat(lh.now + timedelta(days=4))
    assert not sent(lh)


def test_final_graph_allows_two_valid_changes_with_transient_cycle(lh, monkeypatch):
    c, ids = start(lh, monkeypatch)
    full(lh)
    a = add(lh, c, decision(ids, "甲"))
    b = add(lh, c, decision([a], "乙"))
    one, two = current(lh, a), current(lh, b)
    result, _ = submit(lh, c, decision([b], "甲", replaces=a, version=one["seq"]),
                       decision(ids, "乙", replaces=b, version=two["seq"]))
    assert len(result["outcome"]["effects"]) == 2, result["result"]
    assert current(lh, a)["terms"]["watch"]["task_ids"] == [b]
    assert current(lh, b)["terms"]["watch"]["task_ids"] == ids


@pytest.mark.parametrize("first", [False, True])
def test_cancel_source_and_register_same_batch_is_atomic(lh, monkeypatch, first):
    c, (rid,) = start(lh, monkeypatch)
    original = head(lh, rid)
    cancel = dict(tool="cancel", target=rid, version=original["seq"])
    batch = [decision([rid]), cancel]
    lh.local.plan = plan(*(reversed(batch) if first else batch)).model_dump()
    conv, result = ask(lh, c, "取消项目并登记项目完成通知")
    a = audit(lh, conv)
    assert a["result"]["code"] == "dependency_cancelled" and not a["outcome"]["effects"], a["result"]
    assert head(lh, rid)["seq"] == original["seq"]
    assert not lh.scalar("SELECT count(*) FROM records WHERE kind=%s", HABIT)
    assert "取消" in result["end"]["message"]["text"]


@pytest.mark.parametrize("case", ["unread", "undelivered", "hidden_cancelled", "stale", "new_pause"])
def test_dependency_requires_visible_current_target(lh, monkeypatch, case):
    from test_stage4_retrieval import page, small
    c, (rid,) = start(lh, monkeypatch)
    turn = small(lh, c.device_id)
    if case in ("stale", "undelivered"):
        page(lh, turn, ids=[rid], deliver=case == "stale")
    if case == "stale":
        c.reminder(rid, due_ms=ledger.ms(lh.now + timedelta(days=1)))
    if case == "hidden_cancelled":
        c.reminder(rid, status="cancelled")
    error = "stale" if case == "stale" else "invalid_dependency"
    with pytest.raises(Conflict, match=error):
        commit(lh, turn, plan(decision([rid], paused=case == "new_pause")))
    assert not lh.scalar("SELECT count(*) FROM records WHERE kind=%s", HABIT)
    assert not sent(lh)


def test_recheck_after_trigger_before_notify(lh, monkeypatch):
    from local_helper.secretary import watches
    c, (rid,) = start(lh, monkeypatch)
    key = add(lh, c, decision([rid], delay=0))
    lh.now += timedelta(minutes=30)
    c.reminder(rid, status="done")
    original = lh.app.say

    def intervene(*args, **kwargs):
        if kwargs.get("watch"):
            c.reminder(rid, due_ms=ledger.ms(lh.now + timedelta(days=5)))
            c.reminder(rid, status="cancelled")
        return original(*args, **kwargs)

    monkeypatch.setattr(lh.app, "say", intervene)
    with pytest.raises(Conflict):
        watches.poll(lh.app, current(lh, key), lh.now)
    assert not sent(lh)


@pytest.mark.parametrize("by", ["followup", "repeat_end", None])
def test_automatic_closure_is_not_the_users_completion(lh, monkeypatch, by):
    c, (rid,) = start(lh, monkeypatch)
    add(lh, c, decision([rid], delay=0))
    lh.now += timedelta(minutes=30)
    p = dict(head(lh, rid)["payload"], status="done", done_by=by)
    lh.app.write([ledger.record(REMINDER, rid, p, ledger.ms(lh.now))], since=None)
    lh.beat()
    assert not sent(lh)


def test_three_local_days_autumn_dst(lh, monkeypatch):
    c, (rid,) = start(lh, monkeypatch)
    lh.now = datetime(2030, 11, 1, 14, tzinfo=timezone.utc)
    add(lh, c, decision([rid]))
    lh.now += timedelta(minutes=30)
    c.reminder(rid, status="done")
    lh.beat()
    lh.beat(lh.now + timedelta(hours=72, minutes=30))
    assert not sent(lh)
    lh.beat(lh.now + timedelta(minutes=30))
    assert sent(lh) == 1


def test_reordered_ids_do_not_duplicate_a_notification(lh, monkeypatch):
    from test_stage4_retrieval import page, small
    c, ids = start(lh, monkeypatch, 2)
    key = add(lh, c, decision(ids, delay=0))
    first = current(lh, key)
    lh.now += timedelta(minutes=30)
    for rid in ids:
        c.reminder(rid, status="done")
    lh.beat()
    assert sent(lh) == 1
    turn = small(lh, c.device_id)
    page(lh, turn, ids=ids, status="all")
    page(lh, turn, "memory", ids=[key])
    update = decision(ids[::-1], delay=0, replaces=key, version=first["seq"])
    assert commit(lh, turn, plan(update)).code == "ok"
    assert current(lh, key)["terms"]["watch"]["id"] == first["terms"]["watch"]["id"]
    lh.beat(lh.now + timedelta(minutes=30))
    assert sent(lh) == 1


def test_watch_target_cannot_transfer_authority(lh, monkeypatch):
    other = lh.client()
    c, ids = start(lh, monkeypatch)
    full(lh)
    parent = add(lh, c, decision(ids))
    rejected, _ = submit(lh, other, decision([parent], "另一设备的任务"))
    assert rejected["result"]["code"] == "unauthorized_watch" and not rejected["outcome"]["effects"]


@pytest.mark.parametrize("device", ["owner", "event"])
def test_completion_or_owner_revoked_while_waiting(lh, monkeypatch, device):
    from test_secretary import revoke
    signer = lh.client()
    c, (rid,) = start(lh, monkeypatch)
    add(lh, c, decision([rid]))
    lh.now += timedelta(minutes=30)
    signer.reminder(rid, status="done")
    lh.beat()
    revoke(lh.env, (c if device == "owner" else signer).device_id)
    lh.beat(lh.now + timedelta(days=4))
    assert not sent(lh)


def test_watch_parent_is_revocable_during_delay(lh, monkeypatch):
    c, ids = start(lh, monkeypatch)
    full(lh)
    key = add(lh, c, decision(ids, "项目", delay=0, notice="父任务已完成"))
    add(lh, c, decision([key]))
    lh.now += timedelta(minutes=30)
    c.reminder(ids[0], status="done")
    lh.beat()
    lh.beat(lh.now + timedelta(minutes=30))
    assert sent(lh, "父任务已完成") == 1
    issue(lh, c.device_id, dict(tool="forget", target=key, version=current(lh, key)["seq"]))
    lh.beat(lh.now + timedelta(days=4))
    assert not sent(lh)


def test_daily_completions_do_not_restart_a_delay(lh, monkeypatch):
    from local_helper.secretary import watches
    c, _ = start(lh, monkeypatch)
    rid, = seed(lh, c, create("每日交接", at="2030-03-08T23:30", repeat="daily"))

    def complete_day():
        lh.app.fire_due()
        assert head(lh, rid)["payload"]["fired_ms"] == ledger.ms(lh.now)
        c.reminder(rid, status="done")
        assert head(lh, rid)["payload"]["done_ms"] == ledger.ms(lh.now)

    lh.now += timedelta(minutes=30)
    complete_day()  # The previous occurrence is not the task we are about to observe.
    key = add(lh, c, decision([rid], zone="UTC"))
    lh.beat()
    with lh.env.pool.connection() as conn:
        assert not watches.state(conn, current(lh, key), lh.now, lh.app.s)["triggered"]
    for day in range(1, 6):
        lh.now += timedelta(days=1)
        complete_day()
        lh.beat()
        assert sent(lh) == int(day >= 4)
