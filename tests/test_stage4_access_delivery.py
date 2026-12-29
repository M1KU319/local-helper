"""Change authority after rendering a real signed page and before simulated local inference."""
import json
import threading

import httpx
import pytest

from local_helper import erase, runtime
from local_helper.secretary import AUDIT_INFERRED, FACT, HABIT, MESSAGE, REMINDER, ledger, wire
from local_helper.secretary.client import OuterError, follow
from decision_fixture import call, packet, terminal
from test_agent_kernel import ZONE, create, lh, plan, uid
from test_authority import remember
from test_secretary import revoke
from test_stage4_sources import audit, send


SECRET = "仅限本机的合成手稿 365157"
MODES = ["reminders", "memory", "history", "retry", "reread"]


def private_source(lh, c, resource, monkeypatch):
    conv, mid = uid(), uid()
    if resource == "memory":
        monkeypatch.setattr(lh.app, "private_memory", lambda *a: True)
        operations, kind = [remember(SECRET)], FACT
    elif resource == "reminders":
        operations, kind = [create(SECRET)], REMINDER
    else:
        operations, kind = [], MESSAGE
    lh.local.plan = plan(*operations).model_dump()
    text = "本机收存" if operations else SECRET
    send(c, conv, mid, text, dict(tools=[op["tool"] for op in operations], local_only=True))
    # The first response can finish before its local follow-up request. Finish
    # that request before measuring every HTTP dispatch of the next turn.
    lh.wait(lambda: audit(lh, conv, kind=AUDIT_INFERRED))
    key = audit(lh, conv)["outcome"]["effects"][0]["id"] if operations else mid
    with lh.env.pool.connection() as conn:
        assert ledger.turn_head(conn, conv, 1)["payload"]["stay"]
        row = ledger.head(conn, kind, key)
        assert SECRET in json.dumps(row["payload"], ensure_ascii=False)
        if kind == FACT:
            assert row["payload"]["hush"]
    return conv, kind, key, row["seq"]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("access", ["allow", "revoke", "erase"])
