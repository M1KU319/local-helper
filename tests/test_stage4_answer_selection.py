"""Signed answer selection must respect delivery and cannot discard privacy provenance."""
import json

import pytest

from test_agent_kernel import ZONE, commit, create, head, plan, uid
from test_authority import remember
from test_secretary import LOCAL_ANSWER, lh
from test_secretary_memory import ask, heads
from test_stage3_memory import signed
from test_stage4_budget import read, record
from test_stage4_retrieval import SECRET, policy, small
from local_helper import runtime
from local_helper.secretary import REMINDER, consent, ledger
from local_helper.secretary.client import follow


def turn_record(lh, conv):
    with lh.env.pool.connection() as conn:
        return ledger.answered(conn, conv, 1)["payload"]


@pytest.mark.parametrize("case", ["default", "cross", "empty"])
def test_previous_pages_and_effects_at_the_answer_boundary(lh, case):
    c = lh.client()
    lh.app.cloud = None
    policy(lh, context_mode="catalog")
    first, second, other, extra, fact = "铜锣排练", "风琴检修", "木琴返厂", "采风", "书签使用绯红色"
    seed = plan(create(first), create(second, at="2040-06-02T12:34:00"), create(other), remember(fact))
    a, b, hidden, key = [x["id"] for x in commit(lh, small(lh, c.device_id), seed).evidence["effects"]]
    pages = []

    def choose(prompt):
        view = json.loads(prompt.splitlines()[-1])["input"]
        assert not view["memory"] and not view["reminders"]
        page = view.get("page")
        if not page:
            return read(order="created", direction="asc", limit=1)
        row, = page["items"]
        pages.append(row["id"])
        if len(pages) == 1:
            assert page["next"]
            return read(order="created", direction="asc", limit=1, cursor=page["next"])
        if len(pages) == 2:
            return dict(read=dict(resource="memory", limit=1), actions=[], question=None)
        proposed = dict(plan(create(extra, at="2040-06-03T12:34:00")).model_dump(), supplement=True)
        if case != "default":
            proposed["answer_ids"] = pages[:2] if case == "cross" else []
        return proposed

    expected = {"default": [second], "cross": [first, second], "empty": []}[case] + [extra]

    def answer(prompt):
        numbered = []
        for line in prompt.splitlines():
            n, _, body = line.partition(". ")
            if n.isdecimal() and any(s in body for s in expected):
                numbered.append(int(n))
        return dict(points=[], open=[], list=numbered, answer="附上所选条目。")

    lh.local.plan, lh.local.answers[LOCAL_ANSWER] = choose, answer
    conv, got = ask(lh, c, "另加一条，并列出需要的记录")
    saved, turn = record(lh, conv), turn_record(lh, conv)
    assert pages == [a, b, key] and set(saved["observed"]) == set(pages)
    assert hidden not in pages and not lh.cloud.bodies
    effect, = saved["outcome"]["effects"]
    assert saved["result"]["code"] == "ok" and head(lh, effect["id"])["payload"]["text"] == extra
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 4
    wanted = {"default": [b], "cross": [a, b], "empty": []}[case] + [effect["id"]]
    assert turn["listed"] == wanted and turn["supplement_review"]["published"]
    assert {e["seq"] for e in turn["found"] if e["kind"] == REMINDER} == {head(lh, i)["seq"] for i in wanted}
    prompt, = lh.local.asked(LOCAL_ANSWER)
    assert turn["memory"]["facts"] == ([key] if case == "default" else [])
    assert (fact in prompt) == (case == "default")
    assert got["text"] == turn["answer"] and "附上所选条目。" in got["text"]
    for label in first, second, other, extra:
        assert (label in prompt) == (label in got["text"]) == (label in expected)


