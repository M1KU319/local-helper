"""Two independent atomic batches on one signed message. No model, service or real records."""
from copy import deepcopy
import json

import pytest
from decision_fixture import apply, terminal

from test_agent_kernel import ZONE, accepted, commit, create, head, lh, plan, uid
from test_agent_replacement import Tape, audit
from test_authority import remember
from test_secretary import Lh
from test_stage3_actions import counts
from test_stage4_workflow import consistent, delivered, names, saved, search

from local_helper import query, runtime
from local_helper.contracts import Policy
from local_helper.secretary import kernel
from local_helper.secretary.client import follow


TOOLS = ["personal.search", "changes.apply", "personal.search", "changes.apply"]
FIRST, SECOND = "档案甲", "档案乙"
TEXT = "查过资料后建第一项，再按结果复查，另建第二项。"
SCOPE = dict(tools=["remind"], local_only=True)


class Rounds(Tape):
    def __init__(self, supplement, second=None, deny_first=False):
        super().__init__(self.propose)
        self.supplement, self.second = supplement, second
        self.deny_first = deny_first

    def propose(self, task):
        steps = task.context["steps"]
        if not steps:
            return search(FIRST)
        if len(steps) == 1:
            command = remember("不可写的私密备注") if self.deny_first else create(FIRST)
            return apply(plan(command).model_dump())
        if len(steps) == 2:
            first = steps[-1]
            if self.deny_first:
                assert first["code"] == "scope_denied" and not first["data"].get("effects")
                return search(SECOND)
            return search(first["data"]["effects"][0]["id"])
        if len(steps) == 3 or steps[-1]["code"] == "stale":
            actions = self.second(task) if self.second else [create(SECOND)]
            return apply(plan(*actions).model_dump())
        return terminal("answer" if self.supplement else "finish")


def send(c, conv, mid, scope=SCOPE):
    return follow(c.send(conv, mid, TEXT, ZONE, scope=deepcopy(scope)))


@pytest.mark.parametrize("supplement", [False, True], ids=["receipt", "extra-answer"])
def test_signed_search_write_search_write_then_replay(lh, monkeypatch, supplement, request):
    c, conv, mid = lh.client(), uid(), uid()
    agent = Rounds(supplement)
    lh.app._assistant = runtime.Assistant(agent, "synthetic", Policy(context_mode="catalog", auto_followup=False), url=None)
    searched = []
    search = query.search

    def lookup(conn, embedder, keyword, **kwargs):
        searched.append(keyword)
        return search(conn, embedder, keyword, **kwargs)

    monkeypatch.setattr(query, "search", lookup)
    response = send(c, conv, mid)
    before = (names(agent), len(delivered(agent)), searched.copy())
    replay = send(c, conv, mid)
    assert before == (names(agent), len(delivered(agent)), searched)
    assert not lh.cloud.bodies and not lh.local.prompts
    turn = saved(lh, conv)
    actual = [(e["name"], e["code"]) for e in turn["steps"]]
    request.node.user_properties.append(("rounds", json.dumps(dict(route=actual,
        calls=names(agent), written=lh.scalar("SELECT count(*) FROM chat_reminders"),
        status=response["end"]["type"], replay=replay["end"]["type"]))))
    assert actual == [(name, "ok") for name in TOOLS]
    assert response["end"]["type"] == replay["end"]["type"] == "done"
    assert response["text"] == replay["text"] == saved(lh, conv)["answer"]
    assert names(agent) == TOOLS + ["answer" if supplement else "finish"]
    assert [t.name for t in agent.calls if t.name in ("answer", "supplement")] == (
        ["answer", "supplement"] if supplement else [])
    assert ("本地响应" in response["text"]) == supplement
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 2
    first, second = audit(lh, conv)["outcome"]["effects"]
    assert first["id"] != second["id"] and FIRST in searched and first["id"] in searched
    for effect, label in ((first, FIRST), (second, SECOND)):
        rid = effect["id"]
        assert counts(lh, rid) == (1, 0) and head(lh, rid)["payload"]["text"] == label
        assert response["text"].count(rid) == 1 and label in response["text"]
    consistent(agent, turn)
    feedback = delivered(agent)[-1].context["steps"]
    assert [e["name"] for e in feedback] == TOOLS
    for batch, result, event in ((1, first, feedback[1]), (2, second, feedback[3])):
        assert event["evidence"]["batch"] == batch and event["code"] == "ok"
        assert event["data"]["effects"] == [result]
    for i, task in enumerate(delivered(agent)):
        assert task.context["permissions"]["tools"] == ["remind"]
        assert task.context["steps"] == feedback[:i]