def test_signed_page_authority_at_dispatch(lh, monkeypatch, mode, access, request):
    c = lh.client()
    resource = "reminders" if mode in ("retry", "reread") else mode
    origin, kind, key, version = private_source(lh, c, resource, monkeypatch)
    conv, n = (origin, 2) if resource == "history" else (uid(), 1)
    original = lh.app.assistant
    profile = original.policy.model_copy(update=dict(
        context_mode="catalog", history=0, auto_followup=False, retries=1))
    agent = lh.app._assistant = runtime.configured(original.agent.model, original.name, profile, health=original.health, url=original.url)
    render, transport = agent.renderer.prepare, httpx.Client.send
    cut, rendered, sent = [], [], []
    prior = int(mode in ("retry", "reread"))
    query = call("catalog.read", dict(resource=resource, ids=[key]))

    def prepare(task):
        # Keep real rendering, metering, schema and dispatch. Only schedule the intervening change.
        dispatch = render(task)
        if task.name != "decide":
            return dispatch
        if page := task.context.get("page"):
            row, = page["items"]
            assert row["id"] == key and row["version"] == version
            assert SECRET in json.dumps(row, ensure_ascii=False)
            rendered.append("page")
        elif task.feedback:
            assert mode == "retry" and task.feedback[-1]["result"]["code"] == "invalid_schema"
            assert task.feedback[-1]["raw"]["echo"] == SECRET
            rendered.append("feedback")
        if len(rendered) == prior + 1 and not cut:
            if access == "revoke":
                revoke(lh.env, c.device_id)
            elif access == "erase":
                scope = erase.Scope(memory=key) if kind == FACT else erase.Scope(conversation=origin, turns=True)
                deleted = erase.execute(lh.env.pool, lh.env.ctx.blobs, scope, by="合成回归", screenpipe=None,
                                       memory_files=lh.app.memory_files())
                assert deleted["seq"] and not deleted["errors"]
            cut.append(len(sent))
        return dispatch

    def transfer(self, request, *args, **kwargs):
        if request.url.path.endswith("/chat/completions"):
            body = json.loads(request.content)
            if body["max_tokens"] != 1:
                prompt = body["messages"][-1]["content"][-1]["text"]
                sent.append((SECRET in prompt, "action" in body["response_format"]["json_schema"]["schema"]["properties"]))
        return transport(self, request, *args, **kwargs)

    def choose(prompt):
        data = json.loads(prompt.splitlines()[-1])
        if not data["input"].get("page") and not data["attempts"]:
            return query
        if prior and not cut:
            return query if mode == "reread" else {**terminal(), "echo": SECRET}
        return terminal(answer_ids=[])

    lh.local.decision = choose
    monkeypatch.setattr(agent.renderer, "prepare", prepare)
    monkeypatch.setattr(httpx.Client, "send", transfer)
    with lh.env.pool.connection() as conn:
        top = ledger.max_seq(conn)
    stream = c.send(conv, uid(), "只在本机查看指定编号。", ZONE, scope=dict(tools=[], local_only=True))
    if access == "revoke":
        with pytest.raises(wire.Incomplete):
            follow(stream)
        with pytest.raises(OuterError) as denied:
            c.hello()
        assert denied.value.status == 401
    else:
        end = follow(stream)["end"]
    lh.wait(lambda: not any(t.name == f"turn {conv}/{n}" for t in threading.enumerate()))
    assert not lh.cloud.bodies and len(cut) == 1
    assert rendered == ["page"] + (["feedback" if mode == "retry" else "page"] if prior else [])
    before, after = sent[:cut[0]], sent[cut[0]:]
    request.node.user_properties.append(("dispatch", json.dumps(dict(
        prior=sum(p for p, _ in before), subsequent=sum(p for p, _ in after), calls_after=len(after)))))
    with lh.env.pool.connection() as conn:
        row, turn = ledger.head(conn, kind, key), ledger.turn_head(conn, conv, n)
        assert (row is None) == (access == "erase")
        if row:
            assert row["seq"] == version
        assert not conn.execute("SELECT 1 FROM records WHERE seq>%s AND kind=ANY(%s) AND erased_by IS NULL"
                                " AND payload->>'status'='active'", (top, [REMINDER, FACT, HABIT])).fetchone()
        if access != "allow":
            assert not conn.execute("SELECT 1 FROM records WHERE seq>%s AND erased_by IS NULL"
                                    " AND (payload->>'conversation_id'=%s OR ext_id=%s) AND payload::text LIKE %s",
                                    (top, conv, f"{conv}/{n}", "%"+SECRET+"%")).fetchone()
    record = audit(lh, conv, n)
    if access == "allow":
        assert turn["payload"]["status"] == "done" and turn["payload"]["answered_by"] == "local"
        assert record["observed"] == [key] and not record["outcome"]["effects"]
        reads = [e["result"]["evidence"] for e in record["found"] if e["result"]["code"] == "read"]
        assert len(reads) == 1 + int(mode == "reread")
        assert all(e["delivered"] and e["items"] == [[key, version]] for e in reads)
    else:
        assert not record and (not turn if kind == MESSAGE and access == "erase" else turn["payload"]["status"] == "failed")
        assert SECRET not in json.dumps(turn and turn["payload"], ensure_ascii=False)
    if access != "revoke":
        assert end["type"] == ("done" if access == "allow" else "error"), end
        if access == "erase":
            assert end["error"] in ("erased", "material_erased")
            assert SECRET not in json.dumps(end, ensure_ascii=False)
    assert sum(p for p, _ in before) == prior
    if access == "allow":
        assert [(private, action) for private, action in after if action] == [(True, True)]
    else:
        assert not after