@pytest.mark.parametrize("case", ["guess", "undelivered", "preflight", "recover"])
def test_unknown_answer_id_must_be_read_before_commit(lh, case):
    c = lh.client()
    lh.app.cloud = None
    original = lh.app.assistant
    profile = original.policy.model_copy(update={
        "context_mode": "catalog", "page_chars": 1024 if case == "undelivered" else 24000,
        "context_limits": {**original.policy.context_limits, "decide": 3600},
    })
    lh.app._assistant = runtime.configured(original.agent.model, original.name, profile, health=original.health, url=original.url)
    effects = commit(lh, small(lh, c.device_id), plan(*(create("热带植物" + str(i)) for i in range(8)))).evidence["effects"]
    rid = effects[2]["id"]
    before = head(lh, rid)
    seen = []

    def decide(prompt):
        data = json.loads(prompt.splitlines()[-1])
        seen.extend(row["id"] for row in data["input"].get("page", {}).get("items", []))
        if case in ("undelivered", "preflight") and not data["attempts"]:
            return read(limit=8)
        if case == "recover" and data["attempts"] and not seen:
            error = data["attempts"][-1]["result"]
            assert error["code"] == "not_found" and error["evidence"]["missing"] == [rid]
            return read(ids=[rid])
        return dict(plan(create("整理栽培笔记")).model_dump(), supplement=True, answer_ids=[rid])

    lh.local.plan = decide
    conv, got = ask(lh, c, "处理指定资料")
    saved = record(lh, conv)
    ok = case == "recover"
    assert saved["observed"] == seen == ([rid] if ok else [])
    codes = [e["result"]["code"] for e in saved["found"]]
    assert "not_found" in codes and ("page_too_large" in codes) == (case == "undelivered")
    if case == "preflight":
        assert codes[:2] == ["read", "context_limit"]
        proof = saved["found"][0]["result"]["evidence"]
        assert proof["delivered"] is False and not proof.get("items")
    assert saved["result"]["code"] == ("ok" if ok else "not_found")
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 8 + int(ok)
    assert head(lh, rid) == before and len(saved["outcome"]["effects"]) == int(ok)
    if ok:
        assert codes == ["not_found", "read", "ok"]
        assert before["payload"]["text"] in lh.local.asked(LOCAL_ANSWER)[-1]
    else:
        assert not lh.local.asked(LOCAL_ANSWER) and "未执行" in got["text"]
        assert before["payload"]["text"] not in got["text"]


@pytest.mark.parametrize("expose, keep, response", [
    (False, False, "同一天是 6 月 11 日，存档编号 734159。"),
    (True, True, "没有对应报道。"),
    (True, False, "没有对应报道。"),
    (True, False, "档期是 6 月 11 日。"),
    (True, False, "存档编号 734159。"),
    (True, False, ""),
], ids=["unread", "selected", "discarded", "date", "number", "empty"])
def test_no_action_answer_cannot_clear_restricted_exposure(lh, monkeypatch, expose, keep, response):
    c, conv = lh.client(), uid()
    monkeypatch.setattr(lh.app, "private_memory", lambda *a: True)
    key = signed(lh, c, remember(SECRET))
    entry = heads(lh.env)[key]
    assert entry["hush"]
    policy(lh, context_mode="catalog")
    seen = []

    def choose(prompt):
        view = json.loads(prompt.splitlines()[-1])["input"]
        assert not view["memory"]
        if expose and not view.get("page"):
            return dict(read=dict(resource="memory", ids=[key]), actions=[], question=None)
        seen.extend(item["line"] for item in view.get("page", {}).get("items", []))
        return dict(plan().model_dump(), answer_ids=[key] if keep else [])

    question = "核对 6 月 11 日档案 734159 的报道"
    lh.local.plan = choose
    lh.local.prepare = dict(materials=[], question=question, entities=[])
    lh.local.answers[LOCAL_ANSWER] = dict(points=[], open=[], answer=response)
    lh.cloud.answers.append([response])
    start = len(lh.cloud.bodies)
    got = follow(c.send(conv, uid(), question, ZONE))
    turn, saved = turn_record(lh, conv), record(lh, conv)
    assert saved["observed"] == ([key] if expose else []) and seen == ([SECRET] if expose else [])
    assert saved["outcome"]["effects"] == [] and lh.scalar("SELECT count(*) FROM chat_reminders") == 0
    sent = lh.cloud.bodies[start:]
    assert len(sent) == int(not expose) and SECRET not in json.dumps(sent, ensure_ascii=False)
    assert bool(turn.get("stay")) == expose
    if expose:
        assert consent.told_in(entry) <= consent.unpack(turn["note_from"])
        prompt, = lh.local.asked(LOCAL_ANSWER)
        assert (SECRET in prompt) == keep and (key in turn["memory"]["facts"]) == keep
    if response:
        assert turn["answered_by"] == ("local" if expose else "cloud")
        assert got["end"]["type"] == "done" and got["text"] == turn["answer"] == response
    else:
        assert got["end"]["type"] == "error" and turn["status"] == "failed"
        assert SECRET not in got["text"]
