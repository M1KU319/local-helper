"""Different turn strategies through the same signed entrance. No service or model."""
from dataclasses import replace

import pytest

from test_agent_kernel import ZONE, commit, create, head, lh, plan, uid
from test_agent_replacement import Tape, audit
from test_stage4_retrieval import small
from local_helper import runtime
from local_helper.contracts import Policy, Reply
from local_helper.secretary import ledger
from local_helper.secretary.client import follow


class Route(Tape):
    def __init__(self, steps, decide):
        super().__init__(decide)
        self.steps, self.routes = steps, []

    def route(self, task, abort):
        self.routes.append(task)
        done = task.context["completed"]
        return Reply({"step": self.steps[len(done)]})


def saved(h, conv):
    with h.env.pool.connection() as conn:
        return ledger.answered(conn, conv, 1)["payload"]


def names(agent):
    return [x.name for x in agent.calls if x.name in ("search", "actions", "why", "answer", "supplement")]


@pytest.mark.parametrize("mode", ["single", "read", "after", "before", "local"])
def test_signed_order_and_observations(lh, mode):
    c, conv, mid = lh.client(), uid(), uid()
    a, b = [x["id"] for x in commit(lh, small(lh, c.device_id), plan(create("春"), create("秋"))).evidence["effects"]]
    start = head(lh, b)
    steps = {"single": ["actions", "local"], "read": ["actions", "local"], "after": ["actions", "search", "local"],
             "before": ["search", "actions", "local"], "local": ["local"]}[mode]

    def decide(task):
        if mode == "read":
            page = task.context.get("page")
            if not page or page["next"]:
                return dict(read=dict(resource="reminders", order="created", direction="asc", limit=1,
                                      cursor=page["next"] if page else None), actions=[], question=None)
            row, = page["items"]
            assert row["id"] == b
            return plan(dict(tool="rename", target=b, version=row["version"], text="金秋")).model_dump()
        return dict(plan(create("新年")).model_dump(), supplement=mode != "single")

    agent = Route(steps, decide)
    lh.app._assistant = runtime.Assistant(agent, "script", Policy(context_mode="catalog"))
    reply = follow(c.send(conv, mid, "按核对结果办理", ZONE))
    expected = {"single": ["actions"], "read": ["actions"] * 3, "local": ["answer"],
                "after": ["actions", "search", "answer", "supplement"],
                "before": ["search", "actions", "answer", "supplement"]}[mode]
    assert reply["end"]["type"] == "done", reply["end"]
    assert names(agent) == expected
    assert not lh.cloud.bodies
    again = follow(c.send(conv, mid, "按核对结果办理", ZONE))
    assert reply["text"] == again["text"] == saved(lh, conv)["answer"]
    assert names(agent) == expected
    assert len(agent.routes) == len(steps)
    assert [t.context["completed"] for t in agent.routes] == [steps[:i] for i in range(len(steps))]
    assert [e["raw"]["step"] for e in saved(lh, conv)["workflow"]] == steps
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
    from local_helper.gateway import Gateway

    def broken(*args, **kwargs):
        pytest.fail("a direct receipt attempted unrelated search")

    monkeypatch.setattr(Gateway, "search", broken)
    conv = uid()
    lh.local.plan = plan(create("晨间演练")).model_dump()
    event = follow(lh.client().send(conv, uid(), "请提醒我晨间演练"))
    assert event["end"]["type"] == "done"
    effect, = audit(lh, conv)["outcome"]["effects"]
    assert effect["id"] in event["text"] and head(lh, effect["id"])["payload"]["text"] == "晨间演练"
    assert saved(lh, conv)["workflow"][0]["result"] == dict(step="actions", code="ok", items=1)


def test_profile_choice_survives_restart_before_background_inference(env, tmp_path, monkeypatch):
    from test_secretary import Lh

    first = Tape(lambda task: plan(create("不跟进")).model_dump())
    h = Lh(env, tmp_path, assistant=runtime.Assistant(first, policy=Policy(stages=["local"], auto_followup=False)))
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

    next_agent = Tape(lambda task: plan().model_dump())
    h = Lh(env, tmp_path, assistant=runtime.Assistant(next_agent))
    try:
        h.wait(lambda: h.scalar("SELECT count(*) FROM records WHERE kind='audit.inferred'") > 0)
        assert h.scalar("SELECT payload->>'skipped' FROM records WHERE kind='audit.inferred'") == "profile"
        assert not h.scalar("SELECT count(*) FROM chat_reminders")
        assert "infer" not in [t.name for t in next_agent.calls]
        assert not h.app.unfinished()
    finally:
        h.stop()


def test_route_timeout_cannot_dispatch_a_late_action(lh):
    class Slow:
        def route(self, task, abort):
            assert abort.event.wait(timeout=3)
            return Reply({"step": "actions"})

    original = lh.app.assistant
    lh.app._assistant = replace(original, workflow=Slow(), policy=original.policy.model_copy(update={"turn_timeout": 1}))
    lh.local.plan = plan(create("不应到达")).model_dump()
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
    stage, = saved(lh, conv)["workflow"]
    assert stage["result"]["code"] == audit(lh, conv)["result"]["code"] == "scope_denied"
    assert not lh.scalar("SELECT count(*) FROM chat_reminders")
