"""Synthetic ledger entries and local HTTP stub only."""
import json

import pytest

from test_agent_kernel import ZONE, head, lh, uid
from test_authority import issue, remember
from test_memo_authority import desk, queue
from test_secretary import INFERRED, revoke
from test_stage4_retrieval import policy, small
from local_helper.contracts import Conflict
from local_helper.inference import BadAnswer
from local_helper.secretary import AUDIT_INFERRED, REMINDER, SERVER, consent, followups, ledger, memos


def seed(lh, n, *, hidden=()):
    now, rows = ledger.now_ms(), []
    for i in range(n):
        rid = uid()
        p = dict(reminder_id=rid, conversation_id=uid(), text=f"合成港口记录 {i:04d}", due_ms=now + 60000 + i,
                 tz=ZONE, status="active", fired_ms=None, turn=1, created_ms=now, origin="inferred", when="",
                 how={}, repeat=None, model="stub", prompt="stub", seen=consent.pack({consent.UNCLEAR} if i in hidden else set()))
        rows.append(ledger.record(REMINDER, rid, p, now))
    with lh.env.pool.connection() as conn:
        ledger.append(conn, lh.env.ctx.blobs, SERVER, rows, 1 << 20)
    return [r["ext_id"] for r in rows]


def run(lh, turn):
    followups.infer(lh.app, turn.conversation, turn.turn, turn.text, turn.tz, turn.t_ms, turn.message_id)


def audit(lh, turn):
    with lh.env.pool.connection() as conn:
        row = ledger.head(conn, AUDIT_INFERRED, f"{turn.conversation}/{turn.turn}")
        return row and row["payload"]


def read(**kw):
    return dict(read=dict(resource="reminders", **kw), followups=[])


def test_large_public_inventory_is_queryable_without_preloading_it(lh, request):
    ids = seed(lh, 640)
    turn, _ = small(lh, lh.client().device_id)
    sent = []

    def decide(prompt):
        data = json.loads(prompt.splitlines()[-1])["input"]
        sent.append(data)
        if "page" not in data:
            return read(contains="0639")
        return dict(followups=[dict(segment=0, what="核对末项回执", when="2041-06-12T15:00")])

    lh.local.answers[INFERRED] = decide
    try:
        run(lh, turn)
    finally:
        record = audit(lh, turn)
        if record:
            metrics = [x["usage"].get("budget", x["result"]["evidence"]) for x in record["found"]]
            request.node.user_properties.append(("infer_chars", [x.get("size") for x in metrics]))
    first, second = sent
    assert first["catalog"]["reminders"] == 640 and first["active"] == []
    assert [r["id"] for r in second["page"]["items"]] == [ids[-1]]
    assert "合成港口记录 0000" not in json.dumps(sent, ensure_ascii=False)
    assert record["observed"] == [ids[-1]]
    assert [event["result"]["code"] for event in record["found"]] == ["read", "validated"]
    assert record["found"][0]["result"]["evidence"]["delivered"]
    for event in record["found"]:
        budget = event["usage"]["budget"]
        assert budget["size"] < budget["limit"] == 48000
        assert budget["input_tokens"] + budget["reserve"] <= budget["token_limit"]
    created, = record["effects"]
    seen = consent.unpack(head(lh, created["id"])["payload"]["seen"])
    assert (turn.conversation, turn.turn) in seen
    assert [x.seq for x in seen if isinstance(x, consent.Used)] == [head(lh, ids[-1])["seq"]]


@pytest.mark.parametrize("mode,initial,shown", [
    ("full", 1, True), ("adaptive", 12000, True), ("adaptive", 1, False), ("catalog", 12000, False)])
def test_initial_listing_uses_mode_and_whole_items(lh, mode, initial, shown):
    ids = seed(lh, 2)
    turn, _ = small(lh, lh.client().device_id)
    policy(lh, context_mode=mode, initial_chars=initial)
    run(lh, turn)
    prompt, = lh.local.asked(INFERRED)
    data = json.loads(prompt.splitlines()[-1])["input"]
    assert [x["id"] for x in data["active"]] == (ids if shown else [])
    assert audit(lh, turn)["observed"] == (ids if shown else [])


