"""Authorized, synthetic follow-up inputs through the real signed client and ledger."""
from __future__ import annotations

import json

import pytest

from test_agent_kernel import ZONE, head, lh, uid
from test_authority import issue, remember
from test_memo_authority import desk, queue
from test_secretary import INFERRED, MEMO, revoke
from test_stage4_followup_budget import audit, run
from test_stage4_retrieval import policy, small
from local_helper.contracts import Conflict
from local_helper.inference import BadAnswer
from local_helper.secretary import AUDIT_INFERRED, HABIT, REMINDER, consent, ledger, memory
from local_helper.secretary.client import follow


def line(i):
    return f"项目{i:04d}：" + "工作交接时整理档案，并标注每次的编号和时间。" * 7


def habits(h, client, n):
    first = client.remember("habit", line(1))["id"]
    files = h.app.memory_files()
    memory.fill(files, h.app.assistant)
    with memory.locked(files.pool) as conn, memory.writing(conn):
        old = memory.head(conn, HABIT, first)
        assert old["hush"] is False and old["values"] is not None
        if n > 1:
            memory.append(files, conn, [
                memory.new(HABIT, f"h{i}", line(i), old["section"], [], old["origin"], None,
                           dict(by="app", device_id=client.device_id), old["created_ms"] + i, hush=False, terms=old["terms"])
                for i in range(2, n + 1)])
        rows = consent.offer(conn, memory.governing(conn), ledger.max_seq(conn))
        assert len(rows) == n
        return {e["id"]: e["seq"] for e in rows}


def read(**kw):
    return dict(read=dict(resource="memory", **kw), followups=[])


def use(key):
    return dict(followups=[dict(segment=0, habit=key, what="核对档案", when="2041-06-12T15:00")])


def context(prompt):
    return json.loads(prompt.splitlines()[-1])["input"]


def used(row):
    return {s.seq for s in consent.unpack(row["seen"]) if isinstance(s, consent.Used) and s.kind == HABIT}


@pytest.mark.parametrize("mode", ["adaptive", "catalog"])
def test_300_public_habits_can_read_the_last_without_observing_all(lh, request, mode):
    client = lh.client()
    seqs = habits(lh, client, 300)
    turn, _ = small(lh, client.device_id)
    policy(lh, context_mode=mode)
    views = []

    def decide(prompt):
        views.append(context(prompt))
        if len(views) == 1:
            return read(contains="项目0300：")
        return use("h300")

    lh.local.answers[INFERRED] = decide
    try:
        run(lh, turn)
    finally:
        rec = audit(lh, turn)
        if rec:
            sizes = [x["usage"].get("budget", x["result"]["evidence"]).get("size") for x in rec["found"]]
            request.node.user_properties.append(("habit_counts", dict(chars=sizes, calls=len(views),
                                                 observed=len(rec["observed"]), effects=len(rec["effects"]))))
    initial, second = views
    assert initial["catalog"]["memory"] == 300 and not initial["habits"]
    item, = second["page"]["items"]
    assert (item["id"], item["version"], item["line"]) == ("h300", seqs["h300"], line(300))
    assert rec["observed"] == ["h300"]
    first, last = rec["found"]
    assert first["result"]["evidence"]["items"] == [["h300", seqs["h300"]]]
    assert last["result"]["code"] == "validated"
    assert all(e["usage"]["budget"]["size"] < e["usage"]["budget"]["limit"] == 48000 for e in rec["found"])
    created, = rec["effects"]
    assert used(head(lh, created["id"])["payload"]) == {seqs["h300"]}


def test_full_overflow_never_reports_an_undispatched_inventory(lh):
    client = lh.client()
    habits(lh, client, 300)
    turn, _ = small(lh, client.device_id)
    policy(lh, context_mode="full")
    with pytest.raises(Conflict, match="context_limit") as failure:
        run(lh, turn)
    assert lh.app.gist(failure.value) == "本次上下文超出配置的预算"
    rec = audit(lh, turn)
    assert rec["error"] == "context_limit" and rec["found"][-1]["raw"] is None
    assert not lh.local.asked(INFERRED) and not rec["effects"]
    assert not rec["observed"]