@pytest.mark.parametrize("case, code", [
    ("scope", "scope_denied"), ("duplicate", "duplicate_action"),
    ("same-batch", "duplicate_action"), ("version", "invalid_version"),
])
def test_second_batch_is_atomic_and_cannot_reuse_a_committed_action(lh, case, code):
    c, conv, mid = lh.client(), uid(), uid()
    scope = dict(tools=["remind", "rename"] if case == "version" else ["remind"], local_only=True)

    def second(task):
        row, = task.context["reminders"]
        assert row["text"] == FIRST
        assert row["id"] == task.context["steps"][1]["data"]["effects"][0]["id"]
        assert task.context["permissions"]["tools"] == scope["tools"]
        if case == "scope":
            # No change to the offered protocol can change the signed scope.
            task.context["permissions"]["tools"].append("cancel")
            task.context["steps"][1]["data"]["effects"][0]["id"] = "forged"
            invalid = dict(tool="cancel", target=row["id"], version=row["version"])
        elif case == "version":
            invalid = dict(tool="rename", target=row["id"], version=row["version"]+1, text="越过版本")
        else:
            invalid = create(FIRST if case == "duplicate" else SECOND)
        return [create(SECOND), invalid]

    agent = Rounds(False, second)
    lh.app._assistant = runtime.Assistant(agent, "synthetic", Policy(context_mode="full", retries=0, auto_followup=False), url=None)
    response = send(c, conv, mid, scope)
    before = names(agent), len(delivered(agent))
    replay = send(c, conv, mid, scope)
    assert before == (names(agent), len(delivered(agent)))
    assert response["end"]["type"] == replay["end"]["type"] == "done" and not lh.cloud.bodies
    assert names(agent) == TOOLS + ["finish"]
    consistent(agent, saved(lh, conv))
    steps = delivered(agent)[-1].context["steps"]
    assert [s["code"] for s in steps] == ["ok", "ok", "ok", code]
    assert steps[-1]["evidence"]["batch"] == 2 and not steps[-1]["data"].get("effects")
    first, = steps[1]["data"]["effects"]
    rid = first["id"]
    assert head(lh, rid)["payload"]["text"] == FIRST and counts(lh, rid) == (1, 0)
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 1
    outcome = audit(lh, conv)["outcome"]
    assert outcome["effects"] == [first]
    assert len(outcome["items"]) == 3 and outcome["items"][0]["status"] == "executed"
    assert all(i["status"] != "executed" for i in outcome["items"][1:])
    text = response["text"]
    assert text == replay["text"] == saved(lh, conv)["answer"]
    assert FIRST in text and rid in text and "未执行" in text and SECOND not in text
    assert "forged" not in json.dumps(saved(lh, conv)["steps"])