def test_cursor_and_explicit_ids_cannot_disclose_private_or_unoffered_versions(lh):
    ids = seed(lh, 4, hidden={1})
    turn, _ = small(lh, lh.client().device_id)
    policy(lh, context_mode="catalog")
    inputs = []

    def decide(prompt):
        view = json.loads(prompt.splitlines()[-1])["input"]
        inputs.append(view)
        options = dict(limit=2, order="due", direction="asc")
        if len(inputs) == 1:
            return read(**options)
        if len(inputs) == 2:
            return read(cursor=view["page"]["next"], **options)
        if len(inputs) == 3:
            return read(ids=[ids[1]])
        return dict(followups=[])

    lh.local.answers[INFERRED] = decide
    run(lh, turn)
    initial, first, last, hidden = inputs
    assert initial["catalog"]["reminders"] == 3
    assert [x["id"] for x in first["page"]["items"]] == [ids[0], ids[2]]
    assert [x["id"] for x in last["page"]["items"]] == [ids[3]]
    assert not last["page"]["next"] and not hidden["page"]["items"]
    assert hidden["page"]["missing"] == [ids[1]]
    assert "合成港口记录 0001" not in json.dumps(inputs, ensure_ascii=False)
    assert audit(lh, turn)["observed"] == [ids[0], ids[2], ids[3]]


def test_rejected_page_does_not_add_undelivered_sources(lh):
    ids = seed(lh, 5)
    turn, _ = small(lh, lh.client().device_id)
    policy(lh, context_mode="catalog", page_chars=400)
    choices = iter([read(limit=5), read(ids=ids[3:4]), dict(followups=[])])
    lh.local.answers[INFERRED] = lambda _: next(choices)
    run(lh, turn)
    rec = audit(lh, turn)
    assert [x["result"]["code"] for x in rec["found"]] == ["page_too_large", "read", "validated"]
    assert rec["observed"] == ids[3:4]
    assert not any("合成港口记录 0000" in p for p in lh.local.asked(INFERRED))


@pytest.mark.parametrize("request_data,code", [
    (dict(resource="history"), "invalid_schema"), (dict(resource="reminders", versions=True), "invalid_schema"),
    (dict(resource="reminders", status="inactive"), "invalid_schema"), (dict(resource="reminders"), "separate_read_and_write")])
def test_inference_never_grants_wider_read_or_mixed_writes(lh, request_data, code):
    seed(lh, 2)
    turn, _ = small(lh, lh.client().device_id)
    policy(lh, context_mode="catalog", retries=0)
    lh.local.answers[INFERRED] = dict(read=request_data, followups=[dict(segment=0, what="不可提交", when="2041-06-12T15:00")])
    with pytest.raises(BadAnswer, match=code):
        run(lh, turn)
    rec = audit(lh, turn)
    assert not rec["observed"] and not rec["effects"]
    assert lh.scalar("SELECT count(*) FROM records WHERE kind=%s", REMINDER) == 2


def test_hidden_ban_applies_after_an_authorized_read(lh, monkeypatch):
    device = lh.client().device_id
    monkeypatch.setattr(lh.app, "private_memory", lambda *a: True)
    issue(lh, device, remember("隐私样本禁止跟进", kind="ban", deny=["followup"]))
    ids = seed(lh, 1)
    turn, _ = small(lh, device)
    policy(lh, context_mode="catalog")
    choices = iter([read(), dict(followups=[dict(segment=0, what="不可提交", when="2041-06-12T15:00")])])
    lh.local.answers[INFERRED] = lambda _: next(choices)
    with pytest.raises(BadAnswer, match="forbidden"):
        run(lh, turn)
    assert not any("隐私样本禁止跟进" in p for p in lh.local.asked(INFERRED))
    rec = audit(lh, turn)
    assert rec["observed"] == ids and not rec["effects"]
    assert lh.scalar("SELECT count(*) FROM records WHERE kind=%s", REMINDER) == 1


