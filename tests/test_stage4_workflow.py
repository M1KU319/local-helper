"""Different turn strategies through the same signed entrance. No service or model."""
import pytest
from decision_fixture import apply, call, terminal

from test_agent_kernel import ZONE, commit, create, head, lh, plan, uid
from test_agent_replacement import Tape, audit
from test_stage4_retrieval import small
from local_helper import runtime
from local_helper.contracts import Policy, Reply
from local_helper.secretary import ledger
from local_helper.secretary.client import follow


def search(*keywords):
    return call("personal.search", {"keywords": list(keywords), "from": None, "to": None})


def saved(h, conv):
    with h.env.pool.connection() as conn:
        return ledger.answered(conn, conv, 1)["payload"]


def names(agent):
    return [m["name"] if m["action"] == "call" else m["action"] for m in agent.moves]


def delivered(agent):
    return [task for task in agent.calls if task.name == "decide"]


def consistent(agent, turn):
    """The next decision must see the preceding calls, including their real outcomes."""
    history = turn["steps"]
    assert len(history) == len({r["operation_id"] for r in history})
    assert [r["name"] for r in history] == names(agent)[:-1]
    assert len(delivered(agent)) == len(history) + 1
    for i, task in enumerate(delivered(agent)):
        observed = task.context["steps"]
        assert len(observed) == i
        for actual, stored in zip(observed, history):
            assert {k: actual[k] for k in ("name", "state", "code")} == {
                k: stored[k] for k in ("name", "state", "code")}


@pytest.mark.parametrize("mode", ["single", "read", "after", "before", "local"])
def test_signed_order_and_observations(lh, mode):
    c, conv, mid = lh.client(), uid(), uid()
    a, b = [x["id"] for x in commit(lh, small(lh, c.device_id), plan(create("春"), create("秋"))).evidence["effects"]]
    start = head(lh, b)

    def decide(task):
        done = [r["name"] for r in task.context["steps"]]
        if mode == "local":
            return terminal()
        if mode == "before" and not done:
            return search()
        if "changes.apply" in done:
            if mode == "after" and "personal.search" not in done:
                return search()
            return terminal("answer" if mode in ("before", "after") else "finish")
        if mode == "read":
            page = task.context.get("page")
            if not page or page["next"]:
                return call("catalog.read", dict(resource="reminders", order="created", direction="asc", limit=1,
                                                 cursor=page["next"] if page else None))
            row, = page["items"]
            assert row["id"] == b
            return apply(plan(dict(tool="rename", target=b, version=row["version"], text="金秋")).model_dump())
        return apply(plan(create("新年")).model_dump())

    agent = Tape(decide)
    lh.app._assistant = runtime.Assistant(agent, "script", Policy(context_mode="catalog"), url=None)
    reply = follow(c.send(conv, mid, "按核对结果办理", ZONE))
    expected = {"single": ["changes.apply", "finish"],
                "read": ["catalog.read", "catalog.read", "changes.apply", "finish"], "local": ["answer"],
                "after": ["changes.apply", "personal.search", "answer"],
                "before": ["personal.search", "changes.apply", "answer"]}[mode]
    assert reply["end"]["type"] == "done", reply["end"]
    assert names(agent) == expected
    assert not lh.cloud.bodies
    again = follow(c.send(conv, mid, "按核对结果办理", ZONE))
    assert reply["text"] == again["text"] == saved(lh, conv)["answer"]
    assert names(agent) == expected
    consistent(agent, saved(lh, conv))
    assert [t.name for t in agent.calls if t.name in ("answer", "supplement")] == (
        ["answer", "supplement"] if mode in ("before", "after") else ["answer"] if mode == "local" else [])
    if mode == "local":
        assert reply["text"] == "本地响应" and lh.scalar("SELECT count(*) FROM chat_reminders") == 2
    else:
        effect, = audit(lh, conv)["outcome"]["effects"]
        assert effect["id"] in reply["text"]
        assert "本地响应" in reply["text"] if mode in ("after", "before") else "本地响应" not in reply["text"]
    if mode == "read":
        assert effect["id"] == b and head(lh, b)["payload"]["text"] == "金秋"
        assert head(lh, b)["seq"] > start["seq"] and head(lh, a)["payload"]["text"] == "春"
        assert [e["result"]["code"] for e in audit(lh, conv)["found"]] == ["read", "read", "ok"]
    else:
        assert head(lh, b) == start
        assert lh.scalar("SELECT count(*) FROM chat_reminders") == 2 + int(mode != "local")