def test_signed_memo_stages_read_only_their_own_authorized_habits(desk, monkeypatch, request):
    from local_helper import rendering
    sizes = []
    measure = rendering.measure

    def meter(req, *args, **kw):
        if req.task in ("memo", "infer"):
            sizes.append((req.task, len(req.prompt)))
        return measure(req, *args, **kw)

    monkeypatch.setattr(rendering, "measure", meter)
    client = desk.client()
    seqs = habits(desk, client, 300)
    queue(desk, client)
    answer = desk.local.answers[MEMO]
    first = iter([dict(read=dict(resource="memory", contains="项目0299："), reminders=[]), answer])
    second = iter([read(contains="项目0300："), use("h300")])
    desk.local.answers[MEMO] = lambda _: next(first)
    desk.local.answers[INFERRED] = lambda _: next(second)
    desk.drain()
    request.node.user_properties.append(("memo_chars", sizes))
    assert len(desk.local.asked(MEMO)) == len(desk.local.asked(INFERRED)) == 2
    rec = desk.scalar("SELECT payload FROM records WHERE kind='audit.memo'")
    assert rec["observed"] == ["h299", "h300"] and not rec["error"]
    for field, key in [("found", "h299"), ("inferred", "h300")]:
        first, last = rec[field]
        assert first["result"]["evidence"]["items"] == [[key, seqs[key]]]
        assert first["result"]["evidence"]["delivered"] and last["result"]["code"] == "validated"
    records = desk.scalar("SELECT json_object_agg(payload->>'origin', payload) FROM records WHERE kind=%s", REMINDER)
    assert used(records["heard"]) == {seqs["h299"]}
    assert used(records["inferred"]) == {seqs["h300"]}
    assert not desk.cloud.bodies


def test_real_signed_turn_follows_a_cursor_and_reuses_an_earlier_page(lh):
    c, conv = lh.client(), uid()
    seqs = habits(lh, c, 5)
    policy(lh, context_mode="catalog")
    lh.app.cloud = None
    views = []

    def decide(prompt):
        view = context(prompt)
        views.append(view)
        page = view.get("page")
        if page and not page["next"]:
            return use("h2")
        return read(limit=2, order="created", direction="asc", cursor=page and page["next"])

    lh.local.answers[INFERRED] = decide
    result = follow(c.send(conv, uid(), "核对档案的交接情况", ZONE))
    assert result["end"]["type"] == "done"
    rec = lh.wait(lambda: lh.scalar("SELECT payload FROM records WHERE kind=%s AND ext_id=%s", AUDIT_INFERRED, conv+"/1"))
    assert [x["id"] for x in views[-1]["page"]["items"]] == ["h5"]
    assert rec["observed"] == list(seqs)
    assert [e["result"]["code"] for e in rec["found"]] == ["read", "read", "read", "validated"]
    effect, = rec["effects"]
    assert used(head(lh, effect["id"])["payload"]) == set(seqs.values())


@pytest.mark.parametrize("mode", ["adaptive", "full"])
def test_small_initial_inventory_is_observed_once_across_retry(lh, mode):
    c = lh.client()
    seqs = habits(lh, c, 2)
    turn, _ = small(lh, c.device_id)
    policy(lh, context_mode=mode)
    attempts = iter([use("h99"), use("h1")])
    lh.local.answers[INFERRED] = lambda _: next(attempts)
    run(lh, turn)
    rec = audit(lh, turn)
    assert [x["result"]["code"] for x in rec["found"]] == ["invalid_habit_reference", "validated"]
    assert rec["observed"] == list(seqs)
    assert used(head(lh, rec["effects"][0]["id"])["payload"]) == set(seqs.values())


def test_oversize_page_keeps_only_the_previously_delivered_source(lh, monkeypatch):
    c = lh.client()
    seqs = habits(lh, c, 20)
    turn, _ = small(lh, c.device_id)
    policy(lh, context_mode="catalog")
    renderer = lh.app.assistant.renderer
    profile = renderer.profile.model_copy(update={"context_limits": {"infer": 2600}})
    monkeypatch.setattr(renderer, "profile", profile)
    turns = iter([read(ids=["h1"]), read(limit=20), use("h1")])
    lh.local.answers[INFERRED] = lambda _: next(turns)
    run(lh, turn)
    rec = audit(lh, turn)
    yes, no, failed, done = rec["found"]
    assert yes["result"]["evidence"]["delivered"] and not no["result"]["evidence"]["delivered"]
    assert failed["result"]["code"] == "context_limit" and failed["raw"] is None
    assert done["result"]["code"] == "validated" and rec["observed"] == ["h1"]
    assert used(head(lh, rec["effects"][0]["id"])["payload"]) == {seqs["h1"]}
    assert all(line(2) not in s for s in lh.local.asked(INFERRED))


def test_cannot_cite_an_unseen_or_withheld_habit_or_retrieve_a_fact(lh, monkeypatch):
    c = lh.client()
    habits(lh, c, 1)
    monkeypatch.setattr(lh.app, "private_memory", lambda *a: True)
    key = issue(lh, c.device_id, remember("隐私样本习惯", kind="habit"))[0]["id"]
    fact = c.remember("fact", "与习惯无关的资料")["id"]
    turn, _ = small(lh, c.device_id)
    policy(lh, context_mode="catalog", retries=1)
    attempts = iter([read(ids=[key, fact]), use("h1"), use(key)])
    lh.local.answers[INFERRED] = lambda _: next(attempts)
    with pytest.raises(BadAnswer, match="invalid_habit_reference"):
        run(lh, turn)
    rec = audit(lh, turn)
    initial, after, retry = [context(s) for s in lh.local.asked(INFERRED)]
    assert initial["catalog"]["memory"] == 1 and after["page"]["items"] == []
    assert sorted(after["page"]["missing"]) == sorted([key, fact])
    assert all(not x["habits"] for x in [initial, after, retry])
    assert not rec["observed"] and not rec["effects"]