@pytest.mark.parametrize("stage", ["answer", "search", "search-retry"])
@pytest.mark.parametrize("access", ["allow", "revoke", "erase"])
def test_signed_gateway_authority_at_dispatch(lh, monkeypatch, stage, access, request):
    """A signed read-only route must recheck access after rendering, including a local stream."""
    from test_secretary import LOCAL_ANSWER

    c = lh.client()
    original = lh.app.assistant
    retry = stage == "search-retry"
    conv, _, source, version = private_source(lh, c, "history", monkeypatch)
    policy = original.policy.model_copy(update=dict(
        history=1, auto_followup=False, retries=1, expand_queries=False))
    agent = lh.app._assistant = runtime.configured(original.agent.model, original.name, policy, health=original.health, url=original.url)
    render, transport = agent.renderer.prepare, httpx.Client.send
    rendered, sent, cut = [], [], []
    answer = "已核对合成手稿标记"
    lh.local.answers[LOCAL_ANSWER] = dict(points=[], open=[], answer=answer)

    def decide(prompt):
        view = packet(prompt)
        if stage == "answer" or any(s["name"] == "personal.search" and s["code"] == "ok" for s in view["input"]["steps"]):
            return terminal()
        keywords = [""] if retry and not view["attempts"] else ["蕨类样本"]
        return call("personal.search", {"keywords": keywords, "from": None, "to": None})

    lh.local.decision = decide

    def prepare(task):
        dispatch = render(task)
        if stage == "answer":
            if task.name != "answer":
                return dispatch
            assert task.stream and SECRET in task.context["history"] and SECRET not in task.context["question"]
            rendered.append("answer")
        else:
            if task.name != "decide" or any(
                    step["name"] == "personal.search" and step["code"] == "ok" for step in task.context["steps"]):
                return dispatch
            assert not task.stream and SECRET in json.dumps(task.context["history"], ensure_ascii=False)
            assert SECRET not in task.context["user"]
            rendered.append("search")
            if retry and len(rendered) == 1:
                return dispatch
            if retry:
                assert task.feedback[-1]["result"]["code"] == "empty_keyword"
        if access == "revoke":
            revoke(lh.env, c.device_id)
        elif access == "erase":
            cleared = erase.execute(lh.env.pool, lh.env.ctx.blobs, erase.Scope(conversation=conv, turns=True),
                                    by="合成回归", screenpipe=None, memory_files=lh.app.memory_files())
            assert cleared["seq"] and not cleared["errors"]
        cut.append(len(sent))
        return dispatch

    def transfer(self, request, *args, **kwargs):
        if request.url.path.endswith("/chat/completions"):
            body = json.loads(request.content)
            if body["max_tokens"] != 1:
                schema = body["response_format"]["json_schema"]["schema"]["properties"]
                prompt = body["messages"][-1]["content"][-1]["text"]
                name = "decide" if "action" in schema else "answer" if "answer" in schema else "other"
                if name == "answer":
                    assert body["stream"] is True
                sent.append((name, SECRET in prompt))
        return transport(self, request, *args, **kwargs)

    monkeypatch.setattr(agent.renderer, "prepare", prepare)
    monkeypatch.setattr(httpx.Client, "send", transfer)
    with lh.env.pool.connection() as conn:
        top = ledger.max_seq(conn)
    stream = c.send(conv, uid(), "只在本机核对上条的标记", ZONE, scope=dict(tools=[], local_only=True))
    if access == "revoke":
        with pytest.raises(wire.Incomplete):
            follow(stream)
        with pytest.raises(OuterError) as denied:
            c.hello()
        assert denied.value.status == 401
    else:
        response = follow(stream)
    lh.wait(lambda: not any(t.name == f"turn {conv}/2" for t in threading.enumerate()))
    assert rendered == [stage.partition("-")[0]] * (1 + retry) and len(cut) == 1
    before, after = sent[:cut[0]], sent[cut[0]:]
    assert not lh.cloud.bodies
    current = audit(lh, conv, 2)
    # Each terminal answer now creates an empty local receipt. Revocation
    # before choosing an answer cannot create even that empty receipt.
    if access == "allow" or (access == "revoke" and stage == "answer"):
        assert current and not current["outcome"]["effects"] and not current["made"]
    else:
        assert not current
    # A streaming answer is explicitly selected by the previous decide request.
    assert [name for name, private in before if private] == ["decide"] * (retry or stage == "answer")
    with lh.env.pool.connection() as conn:
        row, turn = ledger.head(conn, MESSAGE, source), ledger.turn_head(conn, conv, 2)
        assert not conn.execute("SELECT 1 FROM records WHERE seq>%s AND kind=ANY(%s) AND erased_by IS NULL",
                                (top, [REMINDER, FACT, HABIT])).fetchone()
    payload = turn["payload"] if turn else {}
    request.node.user_properties.append(("dispatch", json.dumps(dict(
        prior=before, subsequent=after, status=payload.get("status"), stored_answer=bool(payload.get("answer")),
        emitted_answer=bool(response["text"]) if access != "revoke" else None))))
    if access == "allow":
        assert row["seq"] == version
        assert response["end"]["type"] == turn["payload"]["status"] == "done"
        assert turn["payload"]["answered_by"] == "local"
        assert response["text"] == turn["payload"]["answer"] == answer
        assert after == ([("decide", True)] * 2 if stage != "answer" else []) + [("answer", True)]
        if stage != "answer":
            retrieval = turn["payload"]["retrieval"]
            assert [x["result"]["code"] for x in retrieval] == ["empty_keyword"] * retry + ["ok"]
            assert [x["raw"]["keywords"] for x in retrieval] == [[""]] * retry + [["蕨类样本"]]
    elif access == "erase":
        assert not row and not turn and not after
        assert response["end"]["type"] == "error" and response["end"]["error"] == "erased"
        assert not response["text"]
    else:
        assert row["seq"] == version and not after
        assert turn["payload"]["status"] == "failed" and not turn["payload"].get("answer")
        assert SECRET not in json.dumps(turn["payload"], ensure_ascii=False)