def test_default_receipt_survives_an_unavailable_search(lh, monkeypatch):
    from local_helper import gateway

    def broken(*args, **kwargs):
        pytest.fail("a direct receipt attempted unrelated search")

    monkeypatch.setattr(gateway.Gateway, "search", broken)
    monkeypatch.setattr(gateway, "gather", broken)
    conv = uid()
    lh.local.plan = plan(create("晨间演练")).model_dump()
    event = follow(lh.client().send(conv, uid(), "请提醒我晨间演练"))
    assert event["end"]["type"] == "done"
    effect, = audit(lh, conv)["outcome"]["effects"]
    assert effect["id"] in event["text"] and head(lh, effect["id"])["payload"]["text"] == "晨间演练"
    step, = saved(lh, conv)["steps"]
    assert step["name"] == "changes.apply" and step["code"] == "ok" and step["operation_id"]
    assert lh.local.moves == [apply(lh.local.plan), terminal("finish")]


def test_profile_choice_survives_restart_before_background_inference(env, tmp_path, monkeypatch):
    from test_secretary import Lh

    first = Tape(lambda task: terminal())
    h = Lh(env, tmp_path, assistant=runtime.Assistant(first, policy=Policy(auto_followup=False), url=None))
    try:
        conv = uid()
        c = h.client()
        monkeypatch.setattr(h.app, "after", lambda *args, **kwargs: True)
        sent = follow(c.send(conv, uid(), "现在只回答"))
        assert sent["text"] == "本地响应" and names(first) == ["answer"]
        assert saved(h, conv)["auto_followup"] is False
        assert not h.scalar("SELECT count(*) FROM records WHERE kind='audit.inferred'")
    finally:
        h.stop()

    next_agent = Tape(lambda task: pytest.fail("restart repeated a completed decision"))
    h = Lh(env, tmp_path, assistant=runtime.Assistant(next_agent, url=None))
    try:
        h.wait(lambda: h.scalar("SELECT count(*) FROM records WHERE kind='audit.inferred'") > 0)
        assert h.scalar("SELECT payload->>'skipped' FROM records WHERE kind='audit.inferred'") == "profile"
        assert not h.scalar("SELECT count(*) FROM chat_reminders")
        assert "infer" not in [t.name for t in next_agent.calls]
        assert not h.app.unfinished()
    finally:
        h.stop()


def test_decision_timeout_cannot_dispatch_a_late_action(lh):
    class Slow(Tape):
        def decide(self, task, abort):
            if task.name == "decide":
                assert abort.event.wait(timeout=3)
                return Reply(apply(plan(create("不应到达")).model_dump()))
            return super().decide(task, abort)

    lh.app._assistant = runtime.Assistant(Slow(None), policy=Policy(turn_timeout=1), url=None)
    c, conv, mid = lh.client(), uid(), uid()
    event = follow(c.send(conv, mid, "延迟请求"))
    assert event["end"]["type"] == "error" and event["end"]["error"] == "cancelled"
    assert not lh.scalar("SELECT count(*) FROM chat_reminders")
    assert not lh.cloud.bodies and saved(lh, conv)["status"] == "failed"
    assert not lh.scalar("SELECT count(*) FROM records WHERE kind='audit.correct'")


def test_declined_action_is_not_reported_as_workflow_success(lh):
    lh.local.plan = plan(create("无权创建")).model_dump()
    c, conv, mid = lh.client(), uid(), uid()
    event = follow(c.send(conv, mid, "查看记录", scope={"tools": []}))
    assert event["end"]["type"] == "done" and "未执行" in event["text"]
    step, = saved(lh, conv)["steps"]
    assert step["code"] == audit(lh, conv)["result"]["code"] == "scope_denied"
    assert not lh.scalar("SELECT count(*) FROM chat_reminders")