@pytest.mark.parametrize("point", ["initial", "page"])
def test_stale_before_dispatch_does_not_grant_the_habit(lh, monkeypatch, point):
    c = lh.client()
    habits(lh, c, 1)
    turn, _ = small(lh, c.device_id)
    policy(lh, context_mode="catalog" if point == "page" else "adaptive")
    renderer = lh.app.assistant.renderer
    prepare = renderer.prepare

    def change(task):
        dispatch = prepare(task)
        if task.name == "infer" and (point == "initial" or task.context.get("page")):
            c.rewrite("h1", "已改写的习惯", line(1))
        return dispatch

    monkeypatch.setattr(renderer, "prepare", change)
    lh.local.answers[INFERRED] = read(ids=["h1"])
    run(lh, turn)
    rec = audit(lh, turn)
    assert rec["error"] is None and rec["skipped"] == "stale"
    assert rec["found"][-1]["result"]["code"] == "stale" and rec["found"][-1]["raw"] is None
    assert not rec["observed"] and not rec["effects"]
    assert len(lh.local.asked(INFERRED)) == int(point == "page")


def test_reading_one_habit_does_not_bypass_a_different_ban(lh):
    c = lh.client()
    habits(lh, c, 1)
    issue(lh, c.device_id, remember("禁止后台跟进", kind="ban", deny=["followup"]))
    turn, _ = small(lh, c.device_id)
    policy(lh, context_mode="catalog")
    attempts = iter([read(ids=["h1"]), use("h1")])
    lh.local.answers[INFERRED] = lambda _: next(attempts)
    with pytest.raises(BadAnswer, match="forbidden"):
        run(lh, turn)
    rec = audit(lh, turn)
    assert rec["observed"] == ["h1"] and not rec["effects"]


@pytest.mark.parametrize("stage", [MEMO, INFERRED])
def test_revoked_memo_does_not_read_habits(desk, stage):
    c = desk.client()
    habits(desk, c, 2)
    policy(desk, context_mode="catalog")
    queue(desk, c)
    desk.local.answers[MEMO] = dict(reminders=[])
    empty = "reminders" if stage == MEMO else "followups"
    desk.local.answers[stage] = lambda _: revoke(desk.env, c.device_id) or {"read": {"resource": "memory"}, empty: []}
    desk.drain()
    prompt, = desk.local.asked(stage)
    assert not context(prompt)["habits"] and line(1) not in prompt
    assert not desk.scalar("SELECT count(*) FROM records WHERE kind=%s", REMINDER)
    assert desk.scalar("SELECT count(*) FROM job_steps WHERE result->>'error'='revoked'") == 1


@pytest.mark.parametrize("dispatched", [False, True])
def test_preparation_error_and_agent_error_differ_in_source_evidence(lh, monkeypatch, dispatched):
    c = lh.client()
    habits(lh, c, 1)
    turn, _ = small(lh, c.device_id)
    policy(lh, retries=0)
    renderer = lh.app.assistant.renderer

    def fail(*args):
        raise BadAnswer("synthetic_error")

    monkeypatch.setattr(renderer, "_infer" if dispatched else "prepare", fail)
    with pytest.raises(BadAnswer, match="bad_output"):
        run(lh, turn)
    rec = audit(lh, turn)
    assert rec["observed"] == (["h1"] if dispatched else [])
    assert not rec["effects"]


@pytest.mark.parametrize("response,code", [
    (dict(read=dict(resource="reminders"), reminders=[]), "invalid_schema"),
    (dict(read=dict(resource="memory"), reminders=[dict(origin="asked", segment=0, text="无效写入", schedule=None)]),
     "separate_read_and_write")])
def test_memo_extraction_grants_no_extra_resources_or_mixed_operations(desk, response, code):
    from local_helper.secretary import memos, when
    c = desk.client()
    queue(desk, c)
    policy(desk, context_mode="catalog", retries=0)
    job = memos.next_waiting(desk.app)
    desk.local.answers[MEMO] = response
    with pytest.raises(BadAnswer, match=code):
        memos._asked(desk.app, job, job["segments"], job["t_event"].astimezone(when.zone(ZONE)))
    assert not desk.scalar("SELECT count(*) FROM records WHERE kind=%s", REMINDER)