@pytest.mark.parametrize("stage", ["snapshot", "query"])
@pytest.mark.parametrize("change", ["last_seen", "revoke"])
def test_device_change_during_signed_read(lh, monkeypatch, stage, change):
    """Commit on a second connection after the signed read's snapshot, before its device lock."""
    from psycopg.pq import TransactionStatus

    c, mid = lh.client(), uid()
    conv, _, key, version = private_source(lh, c, "history", monkeypatch)
    original = lh.app.assistant
    profile = original.policy.model_copy(update=dict(
        context_mode="catalog", history=0, auto_followup=False, retries=0))
    lh.app._assistant = runtime.configured(original.agent.model, original.name, profile, health=original.health, url=original.url)
    calls, changed = [], []
    head = ledger.head

    def interleave(conn, kind, ext_id):
        row = head(conn, kind, ext_id)
        if (kind == MESSAGE and ext_id == mid and not changed and bool(calls) == (stage == "query")
                and conn.info.transaction_status == TransactionStatus.INTRANS
                and conn.execute("SHOW transaction_isolation").fetchone()["transaction_isolation"] == "repeatable read"):
            assert row["device_id"] == c.device_id
            if change == "revoke":
                revoke(lh.env, c.device_id)
            else:
                with lh.env.pool.connection() as other:
                    assert other.execute("UPDATE devices SET last_seen_at=now() WHERE device_id=%s",
                                         (c.device_id,)).rowcount == 1
            changed.append(len(calls))
        return row

    def choose(prompt):
        calls.append(SECRET in prompt)
        if not json.loads(prompt.splitlines()[-1])["input"].get("page"):
            return dict(read=dict(resource="history", ids=[key]), actions=[], question=None)
        return plan(create("复核手稿")).model_dump()

    monkeypatch.setattr(ledger, "head", interleave)
    lh.local.prompts.clear()
    lh.local.plan = choose
    stream = c.send(conv, mid, "查上条记录，再提醒我复核手稿。", ZONE, scope=dict(tools=["remind"], local_only=True))
    if change == "revoke":
        with pytest.raises(wire.Incomplete):
            follow(stream)
        with pytest.raises(OuterError) as denied:
            c.hello()
        assert denied.value.status == 401
    else:
        assert follow(stream)["end"]["type"] == "done"
    lh.wait(lambda: not any(t.name == f"turn {conv}/2" for t in threading.enumerate()))
    assert changed == [int(stage == "query")] and not lh.cloud.bodies
    assert lh.scalar("SELECT count(*) FROM records WHERE kind=%s", REMINDER) == int(change == "last_seen")
    record = audit(lh, conv, 2)
    if change == "revoke":
        assert calls == ([False] if stage == "query" else []) and not record
        assert not any(SECRET in prompt for prompt in lh.local.prompts)
    else:
        assert calls == [False, True] and len(record["outcome"]["effects"]) == 1
        read, = [x["result"]["evidence"] for x in record["found"] if x["result"]["code"] == "read"]
        assert read["delivered"] and read["items"] == [[key, version]]
