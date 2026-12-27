"""Signed response interruptions. A committed action survives a lost reply."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from test_agent_kernel import accepted, commit, create, head, plan, uid
from test_authority import remember
from test_secretary import Lh, lh

from local_helper import erase
from local_helper.secretary import AUDIT_ASKED, AUDIT_CORRECT, FACT, PROACTIVE, REMINDER, consent, ledger, told
from local_helper.secretary.client import follow
from local_helper.secretary.turn import Turn

SECRET = "蓝柜保管码 604183"
TEXT = "请完成刚才交代的操作"


def cut(h, c, monkeypatch, *actions, question=None, scope=None):
    # Lose the signed turn's response after real calls, including a separately chosen
    # clarification, but before the gateway has delivered anything to the caller.
    original = Turn.execute
    h.local.plan = plan(*actions, question=question).model_dump()
    conv, mid = uid(), uid()
    lost_after = []

    def lost(*args, **kwargs):
        lost_after.append(original(*args, **kwargs))
        raise ConnectionError("offline fixture")

    with monkeypatch.context() as m:
        m.setattr(Turn, "execute", lost)
        end = follow(c.send(conv, mid, TEXT, scope=scope))["end"]
    assert end["type"] == "error" and len(lost_after) == 1
    if question:
        assert lost_after[0][0].ask["said"] == question
    return conv, mid, end


def shown(c, conv):
    return [m["text"] for i in c.sync()["items"] if i["type"] == "message"
            and (m := i["message"])["reason"] == "made" and m["conversation_id"] == conv]


def audit(h, conv, kind=AUDIT_CORRECT):
    with h.env.pool.connection() as conn:
        return ledger.head(conn, kind, conv + "/1")["payload"]


def check_failure_views(c, conv, expected):
    turn, = [i["turn"] for i in c.sync()["items"] if i["type"] == "turn" and i["turn"]["conversation_id"] == conv
             and i["turn"]["status"] == "failed"]
    assert expected in turn["error"] and "offline fixture" not in turn["error"], turn["error"]
    detail = c.turn(conv, 1)
    for record in (turn, detail["turn"], detail["record"]):
        assert expected in record["error"] and "offline fixture" not in record["error"], record["error"]
        assert SECRET not in record["error"]


def test_ordinary_interruption_control(lh, monkeypatch):
    c = lh.client()
    conv, _, _ = cut(lh, c, monkeypatch, create("核对样本"))
    assert len(audit(lh, conv)["outcome"]["effects"]) == 1
    message, = shown(c, conv)
    assert "提醒" in message and "已经办了" in message


def test_lost_memory_receipt_reaches_signed_client(lh, monkeypatch):
    c = lh.client()
    conv, mid, end = cut(lh, c, monkeypatch, remember(SECRET))
    effect, = audit(lh, conv)["outcome"]["effects"]
    assert effect["created"] and lh.scalar("SELECT count(*) FROM records WHERE kind=%s AND ext_id=%s",
                                            FACT, effect["id"]) == 1
    message, = shown(c, conv)
    replay = follow(c.send(conv, mid, TEXT))["end"]
    for report in (end["detail"], replay["detail"], message):
        assert effect["id"] in report and "记忆" in report and "已执行" in report
        assert SECRET not in report and "offline fixture" not in report
    assert shown(c, conv) == [message]
    assert not lh.cloud.bodies
    check_failure_views(c, conv, "已执行")


def test_unchanged_is_not_unfinished(lh, monkeypatch):
    c = lh.client()
    rid = signed(lh, c, create("核对样本"))
    original = head(lh, rid)
    conv, _, end = cut(lh, c, monkeypatch, dict(tool="rename", target=rid, version=original["seq"], text="核对样本"))
    assert head(lh, rid) == original
    assert audit(lh, conv)["outcome"]["effects"][0]["unchanged"]
    message, = shown(c, conv)
    for text in (end["detail"], message):
        assert rid in text and "无变化" in text and "再说一遍" not in text
    check_failure_views(c, conv, "无变化")


def persisted(h, conv):
    with h.env.pool.connection() as conn:
        return [r["payload"] for r in conn.execute(
            "SELECT payload FROM records WHERE kind=%s AND erased_by IS NULL"
            " AND payload->>'conversation_id'=%s AND payload->>'reason'='made'", (PROACTIVE, conv))]


def signed(h, c, action):
    conv = uid()
    h.local.plan = plan(action).model_dump()
    h.cloud.answers.append(["收到"])
    assert follow(c.send(conv, uid(), TEXT))["end"]["type"] == "done"
    return audit(h, conv)["outcome"]["effects"][0]["id"]


@pytest.mark.parametrize("phase", ["committed", "failed", "reported"])
def test_reconcile_against_ledger_on_two_restarts(lh, env, tmp_path, phase):
    c = lh.client()
    turn = accepted(lh, c.device_id, TEXT)
    run, snap = turn
    snap.sources.add(consent.UNCLEAR)
    actions = plan(remember(SECRET), create("开门取物"))
    original = commit(lh, turn, actions)
    f, r = original.evidence["effects"]
    assert commit(lh, turn, actions).code == "replayed"
    if phase != "committed":
        lh.app._interrupt(run.conversation, 1, run.message_id)
    if phase == "reported":
        lh.app.unanswered(run.conversation, 1)
    lh.stop()
    for _ in range(2):
        restored = Lh(env, tmp_path)
        try:
            planning = []
            restored.local.plan = lambda text: planning.append(text) or plan().model_dump()
            c.url = restored.url
            c.hello()
            message, = shown(c, run.conversation)
            made, = persisted(restored, run.conversation)
            seen = consent.unpack(audit(restored, run.conversation, AUDIT_ASKED)["seen"])
            assert consent.UNCLEAR in seen and seen <= consent.unpack(made["seen"])
            assert made["text"] == message and made["quiet"] is True
            assert SECRET not in message and "建了提醒「开门取物」" in message
            assert "开门取物" not in made["summary"]
            assert c.banner(f"{run.conversation}/1")["body"] == made["summary"]
            for replay in (c.events(run.conversation, 1), c.send(run.conversation, run.message_id, TEXT)):
                end = follow(replay)["end"]
                assert end["type"] == "error" and message in end["detail"], end
                assert "interrupted" not in end["detail"]
            for kind, item in [(FACT, f), (REMINDER, r)]:
                assert item["id"] in message and item["id"] not in made["summary"]
                assert restored.scalar("SELECT count(*) FROM records WHERE kind=%s AND ext_id=%s",
                                       kind, item["id"]) == 1
            assert not restored.cloud.bodies and not planning
        finally:
            restored.stop()


@pytest.mark.parametrize("action", [create(), remember(SECRET)], ids=["remind", "remember"])
def test_two_reconcilers_only_publish_once(lh, monkeypatch, action):
    c = lh.client()
    turn = accepted(lh, c.device_id, TEXT)
    run = turn[0]
    commit(lh, turn, plan(action))
    lh.app._interrupt(run.conversation, 1, run.message_id)
    original = lh.app.say
    both_read = Barrier(2)

    def together(*args, **kwargs):
        if args[1] == "made":
            both_read.wait(timeout=5)
        return original(*args, **kwargs)

    monkeypatch.setattr(lh.app, "say", together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: lh.app.unanswered(run.conversation, 1), range(2)))
    assert len(shown(c, run.conversation)) == 1
    assert not lh.scalar("SELECT count(*) FROM records WHERE kind=%s AND payload->>'problem'='job:made'", PROACTIVE)


def test_erasing_one_memory_removes_only_related_reports(lh, monkeypatch):
    c = lh.client()
    target, _, _ = cut(lh, c, monkeypatch, remember(SECRET), create("校对"))
    other, _, _ = cut(lh, c, monkeypatch, remember("其他事项"))
    f, r = audit(lh, target)["outcome"]["effects"]
    assert f["id"] in shown(c, target)[0]
    retained, = shown(c, other)
    before = head(lh, r["id"])
    erase.execute(lh.env.pool, lh.env.ctx.blobs, erase.Scope(memory=f["id"]), by="模拟",
                  screenpipe=None, memory_files=lh.app.memory_files())
    assert head(lh, r["id"]) == before
    assert not persisted(lh, target) and not shown(c, target)
    assert shown(c, other) == [retained]
    lh.app.unanswered(target, 1)
    assert not persisted(lh, target)
    with lh.env.pool.connection() as conn:
        assert "无法核实" in told.detail(conn, target, 1)
    assert f["id"] not in follow(c.events(target, 1))["end"]["detail"]
    check_failure_views(c, target, "结果未知")


def test_interrupted_unsupported_target_does_not_echo_untrusted_text(lh, monkeypatch):
    c = lh.client()
    conv, _, end = cut(lh, c, monkeypatch, dict(tool="cancel", target=SECRET, version=9))
    assert not audit(lh, conv)["outcome"]["effects"]
    message, = shown(c, conv)
    for report in (end["detail"], message):
        assert "取消" in report and ("未执行" in report or "冲突" in report)
        assert SECRET not in report and "not_found" not in report


def test_no_action_does_not_generate_a_receipt(lh, monkeypatch):
    c = lh.client()
    conv, _, _ = cut(lh, c, monkeypatch)
    assert not shown(c, conv)
    with lh.env.pool.connection() as conn:
        assert told.detail(conn, conv, 1) is None


def test_interruption_after_forget_never_copies_memory_text(lh, monkeypatch):
    from test_stage4_retrieval import policy
    c = lh.client()
    policy(lh, context_mode="full")
    key = signed(lh, c, remember(SECRET))
    with lh.env.pool.connection() as conn:
        original = ledger.head(conn, FACT, key)
    conv, _, end = cut(lh, c, monkeypatch, dict(tool="forget", target=key, version=original["seq"]))
    with lh.env.pool.connection() as conn:
        assert ledger.head(conn, FACT, key)["payload"]["status"] == "removed"
    shown_text, = shown(c, conv)
    assert key in shown_text and "已执行" in shown_text and "移除" in shown_text
    assert SECRET not in shown_text and SECRET not in end["detail"]


def test_pending_question_does_not_report_all_done_or_repeat_it(lh, monkeypatch):
    c = lh.client()
    question = "还要记录 " + SECRET + " 吗"
    conv, _, end = cut(lh, c, monkeypatch, remember(SECRET), question=question)
    assert audit(lh, conv)["outcome"]["question"] == question
    made, = persisted(lh, conv)
    assert "待补充" in made["text"] and "已执行" in made["text"] and made["text"] in end["detail"]
    assert "已经办了" not in made["summary"] and SECRET not in made["text"] + made["summary"]
    replay = follow(c.events(conv, 1))["end"]
    assert replay["type"] == "error" and made["text"] in replay["detail"] and SECRET not in replay["detail"]
    assert len(persisted(lh, conv)) == lh.scalar("SELECT count(*) FROM records WHERE kind=%s", FACT) == 1


def test_mixed_failed_batch_reports_conflict_without_an_extra_write(lh, monkeypatch):
    c = lh.client()
    rid = signed(lh, c, create("标注"))
    before = head(lh, rid)
    target = dict(target=rid, version=before["seq"])
    conv, _, end = cut(lh, c, monkeypatch, dict(tool="rename", text="标签", **target), dict(tool="cancel", **target))
    assert head(lh, rid) == before and not audit(lh, conv)["outcome"]["effects"]
    message, = shown(c, conv)
    assert message in end["detail"] and "改名" in message and "取消" in message and message.count("冲突") == 2
    assert message.count(rid) == 2
    assert "已经办了" not in message and "conflicting_edits" not in message


def test_denied_authority_remains_denied_and_visible_on_retry(lh, monkeypatch):
    c = lh.client()
    scope = {"tools": []}
    conv, mid, end = cut(lh, c, monkeypatch, remember(SECRET), scope=scope)
    message, = shown(c, conv)
    replay = follow(c.send(conv, mid, TEXT, scope=scope))["end"]
    assert "待授权" in message and "已执行" not in message and SECRET not in message
    assert message in end["detail"] and message in replay["detail"]
    assert not lh.scalar("SELECT count(*) FROM records WHERE kind=%s", FACT)


@pytest.mark.parametrize("case", ["missing_source", "mismatched_effect", "legacy_receipt"])
def test_receipt_evidence_is_checked_on_read(lh, monkeypatch, case):
    c = lh.client()
    turn = accepted(lh, c.device_id, TEXT)
    conv = turn[0].conversation
    effect, = commit(lh, turn, plan(remember(SECRET))).evidence["effects"]
    read = ledger.head

    def damaged(conn, kind, key):
        row = read(conn, kind, key)
        if case == "missing_source" and kind == AUDIT_ASKED:
            return None
        if kind == AUDIT_CORRECT:
            result = row["payload"]["outcome"]
            if case == "mismatched_effect":
                result["items"][0]["id"] = "f789"
            if case == "legacy_receipt":
                result.pop("items")
        return row

    monkeypatch.setattr(ledger, "head", damaged)
    with lh.env.pool.connection() as conn:
        report = told.detail(conn, conv, 1)
    assert SECRET not in report and "f789" not in report
    if case == "legacy_receipt":
        assert effect["id"] in report and "已执行" in report
    else:
        assert "已执行" not in report and ("结果未知" in report or "无法核实" in report)


def test_later_private_rename_cannot_rewrite_interruption_detail(lh, monkeypatch):
    from test_stage4_retrieval import policy
    policy(lh, context_mode="full")
    c = lh.client()
    conv, _, _ = cut(lh, c, monkeypatch, create("旧标题"))
    rid = audit(lh, conv)["outcome"]["effects"][0]["id"]
    signed(lh, c, dict(tool="rename", target=rid, version=head(lh, rid)["seq"], text=SECRET))
    assert head(lh, rid)["payload"]["text"] == SECRET
    replay = follow(c.events(conv, 1))["end"]["detail"]
    assert SECRET not in replay and "建了提醒「旧标题」" in replay
    assert SECRET not in shown(c, conv)[0]


def test_failure_page_batches_lookups_without_rewriting_the_ledger(lh, monkeypatch):
    c = lh.client()
    failed = [cut(lh, c, monkeypatch, remember(f"样本 {i}"))[0] for i in range(3)]
    with lh.env.pool.connection() as conn:
        calls = []

        class Count:
            def execute(self, *args):
                calls.append(1)
                return conn.execute(*args)

        rows = [ledger.turn_head(conn, conv, 1) for conv in failed]
        untouched = [ledger.question(conn, conv, 1) for conv in failed]
        assert ledger.safe_failures(Count(), untouched) == untouched and not calls
        view = ledger.safe_failures(Count(), rows)
        assert len(calls) == 1 and len(view) == 3
        assert all("已执行" in r["payload"]["error"] for r in view)
        assert all("已执行" not in r["payload"]["error"] for r in rows)
        assert [ledger.turn_head(conn, conv, 1) for conv in failed] == rows


def test_old_correction_does_not_republish_forgotten_memory(lh, monkeypatch):
    c = lh.client()
    key = signed(lh, c, remember(SECRET))
    turn = accepted(lh, c.device_id, TEXT)
    run, snap = turn
    commit(lh, turn, plan(dict(tool="forget", target=key, version=snap.versions[key])))
    lh.app._interrupt(run.conversation, 1, run.message_id)
    read = ledger.head

    def prior_protocol(conn, kind, name):
        # Old standalone corrections are available without an atomic Agent receipt.
        row = read(conn, kind, name)
        if kind == AUDIT_CORRECT and name == run.conversation + "/1":
            row["payload"].pop("outcome")
            row["payload"]["because"] = "legacy"
        return row

    monkeypatch.setattr(ledger, "head", prior_protocol)
    lh.app.unanswered(run.conversation, 1)
    message, = shown(c, run.conversation)
    assert "撤销" in message and SECRET not in message and key in message