def changing_habit(h, c, monkeypatch, mode, change, at):
    policy(h, context_mode=mode)
    h.app.cloud = None
    seqs = habits(h, c, 2)
    changed = []
    original = h.app.write

    def revise():
        if changed or change == "none":
            return
        selected = 2 if change == "other" else 1
        changed.append(selected)
        c.rewrite(f"h{selected}", "已改写的习惯" if change == "rewrite" else None, line(selected))

    def answer(prompt):
        view = context(prompt)
        if mode == "catalog" and not view.get("page"):
            return read(ids=["h1"])
        assert line(1) in prompt
        if at == "inference":
            revise()
        # A stale dependency invalidates the whole batch, including its independent sibling.
        return dict(followups=[dict(use(None)["followups"][0], what="一同提交"), *use("h1")["followups"]])

    def write(records, **kw):
        if at == "commit" and any(r["kind"] == REMINDER and r["payload"]["origin"] == "inferred" for r in records):
            revise()
        return original(records, **kw)

    h.local.answers[INFERRED] = answer
    monkeypatch.setattr(h.app, "write", write)
    return seqs, changed


def assert_dependency(h, audit_row, trace, versions, change, changed):
    stale = change in {"remove", "rewrite"}
    assert changed == ([] if change == "none" else [2 if change == "other" else 1])
    assert h.scalar("SELECT count(*) FROM records WHERE kind=%s AND payload->>'origin'='inferred'", REMINDER) == (0 if stale else 2)
    assert audit_row["error"] is None and trace[-1]["result"]["code"] == "validated"
    assert len(trace[-1]["raw"]["followups"]) == 2
    check, = audit_row["dependencies"]
    assert check["versions"] == {"h1": versions["h1"]}
    if stale:
        with h.env.pool.connection() as conn:
            actual = memory.head(conn, HABIT, "h1")
        assert actual["seq"] != versions["h1"]
        # A later privacy fill can append another version of the same edit.
        assert check["skipped"] == "stale" and check["target"] == "h1"
        assert versions["h1"] < check["current"] <= actual["seq"]
        entry = h.scalar("SELECT payload FROM records WHERE seq=%s AND kind=%s AND ext_id='h1'", check["current"], HABIT)
        assert entry["status"] == actual["status"] and entry["line"] == actual["line"]
    else:
        assert "skipped" not in check


@pytest.mark.parametrize("mode,change,at", [
    ("catalog", "remove", "inference"), ("full", "rewrite", "inference"),
    ("adaptive", "remove", "commit"), ("catalog", "rewrite", "commit"),
    ("catalog", "none", "inference"), ("catalog", "other", "inference"), ("full", "other", "commit"),
])
def test_habit_version_at_signed_commit(lh, monkeypatch, mode, change, at):
    c, conv, mid = lh.client(), uid(), uid()
    versions, changed = changing_habit(lh, c, monkeypatch, mode, change, at)

    def send():
        return follow(c.send(conv, mid, "核对档案的交接情况", ZONE))

    assert send()["end"]["type"] == "done"
    rec = lh.wait(lambda: lh.scalar("SELECT payload FROM records WHERE kind=%s AND ext_id=%s", AUDIT_INFERRED, conv+"/1"))
    assert send()["end"]["type"] == "done"
    assert_dependency(lh, rec, rec["found"], versions, change, changed)
    assert lh.scalar("SELECT count(*) FROM records WHERE kind=%s", AUDIT_INFERRED) == 1
    assert len(rec["made"]) == len(rec["effects"]) == len(rec["items"]) == (0 if change in {"remove", "rewrite"} else 2)
    assert rec.get("skipped") == ("stale" if not rec["made"] else None)


@pytest.mark.parametrize("mode,change,at", [
    ("catalog", "remove", "inference"), ("full", "rewrite", "commit"),
    ("adaptive", "none", "inference"), ("catalog", "other", "commit"),
])
def test_habit_version_at_signed_memo_commit(desk, monkeypatch, mode, change, at):
    c = desk.client()
    versions, changed = changing_habit(desk, c, monkeypatch, mode, change, at)
    queue(desk, c)
    desk.drain()
    desk.drain()
    assert desk.scalar("SELECT count(*) FROM records WHERE kind='audit.memo'") == 1
    rec = desk.scalar("SELECT payload FROM records WHERE kind='audit.memo'")
    assert_dependency(desk, rec, rec["inferred"], versions, change, changed)
    assert len(rec["made"]) == (1 if change in {"remove", "rewrite"} else 3)
    assert rec["made"][0]["origin"] == "heard"
    notice = desk.scalar("SELECT payload->>'text' FROM records WHERE payload->>'reason'='memo' AND payload ? 'text' LIMIT 1")
    assert notice and "合成提醒" in notice and ("核对档案" in notice) == (change in {"none", "other"})