def test_second_batch_stale_refresh_cannot_reexecute_first(lh):
    c, conv, mid = lh.client(), uid(), uid()
    scope = dict(tools=["remind", "rename"], local_only=True)
    versions = []

    def edit(task):
        row, = task.context["reminders"]
        rid = row["id"]
        versions.append(row["version"])
        assert task.context["steps"][1]["data"]["effects"][0]["id"] == rid
        if len(versions) == 1:
            changed = dict(tool="rename", target=rid, version=row["version"], text="另端刚改的档案")
            commit(lh, accepted(lh, c.device_id), plan(changed))
        else:
            error, = task.feedback
            assert error["result"]["code"] == "stale" and error["refresh"]["version"] == row["version"]
        return [dict(tool="rename", target=rid, version=row["version"], text=row["text"]+"（已查）")]

    agent = Rounds(False, edit)
    lh.app._assistant = runtime.Assistant(agent, "synthetic", Policy(context_mode="full", auto_followup=False), url=None)
    response = send(c, conv, mid, scope)
    assert response["end"]["type"] == "done", response["end"]
    assert send(c, conv, mid, scope)["text"] == response["text"]
    assert not lh.cloud.bodies and len(versions) == 2 and versions[0] < versions[1]
    assert names(agent) == TOOLS + ["changes.apply", "finish"]
    consistent(agent, saved(lh, conv))
    a, b = audit(lh, conv)["outcome"]["effects"]
    assert a["id"] == b["id"] and counts(lh, a["id"]) == (3, 2)
    assert lh.scalar("SELECT count(*) FROM chat_reminders") == 1
    title = "另端刚改的档案（已查）"
    assert head(lh, a["id"])["payload"]["text"] == title and title in response["text"]


@pytest.mark.parametrize("deny_first", [False, True], ids=["two-commits", "denied-then-committed"])
def test_lost_second_reply_replays_verified_results_after_restart(env, tmp_path, monkeypatch, deny_first):
    conv, mid, agent = uid(), uid(), Rounds(True, deny_first=deny_first)
    assistant = runtime.Assistant(agent, "synthetic", Policy(context_mode="catalog", auto_followup=False), url=None)
    executed, apply = [], kernel.execute

    def lose_reply(*args, **kwargs):
        result = apply(*args, **kwargs)
        executed.append(result.code)
        if len(executed) == 2:
            raise ConnectionError("synthetic disconnect after second commit")
        return result

    monkeypatch.setattr(kernel, "execute", lose_reply)
    lh = Lh(env, tmp_path, assistant=assistant)
    try:
        c = lh.client()
        response = send(c, conv, mid)
        assert not lh.cloud.bodies
    finally:
        lh.stop()
    restarted = Lh(env, tmp_path, assistant=assistant)
    try:
        c.url = restarted.url
        c.hello()
        replay = send(c, conv, mid)
        assert executed == ["scope_denied" if deny_first else "ok", "ok"] and len(delivered(agent)) == 4
        assert names(agent) == TOOLS and not restarted.cloud.bodies
        outcome = audit(restarted, conv)["outcome"]
        assert [i["status"] for i in outcome["items"]] == [
            "needs_authorization" if deny_first else "executed", "executed"]
        ids = [e["id"] for e in outcome["effects"]]
        assert len(set(ids)) == len(ids) == restarted.scalar("SELECT count(*) FROM chat_reminders") == 2 - int(deny_first)
        assert [head(restarted, rid)["payload"]["text"] for rid in ids] == ([SECOND] if deny_first else [FIRST, SECOND])
        assert all(counts(restarted, rid) == (1, 0) for rid in ids)
        synced, = [i["turn"] for i in c.sync()["items"] if i["type"] == "turn"
                   and i["turn"]["conversation_id"] == conv and i["turn"]["status"] == "failed"]
        detail = c.turn(conv, 1)
        summaries = [r["error"] for r in (synced, detail["turn"], detail["record"])]
    finally:
        restarted.stop()
    for result in response, replay:
        assert result["end"]["type"] == "error"
        detail = result["end"]["detail"]
        assert all(rid in detail for rid in ids)
        summaries.append(detail)
    for text in summaries:
        assert "已执行" in text and ("待授权" in text) == deny_first and "结果未知" not in text
        assert "synthetic disconnect" not in text and "不可写的私密备注" not in text