def test_revoked_between_render_and_page_delivery(lh, monkeypatch):
    seed(lh, 1)
    device = lh.client().device_id
    turn, _ = small(lh, device)
    policy(lh, context_mode="catalog")
    renderer = lh.app.assistant.renderer
    original = renderer.prepare

    def prepare(task):
        dispatch = original(task)
        if task.context.get("page"):
            revoke(lh.env, device)
        return dispatch

    monkeypatch.setattr(renderer, "prepare", prepare)
    lh.local.answers[INFERRED] = read()
    with pytest.raises(Conflict, match="revoked"):
        run(lh, turn)
    prompt, = lh.local.asked(INFERRED)
    assert "合成港口记录" not in prompt and audit(lh, turn) is None


def test_memo_source_revoked_before_read_stops_the_step(desk):
    device = desk.client()
    seed(desk, 2)
    policy(desk, context_mode="catalog")
    queue(desk, device)
    job = memos.next_waiting(desk.app)
    desk.local.answers[INFERRED] = lambda _: revoke(desk.env, device.device_id) or read()
    desk.drain()
    prompt, = desk.local.asked(INFERRED)
    assert "合成港口记录" not in prompt
    assert memos.next_waiting(desk.app) is None
    assert desk.scalar("SELECT count(*) FROM job_steps WHERE record_seq=%s AND result->>'error'='revoked'", job["record_seq"]) == 1
    assert not desk.scalar("SELECT count(*) FROM records WHERE kind=%s AND payload->>'origin'='inferred' AND payload ? 'memo'", REMINDER)
    assert not desk.scalar("SELECT count(*) FROM records WHERE kind='audit.memo'")


def test_revised_candidate_cannot_replace_an_authorized_version(lh):
    rid, = seed(lh, 1)
    turn, _ = small(lh, lh.client().device_id)
    policy(lh, context_mode="catalog")

    def decide(prompt):
        view = json.loads(prompt.splitlines()[-1])["input"]
        if "page" in view:
            assert not view["page"]["items"] and view["page"]["missing"] == [rid]
            return dict(followups=[])
        changed = dict(head(lh, rid)["payload"], text="未提供的新版本")
        lh.app.write([ledger.record(REMINDER, rid, changed, ledger.now_ms())], since=None)
        return read(ids=[rid])

    lh.local.answers[INFERRED] = decide
    run(lh, turn)
    assert len(lh.local.asked(INFERRED)) == 2
    assert not any("未提供的新版本" in p for p in lh.local.asked(INFERRED))
    assert not audit(lh, turn)["observed"]


def test_changed_version_before_first_delivery_is_not_a_bad_model_answer(lh, monkeypatch):
    # The user can update a row just as the background task prepares its first prompt.
    rid, = seed(lh, 1)
    turn, _ = small(lh, lh.client().device_id)
    policy(lh, context_mode="full")
    renderer = lh.app.assistant.renderer
    original = renderer.prepare

    def prepare(task):
        dispatch = original(task)
        changed = dict(head(lh, rid)["payload"], text="新版本不得替换已读版本")
        lh.app.write([ledger.record(REMINDER, rid, changed, ledger.now_ms())], since=None)
        return dispatch

    monkeypatch.setattr(renderer, "prepare", prepare)
    run(lh, turn)
    result = audit(lh, turn)
    assert result["skipped"] == "stale" and result["error"] is None
    assert not result["observed"] and not result["made"] and not result["effects"]
    assert result["found"][-1]["result"]["code"] == "stale" and result["found"][-1]["raw"] is None
    assert not lh.local.asked(INFERRED)
    run(lh, turn)
    assert audit(lh, turn) == result
