"""Reading from storage does not establish that a model received a page."""
import json

import pytest

from decision_fixture import terminal
from test_agent_kernel import commit, create, head, lh, plan
from test_secretary_memory import ask
from test_stage4_budget import read, record, rename
from test_stage4_retrieval import small
from local_helper import agent, runtime
from local_helper.contracts import Conflict, FollowupChoice, Reply, Result


@pytest.mark.parametrize("case", ["guess", "narrow", "earlier", "delivered", "host"])
def test_only_delivered_versions_can_be_written(lh, case):
    c = lh.client()
    effects = commit(lh, small(lh, c.device_id), plan(*(
        create("过程资料" * 32 + str(i)) for i in range(17)))).evidence["effects"]
    rid = effects[3]["id"]
    old = head(lh, rid)
    known = dict(id=rid, version=old["seq"])
    original = lh.app.assistant
    profile = original.policy.model_copy(update={
        "retries": 2, "context_mode": "catalog", "page_chars": 1000 if case == "host" else 24000,
        "context_limits": {**original.policy.context_limits, "decide": 24000 if case == "delivered" else 3600},
    })
    lh.app._assistant = runtime.configured(original.agent.model, original.name, profile, health=original.health, url=original.url)
    pages = []

    def choose(prompt):
        payload = json.loads(prompt.splitlines()[-1])
        steps = payload["input"]["steps"]
        if steps and steps[-1]["name"] == "changes.apply":
            # The caller already attempted the unchanged target and got a
            # definitive refusal. Repeating that write is not a recovery plan.
            assert steps[-1]["code"] == "not_found"
            return terminal("finish")
        rows = payload["input"].get("page", {}).get("items", [])
        pages.append([x["id"] for x in rows])
        if case == "earlier" and len(pages) == 1:
            return read(ids=[rid], limit=1)
        if len(pages) == 1 + int(case == "earlier"):
            return read(limit=17)
        if case == "narrow" and len(pages) == 2:
            return read(ids=[rid], limit=1)
        return rename(known, "批准后新题名")

    lh.local.plan = choose
    conv, final = ask(lh, c, "处理已指定的记录")
    saved = record(lh, conv)
    ok = case in ("delivered", "narrow", "earlier")
    assert final["end"]["type"] == "done" and not pages[0]
    assert [len(page) for page in pages[:2]] == [0, 17 if case == "delivered" else int(case == "earlier")]
    codes = [e["result"]["code"] for e in saved["found"]]
    assert ("context_limit" in codes) == (case not in ("host", "delivered"))
    assert ("page_too_large" in codes) == (case == "host")
    now = head(lh, rid)
    assert (now != old) == ok, (case, codes, pages, old["seq"], now["seq"])
    assert saved["result"]["code"] == ("ok" if ok else "not_found")
    assert len(saved["outcome"]["effects"]) == int(ok)
    assert saved["observed"] == sorted(set().union(*pages))
    assert len(saved["observed"]) == (17 if case == "delivered" else int(ok))
    if ok:
        assert now["payload"]["text"] == "批准后新题名"
    reads = [e["result"]["evidence"] for e in saved["found"] if e["result"]["code"] == "read"]
    assert [e["delivered"] for e in reads] == {
        "guess": [False], "narrow": [False, True], "earlier": [True, False],
        "delivered": [True], "host": []}[case]
    assert all(e["delivered"] or not e.get("items") for e in reads)


def test_agent_cannot_disown_an_exposed_page_by_reporting_a_budget_error():
    class Script:
        i = 0

        def decide(self, task, abort=None):
            self.i += 1
            if self.i == 1:
                return Reply({"read": {"resource": "memory"}, "followups": []})
            if self.i == 2:
                assert task.context["page"]["items"][0]["line"] == "合成私密资料"
                raise Conflict("context_limit")
            return Reply({"followups": []})

    trace, seen = [], []
    data = dict(items=[dict(id="m1", version=3, line="合成私密资料")], next=None)
    assistant = runtime.Assistant(Script(), url=None)
    result = agent.structured(assistant, "infer", {}, FollowupChoice, lambda _: Result("ok", {}), trace,
                              query=lambda req: (data, lambda: seen.append("protected")))
    assert result.code == "ok" and seen == ["protected"]
    assert trace[0]["result"]["evidence"]["delivered"] is True
